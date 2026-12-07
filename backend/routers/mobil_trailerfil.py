"""Scrob Mobil – trailers som egna videofiler (fork-egen fil, glenninja/scrob grenen mobil).

YouTubes inbäddade spelare visar alltid titel, logga och knappar. Här hämtar servern i stället
trailern som en mp4 med yt-dlp, så att appen kan spela den i Safaris egen <video> utan YouTubes UI.

- forbered(nycklar): hämtar de trailers som visas i Utvalt och För dig i bakgrunden (två åt gången).
- GET /mobil/trailerfil/{nyckel}.mp4: filen (med Range), eller 404 om den inte är hämtad än.
- Städning efter varje omgång: filer som inte längre visas tas bort efter MAX_ALDER, och
  mappen hålls under MAX_BYTES (äldst först). Halvfärdiga filer tas bort efter en timme.

Appen använder filen bara när kortet säger att den finns (fil_klar), annars YouTube som förut.
"""
from __future__ import annotations

import asyncio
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


def giltig(nyckel: str | None) -> bool:
    return bool(nyckel) and bool(NYCKEL.match(nyckel))


def fil(nyckel: str) -> Path:
    return MAPP / f"{nyckel}.mp4"


def fil_klar(nyckel: str | None) -> bool:
    return giltig(nyckel) and fil(nyckel).is_file()


def finns_verktyg() -> bool:
    return os.path.isfile(YTDLP) and os.access(YTDLP, os.X_OK)


def markera(kort: list[dict]) -> None:
    """Sätter trailer_fil på kort vars trailer redan är hämtad."""
    for k in kort:
        k["trailer_fil"] = fil_klar(k.get("trailer"))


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
    t = asyncio.create_task(_omgang(saknas))
    _uppgifter.add(t)
    t.add_done_callback(_uppgifter.discard)


async def _omgang(nycklar: list[str]) -> None:
    global _sem
    if _sem is None:
        _sem = asyncio.Semaphore(SAMTIDIGT)
    try:
        await asyncio.gather(*(_hamta(n) for n in nycklar))
    finally:
        try:
            stada()
        except Exception:  # noqa: BLE001 – städningen får aldrig fälla något annat
            log.exception("Städningen av trailers misslyckades")


async def _hamta(nyckel: str) -> None:
    assert _sem is not None
    async with _sem:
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
            _misslyckad.pop(nyckel, None)
            _fel.pop(nyckel, None)
        except Exception as e:  # noqa: BLE001
            _misslyckad[nyckel] = time.time()
            _fel[nyckel] = str(e).removeprefix("ERROR: ")[:300]
            log.warning("Trailern %s gick inte att hämta: %s", nyckel, e)
            for rest in MAPP.glob(f".tmp-{nyckel}*"):
                rest.unlink(missing_ok=True)
        finally:
            _pagar.discard(nyckel)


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
        if p.suffix != ".mp4":
            continue
        if p.stem not in _aktuella and nu - st.st_mtime > MAX_ALDER:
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
    return borttagna


def status() -> dict:
    """Läget för trailerna som visas just nu (Inställningar, För dig · test)."""
    nu = time.time()
    rader = []
    for n in _ordning:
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
        if lage == "fel":
            rad["fel"] = _fel.get(n, "")
            rad["nytt_forsok_min"] = max(0, round((_misslyckad[n] + NY_CHANS - nu) / 60))
        rader.append(rad)
    mapp_mb = round(sum(p.stat().st_size for p in MAPP.glob("*.mp4")) / 1024**2) if MAPP.is_dir() else 0
    return {"verktyg": finns_verktyg(), "mapp_mb": mapp_mb, "tak_mb": round(MAX_BYTES / 1024**2), "trailers": rader}


@router.get("/trailerfil-status")
async def trailerfil_status(current_user: User = Depends(get_current_user_or_api_key)):
    return status()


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
