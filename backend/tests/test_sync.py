import os
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.pool import StaticPool

from models.connections import MediaServerConnection
from routers import sync


@compiles(JSONB, "sqlite")
def _jsonb_as_json_on_sqlite(type_, compiler, **kw):
    """JSONB is PostgreSQL-only and has no SQLite rendering of its own."""
    return "JSON"


class _Result:
    def __init__(self, item):
        self.item = item

    def scalar_one_or_none(self):
        return self.item


class _FakeSession:
    def __init__(self, conn):
        self.conn = conn
        self.added = []
        self.commit = AsyncMock()
        self.refresh = AsyncMock()

    async def execute(self, stmt):
        return _Result(self.conn)

    def add(self, obj):
        self.added.append(obj)






class _PlexHistoryFakeDB:
    """Minimal async-session double for _backfill_plex_watch_history: just
    enough to serve db.get(MediaServerConnection), the existing-WatchEvent
    select, the #320 pending-push select, db.add()/flush()/commit(), and the
    reconciling UPDATE statement."""

    def __init__(self, conn, existing_watch_rows, pending_push_rows=None):
        self.conn = conn
        self.existing_watch_rows = existing_watch_rows
        # (pending_push_id, media_id, pushed_at) rows - defaults to none
        # still awaiting their echo, since most of these tests aren't
        # exercising that reconciliation path.
        self.pending_push_rows = pending_push_rows or []
        self.added: list = []
        self.updates: list[dict] = []
        self.deletes: list = []
        self.commit = AsyncMock()

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        return False

    async def get(self, model, obj_id):
        return self.conn

    async def execute(self, statement):
        sql = str(statement)
        if sql.startswith("UPDATE watch_events"):
            self.updates.append(dict(statement.compile().params))
            return None
        if sql.startswith("DELETE FROM plex_pending_pushes"):
            self.deletes.append(statement)
            return None
        if "FROM plex_pending_pushes" in sql:
            return list(self.pending_push_rows)
        return list(self.existing_watch_rows)

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        pass




class _StaleCollectionFakeDB:
    """Minimal async-session double for _remove_stale_collection_files: serves
    the initial CollectionFile+Collection.media_id join, then a func.count
    remaining-files query per candidate removal (in the same order the
    function issues them)."""

    def __init__(self, rows, remaining_counts):
        self.rows = rows
        self.remaining_counts = list(remaining_counts)
        self.deleted_files: list = []
        self.deleted_collections: list = []
        self._call = 0

    async def execute(self, stmt):
        self._call += 1
        if self._call == 1:
            return SimpleNamespace(all=lambda: self.rows)
        count = self.remaining_counts.pop(0)
        return SimpleNamespace(scalar_one=lambda: count)

    async def delete(self, obj):
        if hasattr(obj, "source_id"):
            self.deleted_files.append(obj)
        else:
            self.deleted_collections.append(obj)

    async def flush(self):
        pass

    async def get(self, model, obj_id):
        return SimpleNamespace(id=obj_id)


class RemoveStaleCollectionFilesTests(unittest.IsolatedAsyncioTestCase):
    """Regression tests for #139: a title deleted from Plex/Jellyfin/Emby
    never left the user's Scrob collection, since a full sync only ever
    added/updated CollectionFiles for items it still saw - it never noticed
    one had dropped out."""

    async def test_item_missing_from_scan_is_removed(self):
        file = SimpleNamespace(id=1, collection_id=10, source_id="rk-1")
        db = _StaleCollectionFakeDB(rows=[(file, 100)], remaining_counts=[0])

        removed = await sync._remove_stale_collection_files(
            db, user_id=1, source=sync.CollectionSource.plex, connection_id=5,
            seen_source_ids=set(),  # nothing seen this run - rk-1 is gone
        )

        self.assertEqual(removed, {100})
        self.assertEqual(db.deleted_files, [file])
        self.assertEqual(len(db.deleted_collections), 1)

    async def test_item_still_in_scan_is_kept(self):
        file = SimpleNamespace(id=1, collection_id=10, source_id="rk-1")
        db = _StaleCollectionFakeDB(rows=[(file, 100)], remaining_counts=[])

        removed = await sync._remove_stale_collection_files(
            db, user_id=1, source=sync.CollectionSource.plex, connection_id=5,
            seen_source_ids={"rk-1"},
        )

        self.assertEqual(removed, set())
        self.assertEqual(db.deleted_files, [])
        self.assertEqual(db.deleted_collections, [])

    async def test_multi_source_item_keeps_collection_alive(self):
        # Same media collected from both Plex and Jellyfin - losing it from
        # Plex should drop the Plex CollectionFile but not the Collection
        # itself, since Jellyfin still backs it.
        file = SimpleNamespace(id=1, collection_id=10, source_id="rk-1")
        db = _StaleCollectionFakeDB(rows=[(file, 100)], remaining_counts=[1])

        removed = await sync._remove_stale_collection_files(
            db, user_id=1, source=sync.CollectionSource.plex, connection_id=5,
            seen_source_ids=set(),
        )

        self.assertEqual(removed, set())
        self.assertEqual(db.deleted_files, [file])
        self.assertEqual(db.deleted_collections, [])

    async def test_refuses_to_prune_when_majority_of_collection_vanished(self):
        # 12 existing files, only 2 still seen this run. A real deletion this
        # large is vanishingly rare - this shape is what a bad/partial scan
        # (transient API hiccup, stale library-selection filter) looks like,
        # and the circuit breaker must refuse rather than guess (see #139
        # follow-up: don't repeat the #135 duplicate-watch-events blunder,
        # this time in a destructive direction).
        rows = [
            (SimpleNamespace(id=i, collection_id=i, source_id=f"rk-{i}"), 100 + i)
            for i in range(12)
        ]
        seen = {"rk-0", "rk-1"}
        db = _StaleCollectionFakeDB(rows=rows, remaining_counts=[])

        removed = await sync._remove_stale_collection_files(
            db, user_id=1, source=sync.CollectionSource.plex, connection_id=5,
            seen_source_ids=seen,
        )

        self.assertEqual(removed, set())
        self.assertEqual(db.deleted_files, [])
        self.assertEqual(db.deleted_collections, [])

    async def test_prunes_normally_when_only_a_minority_is_gone(self):
        # 12 existing files, 10 still seen - losing 2 real items is exactly
        # what the fix is for, and shouldn't trip the circuit breaker.
        rows = [
            (SimpleNamespace(id=i, collection_id=i, source_id=f"rk-{i}"), 100 + i)
            for i in range(12)
        ]
        seen = {f"rk-{i}" for i in range(2, 12)}
        db = _StaleCollectionFakeDB(rows=rows, remaining_counts=[0, 0])

        removed = await sync._remove_stale_collection_files(
            db, user_id=1, source=sync.CollectionSource.plex, connection_id=5,
            seen_source_ids=seen,
        )

        self.assertEqual(removed, {100, 101})
        self.assertEqual(len(db.deleted_files), 2)

    async def test_small_collections_are_exempt_from_the_circuit_breaker(self):
        # Below the minimum-existing threshold, even losing everything is
        # allowed through - a user with 3 items who deletes all 3 shouldn't
        # be silently ignored just because the sample is small.
        rows = [
            (SimpleNamespace(id=i, collection_id=i, source_id=f"rk-{i}"), 100 + i)
            for i in range(3)
        ]
        db = _StaleCollectionFakeDB(rows=rows, remaining_counts=[0, 0, 0])

        removed = await sync._remove_stale_collection_files(
            db, user_id=1, source=sync.CollectionSource.plex, connection_id=5,
            seen_source_ids=set(),
        )

        self.assertEqual(removed, {100, 101, 102})


class ExpandMultiEpisodeItemsTests(unittest.TestCase):
    """Regression tests for #138: Jellyfin/Emby can mux several episodes into
    one video file (exposed via IndexNumber..IndexNumberEnd) - a combined item
    like that was previously synced as just its first episode."""

    def test_combined_episode_file_is_expanded_per_episode(self):
        item = {"Id": "file-1", "IndexNumber": 1, "IndexNumberEnd": 2, "Name": "Ep 1-2"}

        expanded = sync._expand_multi_episode_items(
            [item], sync.MediaType.episode, sync.CollectionSource.jellyfin,
        )

        self.assertEqual(len(expanded), 2)
        self.assertEqual([e["IndexNumber"] for e in expanded], [1, 2])
        self.assertTrue(all(e["Id"] == "file-1" for e in expanded))
        # Original item must be untouched - other code still iterates the raw list.
        self.assertEqual(item["IndexNumber"], 1)

    def test_extra_episodes_do_not_inherit_first_episode_provider_ids(self):
        """#525: the item's ProviderIds are the first episode's. Copies for the
        later episodes must not carry them, or every copy resolves to the same
        Media row and the file is inserted twice (uq_collection_file_source)."""
        item = {
            "Id": "file-1", "IndexNumber": 1, "IndexNumberEnd": 3,
            "ProviderIds": {"Tmdb": "353500", "Tvdb": "42"},
        }

        expanded = sync._expand_multi_episode_items(
            [item], sync.MediaType.episode, sync.CollectionSource.jellyfin,
        )

        self.assertEqual(expanded[0]["ProviderIds"], {"Tmdb": "353500", "Tvdb": "42"})
        self.assertEqual([e["ProviderIds"] for e in expanded[1:]], [{}, {}])
        self.assertEqual(item["ProviderIds"], {"Tmdb": "353500", "Tvdb": "42"})

    def test_three_episode_span_expands_to_three(self):
        item = {"Id": "file-2", "IndexNumber": 5, "IndexNumberEnd": 7}

        expanded = sync._expand_multi_episode_items(
            [item], sync.MediaType.episode, sync.CollectionSource.emby,
        )

        self.assertEqual([e["IndexNumber"] for e in expanded], [5, 6, 7])

    def test_single_episode_item_is_returned_as_is(self):
        item = {"Id": "file-3", "IndexNumber": 4, "IndexNumberEnd": None}

        expanded = sync._expand_multi_episode_items(
            [item], sync.MediaType.episode, sync.CollectionSource.jellyfin,
        )

        self.assertEqual(expanded, [item])

    def test_equal_start_and_end_is_not_expanded(self):
        item = {"Id": "file-4", "IndexNumber": 4, "IndexNumberEnd": 4}

        expanded = sync._expand_multi_episode_items(
            [item], sync.MediaType.episode, sync.CollectionSource.jellyfin,
        )

        self.assertEqual(expanded, [item])

    def test_movies_are_never_expanded(self):
        # Movies don't carry IndexNumber/IndexNumberEnd, but the media_type
        # gate alone must be enough to skip this entirely.
        item = {"Id": "movie-1", "IndexNumber": 1, "IndexNumberEnd": 2}

        expanded = sync._expand_multi_episode_items(
            [item], sync.MediaType.movie, sync.CollectionSource.jellyfin,
        )

        self.assertEqual(expanded, [item])

    def test_row_count_counts_one_row_per_expanded_episode(self):
        items = [{"Id": "file-1", "IndexNumber": 1, "IndexNumberEnd": 3}, {"Id": "file-2", "IndexNumber": 4}]

        self.assertEqual(sync._sync_row_count(items, sync.MediaType.episode, sync.CollectionSource.emby), 4)
        self.assertEqual(sync._sync_row_count(items, sync.MediaType.episode, sync.CollectionSource.plex), 2)

    def test_plex_source_is_never_expanded(self):
        # Scoped to Jellyfin/Emby only - Plex doesn't expose this field at all.
        item = {"ratingKey": "1", "index": 1, "IndexNumberEnd": 2}

        expanded = sync._expand_multi_episode_items(
            [item], sync.MediaType.episode, sync.CollectionSource.plex,
        )

        self.assertEqual(expanded, [item])


from sqlalchemy.sql import Select as _SASelect
from sqlalchemy.dialects import postgresql as _pg


class _ReconcileFakeDB:
    """Serves only what _reconcile_plex_watchlist itself executes: the
    connection load (db.get, now that the function opens its own session),
    the baseline re-read (SELECT), and the baseline write (UPDATE).
    Everything heavier sits behind the patched load/apply helpers."""

    def __init__(self, baseline, conn):
        self._baseline = baseline
        self.conn = conn
        self.baseline_writes = []
        self.commit = AsyncMock()
        self.rollback = AsyncMock()

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        return False

    async def get(self, model, obj_id):
        return self.conn

    async def execute(self, stmt):
        if isinstance(stmt, _SASelect):
            return _Result(self._baseline)
        params = stmt.compile(dialect=_pg.dialect()).params
        self.baseline_writes.append(params.get("plex_watchlist_synced_keys"))
        return SimpleNamespace()


def _wl_conn(pull=True, push=True):
    return MediaServerConnection(
        id=1, user_id=1, type="plex", token="tok",
        plex_sync_watchlist=pull, plex_push_watchlist=push,
    )


def _remote_item(kind, tmdb_id, rating_key="rk", title="Title"):
    return {"type": kind, "Guid": [{"id": f"tmdb://{tmdb_id}"}], "ratingKey": rating_key, "title": title}




class PushEnabledPropertyTests(unittest.TestCase):
    """The scheduler's auto-push gate and the manual push endpoint share this
    property, so a watchlist-only connection can't be forgotten by one of
    them again."""

    def test_watchlist_only_connection_is_push_enabled(self):
        conn = MediaServerConnection(
            push_collection=False, push_watched=False, push_ratings=False, push_playback=False,
            plex_push_watchlist=True,
        )
        self.assertTrue(conn.push_enabled)

    def test_no_push_flags_at_all(self):
        conn = MediaServerConnection(
            push_collection=False, push_watched=False, push_ratings=False, push_playback=False,
            plex_push_watchlist=False,
        )
        self.assertFalse(conn.push_enabled)

    def test_classic_push_flags_still_count(self):
        conn = MediaServerConnection(
            push_collection=False, push_watched=True, push_ratings=False, push_playback=False,
            plex_push_watchlist=False,
        )
        self.assertTrue(conn.push_enabled)




class ProviderAddedAtTests(unittest.TestCase):
    """The library add-date each media server reports, normalised to naive UTC
    like every other timestamp Scrob stores."""

    def test_plex_epoch_seconds(self):
        got = sync.provider_added_at({"addedAt": 1754179200}, sync.CollectionSource.plex)
        self.assertEqual(got, datetime(2025, 8, 3, 0, 0, 0))

    def test_plex_accepts_the_value_as_a_string(self):
        got = sync.provider_added_at({"addedAt": "1754179200"}, sync.CollectionSource.plex)
        self.assertEqual(got, datetime(2025, 8, 3, 0, 0, 0))

    def test_jellyfin_iso_with_dotnet_fractional_seconds(self):
        got = sync.provider_added_at(
            {"DateCreated": "2026-08-01T09:30:00.0000000Z"}, sync.CollectionSource.jellyfin
        )
        self.assertEqual(got, datetime(2026, 8, 1, 9, 30, 0))
        self.assertIsNone(got.tzinfo)

    def test_emby_iso_is_converted_to_utc(self):
        got = sync.provider_added_at(
            {"DateCreated": "2026-08-01T11:30:00+02:00"}, sync.CollectionSource.emby
        )
        self.assertEqual(got, datetime(2026, 8, 1, 9, 30, 0))

    def test_sources_without_a_library_date_return_none(self):
        # Nuvio and Stremio items are synthesized with a fixed key set, so they
        # must never be read as if they were a media browser payload.
        for source in (sync.CollectionSource.nuvio, sync.CollectionSource.stremio):
            self.assertIsNone(
                sync.provider_added_at({"DateCreated": "2026-08-01T09:30:00Z"}, source)
            )

    def test_nuvio_uses_its_own_epoch_ms_add_time(self):
        # 2026-08-01T09:30:00Z (#244)
        got = sync.provider_added_at({"NuvioAddedAt": 1785576600000}, sync.CollectionSource.nuvio)
        self.assertEqual(got, datetime(2026, 8, 1, 9, 30, 0))
        self.assertIsNone(sync.provider_added_at({"NuvioAddedAt": None}, sync.CollectionSource.nuvio))


    def test_missing_or_unusable_values_return_none(self):
        cases = [
            ({}, sync.CollectionSource.plex),
            ({"addedAt": None}, sync.CollectionSource.plex),
            ({"addedAt": "not-a-number"}, sync.CollectionSource.plex),
            ({}, sync.CollectionSource.jellyfin),
            ({"DateCreated": ""}, sync.CollectionSource.jellyfin),
            ({"DateCreated": "yesterday"}, sync.CollectionSource.jellyfin),
        ]
        for item, source in cases:
            self.assertIsNone(sync.provider_added_at(item, source), (item, source))


class CollectionAddedAtHealTests(unittest.TestCase):
    """The heal has to lower Collection.added_at without ever raising it, which
    is why the comparison happens in SQL rather than in Python."""

    def test_statement_takes_the_lesser_of_stored_and_provider_dates(self):
        rendered = str(sync.collection_added_at_heal_stmt().compile(dialect=_pg.dialect()))
        self.assertIn("UPDATE collections SET added_at=least(collections.added_at,", rendered)
        self.assertIn("WHERE collections.id =", rendered)


class _HealPushEchoRow:
    def __init__(self, id, media_id, watched_at):
        self.id = id
        self.media_id = media_id
        self.watched_at = watched_at


class _HealPushEchoResult:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class _HealPushEchoDB:
    """First execute() returns the ordered provisional-events query, second
    returns the (media_id, earliest_id) grouping, any further ones (the
    DELETE) are just recorded as no-ops."""

    def __init__(self, rows, earliest_by_media):
        self._results = [
            _HealPushEchoResult(rows),
            _HealPushEchoResult(list(earliest_by_media.items())),
        ]
        self.executed_statements = []
        self.commit = AsyncMock()

    async def execute(self, stmt):
        self.executed_statements.append(stmt)
        if self._results:
            return self._results.pop(0)
        return _HealPushEchoResult([])




class _HealStuckUnwatchedDB:
    def __init__(self, ids):
        self._results = [_HealPushEchoResult([(i,) for i in ids])]
        self.executed_statements = []
        self.commit = AsyncMock()

    async def execute(self, stmt):
        self.executed_statements.append(stmt)
        if self._results:
            return self._results.pop(0)
        return _HealPushEchoResult([])




class _MarkJobRunningResult:
    def __init__(self, value):
        self.value = value

    def scalar_one_or_none(self):
        return self.value


class MarkJobRunningUnlessCancelledTests(unittest.IsolatedAsyncioTestCase):
    """Live-testing follow-up: every _run_*_sync entry point (Jellyfin, Emby,
    Plex, Nuvio, Stremio, ARVIO, and the full push) shares one global
    _sync_semaphore - only one sync runs across the whole instance at a
    time - so a job can sit pending for a while, queued behind another one.
    If it's cancelled while still queued, the first write that flips it to
    running must not silently resurrect it. Confirmed live: a cancel-while-
    queued Jellyfin pull ended up stuck running with a stale "Cancelled by
    user" error_message next to it, because that write had no WHERE on the
    job's current status."""

    async def _run(self, matched: bool, **values):
        captured: list = []

        async def execute(stmt):
            captured.append(stmt)
            return _MarkJobRunningResult(42 if matched else None)

        db = SimpleNamespace(execute=execute, commit=AsyncMock())
        started = await sync._mark_job_running_unless_cancelled(db, 42, **values)
        return started, db, captured[0]

    async def test_statement_only_matches_a_still_pending_job(self):
        _, _, stmt = await self._run(matched=True)
        compiled = str(stmt)
        self.assertIn("sync_jobs.id", compiled)
        self.assertIn("sync_jobs.status", compiled)
        # Both id and status must be in the WHERE - a bare id match (the old
        # behavior) would let this stomp a job regardless of its status.
        self.assertIn("AND", compiled)

    async def test_pending_job_transitions_to_running(self):
        started, db, _ = await self._run(matched=True, current_step="Pulling library")
        self.assertTrue(started)
        db.commit.assert_awaited_once()

    async def test_already_cancelled_job_is_left_alone(self):
        # The UPDATE matched zero rows (status was already 'cancelled', not
        # 'pending') - the row is untouched, and the caller must bail out
        # rather than proceed as if the job had started normally.
        started, db, _ = await self._run(matched=False)
        self.assertFalse(started)
        db.commit.assert_awaited_once()


class _PartialWatchDB(unittest.IsolatedAsyncioTestCase):
    """SQLite harness for the tests below - the bug they guard against was in
    a WHERE clause, so these run the real queries instead of a fake."""

    async def asyncSetUp(self):
        import models  # noqa: F401 - registers every table on Base.metadata
        from models.base import Base

        self.engine = create_async_engine(
            "sqlite+aiosqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
        )
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        self.addAsyncCleanup(self.engine.dispose)


class SyncItemsPartialWatchFanOutTests(_PartialWatchDB):
    """Regression tests: a started-but-unfinished Jellyfin/Emby play (#253)
    is recorded as completed=False, and passing it to the push fan-out marked
    the item fully watched on every other target."""

    async def _sync_one_movie(self, user_data: dict) -> tuple[set[int], object]:
        from models.collection import Collection, CollectionFile, CollectionSource
        from models.events import WatchEvent
        from models.media import Media, MediaType

        async with self.Session() as db:
            media = Media(tmdb_id=603, media_type=MediaType.movie, title="The Matrix")
            db.add(media)
            await db.flush()
            coll = Collection(user_id=1, media_id=media.id)
            db.add(coll)
            await db.flush()
            db.add(CollectionFile(
                collection_id=coll.id, connection_id=7,
                source=CollectionSource.jellyfin, source_id="jf-1",
            ))
            await db.commit()
            media_id = media.id

            new_watched_ids: set[int] = set()
            await sync.sync_items(
                items=[{
                    "Id": "jf-1",
                    "Name": "The Matrix",
                    "ProviderIds": {"Tmdb": "603"},
                    "UserData": user_data,
                }],
                media_type=MediaType.movie,
                source=CollectionSource.jellyfin,
                db=db,
                stats={"movies": 0, "episodes": 0, "skipped": 0, "errors": 0},
                user_id=1,
                connection_id=7,
                new_watched_ids=new_watched_ids,
            )

            events = (await db.execute(
                select(WatchEvent).where(WatchEvent.media_id == media_id)
            )).scalars().all()
            self.assertEqual(len(events), 1)
            return new_watched_ids, events[0]

    async def test_a_started_item_is_recorded_but_never_fanned_out(self):
        new_watched_ids, event = await self._sync_one_movie(
            {"Played": False, "PlayCount": 1, "LastPlayedDate": "2026-01-02T20:00:00.000Z"}
        )
        # Still recorded locally (Next Up and the #253 healing need it),
        # just not pushed anywhere.
        self.assertFalse(event.completed)
        self.assertEqual(new_watched_ids, set())

    async def test_a_finished_item_still_fans_out(self):
        new_watched_ids, event = await self._sync_one_movie(
            {"Played": True, "PlayCount": 1, "LastPlayedDate": "2026-01-02T20:00:00.000Z"}
        )
        self.assertTrue(event.completed)
        self.assertEqual(new_watched_ids, {event.media_id})


class SyncItemsPushBackTests(_PartialWatchDB):
    """#420: a title marked watched in Scrob before it was collected shows up
    on the server unwatched - sync_items hands it back for a push there."""

    async def _sync_movie(self, *, watched_in_scrob: bool, user_data: dict, file_known: bool = False) -> tuple[dict, int]:
        from models.collection import Collection, CollectionFile, CollectionSource
        from models.events import WatchEvent
        from models.media import Media, MediaType

        async with self.Session() as db:
            media = Media(tmdb_id=603, media_type=MediaType.movie, title="The Matrix")
            db.add(media)
            await db.flush()
            if watched_in_scrob:
                db.add(WatchEvent(
                    user_id=1, media_id=media.id, completed=True, play_count=1,
                    watched_at=datetime(2024, 5, 1, 12, 0, 0),
                ))
            if file_known:
                coll = Collection(user_id=1, media_id=media.id)
                db.add(coll)
                await db.flush()
                db.add(CollectionFile(
                    collection_id=coll.id, connection_id=7,
                    source=CollectionSource.jellyfin, source_id="jf-1",
                ))
            await db.commit()

            push_back: dict[int, str] = {}
            await sync.sync_items(
                items=[{
                    "Id": "jf-1", "Name": "The Matrix",
                    "ProviderIds": {"Tmdb": "603"}, "UserData": user_data,
                }],
                media_type=MediaType.movie,
                source=CollectionSource.jellyfin,
                db=db,
                stats={"movies": 0, "episodes": 0, "skipped": 0, "errors": 0},
                user_id=1,
                connection_id=7,
                push_back=push_back,
            )
            return push_back, media.id

    async def test_newly_collected_watched_item_is_handed_back(self):
        push_back, media_id = await self._sync_movie(watched_in_scrob=True, user_data={"Played": False})
        self.assertEqual(push_back, {media_id: "jf-1"})

    async def test_already_watched_on_the_server_is_not(self):
        push_back, _ = await self._sync_movie(
            watched_in_scrob=True,
            user_data={"Played": True, "PlayCount": 1, "LastPlayedDate": "2026-01-02T20:00:00.000Z"},
        )
        self.assertEqual(push_back, {})

    async def test_unwatched_in_scrob_is_not(self):
        push_back, _ = await self._sync_movie(watched_in_scrob=False, user_data={"Played": False})
        self.assertEqual(push_back, {})

    async def test_an_already_collected_file_is_not(self):
        push_back, _ = await self._sync_movie(
            watched_in_scrob=True, user_data={"Played": False}, file_known=True,
        )
        self.assertEqual(push_back, {})


class SyncItemsSkippedItemProgressTests(_PartialWatchDB):
    """An unmatched item that can't be stored as a stub is skipped. If it was the
    last one of a batch, the skip jumped over the batch bookkeeping and that
    whole batch never reached processed_items - the job ended below 100%."""

    async def test_skipped_item_at_a_batch_boundary_still_counts_the_batch(self):
        from models.collection import CollectionSource
        from models.media import MediaType
        from models.sync import SyncJob

        # No TMDB id and no name: unmatched, and too little to store a stub.
        items = [{"Id": f"jf-{n}", "ProviderIds": {}} for n in range(3)]
        async with self.Session() as db:
            job = SyncJob(user_id=1, source=CollectionSource.jellyfin, total_items=len(items), processed_items=0)
            db.add(job)
            await db.commit()

            stats = {"movies": 0, "episodes": 0, "skipped": 0, "errors": 0}
            with patch.object(sync, "BATCH_SIZE", 2):
                await sync.sync_items(
                    items=items,
                    media_type=MediaType.movie,
                    source=CollectionSource.jellyfin,
                    db=db,
                    stats=stats,
                    user_id=1,
                    job_id=job.id,
                    connection_id=7,
                )

            await db.refresh(job)
            self.assertEqual(stats["skipped"], 3)
            self.assertEqual(stats["errors"], 0)
            self.assertEqual((job.processed_items, job.total_items), (3, 3))


class SyncRowCountMatchesProcessedTests(_PartialWatchDB):
    """Jellyfin/Emby pulls size the job's total_items with _sync_row_count while
    sync_items counts processed_items per expanded row (#138). Sized by
    len(items) instead, a library with combined files finished above 100%
    (e.g. 49052 / 48532)."""

    async def test_job_sized_by_row_count_ends_at_its_total(self):
        from models.collection import CollectionSource
        from models.media import MediaType
        from models.sync import SyncJob

        items = [
            {"Id": "file-1", "SeriesId": "s-1", "ParentIndexNumber": 1, "IndexNumber": 1, "IndexNumberEnd": 3},
            {"Id": "file-2", "SeriesId": "s-1", "ParentIndexNumber": 1, "IndexNumber": 4},
        ]
        total = sync._sync_row_count(items, MediaType.episode, CollectionSource.jellyfin)
        async with self.Session() as db:
            job = SyncJob(user_id=1, source=CollectionSource.jellyfin, total_items=total, processed_items=0)
            db.add(job)
            await db.commit()

            await sync.sync_items(
                items=items,
                media_type=MediaType.episode,
                source=CollectionSource.jellyfin,
                db=db,
                stats={"movies": 0, "episodes": 0, "skipped": 0, "errors": 0},
                user_id=1,
                job_id=job.id,
                connection_id=7,
            )

            await db.refresh(job)
            self.assertEqual((job.processed_items, job.total_items), (4, 4))

    async def test_sync_items_leaves_the_jobs_running_total_alone(self):
        """The pull sizes total_items across every library and step, and
        processed_items accumulates across sync_items calls, so one call must
        not overwrite the total with its own row count (it ended at 10 / 4)."""
        from models.collection import CollectionSource
        from models.media import MediaType
        from models.sync import SyncJob

        items = [
            {"Id": "file-1", "SeriesId": "s-1", "ParentIndexNumber": 1, "IndexNumber": 1, "IndexNumberEnd": 3},
            {"Id": "file-2", "SeriesId": "s-1", "ParentIndexNumber": 1, "IndexNumber": 4},
        ]
        async with self.Session() as db:
            # 6 movies already processed; 6 + 4 episode rows planned in total.
            job = SyncJob(user_id=1, source=CollectionSource.jellyfin, total_items=10, processed_items=6)
            db.add(job)
            await db.commit()

            await sync.sync_items(
                items=items,
                media_type=MediaType.episode,
                source=CollectionSource.jellyfin,
                db=db,
                stats={"movies": 0, "episodes": 0, "skipped": 0, "errors": 0},
                user_id=1,
                job_id=job.id,
                connection_id=7,
            )

            await db.refresh(job)
            self.assertEqual((job.processed_items, job.total_items), (10, 10))
















class CanonicalEpisodePositionTests(unittest.TestCase):
    """#447: pull sync resolves a Jellyfin/Emby episode through its TVDB episode
    id instead of trusting the server's own season/episode numbers."""

    POSITIONS = {(100, 4562021): (2, 79)}

    def _item(self, **over):
        item = {"ParentIndexNumber": 2, "IndexNumber": 21, "ProviderIds": {"Tvdb": "4562021"}}
        item.update(over)
        return item

    def test_translates_on_an_exact_episode_id_match(self):
        self.assertEqual(sync._canonical_episode_position(
            self._item(), sync.CollectionSource.jellyfin, 100, self.POSITIONS
        ), (2, 79))

    def test_keeps_raw_numbers_without_a_tvdb_episode_id(self):
        self.assertIsNone(sync._canonical_episode_position(
            self._item(ProviderIds={"Tmdb": "5"}), sync.CollectionSource.jellyfin, 100, self.POSITIONS
        ))
        self.assertIsNone(sync._canonical_episode_position(
            self._item(ProviderIds=None), sync.CollectionSource.jellyfin, 100, self.POSITIONS
        ))

    def test_never_matches_by_numbers_or_across_series(self):
        # same raw numbers, different episode id: not the mapped episode
        self.assertIsNone(sync._canonical_episode_position(
            self._item(ProviderIds={"Tvdb": "1"}), sync.CollectionSource.jellyfin, 100, self.POSITIONS
        ))
        self.assertIsNone(sync._canonical_episode_position(
            self._item(), sync.CollectionSource.jellyfin, 200, self.POSITIONS
        ))
        self.assertIsNone(sync._canonical_episode_position(
            self._item(), sync.CollectionSource.jellyfin, None, self.POSITIONS
        ))

    def test_skips_multi_episode_files(self):
        self.assertIsNone(sync._canonical_episode_position(
            self._item(IndexNumberEnd=22), sync.CollectionSource.jellyfin, 100, self.POSITIONS
        ))

    def test_translates_plex_direct_episode_guid(self):
        item = {"Guid": [{"id": "tvdb://4562021"}]}
        self.assertEqual(sync._canonical_episode_position(
            item, sync.CollectionSource.plex, 100, self.POSITIONS
        ), (2, 79))

    def test_rejects_legacy_plex_series_guid_as_episode_identity(self):
        item = {"Guid": [{"id": "com.plexapp.agents.thetvdb://4562021/2/21"}]}
        self.assertIsNone(sync._canonical_episode_position(
            item, sync.CollectionSource.plex, 100, self.POSITIONS
        ))


class LoadPlexEpisodePositionsTests(unittest.IsolatedAsyncioTestCase):
    class _Scalars:
        def __init__(self, values):
            self.values = values

        def all(self):
            return self.values

    class _Rows:
        def __init__(self, values):
            self.values = values

        def scalars(self):
            return LoadPlexEpisodePositionsTests._Scalars(self.values)

    class _Savepoint:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

    async def test_plex_builds_missing_mapping_without_changing_display_order(self):
        db = MagicMock()
        db.execute = AsyncMock(return_value=self._Rows([]))
        db.begin_nested = MagicMock(return_value=self._Savepoint())
        item = {
            "grandparentRatingKey": "plex-show",
            "Guid": [{"id": "tvdb://4562021"}],
        }
        mapped = {(46298, 4562021): (2, 79)}

        with (
            patch.object(sync, "load_tvdb_episode_id_positions", AsyncMock(side_effect=[{}, mapped])) as load,
            patch("routers.shows.get_user_tvdb_key", AsyncMock(return_value="tvdb-key")),
            patch.object(sync, "ensure_episode_order_mapping", AsyncMock(return_value={"matched": 1})) as ensure,
        ):
            result = await sync._load_episode_tvdb_positions(
                db,
                [item],
                sync.CollectionSource.plex,
                {"plex-show": 9},
                {9: 46298},
                1,
                "tmdb-key",
            )

        self.assertEqual(result, mapped)
        self.assertEqual(load.await_count, 2)
        ensure.assert_awaited_once_with(
            db, 46298, "tmdb-key", "tvdb-key", force=False
        )

    async def test_plex_episode_with_tmdb_id_needs_no_tvdb_mapping(self):
        db = MagicMock()
        item = {
            "grandparentRatingKey": "plex-show",
            "Guid": [{"id": "tmdb://908653"}, {"id": "tvdb://4562021"}],
        }
        with patch.object(sync, "load_tvdb_episode_id_positions", AsyncMock()) as load:
            result = await sync._load_episode_tvdb_positions(
                db,
                [item],
                sync.CollectionSource.plex,
                {"plex-show": 9},
                {9: 46298},
                1,
                "tmdb-key",
            )
        self.assertEqual(result, {})
        load.assert_not_awaited()


class FoldDivergentEpisodesTests(unittest.IsolatedAsyncioTestCase):
    """#447: a divergent twin left by an earlier sync/webhook is settled before
    the sync loop, so the same episode is not collected or watched twice."""

    async def asyncSetUp(self):
        import models  # noqa: F401
        from models.base import Base
        self.engine = create_async_engine(
            "sqlite+aiosqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
        )
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        self.addAsyncCleanup(self.engine.dispose)

    def _item(self, tvdb="4562021"):
        return {"SeriesId": "jf-show", "ParentIndexNumber": 2, "IndexNumber": 21, "ProviderIds": {"Tvdb": tvdb}}

    async def _seed(self, db, *, canonical, divergent_tvdb=4562021):
        from models.base import MediaType
        from models.media import Media
        from models.show import Show
        show = Show(tmdb_id=100, title="S")
        db.add(show)
        await db.flush()
        rows = {}
        if canonical:
            rows["canonical"] = Media(tmdb_id=2300, media_type=MediaType.episode, title="c", show_id=show.id, season_number=2, episode_number=79)
        rows["divergent"] = Media(tvdb_id=divergent_tvdb, media_type=MediaType.episode, title="d", show_id=show.id, season_number=2, episode_number=21)
        db.add_all(rows.values())
        await db.flush()
        return show, rows

    def _maps(self, show, rows):
        by_ep = {(show.id, m.season_number, m.episode_number): m for m in rows.values()}
        return {"jf-show": show.id}, {show.id: 100}, by_ep

    async def test_moves_the_twin_to_the_canonical_position_when_no_canonical_row_exists(self):
        async with self.Session() as db:
            show, rows = await self._seed(db, canonical=False)
            show_map, tmdb_map, by_ep = self._maps(show, rows)
            changed, moved = await sync._fold_divergent_episodes(
                db, [self._item()], sync.CollectionSource.jellyfin,
                show_map, tmdb_map, {(100, 4562021): (2, 79)}, by_ep,
            )
            div = rows["divergent"]
            self.assertTrue(changed)
            self.assertEqual(moved, [div])
            self.assertEqual((div.season_number, div.episode_number), (2, 79))
            self.assertIs(by_ep[(show.id, 2, 79)], div)
            self.assertNotIn((show.id, 2, 21), by_ep)

    async def test_does_not_move_a_row_that_is_a_different_episode(self):
        async with self.Session() as db:
            show, rows = await self._seed(db, canonical=False, divergent_tvdb=999)
            show_map, tmdb_map, by_ep = self._maps(show, rows)
            changed, moved = await sync._fold_divergent_episodes(
                db, [self._item()], sync.CollectionSource.jellyfin,
                show_map, tmdb_map, {(100, 4562021): (2, 79)}, by_ep,
            )
            self.assertFalse(changed)
            self.assertEqual(moved, [])
            self.assertEqual(rows["divergent"].episode_number, 21)

    async def test_merges_the_twin_when_the_canonical_row_exists(self):
        async with self.Session() as db:
            show, rows = await self._seed(db, canonical=True)
            show_map, tmdb_map, by_ep = self._maps(show, rows)
            with patch.object(sync, "reconcile_divergent_episode_media", AsyncMock(return_value={"merged": 1})) as rec:
                changed, moved = await sync._fold_divergent_episodes(
                    db, [self._item()], sync.CollectionSource.jellyfin,
                    show_map, tmdb_map, {(100, 4562021): (2, 79)}, by_ep,
                )
            self.assertTrue(changed)
            self.assertEqual(moved, [])  # the canonical row is already enriched
            rec.assert_awaited_once()

    async def test_untranslated_items_are_left_alone(self):
        async with self.Session() as db:
            show, rows = await self._seed(db, canonical=False)
            show_map, tmdb_map, by_ep = self._maps(show, rows)
            changed, moved = await sync._fold_divergent_episodes(
                db, [self._item(tvdb="1")], sync.CollectionSource.jellyfin,
                show_map, tmdb_map, {(100, 4562021): (2, 79)}, by_ep,
            )
            self.assertFalse(changed)


if __name__ == "__main__":
    unittest.main()
