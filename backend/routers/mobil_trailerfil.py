"""Scrob Mobil – trailers som egna videofiler (fork-egen fil, glenninja/scrob grenen mobil).

YouTubes inbäddade spelare visar alltid titel, logga och knappar. Här hämtar servern i stället
trailern som en mp4 med yt-dlp, så att appen kan spela den i Safaris egen <video> utan YouTubes UI.

- forbered(nycklar): hämtar de trailers som visas i Utvalt och För dig i bakgrunden (två åt gången).
- GET /mobil/trailerfil/{nyckel}.mp4: filen (med Range), eller 404 om den inte är hämtad än.
- Städning efter varje omgång: filer som inte längre visas tas bort efter MAX_ALDER, och
  mappen hålls under MAX_BYTES (äldst först). Halvfärdiga filer tas bort efter en timme.

Appen använder filen bara när kortet säger att den finns (fil_klar), annars YouTube som förut.

Efter hämtningen mäter ffmpeg varje fil (analysera): var bilden slutar mot de svarta kanterna
(bioformatets band), och var trailern börjar efter bolagsloggorna (svarta övergångar i början).
Resultatet sparas bredvid filen som {nyckel}.json och följer med korten (trailer_start, trailer_crop).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse

from core.config import settings
from dependencies import get_current_user_or_api_key
from models.users import User

log = logging.getLogger(__name__)
router = APIRouter()

MAPP: Path = Path(os.environ.get("MOBIL_TRAILER_DIR") or settings.data_dir / "trailers")
YTDLP = os.environ.get("MOBIL_YTDLP", "/opt/ytdlp/bin/yt-dlp")
NYCKEL = re.compile(r"^[A-Za-z0-9_-]{11}$")
MAX_BYTES = int(float(os.environ.get("MOBIL_TRAILER_MAX_GB", "1.5")) * 1024**3)
MAX_ALDER = 24 * 3600      # en fil som inte visas längre får ligga så här länge
HALV_ALDER = 3600          # halvfärdiga hämtningar
NY_CHANS = 30 * 60         # en trailer som inte gick att hämta försöks igen efter så här länge
TIDSGRANS = 240            # sekunder per hämtning
SAMTIDIGT = 2
FFMPEG = os.environ.get("MOBIL_FFMPEG", "ffmpeg")
STANDARD_START = 2.0       # utan svarta övergångar i början (hoppar över det mesta av bolagsloggor)
MAX_START = 10.0           # börjar aldrig senare än så här
FORMAT = (
    # H.264 och AAC i mp4 spelas av Safari; högst 720p räcker för kortens storlek.
    "bv*[height<=720][vcodec^=avc1]+ba[ext=m4a]"
    "/b[height<=720][vcodec^=avc1][ext=mp4]"
)

_aktuella: set[str] = set()       # det som visas just nu (behålls alltid vid städning)
_pagar: set[str] = set()
_misslyckad: dict[str, float] = {}
_fel: dict[str, str] = {}          # senaste felet per nyckel (visas i Inställningar)
_namn: dict[str, str] = {}         # var trailern visas, till exempel "Utvalt · Dune"
_sem: asyncio.Semaphore | None = None
_uppgifter: set[asyncio.Task] = set()
_ordning: list[str] = []           # _aktuella i visningsordning
_tid: dict[str, float] = {}        # hur många sekunder nedladdningen tog (visas i Inställningar)
_titlar: list[str] = []            # trailers som hämtats från titelsidan, senaste först
MAX_TITLAR = 10                    # så många av dem visas i Inställningar


def giltig(nyckel: str | None) -> bool:
    return bool(nyckel) and bool(NYCKEL.match(nyckel))


def fil(nyckel: str) -> Path:
    return MAPP / f"{nyckel}.mp4"


def fil_klar(nyckel: str | None) -> bool:
    return giltig(nyckel) and fil(nyckel).is_file()


def finns_verktyg() -> bool:
    return os.path.isfile(YTDLP) and os.access(YTDLP, os.X_OK)


def info_fil(nyckel: str) -> Path:
    return MAPP / f"{nyckel}.json"


def info(nyckel: str | None) -> dict | None:
    if not giltig(nyckel):
        return None
    try:
        return json.loads(info_fil(nyckel).read_text())
    except (OSError, ValueError):
        return None


def markera(kort: list[dict]) -> None:
    """Sätter trailer_fil (och start och beskärning när filen är mätt) på korten."""
    for k in kort:
        k["trailer_fil"] = fil_klar(k.get("trailer"))
        i = info(k.get("trailer")) if k["trailer_fil"] else None
        if i:
            k["trailer_start"] = i.get("start")
            if i.get("crop") and i.get("storlek"):
                k["trailer_crop"] = [*i["crop"], *i["storlek"]]


def forbered(nycklar: list[str | None], namn: dict[str, str] | None = None) -> None:
    """Hämtar trailers i bakgrunden och städar efteråt. Väntar inte."""
    giltiga = [n for n in dict.fromkeys(nycklar) if giltig(n)]
    _aktuella.clear()
    _aktuella.update(giltiga)
    _ordning[:] = giltiga
    if namn:
        _namn.update({k: v for k, v in namn.items() if k in _aktuella})
    if not finns_verktyg():
        return
    nu = time.time()
    saknas = [
        n for n in giltiga
        if n not in _pagar and not fil(n).is_file() and nu - _misslyckad.get(n, 0) > NY_CHANS
    ]
    for n in saknas:
        _pagar.add(n)
    omata = [n for n in giltiga if n not in saknas and fil(n).is_file() and not info_fil(n).is_file()]
    t = asyncio.create_task(_omgang(saknas, omata))
    _uppgifter.add(t)
    t.add_done_callback(_uppgifter.discard)


def hamta_en(nyckel: str | None, namn: str | None = None) -> None:
    """Hämtar en trailer direkt, före kön (titelsidan). Väntar inte, och påverkar inte vad
    Utvalt och För dig visar."""
    if not giltig(nyckel):
        return
    assert nyckel is not None
    if namn:
        _namn[nyckel] = namn
    if nyckel in _titlar:
        _titlar.remove(nyckel)
    _titlar.insert(0, nyckel)
    del _titlar[MAX_TITLAR:]
    if (not finns_verktyg() or nyckel in _pagar or fil(nyckel).is_file()
            or time.time() - _misslyckad.get(nyckel, 0) <= NY_CHANS):
        return
    _pagar.add(nyckel)
    t = asyncio.create_task(_omgang([nyckel], forst=True))
    _uppgifter.add(t)
    t.add_done_callback(_uppgifter.discard)


def lage(nyckel: str | None) -> dict:
    """Läget för en trailer: klar (med start), laddas ner, eller inte."""
    if not giltig(nyckel):
        return {"klar": False, "hamtas": False}
    klar = fil_klar(nyckel)
    ut: dict = {"klar": klar, "hamtas": nyckel in _pagar}
    if klar:
        i = info(nyckel) or {}
        ut["start"] = i.get("start")
    return ut


async def _omgang(nycklar: list[str], omata: list[str] | None = None, forst: bool = False) -> None:
    global _sem
    if _sem is None:
        _sem = asyncio.Semaphore(SAMTIDIGT)
    try:
        await asyncio.gather(*(_hamta(n, forst) for n in nycklar), *(_mat(n) for n in omata or []))
    finally:
        try:
            stada()
        except Exception:  # noqa: BLE001 – städningen får aldrig fälla något annat
            log.exception("Städningen av trailers misslyckades")


class _Ingen:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *_: object) -> None:
        return None


async def _hamta(nyckel: str, forst: bool = False) -> None:
    """forst: väntar inte på kön (någon väntar på just den här, på titelsidan)."""
    assert _sem is not None
    async with (_Ingen() if forst else _sem):
        borjan = time.monotonic()
        try:
            MAPP.mkdir(parents=True, exist_ok=True)
            tmp = MAPP / f".tmp-{nyckel}"
            proc = await asyncio.create_subprocess_exec(
                YTDLP,
                "--js-runtimes", "node",
                "--no-playlist", "--no-progress", "--quiet", "--no-warnings",
                "--no-cache-dir", "--no-mtime", "--no-part",
                "-f", FORMAT,
                "--merge-output-format", "mp4",
                # Uppspelningen kan börja innan hela filen kommit.
                "--postprocessor-args", "ffmpeg:-movflags +faststart",
                "--max-filesize", "150M",
                "-o", f"{tmp}.%(ext)s",
                f"https://www.youtube.com/watch?v={nyckel}",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                _, fel = await asyncio.wait_for(proc.communicate(), TIDSGRANS)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                raise RuntimeError("tog för lång tid")
            klar = Path(f"{tmp}.mp4")
            if proc.returncode != 0 or not klar.is_file():
                raise RuntimeError((fel or b"").decode(errors="replace").strip()[-300:] or f"kod {proc.returncode}")
            os.replace(klar, fil(nyckel))
            _tid[nyckel] = round(time.monotonic() - borjan, 1)
            _misslyckad.pop(nyckel, None)
            _fel.pop(nyckel, None)
            await analysera(nyckel)
        except Exception as e:  # noqa: BLE001
            _misslyckad[nyckel] = time.time()
            _fel[nyckel] = str(e).removeprefix("ERROR: ")[:300]
            log.warning("Trailern %s gick inte att hämta: %s", nyckel, e)
            for rest in MAPP.glob(f".tmp-{nyckel}*"):
                rest.unlink(missing_ok=True)
        finally:
            _pagar.discard(nyckel)


# ── Mätning med ffmpeg ───────────────────────────────────────────────────────

_RE_CROP = re.compile(r"crop=(\d+):(\d+):(\d+):(\d+)")
_RE_STORLEK = re.compile(r"Video:.*?, (\d{2,5})x(\d{2,5})[ ,\[]")
_RE_SVART = re.compile(r"black_start:\s*([\d.]+)\s+black_end:\s*([\d.]+)")


def tolka_storlek(text: str) -> tuple[int, int] | None:
    m = _RE_STORLEK.search(text)
    return (int(m.group(1)), int(m.group(2))) if m else None


def tolka_crop(text: str, storlek: tuple[int, int] | None) -> list[int] | None:
    """Sista crop=-raden (cropdetect med reset=0 ger hela trailerns bildyta). Orimliga värden,
    till exempel en nästan helt mörk trailer, ger None (då beskärs inget)."""
    traffar = _RE_CROP.findall(text)
    if not traffar or not storlek:
        return None
    w, h, x, y = (int(v) for v in traffar[-1])
    W, H = storlek
    if w <= 0 or h <= 0 or x + w > W or y + h > H or w * h < 0.5 * W * H:
        return None
    if w >= W - 4 and h >= H - 4:
        return None  # inga kanter att ta bort
    return [x, y, w, h]


def tolka_svart(text: str) -> list[tuple[float, float]]:
    return [(float(a), float(b)) for a, b in _RE_SVART.findall(text)]


def valj_start(svart: list[tuple[float, float]], standard: float = STANDARD_START, tak: float = MAX_START) -> float:
    """Börja efter den sista svarta övergången inom de första sekunderna (efter bolagsloggorna)."""
    slut = [b for a, b in svart if b <= tak]
    return round(max(slut), 2) if slut else standard


async def _kor(*argv: str, tidsgrans: float = 120) -> str:
    proc = await asyncio.create_subprocess_exec(
        *argv, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
    )
    try:
        _, fel = await asyncio.wait_for(proc.communicate(), tidsgrans)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise RuntimeError("ffmpeg tog för lång tid")
    return (fel or b"").decode(errors="replace")


async def analysera(nyckel: str) -> dict | None:
    """Mäter bildytan och startpunkten och sparar dem i {nyckel}.json."""
    p = fil(nyckel)
    if not p.is_file():
        return None
    try:
        borjan = await _kor(FFMPEG, "-hide_banner", "-nostats", "-t", str(MAX_START + 2), "-i", str(p),
                            "-vf", "blackdetect=d=0.08:pix_th=0.10", "-an", "-f", "null", "-")
        start = valj_start(tolka_svart(borjan))
        # Kanterna mäts efter bolagsloggorna (en logga kan fylla hela bilden).
        kanter = await _kor(FFMPEG, "-hide_banner", "-nostats", "-ss", str(start + 0.5), "-skip_frame", "nokey",
                            "-i", str(p), "-vf", "cropdetect=limit=24:round=2:reset=0", "-an", "-f", "null", "-")
    except (OSError, RuntimeError) as e:
        log.warning("Trailern %s gick inte att mäta: %s", nyckel, e)
        return None
    storlek = tolka_storlek(kanter) or tolka_storlek(borjan)
    ut = {"start": start, "crop": tolka_crop(kanter, storlek), "storlek": list(storlek) if storlek else None}
    try:
        info_fil(nyckel).write_text(json.dumps(ut))
    except OSError:
        return None
    return ut


async def _mat(nyckel: str) -> None:
    assert _sem is not None
    async with _sem:
        await analysera(nyckel)


def stada(nu: float | None = None) -> list[str]:
    """Tar bort gamla och för många filer. Returnerar namnen på det som togs bort."""
    if not MAPP.is_dir():
        return []
    nu = time.time() if nu is None else nu
    borttagna: list[str] = []
    filer: list[tuple[float, int, Path]] = []
    for p in MAPP.iterdir():
        if not p.is_file():
            continue
        st = p.stat()
        if p.name.startswith(".tmp-"):
            if nu - st.st_mtime > HALV_ALDER and p.name[5:16] not in _pagar:
                p.unlink(missing_ok=True)
                borttagna.append(p.name)
            continue
        if p.suffix == ".json":
            if not fil(p.stem).is_file():
                p.unlink(missing_ok=True)
            continue
        if p.suffix != ".mp4":
            continue
        if p.stem not in _aktuella and p.stem not in _titlar and nu - st.st_mtime > MAX_ALDER:
            p.unlink(missing_ok=True)
            borttagna.append(p.name)
            continue
        filer.append((st.st_mtime, st.st_size, p))
    summa = sum(s for _, s, _ in filer)
    # För mycket: äldst först, det som inte visas före det som visas.
    for _, storlek, p in sorted(filer, key=lambda f: (f[2].stem in _aktuella, f[0])):
        if summa <= MAX_BYTES:
            break
        p.unlink(missing_ok=True)
        borttagna.append(p.name)
        summa -= storlek
    for j in MAPP.glob("*.json"):
        if not fil(j.stem).is_file():
            j.unlink(missing_ok=True)
    return borttagna


def status() -> dict:
    """Läget för trailerna som visas just nu (Inställningar, För dig · test)."""
    nu = time.time()
    rader = []
    for n in [*_ordning, *(t for t in _titlar if t not in _ordning)]:
        p = fil(n)
        if p.is_file():
            lage = "klar"
        elif n in _pagar:
            lage = "hamtas"
        elif n in _misslyckad:
            lage = "fel"
        else:
            lage = "vantar"
        rad = {"nyckel": n, "namn": _namn.get(n, n), "lage": lage}
        if lage == "klar":
            rad["mb"] = round(p.stat().st_size / 1024**2, 1)
            if n in _tid:
                rad["sek"] = _tid[n]
        if lage == "fel":
            rad["fel"] = _fel.get(n, "")
            rad["nytt_forsok_min"] = max(0, round((_misslyckad[n] + NY_CHANS - nu) / 60))
        rader.append(rad)
    mapp_mb = round(sum(p.stat().st_size for p in MAPP.glob("*.mp4")) / 1024**2) if MAPP.is_dir() else 0
    return {"verktyg": finns_verktyg(), "mapp_mb": mapp_mb, "tak_mb": round(MAX_BYTES / 1024**2), "trailers": rader}


@router.get("/trailerfil-status")
async def trailerfil_status(current_user: User = Depends(get_current_user_or_api_key)):
    return status()


@router.get("/trailerfil-lage/{nyckel}")
async def trailerfil_lage(nyckel: str, current_user: User = Depends(get_current_user_or_api_key)):
    return lage(nyckel)


@router.get("/trailerfil/{namn}")
async def trailerfil(namn: str, current_user: User = Depends(get_current_user_or_api_key)):
    nyckel = namn.removesuffix(".mp4")
    if not giltig(nyckel):
        raise HTTPException(status_code=404)
    p = fil(nyckel)
    if not p.is_file():
        raise HTTPException(status_code=404)
    try:
        os.utime(p)  # används: räknas som ny vid städningen
    except OSError:
        pass
    return FileResponse(p, media_type="video/mp4", headers={"Cache-Control": "private, max-age=86400"})
