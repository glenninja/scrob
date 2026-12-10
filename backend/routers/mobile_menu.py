"""Scrob Mobile – the quick menu on long press on a poster (Y4). Fork-only file.

- GET    /mobile/menu/{movie|series}/{tmdb_id}: everything the menu needs to show
  the right choices: watchlist, rating, whether the title is watched, whether it is
  in Jellyfin, Radarr's/Sonarr's state (requested, waiting, downloading with percent,
  downloaded) and, for series, fully watched seasons with ratings.
- POST   /mobile/menu/{movie|series}/{tmdb_id}/search: Radarr/Sonarr searches for a
  release right away (for what is requested but not found).
- DELETE /mobile/menu/{movie|series}/{tmdb_id}/files: removes the title and its
  files from Radarr/Sonarr. Cannot be undone; the menu asks for confirmation.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.mobile_i18n import pick
from core.native_watchlist import get_watchlist
from db import get_db
from dependencies import get_current_user_or_api_key
from models.base import MediaType
from models.events import WatchEvent
from models.media import Media
from models.ratings import Rating
from models.show import Show
from models.users import User
from routers.mobile_home import season_complete, season_fully_aired
from routers.mobile_requests import (
    _arr, _check_type, _clear_caches, _client, _fetch_item, _lang, _require_can_request, _service_name, _status, _tvdb_id,
    seasons_from_sonarr,
)

logger = logging.getLogger(__name__)
router = APIRouter()


def has_files(type_: str, item: dict | None) -> bool:
    """Something of the title is on disk according to Radarr/Sonarr."""
    if not item or not item.get("id"):
        return False
    if type_ == "movie":
        return bool(item.get("hasFile"))
    return int((item.get("statistics") or {}).get("episodeFileCount") or 0) > 0


def missing_seasons(item: dict | None) -> list[int]:
    """Seasons with aired episodes that Sonarr does not monitor (can be requested)."""
    if not item or not item.get("id"):
        return []
    return [s["number"] for s in seasons_from_sonarr(item.get("seasons") or []) if not s["monitored"] and s["episodes"] > 0]


def can_change(user: User, arr, settings) -> bool:
    try:
        _require_can_request(user, arr, settings)
    except HTTPException:
        return False
    return True


async def _arr_state(db: AsyncSession, user: User, type_: str, tmdb_id: int) -> dict | None:
    arr, settings = await _arr(db, user, type_)
    if not arr:
        return None
    out = {"service": arr.name, "reachable": False, "can_change": can_change(user, arr, settings)}
    tvdb = await _tvdb_id(db, user.id, tmdb_id) if type_ == "series" else None
    try:
        async with _client() as k:
            status, item = await _status(arr, k, type_, tmdb_id, tvdb)
    except Exception as e:
        logger.warning("[mobile] %s did not respond: %s", arr.name, e)
        return out
    out.update({
        "reachable": True,
        "exists": item is not None,
        "status": status,
        "has_files": has_files(type_, item),
        "missing_seasons": missing_seasons(item) if type_ == "series" else [],
    })
    return out


async def _seasons(db: AsyncSession, uid: int, tmdb_id: int) -> list[dict]:
    """Fully watched seasons (all episodes watched, season fully aired) with my rating."""
    show = (await db.execute(select(Show).where(Show.tmdb_id == tmdb_id))).scalar_one_or_none()
    if not show:
        return []
    watched: dict[int, set[int]] = {}
    for sn, en in (await db.execute(
        select(Media.season_number, Media.episode_number)
        .join(WatchEvent, WatchEvent.media_id == Media.id)
        .where(
            WatchEvent.user_id == uid, WatchEvent.completed == True,  # noqa: E712
            Media.show_id == show.id, Media.media_type == MediaType.episode, Media.season_number > 0,
        )
        .distinct()
    )).all():
        if sn is not None and en is not None:
            watched.setdefault(sn, set()).add(en)
    if not watched:
        return []
    conditions = [Media.tmdb_id == show.tmdb_id] + ([Media.tvdb_id == show.tvdb_id] if show.tvdb_id else [])
    ratings = {
        sn: r for sn, r in (await db.execute(
            select(Rating.season_number, Rating.rating)
            .join(Media, Media.id == Rating.media_id)
            .where(
                Rating.user_id == uid, Media.media_type == MediaType.series,
                Rating.season_number.isnot(None), Rating.episode_order.is_(None), or_(*conditions),
            )
        )).all()
    }
    out = []
    for sn in sorted(watched):
        if season_complete(watched[sn], season_fully_aired(show, sn)) or sn in ratings:
            out.append({"number": sn, "my_rating": ratings.get(sn)})
    return out


@router.get("/menu/{type}/{tmdb_id}")
async def menu(
    type: str,
    tmdb_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    await _check_type(db, current_user.id, type)
    from routers.media import enrich_with_state
    from routers.mobile_explore import status_for
    tmp = [{"type": type, "tmdb_id": tmdb_id}]
    await enrich_with_state(db, current_user.id, tmp)
    t = tmp[0]
    wl = await get_watchlist(db, current_user.id)
    return {
        "in_watchlist": bool(wl and wl.id in (t.get("in_lists") or [])),
        "my_rating": t.get("user_rating"),
        "watched": bool(t.get("watched")),
        "in_jellyfin": status_for(t) == "jellyfin",
        "seasons": await _seasons(db, current_user.id, tmdb_id) if type == "series" else [],
        "arr": await _arr_state(db, current_user, type, tmdb_id),
    }


async def _arr_to_change(db: AsyncSession, user: User, type_: str, tmdb_id: int):
    """(Radarr/Sonarr, TheTVDB id, the app's language) for a change. Requires the service to be set up
    and that I may change it."""
    await _check_type(db, user.id, type_)
    arr, settings = await _arr(db, user, type_)
    lang = _lang(settings)
    if not arr:
        raise HTTPException(status_code=400, detail=pick(
            lang, f"{_service_name(type_)} är inte inställt", f"{_service_name(type_)} isn't set up"))
    _require_can_request(user, arr, settings)
    tvdb = await _tvdb_id(db, user.id, tmdb_id) if type_ == "series" else None
    return arr, tvdb, lang


@router.post("/menu/{type}/{tmdb_id}/search")
async def search_now(
    type: str,
    tmdb_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    arr, tvdb, lang = await _arr_to_change(db, current_user, type, tmdb_id)
    async with _client() as k:
        item = await _fetch_item(arr, k, type, tmdb_id, tvdb)
        if item is None:
            raise HTTPException(status_code=404, detail=pick(lang, f"Titeln finns inte i {arr.name}", f"The title isn't in {arr.name}"))
        if type == "movie":
            command = {"name": "MoviesSearch", "movieIds": [item["id"]]}
        else:
            command = {"name": "SeriesSearch", "seriesId": item["id"]}
        await arr.send(k, "POST", "command", json=command)
    return {"searching": True}


@router.delete("/menu/{type}/{tmdb_id}/files")
async def remove_from_nas(
    type: str,
    tmdb_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    """Removes the title from Radarr/Sonarr and deletes its files."""
    arr, tvdb, lang = await _arr_to_change(db, current_user, type, tmdb_id)
    async with _client() as k:
        item = await _fetch_item(arr, k, type, tmdb_id, tvdb)
        if type == "movie":
            if item is None:
                raise HTTPException(status_code=404, detail=pick(lang, "Filmen finns inte i Radarr", "The movie isn't in Radarr"))
            await arr.send(k, "DELETE", f"movie/{item['id']}", deleteFiles="true", addImportExclusion="false")
        else:
            if item is None:
                raise HTTPException(status_code=404, detail=pick(lang, "Serien finns inte i Sonarr", "The series isn't in Sonarr"))
            await arr.send(k, "DELETE", f"series/{item['id']}", deleteFiles="true", addImportListExclusion="false")
    _clear_caches()
    logger.info("[mobile] %s removed %s %s with files", current_user.id, type, tmdb_id)
    return {"removed": True}
