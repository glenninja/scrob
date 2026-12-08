"""Scrob Mobil – begäran till Radarr och Sonarr (B1–B3, fas 2). Fork-egen fil.

Ersätter Seerr för en enda användare:

- GET  /mobil/begaran/{film|serie}/{tmdb_id}: allt panelen behöver, dvs.
  kvalitetsprofiler, rotmappar, förval (mitt senaste val), säsonger och status.
- GET  /mobil/begaran/{film|serie}/{tmdb_id}/status: bara status (B3), för
  titelsidans huvudknapp. Begärd, Väntar på release, Hämtas (procent, tid kvar)
  eller Klar.
- POST /mobil/begaran: lägg till i Radarr/Sonarr, eller bevaka fler säsonger av
  en serie som redan finns där. Startar sökningen direkt.
- DELETE /mobil/begaran/{film|serie}/{tmdb_id}: ångra en begäran som inget har
  laddats ner för än (princip 6, B4).

Mitt senaste val sparas i user_settings.preferences["mobil"]["begaran"], så att
inga egna migrationer behövs.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Literal, Optional

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from db import get_db
from dependencies import get_current_user_or_api_key
from models.users import User, UserSettings

logger = logging.getLogger(__name__)
router = APIRouter()

TIDSGRANS = httpx.Timeout(8.0, connect=3.0)


# ── Ren logik (testas i tests/test_mobil_begaran.py) ─────────────────────────

def tid_kvar(timeleft: str | None) -> str | None:
    """Radarr/Sonarrs "1.02:03:04" eller "00:12:30" som "1 d 2 h", "12 min"."""
    if not timeleft:
        return None
    dagar = 0
    resten = timeleft
    if "." in timeleft.split(":")[0]:
        d, resten = timeleft.split(".", 1)
        dagar = int(d) if d.isdigit() else 0
    delar = resten.split(":")
    if len(delar) < 2 or not all(x.isdigit() for x in delar[:2]):
        return None
    h, m = int(delar[0]), int(delar[1])
    if dagar:
        return f"{dagar} d {h} h" if h else f"{dagar} d"
    if h:
        return f"{h} h {m} min" if m else f"{h} h"
    return f"{max(m, 1)} min"


def _procent(poster: list[dict]) -> int | None:
    storlek = sum(float(p.get("size") or 0) for p in poster)
    kvar = sum(float(p.get("sizeleft") or 0) for p in poster)
    if storlek <= 0:
        return None
    return max(0, min(100, int((storlek - kvar) * 100 / storlek)))


def _hamtas(poster: list[dict]) -> dict:
    # Längst tid kvar avgör när allt är klart.
    tider = [p.get("timeleft") for p in poster if p.get("timeleft")]
    return {"steg": "hamtas", "procent": _procent(poster), "kvar": tid_kvar(max(tider) if tider else None)}


def film_status(film: dict | None, ko_poster: list[dict]) -> dict:
    """B3 för en film i Radarr. film är Radarrs post, eller None om den saknas."""
    if not film or not film.get("id"):
        return {"steg": "ingen"}
    if film.get("hasFile"):
        return {"steg": "klar"}
    if ko_poster:
        return _hamtas(ko_poster)
    if not film.get("monitored"):
        return {"steg": "ingen"}
    if not film.get("isAvailable"):
        return {"steg": "vantar"}
    return {"steg": "begard"}


def serie_status(serie: dict | None, ko_poster: list[dict]) -> dict:
    """B3 för en serie i Sonarr. Räknar bara bevakade avsnitt som sänts."""
    if not serie or not serie.get("id"):
        return {"steg": "ingen"}
    if ko_poster:
        return _hamtas(ko_poster)
    stat = serie.get("statistics") or {}
    filer = int(stat.get("episodeFileCount") or 0)
    avsnitt = int(stat.get("episodeCount") or 0)
    bevakade = [s for s in serie.get("seasons") or [] if s.get("monitored") and s.get("seasonNumber")]
    if avsnitt and filer >= avsnitt:
        return {"steg": "klar"}
    if not serie.get("monitored") or (not bevakade and not avsnitt):
        # Finns i Sonarr men inget bevakas: som om den inte var begärd.
        return {"steg": "klar"} if filer else {"steg": "ingen"}
    if not avsnitt:
        return {"steg": "vantar"}
    return {"steg": "begard"}


def sasonger_fran_sonarr(seasons: list[dict]) -> list[dict]:
    """Sonarrs säsonger (utan specialavsnitt) som panelen visar dem."""
    ut = []
    for s in sorted(seasons or [], key=lambda x: x.get("seasonNumber") or 0):
        n = s.get("seasonNumber")
        if not n:
            continue
        stat = s.get("statistics") or {}
        ut.append({
            "nummer": n,
            "bevakad": bool(s.get("monitored")),
            "filer": int(stat.get("episodeFileCount") or 0),
            "avsnitt": int(stat.get("totalEpisodeCount") or 0),
        })
    return ut


def valda_sasonger(alla: list[int], val: str, valda: list[int] | None, redan: set[int] | None = None) -> set[int]:
    """Vilka säsonger som ska bevakas efter begäran. redan = de som redan bevakas
    (en begäran tar aldrig bort bevakning)."""
    redan = set(redan or ())
    if val == "alla":
        return redan | {n for n in alla if n > 0}
    if val == "kommande":
        return redan
    return redan | ({int(n) for n in (valda or [])} & set(alla))


def bevaka_nya(val: str) -> str:
    """Sonarrs monitorNewItems: kommande säsonger bevakas utom när jag valt vissa."""
    return "none" if val == "valda" else "all"


def forval(sparat: dict | None, profiler: list[dict], rotmappar: list[dict],
           standard_profil: Any, standard_rot: Any) -> dict:
    """B2: mitt senaste val om det fortfarande finns, annars inställningens
    standard, annars det första Radarr/Sonarr har."""
    sparat = sparat or {}
    pid = {p["id"] for p in profiler}
    rot = {r["sokvag"] for r in rotmappar}

    def forsta(*kandidater, giltiga):
        for k in kandidater:
            if k is not None and k in giltiga:
                return k
        return None

    profil = forsta(sparat.get("profil"), _int(standard_profil), giltiga=pid)
    rotmapp = forsta(sparat.get("rotmapp"), standard_rot, giltiga=rot)
    return {
        "profil": profil if profil is not None else (profiler[0]["id"] if profiler else None),
        "rotmapp": rotmapp if rotmapp is not None else (rotmappar[0]["sokvag"] if rotmappar else None),
        "sasonger": sparat.get("sasonger") if sparat.get("sasonger") in ("alla", "kommande", "valda") else "alla",
    }


def _int(v: Any) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def profiler_ut(raa: list[dict]) -> list[dict]:
    return [{"id": p["id"], "namn": p.get("name") or str(p["id"])} for p in raa if isinstance(p.get("id"), int)]


def rotmappar_ut(raa: list[dict]) -> list[dict]:
    ut = []
    for r in raa:
        if not r.get("path"):
            continue
        ledigt = r.get("freeSpace")
        ut.append({"sokvag": r["path"], "ledigt_gb": int(ledigt / 1e9) if isinstance(ledigt, (int, float)) else None})
    return ut


# ── Radarr och Sonarr ────────────────────────────────────────────────────────

class Arr:
    """En Radarr- eller Sonarr-server med url, nyckel och standardval."""

    def __init__(self, namn: str, url: str, token: str, profil: Any, rot: Any, kalla: Any):
        self.namn = namn
        self.url = url.rstrip("/")
        self.token = token
        self.profil = profil
        self.rot = rot
        self.kalla = kalla  # inställningsraden konfigurationen kom från

    async def get(self, klient: httpx.AsyncClient, vag: str, **params) -> Any:
        r = await klient.get(f"{self.url}/api/v3/{vag}", headers={"X-Api-Key": self.token}, params=params or None)
        r.raise_for_status()
        return r.json()

    async def skicka(self, klient: httpx.AsyncClient, metod: str, vag: str, json: Any = None, **params) -> Any:
        r = await klient.request(metod, f"{self.url}/api/v3/{vag}", headers={"X-Api-Key": self.token},
                                 json=json, params=params or None)
        r.raise_for_status()
        return r.json() if r.content else None


def _klient() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=TIDSGRANS, follow_redirects=False)


async def _installningar(db: AsyncSession, user_id: int) -> Optional[UserSettings]:
    return (await db.execute(select(UserSettings).where(UserSettings.user_id == user_id))).scalar_one_or_none()


async def _arr(db: AsyncSession, user: User, typ: str) -> tuple[Optional[Arr], Optional[UserSettings]]:
    """Radarr (film) eller Sonarr (serie): mina egna inställningar först, sedan
    de globala. Bara url och nyckel krävs; profil och rotmapp väljs i panelen."""
    from routers.media import _get_global_settings
    settings = await _installningar(db, user.id)
    gs = await _get_global_settings(db)
    pre = "radarr" if typ == "film" else "sonarr"
    for k in (settings, gs):
        if k is not None and getattr(k, f"{pre}_url", None) and getattr(k, f"{pre}_token", None):
            arr = Arr("Radarr" if typ == "film" else "Sonarr", getattr(k, f"{pre}_url"), getattr(k, f"{pre}_token"),
                      getattr(k, f"{pre}_quality_profile", None), getattr(k, f"{pre}_root_folder", None), k)
            return arr, settings
    return None, settings


async def _tvdb_id(db: AsyncSession, user_id: int, tmdb_id: int) -> int | None:
    from core import tmdb
    from models.show import Show
    from routers.media import get_user_tmdb_key
    rad = (await db.execute(select(Show).where(Show.tmdb_id == tmdb_id))).scalar_one_or_none()
    if rad and rad.tmdb_data:
        tv = (rad.tmdb_data.get("external_ids") or {}).get("tvdb_id")
        if tv:
            return int(tv)
    nyckel = await get_user_tmdb_key(db, user_id)
    ext = await tmdb.get_external_ids(tmdb_id, "tv", api_key=nyckel)
    tv = (ext or {}).get("tvdb_id")
    return int(tv) if tv else None


async def _film(arr: Arr, klient: httpx.AsyncClient, tmdb_id: int) -> dict | None:
    lista = await arr.get(klient, "movie", tmdbId=tmdb_id)
    return lista[0] if isinstance(lista, list) and lista else None


async def _serie(arr: Arr, klient: httpx.AsyncClient, tvdb_id: int) -> dict | None:
    lista = await arr.get(klient, "series", tvdbId=tvdb_id)
    return lista[0] if isinstance(lista, list) and lista else None


async def _ko(arr: Arr, klient: httpx.AsyncClient, falt: str, id_: int) -> list[dict]:
    try:
        poster = await arr.get(klient, "queue/details", **{falt: id_})
    except Exception as e:
        logger.warning("[mobil] %s kö kunde inte läsas: %s", arr.namn, e)
        return []
    return [p for p in poster if isinstance(p, dict)] if isinstance(poster, list) else []


async def _status(arr: Arr, klient: httpx.AsyncClient, typ: str, tmdb_id: int, tvdb_id: int | None) -> tuple[dict, dict | None]:
    """(status, Radarr/Sonarrs post) för titeln."""
    if typ == "film":
        film = await _film(arr, klient, tmdb_id)
        ko = await _ko(arr, klient, "movieId", film["id"]) if film and film.get("id") else []
        return film_status(film, ko), film
    if not tvdb_id:
        return {"steg": "ingen"}, None
    serie = await _serie(arr, klient, tvdb_id)
    ko = await _ko(arr, klient, "seriesId", serie["id"]) if serie and serie.get("id") else []
    return serie_status(serie, ko), serie


def _rensa_cache() -> None:
    """Upstreams bibliotekscache (is_monitored) och Hems cache ska se ändringen direkt."""
    from core import mobil_kallor, radarr, sonarr
    radarr._LIBRARY_CACHE.clear()
    sonarr._LIBRARY_CACHE.clear()
    mobil_kallor._CACHE.clear()


def _kolla_typ(typ: str) -> None:
    if typ not in ("film", "serie"):
        raise HTTPException(status_code=400, detail="typ ska vara film eller serie")


def _far_begara(user: User, arr: Arr, settings: Optional[UserSettings]) -> None:
    # Upstream låter bara administratören välja profil och rotmapp på serverns
    # gemensamma Radarr/Sonarr. Egna inställningar får man alltid använda.
    if arr.kalla is not settings and not user.is_admin:
        raise HTTPException(status_code=403, detail="Bara administratören kan begära via serverns Radarr och Sonarr")


# ── Endpoints ────────────────────────────────────────────────────────────────

@router.get("/begaran/{typ}/{tmdb_id}/status")
async def begaran_status(
    typ: str,
    tmdb_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    _kolla_typ(typ)
    arr, _ = await _arr(db, current_user, typ)
    if not arr:
        return {"konfigurerad": False, "status": {"steg": "ingen"}}
    tvdb = await _tvdb_id(db, current_user.id, tmdb_id) if typ == "serie" else None
    try:
        async with _klient() as k:
            status, _ = await _status(arr, k, typ, tmdb_id, tvdb)
    except Exception as e:
        logger.warning("[mobil] %s svarade inte: %s", arr.namn, e)
        return {"konfigurerad": True, "nare": False, "status": {"steg": "ingen"}}
    return {"konfigurerad": True, "nare": True, "status": status}


@router.get("/begaran/{typ}/{tmdb_id}")
async def begaran_panel(
    typ: str,
    tmdb_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    _kolla_typ(typ)
    arr, settings = await _arr(db, current_user, typ)
    if not arr:
        return {"konfigurerad": False, "tjanst": "Radarr" if typ == "film" else "Sonarr"}
    tvdb = await _tvdb_id(db, current_user.id, tmdb_id) if typ == "serie" else None
    if typ == "serie" and not tvdb:
        raise HTTPException(status_code=404, detail="Serien finns inte hos TheTVDB, så Sonarr kan inte lägga till den")

    try:
        async with _klient() as k:
            (status, post), profiler, rotmappar = await asyncio.gather(
                _status(arr, k, typ, tmdb_id, tvdb),
                arr.get(k, "qualityprofile"),
                arr.get(k, "rootfolder"),
            )
            sasonger: list[dict] = []
            if typ == "serie":
                if post and post.get("id"):
                    sasonger = sasonger_fran_sonarr(post.get("seasons") or [])
                else:
                    hittade = await arr.get(k, "series/lookup", term=f"tvdb:{tvdb}")
                    if hittade:
                        sasonger = [{**s, "bevakad": False} for s in sasonger_fran_sonarr(hittade[0].get("seasons") or [])]
    except httpx.HTTPStatusError as e:
        code = e.response.status_code
        raise HTTPException(status_code=502, detail=f"{arr.namn} svarade {code}" + (" – fel API-nyckel?" if code == 401 else ""))
    except Exception:
        raise HTTPException(status_code=502, detail=f"{arr.namn} svarar inte")

    p = profiler_ut(profiler or [])
    r = rotmappar_ut(rotmappar or [])
    sparat = (((settings.preferences or {}) if settings else {}).get("mobil") or {}).get("begaran", {}).get(typ)
    return {
        "konfigurerad": True,
        "tjanst": arr.namn,
        "finns": bool(post and post.get("id")),
        "status": status,
        "profiler": p,
        "rotmappar": r,
        "forval": forval(sparat, p, r, arr.profil, arr.rot),
        "sasonger": sasonger,
    }


class BegaranIn(BaseModel):
    typ: Literal["film", "serie"]
    tmdb_id: int = Field(..., gt=0)
    profil: int
    rotmapp: str = Field(..., min_length=1, max_length=500)
    sasonger: Literal["alla", "kommande", "valda"] = "alla"
    valda: list[int] = Field(default_factory=list, max_length=200)


def _spara_val(settings: UserSettings, body: BegaranIn) -> None:
    prefs = dict(settings.preferences or {})
    mobil = dict(prefs.get("mobil") or {})
    begaran = dict(mobil.get("begaran") or {})
    val = {"profil": body.profil, "rotmapp": body.rotmapp}
    if body.typ == "serie":
        val["sasonger"] = body.sasonger
    begaran[body.typ] = val
    mobil["begaran"] = begaran
    prefs["mobil"] = mobil
    settings.preferences = prefs
    flag_modified(settings, "preferences")


@router.post("/begaran")
async def begar(
    body: BegaranIn,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    arr, settings = await _arr(db, current_user, body.typ)
    if not arr:
        raise HTTPException(status_code=400, detail=f"{'Radarr' if body.typ == 'film' else 'Sonarr'} är inte inställt")
    _far_begara(current_user, arr, settings)
    tvdb = await _tvdb_id(db, current_user.id, body.tmdb_id) if body.typ == "serie" else None
    if body.typ == "serie" and not tvdb:
        raise HTTPException(status_code=404, detail="Serien finns inte hos TheTVDB, så Sonarr kan inte lägga till den")

    ny = False
    try:
        async with _klient() as k:
            profiler, rotmappar = await asyncio.gather(arr.get(k, "qualityprofile"), arr.get(k, "rootfolder"))
            if body.profil not in {p["id"] for p in profiler_ut(profiler)}:
                raise HTTPException(status_code=400, detail="Kvalitetsprofilen finns inte")
            if body.rotmapp not in {r["sokvag"] for r in rotmappar_ut(rotmappar)}:
                raise HTTPException(status_code=400, detail="Mappen finns inte")

            if body.typ == "film":
                ny = await _begar_film(arr, k, body)
            else:
                ny = await _begar_serie(arr, k, body, tvdb)
            _rensa_cache()
            status, _ = await _status(arr, k, body.typ, body.tmdb_id, tvdb)
    except HTTPException:
        raise
    except httpx.HTTPStatusError as e:
        text = e.response.text[:300]
        logger.warning("[mobil] %s nekade begäran: %s %s", arr.namn, e.response.status_code, text)
        raise HTTPException(status_code=502, detail=f"{arr.namn} sa nej ({e.response.status_code})")
    except Exception as e:
        logger.warning("[mobil] begäran till %s misslyckades: %s", arr.namn, e)
        raise HTTPException(status_code=502, detail=f"{arr.namn} svarar inte")

    if settings is not None:
        _spara_val(settings, body)
        from routers.mobil_push import lagg_till_begart  # så att jag får en notis när det är nedladdat
        prefs = dict(settings.preferences or {})
        mobil = dict(prefs.get("mobil") or {})
        lagg_till_begart(mobil, body.typ, body.tmdb_id, tvdb)
        prefs["mobil"] = mobil
        settings.preferences = prefs
        flag_modified(settings, "preferences")
        await db.commit()
    return {"ny": ny, "status": status}


async def _begar_film(arr: Arr, k: httpx.AsyncClient, body: BegaranIn) -> bool:
    film = await _film(arr, k, body.tmdb_id)
    if film and film.get("id"):
        # Finns redan: bevaka och sök igen (till exempel om den tagits bort ur bevakningen).
        if not film.get("monitored") or film.get("qualityProfileId") != body.profil:
            await arr.skicka(k, "PUT", f"movie/{film['id']}", json={**film, "monitored": True, "qualityProfileId": body.profil})
        if not film.get("hasFile"):
            await arr.skicka(k, "POST", "command", json={"name": "MoviesSearch", "movieIds": [film["id"]]})
        return False
    hittade = await arr.get(k, "movie/lookup/tmdb", tmdbId=body.tmdb_id)
    if not hittade:
        raise HTTPException(status_code=404, detail="Radarr hittar inte filmen")
    post = hittade[0] if isinstance(hittade, list) else hittade
    tags = (getattr(arr.kalla, "radarr_tags", None) or [])
    await arr.skicka(k, "POST", "movie", json={
        **post,
        "rootFolderPath": body.rotmapp,
        "qualityProfileId": body.profil,
        "monitored": True,
        "minimumAvailability": post.get("minimumAvailability") or "released",
        "tags": tags,
        "addOptions": {"searchForMovie": True},
    })
    return True


async def _begar_serie(arr: Arr, k: httpx.AsyncClient, body: BegaranIn, tvdb: int) -> bool:
    serie = await _serie(arr, k, tvdb)
    if serie and serie.get("id"):
        alla = [s["seasonNumber"] for s in serie.get("seasons") or [] if s.get("seasonNumber")]
        redan = {s["seasonNumber"] for s in serie.get("seasons") or [] if s.get("monitored") and s.get("seasonNumber")}
        if not serie.get("monitored"):
            redan = set()
        bevaka = valda_sasonger(alla, body.sasonger, body.valda, redan)
        nya = sorted(bevaka - redan)
        uppdaterad = {
            **serie,
            "monitored": True,
            "qualityProfileId": body.profil,
            "seasons": [{**s, "monitored": (s.get("seasonNumber") in bevaka) if s.get("seasonNumber") else s.get("monitored", False)}
                        for s in serie.get("seasons") or []],
        }
        if body.sasonger != "valda":
            uppdaterad["monitorNewItems"] = "all"
        await arr.skicka(k, "PUT", f"series/{serie['id']}", json=uppdaterad)
        for n in nya:
            await arr.skicka(k, "POST", "command", json={"name": "SeasonSearch", "seriesId": serie["id"], "seasonNumber": n})
        return False

    hittade = await arr.get(k, "series/lookup", term=f"tvdb:{tvdb}")
    if not hittade:
        raise HTTPException(status_code=404, detail="Sonarr hittar inte serien")
    post = dict(hittade[0])
    alla = [s["seasonNumber"] for s in post.get("seasons") or [] if s.get("seasonNumber")]
    bevaka = valda_sasonger(alla, body.sasonger, body.valda)
    if "languageProfileId" in post and not post["languageProfileId"]:
        # Sonarr v3: lookup ger 0, som inte går att lägga till med.
        try:
            lp = await arr.get(k, "languageprofile")
            if lp:
                post["languageProfileId"] = lp[0]["id"]
        except Exception:
            pass
    kalla = arr.kalla
    await arr.skicka(k, "POST", "series", json={
        **post,
        "rootFolderPath": body.rotmapp,
        "qualityProfileId": body.profil,
        "seasonFolder": getattr(kalla, "sonarr_season_folder", True) if getattr(kalla, "sonarr_season_folder", None) is not None else True,
        "tags": getattr(kalla, "sonarr_tags", None) or [],
        "monitored": True,
        "monitorNewItems": bevaka_nya(body.sasonger),
        "seasons": [{**s, "monitored": s.get("seasonNumber") in bevaka} for s in post.get("seasons") or []],
        "addOptions": {"searchForMissingEpisodes": bool(bevaka)},
    })
    return True


@router.delete("/begaran/{typ}/{tmdb_id}")
async def angra_begaran(
    typ: str,
    tmdb_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    """Tar bort titeln ur Radarr/Sonarr, men bara om inget har laddats ner."""
    _kolla_typ(typ)
    arr, settings = await _arr(db, current_user, typ)
    if not arr:
        raise HTTPException(status_code=400, detail="Inte inställt")
    _far_begara(current_user, arr, settings)
    tvdb = await _tvdb_id(db, current_user.id, tmdb_id) if typ == "serie" else None
    async with _klient() as k:
        if typ == "film":
            post = await _film(arr, k, tmdb_id)
            if not post or not post.get("id"):
                return {"borttagen": False}
            if post.get("hasFile") or await _ko(arr, k, "movieId", post["id"]):
                raise HTTPException(status_code=409, detail="Filmen laddas redan ner och kan inte ångras")
            await arr.skicka(k, "DELETE", f"movie/{post['id']}", deleteFiles="false", addImportExclusion="false")
        else:
            post = await _serie(arr, k, tvdb) if tvdb else None
            if not post or not post.get("id"):
                return {"borttagen": False}
            if int((post.get("statistics") or {}).get("episodeFileCount") or 0) or await _ko(arr, k, "seriesId", post["id"]):
                raise HTTPException(status_code=409, detail="Serien har redan avsnitt och kan inte ångras")
            await arr.skicka(k, "DELETE", f"series/{post['id']}", deleteFiles="false", addImportListExclusion="false")
    _rensa_cache()
    return {"borttagen": True}
