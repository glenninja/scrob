"""Scrob Mobile – cleans up the watchlist (Att se). Fork-owned file (branch mobil).

What I have actually watched is removed from the watchlist (the native watchlist):
- a movie when I have watched it after it was added to the list,
- a series when it has ended (Ended or Canceled on TMDB), all episodes
  are watched (specials don't count) and one of them was watched after the
  series was added to the list. A series that continues stays, so that the
  next season shows up on Home.

A title I add back after watching it (to rewatch) stays until I watch it
again. Removal goes through the list's normal path (remove_list_item), so
that it propagates to Trakt, Plex and the others. The cleanup runs in the
background when Home or the Shelf is fetched, at most every ten minutes per
user.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.native_watchlist import get_watchlist
from core.rewatch import capped_season_episode_counts
from db import AsyncSessionLocal
from models.base import MediaType
from models.events import WatchEvent
from models.lists import ListItem
from models.media import Media
from models.show import Show
from models.users import User

logger = logging.getLogger(__name__)

INTERVAL_SEC = 10 * 60
ENDED = {"ended", "canceled", "cancelled"}
_last_run: dict[int, float] = {}


def series_complete(episodes_per_season: dict[int, int], watched_per_season: dict[int, int]) -> bool:
    """All aired episodes watched. Specials (season 0) don't count, and a
    series without episode data never counts as complete."""
    regular = {s: n for s, n in episodes_per_season.items() if s != 0}
    total = sum(regular.values())
    if total <= 0:
        return False
    watched = sum(min(watched_per_season.get(s, 0), n) for s, n in regular.items())
    return watched >= total


def series_ended(status: str | None) -> bool:
    """TMDB's status says no more episodes are coming. Unknown status counts as ongoing."""
    return (status or "").strip().lower() in ENDED


def watched_after(last_watched: datetime | None, added_at: datetime | None) -> bool:
    """Watched after it was added to the watchlist (or when it is unknown when it was added)."""
    if last_watched is None:
        return False
    return added_at is None or last_watched >= added_at


async def items_to_remove(db: AsyncSession, uid: int) -> list[int]:
    """ListItem ids in the watchlist that have been watched and should go."""
    watchlist = await get_watchlist(db, uid)
    if watchlist is None:
        return []
    rows = (await db.execute(
        select(ListItem.id, ListItem.added_at, Media.id, Media.media_type, Media.tmdb_id)
        .join(Media, Media.id == ListItem.media_id)
        .where(ListItem.list_id == watchlist.id, ListItem.season_number.is_(None))
    )).all()
    remove: list[int] = []

    movies = {mid: (iid, added_at) for iid, added_at, mid, mt, _ in rows if mt == MediaType.movie}
    if movies:
        for mid, last in (await db.execute(
            select(WatchEvent.media_id, func.max(WatchEvent.watched_at))
            .where(WatchEvent.user_id == uid, WatchEvent.completed == True,  # noqa: E712
                   WatchEvent.media_id.in_(list(movies)))
            .group_by(WatchEvent.media_id)
        )).all():
            iid, added_at = movies[mid]
            if watched_after(last, added_at):
                remove.append(iid)

    series = {tmdb: (iid, added_at) for iid, added_at, _, mt, tmdb in rows if mt == MediaType.series and tmdb}
    if series:
        shows = (await db.execute(select(Show).where(Show.tmdb_id.in_(list(series))))).scalars().all()
        for show in shows:
            if not series_ended(show.status):
                continue
            iid, added_at = series[show.tmdb_id]
            watched = (await db.execute(
                select(Media.season_number, func.count(func.distinct(Media.episode_number)), func.max(WatchEvent.watched_at))
                .join(WatchEvent, WatchEvent.media_id == Media.id)
                .where(Media.show_id == show.id, WatchEvent.user_id == uid, WatchEvent.completed == True)  # noqa: E712
                .group_by(Media.season_number)
            )).all()
            if not watched:
                continue
            per_season = {s: n for s, n, _ in watched if s is not None}
            last = max((t for _, _, t in watched if t is not None), default=None)
            if watched_after(last, added_at) and series_complete(capped_season_episode_counts(show), per_season):
                remove.append(iid)
    return remove


async def _clean_up(uid: int) -> None:
    from routers.lists import remove_list_item
    try:
        async with AsyncSessionLocal() as db:
            ids = await items_to_remove(db, uid)
            if not ids:
                return
            user = await db.get(User, uid)
            watchlist = await get_watchlist(db, uid)
            if user is None or watchlist is None:
                return
            for iid in ids:
                try:
                    await remove_list_item(watchlist.id, iid, db=db, current_user=user)
                except Exception:
                    logger.warning("[mobile] Watchlist: could not remove list item %s", iid, exc_info=True)
            logger.info("[mobile] Watchlist: removed %d watched titles for user %s", len(ids), uid)
    except Exception:
        logger.warning("[mobile] Watchlist: cleanup failed for user %s", uid, exc_info=True)


def schedule_cleanup(background, uid: int) -> None:
    """Add the cleanup to FastAPI's BackgroundTasks, at most every ten minutes."""
    now = time.monotonic()
    if now - _last_run.get(uid, -INTERVAL_SEC) < INTERVAL_SEC:
        return
    _last_run[uid] = now
    background.add_task(_clean_up, uid)
