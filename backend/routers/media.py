import asyncio
import logging
import re
import urllib.parse
from typing import Annotated

logger = logging.getLogger(__name__)
from pydantic import Field
from fastapi import APIRouter, Depends, Query, HTTPException, Request
from starlette.background import BackgroundTask
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func

from db import get_db
from models.media import Media
from models.collection import Collection, CollectionFile
from models.connections import MediaServerConnection
from models.events import WatchEvent
from models.ratings import Rating
from models.base import MediaType, CollectionSource
from models.lists import List as UserList, ListItem
from models.media_request import MediaRequest, RequestStatus
from models.episode_order import ShowEpisodePosition
from core.episode_order import (
    get_order_keys_for_series,
    get_positions_for_series,
    is_aired_order,
)
from models.profile import UserProfileData
from core import tmdb
from core.watch_stats import get_watch_stats
from core.rewatch import get_active_rewatches_for_shows
from models.rewatch import ShowRewatch, RewatchProgress
from core.translations import (
    get_user_metadata_language,
    upsert_media_translation,
)
from dependencies import get_current_user_or_api_key, get_optional_user_or_api_key, ANON_USER_ID
from models.users import User, UserSettings
from models.show import Show as ShowModel
from models.global_settings import GlobalSettings

router = APIRouter()

# One "my rating" filter value. The bounds must sit on the item type: Query(ge=, le=)
# on a list[int] parameter is applied to the list itself, not to each value.
MyRatingValue = Annotated[int, Field(ge=1, le=10)]


_PLAYABLE_COLLECTION_SOURCES = {
    CollectionSource.jellyfin,
    CollectionSource.emby,
    CollectionSource.plex,
}


# Simple TTL cache for the /for-you endpoint — keyed by user_id
import time as _time
_FOR_YOU_CACHE: dict[int, tuple[float, dict]] = {}
_FOR_YOU_TTL = 900  # 15 minutes

# Ceiling for a live-TMDB fan-out that only refines already-usable data (aired
# episode counts from stored metadata). If TMDB is slow/down we'd rather render
# the page with slightly-stale percentages than block the request. tmdb._get's
# circuit breaker makes everything after the first failure instant anyway.
_TMDB_FANOUT_TIMEOUT = 6.0

# TMDB genre name → ID mappings (used to convert filter names to discover API IDs)
MOVIE_GENRE_IDS: dict[str, int] = {
    "Action": 28, "Adventure": 12, "Animation": 16, "Comedy": 35,
    "Crime": 80, "Documentary": 99, "Drama": 18, "Family": 10751,
    "Fantasy": 14, "History": 36, "Horror": 27, "Music": 10402,
    "Mystery": 9648, "Romance": 10749, "Science Fiction": 878,
    "Thriller": 53, "War": 10752, "Western": 37,
}

TV_GENRE_IDS: dict[str, int] = {
    "Action & Adventure": 10759, "Animation": 16, "Comedy": 35,
    "Crime": 80, "Documentary": 99, "Drama": 18, "Family": 10751,
    "Kids": 10762, "Mystery": 9648, "News": 10763, "Reality": 10764,
    "Sci-Fi & Fantasy": 10765, "Soap": 10766, "Talk": 10767,
    "War & Politics": 10768, "Western": 37,
}

MOVIE_GENRE_NAMES: dict[int, str] = {v: k for k, v in MOVIE_GENRE_IDS.items()}
TV_GENRE_NAMES: dict[int, str] = {v: k for k, v in TV_GENRE_IDS.items()}


def _filter_disliked(
    results: list[dict],
    disliked: set[str],
    liked: set[str],
    name_map: dict[int, str],
) -> list[dict]:
    """Drop items whose only genres are disliked and none are liked."""
    if not disliked:
        return results
    out = []
    for r in results:
        gids = r.get("genre_ids", [])
        names = {name_map.get(gid) for gid in gids} - {None}
        has_liked = bool(names & liked)
        has_only_disliked = bool(names) and names <= disliked
        if not has_only_disliked or has_liked:
            out.append(r)
    return out


TV_STATUS_IDS: dict[str, int] = {
    "Returning Series": 0, "Planned": 1, "In Production": 2,
    "Ended": 3, "Canceled": 4,
}


def _attach_episode_order_fields(
    item: dict,
    order_keys: dict[int, str],
    order_positions: dict[tuple[int, int], "ShowEpisodePosition"],
) -> None:
    """Attaches show_episode_order + display_season_number/display_episode_number
    so every surface renders a show's episodes in the ordering the user picked
    for it (#174). A pure function over the already-batched lookups,
    deliberately DB-free so it's trivial to unit test without a session.

    `order_positions` is keyed `(series_tmdb_id, canonical_season,
    canonical_episode) -> ShowEpisodePosition` (flattened from
    get_positions_for_series).
    """
    t = item.get("type")
    if t == "series":
        series_id = item.get("tmdb_id")
    elif t == "episode":
        series_id = item.get("show_tmdb_id")
    else:
        return

    key = order_keys.get(series_id)
    if not key or is_aired_order(key):
        return
    item["show_episode_order"] = key

    season = item.get("season_number")
    episode = item.get("episode_number")
    # tvdb_sourced episodes (no TMDB counterpart at all) already store their
    # OWN season_number/episode_number as TVDB-native values, not canonical
    # ones - looking those up risks a coincidental wrong match. Skip them; the
    # frontend uses their season_number/episode_number directly in that case.
    if t == "episode" and season is not None and episode is not None and not item.get("tvdb_sourced"):
        pos = order_positions.get((series_id, season, episode))
        if pos:
            item["display_season_number"] = pos.display_season
            item["display_episode_number"] = pos.display_episode
    elif t == "series" and season is not None:
        # Season list item - no single episode, so pick a representative
        # display season from the lowest-numbered mapped episode in this
        # canonical season.
        candidates = sorted(
            (p for (sid, s, _e), p in order_positions.items() if sid == series_id and s == season),
            key=lambda p: p.tmdb_episode_number,
        )
        if candidates:
            item["display_season_number"] = candidates[0].display_season


async def enrich_with_state(
    db: AsyncSession,
    user_id: int,
    items: list[dict],
) -> list[dict]:
    """Add watched, in_lists, collection_pct, and is_monitored fields to a list of media items."""
    movie_tmdb_ids = [i["tmdb_id"] for i in items if i.get("type") == "movie" and i.get("tmdb_id")]
    show_tmdb_ids  = [i["tmdb_id"] for i in items if i.get("type") == "series" and i.get("tmdb_id")]
    ep_tmdb_ids    = [i["tmdb_id"] for i in items if i.get("type") == "episode" and i.get("tmdb_id")]
    all_tmdb_ids   = [i["tmdb_id"] for i in items if i.get("tmdb_id")]
    # A "series" item with season_number set is a season list item (see routers/lists.py) -
    # it shares its tmdb_id with the whole show, so its watch/collection state and list
    # membership need computing separately from the show's own, below.
    season_items = [
        (i["tmdb_id"], i["season_number"])
        for i in items
        if i.get("type") == "series" and i.get("season_number") is not None and i.get("tmdb_id")
    ]
    season_watched_count_map: dict[tuple[int, int], int] = {}
    season_collected_count_map: dict[tuple[int, int], int] = {}

    if not all_tmdb_ids:
        return items

    # --- Episode-order preference / display-position translation (#174) ---
    # A show's episode/season numbers should render in the ordering the user
    # picked for that show (DVD, absolute, a TMDB episode group, ...), on every
    # surface an episode appears. Every item needing this shares a show's
    # series_tmdb_id: a season/whole-show item's own tmdb_id, or an episode
    # item's show_tmdb_id.
    episode_order_series_ids = set(show_tmdb_ids) | {
        i["show_tmdb_id"] for i in items
        if i.get("type") == "episode" and i.get("show_tmdb_id")
    }
    order_keys: dict[int, str] = {}
    # Flat lookup: (series_tmdb_id, canonical_season, canonical_episode) -> position.
    order_positions: dict[tuple[int, int, int], ShowEpisodePosition] = {}
    if episode_order_series_ids:
        # Only shows actually on a non-aired order come back here - the common
        # case (nobody switched) stays at one indexed lookup and no more.
        order_keys = await get_order_keys_for_series(
            db, user_id, list(episode_order_series_ids)
        )
        if order_keys:
            by_pair = await get_positions_for_series(
                db, [(sid, key) for sid, key in order_keys.items()]
            )
            for (sid, _key), canon_map in by_pair.items():
                for (cs, ce), pos in canon_map.items():
                    order_positions[(sid, cs, ce)] = pos

    # --- Radarr / Sonarr state (Request button logic) ---
    settings_q = await db.execute(select(UserSettings).where(UserSettings.user_id == user_id))
    settings = settings_q.scalar_one_or_none()
    gs = await _get_global_settings(db)

    monitored_status = {} # tmdb_id -> bool
    request_enabled_map = {} # tmdb_id -> bool

    radarr_cfg = _effective_radarr(settings, gs)
    sonarr_cfg = _effective_sonarr(settings, gs)
    if radarr_cfg or sonarr_cfg:
        radarr_ready = radarr_cfg is not None
        sonarr_ready = sonarr_cfg is not None
        for item in items:
            tid = item.get("tmdb_id")
            t = item.get("type")
            if t == "movie": request_enabled_map[tid] = radarr_ready
            elif t == "series": request_enabled_map[tid] = sonarr_ready

    # Mark items already in Radarr/Sonarr (cached bulk lists); best-effort.
    if radarr_cfg and movie_tmdb_ids:
        from core import radarr as radarr_client

        radarr_ids = await radarr_client.get_all_movie_tmdb_ids(
            radarr_cfg.radarr_url, radarr_cfg.radarr_token
        )
        if radarr_ids:
            for tid in movie_tmdb_ids:
                if tid in radarr_ids:
                    monitored_status[tid] = True
    if sonarr_cfg and show_tmdb_ids:
        from core import sonarr as sonarr_client

        sonarr_ids = await sonarr_client.get_all_series_ids(
            sonarr_cfg.sonarr_url, sonarr_cfg.sonarr_token
        )
        if sonarr_ids:
            sonarr_tmdb, sonarr_tvdb = sonarr_ids
            # Sonarr pre-v4 has no tmdbId - fall back to TVDB ids of local shows.
            tvdb_map: dict[int, int] = {}
            if sonarr_tvdb:
                tvdb_q = await db.execute(
                    select(ShowModel.tmdb_id, ShowModel.tvdb_id).where(
                        ShowModel.tmdb_id.in_(show_tmdb_ids),
                        ShowModel.tvdb_id.isnot(None),
                    )
                )
                tvdb_map = {r[0]: r[1] for r in tvdb_q.all()}
            for tid in show_tmdb_ids:
                if tid in sonarr_tmdb or tvdb_map.get(tid) in sonarr_tvdb:
                    monitored_status[tid] = True

    # --- Pending/rejected request state ---
    request_status_map: dict[int, str] = {}
    if len(items) == 1:
        item = items[0]
        tid = item.get("tmdb_id")
        t   = item.get("type")
        if t in ("movie", "series") and tid:
            req_q = await db.execute(
                select(MediaRequest)
                .where(
                    MediaRequest.user_id == user_id,
                    MediaRequest.tmdb_id == tid,
                    MediaRequest.media_type == t,
                    MediaRequest.status.in_([RequestStatus.pending, RequestStatus.rejected]),
                )
                .order_by(MediaRequest.updated_at.desc())
                .limit(1)
            )
            req = req_q.scalar_one_or_none()
            if req:
                request_status_map[tid] = req.status.value

    # --- Watched state ---
    watched_movies: set[int] = set()
    if movie_tmdb_ids:
        q = await db.execute(
            select(Media.tmdb_id)
            .join(WatchEvent, WatchEvent.media_id == Media.id)
            .where(WatchEvent.user_id == user_id, WatchEvent.completed == True, Media.tmdb_id.in_(movie_tmdb_ids), Media.media_type == MediaType.movie)
            .distinct()
        )
        watched_movies = {r[0] for r in q.all()}

    watched_shows: set[int] = set()
    show_watched_count_map: dict[int, int] = {}
    # tmdb_id -> ShowRewatch, for shows currently mid-rewatch. Their watched
    # counts come from that rewatch's progress instead of full history below.
    show_active_rewatch_by_tmdb: dict[int, ShowRewatch] = {}
    if show_tmdb_ids:
        # Count distinct watched episodes per show, deduplicated by (season, episode).
        # Use a join on ShowModel by tmdb_id to group episodes by their show's TMDB ID.
        # This handles cases where multiple Show rows might exist for the same TMDB ID.
        # Count distinct watched episodes per show, deduplicated by (season, episode).
        # We need to find all watched episodes for these shows.
        # Most episodes will be linked via Media.show_id -> ShowModel.id -> ShowModel.tmdb_id.
        # But some might have a null show_id. We can find those by matching their TMDB ID
        # if we know which episode TMDB IDs belong to which show.
        # To keep it efficient and avoid extra TMDB lookups, let's use the show_id join
        # but also allow matching by show_id directly if we have the local Show IDs.

        # 1. Get local Show IDs for the TMDB IDs we are interested in.
        show_id_map_q = await db.execute(
            select(ShowModel.tmdb_id, ShowModel.id)
            .where(ShowModel.tmdb_id.in_(show_tmdb_ids))
        )
        show_tmdb_to_local_id = {r[0]: r[1] for r in show_id_map_q.all()}
        local_show_ids = list(show_tmdb_to_local_id.values())

        active_rewatches_by_show_id = await get_active_rewatches_for_shows(db, user_id, local_show_ids)
        show_active_rewatch_by_tmdb = {
            tid: active_rewatches_by_show_id[lid]
            for tid, lid in show_tmdb_to_local_id.items()
            if lid in active_rewatches_by_show_id
        }
        non_rewatching_tmdb_ids = [t for t in show_tmdb_ids if t not in show_active_rewatch_by_tmdb]

        if non_rewatching_tmdb_ids:
            watched_eps_sq = (
                select(ShowModel.tmdb_id.label("show_tmdb_id"), Media.season_number, Media.episode_number)
                .join(WatchEvent, WatchEvent.media_id == Media.id)
                .join(ShowModel, ShowModel.id == Media.show_id)
                .where(
                    WatchEvent.user_id == user_id,
                    WatchEvent.completed == True,
                    Media.media_type == MediaType.episode,
                    Media.season_number.isnot(None),
                    Media.season_number != 0,
                    Media.episode_number.isnot(None),
                    ShowModel.tmdb_id.in_(non_rewatching_tmdb_ids),
                )
                .group_by(ShowModel.tmdb_id, Media.season_number, Media.episode_number)
                .subquery()
            )
            watched_count_q = await db.execute(
                select(watched_eps_sq.c.show_tmdb_id, func.count())
                .group_by(watched_eps_sq.c.show_tmdb_id)
            )
            show_watched_count_map = {r[0]: r[1] for r in watched_count_q.all()}

        # 2. Add episodes that might have a null show_id but are watched.
        # This is harder without knowing episode TMDB IDs.
        # But if the user marked them watched via Scrob, they SHOULD have show_id set.
        # Let's check if there are any episodes with null show_id that belong to these shows.
        # Actually, let's just make the existing logic more robust by ensuring show_id is set
        # when marking as watched (which we already do in history.py).

        # 3. Shows currently mid-rewatch: watched count comes from that
        # rewatch's progress, not full history.
        if show_active_rewatch_by_tmdb:
            rewatch_id_to_tmdb = {r.id: tid for tid, r in show_active_rewatch_by_tmdb.items()}
            progress_count_q = await db.execute(
                select(RewatchProgress.rewatch_id, func.count(func.distinct(RewatchProgress.media_id)))
                .where(RewatchProgress.rewatch_id.in_(rewatch_id_to_tmdb.keys()))
                .group_by(RewatchProgress.rewatch_id)
            )
            for rewatch_id, count in progress_count_q.all():
                show_watched_count_map[rewatch_id_to_tmdb[rewatch_id]] = count

    watched_episodes: set[int] = set()
    if ep_tmdb_ids:
        ep_show_q = await db.execute(
            select(Media.tmdb_id, Media.id, Media.show_id)
            .where(Media.tmdb_id.in_(ep_tmdb_ids), Media.media_type == MediaType.episode)
        )
        ep_rows = ep_show_q.all()
        ep_show_ids = [row[2] for row in ep_rows if row[2] is not None]
        active_rewatches_by_show = await get_active_rewatches_for_shows(db, user_id, ep_show_ids)

        rewatching_media_ids = {row[1] for row in ep_rows if row[2] in active_rewatches_by_show}
        non_rewatching_tmdb_ids = [row[0] for row in ep_rows if row[2] not in active_rewatches_by_show]

        if non_rewatching_tmdb_ids:
            q = await db.execute(
                select(Media.tmdb_id)
                .join(WatchEvent, WatchEvent.media_id == Media.id)
                .where(WatchEvent.user_id == user_id, WatchEvent.completed == True, Media.tmdb_id.in_(non_rewatching_tmdb_ids), Media.media_type == MediaType.episode)
                .distinct()
            )
            watched_episodes = {r[0] for r in q.all()}

        if rewatching_media_ids:
            media_id_to_tmdb = {row[1]: row[0] for row in ep_rows}
            progress_q = await db.execute(
                select(RewatchProgress.media_id).where(RewatchProgress.media_id.in_(rewatching_media_ids))
            )
            watched_episodes |= {media_id_to_tmdb[r[0]] for r in progress_q.all()}

    # --- List membership ---
    user_list_ids_q = await db.execute(select(UserList.id).where(UserList.user_id == user_id))
    user_list_ids = [r[0] for r in user_list_ids_q.all()]

    # Split by season_number so a season-only list item doesn't make the whole
    # show (or vice versa) appear "in that list" elsewhere in the app.
    list_membership: dict[tuple[str, int], list[int]] = {}
    season_list_membership: dict[tuple[int, int], list[int]] = {}
    if user_list_ids and all_tmdb_ids:
        q = await db.execute(
            select(Media.tmdb_id, Media.media_type, ListItem.season_number, ListItem.list_id)
            .join(ListItem, ListItem.media_id == Media.id)
            .where(ListItem.list_id.in_(user_list_ids), Media.tmdb_id.in_(all_tmdb_ids))
            .distinct()
        )
        for row_tmdb_id, row_media_type, row_season_number, list_id in q.all():
            if row_season_number is None:
                list_membership.setdefault((row_media_type.value, row_tmdb_id), []).append(list_id)
            else:
                season_list_membership.setdefault((row_tmdb_id, row_season_number), []).append(list_id)

    # --- Collection pct and watched status for shows ---
    show_pct: dict[int, int] = {}
    show_aired_count: dict[int, int] = {}
    if show_tmdb_ids:
        # Total episodes from TMDB metadata.
        # Check local DB first for existing show rows.
        shows_meta_q = await db.execute(
            select(ShowModel.tmdb_id, ShowModel.tmdb_data, ShowModel.status)
            .where(ShowModel.tmdb_id.in_(show_tmdb_ids))
        )
        total_map: dict[int, int] = {}
        show_status_map: dict[int, str] = {}
        show_seasons_map: dict[int, list] = {}
        show_ep_tmdb_ids: dict[int, set[int]] = {} # show_tmdb_id -> {ep_tmdb_id, ...}

        for show_tmdb_id, tmdb_data, status in shows_meta_q.all():
            seasons = (tmdb_data or {}).get("seasons", [])
            show_status_map[show_tmdb_id] = status or ""
            show_seasons_map[show_tmdb_id] = seasons
            total_map[show_tmdb_id] = sum(
                s.get("episode_count", 0) for s in seasons if s.get("season_number", 0) != 0
            )

        # 2. For shows not in local DB (or to ensure accuracy), fetch details from TMDB
        missing_show_ids = [tid for tid in show_tmdb_ids if tid not in total_map]
        
        # We also need to get ALL episode TMDB IDs for these shows to correctly identify
        # watched episodes that might not have a show_id link.
        # This is expensive, so we only do it if the user has watched episodes.
        tmdb_key = await get_user_tmdb_key(db, user_id)
        if show_tmdb_ids and check_tmdb_key(tmdb_key):
            async def fetch_show_and_seasons(tid: int):
                try:
                    data = await tmdb.get_show(tid, api_key=tmdb_key)
                    ep_ids = set()
                    # We need to fetch each season to get the episode IDs.
                    # This is too slow for 20 shows. 
                    # INSTEAD: Let's use the show_id join but ALSO try to match by TMDB ID 
                    # if we can find which episodes belong to which show.
                    # Actually, mark_show_watched ALREADY ENSURES show_id is set.
                    # If it's NOT set, it's a legacy or sync issue.
                    return tid, data, ep_ids
                except Exception:
                    return tid, None, set()

            if missing_show_ids:
                try:
                    missing_results = await asyncio.wait_for(
                        asyncio.gather(*[fetch_show_and_seasons(tid) for tid in missing_show_ids]),
                        timeout=_TMDB_FANOUT_TIMEOUT,
                    )
                except (asyncio.TimeoutError, tmdb.TMDBUnavailable):
                    missing_results = []
                for tid, data, _ in missing_results:
                    if data:
                        seasons = data.get("seasons", [])
                        show_status_map[tid] = data.get("status", "")
                        show_seasons_map[tid] = seasons
                        total_map[tid] = sum(
                            s.get("episode_count", 0) for s in seasons if s.get("season_number", 0) != 0
                        )

        # Count distinct watched episodes per show, deduplicated by (season, episode).
        # We find episodes by their show_id link.
        # Primary path: show_id -> ShowModel.id -> ShowModel.tmdb_id
        # Recomputed here from scratch (duplicates the "Watched state" block
        # above) - shows mid-rewatch must stay excluded and keep the
        # progress-based counts computed there, not be overwritten with
        # full-history counts.
        if non_rewatching_tmdb_ids:
            watched_eps_sq = (
                select(ShowModel.tmdb_id.label("show_tmdb_id"), Media.season_number, Media.episode_number)
                .join(WatchEvent, WatchEvent.media_id == Media.id)
                .join(ShowModel, ShowModel.id == Media.show_id)
                .where(
                    WatchEvent.user_id == user_id,
                    WatchEvent.completed == True,
                    Media.media_type == MediaType.episode,
                    Media.season_number.isnot(None),
                    Media.season_number != 0,
                    Media.episode_number.isnot(None),
                    ShowModel.tmdb_id.in_(non_rewatching_tmdb_ids),
                )
                .group_by(ShowModel.tmdb_id, Media.season_number, Media.episode_number)
                .subquery()
            )
            watched_count_q = await db.execute(
                select(watched_eps_sq.c.show_tmdb_id, func.count())
                .group_by(watched_eps_sq.c.show_tmdb_id)
            )
            show_watched_count_map.update({r[0]: r[1] for r in watched_count_q.all()})

            # Season-scoped watched counts, from the same dedup subquery. Shows
            # currently mid-rewatch are excluded here too (they're excluded from
            # non_rewatching_tmdb_ids above), so a season of a show being rewatched
            # will under-count until the rewatch finishes - a known limitation.
            if season_items:
                season_watched_q = await db.execute(
                    select(watched_eps_sq.c.show_tmdb_id, watched_eps_sq.c.season_number, func.count())
                    .group_by(watched_eps_sq.c.show_tmdb_id, watched_eps_sq.c.season_number)
                )
                season_watched_count_map = {(r[0], r[1]): r[2] for r in season_watched_q.all()}

        # Count distinct collected episodes per show
        ep_dedup_sq = (
            select(ShowModel.tmdb_id.label("show_tmdb_id"), Media.season_number, Media.episode_number)
            .join(Collection, Collection.media_id == Media.id)
            .join(ShowModel, ShowModel.id == Media.show_id)
            .where(
                Collection.user_id == user_id,
                Media.media_type == MediaType.episode,
                Media.season_number.isnot(None),
                Media.season_number != 0,
                Media.episode_number.isnot(None),
                ShowModel.tmdb_id.in_(show_tmdb_ids),
            )
            .group_by(ShowModel.tmdb_id, Media.season_number, Media.episode_number)
            .subquery()
        )
        collected_q = await db.execute(
            select(ep_dedup_sq.c.show_tmdb_id, func.count())
            .group_by(ep_dedup_sq.c.show_tmdb_id)
        )
        collected_map = {r[0]: r[1] for r in collected_q.all()}

        if season_items:
            season_collected_q = await db.execute(
                select(ep_dedup_sq.c.show_tmdb_id, ep_dedup_sq.c.season_number, func.count())
                .group_by(ep_dedup_sq.c.show_tmdb_id, ep_dedup_sq.c.season_number)
            )
            season_collected_count_map = {(r[0], r[1]): r[2] for r in season_collected_q.all()}

        for tmdb_id in show_tmdb_ids:
            total = total_map.get(tmdb_id, 0)
            collected = collected_map.get(tmdb_id, 0)
            show_pct[tmdb_id] = min(100, int((collected / total) * 100)) if total > 0 else 0

        # --- Aired counts for 'watched' logic ---
        show_aired_count = {tid: total_map.get(tid, 0) for tid in show_tmdb_ids}

        # For shows between 0–100% that are still active (not Ended/Canceled), the stored
        # episode_count includes unaired episodes. Make parallelised live TMDB calls to get
        # last_episode_to_air and calculate against actually-aired episodes only.
        # If a caller already has last_episode_to_air (e.g. detail page), it can pre-populate
        # _last_episode_to_air on the item to skip the redundant fetch.
        prefetched: dict[int, dict] = {
            item["tmdb_id"]: item["_last_episode_to_air"]
            for item in items
            if item.get("type") == "series" and item.get("_last_episode_to_air")
        }
        FINAL_STATUSES = {"Ended", "Canceled"}
        needs_live_call = [
            tid for tid in show_tmdb_ids
            if tid not in prefetched
            and (0 < show_pct.get(tid, 0) < 100 or 0 < show_watched_count_map.get(tid, 0))
            and show_status_map.get(tid, "") not in FINAL_STATUSES
        ]
        if needs_live_call:
            tmdb_key = await get_user_tmdb_key(db, user_id)
            if check_tmdb_key(tmdb_key):
                async def fetch_last_aired(tid: int) -> tuple[int, dict | None]:
                    try:
                        return tid, await tmdb.get_show_light(tid, api_key=tmdb_key)
                    except Exception:
                        return tid, None

                try:
                    live_results = await asyncio.wait_for(
                        asyncio.gather(*[fetch_last_aired(tid) for tid in needs_live_call]),
                        timeout=_TMDB_FANOUT_TIMEOUT,
                    )
                except (asyncio.TimeoutError, tmdb.TMDBUnavailable):
                    live_results = []
                for tid, data in live_results:
                    if data and data.get("last_episode_to_air"):
                        prefetched[tid] = data["last_episode_to_air"]

        for tid, last_ep in prefetched.items():
            if not last_ep:
                continue
            last_season = last_ep.get("season_number", 0)
            last_ep_num = last_ep.get("episode_number", 0)
            seasons = show_seasons_map.get(tid, [])
            # Sum completed seasons before the current airing season, plus episodes aired so far in it.
            aired_total = sum(
                s.get("episode_count", 0)
                for s in seasons
                if 0 < s.get("season_number", 0) < last_season
            ) + last_ep_num
            show_aired_count[tid] = aired_total
            collected = collected_map.get(tid, 0)
            show_pct[tid] = min(100, int((collected / aired_total) * 100)) if aired_total > 0 else 0

        # Now we can accurately set watched_shows
        watched_shows = {
            tid for tid in show_tmdb_ids
            if show_watched_count_map.get(tid, 0) > 0
            and show_watched_count_map.get(tid, 0) >= show_aired_count.get(tid, 0)
        }

    # --- Collection state for movies/episodes ---
    collected_movie_ids: set[int] = set()
    if movie_tmdb_ids:
        coll_q = await db.execute(
            select(Media.tmdb_id)
            .join(Collection, Collection.media_id == Media.id)
            .where(Collection.user_id == user_id, Media.tmdb_id.in_(movie_tmdb_ids), Media.media_type == MediaType.movie)
            .distinct()
        )
        collected_movie_ids = {r[0] for r in coll_q.all()}

    collected_ep_ids: set[int] = set()
    if ep_tmdb_ids:
        coll_q = await db.execute(
            select(Media.tmdb_id)
            .join(Collection, Collection.media_id == Media.id)
            .where(Collection.user_id == user_id, Media.tmdb_id.in_(ep_tmdb_ids), Media.media_type == MediaType.episode)
            .distinct()
        )
        collected_ep_ids = {r[0] for r in coll_q.all()}

    # --- User ratings ---
    # Only fetch show/movie-level ratings (season_number IS NULL); season-specific ratings
    # are fetched separately in the show detail endpoints.
    user_ratings: dict[tuple, float] = {}
    if all_tmdb_ids:
        ratings_q = await db.execute(
            select(Media.tmdb_id, Media.media_type, func.max(Rating.rating))
            .join(Rating, Rating.media_id == Media.id)
            .where(
                Rating.user_id == user_id,
                Media.tmdb_id.in_(all_tmdb_ids),
                Rating.season_number.is_(None),
            )
            .group_by(Media.tmdb_id, Media.media_type)
        )
        for tmdb_id, media_type, rating_val in ratings_q.all():
            user_ratings[(tmdb_id, media_type.value)] = rating_val

    # --- Play count (detail view only) ---
    play_count_map: dict[int, int] = {}
    if len(items) == 1:
        item0 = items[0]
        tid0 = item0.get("tmdb_id")
        t0 = item0.get("type")
        if tid0 and t0 in ("movie", "episode"):
            mt0 = MediaType.movie if t0 == "movie" else MediaType.episode
            pc_q = await db.execute(
                select(func.count(WatchEvent.id))
                .join(Media, Media.id == WatchEvent.media_id)
                .where(
                    WatchEvent.user_id == user_id,
                    Media.tmdb_id == tid0,
                    Media.media_type == mt0,
                )
            )
            play_count_map[tid0] = pc_q.scalar() or 0

    # --- Most recent play date (#317) ---
    # Movies and episodes only; plays with an unknown date don't count.
    last_watched_map: dict = {}
    play_tmdb_ids = movie_tmdb_ids + ep_tmdb_ids
    if play_tmdb_ids:
        lw_q = await db.execute(
            select(Media.tmdb_id, Media.media_type, func.max(WatchEvent.watched_at))
            .join(WatchEvent, WatchEvent.media_id == Media.id)
            .where(
                WatchEvent.user_id == user_id,
                WatchEvent.completed == True,
                WatchEvent.watched_at.isnot(None),
                Media.tmdb_id.in_(play_tmdb_ids),
                Media.media_type.in_([MediaType.movie, MediaType.episode]),
            )
            .group_by(Media.tmdb_id, Media.media_type)
        )
        for lw_tmdb_id, lw_type, lw_at in lw_q.all():
            last_watched_map[(lw_tmdb_id, lw_type.value)] = lw_at

    # --- Apply to items ---
    for item in items:
        tid = item.get("tmdb_id")
        t = item.get("type")
        if t == "movie":
            item["watched"] = tid in watched_movies
            in_lib = tid in collected_movie_ids
            item["in_library"] = in_lib
            item["collection_pct"] = 100 if in_lib else 0
        elif t == "series" and item.get("season_number") is not None:
            # A season list item - state scoped to just that season's episodes,
            # not the whole show (see season_items above).
            sn = item["season_number"]
            season_total = next(
                (s.get("episode_count", 0) for s in show_seasons_map.get(tid, []) if s.get("season_number") == sn),
                0,
            )
            collected = season_collected_count_map.get((tid, sn), 0)
            watched = season_watched_count_map.get((tid, sn), 0)
            item["collection_pct"] = min(100, int((collected / season_total) * 100)) if season_total > 0 else 0
            item["in_library"] = collected > 0
            item["watch_pct"] = min(100, int((watched / season_total) * 100)) if season_total > 0 else 0
            item["watched"] = season_total > 0 and watched >= season_total
            item["watch_started"] = watched > 0
        elif t == "series":
            item["watched"] = tid in watched_shows
            pct = show_pct.get(tid, 0)
            item["collection_pct"] = pct
            item["in_library"] = pct > 0
            _w = show_watched_count_map.get(tid, 0)
            _a = show_aired_count.get(tid, 0)
            item["watch_pct"] = min(100, int((_w / _a) * 100)) if _a > 0 else 0
            # watch_pct rounds down to 0 for e.g. 1 watched out of 200+ episodes -
            # this is the exact boolean the "watched" state pill needs, so it
            # doesn't have to (mis)infer "any progress" from a rounded percentage.
            item["watch_started"] = _w > 0
        elif t == "episode":
            item["watched"] = tid in watched_episodes
            in_lib = tid in collected_ep_ids
            item["in_library"] = in_lib
            item["collection_pct"] = 100 if in_lib else 0
        else:
            item["watched"] = False
            item["collection_pct"] = 0
            item["in_library"] = False

        if t == "series" and item.get("season_number") is not None:
            item["in_lists"] = season_list_membership.get((tid, item["season_number"]), [])
        else:
            item["in_lists"] = list_membership.get((t, tid), [])
        item["is_monitored"] = monitored_status.get(tid, False)
        item["request_enabled"] = request_enabled_map.get(tid, False)
        item["request_status"] = request_status_map.get(tid)
        item["user_rating"] = user_ratings.get((tid, t))
        item["play_count"] = play_count_map.get(tid, 0)
        if t in ("movie", "episode"):
            lw = last_watched_map.get((tid, t)) if item["watched"] else None
            item["last_watched_at"] = lw.isoformat() if lw else None
        _attach_episode_order_fields(item, order_keys, order_positions)

    return items


async def _get_global_settings(db: AsyncSession) -> GlobalSettings | None:
    if "global_settings" not in db.info:
        result = await db.execute(select(GlobalSettings).where(GlobalSettings.id == 1))
        db.info["global_settings"] = result.scalar_one_or_none()
    return db.info["global_settings"]


async def require_anon_nav_allowed(db: AsyncSession) -> None:
    """Raise 401 unless the admin has enabled logged-out navigation and a
    global TMDB key is set. Called by read-only detail/list endpoints when
    their optional-auth dependency resolves to no user - re-checked here
    since these endpoints are reachable directly, not just through a page
    the frontend middleware already gated."""
    gs = await _get_global_settings(db)
    if not (gs and gs.enable_logged_out_navigation and gs.tmdb_api_key):
        raise HTTPException(status_code=401, detail="Not authenticated")


async def get_user_tmdb_key(db: AsyncSession, user_id: int) -> str | None:
    cache_key = f"tmdb_key_{user_id}"
    if cache_key not in db.info:
        result = await db.execute(select(UserSettings).where(UserSettings.user_id == user_id))
        settings_row = result.scalar_one_or_none()
        if settings_row and settings_row.tmdb_api_key:
            db.info[cache_key] = settings_row.tmdb_api_key
        else:
            gs = await _get_global_settings(db)
            db.info[cache_key] = gs.tmdb_api_key if gs else None
    return db.info[cache_key]


def _effective_radarr(user_settings: UserSettings | None, global_settings: GlobalSettings | None):
    """Return the settings object whose Radarr config is fully configured, user first."""
    for s in (user_settings, global_settings):
        if s and all([s.radarr_url, s.radarr_token, s.radarr_root_folder, s.radarr_quality_profile]):
            return s
    return None


def _effective_sonarr(user_settings: UserSettings | None, global_settings: GlobalSettings | None):
    """Return the settings object whose Sonarr config is fully configured, user first."""
    for s in (user_settings, global_settings):
        if s and all([s.sonarr_url, s.sonarr_token, s.sonarr_root_folder, s.sonarr_quality_profile]):
            return s
    return None


def check_tmdb_key(api_key: str | None) -> bool:
    if api_key:
        return True
    return bool(getattr(tmdb.settings, "tmdb_api_key", None))


def _extract_movie_certification(data: dict, country: str = "US") -> str | None:
    for entry in data.get("release_dates", {}).get("results", []):
        if entry.get("iso_3166_1") == country:
            for rd in entry.get("release_dates", []):
                cert = rd.get("certification", "").strip()
                if cert:
                    return cert
    return None


def _extract_movie_release_dates(data: dict, country: str = "US") -> dict:
    results = data.get("release_dates", {}).get("results", [])
    us_entry = next((e for e in results if e.get("iso_3166_1") == country), None)
    digital = physical = None
    if us_entry:
        for rd in us_entry.get("release_dates", []):
            t = rd.get("type")
            d = (rd.get("release_date") or "")[:10] or None
            if t == 4 and not digital:
                digital = d
            elif t == 5 and not physical:
                physical = d
    return {"digital": digital, "physical": physical}


def _extract_show_content_rating(data: dict, country: str = "US") -> str | None:
    for entry in data.get("content_ratings", {}).get("results", []):
        if entry.get("iso_3166_1") == country:
            rating = entry.get("rating", "").strip()
            if rating:
                return rating
    return None


def format_media(media: Media) -> dict:
    from core.enrichment import is_unmapped_tvdb_episode

    cast = []
    raw_cast = (media.tmdb_data or {}).get("cast", [])
    for c in raw_cast:
        cast.append(
            {
                "tmdb_id": c.get("id"),
                "name": c.get("name"),
                "character": c.get("character"),
                "profile_path": tmdb.poster_url(c.get("profile_path"))
                if c.get("profile_path")
                else None,
            }
        )

    return {
        "id": media.id,
        "tmdb_id": media.tmdb_id,
        "tvdb_id": media.tvdb_id,
        "imdb_id": media.imdb_id,
        "type": media.media_type,
        "title": media.title,
        "original_title": media.original_title,
        "overview": media.overview,
        "poster_path": media.poster_path,
        "backdrop_path": media.backdrop_path,
        "release_date": media.release_date,
        "runtime": media.runtime,
        "tmdb_rating": media.tmdb_rating,
        "tagline": media.tagline,
        "status": media.status,
        "season_number": media.season_number,
        "episode_number": media.episode_number,
        "show_title": media.show.title if media.show else None,
        "show_tmdb_id": media.show.tmdb_id if media.show else None,
        "show_tvdb_id": media.show.tvdb_id if media.show else None,
        "show_poster_path": media.show.poster_path if media.show else None,
        "show_backdrop_path": media.show.backdrop_path if media.show else None,
        "tvdb_sourced": is_unmapped_tvdb_episode(media),
        "genres": (media.tmdb_data or {}).get("genres", []),
        "cast": cast[:12],
        "collection": (media.tmdb_data or {}).get("collection"),
        "adult": media.adult,
        "has_mid_credits_scene": (media.tmdb_data or {}).get("has_mid_credits_scene", False),
        "has_post_credits_scene": (media.tmdb_data or {}).get("has_post_credits_scene", False),
    }


_poster_wall_cache: dict = {"data": None, "ts": 0.0}
_POSTER_WALL_TTL = 3600

# Point-in-time snapshot of trending titles, used as the poster-wall fallback
# for instances with no TMDB key configured (or when a live fetch fails), so
# the logged-out landing page still shows real posters instead of abstract
# tiles. Will look dated over time - that's an acceptable tradeoff since it's
# only ever a fallback.
_FALLBACK_POSTERS: list[dict] = [
    {"poster_path": "/iPOn6DinuVyLY17YM9mKuPofV08.jpg", "title": "Spider-Man: Brand New Day", "media_type": "movie"},
    {"poster_path": "/4LwvU9SZc8QQzW1X1FAPhNbXnEU.jpg", "title": "Minions & Monsters", "media_type": "movie"},
    {"poster_path": "/5rhTDKUhPYvpdQIijFIs5VoWsON.jpg", "title": "The Odyssey", "media_type": "movie"},
    {"poster_path": "/sfQtVlIHljToOwYjhe21KPGzZWK.jpg", "title": "Toy Story 5", "media_type": "movie"},
    {"poster_path": "/fYXqpgPmHMphSF2W30GbTeJVIa5.jpg", "title": "The End of Oak Street", "media_type": "movie"},
    {"poster_path": "/b7Dr8Chzse8VagexAporUu2RtLx.jpg", "title": "The Invite", "media_type": "movie"},
    {"poster_path": "/bRwnj8WEKBCvmfeUNOukJPwB43K.jpg", "title": "Obsession", "media_type": "movie"},
    {"poster_path": "/6JU7E8Vv2M11egkctWVOScxWR75.jpg", "title": "The Last House", "media_type": "movie"},
    {"poster_path": "/jzPwsojjFStf5lR5Nm07w2hH56G.jpg", "title": "Avengers: Doomsday", "media_type": "movie"},
    {"poster_path": "/dgTKahWonzVLeN8Lm22WR2S7D0A.jpg", "title": "Don't Say Good Luck", "media_type": "movie"},
    {"poster_path": "/rS7byWK9cfPfdLeFNlRIaJxH9mN.jpg", "title": "Camp Rock 3", "media_type": "movie"},
    {"poster_path": "/rhGx6E3qRNMgj3i5su2oukNHwIQ.jpg", "title": "Backrooms", "media_type": "movie"},
    {"poster_path": "/1QCWdqzTfh2x9UylVpspIU6QTuM.jpg", "title": "Supergirl", "media_type": "movie"},
    {"poster_path": "/AnJ8IQJI23hNpYXVNaythu061Ru.jpg", "title": "Disclosure Day", "media_type": "movie"},
    {"poster_path": "/6CdoTKnRQHJkjRGxTefFGkPQplB.jpg", "title": "Young Washington", "media_type": "movie"},
    {"poster_path": "/yihdXomYb5kTeSivtFndMy5iDmf.jpg", "title": "Project Hail Mary", "media_type": "movie"},
    {"poster_path": "/4tTrW9dXCByS5wt2pXVWb58zNjz.jpg", "title": "Insidious: Out of the Further", "media_type": "movie"},
    {"poster_path": "/zP19YO60jwEsfKd5Qf1UvA5uJu8.jpg", "title": "The Furious", "media_type": "movie"},
    {"poster_path": "/uRxrNXQWkHoENm3nwVOZDYSCx2F.jpg", "title": "Evil Dead Burn", "media_type": "movie"},
    {"poster_path": "/3sgnSfNT27Bx5O5ukr7B26mhEQq.jpg", "title": "Avatar Aang: The Last Airbender", "media_type": "movie"},
    {"poster_path": "/gpC7h43xPMEV3goYMQShfJbTtLq.jpg", "title": "Lanterns", "media_type": "series"},
    {"poster_path": "/f1VCQIG2iCyOookdgOzwtUpwWC0.jpg", "title": "Reacher", "media_type": "series"},
    {"poster_path": "/7V0Ebks0GgpKvQ7QbLAIdX5dos4.jpg", "title": "House of the Dragon", "media_type": "series"},
    {"poster_path": "/dB4EDhre2dsC2kxYDavyKWqLQwi.jpg", "title": "One Piece", "media_type": "series"},
    {"poster_path": "/gMYZZvnkVNTqSVnVCphWbPXwWwb.jpg", "title": "Silo", "media_type": "series"},
    {"poster_path": "/rzpHPSEgPTpRs8EHbygwsOw7jC0.jpg", "title": "Lioness", "media_type": "series"},
    {"poster_path": "/xsrkiXg8EuNNtbPtbmvCxg95gK7.jpg", "title": "Lucky", "media_type": "series"},
    {"poster_path": "/uRHsiw1wLxPHFXkkv4Ix1s0O6f4.jpg", "title": "Ted Lasso", "media_type": "series"},
    {"poster_path": "/2HKBc5UiFw8JrruHq8S1Y7TnlW0.jpg", "title": "X-Men '97", "media_type": "series"},
    {"poster_path": "/2EewmxXe72ogD0EaWM8gqa0ccIw.jpg", "title": "Bleach", "media_type": "series"},
    {"poster_path": "/7yUY1HUyQuybbvkAAhLzQ7x1l9g.jpg", "title": "A Shop for Killers", "media_type": "series"},
    {"poster_path": "/eM8bbTn8C8vUwwS6upzzm7gX31u.jpg", "title": "Futurama", "media_type": "series"},
    {"poster_path": "/43iXOUo8dw7KfllwOnuu8JSyqFt.jpg", "title": "Forging Justice", "media_type": "series"},
    {"poster_path": "/oHqYrPAsIiTD5m4DuxumV4er8BU.jpg", "title": "Re:ZERO -Starting Life in Another World-", "media_type": "series"},
    {"poster_path": "/fhpa8B6USatHybK04XBbPAB6Mlz.jpg", "title": "My Brilliant Career", "media_type": "series"},
    {"poster_path": "/Q9u5ZSrthOuwkULV41VUqE8vRV.jpg", "title": "Mystic Nine", "media_type": "series"},
    {"poster_path": "/cThLWEGs6BEqY0QZMbU4FAeWwPT.jpg", "title": "Sterling Point", "media_type": "series"},
    {"poster_path": "/in1R2dDc421JxsoRWaIIAqVI2KE.jpg", "title": "The Boys", "media_type": "series"},
    {"poster_path": "/WGyAyBPncfuu8MZhLY9RtfZPM0.jpg", "title": "VisionQuest", "media_type": "series"},
    {"poster_path": "/wP0GdqwVu2g1y3q1KzBXuSrdTvX.jpg", "title": "The Shards", "media_type": "series"},
]


_PERSON_PAGE_SIZE = 20


_COLLECTION_CHECKS = {
    "in": lambda i: bool(i.get("in_library")),
    "out": lambda i: not i.get("in_library"),
}
_WATCH_CHECKS = {
    "watched": lambda i: bool(i.get("watched")),
    "unwatched": lambda i: not i.get("watched") and not i.get("watch_started"),
    "started": lambda i: bool(i.get("watch_started")) and not i.get("watched"),
}
_ARR_CHECKS = {
    "added": lambda i: bool(i.get("is_monitored")),
    "notadded": lambda i: not i.get("is_monitored"),
}
# in_list = in|out: membership of any of the user's lists (#255).
_IN_LIST_CHECKS = {
    "in": lambda i: bool(i.get("in_lists")),
    "out": lambda i: not i.get("in_lists"),
}




def _enrich_movie_list(results: list[dict], library_ids: set[int]) -> list[dict]:
    return [
        {
            "id": None,
            "tmdb_id": r["id"],
            "type": MediaType.movie,
            "title": r.get("title"),
            "poster_path": tmdb.poster_url(r.get("poster_path")),
            "backdrop_path": tmdb.poster_url(r.get("backdrop_path"), size="w1280"),
            "release_date": r.get("release_date"),
            "tmdb_rating": r.get("vote_average"),
            "in_library": r["id"] in library_ids,
            "adult": r.get("adult", False),
        }
        for r in results if r.get("id")
    ]


def _enrich_show_list(results: list[dict], library_ids: set[int]) -> list[dict]:
    return [
        {
            "id": None,
            "tmdb_id": r["id"],
            "type": MediaType.series,
            "title": r.get("name"),
            "poster_path": tmdb.poster_url(r.get("poster_path")),
            "backdrop_path": tmdb.poster_url(r.get("backdrop_path"), size="w1280"),
            "release_date": r.get("first_air_date"),
            "tmdb_rating": r.get("vote_average"),
            "in_library": r["id"] in library_ids,
            "adult": r.get("adult", False),
        }
        for r in results if r.get("id")
    ]


async def _movie_library_ids(db: AsyncSession, user_id: int, tmdb_ids: list[int]) -> set[int]:
    q = await db.execute(
        select(Media.tmdb_id)
        .join(Collection, Collection.media_id == Media.id)
        .where(Collection.user_id == user_id, Media.tmdb_id.in_(tmdb_ids), Media.media_type == MediaType.movie)
        .distinct()
    )
    return {row[0] for row in q.all()}


async def _show_library_ids(db: AsyncSession, user_id: int, tmdb_ids: list[int]) -> set[int]:
    q = await db.execute(
        select(ShowModel.tmdb_id)
        .join(Media, Media.show_id == ShowModel.id)
        .join(Collection, Collection.media_id == Media.id)
        .where(Collection.user_id == user_id, ShowModel.tmdb_id.in_(tmdb_ids))
        .distinct()
    )
    return {row[0] for row in q.all()}


async def _dropped_tmdb_ids(db: AsyncSession, user_id: int) -> tuple[set[int], set[int]]:
    """Dropped movie/show tmdb_ids for a user, so any recommendation surface
    can exclude them (#117) - dropped_movies/dropped_shows store local ids,
    so this resolves them to the tmdb_id space recommendation results live in."""
    settings_q = await db.execute(select(UserSettings).where(UserSettings.user_id == user_id))
    settings = settings_q.scalar_one_or_none()
    if not settings:
        return set(), set()

    movie_ids: set[int] = set()
    if settings.dropped_movies:
        q = await db.execute(select(Media.tmdb_id).where(Media.id.in_(settings.dropped_movies), Media.tmdb_id.isnot(None)))
        movie_ids = {row[0] for row in q.all()}

    show_ids: set[int] = set()
    if settings.dropped_shows:
        q = await db.execute(select(ShowModel.tmdb_id).where(ShowModel.id.in_(settings.dropped_shows), ShowModel.tmdb_id.isnot(None)))
        show_ids = {row[0] for row in q.all()}

    return movie_ids, show_ids


async def top_rated_movies(
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(get_optional_user_or_api_key),
):
    if current_user is None:
        await require_anon_nav_allowed(db)
    effective_user_id = current_user.id if current_user else ANON_USER_ID
    tmdb_key = await get_user_tmdb_key(db, effective_user_id)
    if not check_tmdb_key(tmdb_key):
        return {"results": []}
    try:
        data = await tmdb.get_top_rated_movies(api_key=tmdb_key)
        results = data.get("results", [])
        ids = [r["id"] for r in results if r.get("id")]
        lib = await _movie_library_ids(db, effective_user_id, ids)
        items = _enrich_movie_list(results, lib)
        await enrich_with_state(db, effective_user_id, items)
        return {"results": items}
    except Exception:
        return {"results": []}


async def top_rated_shows(
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(get_optional_user_or_api_key),
):
    if current_user is None:
        await require_anon_nav_allowed(db)
    effective_user_id = current_user.id if current_user else ANON_USER_ID
    tmdb_key = await get_user_tmdb_key(db, effective_user_id)
    if not check_tmdb_key(tmdb_key):
        return {"results": []}
    try:
        data = await tmdb.get_top_rated_shows(api_key=tmdb_key)
        results = data.get("results", [])
        ids = [r["id"] for r in results if r.get("id")]
        lib = await _show_library_ids(db, effective_user_id, ids)
        items = _enrich_show_list(results, lib)
        await enrich_with_state(db, effective_user_id, items)
        return {"results": items}
    except Exception:
        return {"results": []}


# TMDB watch provider IDs for reference:
# Netflix=8, Amazon Prime=9, Apple TV+=350, Disney+=337, Max=1899, Hulu=15
async def for_you(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    import random
    from models.profile import UserProfileData

    cached = _FOR_YOU_CACHE.get(current_user.id)
    if cached and (_time.monotonic() - cached[0]) < _FOR_YOU_TTL:
        return cached[1]

    tmdb_key = await get_user_tmdb_key(db, current_user.id)
    if not check_tmdb_key(tmdb_key):
        return {"results": []}

    profile_q = await db.execute(
        select(UserProfileData).where(UserProfileData.user_id == current_user.id)
    )
    profile = profile_q.scalar_one_or_none()

    if not profile:
        return {"results": []}

    movie_genres = profile.movie_genres or []
    show_genres = profile.show_genres or []
    disliked_genres: set[str] = set(profile.disliked_genres or [])
    language: str | None = getattr(profile, "content_language", None)

    if not movie_genres and not show_genres:
        return {"results": []}

    selected_movie_genres = random.sample(movie_genres, min(2, len(movie_genres)))
    selected_show_genres = random.sample(show_genres, min(2, len(show_genres)))

    movie_coros = []
    show_coros = []

    for genre_name in selected_movie_genres:
        genre_id = MOVIE_GENRE_IDS.get(genre_name)
        if genre_id:
            movie_coros.append(tmdb.discover_movies(
                genre_id=genre_id,
                sort_by="popularity.desc",
                with_original_language=language,
                api_key=tmdb_key,
            ))

    for genre_name in selected_show_genres:
        genre_id = TV_GENRE_IDS.get(genre_name)
        if genre_id:
            show_coros.append(tmdb.discover_shows(
                genre_id=genre_id,
                sort_by="popularity.desc",
                with_original_language=language,
                api_key=tmdb_key,
            ))

    if not movie_coros and not show_coros:
        return {"results": []}

    all_results = await asyncio.gather(*(movie_coros + show_coros), return_exceptions=True)

    num_movie_coros = len(movie_coros)
    movie_raw: list[dict] = []
    show_raw: list[dict] = []

    for i, res in enumerate(all_results):
        if isinstance(res, Exception):
            continue
        raw = res.get("results", [])[:8]
        if i < num_movie_coros:
            movie_raw.extend(raw)
        else:
            show_raw.extend(raw)

    movie_liked_set = set(movie_genres)
    show_liked_set = set(show_genres)

    seen: set[int] = set()
    unique_movies: list[dict] = []
    for r in _filter_disliked(movie_raw, disliked_genres, movie_liked_set, MOVIE_GENRE_NAMES):
        rid = r.get("id")
        if rid and rid not in seen:
            seen.add(rid)
            unique_movies.append(r)

    seen2: set[int] = set()
    unique_shows: list[dict] = []
    for r in _filter_disliked(show_raw, disliked_genres, show_liked_set, TV_GENRE_NAMES):
        rid = r.get("id")
        if rid and rid not in seen2:
            seen2.add(rid)
            unique_shows.append(r)

    movie_ids = [r["id"] for r in unique_movies]
    show_ids = [r["id"] for r in unique_shows]

    movie_lib = await _movie_library_ids(db, current_user.id, movie_ids) if movie_ids else set()
    show_lib = await _show_library_ids(db, current_user.id, show_ids) if show_ids else set()

    movie_items = _enrich_movie_list(unique_movies, movie_lib)
    show_items = _enrich_show_list(unique_shows, show_lib)

    combined = movie_items + show_items
    random.shuffle(combined)

    await enrich_with_state(db, current_user.id, combined)
    # Dropped items must never come back as a recommendation (#117).
    dropped_movie_ids, dropped_show_ids = await _dropped_tmdb_ids(db, current_user.id)
    unwatched = [
        item for item in combined
        if not item.get("watched")
        and item.get("tmdb_id") not in (dropped_movie_ids if item.get("type") == MediaType.movie else dropped_show_ids)
    ]
    result = {"results": unwatched[:20]}
    _FOR_YOU_CACHE[current_user.id] = (_time.monotonic(), result)
    return result


async def streaming(
    provider_id: int,
    type: MediaType = Query(MediaType.movie),
    watch_region: str = Query("US"),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(get_optional_user_or_api_key),
):
    if current_user is None:
        await require_anon_nav_allowed(db)
    effective_user_id = current_user.id if current_user else ANON_USER_ID
    tmdb_key = await get_user_tmdb_key(db, effective_user_id)
    if not check_tmdb_key(tmdb_key):
        return {"results": []}
    try:
        if type == MediaType.movie:
            data = await tmdb.discover_movies(
                watch_provider_id=provider_id,
                watch_region=watch_region,
                api_key=tmdb_key,
            )
            results = data.get("results", [])
            ids = [r["id"] for r in results if r.get("id")]
            lib = await _movie_library_ids(db, effective_user_id, ids)
            items = _enrich_movie_list(results, lib)
        else:
            data = await tmdb.discover_shows(
                watch_provider_id=provider_id,
                watch_region=watch_region,
                api_key=tmdb_key,
            )
            results = data.get("results", [])
            ids = [r["id"] for r in results if r.get("id")]
            lib = await _show_library_ids(db, effective_user_id, ids)
            items = _enrich_show_list(results, lib)
        await enrich_with_state(db, effective_user_id, items)
        return {"results": items}
    except Exception:
        return {"results": []}


async def get_where_to_watch(
    db: AsyncSession,
    user_id: int,
    tmdb_id: int,
    media_type: MediaType,
    media: "Media | None" = None,
    show: "ShowModel | None" = None,
    tmdb_key: str | None = None,
) -> list[dict]:
    """Return a deduplicated list of local servers and streaming services where this title is available."""
    sources: list[dict] = []
    seen_names: set[str] = set()

    def _add(entry: dict) -> None:
        key = (entry["type"], entry["name"])
        if key not in seen_names:
            seen_names.add(key)
            sources.append(entry)

    # ── Local media servers ───────────────────────────────────────────────────
    if media_type == MediaType.movie:
        # Query across ALL Media rows for this tmdb_id so that a manually-matched
        # movie whose CollectionFile lives on a different row is still found.
        all_media_ids_q = await db.execute(
            select(Media.id)
            .join(Collection, Collection.media_id == Media.id)
            .where(
                Media.tmdb_id == tmdb_id,
                Media.media_type == MediaType.movie,
                Collection.user_id == user_id,
            )
        )
        all_media_ids = [r[0] for r in all_media_ids_q.all()]
        if all_media_ids:
            files_q = await db.execute(
                select(CollectionFile, MediaServerConnection)
                .join(Collection, Collection.id == CollectionFile.collection_id)
                .outerjoin(MediaServerConnection, MediaServerConnection.id == CollectionFile.connection_id)
                .where(Collection.media_id.in_(all_media_ids), Collection.user_id == user_id)
            )
            for cf, conn in files_q.all():
                name = conn.name if conn else cf.source.value.title()
                _add({"type": cf.source.value, "name": name, "logo": None})

    elif media_type == MediaType.series and show:
        files_q = await db.execute(
            select(CollectionFile.connection_id, CollectionFile.source, MediaServerConnection.name)
            .distinct()
            .join(Collection, Collection.id == CollectionFile.collection_id)
            .join(Media, Media.id == Collection.media_id)
            .outerjoin(MediaServerConnection, MediaServerConnection.id == CollectionFile.connection_id)
            .where(
                Media.show_id == show.id,
                Collection.user_id == user_id,
                Media.media_type == MediaType.episode,
            )
        )
        for _cid, src, conn_name in files_q.all():
            name = conn_name if conn_name else src.value.title()
            _add({"type": src.value, "name": name, "logo": None})

    # ── TMDB streaming providers ──────────────────────────────────────────────
    if tmdb_key and check_tmdb_key(tmdb_key):
        try:
            profile_q = await db.execute(
                select(UserProfileData).where(UserProfileData.user_id == user_id)
            )
            profile = profile_q.scalar_one_or_none()
            country = (profile.country if profile and profile.country else None) or "US"
            user_streaming_ids = (
                {int(s) for s in (profile.streaming_services or [])} if profile else set()
            )

            if media_type == MediaType.movie:
                providers_data = await tmdb.get_movie_watch_providers(tmdb_id, api_key=tmdb_key)
            else:
                providers_data = await tmdb.get_show_watch_providers(tmdb_id, api_key=tmdb_key)

            country_data = (providers_data.get("results") or {}).get(country, {})
            for p in country_data.get("flatrate", []):
                pid = p.get("provider_id")
                if user_streaming_ids and pid not in user_streaming_ids:
                    continue
                logo = tmdb.poster_url(p.get("logo_path"), size="w92") if p.get("logo_path") else None
                _add({"type": "streaming", "name": p.get("provider_name"), "logo": logo})
        except Exception:
            pass

    return sources


async def get_media_details(
    type: MediaType,
    tmdb_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(get_optional_user_or_api_key),
):
    """Unified endpoint for Movies and Episodes details."""
    if current_user is None:
        await require_anon_nav_allowed(db)
    effective_user_id = current_user.id if current_user else ANON_USER_ID

    tmdb_key = await get_user_tmdb_key(db, effective_user_id)
    if not check_tmdb_key(tmdb_key):
        raise HTTPException(status_code=404, detail="TMDB API Key not configured")
    metadata_lang = await get_user_metadata_language(db, effective_user_id)

    detail_settings_q = await db.execute(select(UserSettings).where(UserSettings.user_id == effective_user_id))
    detail_settings = detail_settings_q.scalar_one_or_none()
    dropped_movie_ids = set(detail_settings.dropped_movies or []) if detail_settings else set()

    try:
        # 1. Fetch from TMDB
        if type == MediaType.movie:
            data = await tmdb.get_movie(tmdb_id, api_key=tmdb_key, language=metadata_lang)
        elif type == MediaType.episode:
            # Look up the episode in the local DB to find its show context
            ep_result = await db.execute(
                select(Media).where(Media.tmdb_id == tmdb_id, Media.media_type == MediaType.episode)
            )
            local_ep = ep_result.scalars().first()

            if local_ep is None or local_ep.show_id is None:
                raise HTTPException(
                    status_code=404,
                    detail="Episode not found — play it via Plex/Jellyfin first so it can be enriched with show context",
                )

            if local_ep.season_number is None or local_ep.episode_number is None:
                raise HTTPException(
                    status_code=404,
                    detail="Episode is missing season/episode numbers — try refreshing metadata from the show page",
                )

            show_result = await db.execute(select(ShowModel).where(ShowModel.id == local_ep.show_id))
            show = show_result.scalar_one_or_none()
            if show is None:
                raise HTTPException(status_code=404, detail="Show not found for this episode")

            ep_data = await tmdb.get_episode(
                show.tmdb_id, local_ep.season_number, local_ep.episode_number,
                api_key=tmdb_key, language=metadata_lang,
            )
            ep_state: dict = {"tmdb_id": tmdb_id, "type": "episode"}
            await enrich_with_state(db, effective_user_id, [ep_state])
            # Store translation for library browsing
            if metadata_lang:
                await upsert_media_translation(
                    db, local_ep.id, metadata_lang,
                    ep_data.get("name") or local_ep.title,
                    ep_data.get("overview"),
                    None,
                    ep_data.get("still_path"),
                )
                await db.commit()
            watch_time_minutes = (await get_watch_stats(
                db, effective_user_id, tmdb_id=tmdb_id, media_type="episode"
            )).watch_time_minutes
            # Check local info for library tags
            library_info = None
            playable = False
            if local_ep:
                coll_q = (
                    select(CollectionFile)
                    .join(Collection, Collection.id == CollectionFile.collection_id)
                    .where(Collection.media_id == local_ep.id, Collection.user_id == effective_user_id)
                    # Rows from sources with no file details (Nuvio, Stremio) carry no
                    # quality at all, so keep them behind real files or the badge blanks out.
                    .order_by(CollectionFile.resolution.is_(None).asc(), CollectionFile.added_at.desc())
                )
                coll_res = await db.execute(coll_q)
                coll_files = coll_res.scalars().all()
                playable = any(
                    coll_file.source in _PLAYABLE_COLLECTION_SOURCES
                    and coll_file.connection_id is not None
                    and coll_file.source_id is not None
                    for coll_file in coll_files
                )
                coll_file = coll_files[0] if coll_files else None
                if coll_file:
                    library_info = {
                        "resolution": coll_file.resolution,
                        "video_codec": coll_file.video_codec,
                        "audio_codec": coll_file.audio_codec,
                        "audio_channels": coll_file.audio_channels,
                        "audio_languages": coll_file.audio_languages,
                        "subtitle_languages": coll_file.subtitle_languages,
                    }

            return {
                "id": local_ep.id,
                "tmdb_id": tmdb_id,
                "type": "episode",
                "title": ep_data.get("name") or local_ep.title,
                "overview": ep_data.get("overview") or local_ep.overview,
                "poster_path": tmdb.poster_url(ep_data.get("still_path"), size="w780"),
                "backdrop_path": show.backdrop_path,
                "release_date": ep_data.get("air_date"),
                "tmdb_rating": ep_data.get("vote_average"),
                "runtime": ep_data.get("runtime"),
                "season_number": local_ep.season_number,
                "episode_number": local_ep.episode_number,
                "show_title": show.title,
                "show_tmdb_id": show.tmdb_id,
                "show_poster_path": show.poster_path,
                "show_backdrop_path": show.backdrop_path,
                "directors": [
                    {"tmdb_id": c.get("id"), "name": c.get("name")}
                    for c in (ep_data.get("credits") or {}).get("crew", [])
                    if c.get("job") == "Director"
                ],
                "cast": [
                    {
                        "tmdb_id": c.get("id"),
                        "name": c.get("name"),
                        "character": c.get("character"),
                        "profile_path": tmdb.poster_url(c.get("profile_path"), size="w185"),
                    }
                    for c in (ep_data.get("credits") or {}).get("cast", [])[:12]
                ],
                "crew": tmdb.notable_crew(ep_data.get("credits") or {}, profile_size="w185"),
                "genres": (show.tmdb_data or {}).get("genres", []),
                "in_library": ep_state.get("in_library", False),
                "playable": playable,
                "watched": ep_state.get("watched", False),
                "in_lists": ep_state.get("in_lists", []),
                "user_rating": ep_state.get("user_rating"),
                "play_count": ep_state.get("play_count", 0),
                "watch_time_minutes": watch_time_minutes,
                "last_watched_at": ep_state.get("last_watched_at"),
                "library": library_info,
            }
        else:
            raise HTTPException(
                status_code=400, detail="Use /shows/{tmdb_id} for series"
            )

        # 2. Check local info — aggregate across ALL Media rows for this tmdb_id so
        # that a manually-matched movie whose CollectionFile lives on a different row
        # (e.g. Emby stub vs Trakt row) is still surfaced correctly.
        query = select(Media).where(Media.tmdb_id == tmdb_id, Media.media_type == type)
        result = await db.execute(query)
        all_media = result.scalars().all()
        media = all_media[0] if all_media else None
        all_media_ids = [m.id for m in all_media]

        local_info = {"in_library": False, "playable": False, "library": None, "id": None}
        if all_media:
            local_info["in_library"] = True
            local_info["id"] = media.id
            if data.get("adult", False):
                needs_commit = False
                for m in all_media:
                    if not m.adult:
                        m.adult = True
                        needs_commit = True
                if needs_commit:
                    await db.commit()
            coll_q = (
                select(CollectionFile)
                .join(Collection, Collection.id == CollectionFile.collection_id)
                .where(Collection.media_id.in_(all_media_ids), Collection.user_id == effective_user_id)
                # Rows from sources with no file details (Nuvio, Stremio) carry no
                # quality at all, so keep them behind real files or the badge blanks out.
                .order_by(CollectionFile.resolution.is_(None).asc(), CollectionFile.added_at.desc())
            )
            coll_res = await db.execute(coll_q)
            coll_files = coll_res.scalars().all()
            local_info["playable"] = any(
                coll_file.source in _PLAYABLE_COLLECTION_SOURCES
                and coll_file.connection_id is not None
                and coll_file.source_id is not None
                for coll_file in coll_files
            )
            coll_file = coll_files[0] if coll_files else None
            if coll_file:
                local_info["library"] = {
                    "resolution": coll_file.resolution,
                    "video_codec": coll_file.video_codec,
                    "audio_codec": coll_file.audio_codec,
                    "audio_channels": coll_file.audio_channels,
                    "audio_languages": coll_file.audio_languages,
                    "subtitle_languages": coll_file.subtitle_languages,
                }

        # Store translation for library browsing
        if metadata_lang and local_info.get("id"):
            await upsert_media_translation(
                db, local_info["id"], metadata_lang,
                data.get("title") or data.get("name"),
                data.get("overview"),
                data.get("tagline"),
                data.get("poster_path"),
            )
            await db.commit()

        # 3. Format Merged Response
        production_companies = [
            {
                "id": c["id"],
                "name": c["name"],
                "logo_path": tmdb.poster_url(c.get("logo_path"), size="w500")
                if c.get("logo_path")
                else None,
                "origin_country": c.get("origin_country"),
            }
            for c in data.get("production_companies", [])
        ]

        state_item: dict = {"tmdb_id": tmdb_id, "type": type.value}
        raw_coll = data.get("belongs_to_collection") if type == MediaType.movie else None

        # DB operations must run sequentially — async session doesn't support concurrent use
        await enrich_with_state(db, effective_user_id, [state_item])
        watch_time_minutes = (await get_watch_stats(
            db, effective_user_id, tmdb_id=tmdb_id, media_type=type.value
        )).watch_time_minutes
        where_to_watch = await get_where_to_watch(db, effective_user_id, tmdb_id, MediaType.movie, media=media, tmdb_key=tmdb_key)
        coll_data = await tmdb.get_collection(raw_coll["id"], api_key=tmdb_key) if raw_coll else None

        collection = None
        if coll_data:
            collection = {
                "id": coll_data.get("id"),
                "name": coll_data.get("name"),
                "poster_path": tmdb.poster_url(coll_data.get("poster_path")),
                "backdrop_path": tmdb.poster_url(
                    coll_data.get("backdrop_path"), size="original"
                ),
                "parts": [
                    {
                        "tmdb_id": p.get("id"),
                        "title": p.get("title"),
                        "type": MediaType.movie,
                        "poster_path": tmdb.poster_url(p.get("poster_path")),
                        "release_date": p.get("release_date"),
                        "overview": p.get("overview"),
                        "adult": p.get("adult", False),
                    }
                    for p in coll_data.get("parts", [])
                ],
            }

        if collection and collection.get("parts"):
            await enrich_with_state(db, effective_user_id, collection["parts"])

        has_mid_credits_scene, has_post_credits_scene = tmdb.extract_credits_stingers(data)

        return {
            **local_info,
            "tmdb_id": tmdb_id,
            "type": type,
            "dropped": local_info["id"] in dropped_movie_ids if local_info["id"] else False,
            "watched": state_item.get("watched", False),
            "in_lists": state_item.get("in_lists", []),
            "user_rating": state_item.get("user_rating"),
            "play_count": state_item.get("play_count", 0),
            "watch_time_minutes": watch_time_minutes,
            "last_watched_at": state_item.get("last_watched_at"),
            "in_library": state_item.get("in_library", local_info["in_library"]),
            "collection_pct": state_item.get("collection_pct", 100 if local_info["in_library"] else 0),
            "is_monitored": state_item.get("is_monitored", False),
            "request_enabled": state_item.get("request_enabled", False),
            "request_status": state_item.get("request_status"),
            "title": data.get("title") or data.get("name"),
            "original_title": data.get("original_title") or data.get("original_name"),
            "overview": data.get("overview") or (media.overview if media else None),
            "poster_path": tmdb.poster_url(data.get("poster_path")),
            "backdrop_path": tmdb.poster_url(
                data.get("backdrop_path"), size="original"
            ),
            "release_date": data.get("release_date") or data.get("first_air_date"),
            "tmdb_rating": data.get("vote_average"),
            "tagline": data.get("tagline"),
            "runtime": data.get("runtime"),
            "status": data.get("status"),
            "genres": [g["name"] for g in data.get("genres", [])],
            "original_language": data.get("original_language"),
            "age_rating": _extract_movie_certification(data),
            "release_dates": _extract_movie_release_dates(data),
            "imdb_id": data.get("imdb_id"),
            "adult": data.get("adult", False),
            "has_mid_credits_scene": has_mid_credits_scene,
            "has_post_credits_scene": has_post_credits_scene,
            "collection": collection,
            "production_companies": production_companies,
            "directors": [
                {"tmdb_id": c["id"], "name": c["name"]}
                for c in data.get("credits", {}).get("crew", [])
                if c.get("job") == "Director"
            ],
            "cast": [
                {
                    "tmdb_id": c["id"],
                    "name": c["name"],
                    "character": c.get("character", ""),
                    "profile_path": tmdb.poster_url(c.get("profile_path")),
                }
                for c in data.get("credits", {}).get("cast", [])[:12]
            ],
            "crew": tmdb.notable_crew(data.get("credits", {})),
            "where_to_watch": where_to_watch,
        }
    except Exception as e:
        if isinstance(e, HTTPException):
            raise e
        raise HTTPException(status_code=404, detail=f"TMDB Media not found: {e}")


from fastapi.responses import FileResponse, RedirectResponse
import jwt
from jwt import PyJWTError
from core.security import ALGORITHM
from core.config import settings

async def verify_image_token(request: Request, db: AsyncSession = Depends(get_db)) -> int | None:
    credentials_exception = HTTPException(
        status_code=401,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    token = None
    auth = request.headers.get("Authorization")
    if auth and auth.startswith("Bearer "):
        token = auth.split(" ")[1]
    else:
        token = request.query_params.get("token")
        if not token:
            cookie_str = request.headers.get("Cookie") or ""
            match = re.search(r"(?:^|;\s*)token=([^;]+)", cookie_str)
            if match:
                token = urllib.parse.unquote(match.group(1))

    if not token:
        # Poster/backdrop images carry no per-user data (just a TMDB path), so
        # once the admin opts into anonymous browsing, letting those pages
        # load images without a session is safe too.
        gs = await _get_global_settings(db)
        if gs and gs.enable_logged_out_navigation:
            return None
        raise credentials_exception

    try:
        payload = jwt.decode(token, settings.secret_key, algorithms=[ALGORITHM])
        if payload.get("type") == "2fa_pending":
            raise credentials_exception
        user_id: int = int(payload.get("sub"))
        return user_id
    except (PyJWTError, ValueError):
        raise credentials_exception


@router.get("/image/{size}/{path:path}")
async def serve_image(
    size: str,
    path: str,
    db: AsyncSession = Depends(get_db),
    _: int = Depends(verify_image_token),
):
    if not path.startswith("/"):
        path = "/" + path

    from core.image_cache import (
        ALLOWED_SIZES,
        TVDB_SIZE,
        upstream_image_url,
        download_and_cache_image,
        prune_cache_bg,
    )
    upstream = upstream_image_url(size, path)

    # Check settings
    settings_stmt = select(GlobalSettings).where(GlobalSettings.id == 1)
    gs = (await db.execute(settings_stmt)).scalar_one_or_none()

    if not gs or not gs.image_cache_enabled:
        return RedirectResponse(upstream)

    if size != TVDB_SIZE and size not in ALLOWED_SIZES:
        raise HTTPException(status_code=400, detail="Invalid image size")
    if ".." in path:
        raise HTTPException(status_code=400, detail="Invalid image path")

    local_path_str = await download_and_cache_image(db, size, path)
    if not local_path_str:
        return RedirectResponse(upstream)

    # Eviction pruning check in background
    bg_tasks = BackgroundTask(prune_cache_bg, limit_gb=gs.image_cache_limit_gb)

    return FileResponse(
        local_path_str,
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
        background=bg_tasks,
    )


_RPDB_PROVIDERS = {"tmdb", "tvdb", "imdb"}
_RPDB_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,64}$")


