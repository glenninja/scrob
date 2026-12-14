import asyncio
import logging
from datetime import date, datetime, timedelta, timezone
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import Integer, and_, bindparam, case, column, desc, func, or_, select, tuple_
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload, aliased
from db import get_db
from models.media import Media
from models.show import Show
from models.events import WatchEvent
from models.collection import Collection
from models.base import MediaType
from models.users import UserSettings
from models.rewatch import ShowRewatch, RewatchProgress
from routers.media import enrich_with_state, get_user_tmdb_key, check_tmdb_key
from core.episode_order import is_aired_order
from core.translations import get_user_metadata_language, get_media_translations, upsert_media_translation, apply_media_translations, get_show_translations
from core.rewatch import capped_season_episode_counts
from core.media_runtime import effective_runtime_expression
from core.episode_order import get_episode_orders_for_series

from dependencies import get_current_user_or_api_key
from models.users import User
import core.tvdb as tvdb_client

router = APIRouter()
logger = logging.getLogger(__name__)


def _effective_runtime(media: Media) -> int | None:
    """Media.runtime, falling back to the cached tmdb_data.runtime for rows
    enriched before #169 populated the column - a NULL there freezes the
    Now Playing bar's live progress (#383). The migration backfills existing
    rows; this covers anything that still slips through."""
    if media.runtime:
        return media.runtime
    raw = (media.tmdb_data or {}).get("runtime")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


# How recently a completed WatchEvent must have landed for the "rate it now"
# popup to still be worth showing when a session drops off the Now Playing bar.
RATE_PROMPT_WINDOW = timedelta(minutes=15)


def _format_media_item(media: Media) -> dict:
    data = {
        "id": media.id,
        "tmdb_id": media.tmdb_id, "tvdb_id": media.tvdb_id, "imdb_id": media.imdb_id,
        "type": media.media_type,
        "title": media.title,
        "overview": media.overview,
        "poster_path": media.poster_path,
        "backdrop_path": media.backdrop_path,
        "release_date": media.release_date,
        "tmdb_rating": media.tmdb_rating,
        "season_number": media.season_number,
        "episode_number": media.episode_number,
        "runtime": _effective_runtime(media),
        "genres": (media.tmdb_data or {}).get("genres", []),
        "library": None,
        "in_library": False,
        "show_id": media.show_id,
        "tvdb_sourced": is_unmapped_tvdb_episode(media),
    }
    if media.media_type == MediaType.episode and media.show:
        data["show_title"] = media.show.title
        data["show_poster_path"] = media.show.poster_path
        data["show_backdrop_path"] = media.show.backdrop_path
        data["show_tmdb_id"] = media.show.tmdb_id
        data["show_tvdb_id"] = media.show.tvdb_id
    return data


# Shows whose stored status says they're finished can never gain a new episode.
# Revivals (e.g. Futurama) are caught by main.py's daily metadata sweep flipping
# this status back within a day (#307).
FINAL_STATUSES = {"Ended", "Canceled"}

# How stale a show's tmdb_data snapshot may get before Next Up stops trusting it
# and re-fetches live. The daily sweep rewrites every snapshot roughly every
# 24h, so while it's running this threshold is never reached and the request
# path stays fetch-free; if the sweep is down, each show degrades to one live
# fetch per ~26h instead of the snapshot going permanently stale (#287).
_NEXT_UP_SNAPSHOT_MAX_AGE = timedelta(hours=26)


def _next_up_needs_live_fetch(show, today: date, now: datetime) -> bool:
    """Whether get_next_up's missing-episode fallback must ask TMDB about this
    show, or can answer from the tmdb_data snapshot on the Show row (#332).

    The per-request question is only "has an episode appeared after the user's
    furthest-watched position?" - and the snapshot already knows when that
    can't have happened:
      - a finished show can't gain episodes (revivals flip its status via the
        daily sweep, #307);
      - a still-running show announces its next episode's air date ahead of
        time (next_episode_to_air) - until that date arrives, nothing new can
        have aired;
      - a snapshot refreshed within ~a day with no scheduled next episode
        means TMDB had nothing new either.
    Everything else - a next episode whose air date has arrived, or a
    never-written or stale snapshot - gets a live fetch, so unlike #287 a
    snapshot can never go permanently stale: it is refreshed by the daily
    sweep, and re-fetched here the moment it's overdue.
    """
    if not show or not show.tmdb_id:
        # No TMDB identity - there's nothing to fetch (unchanged behavior:
        # unmapped-TVDB shows get their episodes from TVDB sync, not here).
        return False
    data = show.tmdb_data or {}
    if data.get("source") == "tvdb":
        # TVDB-sourced snapshot: its season layout is TVDB-shaped (#335) and
        # must never be fetched-over / rewritten with TMDB-shaped data here.
        return False
    if (show.status or "") in FINAL_STATUSES:
        # A finished show's season list can't change. "seasons" missing
        # entirely means some path set the status without ever storing a
        # snapshot - fetch once to build it.
        return "seasons" not in data
    next_air = (data.get("next_episode_to_air") or {}).get("air_date")
    if next_air and next_air <= today.isoformat():
        return True
    refreshed_at = data.get("refreshed_at")
    if not refreshed_at:
        return True
    try:
        refreshed = datetime.fromisoformat(refreshed_at)
    except (TypeError, ValueError):
        return True
    if refreshed.tzinfo is None:
        refreshed = refreshed.replace(tzinfo=timezone.utc)
    return now - refreshed > _NEXT_UP_SNAPSHOT_MAX_AGE


def _compute_next_episode(seasons: list[dict], season: int, episode: int) -> tuple[int, int] | None:
    """Given a show's TMDB season metadata and the last-watched (season, episode),
    returns the next (season, episode), or None if the show has no more aired/
    known episodes after it. Specials (season 0) are never returned."""
    real_seasons = sorted(
        (s for s in seasons if s.get("season_number", 0) > 0),
        key=lambda s: s["season_number"],
    )
    current_season = next((s for s in real_seasons if s["season_number"] == season), None)
    if current_season and episode < current_season.get("episode_count", 0):
        return season, episode + 1
    upcoming = next(
        (s for s in real_seasons if s["season_number"] > season and s.get("episode_count", 0) > 0),
        None,
    )
    if upcoming:
        return upcoming["season_number"], 1
    return None


def _next_up_gap_show_ids(
    next_per_show: dict[int, "Media"],
    last_per_show: dict[int, tuple[int, int]],
    skip_show_ids: set[int],
) -> set[int]:
    """Shows whose locally stored "next" episode is not the real next one.

    The candidate query returns the first episode row that exists after the last
    watched one. When only some episodes are collected (S02E01-E03 missing, S02E04
    present), that row sits *past* the actual next episode, so Next Up skipped
    straight over the unwatched ones (#564). Compare it with the position the
    show's season metadata says should come next and report the shows where the
    stored row is strictly later, so the caller can create the true next episode.
    A show without season metadata, or a row at or before the expected position
    (stale episode counts), is left alone.
    """
    gaps: set[int] = set()
    for show_id, media in next_per_show.items():
        if show_id in skip_show_ids or show_id not in last_per_show:
            continue
        show = getattr(media, "show", None)
        seasons = (getattr(show, "tmdb_data", None) or {}).get("seasons")
        if not seasons or media.season_number is None or media.episode_number is None:
            continue
        expected = _compute_next_episode(seasons, *last_per_show[show_id])
        if expected is not None and (media.season_number, media.episode_number) > expected:
            gaps.add(show_id)
    return gaps


def _group_last_watched(
    rows: list[tuple[int, int, int, datetime | None]],
    by_recent: bool = False,
) -> tuple[dict[int, tuple[int, int]], dict[int, datetime]]:
    """Reduce next-up candidate rows (ordered by show, season desc, episode desc)
    to each show's furthest-watched (season, episode) and its most recent
    watched_at. watched_at may be NULL (e.g. imported history with no date), so
    a show with no timestamped watch simply gets no last_watched_at entry.
    With by_recent, the position is the most recently watched episode instead
    (the furthest one among ties, or when nothing is timestamped)."""
    last_per_show: dict[int, tuple[int, int]] = {}
    last_watched_at: dict[int, datetime] = {}
    for show_id, season, episode, watched_at in rows:
        if season is None or episode is None:
            # Faulty history entry with an unknown season/episode (e.g. a
            # pre-fix scrobble that lost season 0) - skip it rather than let
            # it corrupt this show's position or crash the fallback lookup
            # below, which assumes season/episode are always ints.
            continue
        if show_id not in last_per_show:
            last_per_show[show_id] = (season, episode)
        if watched_at and (show_id not in last_watched_at or watched_at > last_watched_at[show_id]):
            last_watched_at[show_id] = watched_at
            if by_recent:
                last_per_show[show_id] = (season, episode)
    return last_per_show, last_watched_at


def _attach_show_last_watched(items: list[dict], last_watched_at: dict[int, datetime]) -> None:
    """Set each next-up item's last_watched_at to its show's most recent watch
    (or, mid-rewatch, the rewatch's own progress/start time) - the value the
    sort above already uses. Lets a client interleave this feed with
    /continue-watching (whose items already carry a comparable top-level
    watched_at) into one activity-sorted row, the way Stremio/Nuvio-style
    addons do (#237)."""
    for item in items:
        show_last_watched_at = last_watched_at.get(item.get("show_id"))
        item["last_watched_at"] = show_last_watched_at.isoformat() if show_last_watched_at else None


def _last_watched_per_show_stmt(watch_filters: list, by_recent: bool = False):
    """One row per show, computed in the database: the show's position
    (season, episode) and its most recent watched_at (a window max over the
    show's qualifying events). Rows with an unknown season or episode are left
    out up front, the way _group_last_watched leaves them out.

    By default the position is the furthest watched episode. With by_recent it
    is the most recently watched one (the furthest among ties, or when nothing
    is timestamped, because NULL watched_at sorts last)."""
    ordering = [Media.show_id]
    if by_recent:
        ordering.append(WatchEvent.watched_at.desc().nulls_last())
    ordering += [desc(Media.season_number), desc(Media.episode_number)]
    return (
        select(
            Media.show_id,
            Media.season_number,
            Media.episode_number,
            func.max(WatchEvent.watched_at).over(partition_by=Media.show_id),
        )
        .join(WatchEvent, WatchEvent.media_id == Media.id)
        .where(*watch_filters, Media.season_number.isnot(None), Media.episode_number.isnot(None))
        .distinct(Media.show_id)
        .order_by(*ordering)
    )


def _next_episode_candidates_stmt(last_per_show: dict[int, tuple[int, int]]):
    """The immediately next episode of each show, as one statement.

    `last_per_show` maps a show id to its furthest watched (season, episode). The
    positions travel as three array parameters joined through unnest(), so the
    statement has the same shape however many shows there are (no per-show OR
    branch to build, cache and plan, and no bind parameter per show), and
    DISTINCT ON returns the one next row per show rather than every later
    episode. Media.id only settles a tie between two rows for the same episode.
    """
    show_ids = list(last_per_show)
    positions = (
        func.unnest(
            bindparam("pos_show", show_ids, type_=ARRAY(Integer)),
            bindparam("pos_season", [last_per_show[i][0] for i in show_ids], type_=ARRAY(Integer)),
            bindparam("pos_episode", [last_per_show[i][1] for i in show_ids], type_=ARRAY(Integer)),
        )
        .table_valued(column("show_id", Integer), column("season", Integer), column("episode", Integer))
        .render_derived(name="pos")
    )
    return (
        select(Media)
        .options(selectinload(Media.show))
        .join(
            positions,
            and_(
                Media.show_id == positions.c.show_id,
                tuple_(Media.season_number, Media.episode_number) > tuple_(positions.c.season, positions.c.episode),
            ),
        )
        .where(
            Media.media_type == MediaType.episode,
            # Exclude phantom placeholder rows (imported watch/rating history for
            # an episode number TMDB doesn't actually have, e.g. a provider
            # numbering mismatch) — they have no real metadata and would surface
            # a broken Next Up card that 404s when opened.
            # A TVDB-only episode carries its TVDB episode id instead of a
            # TMDB one, and is just as real.
            or_(Media.tmdb_id.isnot(None), Media.tvdb_id.isnot(None)),
        )
        .distinct(Media.show_id)
        .order_by(Media.show_id, Media.season_number, Media.episode_number, Media.id)
    )


def _has_confirmed_air_date(release_date: str | None, today: date) -> bool:
    """True only if release_date is set AND on or before today.

    Used for Next Up specifically (issue #111): the suggested "next" episode
    is often a placeholder TMDB has pre-created for a renewed show before an
    air date is announced. Unlike _has_aired's callers, there's no other
    confirmation this episode actually exists yet, so an unknown date must
    NOT be treated as "aired" here - that would suggest watching something
    that may not even be out."""
    return bool(release_date) and release_date <= today.isoformat()


class _NextUpEpisodeNotOnTmdb(Exception):
    """Internal signal to roll back a speculative next-up episode row when TMDB
    doesn't actually have it — not a real error, never raised past get_next_up."""


def _remaining_episode_stats(
    season_ep_counts: dict[int, int],
    watched_per_season: dict[int, int],
    avg_runtime: float | None,
) -> dict | None:
    """episodes_left / remaining_runtime for one show's Next Up card (#170).

    season_ep_counts is capped_season_episode_counts output (released episodes
    per season); watched counts are capped per season so provider numbering
    mismatches (more local watched rows than TMDB says a season has) can't push
    the remainder negative. Specials (season 0) are excluded, matching
    total_aired_episodes. The caller only asks about shows that have an aired
    unwatched episode, so the count is clamped to at least 1 even when stale
    TMDB season data hasn't caught up with the episode that just aired.
    """
    total_aired = sum(v for sn, v in season_ep_counts.items() if sn != 0)
    if not total_aired:
        return None
    watched_aired = sum(
        min(watched_per_season.get(sn, 0), cnt)
        for sn, cnt in season_ep_counts.items()
        if sn != 0
    )
    episodes_left = max(total_aired - watched_aired, 1)
    remaining_runtime = int(round(episodes_left * float(avg_runtime))) if avg_runtime else None
    return {"episodes_left": episodes_left, "remaining_runtime": remaining_runtime}


async def _next_up_remaining_stats(
    db: AsyncSession,
    user_id: int,
    next_up_media: list[Media],
    active_rewatch_by_show: dict[int, ShowRewatch],
) -> dict[int, dict]:
    """Batched per-show remaining-episode estimates for the Next Up items (#170).

    Watched counts follow the show detail page's definition (any WatchEvent for
    the episode, or RewatchProgress on the active rewatch) so the numbers agree
    with the watch percentages shown there. Runtime is estimated from the
    average effective runtime of the show's local episode rows, falling back to
    TMDB's episode_run_time; None when neither is known.
    """
    shows_by_id = {m.show_id: m.show for m in next_up_media if m.show_id and m.show}
    if not shows_by_id:
        return {}

    # Grouped by show_id up front so the per-show lookup below is a single dict
    # access instead of a full-dict filter repeated once per show.
    watched_per_by_show: dict[int, dict[int, int]] = {}
    non_rewatch_ids = [sid for sid in shows_by_id if sid not in active_rewatch_by_show]
    if non_rewatch_ids:
        watch_a = aliased(WatchEvent)
        rows = await db.execute(
            select(
                Media.show_id,
                Media.season_number,
                func.count(func.distinct(
                    case((watch_a.id.isnot(None), Media.episode_number), else_=None)
                )),
            )
            .outerjoin(watch_a, and_(watch_a.media_id == Media.id, watch_a.user_id == user_id))
            .where(
                Media.show_id.in_(non_rewatch_ids),
                Media.media_type == MediaType.episode,
                Media.season_number.isnot(None),
                Media.episode_number.isnot(None),
            )
            .group_by(Media.show_id, Media.season_number)
        )
        for sid, sn, cnt in rows.all():
            watched_per_by_show.setdefault(sid, {})[sn] = cnt

    rewatch_show_ids = [sid for sid in shows_by_id if sid in active_rewatch_by_show]
    if rewatch_show_ids:
        rewatch_ids = [active_rewatch_by_show[sid].id for sid in rewatch_show_ids]
        rows = await db.execute(
            select(Media.show_id, Media.season_number, func.count(func.distinct(Media.episode_number)))
            .select_from(RewatchProgress)
            .join(Media, Media.id == RewatchProgress.media_id)
            .where(
                RewatchProgress.rewatch_id.in_(rewatch_ids),
                Media.show_id.in_(rewatch_show_ids),
                Media.season_number.isnot(None),
                Media.episode_number.isnot(None),
            )
            .group_by(Media.show_id, Media.season_number)
        )
        for sid, sn, cnt in rows.all():
            watched_per_by_show.setdefault(sid, {})[sn] = cnt

    # Average effective runtime per show — same coalesce as profile.py's watch
    # time stats: episodes often only carry runtime in tmdb_data['runtime'].
    avg_rows = await db.execute(
        select(Media.show_id, func.avg(effective_runtime_expression()))
        .where(
            Media.show_id.in_(list(shows_by_id)),
            Media.media_type == MediaType.episode,
        )
        .group_by(Media.show_id)
    )
    avg_by_show = {sid: float(avg) for sid, avg in avg_rows.all() if avg is not None}

    # Shows still airing whose cached metadata has no last_episode_to_air can't
    # be capped to aired episodes, so the count would include episodes that
    # haven't aired yet (#296). Fetch it live for exactly those shows: Next Up
    # is a short list, and finished shows never need it.
    needs_last_ep = [
        sid for sid, show in shows_by_id.items()
        if show.tmdb_id
        and not (show.tmdb_data or {}).get("last_episode_to_air")
        and (show.status or "") not in FINAL_STATUSES
    ]
    last_ep_by_show: dict[int, dict] = {}
    if needs_last_ep:
        tmdb_key = await get_user_tmdb_key(db, user_id)
        if check_tmdb_key(tmdb_key):
            # Next Up's full-page view (unlike the home widget) has no limit,
            # so needs_last_ep can be every still-airing show a user follows -
            # cap fan-out concurrency instead of firing one request per show
            # at once (same pattern as routers/calendar.py's FETCH_CONCURRENCY).
            sem = asyncio.Semaphore(8)

            async def _fetch_show_light(sid: int) -> tuple[int, dict | None]:
                async with sem:
                    try:
                        return sid, await tmdb.get_show_light(shows_by_id[sid].tmdb_id, api_key=tmdb_key)
                    except Exception:
                        return sid, None

            # Cap the whole fan-out: this only refines capped-season counts, so
            # if TMDB is slow/down we render Next Up from stored metadata rather
            # than block the home page. tmdb._get's breaker makes calls after the
            # first failure instant regardless.
            try:
                fetched_last_ep = await asyncio.wait_for(
                    asyncio.gather(*[_fetch_show_light(sid) for sid in needs_last_ep]),
                    timeout=6.0,
                )
            except (asyncio.TimeoutError, tmdb.TMDBUnavailable):
                fetched_last_ep = []
            for sid, data in fetched_last_ep:
                if data:
                    last_ep_by_show[sid] = data

    stats: dict[int, dict] = {}
    for sid, show in shows_by_id.items():
        season_counts = capped_season_episode_counts(show, last_ep_by_show.get(sid))
        avg_runtime = avg_by_show.get(sid)
        if not avg_runtime:
            run_times = (show.tmdb_data or {}).get("episode_run_time") or []
            avg_runtime = run_times[0] if run_times else None
        per_season = watched_per_by_show.get(sid, {})
        show_stats = _remaining_episode_stats(season_counts, per_season, avg_runtime)
        if show_stats:
            stats[sid] = show_stats
    return stats


_NEXT_UP_DATE_RECHECK_DAYS = 7


async def _refresh_next_episode_air_dates(
    db: AsyncSession, user_id: int, episodes: list[Media], today: date, timeout: float = 8.0,
) -> None:
    """Re-check the air date TMDB holds for next-up episodes whose stored date
    can no longer be trusted.

    Two cases, both caused by the Media row being written once and never
    revisited while TMDB keeps editing the schedule:
      - stored with no air date (a renewed show's placeholder, hidden by Next
        Up since #111): when TMDB later dates it, the row stays undated, so the
        episode never reaches Next Up even though the calendar (which reads
        TMDB live) already lists it (#365);
      - stored with a date that has since passed or is about to, which TMDB
        then moved later: Next Up keeps offering an episode that has not aired
        (#424).
    Only undated episodes and ones dated within the last few days are asked
    about - an episode that aired weeks ago does not move - so this costs one
    cached TMDB request per such episode. TMDB trouble is non-fatal: the stored
    value is kept."""
    cutoff = (today - timedelta(days=_NEXT_UP_DATE_RECHECK_DAYS)).isoformat()
    candidates = [
        m for m in episodes
        if (not m.release_date or cutoff <= m.release_date <= today.isoformat())
        and m.show is not None and m.show.tmdb_id
        and m.season_number is not None and m.episode_number is not None
        and not _is_tvdb_canonical(m.show)
    ]
    if not candidates:
        return
    api_key = await get_user_tmdb_key(db, user_id)
    if not check_tmdb_key(api_key):
        return
    sem = asyncio.Semaphore(10)

    async def _fetch(media: Media) -> dict | None:
        async with sem:
            try:
                return await tmdb.get_episode(
                    media.show.tmdb_id, media.season_number, media.episode_number, api_key=api_key,
                )
            except Exception:
                return None

    try:
        results = await asyncio.wait_for(asyncio.gather(*(_fetch(m) for m in candidates)), timeout=timeout)
    except (asyncio.TimeoutError, tmdb.TMDBUnavailable):
        return
    changed = False
    for media, data in zip(candidates, results):
        if data is None:
            continue
        air_date = data.get("air_date") or None
        if air_date == (media.release_date or None):
            continue
        media.release_date = air_date
        if air_date:
            media.tmdb_id = media.tmdb_id or data.get("id")
            if not media.title:
                media.title = data.get("name") or media.title
            if not media.overview:
                media.overview = data.get("overview")
            if not media.poster_path:
                media.poster_path = tmdb.poster_url(data.get("still_path"), size="w500")
        changed = True
    if changed:
        await db.commit()


async def _drop_ghost_tvdb_candidates(
    db: AsyncSession,
    user_id: int,
    candidates: list[Media],
    last_per_show: dict[int, tuple[int, int]],
) -> list[Media]:
    """#581: drop an uncollected TVDB-sourced next-episode candidate on a
    TMDB-canonical show when the user is on TMDB aired order and their last
    watched episode there is TMDB-numbered - it is a leftover ghost (TVDB
    split an episode TMDB doesn't have), so the TMDB next-episode fallback
    decides instead. Collected rows, TVDB-canonical shows, `tvdb:*` orders and
    users whose last watched episode is itself TVDB-sourced (#426) keep it."""
    suspects = [m for m in candidates if is_unmapped_tvdb_episode(m)]
    if not suspects:
        return candidates
    show_ids = {m.show_id for m in suspects}
    shows = {
        s.id: s for s in (await db.execute(select(Show).where(Show.id.in_(show_ids)))).scalars().all()
    }
    tmdb_shows = {sid: s for sid, s in shows.items() if not _is_tvdb_canonical(s)}
    if not tmdb_shows:
        return candidates

    orders = await get_episode_orders_for_series(
        db, user_id, [s.tmdb_id for s in tmdb_shows.values()]
    )
    ghost_media_ids: set[int] = set()
    for m in suspects:
        show = tmdb_shows.get(m.show_id)
        if show is None:
            continue
        row = orders.get(show.tmdb_id)
        if not is_aired_order(row.episode_order if row else None):
            continue
        ghost_media_ids.add(m.id)
    if not ghost_media_ids:
        return candidates

    collected = {
        r[0] for r in (await db.execute(
            select(Collection.media_id).where(
                Collection.user_id == user_id, Collection.media_id.in_(ghost_media_ids)
            )
        )).all()
    }
    drop: set[int] = set()
    last_tmdb_by_show: dict[int, bool] = {}
    for ghost in suspects:
        if ghost.id not in ghost_media_ids or ghost.id in collected:
            continue
        show_id = ghost.show_id
        if show_id not in last_tmdb_by_show:
            season, episode = last_per_show[show_id]
            last_tmdb_by_show[show_id] = (await db.scalar(
                select(Media.id)
                .join(WatchEvent, WatchEvent.media_id == Media.id)
                .where(
                    WatchEvent.user_id == user_id,
                    Media.show_id == show_id,
                    Media.season_number == season,
                    Media.episode_number == episode,
                    Media.tmdb_id.isnot(None),
                )
                .limit(1)
            )) is not None
        # An active rewatch's position has no watch-event row of its own
        # to inspect, so it only counts when a TMDB-sourced event matches.
        if last_tmdb_by_show[show_id]:
            drop.add(ghost.id)
    return [m for m in candidates if m.id not in drop]


async def get_next_up(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
    limit: int | None = None,
    include_hidden: bool = Query(False),
):
    """Next unwatched episode for each show the user is actively watching."""
    settings_result = await db.execute(select(UserSettings).where(UserSettings.user_id == current_user.id))
    settings = settings_result.scalar_one_or_none()
    dropped_show_ids = set(settings.dropped_shows or []) if settings else set()
    by_recent = bool(settings and settings.next_up_by_recent_watch)

    # Shows the user is mid-rewatch on read their Next Up position from that
    # rewatch's progress instead of full history - excluded from the Step 1
    # history query below and handled separately in Step 1b, so a show
    # already fully watched (the common rewatch case) still surfaces here.
    active_rewatches_result = await db.execute(
        select(ShowRewatch).where(ShowRewatch.user_id == current_user.id)
    )
    active_rewatches = active_rewatches_result.scalars().all()
    active_rewatch_show_ids = {r.show_id for r in active_rewatches}
    active_rewatch_by_show = {r.show_id: r for r in active_rewatches}

    # Step 1: Find the last watched / significantly-viewed episode per show,
    # and the most recent watch timestamp per show for final sorting.
    watch_filters = [
        WatchEvent.user_id == current_user.id,
        Media.media_type == MediaType.episode,
        Media.show_id.isnot(None),
        or_(WatchEvent.completed == True, WatchEvent.progress_percent >= 0.5),
    ]
    if active_rewatch_show_ids:
        watch_filters.append(Media.show_id.notin_(active_rewatch_show_ids))
    result = await db.execute(_last_watched_per_show_stmt(watch_filters, by_recent))
    last_per_show: dict[int, tuple[int, int]] = {}
    last_watched_at: dict[int, datetime] = {}
    for show_id, season, episode, latest in result.all():
        last_per_show[show_id] = (season, episode)
        if latest:
            last_watched_at[show_id] = latest

    # Step 1b: Rewatching shows - candidate position comes from that rewatch's
    # progress (furthest re-watched episode so far), defaulting to "before
    # S1E1" so a freshly-started rewatch with no progress yet still surfaces
    # the first episode instead of being skipped like a never-watched show.
    if active_rewatch_show_ids:
        progress_result = await db.execute(
            select(ShowRewatch.show_id, Media.season_number, Media.episode_number, WatchEvent.watched_at)
            .select_from(RewatchProgress)
            .join(ShowRewatch, ShowRewatch.id == RewatchProgress.rewatch_id)
            .join(Media, Media.id == RewatchProgress.media_id)
            .join(WatchEvent, WatchEvent.id == RewatchProgress.watch_event_id)
            .where(ShowRewatch.user_id == current_user.id)
            .order_by(ShowRewatch.show_id, desc(Media.season_number), desc(Media.episode_number))
        )
        progress_last_per_show, progress_last_watched_at = _group_last_watched(progress_result.all())
        for show_id in active_rewatch_show_ids:
            last_per_show[show_id] = progress_last_per_show.get(show_id, (1, 0))
            last_watched_at[show_id] = progress_last_watched_at.get(
                show_id, active_rewatch_by_show[show_id].started_at
            )

    if not last_per_show:
        return {"next_up": []}

    # Step 2: the immediately next episode per show, picked in the database.
    candidates_result = await db.execute(_next_episode_candidates_stmt(last_per_show))
    candidates = candidates_result.scalars().all()
    candidates = await _drop_ghost_tvdb_candidates(
        db, current_user.id, candidates, last_per_show
    )

    # Take only the immediately next episode per show
    next_per_show: dict[int, Media] = {}
    for media in candidates:
        if media.show_id not in next_per_show:
            next_per_show[media.show_id] = media

    # Fallback for shows with no local row for the next episode yet — e.g. Kodi,
    # which has no library sync, only ever creates a Media row for an episode
    # once it's actually played. Compute the next episode from the show's TMDB
    # season metadata and create/enrich it on demand instead of requiring it to
    # already exist locally.
    #
    # Dropped shows are excluded from this fallback specifically (not from
    # last_per_show/next_per_show above) - the point of dropping is to stop
    # paying attention to a show, so it shouldn't cost a live TMDB fetch on
    # every Next Up load just to compute a candidate nobody will see by
    # default (#117 follow-up). A dropped show that already has a locally
    # synced next-episode row still surfaces fine under "Show hidden" below;
    # only the on-demand computation is skipped for it.
    missing_show_ids = set(last_per_show) - set(next_per_show) - dropped_show_ids
    # Shows whose stored next row skips unwatched episodes are handled by the
    # same on-demand creation below; if that fails the stored row stays.
    missing_show_ids |= _next_up_gap_show_ids(next_per_show, last_per_show, dropped_show_ids)
    if missing_show_ids:
        api_key = await get_user_tmdb_key(db, current_user.id)
        if check_tmdb_key(api_key):
            shows_result = await db.execute(select(Show).where(Show.id.in_(missing_show_ids)))
            shows_by_id = {s.id: s for s in shows_result.scalars().all()}

            # A show with no locally-synced next episode is commonly just a
            # fully-watched one, so a user with many completed shows can have
            # hundreds of these on every cold Next Up load - fetched live
            # per-request, that fan-out was the entire multi-minute cold-load
            # cost (#294, #307, #332). Only shows whose stored metadata says
            # something new could exist since it was last written are fetched
            # (see _next_up_needs_live_fetch); everything else is answered
            # from the tmdb_data snapshot, which main.py's daily metadata
            # sweep keeps at most ~a day old - so unlike #287, trusting it
            # here can't hide a newly-aired episode for good.
            fetch_today = date.today()
            fetch_now = datetime.now(timezone.utc)
            live_fetch_ids = [
                sid for sid in missing_show_ids
                if _next_up_needs_live_fetch(shows_by_id.get(sid), fetch_today, fetch_now)
            ]

            fetched_by_show: dict[int, dict] = {}
            if live_fetch_ids:
                _fetch_sem = asyncio.Semaphore(10)

                async def _fetch_show(show_id: int) -> tuple[int, dict | None]:
                    async with _fetch_sem:
                        try:
                            return show_id, await tmdb.get_show(shows_by_id[show_id].tmdb_id, api_key=api_key)
                        except Exception:
                            return show_id, None

                # Cap the whole fan-out: if TMDB is slow/down, render Next Up
                # from the stored snapshots rather than block the home page
                # (the per-show except above falls back the same way).
                try:
                    fetch_results = await asyncio.wait_for(
                        asyncio.gather(*[_fetch_show(sid) for sid in live_fetch_ids]),
                        timeout=8.0,
                    )
                except (asyncio.TimeoutError, tmdb.TMDBUnavailable):
                    fetch_results = []
                fetched_by_show = {sid: data for sid, data in fetch_results if data}

            from routers.shows import apply_show_metadata

            for show_id in missing_show_ids:
                show = shows_by_id.get(show_id)
                if not show or not show.tmdb_id or _is_tvdb_canonical(show):
                    continue
                fresh_show_data = fetched_by_show.get(show_id)
                if fresh_show_data is not None:
                    # Persist the fresh payload (incl. next_episode_to_air and
                    # refreshed_at) so this show stops needing a live fetch on
                    # the next load - committed together with the speculative
                    # episode rows below. Safe to write: TVDB-sourced
                    # snapshots are never in live_fetch_ids (#335).
                    apply_show_metadata(show, fresh_show_data)
                    seasons = fresh_show_data.get("seasons", [])
                else:
                    seasons = (show.tmdb_data or {}).get("seasons", [])
                season, episode = last_per_show[show_id]
                next_ep = _compute_next_episode(seasons, season, episode)
                if next_ep is None:
                    continue
                next_season_num, next_episode_num = next_ep

                media = Media(
                    media_type=MediaType.episode,
                    title="",  # title is NOT NULL; enrich_media below fills in the
                    # real one — it now runs after the flush, not before, so this
                    # placeholder is needed for that first INSERT to succeed.
                    show_id=show.id,
                    season_number=next_season_num,
                    episode_number=next_episode_num,
                )
                # Flush inside a savepoint before enriching, not after — gives the
                # row a real id for enrich_media's own failure logging, without
                # permanently persisting a phantom episode if the TMDB lookup
                # below turns out to fail (e.g. unreleased episode, or a
                # provider numbering mismatch): the savepoint rolls the insert
                # back on that path instead of ever committing it.
                #
                # The episode's real tmdb_id isn't known until enrich_media
                # resolves it, so it can't go through create_media_safely up
                # front — flushed explicitly here instead, inside the same
                # savepoint, so a conflict with a concurrently-created row for
                # this exact episode is caught right here instead of surfacing
                # at the batched db.commit() below and crashing the endpoint.
                try:
                    async with db.begin_nested():
                        db.add(media)
                        await db.flush()
                        from routers.webhooks import _resolve_tvdb_fallback

                        tvdb_id, tvdb_api_key, tvdb_lang = await _resolve_tvdb_fallback(db, show, current_user.id)
                        await enrich_media(
                            media, api_key=api_key, series_tmdb_id=show.tmdb_id,
                            tvdb_id=tvdb_id, tvdb_api_key=tvdb_api_key, tvdb_lang=tvdb_lang,
                        )
                        if not media.tmdb_id:
                            raise _NextUpEpisodeNotOnTmdb()
                        resolved_tmdb_id = media.tmdb_id
                        await db.flush()
                except _NextUpEpisodeNotOnTmdb:
                    continue
                except IntegrityError:
                    existing_result = await db.execute(
                        select(Media)
                        .where(Media.tmdb_id == resolved_tmdb_id, Media.media_type == MediaType.episode)
                        .order_by(Media.id)
                    )
                    media = existing_result.scalars().first()
                    if not media:
                        continue
                media.show = show
                next_per_show[show_id] = media
            await db.commit()

        # TVDB-canonical shows (no TMDB counterpart, or explicitly TVDB-numbered)
        # get the same on-demand next-episode lookup from TheTVDB, using the
        # season layout stored on the show. Needs only a TVDB key, so it runs
        # whether or not the user has a TMDB one.
        tvdb_show_result = await db.execute(
            select(Show).where(Show.id.in_(missing_show_ids), Show.tvdb_id.isnot(None))
        )
        tvdb_shows = [s for s in tvdb_show_result.scalars().all() if _is_tvdb_canonical(s)]
        if tvdb_shows:
            from routers.shows import get_user_tvdb_key

            tvdb_api_key = await get_user_tvdb_key(db, current_user.id)
            if tvdb_api_key:
                tvdb_lang = tvdb_client.tvdb_language(await get_user_metadata_language(db, current_user.id))
                for show in tvdb_shows:
                    season, episode = last_per_show[show.id]
                    next_ep = _compute_next_episode((show.tmdb_data or {}).get("seasons", []), season, episode)
                    if next_ep is None:
                        continue
                    try:
                        raw_eps = await tvdb_client.get_series_episodes(
                            show.tvdb_id, next_ep[0], tvdb_api_key, language=tvdb_lang
                        )
                    except Exception:
                        continue
                    tvdb_ep = next(
                        (tvdb_client.format_episode(e) for e in raw_eps if e.get("number") == next_ep[1]),
                        None,
                    )
                    if not tvdb_ep:
                        continue
                    media = Media(
                        media_type=MediaType.episode,
                        show_id=show.id,
                        season_number=next_ep[0],
                        episode_number=next_ep[1],
                    )
                    await enrich_episode_from_tvdb(media, tvdb_ep)
                    try:
                        async with db.begin_nested():
                            db.add(media)
                            await db.flush()
                    except IntegrityError:
                        existing_result = await db.execute(
                            select(Media)
                            .where(Media.tvdb_id == media.tvdb_id, Media.media_type == MediaType.episode)
                            .order_by(Media.id)
                        )
                        media = existing_result.scalars().first()
                        if not media:
                            continue
                    media.show = show
                    next_per_show[show.id] = media
                await db.commit()

    if not next_per_show:
        return {"next_up": []}

    # Remove episodes the user has already (re)watched. For a rewatching show
    # this must check that rewatch's own progress, not full history - the
    # candidate episode is very likely already in history from before the
    # rewatch started, which shouldn't hide it again.
    non_rewatch_ids = [m.id for m in next_per_show.values() if m.show_id not in active_rewatch_show_ids]
    rewatch_ids = [m.id for m in next_per_show.values() if m.show_id in active_rewatch_show_ids]

    completed_ids: set[int] = set()
    if non_rewatch_ids:
        completed_result = await db.execute(
            select(WatchEvent.media_id)
            .where(
                WatchEvent.user_id == current_user.id,
                WatchEvent.completed == True,
                WatchEvent.media_id.in_(non_rewatch_ids),
            )
        )
        completed_ids = {row[0] for row in completed_result.all()}
    if rewatch_ids:
        rewatch_completed_result = await db.execute(
            select(RewatchProgress.media_id)
            .join(ShowRewatch, ShowRewatch.id == RewatchProgress.rewatch_id)
            .where(
                ShowRewatch.user_id == current_user.id,
                RewatchProgress.media_id.in_(rewatch_ids),
            )
        )
        completed_ids |= {row[0] for row in rewatch_completed_result.all()}

    hidden_set = set(settings.next_up_hidden_shows or []) if settings else set()

    today = date.today()
    await _refresh_next_episode_air_dates(
        db, current_user.id, [m for m in next_per_show.values() if m.id not in completed_ids], today,
    )
    next_up = [
        m for m in next_per_show.values()
        if (by_recent or m.id not in completed_ids)
        and (include_hidden or (m.show_id not in hidden_set and m.show_id not in dropped_show_ids))
        # Don't surface an episode that hasn't aired yet — the immediately-next
        # episode for the show, not a later one, so we simply show nothing for
        # this show until it airs rather than skipping ahead. An episode with
        # no air date at all (a renewal placeholder TMDB hasn't dated yet) is
        # treated the same as "not aired" here, not "assume it's fine" (#111).
        and _has_confirmed_air_date(m.release_date, today)
    ]
    next_up.sort(key=lambda m: last_watched_at.get(m.show_id) or datetime.min, reverse=True)
    if limit is not None:
        next_up = next_up[:limit]

    remaining_stats = await _next_up_remaining_stats(
        db, current_user.id, next_up, active_rewatch_by_show
    )

    items = [_format_media_item(m) for m in next_up]
    for item in items:
        item["next_up_hidden"] = item.get("show_id") in hidden_set
        item["dropped"] = item.get("show_id") in dropped_show_ids
        show_stats = remaining_stats.get(item.get("show_id"))
        if show_stats:
            item["episodes_left"] = show_stats["episodes_left"]
            item["remaining_runtime"] = show_stats["remaining_runtime"]
    if items:
        await enrich_with_state(db, current_user.id, items)
        # After enrichment, which stamps every episode item with that
        # episode's own last_watched_at (null for an unwatched next-up one).
        _attach_show_last_watched(items, last_watched_at)
        lang = await get_user_metadata_language(db, current_user.id)
        if lang:
            media_ids = [i["id"] for i in items if i.get("id")]
            translations = await get_media_translations(db, media_ids, lang)
            # An episode nobody has opened yet (library-synced, or created on
            # demand above) has no stored translation, so the card would stay
            # in the language the row was first enriched in. Fetch the missing
            # ones from TMDB now instead of waiting for a detail-page visit (#450).
            missing_ids = {i for i in media_ids if i not in translations}
            if missing_ids:
                translations.update(
                    await _fetch_missing_episode_translations(
                        db, [m for m in next_up if m.id in missing_ids], lang,
                        await get_user_tmdb_key(db, current_user.id),
                    )
                )
            apply_media_translations(items, translations)

            # The featured/hero card (and every row here) displays show_title
            # - the show's own name, not this episode's - so MediaTranslation
            # alone never reaches it; that lives on the Show row's own
            # ShowTranslation instead, same split lists.py already accounts
            # for (#221). Without this, Next Up kept showing the untranslated
            # show name even once its episodes were correctly translated (#404).
            show_ids = {i["show_id"] for i in items if i.get("show_id")}
            if show_ids:
                show_translations = await get_show_translations(db, list(show_ids), lang)
                for item in items:
                    t = show_translations.get(item.get("show_id"))
                    if t and t.get("title") and item.get("show_title"):
                        item["show_title"] = t["title"]

    return {"next_up": items}


async def _fetch_missing_episode_translations(
    db: AsyncSession, episodes: list[Media], lang: str, api_key: str | None
) -> dict[int, dict]:
    """Fetch and store TMDB translations for episodes that have none yet.
    Best-effort: bounded in time and concurrency; on failure the card keeps
    its stored language."""
    if not check_tmdb_key(api_key):
        return {}
    targets = [
        m for m in episodes
        if m.show and m.show.tmdb_id and m.season_number is not None
        and m.episode_number is not None and not _is_tvdb_canonical(m.show)
    ]
    if not targets:
        return {}
    sem = asyncio.Semaphore(5)

    async def _one(m: Media):
        async with sem:
            try:
                return m, await tmdb.get_episode(
                    m.show.tmdb_id, m.season_number, m.episode_number,
                    api_key=api_key, language=lang,
                )
            except Exception:
                return m, None

    try:
        results = await asyncio.wait_for(asyncio.gather(*[_one(m) for m in targets]), timeout=6.0)
    except asyncio.TimeoutError:
        return {}
    out: dict[int, dict] = {}
    for m, data in results:
        if not data:
            continue
        title = data.get("name") or m.title
        overview = data.get("overview")
        still = data.get("still_path")
        await upsert_media_translation(db, m.id, lang, title, overview, None, still)
        out[m.id] = {"title": title, "overview": overview, "tagline": None, "poster_path": still}
    if out:
        await db.commit()
    return out


from core import tmdb
from core.enrichment import enrich_media, enrich_episode_from_tvdb, is_unmapped_tvdb_episode
from datetime import datetime
from pydantic import BaseModel
from sqlalchemy.orm.attributes import flag_modified


class NextUpHideRequest(BaseModel):
    show_id: int


@router.post("/next-up/hide")
async def hide_next_up_show(
    body: NextUpHideRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    settings_result = await db.execute(select(UserSettings).where(UserSettings.user_id == current_user.id))
    settings = settings_result.scalar_one_or_none()
    if not settings:
        raise HTTPException(status_code=404, detail="Settings not found")
    hidden = list(settings.next_up_hidden_shows or [])
    if body.show_id not in hidden:
        hidden.append(body.show_id)
        settings.next_up_hidden_shows = hidden
        flag_modified(settings, "next_up_hidden_shows")
        await db.commit()
    return {"status": "ok"}


@router.delete("/next-up/hide")
async def unhide_next_up_show(
    show_id: int = Query(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user_or_api_key),
):
    settings_result = await db.execute(select(UserSettings).where(UserSettings.user_id == current_user.id))
    settings = settings_result.scalar_one_or_none()
    if settings:
        hidden = list(settings.next_up_hidden_shows or [])
        if show_id in hidden:
            hidden.remove(show_id)
            settings.next_up_hidden_shows = hidden
            flag_modified(settings, "next_up_hidden_shows")
            await db.commit()
    return {"status": "ok"}


# Concurrency for the "Refresh from TMDB" fan-out. TMDB's rate limit is ~50
# req/s; 10 in flight with typical latency stays comfortably under it.
_NEXT_UP_REFRESH_CONCURRENCY = 10
# Commit every N completed shows so a mid-refresh disconnect (big library, slow
# TMDB) still persists most of the work instead of throwing all of it away.
_NEXT_UP_REFRESH_COMMIT_EVERY = 20


_ENDED_SHOW_STATUSES = {"ended", "canceled", "cancelled"}


_PROGRESS_SORTS = (
    "recent", "watch_asc", "watch_desc",
    "collection_asc", "collection_desc", "remaining", "title",
)


def _is_tvdb_canonical(show: Show) -> bool:
    """A show whose season/episode numbers are TheTVDB's own (no TMDB
    counterpart, or explicitly TVDB-canonical) - TMDB must never be asked
    about it, even when a tmdb_id link exists."""
    return show.canonical_source == "tvdb" or not show.tmdb_id


# Marking a whole show watched can take minutes (hundreds of episodes, plus
# the push to every connected service), far past a reverse proxy's timeout, so
# the UI runs it as a background job and polls. In-memory on purpose: a job is
# only ever waited on by the page that started it.
_show_watch_jobs: dict[str, dict] = {}
_show_watch_tasks: set[asyncio.Task] = set()
_JOB_TTL = timedelta(hours=1)


# ---------------------------------------------------------------------------
# Manual scrobble session endpoints
# ---------------------------------------------------------------------------


