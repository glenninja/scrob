"""Scrob Mobile – requests to Radarr and Sonarr (B1–B3, phase 2). Fork-only file.

Replaces Seerr for a single user:

- GET  /mobile/requests/{movie|series}/{tmdb_id}: everything the panel needs, i.e.
  quality profiles, root folders, defaults (my latest choice), seasons and status.
- GET  /mobile/requests/{movie|series}/{tmdb_id}/status: only the status (B3), for
  the title page's main button. Requested, Waiting for release, Downloading
  (percent, time left) or Downloaded.
- POST /mobile/requests: add to Radarr/Sonarr, or monitor more seasons of a
  series that is already there. Starts the search right away.
- DELETE /mobile/requests/{movie|series}/{tmdb_id}: undo a request that nothing has
  been downloaded for yet (principle 6, B4).

My latest choice is stored in user_settings.preferences["mobile"]["request_defaults"],
so that no migrations of our own are needed.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.mobile_i18n import language_of, pick, user_language
from core.mobile_sources import percent
from db import get_db
from dependencies import get_current_user_or_api_key
from models.users import User, UserSettings
from routers.mobile_home import _read_mobile, _settings, _write_mobile
from routers.mobile_push import add_requested

logger = logging.getLogger(__name__)
router = APIRouter()

TIMEOUT = httpx.Timeout(8.0, connect=3.0)


# ── Pure logic (tested in tests/test_mobile_requests.py) ─────────────────────

def time_left(timeleft: str | None) -> str | None:
    """Radarr/Sonarr's "1.02:03:04" or "00:12:30" as "1 d 2 h", "12 min"."""
    if not timeleft:
        return None
    days = 0
    rest = timeleft
    if "." in timeleft.split(":")[0]:
        d, rest = timeleft.split(".", 1)
        days = int(d) if d.isdigit() else 0
    parts = rest.split(":")
    if len(parts) < 2 or not all(x.isdigit() for x in parts[:2]):
        return None
    h, m = int(parts[0]), int(parts[1])
    if days:
        return f"{days} d {h} h" if h else f"{days} d"
    if h:
        return f"{h} h {m} min" if m else f"{h} h"
    return f"{max(m, 1)} min"


def _percent(records: list[dict]) -> int | None:
    size = sum(float(p.get("size") or 0) for p in records)
    left = sum(float(p.get("sizeleft") or 0) for p in records)
    return percent(size, left)


def _downloading(records: list[dict]) -> dict:
    # The longest time left decides when everything is done.
    times = [p.get("timeleft") for p in records if p.get("timeleft")]
    return {"stage": "downloading", "percent": _percent(records), "time_left": time_left(max(times) if times else None)}


def movie_status(movie: dict | None, queue_records: list[dict]) -> dict:
    """B3 for a movie in Radarr. movie is Radarr's record, or None if it is missing."""
    if not movie or not movie.get("id"):
        return {"stage": "none"}
    if movie.get("hasFile"):
        return {"stage": "downloaded"}
    if queue_records:
        return _downloading(queue_records)
    if not movie.get("monitored"):
        return {"stage": "none"}
    if not movie.get("isAvailable"):
        return {"stage": "waiting"}
    return {"stage": "requested"}


def series_status(series: dict | None, queue_records: list[dict]) -> dict:
    """B3 for a series in Sonarr. Only counts monitored episodes that have aired."""
    if not series or not series.get("id"):
        return {"stage": "none"}
    if queue_records:
        return _downloading(queue_records)
    stat = series.get("statistics") or {}
    files = int(stat.get("episodeFileCount") or 0)
    episodes = int(stat.get("episodeCount") or 0)
    monitored = [s for s in series.get("seasons") or [] if s.get("monitored") and s.get("seasonNumber")]
    if episodes and files >= episodes:
        return {"stage": "downloaded"}
    if not series.get("monitored") or (not monitored and not episodes):
        # In Sonarr but nothing is monitored: as if it had not been requested.
        return {"stage": "downloaded"} if files else {"stage": "none"}
    if not episodes:
        return {"stage": "waiting"}
    return {"stage": "requested"}


def seasons_from_sonarr(seasons: list[dict]) -> list[dict]:
    """Sonarr's seasons (without specials) as the panel shows them."""
    out = []
    for s in sorted(seasons or [], key=lambda x: x.get("seasonNumber") or 0):
        n = s.get("seasonNumber")
        if not n:
            continue
        stat = s.get("statistics") or {}
        out.append({
            "number": n,
            "monitored": bool(s.get("monitored")),
            "files": int(stat.get("episodeFileCount") or 0),
            "episodes": int(stat.get("totalEpisodeCount") or 0),
        })
    return out


def selected_seasons(all_: list[int], choice: str, selected: list[int] | None, already: set[int] | None = None) -> set[int]:
    """Which seasons should be monitored after the request. already = those already
    monitored (a request never removes monitoring)."""
    already = set(already or ())
    if choice == "all":
        return already | {n for n in all_ if n > 0}
    if choice == "future":
        return already
    return already | ({int(n) for n in (selected or [])} & set(all_))


def monitor_new_items(choice: str) -> str:
    """Sonarr's monitorNewItems: future seasons are monitored except when I picked specific ones."""
    return "none" if choice == "selected" else "all"


def defaults(saved: dict | None, profiles: list[dict], root_folders: list[dict],
             default_profile: Any, default_root: Any) -> dict:
    """B2: my latest choice if it still exists, otherwise the setting's
    default, otherwise the first one Radarr/Sonarr has."""
    saved = saved or {}
    seasons = saved.get("seasons")
    return {
        "profile": _first_valid((saved.get("profile"), _int(default_profile)), [p["id"] for p in profiles]),
        "root_folder": _first_valid((saved.get("root_folder"), default_root), [r["path"] for r in root_folders]),
        "seasons": seasons if seasons in ("all", "future", "selected") else "all",
    }


def _first_valid(candidates: tuple, valid: list) -> Any:
    """The first candidate found among valid, otherwise the first valid one (None if there are none)."""
    present = set(valid)
    for k in candidates:
        if k is not None and k in present:
            return k
    return valid[0] if valid else None


def _int(v: Any) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def profiles_out(raw: list[dict]) -> list[dict]:
    return [{"id": p["id"], "name": p.get("name") or str(p["id"])} for p in raw if isinstance(p.get("id"), int)]


def root_folders_out(raw: list[dict]) -> list[dict]:
    out = []
    for r in raw:
        if not r.get("path"):
            continue
        free = r.get("freeSpace")
        out.append({"path": r["path"], "free_gb": int(free / 1e9) if isinstance(free, (int, float)) else None})
    return out


# ── Radarr and Sonarr ────────────────────────────────────────────────────────

class Arr:
    """A Radarr or Sonarr server with url, key and default choices."""

    def __init__(self, name: str, url: str, token: str, profile: Any, root: Any, origin: Any):
        self.name = name
        self.url = url.rstrip("/")
        self.token = token
        self.profile = profile
        self.root = root
        self.origin = origin  # the settings row the configuration came from

    async def get(self, client: httpx.AsyncClient, path: str, **params) -> Any:
        r = await client.get(f"{self.url}/api/v3/{path}", headers={"X-Api-Key": self.token}, params=params or None)
        r.raise_for_status()
        return r.json()

    async def send(self, client: httpx.AsyncClient, method: str, path: str, json: Any = None, **params) -> Any:
        r = await client.request(method, f"{self.url}/api/v3/{path}", headers={"X-Api-Key": self.token},
                                 json=json, params=params or None)
        r.raise_for_status()
        return r.json() if r.content else None


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False)


def _service_name(type_: str) -> str:
    return "Radarr" if type_ == "movie" else "Sonarr"


async def _arr(db: AsyncSession, user: User, type_: str) -> tuple[Arr | None, UserSettings | None]:
    """Radarr (movie) or Sonarr (series): my own settings first, then the
    global ones. Only url and key are required; profile and root folder are picked in the panel."""
    from routers.media import _get_global_settings
    settings = await _settings(db, user.id)
    gs = await _get_global_settings(db)
    pre = "radarr" if type_ == "movie" else "sonarr"
    for k in (settings, gs):
        url, token = getattr(k, f"{pre}_url", None), getattr(k, f"{pre}_token", None)
        if url and token:
            profile, root = getattr(k, f"{pre}_quality_profile", None), getattr(k, f"{pre}_root_folder", None)
            return Arr(_service_name(type_), url, token, profile, root, k), settings
    return None, settings


async def _tvdb_id(db: AsyncSession, user_id: int, tmdb_id: int) -> int | None:
    from core import tmdb
    from models.show import Show
    from routers.media import get_user_tmdb_key
    row = (await db.execute(select(Show).where(Show.tmdb_id == tmdb_id))).scalar_one_or_none()
    if row and row.tmdb_data:
        tv = (row.tmdb_data.get("external_ids") or {}).get("tvdb_id")
        if tv:
            return int(tv)
    key = await get_user_tmdb_key(db, user_id)
    ext = await tmdb.get_external_ids(tmdb_id, "tv", api_key=key)
    tv = (ext or {}).get("tvdb_id")
    return int(tv) if tv else None


async def _tvdb_for_sonarr(db: AsyncSession, user_id: int, type_: str, tmdb_id: int) -> int | None:
    """The TheTVDB id of a series (what Sonarr adds it with), None for a movie. 404 if the series is missing there."""
    if type_ != "series":
        return None
    tvdb = await _tvdb_id(db, user_id, tmdb_id)
    if not tvdb:
        raise HTTPException(status_code=404, detail=pick(
            await user_language(db, user_id),
            "Serien finns inte hos TheTVDB, så Sonarr kan inte lägga till den",
            "The series isn't on TheTVDB, so Sonarr can't add it",
        ))
    return tvdb


async def _movie(arr: Arr, client: httpx.AsyncClient, tmdb_id: int) -> dict | None:
    items = await arr.get(client, "movie", tmdbId=tmdb_id)
    return items[0] if isinstance(items, list) and items else None


async def _series(arr: Arr, client: httpx.AsyncClient, tvdb_id: int) -> dict | None:
    items = await arr.get(client, "series", tvdbId=tvdb_id)
    return items[0] if isinstance(items, list) and items else None


async def _queue(arr: Arr, client: httpx.AsyncClient, field: str, id_: int) -> list[dict]:
    try:
        records = await arr.get(client, "queue/details", **{field: id_})
    except Exception as e:
        logger.warning("[mobile] %s queue could not be read: %s", arr.name, e)
        return []
    return [p for p in records if isinstance(p, dict)] if isinstance(records, list) else []


async def _fetch_item(arr: Arr, client: httpx.AsyncClient, type_: str, tmdb_id: int, tvdb_id: int | None) -> dict | None:
    """Radarr's or Sonarr's record for the title, or None if it is not there."""
    if type_ == "movie":
        item = await _movie(arr, client, tmdb_id)
    elif tvdb_id:
        item = await _series(arr, client, tvdb_id)
    else:
        item = None
    return item if item and item.get("id") else None


async def _status(arr: Arr, client: httpx.AsyncClient, type_: str, tmdb_id: int, tvdb_id: int | None) -> tuple[dict, dict | None]:
    """(status, Radarr/Sonarr's record) for the title."""
    item = await _fetch_item(arr, client, type_, tmdb_id, tvdb_id)
    if type_ == "movie":
        q = await _queue(arr, client, "movieId", item["id"]) if item else []
        return movie_status(item, q), item
    q = await _queue(arr, client, "seriesId", item["id"]) if item else []
    return series_status(item, q), item


def _clear_caches() -> None:
    """Upstream's library cache (is_monitored) and Home's cache should see the change right away."""
    from core import mobile_sources, radarr, sonarr
    radarr._LIBRARY_CACHE.clear()
    sonarr._LIBRARY_CACHE.clear()
    mobile_sources._CACHE.clear()


def _lang(settings: UserSettings | None) -> str:
    """The app's language from my settings row."""
    return language_of(_read_mobile(settings))


async def _check_type(db: AsyncSession, user_id: int, type_: str) -> None:
    if type_ not in ("movie", "series"):
        raise HTTPException(status_code=400, detail=pick(
            await user_language(db, user_id), "typ ska vara film eller serie", "type must be movie or series"))


def _require_can_request(user: User, arr: Arr, settings: UserSettings | None) -> None:
    # Upstream only lets the administrator pick profile and root folder on the server's
    # shared Radarr/Sonarr. One's own settings can always be used.
    if arr.origin is not settings and not user.is_admin:
        raise HTTPException(status_code=403, detail=pick(
            _lang(settings),
            "Bara administratören kan begära via serverns Radarr och Sonarr",
            "Only the admin can request via the server's Radarr and Sonarr",
        ))


# ── Endpoints ────────────────────────────────────────────────────────────────

@router.get("/requests/{type}/{tmdb_id}/status")
async def request_status(
    type: str,
    tmdb_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    await _check_type(db, current_user.id, type)
    arr, _ = await _arr(db, current_user, type)
    if not arr:
        return {"configured": False, "status": {"stage": "none"}}
    tvdb = await _tvdb_id(db, current_user.id, tmdb_id) if type == "series" else None
    try:
        async with _client() as k:
            status, _ = await _status(arr, k, type, tmdb_id, tvdb)
    except Exception as e:
        logger.warning("[mobile] %s did not respond: %s", arr.name, e)
        return {"configured": True, "reachable": False, "status": {"stage": "none"}}
    return {"configured": True, "reachable": True, "status": status}


@router.get("/requests/{type}/{tmdb_id}")
async def request_panel(
    type: str,
    tmdb_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    await _check_type(db, current_user.id, type)
    arr, settings = await _arr(db, current_user, type)
    if not arr:
        return {"configured": False, "service": _service_name(type)}
    lang = _lang(settings)
    tvdb = await _tvdb_for_sonarr(db, current_user.id, type, tmdb_id)

    try:
        async with _client() as k:
            (status, item), profiles, root_folders = await asyncio.gather(
                _status(arr, k, type, tmdb_id, tvdb),
                arr.get(k, "qualityprofile"),
                arr.get(k, "rootfolder"),
            )
            seasons: list[dict] = []
            if type == "series":
                if item:
                    seasons = seasons_from_sonarr(item.get("seasons") or [])
                else:
                    found = await arr.get(k, "series/lookup", term=f"tvdb:{tvdb}")
                    if found:
                        seasons = [{**s, "monitored": False} for s in seasons_from_sonarr(found[0].get("seasons") or [])]
    except httpx.HTTPStatusError as e:
        code = e.response.status_code
        raise HTTPException(status_code=502, detail=pick(
            lang,
            f"{arr.name} svarade {code}" + (" – fel API-nyckel?" if code == 401 else ""),
            f"{arr.name} responded {code}" + (" – wrong API key?" if code == 401 else ""),
        ))
    except Exception:
        raise HTTPException(status_code=502, detail=pick(lang, f"{arr.name} svarar inte", f"{arr.name} isn't responding"))

    p = profiles_out(profiles or [])
    r = root_folders_out(root_folders or [])
    saved = _read_mobile(settings).get("request_defaults", {}).get(type)
    return {
        "configured": True,
        "service": arr.name,
        "exists": item is not None,
        "status": status,
        "profiles": p,
        "root_folders": r,
        "defaults": defaults(saved, p, r, arr.profile, arr.root),
        "seasons": seasons,
    }


class RequestIn(BaseModel):
    type: Literal["movie", "series"]
    tmdb_id: int = Field(..., gt=0)
    profile: int
    root_folder: str = Field(..., min_length=1, max_length=500)
    seasons: Literal["all", "future", "selected"] = "all"
    selected: list[int] = Field(default_factory=list, max_length=200)


def _save_choice(mobile: dict, body: RequestIn) -> None:
    """My choice becomes the default next time (B2)."""
    choice = {"profile": body.profile, "root_folder": body.root_folder}
    if body.type == "series":
        choice["seasons"] = body.seasons
    mobile["request_defaults"] = {**(mobile.get("request_defaults") or {}), body.type: choice}


@router.post("/requests")
async def make_request(
    body: RequestIn,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    arr, settings = await _arr(db, current_user, body.type)
    lang = _lang(settings)
    if not arr:
        raise HTTPException(status_code=400, detail=pick(
            lang, f"{_service_name(body.type)} är inte inställt", f"{_service_name(body.type)} isn't set up"))
    _require_can_request(current_user, arr, settings)
    tvdb = await _tvdb_for_sonarr(db, current_user.id, body.type, body.tmdb_id)

    try:
        async with _client() as k:
            profiles, root_folders = await asyncio.gather(arr.get(k, "qualityprofile"), arr.get(k, "rootfolder"))
            if body.profile not in {p["id"] for p in profiles_out(profiles)}:
                raise HTTPException(status_code=400, detail=pick(
                    lang, "Kvalitetsprofilen finns inte", "The quality profile doesn't exist"))
            if body.root_folder not in {r["path"] for r in root_folders_out(root_folders)}:
                raise HTTPException(status_code=400, detail=pick(lang, "Mappen finns inte", "The folder doesn't exist"))

            if body.type == "movie":
                created = await _request_movie(arr, k, body, lang)
            else:
                created = await _request_series(arr, k, body, tvdb, lang)
            _clear_caches()
            status, _ = await _status(arr, k, body.type, body.tmdb_id, tvdb)
    except HTTPException:
        raise
    except httpx.HTTPStatusError as e:
        text = e.response.text[:300]
        logger.warning("[mobile] %s refused the request: %s %s", arr.name, e.response.status_code, text)
        raise HTTPException(status_code=502, detail=pick(
            lang, f"{arr.name} sa nej ({e.response.status_code})", f"{arr.name} said no ({e.response.status_code})"))
    except Exception as e:
        logger.warning("[mobile] request to %s failed: %s", arr.name, e)
        raise HTTPException(status_code=502, detail=pick(lang, f"{arr.name} svarar inte", f"{arr.name} isn't responding"))

    if settings is not None:
        mobile = _write_mobile(settings)
        _save_choice(mobile, body)
        add_requested(mobile, body.type, body.tmdb_id, tvdb)  # so that I get a notification when it is downloaded
        await db.commit()
    return {"created": created, "status": status}


def _season_numbers(item: dict) -> list[int]:
    """The season numbers in Sonarr's record, without the specials (season 0)."""
    return [s["seasonNumber"] for s in item.get("seasons") or [] if s.get("seasonNumber")]


async def _request_movie(arr: Arr, k: httpx.AsyncClient, body: RequestIn, lang: str = "sv") -> bool:
    movie = await _movie(arr, k, body.tmdb_id)
    if movie and movie.get("id"):
        # Already there: monitor and search again (for example if it was unmonitored).
        if not movie.get("monitored") or movie.get("qualityProfileId") != body.profile:
            await arr.send(k, "PUT", f"movie/{movie['id']}", json={**movie, "monitored": True, "qualityProfileId": body.profile})
        if not movie.get("hasFile"):
            await arr.send(k, "POST", "command", json={"name": "MoviesSearch", "movieIds": [movie["id"]]})
        return False
    found = await arr.get(k, "movie/lookup/tmdb", tmdbId=body.tmdb_id)
    if not found:
        raise HTTPException(status_code=404, detail=pick(lang, "Radarr hittar inte filmen", "Radarr can't find the movie"))
    item = found[0] if isinstance(found, list) else found
    await arr.send(k, "POST", "movie", json={
        **item,
        "rootFolderPath": body.root_folder,
        "qualityProfileId": body.profile,
        "monitored": True,
        "minimumAvailability": item.get("minimumAvailability") or "released",
        "tags": getattr(arr.origin, "radarr_tags", None) or [],
        "addOptions": {"searchForMovie": True},
    })
    return True


async def _request_series(arr: Arr, k: httpx.AsyncClient, body: RequestIn, tvdb: int, lang: str = "sv") -> bool:
    series = await _series(arr, k, tvdb)
    if series and series.get("id"):
        already: set[int] = set()
        if series.get("monitored"):
            already = {s["seasonNumber"] for s in series.get("seasons") or [] if s.get("monitored") and s.get("seasonNumber")}
        monitor = selected_seasons(_season_numbers(series), body.seasons, body.selected, already)
        new = sorted(monitor - already)
        updated = {
            **series,
            "monitored": True,
            "qualityProfileId": body.profile,
            "seasons": [{**s, "monitored": (s.get("seasonNumber") in monitor) if s.get("seasonNumber") else s.get("monitored", False)}
                        for s in series.get("seasons") or []],
        }
        if body.seasons != "selected":
            updated["monitorNewItems"] = "all"
        await arr.send(k, "PUT", f"series/{series['id']}", json=updated)
        for n in new:
            await arr.send(k, "POST", "command", json={"name": "SeasonSearch", "seriesId": series["id"], "seasonNumber": n})
        return False

    found = await arr.get(k, "series/lookup", term=f"tvdb:{tvdb}")
    if not found:
        raise HTTPException(status_code=404, detail=pick(lang, "Sonarr hittar inte serien", "Sonarr can't find the series"))
    item = dict(found[0])
    monitor = selected_seasons(_season_numbers(item), body.seasons, body.selected)
    if "languageProfileId" in item and not item["languageProfileId"]:
        # Sonarr v3: lookup gives 0, which cannot be used to add.
        try:
            lp = await arr.get(k, "languageprofile")
            if lp:
                item["languageProfileId"] = lp[0]["id"]
        except Exception:
            pass
    season_folders = getattr(arr.origin, "sonarr_season_folder", None)
    await arr.send(k, "POST", "series", json={
        **item,
        "rootFolderPath": body.root_folder,
        "qualityProfileId": body.profile,
        "seasonFolder": True if season_folders is None else season_folders,
        "tags": getattr(arr.origin, "sonarr_tags", None) or [],
        "monitored": True,
        "monitorNewItems": monitor_new_items(body.seasons),
        "seasons": [{**s, "monitored": s.get("seasonNumber") in monitor} for s in item.get("seasons") or []],
        "addOptions": {"searchForMissingEpisodes": bool(monitor)},
    })
    return True


@router.delete("/requests/{type}/{tmdb_id}")
async def undo_request(
    type: str,
    tmdb_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    """Removes the title from Radarr/Sonarr, but only if nothing has been downloaded."""
    await _check_type(db, current_user.id, type)
    arr, settings = await _arr(db, current_user, type)
    lang = _lang(settings)
    if not arr:
        raise HTTPException(status_code=400, detail=pick(lang, "Inte inställt", "Not set up"))
    _require_can_request(current_user, arr, settings)
    tvdb = await _tvdb_id(db, current_user.id, tmdb_id) if type == "series" else None
    async with _client() as k:
        item = await _fetch_item(arr, k, type, tmdb_id, tvdb)
        if item is None:
            return {"removed": False}
        if type == "movie":
            if item.get("hasFile") or await _queue(arr, k, "movieId", item["id"]):
                raise HTTPException(status_code=409, detail=pick(
                    lang, "Filmen laddas redan ner och kan inte ångras", "The movie is already downloading and can't be undone"))
            await arr.send(k, "DELETE", f"movie/{item['id']}", deleteFiles="false", addImportExclusion="false")
        else:
            if int((item.get("statistics") or {}).get("episodeFileCount") or 0) or await _queue(arr, k, "seriesId", item["id"]):
                raise HTTPException(status_code=409, detail=pick(
                    lang, "Serien har redan avsnitt och kan inte ångras", "The series already has episodes and can't be undone"))
            await arr.send(k, "DELETE", f"series/{item['id']}", deleteFiles="false", addImportListExclusion="false")
    _clear_caches()
    return {"removed": True}
