"""Scrob Mobil – snabbmenyn vid långtryck på en affisch (Y4). Fork-egen fil.

- GET    /mobil/meny/{film|serie}/{tmdb_id}: allt menyn behöver för att visa
  rätt val: Att se, betyg, om titeln är sedd, om den finns i Jellyfin,
  Radarrs/Sonarrs läge (begärd, väntar, hämtas med procent, nedladdad) och,
  för serier, färdigsedda säsonger med betyg.
- POST   /mobil/meny/{film|serie}/{tmdb_id}/sok: Radarr/Sonarr söker efter en
  release direkt (för det som är begärt men inte hittats).
- DELETE /mobil/meny/{film|serie}/{tmdb_id}/filer: tar bort titeln och dess
  filer ur Radarr/Sonarr. Går inte att ångra; menyn ber om en bekräftelse.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.native_watchlist import get_watchlist
from db import get_db
from dependencies import get_current_user_or_api_key
from models.base import MediaType
from models.events import WatchEvent
from models.media import Media
from models.ratings import Rating
from models.show import Show
from models.users import User
from routers.mobil_begaran import (
    _arr, _far_begara, _film, _klient, _kolla_typ, _rensa_cache, _serie, _status, _tvdb_id,
    sasonger_fran_sonarr,
)
from routers.mobil_hem import sasong_fardigsand, sasong_klar

logger = logging.getLogger(__name__)
router = APIRouter()


def har_filer(typ: str, post: dict | None) -> bool:
    """Något av titeln ligger på disken enligt Radarr/Sonarr."""
    if not post or not post.get("id"):
        return False
    if typ == "film":
        return bool(post.get("hasFile"))
    return int((post.get("statistics") or {}).get("episodeFileCount") or 0) > 0


def saknade_sasonger(post: dict | None) -> list[int]:
    """Säsonger med sända avsnitt som Sonarr inte bevakar (kan begäras)."""
    if not post or not post.get("id"):
        return []
    return [s["nummer"] for s in sasonger_fran_sonarr(post.get("seasons") or []) if not s["bevakad"] and s["avsnitt"] > 0]


def far_andra(user: User, arr, settings) -> bool:
    try:
        _far_begara(user, arr, settings)
    except HTTPException:
        return False
    return True


async def _arr_lage(db: AsyncSession, user: User, typ: str, tmdb_id: int) -> dict | None:
    arr, settings = await _arr(db, user, typ)
    if not arr:
        return None
    ut = {"tjanst": arr.namn, "nare": False, "far_andra": far_andra(user, arr, settings)}
    tvdb = await _tvdb_id(db, user.id, tmdb_id) if typ == "serie" else None
    try:
        async with _klient() as k:
            status, post = await _status(arr, k, typ, tmdb_id, tvdb)
    except Exception as e:
        logger.warning("[mobil] %s svarade inte: %s", arr.namn, e)
        return ut
    ut.update({
        "nare": True,
        "finns": bool(post and post.get("id")),
        "status": status,
        "har_filer": har_filer(typ, post),
        "saknade_sasonger": saknade_sasonger(post) if typ == "serie" else [],
    })
    return ut


async def _sasonger(db: AsyncSession, uid: int, tmdb_id: int) -> list[dict]:
    """Färdigsedda säsonger (alla avsnitt sedda, säsongen färdigsänd) med mitt betyg."""
    show = (await db.execute(select(Show).where(Show.tmdb_id == tmdb_id))).scalar_one_or_none()
    if not show:
        return []
    sedda: dict[int, set[int]] = {}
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
            sedda.setdefault(sn, set()).add(en)
    if not sedda:
        return []
    villkor = [Media.tmdb_id == show.tmdb_id] + ([Media.tvdb_id == show.tvdb_id] if show.tvdb_id else [])
    betyg = {
        sn: r for sn, r in (await db.execute(
            select(Rating.season_number, Rating.rating)
            .join(Media, Media.id == Rating.media_id)
            .where(
                Rating.user_id == uid, Media.media_type == MediaType.series,
                Rating.season_number.isnot(None), Rating.episode_order.is_(None), or_(*villkor),
            )
        )).all()
    }
    ut = []
    for sn in sorted(sedda):
        if sasong_klar(sedda[sn], sasong_fardigsand(show, sn)) or sn in betyg:
            ut.append({"nummer": sn, "betyg": betyg.get(sn)})
    return ut


@router.get("/meny/{typ}/{tmdb_id}")
async def meny(
    typ: str,
    tmdb_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    _kolla_typ(typ)
    from routers.media import enrich_with_state
    from routers.mobil_utforska import status_for
    tmp = [{"type": "movie" if typ == "film" else "series", "tmdb_id": tmdb_id}]
    await enrich_with_state(db, current_user.id, tmp)
    t = tmp[0]
    lista = await get_watchlist(db, current_user.id)
    return {
        "att_se": bool(lista and lista.id in (t.get("in_lists") or [])),
        "betyg": t.get("user_rating"),
        "sett": bool(t.get("watched")),
        "i_jellyfin": status_for(t) == "jellyfin",
        "sasonger": await _sasonger(db, current_user.id, tmdb_id) if typ == "serie" else [],
        "arr": await _arr_lage(db, current_user, typ, tmdb_id),
    }


async def _post(db: AsyncSession, user: User, typ: str, tmdb_id: int):
    _kolla_typ(typ)
    arr, settings = await _arr(db, user, typ)
    if not arr:
        raise HTTPException(status_code=400, detail=f"{'Radarr' if typ == 'film' else 'Sonarr'} är inte inställt")
    _far_begara(user, arr, settings)
    tvdb = await _tvdb_id(db, user.id, tmdb_id) if typ == "serie" else None
    return arr, tvdb


@router.post("/meny/{typ}/{tmdb_id}/sok")
async def sok_nu(
    typ: str,
    tmdb_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    arr, tvdb = await _post(db, current_user, typ, tmdb_id)
    async with _klient() as k:
        if typ == "film":
            post = await _film(arr, k, tmdb_id)
        else:
            post = await _serie(arr, k, tvdb) if tvdb else None
        if not post or not post.get("id"):
            raise HTTPException(status_code=404, detail=f"Titeln finns inte i {arr.namn}")
        if typ == "film":
            await arr.skicka(k, "POST", "command", json={"name": "MoviesSearch", "movieIds": [post["id"]]})
        else:
            await arr.skicka(k, "POST", "command", json={"name": "SeriesSearch", "seriesId": post["id"]})
    return {"soker": True}


@router.delete("/meny/{typ}/{tmdb_id}/filer")
async def ta_bort_fran_nas(
    typ: str,
    tmdb_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    """Tar bort titeln ur Radarr/Sonarr och raderar dess filer."""
    arr, tvdb = await _post(db, current_user, typ, tmdb_id)
    async with _klient() as k:
        if typ == "film":
            post = await _film(arr, k, tmdb_id)
            if not post or not post.get("id"):
                raise HTTPException(status_code=404, detail="Filmen finns inte i Radarr")
            await arr.skicka(k, "DELETE", f"movie/{post['id']}", deleteFiles="true", addImportExclusion="false")
        else:
            post = await _serie(arr, k, tvdb) if tvdb else None
            if not post or not post.get("id"):
                raise HTTPException(status_code=404, detail="Serien finns inte i Sonarr")
            await arr.skicka(k, "DELETE", f"series/{post['id']}", deleteFiles="true", addImportListExclusion="false")
    _rensa_cache()
    logger.info("[mobil] %s tog bort %s %s med filer", current_user.id, typ, tmdb_id)
    return {"borttagen": True}
