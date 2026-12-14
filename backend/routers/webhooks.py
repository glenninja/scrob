import json
import re
from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, delete
from sqlalchemy.exc import IntegrityError, InvalidRequestError
from sqlalchemy.orm.exc import StaleDataError

from db import get_db
from models.media import Media
from models.show import Show
from models.collection import Collection, CollectionFile
from models.events import WatchEvent
from models.users import User, UserSettings
from models.global_settings import GlobalSettings
from models.connections import MediaServerConnection
from core.scrobble_threshold import scrobble_threshold_for
from models.scrobble_connection import ScrobbleConnection
from models.base import MediaType, CollectionSource
from models.playback_session import PlaybackSession
from models.playback_progress import PlaybackProgress
from models.library_selections import JellyfinLibrarySelection
from core.enrichment import create_media_safely, enrich_media, enrich_media_safely
from core.identity import coerce_id, link_show_ids, show_tvdb_id_is_free
from core.episode_order import (
    ensure_episode_order_mapping_for_season,
    get_mapping_by_tvdb_position,
    reconcile_divergent_episode_media,
)
from core.rewatch import record_rewatch_progress, get_active_rewatch
from core.watch_dedup import DEFAULT_DEDUP_WINDOW_MINUTES, dedup_window_from_settings, find_duplicate_watch_event
from models.rewatch import RewatchProgress
from core import tmdb
from core import tvdb as tvdb_client
from core.jellyfin import extract_quality
from core.translations import get_user_metadata_language
from core.timeutil import utcnow

router = APIRouter()


# Simkl finalises a /scrobble/stop as watched at >= this progress (see
# core/simkl.py). A stop at or above it is a real completed watch, so it must
# still reach Simkl even if the live scrobble call fails.
_SIMKL_WATCHED_PROGRESS = 80.0


async def _get_tmdb_key(db: AsyncSession, settings: UserSettings | None) -> str | None:
    if settings and settings.tmdb_api_key:
        return settings.tmdb_api_key
    gs_result = await db.execute(select(GlobalSettings).where(GlobalSettings.id == 1))
    gs = gs_result.scalar_one_or_none()
    return gs.tmdb_api_key if gs else None


async def _get_oldest_connection(db: AsyncSession, user_id: int, conn_type: str) -> MediaServerConnection | None:
    result = await db.execute(
        select(MediaServerConnection).where(
            MediaServerConnection.user_id == user_id,
            MediaServerConnection.type == conn_type,
        ).order_by(MediaServerConnection.id.asc()).limit(1)
    )
    return result.scalar_one_or_none()


async def _get_connection_by_id(db: AsyncSession, user_id: int, connection_id: int) -> MediaServerConnection | None:
    result = await db.execute(
        select(MediaServerConnection).where(
            MediaServerConnection.id == connection_id,
            MediaServerConnection.user_id == user_id,
        )
    )
    return result.scalar_one_or_none()


async def _get_scrobble_connection_by_id(db: AsyncSession, user_id: int, connection_id: int) -> ScrobbleConnection | None:
    result = await db.execute(
        select(ScrobbleConnection).where(
            ScrobbleConnection.id == connection_id,
            ScrobbleConnection.user_id == user_id,
        )
    )
    return result.scalar_one_or_none()


async def _duplicated_by_full_connection(db: AsyncSession, source: str, user_id: int, raw_session_id: str) -> bool:
    """True when a full <source> media-server connection already has an
    active PlaybackSession for this exact server-assigned session id (#312).

    A scrobble-only connection has no server URL/token of its own, so it
    can't identify "the same physical server" the way exclude_connection_id
    does elsewhere (#190) - but `raw_session_id` comes straight from the
    server's own webhook payload (Jellyfin's session_id / Plex's
    session_key), not something Scrob generates, so an identical value
    arriving via both a full connection's webhook and a scrobble-only
    connection's webhook is the server itself reporting the same playback
    twice, e.g. a user with a full connection to one Jellyfin server and a
    scrobble-only connection accidentally also pointed at that same server.
    Two connections to two different servers never collide here, since each
    server mints its own session ids independently.

    Used to skip the *outbound* scrobble dispatch only - local session
    tracking and watch-event writes are left as they already were (the
    latter already has its own 5-minute completed-watch dedup guard, see
    _write_watch_event).
    """
    full_key = f"{source}:{user_id}:{raw_session_id}"
    result = await db.execute(select(PlaybackSession.id).where(PlaybackSession.session_key == full_key))
    return result.scalar_one_or_none() is not None


async def _find_or_create_show(db: AsyncSession, series_tmdb_id: int, api_key: str = None) -> Show:
    result = await db.execute(select(Show).where(Show.tmdb_id == series_tmdb_id))
    show = result.scalar_one_or_none()
    if show:
        # Backfill the TVDB cross-reference TMDB already told us about, so a
        # TMDB-matched show also carries its tvdb_id (dual identity, step 1).
        ext_tvdb = coerce_id(((show.tmdb_data or {}).get("external_ids") or {}).get("tvdb_id"))
        if ext_tvdb and not show.tvdb_id:
            if await link_show_ids(db, show, tvdb_id=ext_tvdb):
                await db.flush()
        return show
    if not show:
        show_data = await tmdb.get_show(series_tmdb_id, api_key=api_key)
        ext_tvdb = coerce_id((show_data.get("external_ids") or {}).get("tvdb_id"))
        if ext_tvdb and not await show_tvdb_id_is_free(db, ext_tvdb):
            ext_tvdb = None
        show = Show(
            tmdb_id=series_tmdb_id,
            tvdb_id=ext_tvdb,
            title=show_data.get("name", ""),
            original_title=show_data.get("original_name"),
            overview=show_data.get("overview"),
            poster_path=tmdb.poster_url(show_data.get("poster_path")),
            backdrop_path=tmdb.poster_url(show_data.get("backdrop_path"), size="w1280"),
            tmdb_rating=show_data.get("vote_average"),
            status=show_data.get("status"),
            tagline=show_data.get("tagline"),
            first_air_date=show_data.get("first_air_date"),
            last_air_date=show_data.get("last_air_date"),
            tmdb_data={
                "genres": [g["name"] for g in show_data.get("genres", [])],
                "external_ids": show_data.get("external_ids", {}),
                "seasons": [
                    {
                        "season_number": s["season_number"],
                        "poster_path": tmdb.poster_url(s.get("poster_path")),
                        "episode_count": s["episode_count"],
                        "name": s["name"],
                    }
                    for s in show_data.get("seasons", [])
                ],
                "networks": [
                    {
                        "id": n.get("id"),
                        "name": n.get("name"),
                        "logo_path": n.get("logo_path"),
                        "origin_country": n.get("origin_country"),
                    }
                    for n in show_data.get("networks", [])
                ],
            },
        )
        # Two webhooks for the same brand-new show can land together - e.g. one
        # media server feeding two Scrob accounts delivers the same event to
        # both (#446). The SELECT above isn't atomic, so both decide the show is
        # missing and both insert; the loser hits shows.tmdb_id's unique index.
        # add()+flush() sit inside a savepoint so that failure rolls back only
        # this INSERT, then the winner's row is returned, instead of leaving the
        # session in a failed state that turns the whole request into a 500 and
        # drops the event for that user.
        try:
            async with db.begin_nested():
                db.add(show)
                await db.flush()
        except IntegrityError:
            winner = (await db.execute(select(Show).where(Show.tmdb_id == series_tmdb_id))).scalar_one_or_none()
            if winner is None:
                raise
            return winner
    return show


# ── Shared helpers ─────────────────────────────────────────────────────────────

# Best-effort guard against a webhook delivery being processed twice in quick
# succession — media servers (and any relay/proxy in front of them) retry
# deliveries that don't get a fast 2xx, and nothing upstream de-duplicates
# those retries for us. This only catches immediate repeats within the same
# process; it's not a substitute for a persistent idempotency key, but it's
# low-risk and stops a retried `media.stop`/`media.scrobble` from re-firing
# the outbound Trakt/Simkl/MDBList scrobble calls.
_recent_webhook_deliveries: dict[str, datetime] = {}
_WEBHOOK_DEDUP_WINDOW = timedelta(seconds=15)


# Jellyfin/Emby's UserDataSaved webhook fires for *any* played-state change,
# including ones Scrob itself just caused by pushing a "mark watched" call to
# the server (see #247/#251) - unlike a genuine fresh play, that echo has no
# recent local WatchEvent to catch it against (routers/sync.py's full/partial
# push covers a user's whole history, most of it imported long ago), so
# without this it lands as a brand new WatchEvent stamped at push time. Set
# right before each outbound mark-watched call; consumed (popped) by the one
# echo expected back, so a genuine later rewatch isn't silently swallowed too.
# A small per-key queue rather than a single timestamp - a user pushing the
# same item to two Jellyfin/Emby connections at once expects two echoes back,
# not one real write plus one silently-swallowed second echo.
_recently_pushed_watched: dict[tuple[int, int], list[datetime]] = {}
_PUSHED_WATCHED_TTL = timedelta(minutes=10)


def mark_pushed_watched(user_id: int, media_id: int) -> None:
    if len(_recently_pushed_watched) > 5000:
        cutoff = utcnow() - _PUSHED_WATCHED_TTL
        for key, queue in list(_recently_pushed_watched.items()):
            if all(pushed_at < cutoff for pushed_at in queue):
                del _recently_pushed_watched[key]
    _recently_pushed_watched.setdefault((user_id, media_id), []).append(utcnow())


def _consume_recently_pushed_watched(user_id: int, media_id: int) -> Optional[datetime]:
    key = (user_id, media_id)
    queue = _recently_pushed_watched.get(key)
    if not queue:
        return None
    pushed_at = queue.pop(0)
    if not queue:
        del _recently_pushed_watched[key]
    if (utcnow() - pushed_at) < _PUSHED_WATCHED_TTL:
        return pushed_at
    return None


async def _get_or_open_session(
    db: AsyncSession,
    session_key: str,
    source: str,
    user_id: int,
    media_id: int,
) -> PlaybackSession:
    """Tolerates a concurrent open of the same session_key racing with this
    one - two webhook events for a session that doesn't exist yet (Jellyfin/
    Emby's PlaybackStart and its first PlaybackProgress, sent back to back)
    can both SELECT nothing and both try to INSERT. Same recovery as
    create_media_safely: add()+flush() inside a savepoint, then on
    IntegrityError re-select and return the row the winner created, so the
    loser applies its own state/progress update on top instead of 500ing
    (#392)."""
    result = await db.execute(
        select(PlaybackSession).where(PlaybackSession.session_key == session_key)
    )
    session = result.scalar_one_or_none()
    if session:
        return session
    session = PlaybackSession(
        session_key=session_key,
        source=source,
        user_id=user_id,
        media_id=media_id,
        progress_percent=0.0,
        progress_seconds=0,
        started_at=utcnow(),
        updated_at=utcnow(),
    )
    try:
        # add() happens *inside* the savepoint, not before it - see
        # create_media_safely's comment on why that ordering matters.
        async with db.begin_nested():
            db.add(session)
            await db.flush()
    except IntegrityError:
        result = await db.execute(
            select(PlaybackSession).where(PlaybackSession.session_key == session_key)
        )
        existing = result.scalar_one_or_none()
        if not existing:
            raise
        return existing
    return session


async def _close_session(db: AsyncSession, session_key: str) -> Optional[PlaybackSession]:
    result = await db.execute(
        select(PlaybackSession).where(PlaybackSession.session_key == session_key)
    )
    session = result.scalar_one_or_none()
    if session:
        await db.delete(session)
    return session


async def _commit_playback_session_update(db: AsyncSession, *keep) -> bool:
    """Commits a pending PlaybackSession update, tolerating a concurrent
    PlaybackStop having already deleted that same row. Jellyfin/Emby send no
    dedup protection on webhook deliveries (unlike Plex), so an
    overlapping/duplicate progress tick can race a stop event for the same
    session_key and try to UPDATE a row that's already gone - SQLAlchemy
    surfaces that as a StaleDataError (0 rows matched) instead of a silent
    no-op, which otherwise crashes the whole request with a 500. Returns
    False (after rolling back) if that happened, True on a normal commit.

    A rollback expires every ORM object in the session, and the callers go
    on to read `settings`/`media` in the scrobble forwarders - a lazy-load
    outside a greenlet, i.e. MissingGreenlet (#410). Pass those objects as
    `keep` and they are reloaded here, while we can still await."""
    try:
        await db.commit()
        return True
    except StaleDataError:
        await db.rollback()
        for obj in keep:
            if obj is None:
                continue
            try:
                await db.refresh(obj)
            except InvalidRequestError:
                pass  # row is gone too; nothing to reload
        return False


def _episode_for_progress(
    media_list: list["Media"], progress_percent: float, progress_seconds: int
) -> tuple["Media", float, int]:
    """Picks which episode of a multi-episode file (see #138) to treat as
    'currently playing', dividing the combined file's runtime evenly across
    its N episodes - e.g. episode 1 for the first third, episode 2 for the
    next third, episode 3 for the rest. Returns that episode plus its
    progress re-normalized to that episode's own segment (0..1, seconds) so
    the now-playing bar shows a coherent 0->100% per episode instead of
    jumping straight to ~33%/66% then resetting when the episode changes."""
    n = len(media_list)
    pct = progress_percent or 0.0
    idx = min(n - 1, max(0, int(pct * n)))
    segment_pct = max(0.0, min(1.0, pct * n - idx))
    segment_seconds = int(segment_pct * (progress_seconds / pct) / n) if pct > 0 else 0
    return media_list[idx], segment_pct, segment_seconds


async def _update_playback_progress(
    db: AsyncSession,
    user_id: int,
    media_id: int,
    progress_percent: float,
    progress_seconds: int,
) -> None:
    """Updates persistent in-progress state (Continue Watching)."""
    # Below 5% isn't worth tracking; at the threshold the caller records a watch.
    if progress_percent < 0.05:
        # If we already have progress and it's now outside the range, delete it
        await db.execute(
            delete(PlaybackProgress).where(
                PlaybackProgress.user_id == user_id,
                PlaybackProgress.media_id == media_id
            )
        )
        return

    result = await db.execute(
        select(PlaybackProgress).where(
            PlaybackProgress.user_id == user_id,
            PlaybackProgress.media_id == media_id
        )
    )
    progress = result.scalar_one_or_none()
    if progress:
        progress.progress_percent = progress_percent
        progress.progress_seconds = progress_seconds
        progress.updated_at = utcnow()
    else:
        db.add(PlaybackProgress(
            user_id=user_id,
            media_id=media_id,
            progress_percent=progress_percent,
            progress_seconds=progress_seconds,
            updated_at=utcnow(),
        ))


async def _write_watch_event(
    db: AsyncSession,
    user_id: int,
    media_id: int,
    progress_percent: float,
    progress_seconds: int,
    completed: bool,
    window_minutes: int = DEFAULT_DEDUP_WINDOW_MINUTES,
    source: str | None = None,
) -> bool:
    """Returns False only when this call was consumed as a push-watched echo
    (see the _recently_pushed_watched comment above) - True in every other
    case, including the "already have a recent one" duplicate branch below
    and the plain progress-update branch, since both are real, non-echo
    events. A caller looping over multiple media in one webhook (a
    multi-episode file) uses this to also skip forwarding an echoed row on as
    a scrobble "stop" - an echo is not a play, nothing should leave the
    building for it (#369)."""
    if completed:
        # Echo of a mark-watched call Scrob itself just pushed to this server
        # (see the _recently_pushed_watched comment above) - not a real play.
        pushed_at = _consume_recently_pushed_watched(user_id, media_id)
        if pushed_at is not None:
            delete_conds = [
                PlaybackProgress.user_id == user_id,
                PlaybackProgress.media_id == media_id,
            ]
            if isinstance(pushed_at, datetime):
                delete_conds.append(PlaybackProgress.updated_at <= pushed_at)
            await db.execute(delete(PlaybackProgress).where(*delete_conds))
            await db.flush()
            return False

        # A single completed viewing is often reported by more than one webhook
        # event for the same session (e.g. Plex sends both `media.scrobble` at
        # ~90% and `media.stop` when the session actually closes) — without this
        # guard each one adds its own WatchEvent row. Also catches the same play
        # arriving again from a different source within the user's configured
        # window (#390), since find_duplicate_watch_event doesn't care which
        # source either row came from.
        now = utcnow()
        duplicate_event = await find_duplicate_watch_event(db, user_id, media_id, now, window_minutes)
        if duplicate_event is not None:
            completed_at = getattr(duplicate_event, "watched_at", None) or getattr(duplicate_event, "created_at", None)
            delete_conds = [
                PlaybackProgress.user_id == user_id,
                PlaybackProgress.media_id == media_id,
            ]
            if completed_at is not None:
                delete_conds.append(PlaybackProgress.updated_at <= completed_at)
            await db.execute(delete(PlaybackProgress).where(*delete_conds))
            await db.flush()
            return True
        event = WatchEvent(
            user_id=user_id,
            media_id=media_id,
            watched_at=now,
            progress_seconds=progress_seconds,
            progress_percent=1.0,
            completed=True,
            play_count=1,
            # watched_at is this server's receipt time, not the media server's own
            # record of the play — provisional until an authoritative sync (e.g.
            # Plex's history backfill) confirms/corrects it. See GitHub #135.
            provisional=True,
            source=source,
        )
        db.add(event)
        # Remove any in-progress marker since it's now done
        await db.execute(
            delete(PlaybackProgress).where(
                PlaybackProgress.user_id == user_id,
                PlaybackProgress.media_id == media_id
            )
        )
        await db.flush()
        await record_rewatch_progress(db, user_id, media_id, event.id)
        return True
    else:
        # Just update in-progress state, don't add to WatchEvent (History)
        await _update_playback_progress(db, user_id, media_id, progress_percent, progress_seconds)
        return True


async def _write_completed_events_and_filter_echoes(
    db: AsyncSession, user_id: int, media_list: list["Media"], progress_seconds: int,
    window_minutes: int = DEFAULT_DEDUP_WINDOW_MINUTES,
    source: str | None = None,
) -> list["Media"]:
    """Writes a completed WatchEvent for each item in media_list (a Jellyfin/
    Emby "mark played" webhook can carry more than one for a multi-episode
    file), returning only the ones that weren't push-watched echoes - see
    _write_watch_event's docstring. Every mark-played/TogglePlayed handler
    below scrobbles "stop" onward for whatever this returns, not for
    media_list itself, so an echoed row - not a real play - never reaches
    Trakt/MDBList/Simkl/Bingebase either (#369)."""
    return [
        m for m in media_list
        if await _write_watch_event(db, user_id, m.id, 1.0, progress_seconds, True, window_minutes, source=source)
    ]


async def _handle_unwatch_toggle(db: AsyncSession, user_id: int, media: Media) -> bool:
    """Server-reported "mark unwatched" for one item - Jellyfin's webhook
    plugin reports this via UserDataSaved/TogglePlayed, Emby's via its own
    MarkUnplayed event (see the handling for each below). While a rewatch is
    active for the media's show, this only undoes
    that episode's progress on the current cycle - real watch history is left
    untouched either way. Without an active rewatch, it removes all watch
    history for the item, matching this connection's normal bidirectional
    watched-status sync.

    Returns whether any row was actually deleted - callers use this to skip
    re-pushing the "unwatched" state out when this was a no-op (already
    unwatched). Without it, two two-way-sync connections can ping-pong: A's
    webhook pushes unwatched to B (excluding A), B's own webhook fires back
    reporting the same already-applied unwatch, and - since that inbound
    connection is B, not A - a naive re-push would go back out to A too,
    forever (see #190).
    """
    active_rewatch = None
    if media.media_type == MediaType.episode and media.show_id:
        active_rewatch = await get_active_rewatch(db, user_id, media.show_id)
    if active_rewatch:
        result = await db.execute(
            delete(RewatchProgress).where(
                RewatchProgress.rewatch_id == active_rewatch.id,
                RewatchProgress.media_id == media.id,
            )
        )
    else:
        result = await db.execute(
            delete(WatchEvent).where(
                WatchEvent.user_id == user_id,
                WatchEvent.media_id == media.id,
            )
        )
    return bool(result.rowcount)


# ── Jellyfin ───────────────────────────────────────────────────────────────────

def parse_jellyfin_payload(payload: dict) -> dict | None:
    # Emby doesn't send NotificationType at all - its webhooks report the event
    # under "Event" (dotted, lowercase names like "playback.stop"), which the
    # handlers below already know how to match - it just wasn't being read (#160).
    notification_type = (
        payload.get("NotificationType")
        or payload.get("notificationType")
        or payload.get("Event")
        or payload.get("event", "")
    )

    # ── Nested format (raw Jellyfin API / custom HTTP destination) ────────────
    item = payload.get("Item") or payload.get("item") or {}
    session = payload.get("Session") or payload.get("session") or {}
    if item and item.get("Type") in ("Movie", "Episode"):
        play_state = session.get("PlayState", {})
        # Emby resets Session.PlayState to the next (auto-playing) episode
        # before firing the "playback.stop" event for the one that just
        # finished, so PositionTicks/RunTimeTicks there can already read 0 -
        # PlaybackInfo carries this event's own, authoritative position and
        # completion state instead (see #206).
        playback_info = payload.get("PlaybackInfo") or {}
        position_ticks = play_state.get("PositionTicks") or playback_info.get("PositionTicks", 0)
        runtime_ticks = item.get("RunTimeTicks", 0)

        media_sources = item.get("MediaSources", [])
        if media_sources:
            streams = media_sources[0].get("MediaStreams", [])
            quality = extract_quality(streams)
            quality["file_path"] = media_sources[0].get("Path")
        else:
            quality = {}

        return {
            "notification_type": notification_type,
            "jellyfin_id": item.get("Id"),
            "title": item.get("Name"),
            "year": item.get("ProductionYear"),
            # Nested episode payloads carry SeriesProviderIds (resolved above),
            # so the title+year fallback in _resolve_show_for_episode is rarely
            # reached - and item.ProductionYear here is the episode's year, not
            # the series', so it's not a safe disambiguator (#373).
            "series_year": None,
            "media_type": "movie" if item.get("Type") == "Movie" else "episode",
            "tmdb_id": item.get("ProviderIds", {}).get("Tmdb"),
            "series_tmdb_id": item.get("SeriesProviderIds", {}).get("Tmdb"),
            # Emby's native webhook notifications use this nested shape and don't
            # reliably populate SeriesProviderIds the way Jellyfin's "send all
            # properties" plugin does - without a series_name fallback here,
            # find_or_create_media_jellyfin can never resolve show linkage for
            # an Emby episode, leaving Now Playing showing the episode title
            # with no poster instead of the series (see #192).
            "series_name": item.get("SeriesName"),
            "season_number": item.get("ParentIndexNumber"),
            "episode_number": item.get("IndexNumber"),
            # Jellyfin/Emby can mux several episodes into one file and fire a single
            # webhook event for it (see #138) - IndexNumberEnd marks the span.
            "episode_number_end": item.get("IndexNumberEnd"),
            "progress_percent": round(position_ticks / runtime_ticks, 4) if runtime_ticks else 0.0,
            "progress_seconds": int(position_ticks / 10_000_000) if position_ticks else 0,
            "runtime_ticks": runtime_ticks or None,
            "is_paused": bool(play_state.get("IsPaused", False)),
            "session_id": session.get("Id") or session.get("PlaySessionId"),
            "username": session.get("UserName") or payload.get("NotificationUsername", ""),
            "server_user_id": session.get("UserId") or payload.get("UserId"),
            "quality": quality,
            # Authoritative "finished the item" signal for a stop event - trusted
            # over the computed position ratio above, which the auto-play race
            # above can zero out even though playback genuinely completed (#206).
            "played_to_completion": bool(playback_info.get("PlayedToCompletion")),
        }

    # ── Flat format (Jellyfin Webhook plugin — Generic Destination) ───────────
    item_type = payload.get("ItemType", "")
    if item_type not in ("Movie", "Episode"):
        return None

    tmdb_id = (
        payload.get("Provider_tmdb")
        or payload.get("Provider_Tmdb")
        or payload.get("Provider_tmdbid")
    )
    position_ticks = payload.get("PlaybackPositionTicks") or payload.get("PositionTicks") or 0
    runtime_ticks = payload.get("RunTimeTicks") or 0

    # SeasonNumber/EpisodeNumber are absent from the payload for movies;
    # 0 is a valid season number (specials), so don't coerce it away.
    season_num = payload.get("SeasonNumber")
    episode_num = payload.get("EpisodeNumber")

    return {
        "notification_type": notification_type,
        "jellyfin_id": payload.get("ItemId"),
        "title": payload.get("Name"),
        "year": payload.get("Year") or payload.get("ProductionYear"),
        # For an episode, the Webhook plugin's flat format sets Year to the
        # *series'* production year - the disambiguator when two shows share a
        # title and neither the episode nor the payload carries a series TMDB
        # id (#373). Movies don't need it (matched by their own tmdb_id).
        "series_year": payload.get("Year") if item_type == "Episode" else None,
        "media_type": "movie" if item_type == "Movie" else "episode",
        "tmdb_id": str(tmdb_id) if tmdb_id else None,
        "series_tmdb_id": None,  # not exposed in flat format; resolved in find_or_create
        "series_name": payload.get("SeriesName"),  # used to look up show when series_tmdb_id is absent
        "season_number": season_num,
        "episode_number": episode_num,
        # "Send all properties" (the setup this repo documents, since custom
        # templates produce invalid JSON - see README) includes this alongside
        # EpisodeNumber for a multi-episode file (see #138 follow-up).
        "episode_number_end": payload.get("EpisodeNumberEnd"),
        "progress_percent": round(position_ticks / runtime_ticks, 4) if runtime_ticks else 0.0,
        "progress_seconds": int(position_ticks / 10_000_000) if position_ticks else 0,
        "runtime_ticks": runtime_ticks or None,
        "is_paused": bool(payload.get("IsPaused", False)),
        "session_id": payload.get("PlaySessionId") or payload.get("DeviceId"),
        "username": payload.get("UserName") or payload.get("NotificationUsername", ""),
        "server_user_id": payload.get("UserId"),
        "quality": {},
        # Only present on UserDataSaved events (manual watched/unwatched toggle,
        # rating change, favorite, etc. all raise this same notification type).
        "save_reason": payload.get("SaveReason"),
        "played": payload.get("Played"),
        # Same authoritative completion signal as the nested format's
        # PlaybackInfo.PlayedToCompletion (#206) - the flat plugin template
        # exposes it as its own top-level property.
        "played_to_completion": bool(payload.get("PlayedToCompletion")),
    }


async def _resolve_tvdb_fallback(
    db: AsyncSession, show: Show | None, user_id: int | None
) -> tuple[int | None, str | None, str | None]:
    """(tvdb_id, tvdb_api_key, tvdb_lang) for enrich_media's TVDB fallback -
    only worth a DB round-trip when the show actually has a TVDB match to
    fall back to (#162, #186).

    Used from webhook processing, which - same as enrich_media itself - must
    never fail the whole request over an enrichment nicety: a lookup failure
    here just means no TVDB fallback is attempted, same as if this feature
    didn't exist, not a crashed webhook.
    """
    if not (user_id and show and show.tvdb_id):
        return None, None, None
    try:
        from routers.shows import get_user_tvdb_key

        tvdb_api_key = await get_user_tvdb_key(db, user_id)
        if not tvdb_api_key:
            return show.tvdb_id, None, None
        tvdb_lang = tvdb_client.tvdb_language(await get_user_metadata_language(db, user_id))
        return show.tvdb_id, tvdb_api_key, tvdb_lang
    except Exception:
        return None, None, None


async def _resolve_tvdb_episode_to_tmdb_position(
    db: AsyncSession, show: Show, season_number: int, episode_number: int,
    tmdb_api_key: str | None, tvdb_api_key: str | None,
) -> tuple[int, int] | None:
    """(tmdb_season_number, tmdb_episode_number) for a TVDB-native (season,
    episode) position reported by a Jellyfin/Emby webhook (#162).

    Jellyfin's own SeasonNumber/EpisodeNumber are whatever its metadata
    provider assigns (TheTVDB, for most anime libraries), not necessarily
    TMDB's numbering - for a show where the two disagree, matching/creating
    a Media row directly off these raw numbers produces a second, divergent
    row for an episode that already has a canonical TMDB-numbered one (from
    Trakt import, or any other TMDB-native tracking path).

    Checks the existing mapping first (the common case, a cheap indexed
    lookup); only falls back to computing it on demand (one extra TMDB+TVDB
    season fetch, cached in EpisodeOrderMapping from then on) the first time
    this show/season combination is seen. Returns None - the caller falls
    through to the existing raw-number behavior unchanged - if there's no
    TVDB id, no TVDB key configured, or the position genuinely doesn't exist
    on TMDB's side (real TVDB-only content, #101).

    Never raises - same contract as _resolve_tvdb_fallback: an enrichment/
    identity nicety failing must not fail the webhook.
    """
    if not (show.tvdb_id and tmdb_api_key and tvdb_api_key):
        return None
    try:
        mapping = await get_mapping_by_tvdb_position(db, show.tmdb_id, season_number, episode_number)
        if mapping:
            return mapping.tmdb_season_number, mapping.tmdb_episode_number

        new_mappings = await ensure_episode_order_mapping_for_season(
            db, show, season_number, tmdb_api_key, tvdb_api_key
        )
        if not new_mappings:
            return None

        # A show's next scrobble after this resolves the mapping is exactly
        # when a previously-mistracked episode (recorded under the old raw-
        # number behavior, before this show's mapping was ever computed) can
        # finally be detected and merged - not just future episodes going
        # forward from here.
        try:
            await reconcile_divergent_episode_media(db, show, season_number=season_number)
        except Exception:
            import logging
            logging.getLogger(__name__).exception(
                "Reconciliation failed for show=%s season=%s", show.id, season_number
            )

        match = next(
            (m for m in new_mappings if m.tvdb_season_number == season_number and m.tvdb_episode_number == episode_number),
            None,
        )
        return (match.tmdb_season_number, match.tmdb_episode_number) if match else None
    except Exception:
        import logging
        logging.getLogger(__name__).exception(
            "TVDB episode position resolution failed for show=%s season=%s episode=%s",
            show.id, season_number, episode_number,
        )
        return None


def _parse_year(value) -> int | None:
    """A four-digit year from an int, a bare "2016", or a "2016-05-13" date."""
    if value is None:
        return None
    text = str(value)[:4]
    return int(text) if text.isdigit() and len(text) == 4 else None


def _pick_show_by_year(shows: list[Show], year: int | None) -> Show | None:
    """From same-title candidates, the one whose first_air_date year is within
    a year of `year`. Falls back to the first candidate when there's nothing
    to match on or nothing lines up - a guess is still better than None, and
    it's what the code did before the year check existed (#373)."""
    shows = list(shows)
    if not shows or len(shows) == 1 or year is None:
        return shows[0] if shows else None
    for show in shows:
        show_year = _parse_year(show.first_air_date)
        if show_year is not None and abs(show_year - year) <= 1:
            return show
    return shows[0]


async def _resolve_show_for_episode(
    data: dict, db: AsyncSession, api_key: str = None
) -> tuple[Show | None, int | None]:
    """(show, series_tmdb_id) for a parsed Jellyfin/Emby webhook payload.
    Falls back to a series_name lookup (local Show table, then TMDB search)
    when the payload carries no series_tmdb_id - the flat plugin format never
    has one, and Emby's nested webhooks omit it too (#192). When two shows
    share a title, the payload's series_year picks between them (#373)."""
    show = None
    series_tmdb_id = int(data["series_tmdb_id"]) if data.get("series_tmdb_id") else None

    if data["media_type"] == "episode" and not series_tmdb_id and data.get("series_name"):
        # Flat format: no series_tmdb_id — try local Show table first, then TMDB search
        series_year = _parse_year(data.get("series_year"))
        local_result = await db.execute(
            select(Show).where(Show.title.ilike(data["series_name"]))
        )
        local_show = _pick_show_by_year(local_result.scalars().all(), series_year)
        if local_show:
            series_tmdb_id = local_show.tmdb_id
        else:
            try:
                res = None
                if series_year:
                    res = await tmdb.search_shows(data["series_name"], year=series_year, api_key=api_key)
                if not res or not res.get("results"):
                    res = await tmdb.search_shows(data["series_name"], api_key=api_key)
                if res.get("results"):
                    series_tmdb_id = res["results"][0]["id"]
            except Exception:
                pass

    if data["media_type"] == "episode" and series_tmdb_id:
        try:
            show = await _find_or_create_show(db, series_tmdb_id, api_key)
        except Exception:
            pass

    return show, series_tmdb_id


async def find_or_create_media_jellyfin(
    data: dict, db: AsyncSession, api_key: str = None, user_id: int | None = None
) -> Media | None:
    # 1. Match by source item ID via CollectionFile (fastest path post-sync).
    # This function is shared by both Jellyfin and Emby webhooks (they're the
    # same REST API) - matching only CollectionSource.jellyfin meant every
    # Emby-sourced item always missed this fast path and fell through to the
    # slower show/tmdb_id resolution below, even for episodes already synced
    # and correctly linked (contributing to #192).
    # A multi-episode file (see #138) has several CollectionFiles sharing this
    # source_id, one per episode - disambiguate by episode_number whenever the
    # caller knows which one it wants (find_or_create_media_jellyfin_multi sets
    # it per sub-call), so this doesn't just grab an arbitrary sibling episode.
    if data["jellyfin_id"]:
        query = (
            select(Media)
            .join(Collection, Collection.media_id == Media.id)
            .join(CollectionFile, CollectionFile.collection_id == Collection.id)
            .where(CollectionFile.source.in_((CollectionSource.jellyfin, CollectionSource.emby)))
            .where(CollectionFile.source_id == data["jellyfin_id"])
        )
        if data["media_type"] == "episode" and data.get("episode_number") is not None:
            query = query.where(Media.episode_number == data["episode_number"])
        result = await db.execute(query)
        media = result.scalars().first()
        if media:
            # This row may predate the series_name/CollectionSource.emby fixes
            # above (or the show lookup simply failed at creation time) and
            # still be missing show linkage - without this, Now Playing keeps
            # showing the bare episode title forever for that item even after
            # upgrading, since this fast path would otherwise return it as-is
            # on every future webhook too (#192 follow-up).
            if media.media_type == MediaType.episode and media.show_id is None:
                show, series_tmdb_id = await _resolve_show_for_episode(data, db, api_key)
                if show:
                    media.show_id = show.id
                    tvdb_id, tvdb_api_key, tvdb_lang = await _resolve_tvdb_fallback(db, show, user_id)
                    await enrich_media(
                        media, api_key=api_key, series_tmdb_id=series_tmdb_id,
                        tvdb_id=tvdb_id, tvdb_api_key=tvdb_api_key, tvdb_lang=tvdb_lang,
                    )
            return media

    # Resolve show for episode dedup and enrichment
    show, series_tmdb_id = await _resolve_show_for_episode(data, db, api_key)

    # 2. Match by TMDB ID (handles rapid webhook events before first sync, or items
    #    already added via another source / manually — prevents duplicate media rows)
    if data["tmdb_id"]:
        result = await db.execute(
            select(Media).where(
                Media.tmdb_id == int(data["tmdb_id"]),
                Media.media_type == MediaType(data["media_type"]),
            )
        )
        media = result.scalars().first()
        if media:
            if media.media_type == MediaType.episode and media.show_id is None and show:
                media.show_id = show.id
                tvdb_id, tvdb_api_key, tvdb_lang = await _resolve_tvdb_fallback(db, show, user_id)
                await enrich_media(
                    media, api_key=api_key, series_tmdb_id=series_tmdb_id,
                    tvdb_id=tvdb_id, tvdb_api_key=tvdb_api_key, tvdb_lang=tvdb_lang,
                )
            return media

    # 2b. Movie matching by title + year if TMDB ID is missing
    if data["media_type"] == "movie" and not data["tmdb_id"]:
        # Try local match first to avoid redundant TMDB search
        local_q = select(Media).where(
            Media.media_type == MediaType.movie,
            Media.title.ilike(data["title"]),
        )
        if data.get("year"):
            local_q = local_q.where(Media.release_date.like(f"{data['year']}%"))
        
        media = (await db.execute(local_q)).scalars().first()
        if media:
            return media
            
        # Try TMDB search to find the real ID
        try:
            search_res = await tmdb.search_movies(data["title"], year=data.get("year"), api_key=api_key)
            if search_res.get("results"):
                tmdb_movie = search_res["results"][0]
                data["tmdb_id"] = str(tmdb_movie["id"])
                # Check again with the new TMDB ID
                result = await db.execute(
                    select(Media).where(
                        Media.tmdb_id == tmdb_movie["id"],
                        Media.media_type == MediaType.movie,
                    )
                )
                media = result.scalars().first()
                if media:
                    return media
        except Exception:
            pass

    # 2c. Translate a TVDB-native (season, episode) position to the canonical
    #     TMDB one before the raw-number match below (#162) - Jellyfin's own
    #     SeasonNumber/EpisodeNumber follow whatever metadata provider it's
    #     using (TheTVDB, for most anime libraries), which can diverge
    #     entirely from TMDB's structure for the same show. Matching/creating
    #     directly off the raw numbers would produce a second Media row for
    #     an episode that already has a canonical TMDB-numbered one from
    #     Trakt import or any other TMDB-native tracking path.
    if show and data["media_type"] == "episode" and data["season_number"] is not None and data["episode_number"] is not None:
        _, tvdb_api_key, _ = await _resolve_tvdb_fallback(db, show, user_id)
        canonical_position = await _resolve_tvdb_episode_to_tmdb_position(
            db, show, data["season_number"], data["episode_number"], api_key, tvdb_api_key,
        )
        if canonical_position:
            data["season_number"], data["episode_number"] = canonical_position

    # 3. Match by (show_id, season_number, episode_number) — catches sync-created rows
    #    when the Jellyfin item's TMDB ID is missing or doesn't match
    if show and data["season_number"] is not None and data["episode_number"] is not None:
        result = await db.execute(
            select(Media).where(
                Media.media_type == MediaType.episode,
                Media.show_id == show.id,
                Media.season_number == data["season_number"],
                Media.episode_number == data["episode_number"],
            )
        )
        media = result.scalars().first()
        if media:
            return media

    # Don't create a row for an episode we can't identify at all — it can never
    # be enriched or matched back to a real episode, and would inflate collection counts.
    if data["media_type"] == "episode" and data["season_number"] is None and data["episode_number"] is None and not data["tmdb_id"]:
        print(f"  Skipping unidentifiable episode '{data['title']}' (no season/episode/tmdb_id)")
        return None

    media, _created = await create_media_safely(
        db,
        int(data["tmdb_id"]) if data["tmdb_id"] else None,
        MediaType(data["media_type"]),
        title=data["title"],
        season_number=data["season_number"],
        episode_number=data["episode_number"],
        show_id=show.id if show else None,
    )
    if show and series_tmdb_id:
        tvdb_id, tvdb_api_key, tvdb_lang = await _resolve_tvdb_fallback(db, show, user_id)
        media = await enrich_media_safely(
            db, media, api_key=api_key, series_tmdb_id=series_tmdb_id,
            tvdb_id=tvdb_id, tvdb_api_key=tvdb_api_key, tvdb_lang=tvdb_lang,
        )
    else:
        await enrich_media(media, api_key=api_key)
    return media


async def find_or_create_media_jellyfin_multi(
    data: dict, db: AsyncSession, api_key: str = None, user_id: int | None = None
) -> list[Media]:
    """Resolves every episode a Jellyfin/Emby webhook event covers - almost
    always just one, but a multi-episode file (IndexNumber..IndexNumberEnd,
    see #138) fires a single webhook event for the whole combined file.
    Expands into one find_or_create_media_jellyfin() call per episode number
    in the span so scrobbling/marking-watched applies to every episode, not
    just the first (the gap bittom reported in #138)."""
    start = data.get("episode_number")
    end = data.get("episode_number_end")
    if data["media_type"] != "episode" or start is None or end is None or end <= start:
        media = await find_or_create_media_jellyfin(data, db, api_key=api_key, user_id=user_id)
        return [media] if media else []

    results: list[Media] = []
    for ep in range(start, end + 1):
        media = await find_or_create_media_jellyfin(dict(data, episode_number=ep), db, api_key=api_key, user_id=user_id)
        if media:
            results.append(media)
    return results


def _normalize_server_user_id(value) -> str:
    return str(value or "").replace("-", "").strip().lower()


def _jellyfin_event_for_other_user(data: dict, conn) -> bool:
    """True when a Jellyfin/Emby webhook event was raised by a different server
    user than the one this connection is linked to. The webhook plugin posts
    every user's playback to one destination, so without this check a second
    household member's plays were attributed to this Scrob account (#405).
    Only enforced when both sides carry an id - a payload without a UserId
    (or a connection with none stored) keeps the old accept-everything
    behaviour."""
    event_user = _normalize_server_user_id(data.get("server_user_id"))
    conn_user = _normalize_server_user_id(getattr(conn, "server_user_id", None)) if conn else ""
    return bool(event_user and conn_user and event_user != conn_user)


_WEBHOOK_SOURCE_RE = re.compile(r"[a-z0-9_-]{1,16}")
_INVALID_SOURCE = {"status": "error", "reason": "source must be 1-16 lowercase letters, digits, '_' or '-'"}


def _webhook_source(payload, default: str) -> str | None:
    """The optional top-level "source" an API client names itself with (#504),
    validated like POST /history's (#492). None means the value is invalid."""
    source = payload.get("source", default) if isinstance(payload, dict) else default
    if not isinstance(source, str) or not _WEBHOOK_SOURCE_RE.fullmatch(source):
        return None
    return source


async def _handle_jellyfin_webhook(request: Request, db: AsyncSession, api_key: str, connection_id: int | None = None):
    user_result = await db.execute(select(User).where(User.api_key == api_key))
    user = user_result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=401, detail="Invalid API key")

    body = await request.body()
    if not body:
        return {"status": "ignored", "reason": "empty body"}

    try:
        payload = await request.json()
    except Exception:
        return {"status": "ignored", "reason": "invalid JSON"}

    # Same optional "source" as the Kodi webhook (#504): a client posting the
    # Jellyfin shape, such as the Silo plugin, can name itself. Session keys
    # stay "jellyfin:..." so the client's own sessions are found as before.
    source = _webhook_source(payload, "jellyfin")
    if source is None:
        return _INVALID_SOURCE

    data = parse_jellyfin_payload(payload)
    if not data:
        return {"status": "ignored"}

    notification_type = data["notification_type"]

    if connection_id is not None:
        conn = await _get_connection_by_id(db, user.id, connection_id)
    else:
        conn = await _get_oldest_connection(db, user.id, "jellyfin")

    if _jellyfin_event_for_other_user(data, conn):
        return {"status": "ignored", "reason": "event for a different server user than this connection"}

    settings_result = await db.execute(select(UserSettings).where(UserSettings.user_id == user.id))
    settings = settings_result.scalar_one_or_none()
    window_minutes = dedup_window_from_settings(settings)
    tmdb_key = await _get_tmdb_key(db, settings)

    # Almost always one episode; a combined multi-episode file (see #138)
    # resolves to several. "Now playing"/live progress scrobbles below stay
    # keyed on media (the first episode) — a single stream position doesn't
    # map onto per-sub-episode progress. Collection and completed-watch
    # events loop media_list so every episode in the file is covered.
    media_list = await find_or_create_media_jellyfin_multi(data, db, api_key=tmdb_key, user_id=user.id)
    session_key = f"jellyfin:{user.id}:{data['session_id']}"

    if not media_list:
        return {"status": "ignored", "reason": "episode could not be identified (no season/episode/tmdb_id)"}
    media = media_list[0]

    if notification_type in _RUNTIME_BACKFILL_EVENTS:
        await _backfill_jellyfin_runtimes(db, media_list, data, tmdb_key)

    # ItemAdded fires once, right when a title lands in the library — often
    # long before anyone plays it, so "add to collection" can't wait on a
    # playback event to piggy-back on (see #129: an added-but-unwatched item
    # never showed up in Scrob until it was played or a full sync ran).
    if notification_type in ("PlaybackStart", "PlaybackProgress", "PlaybackStop", "MarkPlayed", "ItemAdded", "playback.start", "playback.progress", "playback.stop", "item.markplayed"):
        if not conn or conn.sync_collection:
            allow_collection = True
            jellyfin_id = data.get("jellyfin_id")
            if jellyfin_id and conn:
                sel_result = await db.execute(
                    select(JellyfinLibrarySelection).where(JellyfinLibrarySelection.connection_id == conn.id)
                )
                selected_ids = {row.library_id for row in sel_result.scalars().all()}
                if selected_ids:
                    import core.jellyfin as jellyfin_client
                    # user_id is required here - Jellyfin's admin-only Items/{id}
                    # endpoint (no Users/ prefix) throws server-side for a
                    # non-admin token (see #179).
                    item_data = await jellyfin_client.get_item(conn.url, conn.token, jellyfin_id, user_id=conn.server_user_id)
                    library_id: str | None = None
                    if item_data:
                        if item_data.get("Type") == "Episode":
                            series_id = item_data.get("SeriesId")
                            if series_id:
                                series_data = await jellyfin_client.get_item(conn.url, conn.token, series_id, user_id=conn.server_user_id)
                                library_id = (series_data or {}).get("ParentId")
                        else:
                            library_id = item_data.get("ParentId")
                    allow_collection = library_id in selected_ids if library_id else True

            if allow_collection:
                created_file = False
                for m in media_list:
                    created_file |= await _ensure_collection_entry(
                        db, user.id, m.id, CollectionSource.jellyfin, data["jellyfin_id"], data.get("quality"),
                        connection_id=conn.id if conn else None,
                    )
                # Needed here specifically for ItemAdded: unlike the playback
                # notification types, nothing later in this request commits —
                # without this, the insert is silently rolled back when the
                # request's session closes (see #129 followup).
                await db.commit()

    # See #129 — the counterpart to ItemAdded above: a title removed from the
    # Jellyfin library should leave the user's collection too, rather than
    # only being cleaned up on the next full sync.
    elif notification_type == "ItemDeleted":
        if (not conn or conn.sync_collection) and data.get("jellyfin_id"):
            for m in media_list:
                await _remove_collection_entry(
                    db, user.id, m.id, CollectionSource.jellyfin, data["jellyfin_id"],
                )
            await db.commit()

    if notification_type in ("PlaybackStart", "playback.start"):
        if not conn or conn.sync_playback:
            # Multi-episode file: show whichever episode the file-wide progress
            # currently falls into (see #138 follow-up), not always the first.
            current_episode, _, _ = _episode_for_progress(media_list, data["progress_percent"], data["progress_seconds"])
            session = await _get_or_open_session(db, session_key, source, user.id, current_episode.id)
            session.media_id = current_episode.id
            session.state = "playing"
            await _commit_playback_session_update(db, settings, *media_list)

    elif notification_type in ("PlaybackProgress", "playback.progress"):
        if not conn or conn.sync_playback:
            current_episode, segment_pct, segment_seconds = _episode_for_progress(
                media_list, data["progress_percent"], data["progress_seconds"]
            )
            session = await _get_or_open_session(db, session_key, source, user.id, current_episode.id)
            session.media_id = current_episode.id
            session.state = "paused" if data["is_paused"] else "playing"
            session.progress_percent = segment_pct
            session.progress_seconds = segment_seconds
            session.updated_at = utcnow()
            await _commit_playback_session_update(db, settings, *media_list)

    elif notification_type in ("PlaybackStop", "playback.stop"):
        # sync_watched and sync_playback are independent toggles - watched status
        # must sync even when continue-watching tracking is off, and _close_session's
        # pending delete needs committing either way (was only ever reached when
        # sync_playback was on, leaving the closed session uncommitted otherwise).
        session = await _close_session(db, session_key)
        progress_percent = data["progress_percent"] or (session.progress_percent if session else 0.0)
        progress_seconds = data["progress_seconds"] or (session.progress_seconds if session else 0)
        if data.get("played_to_completion"):
            # Trust this over the computed ratio above - an Emby auto-play
            # transition can zero out position/runtime for the item that just
            # finished before this stop event is built, silently dropping a
            # genuine completion under the 5% floor below otherwise (#206).
            progress_percent = 1.0
        if (not conn or conn.sync_watched) and progress_percent > 0.05:
            for m in media_list:
                await _write_watch_event(db, user.id, m.id, progress_percent, progress_seconds, progress_percent >= scrobble_threshold_for(conn), window_minutes, source=source)
        await db.commit()

    elif notification_type in ("MarkPlayed", "item.markplayed"):
        # Same reasoning as PlaybackStop above: _close_session's pending delete
        # needs committing regardless of sync_watched, not only when it fires.
        await _close_session(db, session_key)
        # A row _write_watch_event reports back as an echo of Scrob's own
        # mark-watched push is not a real play - forwarding it as a scrobble
        # "stop" anyway used to write a spurious now-dated play to every
        # connected Trakt/MDBList/Simkl/Bingebase (#369).
        non_echo_media = media_list
        if not conn or conn.sync_watched:
            non_echo_media = await _write_completed_events_and_filter_echoes(
                db, user.id, media_list, data["progress_seconds"], window_minutes, source=source
            )
        await db.commit()

    elif notification_type == "UserDataSaved":
        # Jellyfin's official Webhook plugin has no dedicated "mark played"
        # event — manually toggling watched/unwatched (and rating changes,
        # favorites, imports, and every playback tick) all raise this same
        # UserDataSaved notification. SaveReason is the only way to tell a
        # manual watched-state toggle apart from the rest.
        if data.get("save_reason") == "TogglePlayed" and (not conn or conn.sync_watched):
            played = data.get("played")
            if played:
                await _close_session(db, session_key)
                # See the matching comment in the MarkPlayed branch above (#369).
                non_echo_media = await _write_completed_events_and_filter_echoes(
                    db, user.id, media_list, data["progress_seconds"], window_minutes, source=source
                )
                await db.commit()
            elif played is False:
                changed_ids = [
                    m.id for m in media_list
                    if await _handle_unwatch_toggle(db, user.id, m)
                ]
                await db.commit()

    return {"status": "ok", "event": notification_type, "title": data["title"]}


@router.post("/jellyfin")
async def jellyfin_webhook(
    request: Request,
    db: AsyncSession = Depends(get_db),
    api_key: str = Query(..., description="Scrob user API key"),
):
    return await _handle_jellyfin_webhook(request, db, api_key)


@router.post("/jellyfin/scrobble/{connection_id}")
async def jellyfin_scrobble_webhook(
    connection_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    api_key: str = Query(..., description="Scrob user API key"),
):
    return await _handle_jellyfin_scrobble_webhook(request, db, api_key, connection_id, source="jellyfin")


@router.post("/jellyfin/{connection_id}")
async def jellyfin_webhook_connection(
    connection_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    api_key: str = Query(..., description="Scrob user API key"),
):
    return await _handle_jellyfin_webhook(request, db, api_key, connection_id)


# ── Emby ───────────────────────────────────────────────────────────────────────


async def _handle_jellyfin_scrobble_webhook(
    request: Request, db: AsyncSession, api_key: str, connection_id: int, source: str
):
    user_result = await db.execute(select(User).where(User.api_key == api_key))
    user = user_result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=401, detail="Invalid API key")

    body = await request.body()
    if not body:
        return {"status": "ignored", "reason": "empty body"}

    # Same multipart/form-data quirk as _handle_emby_webhook (#295) - Emby's
    # webhook plugin can send this shared scrobble endpoint the same way.
    content_type = request.headers.get("content-type", "")
    if content_type.startswith("multipart/form-data"):
        try:
            form = await request.form()
            raw = form.get("data")
            payload = json.loads(raw) if raw else None
        except Exception:
            payload = None
        if payload is None:
            return {"status": "ignored", "reason": "invalid multipart payload"}
    else:
        try:
            payload = await request.json()
        except Exception:
            return {"status": "ignored", "reason": "invalid JSON"}

    data = parse_jellyfin_payload(payload)
    if not data:
        return {"status": "ignored"}

    conn = await _get_scrobble_connection_by_id(db, user.id, connection_id)
    if not conn:
        raise HTTPException(status_code=404, detail="Scrobble connection not found")

    if _jellyfin_event_for_other_user(data, conn):
        return {"status": "ignored", "reason": "event for a different server user than this connection"}

    notification_type = data["notification_type"]

    settings_result = await db.execute(select(UserSettings).where(UserSettings.user_id == user.id))
    settings = settings_result.scalar_one_or_none()
    window_minutes = dedup_window_from_settings(settings)
    tmdb_key = await _get_tmdb_key(db, settings)

    # See the matching comment in _handle_jellyfin_webhook (#138 follow-up).
    media_list = await find_or_create_media_jellyfin_multi(data, db, api_key=tmdb_key, user_id=user.id)
    session_key = f"{source}:scrobble:{user.id}:{data['session_id']}"
    # See _duplicated_by_full_connection's docstring (#312) - guards only the
    # outbound scrobble dispatch below, not local session/watch tracking.
    is_duplicate = await _duplicated_by_full_connection(db, source, user.id, data["session_id"])

    if not media_list:
        return {"status": "ignored", "reason": "episode could not be identified (no season/episode/tmdb_id)"}
    media = media_list[0]

    if notification_type in _RUNTIME_BACKFILL_EVENTS:
        await _backfill_jellyfin_runtimes(db, media_list, data, tmdb_key)

    coll_source = CollectionSource.jellyfin if source == "jellyfin" else CollectionSource.emby

    # See the matching comment in _handle_jellyfin_webhook (#129). "library.new"/
    # "library.deleted" are Emby's dotted-lowercase equivalents of Jellyfin's
    # "ItemAdded"/"ItemDeleted" (confirmed live, #295) - this handler is shared
    # by both providers, so both naming conventions need to be matched here.
    if notification_type in ("PlaybackStart", "PlaybackProgress", "PlaybackStop", "MarkPlayed", "ItemAdded", "playback.start", "playback.progress", "playback.stop", "item.markplayed", "library.new"):
        if conn.sync_collection:
            for m in media_list:
                await _ensure_collection_entry(
                    db, user.id, m.id, coll_source, data["jellyfin_id"], data.get("quality"),
                    # `conn` here is a ScrobbleConnection - a different table
                    # and id sequence from media_server_connections, which is
                    # what collection_files.connection_id is FK'd to. A
                    # scrobble-only connection has no media-server row to link,
                    # so leave it NULL (#339).
                    connection_id=None,
                )
            # See the matching comment in _handle_jellyfin_webhook (#129).
            await db.commit()

    elif notification_type in ("ItemDeleted", "library.deleted"):
        if conn.sync_collection and data.get("jellyfin_id"):
            for m in media_list:
                await _remove_collection_entry(
                    db, user.id, m.id, coll_source, data["jellyfin_id"],
                )
            await db.commit()

    if notification_type in ("PlaybackStart", "playback.start"):
        if conn.sync_playback:
            session = await _get_or_open_session(db, session_key, source, user.id, media.id)
            session.state = "playing"
            await _commit_playback_session_update(db, settings, media)

    elif notification_type in ("PlaybackProgress", "playback.progress"):
        if conn.sync_playback:
            session = await _get_or_open_session(db, session_key, source, user.id, media.id)
            session.state = "paused" if data["is_paused"] else "playing"
            session.progress_percent = data["progress_percent"]
            session.progress_seconds = data["progress_seconds"]
            session.updated_at = utcnow()
            await _commit_playback_session_update(db, settings, media)

    elif notification_type in ("PlaybackStop", "playback.stop"):
        # sync_watched and sync_playback are independent toggles - watched status
        # must sync even when continue-watching tracking is off, and _close_session's
        # pending delete needs committing either way (was only ever reached when
        # sync_playback was on, leaving the closed session uncommitted otherwise).
        session = await _close_session(db, session_key)
        progress_percent = data["progress_percent"] or (session.progress_percent if session else 0.0)
        progress_seconds = data["progress_seconds"] or (session.progress_seconds if session else 0)
        if data.get("played_to_completion"):
            # See the matching comment in _handle_jellyfin_webhook (#206).
            progress_percent = 1.0
        if conn.sync_watched and progress_percent > 0.05:
            for m in media_list:
                await _write_watch_event(db, user.id, m.id, progress_percent, progress_seconds, progress_percent >= scrobble_threshold_for(conn), window_minutes, source=source)
        await db.commit()

    elif notification_type in ("MarkPlayed", "item.markplayed"):
        # Same reasoning as PlaybackStop above: _close_session's pending delete
        # needs committing regardless of sync_watched, not only when it fires.
        await _close_session(db, session_key)
        # See the matching comment in _handle_jellyfin_webhook's MarkPlayed
        # branch - an echoed row must not scrobble onward either (#369).
        non_echo_media = media_list
        if conn.sync_watched:
            non_echo_media = await _write_completed_events_and_filter_echoes(
                db, user.id, media_list, data["progress_seconds"], window_minutes, source=source
            )
        await db.commit()

    elif notification_type == "UserDataSaved":
        # Jellyfin's official Webhook plugin has no dedicated "mark played"
        # event - manually toggling watched/unwatched raises this same
        # UserDataSaved notification (see the matching comment in
        # _handle_jellyfin_webhook, #129). Scrobble-only connections never
        # handled this at all, so a manual toggle in Jellyfin/Emby's own UI
        # never propagated for them.
        if data.get("save_reason") == "TogglePlayed" and conn.sync_watched:
            played = data.get("played")
            if played:
                await _close_session(db, session_key)
                # See the matching comment in the MarkPlayed branch above (#369).
                non_echo_media = await _write_completed_events_and_filter_echoes(
                    db, user.id, media_list, data["progress_seconds"], window_minutes, source=source
                )
                await db.commit()
            elif played is False:
                changed_ids = [
                    m.id for m in media_list
                    if await _handle_unwatch_toggle(db, user.id, m)
                ]
                await db.commit()

    return {"status": "ok", "event": notification_type, "title": data["title"]}


# ── Plex ───────────────────────────────────────────────────────────────────────


async def _ensure_collection_entry(
    db: AsyncSession,
    user_id: int,
    media_id: int,
    source: CollectionSource,
    source_id: str,
    quality: dict = None,
    connection_id: int | None = None,
) -> bool:
    """Ensures a Collection + CollectionFile entry exists for the user, creating or updating as needed.

    Returns True when this call created the CollectionFile (the item is new to
    that source), False when it already existed."""
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    if not quality:
        quality = {}

    # collection_files.connection_id is FK'd to media_server_connections. A
    # caller can hand us an id that isn't one (a ScrobbleConnection id, or a
    # since-deleted connection a webhook is still pointed at) - link to NULL
    # rather than letting the INSERT FK-crash and roll back the whole webhook,
    # taking the watch event and session-close with it (#339).
    if connection_id is not None:
        exists = await db.execute(
            select(MediaServerConnection.id).where(
                MediaServerConnection.id == connection_id,
                MediaServerConnection.user_id == user_id,
            )
        )
        if exists.scalar_one_or_none() is None:
            connection_id = None

    # 1. Upsert the Collection row (one per user+media)
    coll_stmt = pg_insert(Collection).values(user_id=user_id, media_id=media_id)
    coll_stmt = coll_stmt.on_conflict_do_nothing(constraint="uq_collection_user_media")
    await db.execute(coll_stmt)
    await db.flush()

    # Fetch the canonical collection id
    coll_result = await db.execute(
        select(Collection.id).where(Collection.user_id == user_id, Collection.media_id == media_id)
    )
    collection_id = coll_result.scalar_one()

    # 2. Upsert the CollectionFile row (one per collection+source+source_id)
    file_existed = (await db.execute(
        select(CollectionFile.id).where(
            CollectionFile.collection_id == collection_id,
            CollectionFile.source == source,
            CollectionFile.source_id == source_id,
        )
    )).first() is not None
    update_dict: dict = {}
    if connection_id is not None:          update_dict["connection_id"]       = connection_id
    if quality.get("resolution"):         update_dict["resolution"]         = quality["resolution"]
    if quality.get("video_codec"):        update_dict["video_codec"]        = quality["video_codec"]
    if quality.get("audio_codec"):        update_dict["audio_codec"]        = quality["audio_codec"]
    if quality.get("audio_channels"):     update_dict["audio_channels"]     = quality["audio_channels"]
    if quality.get("audio_languages"):    update_dict["audio_languages"]    = quality["audio_languages"]
    if quality.get("subtitle_languages"): update_dict["subtitle_languages"] = quality["subtitle_languages"]
    if quality.get("file_path"):          update_dict["file_path"]          = quality["file_path"]

    file_stmt = pg_insert(CollectionFile).values(
        collection_id=collection_id,
        source=source,
        source_id=source_id,
        connection_id=connection_id,
        resolution=quality.get("resolution"),
        video_codec=quality.get("video_codec"),
        audio_codec=quality.get("audio_codec"),
        audio_channels=quality.get("audio_channels"),
        audio_languages=quality.get("audio_languages", []),
        subtitle_languages=quality.get("subtitle_languages", []),
        file_path=quality.get("file_path"),
    )
    if update_dict:
        file_stmt = file_stmt.on_conflict_do_update(
            constraint="uq_collection_file_source",
            set_=update_dict,
        )
    else:
        file_stmt = file_stmt.on_conflict_do_nothing(constraint="uq_collection_file_source")

    await db.execute(file_stmt)
    await db.flush()
    return not file_existed


async def _remove_collection_entry(
    db: AsyncSession,
    user_id: int,
    media_id: int,
    source: CollectionSource,
    source_id: str,
) -> None:
    """Removes the CollectionFile for this (source, source_id), and the parent
    Collection too if that was the last file backing it (an item can be
    collected from more than one source, e.g. both Plex and Jellyfin — only
    delisting it everywhere should remove it from the user's collection)."""
    from sqlalchemy import delete as sa_delete

    coll_result = await db.execute(
        select(Collection.id).where(Collection.user_id == user_id, Collection.media_id == media_id)
    )
    collection_id = coll_result.scalar_one_or_none()
    if collection_id is None:
        return

    await db.execute(
        sa_delete(CollectionFile).where(
            CollectionFile.collection_id == collection_id,
            CollectionFile.source == source,
            CollectionFile.source_id == source_id,
        )
    )
    await db.flush()

    remaining = await db.execute(
        select(CollectionFile.id).where(CollectionFile.collection_id == collection_id)
    )
    if remaining.first() is None:
        await db.execute(sa_delete(Collection).where(Collection.id == collection_id))
        await db.flush()


async def _runtime_from_tmdb(db: AsyncSession, media: Media, tmdb_key: str | None) -> int | None:
    """Runtime in minutes from TMDB for a movie or episode, or None. Shared
    last-resort source for the Plex and Jellyfin/Emby runtime backfills -
    best-effort, never raises."""
    if not tmdb_key:
        return None
    try:
        if media.media_type == MediaType.movie and media.tmdb_id:
            data = await tmdb.get_movie(media.tmdb_id, api_key=tmdb_key)
            return data.get("runtime") or None
        if (
            media.media_type == MediaType.episode
            and media.show_id
            and media.season_number is not None
            and media.episode_number is not None
        ):
            show = (await db.execute(select(Show).where(Show.id == media.show_id))).scalar_one_or_none()
            if show and show.tmdb_id:
                data = await tmdb.get_episode(
                    show.tmdb_id, media.season_number, media.episode_number, api_key=tmdb_key,
                )
                return data.get("runtime") or None
    except Exception as e:
        print(f"  Could not backfill runtime from TMDB for media_id={getattr(media, 'id', None)}: {e}")
    return None


_RUNTIME_BACKFILL_EVENTS = (
    "PlaybackStart", "PlaybackProgress", "PlaybackStop",
    "playback.start", "playback.progress", "playback.stop",
)


async def _backfill_jellyfin_runtimes(
    db: AsyncSession, media_list: list["Media"], data: dict, tmdb_key: str | None,
) -> None:
    """Fill Media.runtime for any row in media_list still missing it, from the
    payload's RunTimeTicks (exact for the file) or, failing that, TMDB - then
    commit. Without it the Now Playing bar's live progress interpolation never
    engages for that item (#383). The Plex path already does this via
    _backfill_plex_runtime; Jellyfin/Emby dropped RunTimeTicks after using it
    for the progress ratio.
    """
    changed = False
    for media in media_list:
        if media.runtime:
            continue
        minutes: int | None = None
        ticks = data.get("runtime_ticks")
        if ticks:
            try:
                # RunTimeTicks is 100-nanosecond units: 6e8 ticks per minute.
                minutes = round(int(ticks) / 600_000_000) or None
            except (TypeError, ValueError):
                minutes = None
        if not minutes:
            minutes = await _runtime_from_tmdb(db, media, tmdb_key)
        if minutes and minutes > 0:
            media.runtime = minutes
            changed = True
    if changed:
        await db.commit()


# ── Kodi ───────────────────────────────────────────────────────────────────────


