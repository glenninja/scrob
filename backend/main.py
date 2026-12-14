import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

import models  # noqa: F401
from db import Base, engine
from routers import auth, history, media, ratings, sync, webhooks
from routers import (
    mobile_explore, mobile_home, mobile_menu, mobile_push, mobile_requests,
    mobile_services, mobile_shelf, mobile_trailer_files,
)

from core.access_log import install as install_access_log_redaction
install_access_log_redaction()

from core.dns_compat import install as install_dns_compat
install_dns_compat()

from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware

from core import tmdb
from core.config import settings
from core.job_retention import prune_old_sync_jobs
from core.limiter import limiter
from models.base import CollectionSource
from models.connections import MediaServerConnection
from models.playback_session import PlaybackSession
from models.sync import SyncJob, SyncStatus


async def _auto_sync_scheduler():
    """Pulls from Jellyfin on each connection's own schedule (auto_sync_interval,
    hours). The webhook gives what is watched at once; this is the safety net."""
    import logging

    from db import async_sessionmaker
    from routers.sync import run_jellyfin_sync

    log = logging.getLogger("uvicorn.error")
    check_interval = 300  # seconds between scheduler ticks
    last_prune = datetime.min
    while True:
        await asyncio.sleep(check_interval)
        try:
            async_session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
            async with async_session() as db:
                now = datetime.now(timezone.utc).replace(tzinfo=None)
                if now - last_prune >= timedelta(hours=1):
                    last_prune = now
                    try:
                        pruned = await prune_old_sync_jobs(db)
                        if pruned:
                            log.info(f"Pruned {pruned} sync jobs older than 7 days")
                    except Exception as e:
                        log.error(f"Sync job pruning failed: {e}")
                        await db.rollback()
                connections = (await db.execute(
                    select(MediaServerConnection).where(
                        MediaServerConnection.type == "jellyfin",
                        MediaServerConnection.auto_sync_interval.isnot(None),
                    )
                )).scalars().all()
                for conn in connections:
                    jobs = select(SyncJob).where(
                        SyncJob.user_id == conn.user_id,
                        SyncJob.source == CollectionSource.jellyfin,
                        SyncJob.connection_id == conn.id,
                    )
                    active = (await db.execute(
                        jobs.where(SyncJob.status.in_([SyncStatus.pending, SyncStatus.running])).limit(1)
                    )).scalar_one_or_none()
                    if active:
                        continue
                    last_job = (await db.execute(
                        jobs.where(
                            SyncJob.job_type == "pull",
                            SyncJob.status.in_([SyncStatus.completed, SyncStatus.failed]),
                        ).order_by(SyncJob.updated_at.desc()).limit(1)
                    )).scalar_one_or_none()
                    if last_job and last_job.updated_at + timedelta(hours=conn.auto_sync_interval) > now:
                        continue
                    job = SyncJob(
                        user_id=conn.user_id,
                        source=CollectionSource.jellyfin,
                        status=SyncStatus.pending,
                        connection_id=conn.id,
                        job_type="pull",
                    )
                    db.add(job)
                    await db.flush()
                    job_id = job.id
                    await db.commit()
                    print(f"Auto-pull: queuing jellyfin for user {conn.user_id}, connection {conn.id} (job {job_id})")
                    asyncio.create_task(run_jellyfin_sync(conn.user_id, job_id, 0, 0, conn.id))
        except Exception as e:
            print(f"Auto-sync scheduler error: {e}")
            import traceback
            traceback.print_exc()


async def _refresh_tvdb_shows(db, log, is_fresh) -> None:
    """Daily refresh of TVDB-sourced shows (tmdb_data.source == "tvdb").

    Their stored season list and status are otherwise only written when
    someone opens the show page, so Next Up and the calendar (which read that
    snapshot) would never learn about a new season or an ended show. Only the
    TVDB-shaped fields are rewritten; title/overview stay as they are.
    """
    from datetime import datetime, timezone
    from sqlalchemy import select
    from models.show import Show
    from models.global_settings import GlobalSettings
    from models.users import User, UserSettings
    from core import tvdb as tvdb_client

    shows = [
        s for s in (await db.execute(select(Show).where(Show.tvdb_id.isnot(None)))).scalars().all()
        if (s.tmdb_data or {}).get("source") == "tvdb" and not is_fresh(s)
    ]
    if not shows:
        return

    # Same "any valid key" reasoning as the TMDB sweep: global, then an
    # admin's, then any user's (with that key's own subscriber PIN).
    gs = (await db.execute(select(GlobalSettings).where(GlobalSettings.id == 1))).scalar_one_or_none()
    api_key, pin = (gs.tvdb_api_key, gs.tvdb_subscriber_pin) if gs else (None, None)
    if not api_key:
        row = (await db.execute(
            select(UserSettings.tvdb_api_key, UserSettings.tvdb_subscriber_pin)
            .join(User, User.id == UserSettings.user_id)
            .where(UserSettings.tvdb_api_key.isnot(None))
            .order_by(User.is_admin.desc())
            .limit(1)
        )).first()
        api_key, pin = (row[0], row[1]) if row else (None, None)
    if not api_key:
        return
    tvdb_client.set_subscriber_pin(api_key, pin)

    sem = asyncio.Semaphore(5)
    refreshed = 0

    async def _check(show):
        nonlocal refreshed
        async with sem:
            try:
                raw = await tvdb_client.get_series(show.tvdb_id, api_key, cache_ttl=None)
            except Exception:
                return
        data = tvdb_client.format_series(raw, language=tvdb_client.tvdb_language(None))
        show.status = data.get("status") or show.status
        show.first_air_date = data.get("first_air_date") or show.first_air_date
        show.last_air_date = data.get("last_air_date") or show.last_air_date
        show.tmdb_data = {
            **(show.tmdb_data or {}),
            "seasons": data.get("seasons") or (show.tmdb_data or {}).get("seasons", []),
            "genres": data.get("genres") or (show.tmdb_data or {}).get("genres", []),
            "source": "tvdb",
            "refreshed_at": datetime.now(timezone.utc).isoformat(),
        }
        refreshed += 1

    await asyncio.gather(*(_check(s) for s in shows))
    await db.commit()
    log.info(f"Show metadata refresher (TVDB): refreshed {refreshed}/{len(shows)} stale shows")


async def _show_metadata_refresher():
    """Keeps every TMDB-backed show's stored metadata (status plus the
    tmdb_data snapshot: seasons, last/next_episode_to_air, refreshed_at) at
    most ~a day old, so Next Up's missing-episode fallback
    (routers/history.py's _next_up_needs_live_fetch) can answer "did a new
    episode appear?" from the database alone instead of fan-out fetching
    TMDB on every cold home-page load (#294, #307, #332).

    This sweep is also what catches revivals: an unexpected renewal (e.g.
    Futurama) flips a locally Ended/Canceled status back within a day. It
    deliberately re-checks each show directly rather than using a
    delta/changes feed - if this process happened to be down during the
    window a changes feed would have caught a revival, that revival is gone
    for good. A direct per-show check has no such window: whether
    yesterday's sweep ran or not, today's checks every stale show from
    scratch.

    Runs shortly after startup (so fresh installs and restarts get their
    snapshots gated quickly), then daily. Shows refreshed less than
    STALE_AFTER ago are skipped, so a restart doesn't re-fetch what
    yesterday's sweep already covered. TVDB-sourced snapshots
    (tmdb_data.source == "tvdb") are never touched by the TMDB pass - their
    season layout is TVDB-shaped (#335) - and are refreshed from TheTVDB by
    _refresh_tvdb_shows instead.
    """
    import logging
    from datetime import datetime, timedelta, timezone
    log = logging.getLogger("uvicorn.error")

    try:
        from db import AsyncSessionLocal
        from models.show import Show
        from models.global_settings import GlobalSettings
        from models.users import User, UserSettings
        from core import tmdb as tmdb_client
        from routers.media import check_tmdb_key
        from routers.shows import apply_show_metadata
    except Exception as e:
        log.error(f"Show metadata refresher: failed to import dependencies: {e}")
        return

    FINAL_STATUSES = ("Ended", "Canceled")
    STARTUP_DELAY = 2 * 60
    SWEEP_INTERVAL = 24 * 60 * 60
    # Skip shows whose snapshot is younger than this - comfortably less than
    # SWEEP_INTERVAL so clock drift can't make the sweep skip everything, but
    # large enough that a restart right after a sweep re-fetches ~nothing.
    STALE_AFTER = timedelta(hours=20)
    FETCH_CONCURRENCY = 10
    log.info("Show metadata refresher: started")

    def _snapshot_is_fresh(show) -> bool:
        refreshed_at = (show.tmdb_data or {}).get("refreshed_at")
        if not refreshed_at:
            return False
        try:
            refreshed = datetime.fromisoformat(refreshed_at)
        except (TypeError, ValueError):
            return False
        if refreshed.tzinfo is None:
            refreshed = refreshed.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) - refreshed < STALE_AFTER

    delay = STARTUP_DELAY
    while True:
        await asyncio.sleep(delay)
        delay = SWEEP_INTERVAL
        # TVDB-sourced shows are swept separately (own key, own try) so a
        # missing TMDB key below can't skip them, and vice versa.
        try:
            async with AsyncSessionLocal() as db:
                await _refresh_tvdb_shows(db, log, _snapshot_is_fresh)
        except Exception as e:
            log.error(f"Show metadata refresher (TVDB): {e}")
        try:
            async with AsyncSessionLocal() as db:
                # Show is a shared, instance-wide table with no single
                # "current user" for this sweep to scope to, but a TMDB key
                # isn't tied to whichever account configured it - any valid
                # one fetches the same public show metadata. Global -> an
                # admin's own key -> any user's, so installs that skip the
                # global key still get the sweep instead of it silently
                # never running, while preferring an admin's key over a
                # random member's when both exist.
                gs = (await db.execute(
                    select(GlobalSettings).where(GlobalSettings.id == 1)
                )).scalar_one_or_none()
                api_key = gs.tmdb_api_key if gs else None
                if not check_tmdb_key(api_key):
                    api_key = (await db.execute(
                        select(UserSettings.tmdb_api_key)
                        .join(User, User.id == UserSettings.user_id)
                        .where(UserSettings.tmdb_api_key.isnot(None), User.is_admin.is_(True))
                        .limit(1)
                    )).scalar_one_or_none()
                if not check_tmdb_key(api_key):
                    api_key = (await db.execute(
                        select(UserSettings.tmdb_api_key)
                        .where(UserSettings.tmdb_api_key.isnot(None))
                        .limit(1)
                    )).scalar_one_or_none()
                if not check_tmdb_key(api_key):
                    log.info("Show metadata refresher: no TMDB key configured anywhere, skipping")
                    continue

                all_shows = (await db.execute(
                    select(Show).where(Show.tmdb_id.isnot(None))
                )).scalars().all()
                shows = [
                    s for s in all_shows
                    if (s.tmdb_data or {}).get("source") != "tvdb" and not _snapshot_is_fresh(s)
                ]
                if not shows:
                    continue

                sem = asyncio.Semaphore(FETCH_CONCURRENCY)
                refreshed = 0
                revived = 0

                async def _check(show):
                    nonlocal refreshed, revived
                    was_final = show.status in FINAL_STATUSES
                    async with sem:
                        try:
                            # cache_ttl=None: a stale cached response would
                            # defeat the point of this sweep.
                            data = await tmdb_client.get_show(show.tmdb_id, api_key=api_key, cache_ttl=None)
                        except Exception:
                            return
                    apply_show_metadata(show, data)
                    refreshed += 1
                    if was_final and data.get("status") not in FINAL_STATUSES:
                        revived += 1

                await asyncio.gather(*(_check(s) for s in shows))
                await db.commit()
                log.info(
                    f"Show metadata refresher: refreshed {refreshed}/{len(shows)} stale shows, "
                    f"{revived} revived"
                )
        except Exception as e:
            log.error(f"Show metadata refresher: {e}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    # Clean up stuck sync jobs and orphaned playback sessions on startup
    from db import async_sessionmaker
    async_session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with async_session() as db:
        await db.execute(
            update(SyncJob)
            .where(SyncJob.status.in_([SyncStatus.pending, SyncStatus.running]))
            .values(status=SyncStatus.failed, error_message="Aborted due to server restart")
        )
        await db.execute(delete(PlaybackSession))
        await db.commit()
        try:
            await prune_old_sync_jobs(db)
        except Exception:
            await db.rollback()

    tmdb.init_client()
    tasks = [
        asyncio.create_task(_auto_sync_scheduler()),
        asyncio.create_task(_show_metadata_refresher()),
    ]

    yield

    for task in tasks:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    await tmdb.close_client()


# Rate limiter keyed by client IP, in memory (one instance). No public API docs.
app = FastAPI(title="Glimta", version=settings.app_version, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
app.add_middleware(SlowAPIMiddleware)

# The backend is internal-only (localhost), but lock CORS to the configured
# frontend origin as defence-in-depth (Bearer tokens only, no cookies).
app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.server_url],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router, prefix="/auth", tags=["auth"])
app.include_router(webhooks.router, prefix="/webhooks", tags=["webhooks"])
app.include_router(media.router, prefix="/media", tags=["media"])
app.include_router(history.router, prefix="/history", tags=["history"])
app.include_router(ratings.router, prefix="/ratings", tags=["ratings"])
app.include_router(sync.router, prefix="/sync", tags=["sync"])
for _mobile in (mobile_home, mobile_explore, mobile_shelf, mobile_requests, mobile_menu,
                mobile_trailer_files, mobile_push, mobile_services):
    app.include_router(_mobile.router, prefix="/mobile", tags=["mobile"])
app.include_router(mobile_push.hook_router, prefix="/webhooks", tags=["mobile"])


@app.get("/health")
async def health():
    from sqlalchemy import text
    from fastapi.responses import JSONResponse
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        return JSONResponse(status_code=503, content={"status": "error", "app": "Glimta"})
    return {"status": "ok", "app": "Glimta"}
