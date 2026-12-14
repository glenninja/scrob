"""Scrob's own watchlist, and the reconcile every service runs against it.

Each user has exactly one native watchlist (List.is_watchlist). Plex, Trakt,
MDBList and Simkl all sync their watchlist with it, each against its own
baseline (core/watchlist_reconcile.py), instead of filling a managed list of
their own. That makes Scrob the hub: a title added on Plex lands here and
goes out to Trakt and MDBList on their next reconcile, and a removal on any
side propagates the same way.

Only whole movies and shows take part - watchlists on the services have no
season granularity, so season items on the native list are left alone.
"""

import asyncio
import logging
from typing import Awaitable, Callable, Optional

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from models.lists import List as ListModel
from models.media import Media

logger = logging.getLogger(__name__)

WATCHLIST_NAME = "Watchlist"

# Markers of the per-service managed lists that came before the native
# watchlist. The migration folds them into it; nothing creates them any more.
LEGACY_WATCHLIST_TRAKT_SLUGS = (
    "__watchlist__",
    "__watchlist_movies__",
    "__watchlist_shows__",
    "__plex_watchlist__",
    "__simkl_watchlist__",
)
LEGACY_WATCHLIST_MDBLIST_SLUG = "__watchlist__"

# Every reconcile for a user edits the same list, whichever service it is
# for, so they take turns. In-process only, like the Plex connection locks.
_user_locks: dict[int, asyncio.Lock] = {}


async def get_watchlist(db: AsyncSession, user_id: int) -> Optional[ListModel]:
    result = await db.execute(
        select(ListModel).where(ListModel.user_id == user_id, ListModel.is_watchlist.is_(True))
    )
    return result.scalar_one_or_none()


async def get_or_create_watchlist(db: AsyncSession, user_id: int) -> ListModel:
    watchlist = await get_watchlist(db, user_id)
    if watchlist:
        return watchlist
    try:
        async with db.begin_nested():
            watchlist = ListModel(user_id=user_id, name=WATCHLIST_NAME, is_watchlist=True)
            db.add(watchlist)
            await db.flush()
        return watchlist
    except IntegrityError:
        # A concurrent request created it first (uq_lists_user_watchlist).
        watchlist = await get_watchlist(db, user_id)
        if watchlist is None:
            raise
        return watchlist


# key -> coroutine that finds or creates the Media for a remote item. Only
# called for keys that are actually imported, so a sync doesn't hit TMDB for
# titles that are already on the list.
MediaResolver = Callable[[], Awaitable[Optional[Media]]]
# Pushes keys to the service, returns the ones that failed.
RemotePush = Callable[[list[str], dict[str, tuple[int, str]]], Awaitable[set[str]]]


