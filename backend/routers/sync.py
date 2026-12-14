import asyncio
import logging
import re
from fastapi import APIRouter, Depends, Query, HTTPException, BackgroundTasks
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy import select, update, delete, func, bindparam, DateTime, and_, or_
from sqlalchemy.dialects.postgresql import insert

from db import get_db, engine
from models.media import Media
from models.show import Show
from models.collection import Collection, CollectionFile
from models.users import User, UserSettings
from models.connections import MediaServerConnection
from models.sync import SyncJob, SyncStatus
from models.events import WatchEvent
from models.ratings import Rating, RatingChanges
from models.playback_progress import PlaybackProgress
from models.library_selections import JellyfinLibrarySelection
from models.episode_order import EpisodeOrderMapping
from datetime import datetime, timedelta, timezone
from dateutil import parser
from models.base import MediaType, CollectionSource
from models.global_settings import GlobalSettings
from core import jellyfin, plex, tmdb
from core.scrobble_threshold import TAIL_PROGRESS_THRESHOLD
from core.jellyfin import get_jellyfin_tmdb_id
from core.enrichment import enrich_media, create_media_safely, apply_media_change_safely, enrich_episode_from_tvdb
from core.identity import coerce_id
from core.episode_order import (
    ensure_episode_order_mapping,
    load_tvdb_episode_id_positions,
    reconcile_divergent_episode_media,
)
from core.image_cache import pre_cache_all_collected_bg
from core.translations import get_user_metadata_language
from core.rewatch import record_rewatch_progress, get_active_rewatches_for_shows
from models.rewatch import ShowRewatch, RewatchProgress

from dependencies import get_current_user
logger = logging.getLogger("uvicorn.error")


class SyncCancelled(Exception):
    """Raised internally to unwind a background sync loop once its SyncJob has been cancelled."""


async def _raise_if_cancelled(db: AsyncSession, job_id: int | None) -> None:
    """Re-read a job's status from the DB and raise SyncCancelled if the user cancelled it.

    Background sync loops run in their own DB session, separate from the one the
    cancel endpoint commits to, so cancellation can only be observed by polling —
    call this at natural checkpoints (per page/batch/item) inside long-running loops.
    """
    if job_id is None:
        return
    result = await db.execute(select(SyncJob.status).where(SyncJob.id == job_id))
    status = result.scalar_one_or_none()
    if status == SyncStatus.cancelled:
        raise SyncCancelled()


async def _mark_job_running_unless_cancelled(db: AsyncSession, job_id: int, **values) -> bool:
    """Every _run_*_sync entry point's first write flips its SyncJob from
    pending to running. Since they all share one _sync_semaphore (only one
    sync at a time across the whole instance), a job can sit pending for a
    while queued behind another one - long enough for the user to cancel it
    before it ever starts. Without the WHERE status=pending guard here, that
    first write would unconditionally stamp the row back to running,
    silently reviving a job the user already cancelled while it was queued
    (confirmed live: cancel-while-queued left a job stuck running with a
    stale "Cancelled by user" error_message next to it).

    Returns False - and leaves the row untouched - when the job was already
    cancelled by the time this runs; callers must return immediately rather
    than proceed. `values` are the same extra columns (current_step,
    processed_items, etc.) each call site already reset at job start.
    """
    result = await db.execute(
        update(SyncJob)
        .where(SyncJob.id == job_id, SyncJob.status == SyncStatus.pending)
        .values(status=SyncStatus.running, **values)
        .returning(SyncJob.id)
    )
    await db.commit()
    return result.scalar_one_or_none() is not None


async def _get_effective_tmdb_key(db: AsyncSession, user_settings: UserSettings | None) -> str | None:
    if user_settings and user_settings.tmdb_api_key:
        return user_settings.tmdb_api_key
    gs_result = await db.execute(select(GlobalSettings).where(GlobalSettings.id == 1))
    gs = gs_result.scalar_one_or_none()
    return gs.tmdb_api_key if gs else None

router = APIRouter()

# Global semaphore — at most one sync running at a time across all users
_sync_semaphore = asyncio.Semaphore(1)
_stremio_push_locks: dict[int, asyncio.Lock] = {}
# One reconcile at a time per Plex connection - the pull job, the scheduled
# push and manual pushes all run independently and share no other lock.
_plex_watchlist_locks: dict[int, asyncio.Lock] = {}


BATCH_SIZE = 500
TMDB_CONCURRENCY = 5  # Max concurrent TMDB requests
# asyncpg hard limit is 32767 parameters per query; stay well under it
_MAX_IN_PARAMS = 30_000

# sync_jobs.error_message is varchar(1000).
_MAX_ERROR_MESSAGE = 1000


_MEDIA_BROWSER_ITEM_SOURCES = (
    CollectionSource.jellyfin,
    CollectionSource.emby,
    CollectionSource.nuvio,
    CollectionSource.stremio,
    CollectionSource.arvio,
)


async def _select_in_chunks(db: AsyncSession, stmt_builder, ids: list):
    """Execute a select statement using chunked IN clauses to avoid the 32767-parameter limit.
    stmt_builder(chunk) should return a SQLAlchemy select() statement for that chunk of IDs.
    Returns a flat list of all rows."""
    results = []
    for i in range(0, len(ids), _MAX_IN_PARAMS):
        chunk = ids[i : i + _MAX_IN_PARAMS]
        res = await db.execute(stmt_builder(chunk))
        results.extend(res.scalars().all())
    return results


async def _latest_watched_at(db: AsyncSession, user_id: int, media_ids: list) -> dict:
    """Latest known completed watch date per media, chunked to avoid the 32767-parameter
    limit. An unknown-dated (None) play never masks an actual known date for the same
    media — only returned when it's the only play on record."""
    watched_at_by_media: dict[int, datetime | None] = {}
    for i in range(0, len(media_ids), _MAX_IN_PARAMS):
        chunk = media_ids[i : i + _MAX_IN_PARAMS]
        result = await db.execute(
            select(WatchEvent.media_id, WatchEvent.watched_at)
            .where(
                WatchEvent.user_id == user_id,
                WatchEvent.media_id.in_(chunk),
                WatchEvent.completed == True,
            )
            .order_by(WatchEvent.watched_at.desc().nulls_last())
        )
        for media_id, watched_at in result.all():
            watched_at_by_media.setdefault(media_id, watched_at)
    return watched_at_by_media


def extract_watch_state(item: dict, source: CollectionSource) -> dict:
    state = {"completed": False, "last_played": None, "play_count": 0, "user_rating": None}

    if source in _MEDIA_BROWSER_ITEM_SOURCES:
        user_data = item.get("UserData", {})
        state["completed"] = user_data.get("Played", False)
        state["play_count"] = user_data.get("PlayCount", 1 if state["completed"] else 0)
        lp = user_data.get("LastPlayedDate")
        if lp:
            dt = parser.isoparse(lp)
            if dt.tzinfo:
                dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
            state["last_played"] = dt
        r = user_data.get("Rating")
        if r is not None:
            state["user_rating"] = float(r)
    else:  # Plex
        state["play_count"] = int(item.get("viewCount", 0))
        state["completed"] = state["play_count"] > 0
        lp = item.get("lastViewedAt")
        if lp:
            state["last_played"] = datetime.fromtimestamp(lp, tz=timezone.utc).replace(tzinfo=None)
        r = item.get("userRating")
        if r is not None:
            state["user_rating"] = float(r)

    return state


def provider_added_at(item: dict, source: CollectionSource) -> datetime | None:
    """When the media server added this item to its library, as naive UTC.

    Returns None when the source has no such concept or the value is missing
    or unparseable, in which case the caller leaves the column on its server
    default. Sources are matched explicitly rather than through
    _MEDIA_BROWSER_ITEM_SOURCES: Nuvio and Stremio items are synthesized with
    a fixed key set and carry no date, and matching them here would only wait
    for a key rename to start feeding in something wrong."""
    if source is CollectionSource.plex:
        raw = item.get("addedAt")
        if raw is None:
            return None
        try:
            return datetime.fromtimestamp(int(raw), tz=timezone.utc).replace(tzinfo=None)
        except (TypeError, ValueError, OSError, OverflowError):
            return None

    if source in (CollectionSource.jellyfin, CollectionSource.emby, CollectionSource.arvio):
        raw = item.get("DateCreated")
        if not raw:
            return None
        try:
            dt = parser.isoparse(raw)
        except (TypeError, ValueError):
            return None
        return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt

    if source is CollectionSource.nuvio:
        # Nuvio's library RPC stamps every item with its own add time (epoch
        # ms); _normalize_nuvio_item forwards it under this key (#244).
        return _nuvio_datetime(item.get("NuvioAddedAt"))

    return None


def collection_added_at_heal_stmt():
    """Lower Collection.added_at towards the provider's date, in SQL.

    LEAST is deliberate. Taking the minimum in Python would go wrong in three
    ways: a multi-episode file expands into several items sharing one
    collection, so last-write-wins could raise the value; a preloaded snapshot
    goes stale after the first batch commit; and a concurrent webhook could
    interleave. Doing it in the database makes the write monotonic and
    idempotent, so a run that dies half way just leaves the rest for the next
    one."""
    table = Collection.__table__
    return (
        update(table)
        .where(table.c.id == bindparam("b_id"))
        .values(added_at=func.least(table.c.added_at, bindparam("b_added", type_=DateTime)))
    )


def is_fresh_rewatch_play(
    already_recorded: bool,
    media_type: MediaType,
    show_id: int | None,
    media_id: int,
    active_rewatches_by_show_id: dict,
    rewatch_progressed_media_ids: set,
    last_played,
) -> bool:
    """A full-library sync must not skip an episode just because it already
    has watch history - that's true of almost every rewatch by definition.
    But it also can't treat every "watched" flag as a fresh play, since
    Plex/Jellyfin/Emby's played flag stays true forever once set - so this
    only counts a play as belonging to the active rewatch if it hasn't been
    counted for that cycle yet AND the server's own last-played date is on
    or after the rewatch's start."""
    if not already_recorded or media_type != MediaType.episode or show_id is None:
        return False
    active_rewatch = active_rewatches_by_show_id.get(show_id)
    return bool(
        active_rewatch
        and media_id not in rewatch_progressed_media_ids
        and last_played
        and last_played >= active_rewatch.started_at
    )


def extract_jellyfin_quality(item: dict) -> dict:
    from core.jellyfin import extract_quality
    quality = extract_quality(item.get("MediaStreams", []))
    quality["file_path"] = item.get("Path")
    return quality


def _apply_default_episode_order_bg(user_id: int, new_media_ids: set[int]) -> None:
    """Put the shows this sync just added on the user's default episode order.
    A no-op unless that default is a non-aired order - see routers/shows.py."""
    from routers.shows import apply_default_episode_order_to_new_shows

    asyncio.create_task(apply_default_episode_order_to_new_shows(user_id, set(new_media_ids)))


async def sync_shows_batch(
    series_tmdb_map: dict,  # source_series_id → tmdb_id
    db: AsyncSession,
    api_key: str = None,
) -> tuple[dict, dict]:
    """
    Fetch and insert all shows in parallel (up to TMDB_CONCURRENCY concurrent requests).
    Returns (show_map: source_id→show.id, show_id_to_tmdb: show.id→series_tmdb_id).
    """
    all_tmdb_ids = list({tid for tid in series_tmdb_map.values() if tid})

    # Bulk load already-known shows (chunked to stay under asyncpg's 32767-param limit)
    existing_shows: dict[int, Show] = {}
    if all_tmdb_ids:
        shows_loaded = await _select_in_chunks(
            db,
            lambda chunk: select(Show).where(Show.tmdb_id.in_(chunk)),
            all_tmdb_ids,
        )
        for s in shows_loaded:
            existing_shows[s.tmdb_id] = s

    missing = [tid for tid in all_tmdb_ids if tid not in existing_shows]

    # Also re-fetch active shows so new seasons added to TMDB appear without a manual refresh.
    ACTIVE_STATUSES = {"Returning Series", "In Production", "Planned"}
    stale = [
        tid for tid in all_tmdb_ids
        if tid in existing_shows and existing_shows[tid].status in ACTIVE_STATUSES
    ]
    to_fetch = list({*missing, *stale})
    print(f"    {len(existing_shows)} shows in DB, fetching {len(missing)} new + {len(stale)} active from TMDB...")

    semaphore = asyncio.Semaphore(TMDB_CONCURRENCY)
    fetched: dict[int, dict] = {}

    async def fetch_show(tmdb_id: int):
        async with semaphore:
            try:
                fetched[tmdb_id] = await tmdb.get_show(tmdb_id, api_key=api_key)
            except Exception as e:
                print(f"  Failed to fetch show tmdb={tmdb_id}: {e}")

    if to_fetch:
        await asyncio.gather(*[fetch_show(tid) for tid in to_fetch])

    if fetched:
        # Persist TMDB's TVDB cross-reference on the row (step 1 of
        # docs/tvdb-first-class-plan.md). shows.tvdb_id is unique, so only
        # claim ids no other show holds and that exactly one fetched show
        # wants; the rest are left for link_show_ids to sort out later.
        wanted_tvdb: dict[int, int] = {}
        tvdb_claims: dict[int, int] = {}
        for tmdb_id, d in fetched.items():
            ext_tvdb = coerce_id((d.get("external_ids") or {}).get("tvdb_id"))
            if ext_tvdb:
                wanted_tvdb.setdefault(ext_tvdb, tmdb_id)
                tvdb_claims[ext_tvdb] = tvdb_claims.get(ext_tvdb, 0) + 1
        dup_tvdb = {t for t, n in tvdb_claims.items() if n > 1}
        taken_tvdb: dict[int, int | None] = {}
        if wanted_tvdb:
            taken_rows = await _select_in_chunks(
                db,
                lambda chunk: select(Show).where(Show.tvdb_id.in_(chunk)),
                list(wanted_tvdb.keys()),
            )
            taken_tvdb = {s.tvdb_id: s.tmdb_id for s in taken_rows}

        def _claimable_tvdb_id(tmdb_id: int, d: dict) -> int | None:
            ext_tvdb = coerce_id((d.get("external_ids") or {}).get("tvdb_id"))
            if not ext_tvdb or ext_tvdb in dup_tvdb:
                return None
            if ext_tvdb in taken_tvdb and taken_tvdb[ext_tvdb] != tmdb_id:
                return None
            return ext_tvdb

        values = []
        for tmdb_id, d in fetched.items():
            values.append({
                "tmdb_id": tmdb_id,
                "tvdb_id": _claimable_tvdb_id(tmdb_id, d),
                "title": d.get("name"),
                "original_title": d.get("original_name"),
                "overview": d.get("overview"),
                "poster_path": tmdb.poster_url(d.get("poster_path")),
                "backdrop_path": tmdb.poster_url(d.get("backdrop_path"), size="w1280"),
                "tmdb_rating": d.get("vote_average"),
                "status": d.get("status"),
                "tagline": d.get("tagline"),
                "first_air_date": d.get("first_air_date"),
                "last_air_date": d.get("last_air_date"),
                "tmdb_data": {
                    "genres": [g["name"] for g in d.get("genres", [])],
                    "external_ids": d.get("external_ids", {}),
                    "original_language": d.get("original_language"),
                    "seasons": [
                        {
                            "season_number": s["season_number"],
                            "poster_path": tmdb.poster_url(s.get("poster_path")),
                            "episode_count": s["episode_count"],
                            "name": s["name"],
                            "overview": s.get("overview"),
                            "air_date": s.get("air_date"),
                        }
                        for s in d.get("seasons", [])
                    ],
                },
            })

        # Show has 12 value columns; 32767 / 12 = 2730 rows max per statement.
        # Use BATCH_SIZE (500) to stay well under the asyncpg 32767-parameter limit.
        update_cols = [k for k in values[0].keys() if k not in ("tmdb_id", "tvdb_id")]
        for i in range(0, len(values), BATCH_SIZE):
            chunk = values[i : i + BATCH_SIZE]
            stmt = insert(Show).values(chunk)
            set_ = {k: getattr(stmt.excluded, k) for k in update_cols}
            # Fill a missing tvdb_id on an existing row, never clear or
            # replace one already there.
            set_["tvdb_id"] = func.coalesce(Show.__table__.c.tvdb_id, stmt.excluded.tvdb_id)
            stmt = stmt.on_conflict_do_update(
                index_elements=["tmdb_id"],
                set_=set_,
            )
            stmt = stmt.returning(Show)
            res = await db.execute(stmt)
            for s in res.scalars().all():
                existing_shows[s.tmdb_id] = s

    show_map: dict[str, int] = {}
    show_id_to_tmdb: dict[int, int] = {}
    for source_id, tmdb_id in series_tmdb_map.items():
        show = existing_shows.get(tmdb_id)
        if show:
            show_map[str(source_id)] = show.id
            show_id_to_tmdb[show.id] = show.tmdb_id

    return show_map, show_id_to_tmdb


async def batch_enrich_items(
    db: AsyncSession,
    items: list[tuple],  # (Media, series_tmdb_id | None)
    api_key: str = None,
    show_title_map: dict[int, str] | None = None,
    user_id: int | None = None,
    prune_absent: bool = False,
) -> list[dict]:
    """
    Parallel enrichment for newly created media.
    With prune_absent (non-collection syncs, e.g. Nuvio watched/progress): an
    episode TMDB confirms doesn't exist on a TMDB-canonical show in the user's
    TMDB aired order gets no TVDB fallback and its unreferenced stub is deleted
    rather than left as a ghost row (#581).
    Episodes: one TMDB /season/{n} call per unique season (3865 calls vs 45k).
    Movies: parallel /movie/{id} calls.
    Returns a list of warning dicts for seasons/items that couldn't be enriched.
    """
    semaphore = asyncio.Semaphore(TMDB_CONCURRENCY)
    if show_title_map is None:
        show_title_map = {}

    movies = [m for (m, _) in items if m.media_type == MediaType.movie]
    episodes = [(m, stid) for (m, stid) in items if m.media_type == MediaType.episode and stid]

    # ── Movies: parallel enrichment ──────────────────────────────────────────
    async def enrich_movie(media: Media):
        async with semaphore:
            await enrich_media(media, api_key=api_key)

    if movies:
        await asyncio.gather(*[enrich_movie(m) for m in movies], return_exceptions=True)

    from core import tvdb as tvdb_client

    # ── Episodes: one TMDB call per unique (series, season) ──────────────────
    season_to_eps: dict[tuple, list[Media]] = {}
    for media, stid in episodes:
        if media.season_number is not None:
            season_to_eps.setdefault((stid, media.season_number), []).append(media)

    season_data: dict[tuple, dict[int, dict]] = {}
    failed_season_keys: set[tuple] = set()

    async def fetch_season(stid: int, sn: int):
        async with semaphore:
            try:
                d = await tmdb.get_season(stid, sn, api_key=api_key)
                season_data[(stid, sn)] = {ep["episode_number"]: ep for ep in d.get("episodes", [])}
            except Exception as e:
                print(f"  Failed to fetch show={stid} season={sn}: {e}")
                season_data[(stid, sn)] = {}
                failed_season_keys.add((stid, sn))

    if season_to_eps:
        print(f"    Fetching {len(season_to_eps)} seasons from TMDB...")
        await asyncio.gather(
            *[fetch_season(stid, sn) for (stid, sn) in season_to_eps],
            return_exceptions=True,
        )

    # Some shows have season/episode numbering that only lines up under TVDB,
    # not TMDB (#162, #186) - resolve TVDB data for any (show, season) with at
    # least one episode TMDB didn't have, for shows that have a TVDB match.
    tvdb_season_data: dict[tuple, dict[int, dict]] = {}
    seasons_missing_episodes = {
        (stid, sn) for (stid, sn), ep_list in season_to_eps.items()
        if any(m.episode_number not in season_data.get((stid, sn), {}) for m in ep_list)
    }
    if user_id and seasons_missing_episodes:
        needing_tvdb_stids = {stid for (stid, sn) in seasons_missing_episodes}
        shows_result = await db.execute(
            select(Show.tmdb_id, Show.tvdb_id).where(
                Show.tmdb_id.in_(needing_tvdb_stids), Show.tvdb_id.isnot(None)
            )
        )
        tvdb_id_by_stid = {row[0]: row[1] for row in shows_result.all()}
        if tvdb_id_by_stid:
            from routers.shows import get_user_tvdb_key

            tvdb_api_key = await get_user_tvdb_key(db, user_id)
            if tvdb_api_key:
                tvdb_lang = tvdb_client.tvdb_language(await get_user_metadata_language(db, user_id))

                async def fetch_tvdb_season(stid: int, sn: int, tvdb_id: int):
                    async with semaphore:
                        try:
                            raw_eps = await tvdb_client.get_series_episodes(tvdb_id, sn, tvdb_api_key, language=tvdb_lang)
                            tvdb_season_data[(stid, sn)] = {e.get("number"): e for e in raw_eps}
                        except Exception:
                            tvdb_season_data[(stid, sn)] = {}

                await asyncio.gather(
                    *[
                        fetch_tvdb_season(stid, sn, tvdb_id_by_stid[stid])
                        for (stid, sn) in seasons_missing_episodes
                        if stid in tvdb_id_by_stid
                    ],
                    return_exceptions=True,
                )

    def apply_ep_data(media: Media, ep: dict) -> None:
        media.tmdb_id = ep.get("id") or media.tmdb_id
        media.title = ep.get("name") or media.title
        media.overview = ep.get("overview")
        media.poster_path = tmdb.poster_url(ep.get("still_path"), size="w500")
        media.release_date = ep.get("air_date")
        media.tmdb_rating = ep.get("vote_average")
        media.runtime = ep.get("runtime") or media.runtime  # see #169
        media.tmdb_data = {"runtime": ep.get("runtime"), "cast": []}

    async def apply_tvdb_ep_data(media: Media, raw_ep: dict) -> None:
        await enrich_episode_from_tvdb(media, tvdb_client.format_episode(raw_ep))

    prune_stids: set[int] = set()
    if prune_absent and user_id:
        from core.episode_order import resolve_order_key, is_aired_order
        canon_res = await db.execute(
            select(Show.tmdb_id).where(
                Show.tmdb_id.in_({stid for (stid, _) in season_to_eps}),
                Show.canonical_source != "tvdb",
            )
        )
        for (stid,) in canon_res.all():
            if is_aired_order(await resolve_order_key(db, user_id, stid)):
                prune_stids.add(stid)

    ghost_stubs: list[Media] = []
    tvdb_resolved_season_keys: set[tuple] = set()
    for (stid, sn), ep_list in season_to_eps.items():
        ep_map = season_data.get((stid, sn), {})
        tvdb_ep_map = tvdb_season_data.get((stid, sn), {})
        for media in ep_list:
            ep = ep_map.get(media.episode_number)
            if ep:
                await apply_media_change_safely(db, media, lambda media=media, ep=ep: apply_ep_data(media, ep))
                continue
            if (
                stid in prune_stids
                and (stid, sn) not in failed_season_keys
                and media.tmdb_id is None
            ):
                mapped = await db.scalar(
                    select(EpisodeOrderMapping.id).where(
                        EpisodeOrderMapping.series_tmdb_id == stid,
                        EpisodeOrderMapping.tvdb_season_number == sn,
                        EpisodeOrderMapping.tvdb_episode_number == media.episode_number,
                    ).limit(1)
                )
                if mapped is None:
                    ghost_stubs.append(media)
                    continue
            tvdb_ep = tvdb_ep_map.get(media.episode_number)
            if tvdb_ep:
                await apply_media_change_safely(
                    db, media, lambda media=media, tvdb_ep=tvdb_ep: apply_tvdb_ep_data(media, tvdb_ep)
                )
                tvdb_resolved_season_keys.add((stid, sn))

    if ghost_stubs:
        from core.enrichment import unreferenced_media_ids
        stub_ids = await unreferenced_media_ids(db, [m.id for m in ghost_stubs])
        if stub_ids:
            await db.execute(delete(Media).where(Media.id.in_(stub_ids)))

    # Build per-season warning entries (one entry per still-failed season) -
    # a season fully recovered via TVDB doesn't need to warn the user.
    warnings: list[dict] = []
    for (stid, sn) in sorted(failed_season_keys - tvdb_resolved_season_keys):
        warnings.append({
            "show": show_title_map.get(stid, f"TMDB show #{stid}"),
            "tmdb_id": stid,
            "season": sn,
            "affected_episodes": len(season_to_eps.get((stid, sn), [])),
            "reason": "Season not found on TMDB — the show may be split into separate series on TMDB",
        })

    return warnings


# Safety circuit breaker for _remove_stale_collection_files: a full scan that
# comes back empty/truncated (transient API hiccup, a library mid-rescan on
# the media server, a stale library-selection filter) never raises - the
# fetch helpers only raise on actual HTTP errors - so it would otherwise look
# indistinguishable from "the user deleted everything". Refuse to prune when
# most of an existing collection would vanish in one pass; a real deletion of
# that size is vanishingly rare, a bad scan is not.
_STALE_REMOVAL_MIN_EXISTING = 10
_STALE_REMOVAL_MAX_FRACTION = 0.5


async def _remove_stale_collection_files(
    db: AsyncSession,
    user_id: int,
    source: CollectionSource,
    connection_id: int,
    seen_source_ids: set[str],
) -> set[int]:
    """After a full library scan, prunes CollectionFiles for this connection
    whose source_id wasn't seen this run - i.e. it's no longer on the media
    server (see #139: deleting a title in Plex/Jellyfin/Emby never removed it
    from the collection, since sync only ever added/updated). Only safe to
    call when the scan covered the connection's entire selected library, or
    everything not scanned this pass looks "deleted" and gets pruned too."""
    result = await db.execute(
        select(CollectionFile, Collection.media_id)
        .join(Collection, Collection.id == CollectionFile.collection_id)
        .where(
            Collection.user_id == user_id,
            CollectionFile.source == source,
            CollectionFile.connection_id == connection_id,
        )
    )
    rows = result.all()
    stale = [(cf, media_id) for cf, media_id in rows if cf.source_id not in seen_source_ids]

    if len(rows) >= _STALE_REMOVAL_MIN_EXISTING and len(stale) / len(rows) > _STALE_REMOVAL_MAX_FRACTION:
        logger.warning(
            "Refusing to prune %d/%d %s collection files for connection %s (user %s) - "
            "this looks like a bad/partial scan rather than real deletions on the server; "
            "skipping stale-collection cleanup for this sync run.",
            len(stale), len(rows), source.value, connection_id, user_id,
        )
        return set()

    removed_media_ids: set[int] = set()
    for collection_file, media_id in stale:
        collection_id = collection_file.collection_id
        await db.delete(collection_file)
        await db.flush()
        remaining = await db.execute(
            select(func.count(CollectionFile.id)).where(
                CollectionFile.collection_id == collection_id
            )
        )
        if remaining.scalar_one() == 0:
            collection = await db.get(Collection, collection_id)
            if collection:
                await db.delete(collection)
                removed_media_ids.add(media_id)
    return removed_media_ids


def _expand_multi_episode_items(items: list, media_type: MediaType, source: CollectionSource) -> list:
    """Jellyfin/Emby can represent multiple episodes muxed into one video file as
    a single library item, exposing the span via IndexNumber..IndexNumberEnd (e.g.
    a cartoon with two episodes per file). sync_items is built around one file ==
    one episode, so expand a combined item into one shallow copy per episode number
    in the range - each copy still points at the same underlying source_id/file, so
    they all end up as separate CollectionFiles on that one Jellyfin item (see #138:
    previously only the first episode of a combined file was ever collected)."""
    if media_type != MediaType.episode or source not in _MEDIA_BROWSER_ITEM_SOURCES:
        return items
    expanded = []
    for item in items:
        start = item.get("IndexNumber")
        end = item.get("IndexNumberEnd")
        if start is not None and end is not None and end > start:
            for ep in range(start, end + 1):
                copy = dict(item)
                copy["IndexNumber"] = ep
                if ep != start:
                    # The item's ProviderIds are the FIRST episode's episode-level
                    # ids. Left on the extra copies they resolve to that same
                    # Media row, so the file is inserted twice for one collection
                    # entry and trips uq_collection_file_source (#525). Drop them
                    # so the extra episodes resolve by show + season + number.
                    copy["ProviderIds"] = {}
                expanded.append(copy)
        else:
            expanded.append(item)
    return expanded


def _sync_row_count(items: list, media_type: MediaType, source: CollectionSource) -> int:
    """Number of rows sync_items will process - and count into the job's
    processed_items - for these items. Can be larger than len(items) when combined
    Jellyfin/Emby files get expanded, so pull jobs must size their total_items
    with this, or a library with combined files finishes above 100%."""
    return len(_expand_multi_episode_items(items, media_type, source))


def _episode_tvdb_id(item: dict, source: CollectionSource) -> int | None:
    """Return an episode-level TVDB id that is safe for canonicalisation.

    Jellyfin/Emby expose this explicitly in ProviderIds. Modern Plex items use
    a direct ``tvdb://<episode id>`` Guid. Legacy Plex/HAMA GUIDs instead embed
    the *series* id followed by a season/episode path, so they must not be fed
    into an episode-id mapping lookup.
    """
    if source in _MEDIA_BROWSER_ITEM_SOURCES:
        if item.get("IndexNumberEnd") is not None:
            return None
        return jellyfin.get_jellyfin_tvdb_id(item.get("ProviderIds") or {})
    if source is CollectionSource.plex:
        for guid in item.get("Guid") or []:
            raw = str(guid.get("id") or "") if isinstance(guid, dict) else ""
            match = re.fullmatch(r"tvdb://(\d+)(?:\?.*)?", raw, flags=re.IGNORECASE)
            if match:
                return int(match.group(1))
    return None


def _canonical_episode_position(
    item: dict,
    source: CollectionSource,
    series_tmdb_id: int | None,
    positions: dict[tuple[int, int], tuple[int, int]],
) -> tuple[int, int] | None:
    """Return an item's canonical TMDB position from its exact TVDB episode id.

    A server's season/episode numbers follow whichever metadata provider it
    uses, so they are never assumed to be TVDB's. Only an exact episode-id
    match against an EpisodeOrderMapping row counts.
    """
    if not series_tmdb_id:
        return None
    tvdb_id = _episode_tvdb_id(item, source)
    return positions.get((series_tmdb_id, tvdb_id)) if tvdb_id else None


def _episode_parent_source_id(item: dict, source: CollectionSource) -> str:
    raw = (
        item.get("grandparentRatingKey")
        if source is CollectionSource.plex
        else item.get("SeriesId")
    )
    return str(raw) if raw is not None else ""


async def _load_episode_tvdb_positions(
    db: AsyncSession,
    items: list,
    source: CollectionSource,
    show_map: dict,
    show_id_to_tmdb: dict,
    user_id: int,
    tmdb_api_key: str | None,
) -> dict[tuple[int, int], tuple[int, int]]:
    """Load exact TVDB-id translations, building missing Plex mappings once.

    Jellyfin/Emby mapping creation is handled by their webhook/order flows.
    Plex bulk sync previously only consumed raw season/episode coordinates and
    therefore created divergent twins before a user opened the order picker.
    Direct Plex TVDB episode GUIDs give enough identity to safely build and
    cache the same mapping without changing the user's display-order setting.
    """
    ids_by_series: dict[int, set[int]] = {}
    for item in items:
        # Plex items carrying their own TMDB episode id already resolve through
        # media_by_tmdb; mapping those too would turn every ordinary first sync
        # into an unnecessary full-show TVDB mapping job.
        if source is CollectionSource.plex and plex.extract_tmdb_id(item.get("Guid") or []):
            continue
        local_show_id = show_map.get(_episode_parent_source_id(item, source))
        series_tmdb_id = show_id_to_tmdb.get(local_show_id)
        tvdb_episode_id = _episode_tvdb_id(item, source)
        if series_tmdb_id and tvdb_episode_id:
            ids_by_series.setdefault(series_tmdb_id, set()).add(tvdb_episode_id)
    if not ids_by_series:
        return {}

    series_ids = sorted(ids_by_series)
    item_tvdb_ids = sorted({eid for ids in ids_by_series.values() for eid in ids})
    positions = await load_tvdb_episode_id_positions(db, series_ids, item_tvdb_ids)
    if source is not CollectionSource.plex or not tmdb_api_key:
        return positions

    missing_series = {
        series_tmdb_id
        for series_tmdb_id, episode_ids in ids_by_series.items()
        if any((series_tmdb_id, episode_id) not in positions for episode_id in episode_ids)
    }
    if not missing_series:
        return positions

    from routers.shows import get_user_tvdb_key

    tvdb_api_key = await get_user_tvdb_key(db, user_id)
    if not tvdb_api_key:
        return positions

    mapped_result = await db.execute(
        select(EpisodeOrderMapping.series_tmdb_id)
        .where(EpisodeOrderMapping.series_tmdb_id.in_(missing_series))
        .distinct()
    )
    already_mapped_series = set(mapped_result.scalars().all())

    for series_tmdb_id in sorted(missing_series):
        try:
            # A partial/stale mapping needs a refresh; with no rows yet the
            # ordinary ensure path builds it. Keep each show isolated so one
            # provider failure cannot discard mappings built for other shows.
            async with db.begin_nested():
                await ensure_episode_order_mapping(
                    db,
                    series_tmdb_id,
                    tmdb_api_key,
                    tvdb_api_key,
                    force=series_tmdb_id in already_mapped_series,
                )
        except Exception:
            logger.exception(
                "Plex sync could not build TVDB episode mapping for show tmdb_id=%s",
                series_tmdb_id,
            )

    return await load_tvdb_episode_id_positions(db, series_ids, item_tvdb_ids)


async def _fold_divergent_episodes(
    db: AsyncSession,
    items: list,
    source: CollectionSource,
    show_map: dict,
    show_id_to_tmdb: dict,
    tvdb_positions: dict[tuple[int, int], tuple[int, int]],
    media_by_episode: dict,
) -> tuple[bool, list[Media]]:
    """#447: settle divergent twins of translated items before the sync loop. Returns
    (changed, moved_rows): changed is True when any row moved or merged, so the caller
    must reload its lookup maps; moved_rows are the rows repositioned onto a canonical
    slot, which still lack their TMDB data and need enriching."""
    # A divergent twin from before this ran (or from the webhook path) holds the
    # watch history. Where the canonical row exists, fold the twin into it; where
    # it was never created, move the twin itself to the canonical position. Either
    # way this sync then neither duplicates the file nor records the watch twice.
    reconcile_show_ids: set[int] = set()
    moved_rows: list[Media] = []
    for it in items:
        if source is CollectionSource.plex:
            parent_id = it.get("grandparentRatingKey")
            season_number = it.get("parentIndex")
            episode_number = it.get("index")
        else:
            parent_id = it.get("SeriesId")
            season_number = it.get("ParentIndexNumber")
            episode_number = it.get("IndexNumber")
        sid = show_map.get(str(parent_id))
        pos = _canonical_episode_position(
            it, source, show_id_to_tmdb.get(sid), tvdb_positions
        )
        raw = (sid, season_number, episode_number)
        divergent = media_by_episode.get(raw) if pos and sid else None
        if divergent is None:
            continue
        canonical = media_by_episode.get((sid, *pos))
        if canonical is divergent:
            continue
        if canonical is not None:
            reconcile_show_ids.add(sid)
            continue
        # Only a row provably this very episode may be moved: the raw slot can
        # just as well hold a genuinely different TMDB episode. Same identity
        # rule as reconcile_divergent_episode_media (tmdb_id only as the legacy
        # stand-in for a TVDB id when tvdb_id was never set).
        item_tvdb_id = _episode_tvdb_id(it, source)
        row_tvdb_id = divergent.tvdb_id if divergent.tvdb_id is not None else divergent.tmdb_id
        if row_tvdb_id != item_tvdb_id:
            continue
        divergent.season_number, divergent.episode_number = pos
        del media_by_episode[raw]
        media_by_episode[(sid, *pos)] = divergent
        moved_rows.append(divergent)
    if moved_rows:
        await db.flush()
    merged_any = bool(moved_rows)
    for sid in reconcile_show_ids:
        show_row = await db.get(Show, sid)
        if show_row:
            try:
                stats_r = await reconcile_divergent_episode_media(db, show_row)
                merged_any = merged_any or bool(stats_r.get("merged"))
            except Exception:
                logger.exception("Pre-sync episode reconciliation failed for show=%s", sid)
    return merged_any, moved_rows


async def sync_items(
    items: list,
    media_type: MediaType,
    source: CollectionSource,
    db: AsyncSession,
    stats: dict,
    user_id: int,
    job_id: int = None,
    show_map: dict = {},
    api_key: str = None,
    show_id_to_tmdb: dict = {},  # show.id → series tmdb_id, for episode enrichment
    sync_collection: bool = True,
    sync_watched: bool = True,
    sync_ratings: bool = True,
    new_watched_ids: set[int] | None = None,  # accumulated across calls; mutated in-place
    new_ratings: RatingChanges | None = None,  # accumulated across calls; mutated in-place
    new_collected_ids: set[int] | None = None,  # accumulated across calls; mutated in-place
    connection_id: int | None = None,
    ratingkey_to_media_id: dict[str, int] | None = None,  # accumulated across calls; mutated in-place
    seen_source_ids: set[str] | None = None,  # accumulated across calls; every source_id encountered this run, used to prune deletions afterward
    push_back: dict[int, str] | None = None,  # accumulated across calls; media_id → source_id of newly collected items Scrob has watched but the server reports unwatched (#420)
) -> list[dict]:  # returns warnings
    items = _expand_multi_episode_items(items, media_type, source)
    print(f"  Syncing {len(items)} {media_type.value}s from {source.value}...")

    # The caller sizes the job's total_items (see _sync_row_count for combined
    # Jellyfin/Emby files, #497); processed_items accumulates across calls, so
    # this must not overwrite the total with this call's row count.

    # ── Phase 1: Pre-load existing data (replaces all N+1 queries) ────────────

    # All existing CollectionFiles for this user+source: (source_id, episode_number) →
    # (CollectionFile, media_id, Media). Keyed on episode_number too (None for movies,
    # where it's a no-op) so a multi-episode Jellyfin file - several CollectionFiles
    # sharing one source_id - doesn't collide into a single dict entry (see #138).
    files_q = await db.execute(
        select(CollectionFile, Collection.media_id, Media)
        .join(Collection, Collection.id == CollectionFile.collection_id)
        .join(Media, Media.id == Collection.media_id)
        .where(Collection.user_id == user_id, CollectionFile.source == source)
    )
    files_rows = files_q.all()
    existing_files: dict[tuple[str, int | None], tuple[CollectionFile, int, Media]] = {
        (f.source_id, m.episode_number): (f, media_id, m) for f, media_id, m in files_rows
    }
    # (media_id, source) → CollectionFile — to detect webhook-vs-sync source_id mismatches
    files_by_media_source: dict[tuple[int, CollectionSource], CollectionFile] = {
        (media_id, f.source): f for f, media_id, _ in files_rows
    }

    # All existing Collections for this user: media_id → Collection.id
    # Used to attach new CollectionFiles to existing Collections (multi-source items)
    colls_q = await db.execute(
        select(Collection.id, Collection.media_id).where(Collection.user_id == user_id)
    )
    existing_coll_by_media_id: dict[int, int] = {
        media_id: coll_id for coll_id, media_id in colls_q.all()
    }

    # All relevant media, keyed for O(1) lookup
    media_by_episode: dict[tuple, Media] = {}   # (show_id, season, ep) → Media
    media_by_tmdb: dict[tuple, Media] = {}       # (tmdb_id, media_type) → Media

    if media_type == MediaType.episode:
        show_ids = list(set(show_map.values()))
        if show_ids:
            episodes = await _select_in_chunks(
                db,
                lambda chunk: select(Media).where(Media.media_type == MediaType.episode, Media.show_id.in_(chunk)),
                show_ids,
            )
            for m in episodes:
                media_by_episode[(m.show_id, m.season_number, m.episode_number)] = m
        # Also pre-load orphaned episode rows (show_id=None, created by webhook before first sync)
        # so they can be deduplicated by TMDB ID instead of creating a second row.
        ep_tmdb_ids: set[int] = set()
        for item in items:
            tid = (
                get_jellyfin_tmdb_id(item.get("ProviderIds", {}))
                if source in _MEDIA_BROWSER_ITEM_SOURCES
                else plex.extract_tmdb_id(item.get("Guid", []))
            )
            if tid:
                ep_tmdb_ids.add(tid)
        if ep_tmdb_ids:
            orphans = await _select_in_chunks(
                db,
                lambda chunk: select(Media).where(
                    Media.media_type == MediaType.episode,
                    Media.tmdb_id.in_(chunk),
                    Media.show_id.is_(None),
                ),
                list(ep_tmdb_ids),
            )
            for m in orphans:
                media_by_tmdb[(m.tmdb_id, m.media_type)] = m
    else:
        tmdb_ids: set[int] = set()
        for item in items:
            tid = (
                get_jellyfin_tmdb_id(item.get("ProviderIds", {}))
                if source in _MEDIA_BROWSER_ITEM_SOURCES
                else plex.extract_tmdb_id(item.get("Guid", []))
            )
            if tid:
                tmdb_ids.add(tid)
        if tmdb_ids:
            medias = await _select_in_chunks(
                db,
                lambda chunk: select(Media).where(Media.media_type == media_type, Media.tmdb_id.in_(chunk)),
                list(tmdb_ids),
            )
            for m in medias:
                media_by_tmdb[(m.tmdb_id, m.media_type)] = m

    # #447/#472: media servers may report TVDB numbering for a show whose TVDB
    # and TMDB layouts diverge. Resolve each item through its episode-level TVDB
    # id so the lookups below land on the canonical row instead of creating a
    # divergent twin on every sync. Plex also builds a missing mapping here;
    # previously that happened only after selecting TVDB order on the show page.
    tvdb_positions: dict[tuple[int, int], tuple[int, int]] = {}
    moved_rows: list[Media] = []
    if media_type == MediaType.episode and show_ids:
        tvdb_positions = await _load_episode_tvdb_positions(
            db, items, source, show_map, show_id_to_tmdb, user_id, api_key
        )

    if tvdb_positions:
        merged_any, moved_rows = await _fold_divergent_episodes(
            db, items, source, show_map, show_id_to_tmdb, tvdb_positions, media_by_episode
        )
        if merged_any:
            await db.commit()
            media_by_episode.clear()
            for m in await _select_in_chunks(
                db,
                lambda chunk: select(Media).where(Media.media_type == MediaType.episode, Media.show_id.in_(chunk)),
                show_ids,
            ):
                media_by_episode[(m.show_id, m.season_number, m.episode_number)] = m
            # The CollectionFiles were keyed on the rows' old positions.
            files_q = await db.execute(
                select(CollectionFile, Collection.media_id, Media)
                .join(Collection, Collection.id == CollectionFile.collection_id)
                .join(Media, Media.id == Collection.media_id)
                .where(Collection.user_id == user_id, CollectionFile.source == source)
            )
            files_rows = files_q.all()
            existing_files = {(f.source_id, m.episode_number): (f, media_id, m) for f, media_id, m in files_rows}
            files_by_media_source = {(media_id, f.source): f for f, media_id, _ in files_rows}
            colls_q = await db.execute(
                select(Collection.id, Collection.media_id).where(Collection.user_id == user_id)
            )
            existing_coll_by_media_id = {media_id: coll_id for coll_id, media_id in colls_q.all()}

    # Reverse lookup: media.id → Media object (for healing unenriched items in skipped branch)
    media_by_id: dict[int, Media] = {m.id: m for _, _, m in files_rows}
    for m in list(media_by_episode.values()) + list(media_by_tmdb.values()):
        media_by_id[m.id] = m

    # Existing watch event media_ids (only need the int, not the ORM object).
    # existing_completed is the narrower set that actually finished (#253) -
    # Jellyfin/Emby can report PlayCount > 0 with Played still False (started
    # but not yet past their own played-threshold), which already_recorded
    # alone would treat as "nothing to do" forever, even once the server
    # later reports the real completion.
    we_res = await db.execute(select(WatchEvent.media_id, WatchEvent.completed).where(WatchEvent.user_id == user_id))
    we_rows = we_res.all()
    existing_watched: set[int] = {row[0] for row in we_rows}
    existing_completed: set[int] = {row[0] for row in we_rows if row[1]}

    # Rewatch-aware watched dedup: a show mid-rewatch must not skip an episode
    # just because raw history already has it (it always will - that's the
    # point of a rewatch) - it needs to check that rewatch's own progress
    # instead. A play only counts as fresh if the server's own last-played
    # date is after the rewatch started, since Plex/Jellyfin/Emby's "watched"
    # flag stays true forever once set, so every sync would otherwise look
    # like a fresh play for every episode.
    active_rewatches_by_show_id: dict[int, ShowRewatch] = {}
    rewatch_progressed_media_ids: set[int] = set()
    if media_type == MediaType.episode and show_ids:
        active_rewatches_by_show_id = await get_active_rewatches_for_shows(db, user_id, show_ids)
        if active_rewatches_by_show_id:
            progress_q = await db.execute(
                select(RewatchProgress.media_id).where(
                    RewatchProgress.rewatch_id.in_([r.id for r in active_rewatches_by_show_id.values()])
                )
            )
            rewatch_progressed_media_ids = {row[0] for row in progress_q.all()}

    # Existing ratings: media_id → Rating
    rat_res = await db.execute(
        select(Rating).where(
            Rating.user_id == user_id,
            Rating.season_number.is_(None),
            Rating.episode_order.is_(None),
        )
    )
    existing_ratings: dict[int, Rating] = {r.media_id: r for r in rat_res.scalars()}

    # ── Phase 2: Main sync loop (no N+1 queries, savepoints for error isolation) ──
    new_media_for_enrichment: list[tuple] = []  # (Media, series_tmdb_id | None)
    # Rows moved onto their canonical slot above: fill in the TMDB data (and tmdb_id)
    # they never had, exactly like a newly created episode.
    new_media_for_enrichment.extend((m, show_id_to_tmdb.get(m.show_id)) for m in moved_rows)
    skipped_warnings: list[dict] = []

    # collection_id → earliest add-date seen this run, applied in batches so a
    # large library costs one statement per batch rather than one per item.
    collection_heals: dict[int, datetime] = {}

    async def flush_collection_heals() -> None:
        if not collection_heals:
            return
        await db.execute(
            collection_added_at_heal_stmt(),
            [{"b_id": cid, "b_added": dt} for cid, dt in collection_heals.items()],
        )
        collection_heals.clear()

    for i, item in enumerate(items):
        new_media: Media | None = None
        try:
            async with db.begin_nested():
                if source in _MEDIA_BROWSER_ITEM_SOURCES:
                    source_id = str(item.get("Id"))
                    quality = extract_jellyfin_quality(item)
                    tmdb_id = get_jellyfin_tmdb_id(item.get("ProviderIds", {}))
                    parent_id = item.get("SeriesId")
                    name = item.get("Name")
                    season_num = item.get("ParentIndexNumber")
                    episode_num = item.get("IndexNumber")
                    if tvdb_positions:
                        canonical_pos = _canonical_episode_position(
                            item, source,
                            show_id_to_tmdb.get(show_map.get(str(parent_id))),
                            tvdb_positions,
                        )
                        if canonical_pos:
                            season_num, episode_num = canonical_pos
                else:  # Plex
                    source_id = str(item.get("ratingKey"))
                    quality = plex.extract_quality(item.get("Media", []))
                    tmdb_id = plex.extract_tmdb_id(item.get("Guid", []))
                    parent_id = item.get("grandparentRatingKey")
                    name = item.get("title")
                    season_num = item.get("parentIndex")
                    episode_num = item.get("index")
                    if tvdb_positions:
                        canonical_pos = _canonical_episode_position(
                            item, source,
                            show_id_to_tmdb.get(show_map.get(str(parent_id))),
                            tvdb_positions,
                        )
                        if canonical_pos:
                            season_num, episode_num = canonical_pos

                added_at = provider_added_at(item, source)

                if seen_source_ids is not None:
                    seen_source_ids.add(source_id)

                file_entry = existing_files.get((source_id, episode_num))
                media_id_for_watch: int | None = None
                heal_collection_id: int | None = None
                new_file_media_id: int | None = None
                show_id: int | None = None  # (re)assigned below for episodes; stays None for movies

                # Detect re-match: same Plex ratingKey but TMDB ID changed.
                # Evict the stale CollectionFile so the item is re-processed below.
                if file_entry and tmdb_id and sync_collection:
                    _, _existing_media_id, _existing_media = file_entry
                    if _existing_media.tmdb_id is not None and _existing_media.tmdb_id != tmdb_id:
                        stale_file = file_entry[0]
                        stale_collection_id = stale_file.collection_id
                        await db.delete(stale_file)
                        await db.flush()
                        remaining_q = await db.execute(
                            select(func.count(CollectionFile.id)).where(
                                CollectionFile.collection_id == stale_collection_id
                            )
                        )
                        if remaining_q.scalar() == 0:
                            stale_coll = await db.get(Collection, stale_collection_id)
                            if stale_coll:
                                await db.delete(stale_coll)
                                existing_coll_by_media_id.pop(_existing_media_id, None)
                        existing_files.pop((source_id, episode_num), None)
                        files_by_media_source.pop((_existing_media_id, source), None)
                        file_entry = None

                if file_entry:
                    existing_file, existing_media_id, existing_media_obj = file_entry
                    if sync_collection:
                        # Update quality metadata in-place on the CollectionFile.
                        # Never overwrite language lists with empty — bulk endpoints (e.g. Plex
                        # /library/sections/all) often omit Part.Stream data, so an empty result
                        # means "not available here", not "no languages".
                        existing_file.resolution = quality.get("resolution")
                        existing_file.video_codec = quality.get("video_codec")
                        existing_file.audio_codec = quality.get("audio_codec")
                        existing_file.audio_channels = quality.get("audio_channels")
                        if quality.get("audio_languages"):
                            existing_file.audio_languages = quality["audio_languages"]
                        if quality.get("subtitle_languages"):
                            existing_file.subtitle_languages = quality["subtitle_languages"]
                        existing_file.file_path = quality.get("file_path")
                        if connection_id is not None:
                            existing_file.connection_id = connection_id
                        if added_at is not None:
                            existing_file.added_at = added_at
                        heal_collection_id = existing_file.collection_id
                    stats["skipped"] += 1
                    media_id_for_watch = existing_media_id

                    # Heal missing TMDB ID for movies
                    if media_type == MediaType.movie and existing_media_obj.tmdb_id is None and tmdb_id is not None:
                        existing_media_obj = await apply_media_change_safely(
                            db, existing_media_obj, lambda m=existing_media_obj: setattr(m, "tmdb_id", tmdb_id)
                        )
                        if not any(m is existing_media_obj for m, _ in new_media_for_enrichment):
                            new_media_for_enrichment.append((existing_media_obj, None))

                    # Heal unenriched episodes: webhook may have created a Media row
                    # without show_id/poster_path before the first sync ran.
                    if media_type == MediaType.episode:
                        show_id = show_map.get(str(parent_id)) if parent_id else None
                        if show_id:
                            if existing_media_obj and (
                                existing_media_obj.show_id is None
                                or (existing_media_obj.poster_path is None and not existing_media_obj.tmdb_data)
                            ):
                                ep_series_tmdb_id = show_id_to_tmdb.get(show_id)
                                if ep_series_tmdb_id:
                                    existing_media_obj.show_id = show_id
                                    # Also fill in season/episode numbers if the webhook
                                    # created the row without them — required for enrichment.
                                    if existing_media_obj.season_number is None and season_num is not None:
                                        existing_media_obj.season_number = season_num
                                    if existing_media_obj.episode_number is None and episode_num is not None:
                                        existing_media_obj.episode_number = episode_num
                                    if not any(m is existing_media_obj for m, _ in new_media_for_enrichment):
                                        new_media_for_enrichment.append((existing_media_obj, ep_series_tmdb_id))
                        else:
                            # Heal missing show_title tag on existing stub episodes (synced before
                            # stub-tagging was introduced). Backfill so match-unmatched-show can find them.
                            if (
                                existing_media_obj.tmdb_id is None
                                and existing_media_obj.show_id is None
                                and not (existing_media_obj.tmdb_data or {}).get("show_title")
                            ):
                                _series_name = (
                                    item.get("SeriesName") if source in _MEDIA_BROWSER_ITEM_SOURCES
                                    else item.get("grandparentTitle")
                                )
                                if _series_name:
                                    existing_media_obj.tmdb_data = {
                                        **(existing_media_obj.tmdb_data or {}),
                                        "show_title": _series_name,
                                    }
                else:
                    show_id = show_map.get(str(parent_id)) if media_type == MediaType.episode else None

                    # For Jellyfin/Emby episodes whose metadata scraping failed: the item title
                    # is often the raw filename (e.g. "Show.Name.S02E01"). Try to salvage the
                    # season/episode numbers from the filename so the item can be stored and
                    # later enriched (or generate a Remap-capable enrichment warning) instead of
                    # being silently skipped as unmatched.
                    if (media_type == MediaType.episode and show_id and not tmdb_id
                            and (season_num is None or episode_num is None)):
                        _m = re.search(r'[Ss](\d+)[Ee](\d+)', name or '')
                        if _m:
                            if season_num is None:
                                season_num = int(_m.group(1))
                            if episode_num is None:
                                episode_num = int(_m.group(2))

                    # Look up existing media from pre-loaded dicts (O(1), no DB query)
                    if media_type == MediaType.episode and show_id:
                        media = media_by_episode.get((show_id, season_num, episode_num))
                        if not media and tmdb_id:
                            # Fallback: catch orphaned rows created by webhook without show_id
                            media = media_by_tmdb.get((tmdb_id, media_type))
                            if media:
                                # Backfill missing show_id so future lookups work correctly
                                media.show_id = show_id
                                media_by_episode[(show_id, season_num, episode_num)] = media
                    elif tmdb_id:
                        media = media_by_tmdb.get((tmdb_id, media_type))
                    else:
                        media = None

                    if media and (media.id, source) in files_by_media_source:
                        # Media has a CollectionFile for this source but a different source_id
                        # (e.g., webhook ratingKey differs from sync ratingKey for the same item).
                        # Update the existing CollectionFile in-place instead of inserting a duplicate.
                        if sync_collection:
                            existing_alt_file = files_by_media_source[(media.id, source)]
                            existing_alt_file.source_id = source_id
                            existing_alt_file.resolution = quality.get("resolution")
                            existing_alt_file.video_codec = quality.get("video_codec")
                            existing_alt_file.audio_codec = quality.get("audio_codec")
                            existing_alt_file.audio_channels = quality.get("audio_channels")
                            if quality.get("audio_languages"):
                                existing_alt_file.audio_languages = quality["audio_languages"]
                            if quality.get("subtitle_languages"):
                                existing_alt_file.subtitle_languages = quality["subtitle_languages"]
                            existing_alt_file.file_path = quality.get("file_path")
                            if connection_id is not None:
                                existing_alt_file.connection_id = connection_id
                            if added_at is not None:
                                existing_alt_file.added_at = added_at
                            # Keep in-memory maps consistent
                            old_source_id = existing_alt_file.source_id
                            existing_files.pop((old_source_id, episode_num), None)
                            existing_files[(source_id, episode_num)] = (existing_alt_file, media.id, tmdb_id)
                            files_by_media_source[(media.id, source)] = existing_alt_file
                            heal_collection_id = existing_alt_file.collection_id
                        stats["skipped"] += 1
                        media_id_for_watch = media.id
                    else:
                        if not media:
                            can_store_stub = False
                            series_name: str | None = None
                            plex_guids: list[str] = []
                            if not tmdb_id:
                                # TV episodes belonging to a known show can still be tracked and
                                # enriched later even without an individual episode TMDB ID (e.g.
                                # Jellyfin hasn't finished fetching episode metadata yet).
                                # Everything else (movies, episodes without show context) is skipped.
                                series_name = (
                                    item.get("SeriesName") if source in _MEDIA_BROWSER_ITEM_SOURCES
                                    else item.get("grandparentTitle")
                                ) if media_type == MediaType.episode else None

                                # Episodes with no TMDB show match but with a known series name,
                                # season, and episode number are stored as stubs so the user can
                                # later match them to TVDB from the Settings warnings panel.
                                # Movies with no TMDB match are stored as stubs so the user can
                                # later match them from the Settings warnings panel.
                                can_store_stub = (
                                    media_type == MediaType.episode
                                    and series_name
                                    and season_num is not None
                                    and episode_num is not None
                                ) or (
                                    media_type == MediaType.movie
                                    and bool(name)
                                )

                                if not (show_id or can_store_stub):
                                    skipped_warnings.append({
                                        "title": name,
                                        "media_type": media_type.value,
                                        "source_id": source_id,
                                        **({"series_name": series_name} if series_name else {}),
                                        "reason": "Unmatched on source — no TMDB ID available",
                                    })
                                    stats["skipped"] += 1
                                    raise Exception("Skip this item (unmatched)") # Triggers rollback of the nested transaction

                                # Stub episode/movie: add a warning (for the settings panel) and let the
                                # Media row be created below so the user can match it later.
                                if can_store_stub and not show_id:
                                    plex_guids = [
                                        g["id"] for g in (item.get("Guid") or [])
                                        if isinstance(g, dict) and g.get("id")
                                    ]
                                    skipped_warnings.append({
                                        "title": name,
                                        "media_type": media_type.value,
                                        "source_id": source_id,
                                        **({"series_name": series_name} if series_name else {}),
                                        **({"plex_guids": plex_guids} if plex_guids else {}),
                                        "reason": "Unmatched on source — no TMDB ID available",
                                    })

                            media, _created = await create_media_safely(
                                db,
                                tmdb_id,
                                media_type,
                                title=name,
                                show_id=show_id,
                                season_number=season_num,
                                episode_number=episode_num,
                            )
                            new_media = media  # Cache updated after savepoint commits below

                            # Tag stub episodes so the match-unmatched-show endpoint can find them
                            if can_store_stub and not show_id and media.tmdb_data is None and media_type == MediaType.episode:
                                media.tmdb_data = {
                                    "show_title": series_name,
                                    **({"plex_guids": plex_guids} if plex_guids else {}),
                                }

                            ep_series_tmdb_id = show_id_to_tmdb.get(show_id) if show_id else None
                            if tmdb_id or ep_series_tmdb_id:
                                new_media_for_enrichment.append((media, ep_series_tmdb_id))

                        if sync_collection:
                            coll_id = existing_coll_by_media_id.get(media.id)
                            if coll_id is None:
                                # Upsert guards against races between concurrent
                                # webhooks / savepoint rollbacks that desynchronise the
                                # in-memory dict from the DB. On conflict the row already
                                # exists, so keep whichever add-date is earlier rather
                                # than leaving it on the row's insert time.
                                coll_values = {"user_id": user_id, "media_id": media.id}
                                if added_at is not None:
                                    coll_values["added_at"] = added_at
                                coll_stmt = insert(Collection).values(**coll_values)
                                if added_at is not None:
                                    coll_stmt = coll_stmt.on_conflict_do_update(
                                        constraint="uq_collection_user_media",
                                        set_={"added_at": func.least(Collection.added_at, coll_stmt.excluded.added_at)},
                                    )
                                else:
                                    coll_stmt = coll_stmt.on_conflict_do_nothing(constraint="uq_collection_user_media")
                                await db.execute(coll_stmt)
                                await db.flush()
                                coll_result = await db.execute(
                                    select(Collection.id).where(
                                        Collection.user_id == user_id,
                                        Collection.media_id == media.id,
                                    )
                                )
                                coll_id = coll_result.scalar_one()
                                existing_coll_by_media_id[media.id] = coll_id
                                stat_key = "movies" if media_type == MediaType.movie else "series" if media_type == MediaType.series else "episodes"
                                stats[stat_key] = stats.get(stat_key, 0) + 1
                                if new_collected_ids is not None:
                                    new_collected_ids.add(media.id)
                            # else: collection already exists from another source — just add the file
                            db.add(CollectionFile(
                                collection_id=coll_id,
                                connection_id=connection_id,
                                source=source,
                                source_id=source_id,
                                added_at=added_at,
                                file_path=quality.get("file_path"),
                                resolution=quality.get("resolution"),
                                video_codec=quality.get("video_codec"),
                                audio_codec=quality.get("audio_codec"),
                                audio_channels=quality.get("audio_channels"),
                                audio_languages=quality.get("audio_languages"),
                                subtitle_languages=quality.get("subtitle_languages"),
                            ))
                            heal_collection_id = coll_id
                            new_file_media_id = media.id
                        media_id_for_watch = media.id

                if ratingkey_to_media_id is not None and media_id_for_watch is not None:
                    ratingkey_to_media_id[source_id] = media_id_for_watch

                if media_id_for_watch is not None:
                    watch_state = extract_watch_state(item, source)
                    if sync_watched and (watch_state["completed"] or watch_state["play_count"] > 0):
                        already_recorded = media_id_for_watch in existing_watched
                        rewatch_eligible = is_fresh_rewatch_play(
                            already_recorded,
                            media_type,
                            show_id,
                            media_id_for_watch,
                            active_rewatches_by_show_id,
                            rewatch_progressed_media_ids,
                            watch_state["last_played"],
                        )
                        # An existing record that never actually completed (#253 -
                        # e.g. Jellyfin/Emby reporting PlayCount > 0 while Played is
                        # still False, a partial watch under their own played
                        # threshold) must not block recording the real completion
                        # once the server later reports it - only a record that's
                        # ALREADY completed counts as nothing new to do here.
                        needs_completion = watch_state["completed"] and media_id_for_watch not in existing_completed
                        if not already_recorded or rewatch_eligible or needs_completion:
                            # Falling back to "now" here (#238) misrepresents every title
                            # the source has no last-played date for as watched at sync
                            # time, flooding the activity feed with false "just watched"
                            # entries. None (unknown date) is an established, already
                            # -supported state for this column - see Simkl's import path.
                            watch_event = WatchEvent(
                                user_id=user_id,
                                source=getattr(source, "value", source),
                                media_id=media_id_for_watch,
                                watched_at=watch_state["last_played"],
                                completed=watch_state["completed"],
                                play_count=max(1, watch_state["play_count"]),
                                progress_percent=1.0 if watch_state["completed"] else 0.0,
                            )
                            db.add(watch_event)
                            if watch_state["completed"]:
                                await db.flush()
                                await record_rewatch_progress(db, user_id, media_id_for_watch, watch_event.id)
                                existing_completed.add(media_id_for_watch)
                            existing_watched.add(media_id_for_watch)
                            if rewatch_eligible:
                                rewatch_progressed_media_ids.add(media_id_for_watch)
                            # Only finished plays fan out - mark_watched is
                            # all-or-nothing, so pushing a merely started item
                            # (#253) marks it fully watched on the other side.
                            if new_watched_ids is not None and watch_state["completed"]:
                                new_watched_ids.add(media_id_for_watch)

                    # A file that just appeared on this server for something Scrob
                    # already has a finished watch of (marked watched before it was
                    # collected) - the server has no idea, so hand it back to the
                    # caller to push there (#420).
                    if (
                        push_back is not None
                        and new_file_media_id == media_id_for_watch
                        and not watch_state["completed"]
                        and media_id_for_watch in existing_completed
                    ):
                        push_back[media_id_for_watch] = source_id

                    if sync_ratings and watch_state["user_rating"] is not None:
                        existing_r = existing_ratings.get(media_id_for_watch)
                        if existing_r:
                            existing_r.rating = watch_state["user_rating"]
                        else:
                            new_r = Rating(user_id=user_id, media_id=media_id_for_watch, rating=watch_state["user_rating"])
                            db.add(new_r)
                            existing_ratings[media_id_for_watch] = new_r
                        if new_ratings is not None:
                            new_ratings[(media_id_for_watch, None)] = watch_state["user_rating"]

            # Savepoint committed, so queue the collection's add-date only now:
            # an item that rolled back must not leave a heal behind for work
            # that was undone.
            if heal_collection_id is not None and added_at is not None:
                queued = collection_heals.get(heal_collection_id)
                if queued is None or added_at < queued:
                    collection_heals[heal_collection_id] = added_at

            # Savepoint committed - update pre-loaded caches so duplicates within the
            # same sync batch reuse the newly created media instead of creating another.
            if new_media:
                if media_type == MediaType.episode and new_media.show_id:
                    media_by_episode[(new_media.show_id, new_media.season_number, new_media.episode_number)] = new_media
                elif new_media.tmdb_id:
                    media_by_tmdb[(new_media.tmdb_id, new_media.media_type)] = new_media

        except Exception as e:
            if str(e) != "Skip this item (unmatched)":
                # Savepoint already rolled back — remove the enrichment entry we may have queued
                if new_media and new_media_for_enrichment and new_media_for_enrichment[-1][0] is new_media:
                    new_media_for_enrichment.pop()
                stats["errors"] += 1
                print(f"    Error syncing item {i}: {e}")
            # else: unmatched item, silently skipped (warning already added above)

        # Fix #494: batch bookkeeping must run for every item (even skipped ones),
        # otherwise a skip at a batch boundary loses the entire batch from processed_items.
        if (i + 1) % BATCH_SIZE == 0:
            await flush_collection_heals()
            await db.commit()
            if job_id:
                await db.execute(
                    update(SyncJob)
                    .where(SyncJob.id == job_id)
                    .values(processed_items=SyncJob.processed_items + BATCH_SIZE, updated_at=func.now())
                )
                await db.commit()
                await _raise_if_cancelled(db, job_id)
            print(f"    Processed {i+1}/{len(items)} items...")

    await flush_collection_heals()
    await db.commit()
    processed_remainder = len(items) % BATCH_SIZE
    if job_id and processed_remainder > 0:
        await db.execute(
            update(SyncJob)
            .where(SyncJob.id == job_id)
            .values(processed_items=SyncJob.processed_items + processed_remainder, updated_at=func.now())
        )
        await db.commit()
        await _raise_if_cancelled(db, job_id)

    # ── Phase 3: Batch enrich newly created media ─────────────────────────────
    warnings: list[dict] = []
    if new_media_for_enrichment:
        unique_seasons = len({(stid, m.season_number) for m, stid in new_media_for_enrichment if m.media_type == MediaType.episode and stid})
        print(f"  Enriching {len(new_media_for_enrichment)} new items ({unique_seasons} unique seasons)...")

        # Build series_tmdb_id → source title map so warnings can name the show
        series_title_map: dict[int, str] = {}
        if media_type == MediaType.episode:
            for item in items:
                if source in _MEDIA_BROWSER_ITEM_SOURCES:
                    parent_id = str(item.get("SeriesId", ""))
                    title = item.get("SeriesName")
                else:
                    parent_id = str(item.get("grandparentRatingKey", ""))
                    title = item.get("grandparentTitle")
                if parent_id and title:
                    show_id = show_map.get(parent_id)
                    if show_id:
                        series_tmdb_id = show_id_to_tmdb.get(show_id)
                        if series_tmdb_id:
                            series_title_map[series_tmdb_id] = title

        warnings = await batch_enrich_items(
            db, new_media_for_enrichment, api_key=api_key, show_title_map=series_title_map, user_id=user_id,
            prune_absent=(not sync_collection and source == CollectionSource.nuvio),
        )
        await db.commit()

    all_warnings = skipped_warnings + warnings
    print(f"  Finished syncing {media_type.value}s. Stats: {stats}")
    return all_warnings


async def run_jellyfin_sync(user_id: int, job_id: int, movie_limit: int, show_limit: int, connection_id: int | None = None):
    async with _sync_semaphore:
        await _run_jellyfin_sync(user_id, job_id, movie_limit, show_limit, connection_id)


async def _run_jellyfin_sync(user_id: int, job_id: int, movie_limit: int, show_limit: int, connection_id: int | None = None):
    print(f"Starting Jellyfin sync for user {user_id}, job {job_id}")
    async_session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with async_session() as db:
        try:
            if not await _mark_job_running_unless_cancelled(db, job_id, processed_items=0, total_items=0):
                print(f"Jellyfin sync job {job_id} was cancelled before it started - skipping")
                return

            settings_result = await db.execute(select(UserSettings).where(UserSettings.user_id == user_id))
            settings = settings_result.scalar_one_or_none()
            tmdb_api_key = await _get_effective_tmdb_key(db, settings)

            # Load the specific connection (or oldest jellyfin connection for this user)
            conn_q = select(MediaServerConnection).where(
                MediaServerConnection.user_id == user_id,
                MediaServerConnection.type == "jellyfin",
            )
            if connection_id:
                conn_q = conn_q.where(MediaServerConnection.id == connection_id)
            else:
                conn_q = conn_q.order_by(MediaServerConnection.id.asc()).limit(1)
            conn_result = await db.execute(conn_q)
            conn = conn_result.scalar_one_or_none()

            if not conn or not tmdb_api_key:
                err = "Missing Jellyfin connection or TMDB API key"
                await db.execute(update(SyncJob).where(SyncJob.id == job_id).values(status=SyncStatus.failed, error_message=err))
                await db.commit()
                return

            j_url, j_token, j_user = conn.url, conn.token, conn.server_user_id

            print(f"  Fetching libraries from {j_url}")
            libraries = await jellyfin.get_libraries(j_url, j_token, j_user)

            sel_result = await db.execute(
                select(JellyfinLibrarySelection).where(JellyfinLibrarySelection.connection_id == conn.id)
            )
            selected_ids = {row.library_id for row in sel_result.scalars().all()}
            if selected_ids:
                libraries = [lib for lib in libraries if lib.get("Id") in selected_ids]

            print(f"  Found {len(libraries)} libraries to sync")
            stats = {"movies": 0, "episodes": 0, "skipped": 0, "errors": 0}
            all_warnings: list[dict] = []
            total_discovered = 0
            _new_watched: set[int] = set()
            _new_ratings: RatingChanges = {}
            _new_collected: set[int] = set()
            _push_back: dict[int, str] = {}
            _seen_collection_source_ids: set[str] = set()

            for lib in libraries:
                lib_type = (lib.get("CollectionType") or "").lower()
                lib_id = lib.get("Id")
                lib_name = lib.get("Name")
                print(f"  Processing library: {lib_name} ({lib_type})")

                if lib_type == "movies":
                    items = await jellyfin.get_movies(lib_id, j_url, j_token, j_user)

                    if movie_limit:
                        items = items[:movie_limit]

                    movies_without_tmdb = [
                        m for m in items
                        if not get_jellyfin_tmdb_id(m.get("ProviderIds", {}))
                        and (m.get("ProviderIds", {}).get("Imdb") or m.get("Name"))
                    ]
                    if movies_without_tmdb:
                        print(f"    Resolving {len(movies_without_tmdb)} movies via IMDb/title fallback...")
                        semaphore = asyncio.Semaphore(TMDB_CONCURRENCY)

                        async def resolve_movie_tmdb_id(m: dict) -> None:
                            async with semaphore:
                                pids = m.get("ProviderIds", {})
                                imdb_id = pids.get("Imdb") or pids.get("imdb")
                                try:
                                    if imdb_id:
                                        res = await tmdb.find_by_external_id(imdb_id, "imdb_id", api_key=tmdb_api_key)
                                        if res.get("movie_results"):
                                            tid = res["movie_results"][0]["id"]
                                            m.setdefault("ProviderIds", {})["Tmdb"] = str(tid)
                                            return
                                    title = m.get("Name")
                                    year = m.get("ProductionYear")
                                    if title:
                                        res = await tmdb.search_movies(title, year=year, api_key=tmdb_api_key)
                                        if res.get("results"):
                                            best = res["results"][0]
                                            for r in res["results"]:
                                                if r.get("title", "").lower() == title.lower():
                                                    best = r
                                                    break
                                            tid = best["id"]
                                            m.setdefault("ProviderIds", {})["Tmdb"] = str(tid)
                                except Exception as e:
                                    print(f"    Could not resolve movie '{m.get('Name')}': {e}")

                        await asyncio.gather(*[resolve_movie_tmdb_id(m) for m in movies_without_tmdb])

                    total_discovered += len(items)
                    await db.execute(update(SyncJob).where(SyncJob.id == job_id).values(total_items=total_discovered, current_step="Pulling movies"))
                    await db.commit()

                    w = await sync_items(items, MediaType.movie, CollectionSource.jellyfin, db, stats, user_id, job_id, api_key=tmdb_api_key,
                        sync_collection=conn.sync_collection, sync_watched=conn.sync_watched, sync_ratings=conn.sync_ratings,
                        new_watched_ids=_new_watched, new_ratings=_new_ratings, new_collected_ids=_new_collected, connection_id=conn.id, push_back=_push_back,
                        seen_source_ids=_seen_collection_source_ids)
                    all_warnings.extend(w)

                elif lib_type in ("tvshows", "tv"):
                    shows = await jellyfin.get_shows(lib_id, j_url, j_token, j_user)
                    if show_limit:
                        shows = shows[:show_limit]

                    series_tmdb_map = {
                        s.get("Id"): get_jellyfin_tmdb_id(s.get("ProviderIds", {}))
                        for s in shows if get_jellyfin_tmdb_id(s.get("ProviderIds", {}))
                    }

                    total_discovered += len(series_tmdb_map)
                    await db.execute(update(SyncJob).where(SyncJob.id == job_id).values(total_items=total_discovered, current_step="Pulling shows"))
                    await db.commit()

                    print(f"    Mapping {len(series_tmdb_map)} shows to TMDB...")
                    show_map, show_id_to_tmdb = await sync_shows_batch(series_tmdb_map, db, api_key=tmdb_api_key)
                    unmatched_shows = [s for s in shows if str(s.get("Id")) not in show_map]
                    for s in unmatched_shows:
                        all_warnings.append({
                            "title": s.get("Name"),
                            "media_type": "series",
                            "source_id": str(s.get("Id")),
                            "reason": "Unmatched on source — no TMDB ID available for the series",
                        })

                    items = await jellyfin.get_episodes(lib_id, j_url, j_token, j_user)
                    filtered_episodes = [e for e in items if str(e.get("SeriesId")) in show_map]
                    unmatched_series_ids = {str(s.get("Id")) for s in shows if str(s.get("Id")) not in show_map}
                    unmatched_series_episodes = [e for e in items if str(e.get("SeriesId")) in unmatched_series_ids]

                    total_discovered = (
                        total_discovered - len(series_tmdb_map)
                        + _sync_row_count(filtered_episodes, MediaType.episode, CollectionSource.jellyfin)
                        + _sync_row_count(unmatched_series_episodes, MediaType.episode, CollectionSource.jellyfin)
                    )
                    await db.execute(update(SyncJob).where(SyncJob.id == job_id).values(total_items=total_discovered, current_step="Pulling episodes"))
                    await db.commit()

                    w = await sync_items(
                        filtered_episodes, MediaType.episode, CollectionSource.jellyfin,
                        db, stats, user_id, job_id, show_map,
                        api_key=tmdb_api_key, show_id_to_tmdb=show_id_to_tmdb,
                        sync_collection=conn.sync_collection, sync_watched=conn.sync_watched, sync_ratings=conn.sync_ratings,
                        new_watched_ids=_new_watched, new_ratings=_new_ratings, new_collected_ids=_new_collected, connection_id=conn.id, push_back=_push_back,
                        seen_source_ids=_seen_collection_source_ids,
                    )
                    all_warnings.extend(w)

                    if unmatched_series_episodes:
                        w = await sync_items(
                            unmatched_series_episodes, MediaType.episode, CollectionSource.jellyfin,
                            db, stats, user_id, job_id, {},
                            api_key=tmdb_api_key, show_id_to_tmdb={},
                            sync_collection=conn.sync_collection, sync_watched=conn.sync_watched, sync_ratings=conn.sync_ratings,
                            new_watched_ids=_new_watched, new_ratings=_new_ratings, new_collected_ids=_new_collected, connection_id=conn.id, push_back=_push_back,
                            seen_source_ids=_seen_collection_source_ids,
                        )
                        all_warnings.extend(w)

            if conn.sync_collection and not movie_limit and not show_limit:
                removed_media_ids = await _remove_stale_collection_files(
                    db, user_id, CollectionSource.jellyfin, conn.id, _seen_collection_source_ids,
                )
                if removed_media_ids:
                    stats["removed"] = len(removed_media_ids)
                    await db.commit()
                    print(f"Jellyfin sync job {job_id}: removed {len(removed_media_ids)} item(s) no longer in Jellyfin.")

            pushed_back = await _push_watched_back_to_source(db, user_id, conn, _push_back)
            if pushed_back:
                print(f"Jellyfin sync job {job_id}: pushed watched state for {pushed_back} newly collected item(s).")

            await _prune_obsolete_progress(db, user_id)

            print(f"Jellyfin sync job {job_id} completed. Stats: {stats}")
            # A pull only populates scrob's own data — it never automatically pushes to
            # other connections; users push explicitly per-service (the "Push" buttons).
            all_warnings = await _stamp_matched_show_warnings(db, user_id, all_warnings)
            await db.execute(update(SyncJob).where(SyncJob.id == job_id).values(status=SyncStatus.completed, stats=stats, warnings=all_warnings or None, updated_at=func.now()))
            await db.commit()
            asyncio.create_task(pre_cache_all_collected_bg())
            _apply_default_episode_order_bg(user_id, _new_collected)
        except SyncCancelled:
            print(f"Jellyfin sync job {job_id} cancelled")
            await db.rollback()
            await db.execute(update(SyncJob).where(SyncJob.id == job_id).values(status=SyncStatus.cancelled, stats=stats, updated_at=func.now()))
            await db.commit()
        except Exception as e:
            print(f"Jellyfin sync job {job_id} failed: {e}")
            import traceback
            traceback.print_exc()
            await db.rollback()
            await db.execute(update(SyncJob).where(SyncJob.id == job_id).values(status=SyncStatus.failed, error_message=str(e)[:900]))
            await db.commit()


_BACKFILL_CHUNK = 50  # HTTP calls per chunk; commit + progress update after each


async def _push_watched_back_to_source(
    db: AsyncSession,
    user_id: int,
    conn: MediaServerConnection,
    push_back: dict[int, str],
) -> int:
    """Push Scrob's existing watched state to ``conn`` for items that just
    appeared in its library (#420): something marked watched in Scrob before it
    was collected would otherwise stay unwatched on the server until a full push.

    Gated on the connection's own push_watched flag, and unlike the rest of a
    pull this is the one thing it pushes back - to the very server it just
    read, and only for items that server had no watch state for, with the
    original watch date. Returns how many pushes succeeded.
    """
    if not push_back or not conn.push_watched or conn.type != "jellyfin":
        return 0

    from routers.webhooks import mark_pushed_watched

    # One push per server item - a multi-episode file maps several media rows to one source_id.
    by_source_id: dict[str, int] = {}
    for media_id, source_id in push_back.items():
        by_source_id.setdefault(source_id, media_id)

    watched_at_by_media = await _latest_watched_at(db, user_id, list(by_source_id.values()))
    sem = asyncio.Semaphore(20)

    async def _push_one(source_id: str, media_id: int) -> bool:
        async with sem:
            try:
                # Registered before the call so the server's UserDataSaved echo
                # can't beat it (#247/#251).
                mark_pushed_watched(user_id, media_id)
                return await jellyfin.mark_watched(
                    conn.url, conn.token, conn.server_user_id, source_id,
                    played_at=watched_at_by_media.get(media_id),
                )
            except Exception:
                return False

    results = await asyncio.gather(*[_push_one(sid, mid) for sid, mid in by_source_id.items()])
    return sum(1 for ok in results if ok)


# How long a webhook-created (provisional) WatchEvent's watched_at — this
# server's receipt time for the completion webhook — can plausibly lag behind
# Plex's own recorded viewedAt for that same play, before this stops treating
# them as the same play. Bounded by webhook delivery/processing latency only,
# not by content runtime — unlike a runtime-based guess, this reflects the
# actual mechanism of the drift (see GitHub #135).
PLEX_WEBHOOK_RECONCILE_WINDOW = timedelta(minutes=10)

# Same idea, but for a *confirmed* (non-provisional) WatchEvent - e.g. one
# created directly by "mark as watched" in Scrob's own UI, not a webhook
# receipt estimate. Marking something watched pushes to every push-enabled
# connection synchronously, in the same request (see history.py's
# _push_watch_state) - so a Plex play that shows up within a couple minutes
# of an existing confirmed watch for the same media is almost certainly that
# same push echoing back, not an independent second viewing. Kept much
# tighter than the provisional window: unlike a webhook's receipt-time
# estimate (which is expected to drift), a confirmed event's own timestamp is
# already meaningful and shouldn't be treated as approximate over a wide
# window (see GitHub #320).
PLEX_CONFIRMED_RECONCILE_WINDOW = timedelta(minutes=2)
_PLEX_HISTORY_CHUNK = 200  # WatchEvents per commit, for a large first-time backfill


def _nuvio_datetime(epoch_ms: object) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(epoch_ms) / 1000, tz=timezone.utc).replace(tzinfo=None)
    except (TypeError, ValueError, OSError, OverflowError):
        return None


# A resume position stamped within this grace window after a completed watch is
# only pruned if its position is near the end of the media (_TAIL_PROGRESS_THRESHOLD),
# heuristically treated as a client reporting its final position / tail out of order
# as playback finishes.
#
# Limitation: this heuristic cannot distinguish a client tail report from a genuine
# rewatch where the user immediately restarted and seeked past the threshold within
# the grace window; such seeked rewatches will be pruned. Genuine newer rewatches
# with progress below this threshold within the window, or any rewatch dated after
# the grace window, are preserved.
_OBSOLETE_PROGRESS_GRACE = timedelta(minutes=5)
_TAIL_PROGRESS_THRESHOLD = TAIL_PROGRESS_THRESHOLD
_GUARDED_DELETE_BATCH = 400


async def _prune_obsolete_progress(db: AsyncSession, user_id: int) -> int:
    """Drop resume positions that a later completed watch has superseded (#584).

    Nuvio/Stremio imports record an episode's intermediate position while it is
    playing and its completed watch later, so Continue Watching kept showing
    the finished episode at its old percentage. A position is obsolete when the
    newest completed watch of the same item is not older than it, or when it
    falls within a grace window after completion and has progress at or above
    _TAIL_PROGRESS_THRESHOLD (heuristically assumed to be a client reporting its
    final position as playback ends).

    Limitation: this heuristic cannot distinguish a delayed playback tail report
    from a genuine rewatch where the user seeked past _TAIL_PROGRESS_THRESHOLD within
    _OBSOLETE_PROGRESS_GRACE of completion. Genuine newer rewatches with partial
    positions below the threshold within the grace window, or any position updated
    after the grace window, are kept."""
    progress_rows = (
        await db.execute(
            select(
                PlaybackProgress.id,
                PlaybackProgress.media_id,
                PlaybackProgress.updated_at,
                PlaybackProgress.progress_percent,
                PlaybackProgress.progress_seconds,
            ).where(
                PlaybackProgress.user_id == user_id
            )
        )
    ).all()
    if not progress_rows:
        return 0
    media_ids = list({media_id for _, media_id, _, _, _ in progress_rows})
    latest_watch: dict[int, datetime] = {}
    for i in range(0, len(media_ids), _MAX_IN_PARAMS):
        result = await db.execute(
            select(WatchEvent.media_id, func.max(WatchEvent.watched_at))
            .where(
                WatchEvent.user_id == user_id,
                WatchEvent.completed.is_(True),
                WatchEvent.watched_at.isnot(None),
                WatchEvent.media_id.in_(media_ids[i : i + _MAX_IN_PARAMS]),
            )
            .group_by(WatchEvent.media_id)
        )
        latest_watch.update({media_id: watched_at for media_id, watched_at in result.all()})
    obsolete_entries = [
        (progress_id, updated_at, progress_percent, progress_seconds)
        for progress_id, media_id, updated_at, progress_percent, progress_seconds in progress_rows
        if updated_at is not None
        and media_id in latest_watch
        and (
            updated_at <= latest_watch[media_id]
            or (
                updated_at <= latest_watch[media_id] + _OBSOLETE_PROGRESS_GRACE
                and (progress_percent or 0.0) >= _TAIL_PROGRESS_THRESHOLD
            )
        )
    ]
    if not obsolete_entries:
        return 0

    deleted_count = 0
    # Guarded deletion: prevent data loss if a concurrent transaction updated the row
    # (e.g. to a newer genuine rewatch position, or a source sync like Nuvio/ARVIO writing
    # updated progress with a retained or source-provided timestamp) between our read and delete.
    # By guarding on all observed mutable fields:
    # (PlaybackProgress.id == pid, PlaybackProgress.updated_at == obs_ts,
    #  PlaybackProgress.progress_percent == obs_pct, PlaybackProgress.progress_seconds == obs_sec),
    # any row modified since observation is preserved.
    for i in range(0, len(obsolete_entries), _GUARDED_DELETE_BATCH):
        batch = obsolete_entries[i : i + _GUARDED_DELETE_BATCH]
        clauses = []
        for pid, obs_ts, obs_pct, obs_sec in batch:
            conds = [PlaybackProgress.id == pid]
            if obs_ts is None:
                conds.append(PlaybackProgress.updated_at.is_(None))
            else:
                conds.append(PlaybackProgress.updated_at == obs_ts)
            if obs_pct is None:
                conds.append(PlaybackProgress.progress_percent.is_(None))
            else:
                conds.append(PlaybackProgress.progress_percent == obs_pct)
            if obs_sec is None:
                conds.append(PlaybackProgress.progress_seconds.is_(None))
            else:
                conds.append(PlaybackProgress.progress_seconds == obs_sec)
            clauses.append(and_(*conds))
        guard = or_(*clauses) if len(clauses) > 1 else clauses[0]
        res = await db.execute(
            delete(PlaybackProgress).where(
                PlaybackProgress.user_id == user_id,
                guard,
            )
        )
        if res.rowcount is not None and res.rowcount >= 0:
            deleted_count += res.rowcount

    if deleted_count > 0:
        await db.commit()
    return deleted_count


# An item Stremio synced that Scrob can't match (no IMDb id, a show TMDB doesn't
# know) is retried on the next syncs in case it was a transient failure; after
# this many failed attempts it is left alone until Stremio modifies it again.
STREMIO_MAX_PULL_ATTEMPTS = 5


async def _get_connection_or_404(db: AsyncSession, connection_id: int, user_id: int) -> MediaServerConnection:
    result = await db.execute(
        select(MediaServerConnection).where(
            MediaServerConnection.id == connection_id,
            MediaServerConnection.user_id == user_id,
        )
    )
    conn = result.scalar_one_or_none()
    if not conn:
        raise HTTPException(status_code=404, detail="Connection not found")
    return conn


@router.post("/connection/{connection_id}")
async def sync_connection(
    connection_id: int,
    background_tasks: BackgroundTasks,
    movie_limit: int = Query(default=0),
    show_limit: int = Query(default=0),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    conn = await _get_connection_or_404(db, connection_id, current_user.id)

    settings_result = await db.execute(select(UserSettings).where(UserSettings.user_id == current_user.id))
    settings = settings_result.scalar_one_or_none()
    if not await _get_effective_tmdb_key(db, settings):
        raise HTTPException(status_code=400, detail="TMDB API key required")


    if conn.type != "jellyfin":
        raise HTTPException(status_code=400, detail=f"Unsupported connection type: {conn.type}")
    source = CollectionSource.jellyfin

    job = SyncJob(user_id=current_user.id, source=source, status=SyncStatus.pending, connection_id=connection_id, job_type="pull")
    db.add(job)
    await db.commit()
    await db.refresh(job)

    background_tasks.add_task(run_jellyfin_sync, current_user.id, job.id, movie_limit, show_limit, connection_id)
    return {"status": "started", "job_id": job.id, "message": "Jellyfin sync is running in the background"}


# Shown on Connections when a full push cannot resolve a WatchEvent to a
# server item (#304). Must not look like an unmatched-TMDB pull warning:
# those have `title` + `reason` + `media_type` and a Match button.
WATCHED_STATE_UNREADABLE_REASON = "Could not read the item's watched state from the server, so nothing was pushed"
WATCHED_LOOKUP_FAILED_REASON = (
    "Not found on this server - no matching library item for this watch"
)


PUSH_FAILED_WARNING_CAP = 5000
UNKNOWN_PUSH_FAILURE_REASON = "The server rejected the request or it failed - see the server log"


async def _stamp_matched_show_warnings(db: AsyncSession, user_id: int, warnings: list[dict]) -> list[dict]:
    """Auto-stamp warnings for shows that have already been TVDB-matched by this user.

    On every sync, series/episode warnings are regenerated fresh without matched state.
    This helper checks each warning title against already-matched Media rows and stamps
    matched:true + tvdb/show info so the panel renders the correct badge without requiring
    the user to re-run the match action.
    """
    from sqlalchemy import func as sa_func

    titles = set()
    for w in warnings:
        t = w.get("title") or w.get("series_name")
        if t:
            titles.add(t.lower())

    if not titles:
        return warnings

    # Find any episode Media row per matched title (show_id set, show has tvdb_id)
    matched_ep_result = await db.execute(
        select(Media, Show)
        .join(Collection, Collection.media_id == Media.id)
        .join(Show, Show.id == Media.show_id)
        .where(
            Collection.user_id == user_id,
            Media.media_type == MediaType.episode,
            Media.show_id.isnot(None),
            Show.tvdb_id.isnot(None),
            sa_func.lower(Media.tmdb_data["show_title"].astext).in_(list(titles)),
        )
        .limit(len(titles) * 5)
    )
    title_to_show: dict[str, Show] = {}
    for media, show in matched_ep_result.all():
        key = (media.tmdb_data or {}).get("show_title", "").lower()
        if key and key not in title_to_show:
            title_to_show[key] = show

    if not title_to_show:
        return warnings

    stamped = []
    for w in warnings:
        raw_title = w.get("title") or w.get("series_name") or ""
        show = title_to_show.get(raw_title.lower())
        if show and not w.get("matched"):
            stamped.append({
                **w,
                "matched": True,
                "matched_tvdb_id": show.tvdb_id,
                "matched_show_id": show.tmdb_id,
                "matched_show_title": show.title,
            })
        else:
            stamped.append(w)
    return stamped


# ── Season override endpoints ─────────────────────────────────────────────────


# ── Unmatched show matching ───────────────────────────────────────────────────


_WARNINGS_ELEMENTS_SQL = (
    "jsonb_array_elements(CASE WHEN jsonb_typeof(sync_jobs.warnings) = 'array' "
    "THEN sync_jobs.warnings ELSE '[]'::jsonb END)"
)
# SQL twins of the title tests the warning-rewrite callers apply in Python.
_WARNING_SHOW_TITLE_SQL = "(lower(coalesce(w->>'series_name', '')) = :t OR lower(coalesce(w->>'title', '')) = :t)"
_WARNING_MOVIE_TITLE_SQL = "(w->>'media_type' = 'movie' AND lower(coalesce(w->>'title', '')) = :t)"


# ── Unmatched movie matching ──────────────────────────────────────────────────


