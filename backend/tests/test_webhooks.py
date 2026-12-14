import os
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")

from sqlalchemy.exc import IntegrityError
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.orm.exc import StaleDataError

from models.base import MediaType
from routers import webhooks
from routers.webhooks import _backfill_jellyfin_runtimes, _commit_playback_session_update, _consume_recently_pushed_watched, _ensure_collection_entry, _episode_for_progress, _get_or_open_session, _resolve_tvdb_episode_to_tmdb_position, _write_completed_events_and_filter_echoes, _write_watch_event, find_or_create_media_jellyfin, find_or_create_media_jellyfin_multi, mark_pushed_watched, parse_jellyfin_payload
from core.timeutil import utcnow


class _Scalars:
    def __init__(self, value):
        self._value = value

    def first(self):
        return self._value[0] if isinstance(self._value, list) else self._value

    def all(self):
        if isinstance(self._value, list):
            return self._value
        return [] if self._value is None else [self._value]


class _ScalarResult:
    def __init__(self, value):
        self._value = value

    def scalar_one_or_none(self):
        return self._value

    def scalars(self):
        return _Scalars(self._value)


class _FakeDB:
    """Fakes just enough of AsyncSession for _write_watch_event: every
    execute() call returns the next queued scalar_one_or_none() value, and
    add() is recorded so tests can assert whether a WatchEvent was created."""

    def __init__(self, queued_scalars):
        self._queued = list(queued_scalars)
        self.added = []
        self.executed_statements = []
        self.commits = 0

    async def execute(self, stmt):
        self.executed_statements.append(stmt)
        value = self._queued.pop(0) if self._queued else None
        return _ScalarResult(value)

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        pass

    async def commit(self):
        self.commits += 1




class WriteWatchEventDedupTests(IsolatedAsyncioTestCase):
    def setUp(self):
        webhooks._recently_pushed_watched.clear()

    async def test_first_completed_event_is_recorded(self):
        db = _FakeDB(queued_scalars=[None])  # no recent WatchEvent found
        result = await _write_watch_event(db, user_id=1, media_id=2, progress_percent=1.0, progress_seconds=120, completed=True)
        self.assertEqual(len(db.added), 1)
        self.assertTrue(result)

    async def test_completed_event_records_where_it_came_from(self):
        # #477: the history view shows which service a watch was recorded from.
        db = _FakeDB(queued_scalars=[None])
        await _write_watch_event(
            db, user_id=1, media_id=2, progress_percent=1.0, progress_seconds=120, completed=True, source="plex",
        )
        self.assertEqual(db.added[0].source, "plex")

    async def test_second_completed_event_for_same_media_within_window_is_skipped(self):
        # Simulates media.scrobble having already written a WatchEvent moments
        # ago, then media.stop firing for the same viewing. Not an echo, so
        # callers scrobbling this onward should still treat it as real (#369).
        # Even though WatchEvent is not re-added, PlaybackProgress is still deleted (#584).
        db = _FakeDB(queued_scalars=[123])  # a recent WatchEvent id is found
        result = await _write_watch_event(db, user_id=1, media_id=2, progress_percent=1.0, progress_seconds=120, completed=True)
        self.assertEqual(len(db.added), 0)
        self.assertTrue(result)
        delete_stmts = [str(s) for s in db.executed_statements if "playback_progress" in str(s).lower()]
        self.assertEqual(len(delete_stmts), 1)
        self.assertIn("DELETE FROM playback_progress", delete_stmts[0])

    async def test_duplicate_completed_event_criteria_preserves_recent_rewatches(self):
        # When duplicate WatchEvent has a known watched_at, the progress delete
        # statement includes conditions restricting deletion to progress <= completed_at.
        recent_watch = SimpleNamespace(watched_at=datetime(2026, 11, 1, 20, 0, 0), created_at=None)
        db = _FakeDB(queued_scalars=[recent_watch])
        result = await _write_watch_event(db, user_id=1, media_id=2, progress_percent=1.0, progress_seconds=120, completed=True)
        self.assertTrue(result)
        delete_stmts = [str(s) for s in db.executed_statements if "playback_progress" in str(s).lower()]
        self.assertEqual(len(delete_stmts), 1)
        self.assertIn("playback_progress.updated_at <=", delete_stmts[0].lower())

    async def test_echo_of_a_just_pushed_mark_watched_is_skipped(self):
        # Regression for #247/#251: pushing "mark watched" to Jellyfin/Emby can
        # echo straight back as a UserDataSaved webhook. The item's real watch
        # event is typically old (imported history), so the 5-minute dedup
        # above never catches it and it used to land as a brand new WatchEvent
        # stamped at push time - even though no recent duplicate is queued here.
        # #584: echo consumption still cleans up lingering PlaybackProgress.
        mark_pushed_watched(user_id=1, media_id=2)
        db = _FakeDB(queued_scalars=[None])
        result = await _write_watch_event(db, user_id=1, media_id=2, progress_percent=1.0, progress_seconds=120, completed=True)
        self.assertEqual(len(db.added), 0)
        # False here is the signal callers use to also skip scrobbling this
        # row onward to Trakt/MDBList/Simkl/Bingebase (#369).
        self.assertFalse(result)
        delete_stmts = [str(s) for s in db.executed_statements if "playback_progress" in str(s).lower()]
        self.assertEqual(len(delete_stmts), 1)
        self.assertIn("DELETE FROM playback_progress", delete_stmts[0])
        self.assertIn("playback_progress.updated_at <=", delete_stmts[0].lower())

    async def test_echo_suppression_is_scoped_to_the_pushed_user_and_media(self):
        mark_pushed_watched(user_id=1, media_id=2)
        db = _FakeDB(queued_scalars=[None, None])
        await _write_watch_event(db, user_id=1, media_id=999, progress_percent=1.0, progress_seconds=120, completed=True)
        await _write_watch_event(db, user_id=999, media_id=2, progress_percent=1.0, progress_seconds=120, completed=True)
        self.assertEqual(len(db.added), 2)

    async def test_echo_suppression_is_one_shot(self):
        # A real rewatch shortly after must not be silently swallowed too -
        # only the one echo actually expected back from the push is consumed.
        mark_pushed_watched(user_id=1, media_id=2)
        db = _FakeDB(queued_scalars=[None, None])
        await _write_watch_event(db, user_id=1, media_id=2, progress_percent=1.0, progress_seconds=120, completed=True)
        await _write_watch_event(db, user_id=1, media_id=2, progress_percent=1.0, progress_seconds=120, completed=True)
        self.assertEqual(len(db.added), 1)

    async def test_unknown_dated_dedup_branch_is_bound_by_created_at(self):
        # Regression for #355: the null-watched_at branch of this guard used
        # to have no time bound at all ("NULL >= cutoff" is never true in SQL,
        # so it matched unconditionally instead) - once a title had any
        # unknown-dated watch event, every later real rewatch reported by
        # Jellyfin/Plex/Emby was silently treated as a duplicate of it
        # forever. watched_at can't carry that bound when it's NULL, so the
        # shared dedup query (core.watch_dedup.find_duplicate_watch_event)
        # falls back to created_at via coalesce() - assert that's actually in
        # the query, not just watched_at.
        db = _FakeDB(queued_scalars=[None])
        await _write_watch_event(db, user_id=1, media_id=2, progress_percent=1.0, progress_seconds=120, completed=True)
        compiled = str(db.executed_statements[0])
        self.assertIn("coalesce(watch_events.watched_at, watch_events.created_at)", compiled)


class WriteCompletedEventsAndFilterEchoesTests(IsolatedAsyncioTestCase):
    """#369: a Jellyfin/Emby "mark played" webhook for a multi-episode file
    carries several media rows in one call - only the ones that turn out to
    be push-watched echoes should be dropped before scrobbling onward, not
    the whole batch and not none of it."""

    def setUp(self):
        webhooks._recently_pushed_watched.clear()

    async def test_filters_out_only_the_echoed_media(self):
        # media_id=2 was just pushed (an echo is expected back for it);
        # media_id=3 is a genuine, unrelated completion in the same payload.
        mark_pushed_watched(user_id=1, media_id=2)
        db = _FakeDB(queued_scalars=[None])  # only media_id=3 reaches a real query
        media_list = [SimpleNamespace(id=2), SimpleNamespace(id=3)]

        result = await _write_completed_events_and_filter_echoes(db, 1, media_list, progress_seconds=120)

        self.assertEqual([m.id for m in result], [3])
        self.assertEqual(len(db.added), 1)

    async def test_nothing_echoed_keeps_the_whole_list(self):
        db = _FakeDB(queued_scalars=[None, None])
        media_list = [SimpleNamespace(id=2), SimpleNamespace(id=3)]

        result = await _write_completed_events_and_filter_echoes(db, 1, media_list, progress_seconds=120)

        self.assertEqual([m.id for m in result], [2, 3])
        self.assertEqual(len(db.added), 2)


class _NestedTxn:
    def __init__(self, db: "_OpenSessionFakeDB"):
        self.db = db

    async def __aenter__(self):
        self.db.events.append("begin_nested")
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False  # let exceptions propagate, like a real SAVEPOINT rollback


class _OpenSessionFakeDB:
    """Fakes just enough of AsyncSession for _get_or_open_session: each
    execute() call returns the next queued scalar_one_or_none() value, add()
    is recorded (with ordering relative to begin_nested(), same regression
    guard as create_media_safely's own tests), and flush() can be made to
    raise to simulate a lost race on the session_key unique index."""

    def __init__(self, queued_scalars, flush_raises: Exception | None = None):
        self._queued = list(queued_scalars)
        self.added: list = []
        self.events: list[str] = []
        self.flush_raises = flush_raises
        self.flush_calls = 0

    async def execute(self, stmt):
        value = self._queued.pop(0) if self._queued else None
        return _ScalarResult(value)

    def add(self, obj):
        self.events.append("add")
        self.added.append(obj)

    def begin_nested(self):
        return _NestedTxn(self)

    async def flush(self):
        self.flush_calls += 1
        if self.flush_raises is not None:
            raise self.flush_raises


class GetOrOpenSessionTests(IsolatedAsyncioTestCase):
    """Regression tests for #392: two webhook events for a session that
    doesn't exist yet (e.g. Jellyfin's PlaybackStart and its first
    PlaybackProgress, sent back to back) can both SELECT nothing and both
    try to INSERT - the loser must recover instead of 500ing."""

    async def test_existing_session_is_returned_without_inserting(self):
        existing = SimpleNamespace(id=1, session_key="jellyfin:1:abc")
        db = _OpenSessionFakeDB(queued_scalars=[existing])

        session = await _get_or_open_session(db, "jellyfin:1:abc", "jellyfin", 1, 2)

        self.assertIs(session, existing)
        self.assertEqual(db.added, [])
        self.assertEqual(db.events, [])

    async def test_creates_session_when_none_exists(self):
        db = _OpenSessionFakeDB(queued_scalars=[None])

        session = await _get_or_open_session(db, "jellyfin:1:abc", "jellyfin", 1, 2)

        self.assertEqual(session.session_key, "jellyfin:1:abc")
        self.assertIn(session, db.added)
        # add() must happen *after* the savepoint is entered - see
        # _OpenSessionFakeDB and create_media_safely's matching comment.
        self.assertEqual(db.events, ["begin_nested", "add"])

    async def test_lost_race_returns_the_winners_row(self):
        winner = SimpleNamespace(id=7, session_key="jellyfin:1:abc")
        db = _OpenSessionFakeDB(
            queued_scalars=[None, winner],  # first SELECT: none; re-select after conflict: winner
            flush_raises=IntegrityError("stmt", {}, Exception("duplicate key")),
        )

        session = await _get_or_open_session(db, "jellyfin:1:abc", "jellyfin", 1, 2)

        self.assertIs(session, winner)
        self.assertEqual(db.events, ["begin_nested", "add"])

    async def test_integrity_error_with_no_existing_row_reraises(self):
        db = _OpenSessionFakeDB(
            queued_scalars=[None, None],
            flush_raises=IntegrityError("stmt", {}, Exception("duplicate key")),
        )

        with self.assertRaises(IntegrityError):
            await _get_or_open_session(db, "jellyfin:1:abc", "jellyfin", 1, 2)






class _CollectionIdResult:
    def __init__(self, value):
        self._value = value

    def scalar_one(self):
        return self._value


class _FirstResult:
    def __init__(self, row):
        self._row = row

    def first(self):
        return self._row


class _EnsureCollectionFakeDB:
    """Routes _ensure_collection_entry's queries by SQL text and captures the
    collection_files insert so tests can inspect its bound connection_id."""

    def __init__(self, *, connection_exists: bool, file_exists: bool = False):
        self._connection_exists = connection_exists
        self._file_exists = file_exists
        self.collection_file_insert = None

    async def execute(self, stmt):
        sql = str(stmt)
        if "media_server_connections" in sql:
            return _ScalarResult(1 if self._connection_exists else None)
        if sql.startswith("SELECT") and "FROM collections" in sql:
            return _CollectionIdResult(7)
        if sql.startswith("SELECT") and "FROM collection_files" in sql:
            return _FirstResult((1,) if self._file_exists else None)
        if "collection_files" in sql:
            self.collection_file_insert = stmt
        return _ScalarResult(None)

    async def flush(self):
        pass


class EnsureCollectionEntryConnectionGuardTests(IsolatedAsyncioTestCase):
    """#339: collection_files.connection_id is FK'd to media_server_connections.
    A scrobble webhook passes a ScrobbleConnection id (different table/sequence)
    - _ensure_collection_entry must store NULL, not let the INSERT FK-crash and
    roll back the whole webhook (losing the watch event + stuck Now Playing)."""

    def _bound_connection_id(self, stmt):
        from sqlalchemy.dialects import postgresql
        return stmt.compile(dialect=postgresql.dialect()).params.get("connection_id")

    async def test_unknown_connection_id_is_stored_as_null(self):
        from models.base import CollectionSource
        db = _EnsureCollectionFakeDB(connection_exists=False)
        await _ensure_collection_entry(
            db, user_id=1, media_id=2, source=CollectionSource.plex,
            source_id="521136", quality=None, connection_id=999,
        )
        self.assertIsNotNone(db.collection_file_insert)
        self.assertIsNone(self._bound_connection_id(db.collection_file_insert))

    async def test_real_connection_id_is_kept(self):
        db = _EnsureCollectionFakeDB(connection_exists=True)
        from models.base import CollectionSource
        await _ensure_collection_entry(
            db, user_id=1, media_id=2, source=CollectionSource.plex,
            source_id="521136", quality=None, connection_id=5,
        )
        self.assertEqual(self._bound_connection_id(db.collection_file_insert), 5)

    async def test_none_connection_id_skips_the_lookup(self):
        db = _EnsureCollectionFakeDB(connection_exists=False)
        from models.base import CollectionSource
        await _ensure_collection_entry(
            db, user_id=1, media_id=2, source=CollectionSource.plex,
            source_id="521136", quality=None, connection_id=None,
        )
        self.assertIsNone(self._bound_connection_id(db.collection_file_insert))


class EnsureCollectionEntryCreatedFlagTests(IsolatedAsyncioTestCase):
    """#420: the return value tells library.new handlers whether the item is new to the source."""

    async def _call(self, *, file_exists: bool) -> bool:
        from models.base import CollectionSource
        db = _EnsureCollectionFakeDB(connection_exists=True, file_exists=file_exists)
        return await _ensure_collection_entry(
            db, user_id=1, media_id=2, source=CollectionSource.plex,
            source_id="521136", quality=None, connection_id=5,
        )

    async def test_new_file_returns_true(self):
        self.assertTrue(await self._call(file_exists=False))

    async def test_existing_file_returns_false(self):
        self.assertFalse(await self._call(file_exists=True))




class ConsumeRecentlyPushedWatchedTests(unittest.TestCase):
    def setUp(self):
        webhooks._recently_pushed_watched.clear()

    def test_unmarked_media_is_not_consumed(self):
        self.assertFalse(_consume_recently_pushed_watched(user_id=1, media_id=2))

    def test_marked_media_is_consumed_once(self):
        mark_pushed_watched(user_id=1, media_id=2)
        self.assertTrue(_consume_recently_pushed_watched(user_id=1, media_id=2))
        self.assertFalse(_consume_recently_pushed_watched(user_id=1, media_id=2))

    def test_expired_marker_is_not_consumed(self):
        import datetime
        mark_pushed_watched(user_id=1, media_id=2)
        webhooks._recently_pushed_watched[(1, 2)][0] = utcnow() - webhooks._PUSHED_WATCHED_TTL - datetime.timedelta(seconds=1)
        self.assertFalse(_consume_recently_pushed_watched(user_id=1, media_id=2))

    def test_two_pending_pushes_each_consume_their_own_echo(self):
        # A user pushing the same item to two Jellyfin/Emby connections at
        # once expects two echoes back - the second shouldn't be treated as
        # an unexpected duplicate just because the first already consumed.
        mark_pushed_watched(user_id=1, media_id=2)
        mark_pushed_watched(user_id=1, media_id=2)
        self.assertTrue(_consume_recently_pushed_watched(user_id=1, media_id=2))
        self.assertTrue(_consume_recently_pushed_watched(user_id=1, media_id=2))
        self.assertFalse(_consume_recently_pushed_watched(user_id=1, media_id=2))


class ParseJellyfinPayloadEmbyEventFieldTests(unittest.TestCase):
    """Regression test for #160: Emby doesn't send NotificationType at all -
    its webhooks report the event under "Event" (dotted, lowercase names like
    "playback.stop"), which used to be read from the wrong key entirely,
    silently no-oping every inbound Emby webhook."""

    def test_reads_notification_type_from_emby_event_field(self):
        payload = {
            "Event": "playback.stop",
            "Item": {
                "Id": "test1",
                "Name": "Supergirl",
                "Type": "Movie",
                "ProductionYear": 2026,
                "RunTimeTicks": 64800000000,
                "ProviderIds": {"Tmdb": "1081003"},
            },
            "Session": {
                "Id": "testsession1",
                "UserName": "arne",
                "PlayState": {"PositionTicks": 61560000000, "IsPaused": False},
            },
        }
        data = parse_jellyfin_payload(payload)
        self.assertIsNotNone(data)
        self.assertEqual(data["notification_type"], "playback.stop")
        self.assertEqual(data["title"], "Supergirl")

    def test_notification_type_still_prefers_pascal_case_field(self):
        payload = {
            "NotificationType": "PlaybackStop",
            "Event": "playback.stop",
            "Item": {"Id": "test1", "Name": "Supergirl", "Type": "Movie"},
        }
        data = parse_jellyfin_payload(payload)
        self.assertEqual(data["notification_type"], "PlaybackStop")


class ParseJellyfinPayloadNestedEpisodeSeriesNameTests(unittest.TestCase):
    """Regression test for #192: Emby's native webhook notifications use this
    nested Item/Session shape and don't reliably populate SeriesProviderIds
    for an episode the way Jellyfin's "send all properties" plugin does.
    Without a series_name fallback here (mirroring the flat-format branch,
    which already has one), find_or_create_media_jellyfin can never resolve
    show linkage - Now Playing then shows the bare episode title with no
    poster instead of the series."""

    def test_nested_episode_payload_includes_series_name_fallback(self):
        payload = {
            "Event": "playback.start",
            "Item": {
                "Id": "ep1",
                "Name": "Aquamom",
                "Type": "Episode",
                "SeriesName": "Entourage",
                "ParentIndexNumber": 3,
                "IndexNumber": 1,
                "ProviderIds": {"Tmdb": "1081099"},
                # SeriesProviderIds deliberately absent - this is the exact gap.
            },
            "Session": {"Id": "sess1", "UserName": "arne", "PlayState": {}},
        }
        data = parse_jellyfin_payload(payload)
        self.assertIsNotNone(data)
        self.assertIsNone(data["series_tmdb_id"])
        self.assertEqual(data["series_name"], "Entourage")

    def test_nested_movie_payload_has_no_series_name(self):
        # A movie item has no SeriesName field at all - must not crash or
        # fabricate a value.
        payload = {
            "Event": "playback.start",
            "Item": {"Id": "m1", "Name": "Inception", "Type": "Movie"},
            "Session": {"Id": "sess1", "PlayState": {}},
        }
        data = parse_jellyfin_payload(payload)
        self.assertIsNone(data["series_name"])


class ParseJellyfinPayloadPlayedToCompletionTests(unittest.TestCase):
    """Regression tests for #206: on auto-play, Emby resets Session.PlayState
    to the next episode before firing the "playback.stop" event for the one
    that just finished, so PositionTicks/RunTimeTicks there read 0 - a
    genuinely completed episode looked like a <5% no-op stop and was silently
    dropped. PlaybackInfo carries this event's own authoritative position and
    PlayedToCompletion flag; the flat plugin format exposes the same flag as
    its own top-level property."""

    def test_nested_format_falls_back_to_playback_info_position(self):
        payload = {
            "Event": "playback.stop",
            "Item": {"Id": "ep1", "Name": "Finale", "Type": "Episode", "RunTimeTicks": 10_000_000},
            # Session.PlayState already reset for the auto-playing next episode.
            "Session": {"Id": "sess1", "PlayState": {"PositionTicks": 0}},
            "PlaybackInfo": {"PositionTicks": 10_000_000, "PlayedToCompletion": True},
        }
        data = parse_jellyfin_payload(payload)
        self.assertEqual(data["progress_percent"], 1.0)
        self.assertTrue(data["played_to_completion"])

    def test_nested_format_prefers_session_position_when_present(self):
        # A normal (non-auto-play) stop still has a real Session position -
        # PlaybackInfo must not override a legitimate in-progress stop.
        payload = {
            "Event": "playback.stop",
            "Item": {"Id": "ep1", "Name": "Ep", "Type": "Episode", "RunTimeTicks": 10_000_000},
            "Session": {"Id": "sess1", "PlayState": {"PositionTicks": 3_000_000}},
            "PlaybackInfo": {"PositionTicks": 10_000_000, "PlayedToCompletion": True},
        }
        data = parse_jellyfin_payload(payload)
        self.assertEqual(data["progress_percent"], 0.3)

    def test_nested_format_defaults_played_to_completion_false(self):
        payload = {
            "Event": "playback.stop",
            "Item": {"Id": "ep1", "Name": "Ep", "Type": "Episode"},
            "Session": {"Id": "sess1", "PlayState": {}},
        }
        data = parse_jellyfin_payload(payload)
        self.assertFalse(data["played_to_completion"])

    def test_flat_format_reads_played_to_completion(self):
        payload = {
            "NotificationType": "PlaybackStop",
            "ItemType": "Episode",
            "PlayedToCompletion": True,
        }
        data = parse_jellyfin_payload(payload)
        self.assertTrue(data["played_to_completion"])

    def test_flat_format_defaults_played_to_completion_false(self):
        payload = {"NotificationType": "PlaybackStop", "ItemType": "Episode"}
        data = parse_jellyfin_payload(payload)
        self.assertFalse(data["played_to_completion"])


class ParseJellyfinFlatPayloadSeasonZeroTests(unittest.TestCase):
    """Regression test for #132: a Season 0 (specials) episode has
    SeasonNumber: 0 in the flat webhook payload, which a falsy check like
    `payload.get("SeasonNumber") or None` incorrectly coerces to None."""

    def test_season_zero_is_preserved_not_coerced_to_none(self):
        payload = {
            "NotificationType": "PlaybackStart",
            "ItemType": "Episode",
            "ItemId": "abc123",
            "Name": "Behind the Scenes",
            "SeriesName": "Some Show",
            "SeasonNumber": 0,
            "EpisodeNumber": 1,
            "Provider_tmdb": "999",
        }
        data = parse_jellyfin_payload(payload)
        self.assertIsNotNone(data)
        self.assertEqual(data["season_number"], 0)

    def test_movie_has_no_season_number(self):
        payload = {
            "NotificationType": "PlaybackStart",
            "ItemType": "Movie",
            "ItemId": "xyz",
            "Name": "A Movie",
        }
        data = parse_jellyfin_payload(payload)
        self.assertIsNone(data["season_number"])


class ParseJellyfinUserDataSavedPayloadTests(unittest.TestCase):
    """Regression test for #69: Jellyfin's official Webhook plugin has no
    "MarkPlayed" event — manually toggling watched/unwatched raises
    UserDataSaved with SaveReason=TogglePlayed instead. The parser must
    surface both fields so the handler can tell a real toggle apart from
    the same notification firing on every playback tick/rating/favorite."""

    def test_extracts_played_and_save_reason_on_manual_toggle(self):
        payload = {
            "NotificationType": "UserDataSaved",
            "ItemType": "Episode",
            "ItemId": "abc123",
            "Name": "Pilot",
            "SeriesName": "Some Show",
            "SeasonNumber": 1,
            "EpisodeNumber": 1,
            "Provider_tmdb": "999",
            "SaveReason": "TogglePlayed",
            "Played": True,
        }
        data = parse_jellyfin_payload(payload)
        self.assertIsNotNone(data)
        self.assertEqual(data["save_reason"], "TogglePlayed")
        self.assertIs(data["played"], True)

    def test_extracts_played_false_for_unwatch_toggle(self):
        payload = {
            "NotificationType": "UserDataSaved",
            "ItemType": "Movie",
            "ItemId": "xyz",
            "Name": "A Movie",
            "SaveReason": "TogglePlayed",
            "Played": False,
        }
        data = parse_jellyfin_payload(payload)
        self.assertEqual(data["save_reason"], "TogglePlayed")
        self.assertIs(data["played"], False)

    def test_still_parses_non_toggle_save_reasons(self):
        # UserDataSaved also fires for playback progress, ratings, favorites,
        # etc. — the handler (not the parser) is responsible for ignoring
        # those via save_reason, so parsing itself must not drop them.
        payload = {
            "NotificationType": "UserDataSaved",
            "ItemType": "Movie",
            "ItemId": "xyz",
            "Name": "A Movie",
            "SaveReason": "PlaybackProgress",
            "Played": False,
        }
        data = parse_jellyfin_payload(payload)
        self.assertEqual(data["save_reason"], "PlaybackProgress")


class ParseJellyfinMultiEpisodePayloadTests(unittest.TestCase):
    """Regression tests for #138 follow-up: Jellyfin can mux several episodes
    into one file and fire a single webhook event for it, exposing the span
    via IndexNumber/IndexNumberEnd on the nested-format Item."""

    def test_nested_format_extracts_index_number_end(self):
        payload = {
            "NotificationType": "MarkPlayed",
            "Item": {"Type": "Episode", "Id": "abc", "Name": "Ep 1-2", "IndexNumber": 1, "IndexNumberEnd": 2},
            "Session": {},
        }
        data = parse_jellyfin_payload(payload)
        self.assertEqual(data["episode_number"], 1)
        self.assertEqual(data["episode_number_end"], 2)

    def test_nested_format_single_episode_has_no_end(self):
        payload = {
            "NotificationType": "MarkPlayed",
            "Item": {"Type": "Episode", "Id": "abc", "Name": "Ep 1", "IndexNumber": 1},
            "Session": {},
        }
        data = parse_jellyfin_payload(payload)
        self.assertIsNone(data["episode_number_end"])

    def test_flat_format_extracts_episode_number_end(self):
        # "Send all properties" - the setup this repo's README documents,
        # since custom templates produce invalid JSON - includes
        # EpisodeNumberEnd alongside EpisodeNumber for a combined file.
        # Confirmed against a live payload while diagnosing #138 follow-up.
        payload = {
            "NotificationType": "PlaybackStart",
            "ItemType": "Episode",
            "ItemId": "abc",
            "SeasonNumber": 1,
            "EpisodeNumber": 1,
            "EpisodeNumberEnd": 2,
        }
        data = parse_jellyfin_payload(payload)
        self.assertEqual(data["episode_number_end"], 2)

    def test_flat_format_end_is_none_when_absent(self):
        # A normal single-episode file has no EpisodeNumberEnd key at all.
        payload = {
            "NotificationType": "MarkPlayed",
            "ItemType": "Episode",
            "ItemId": "abc",
            "SeasonNumber": 1,
            "EpisodeNumber": 1,
        }
        data = parse_jellyfin_payload(payload)
        self.assertIsNone(data["episode_number_end"])


class ParseJellyfinSeriesYearTests(unittest.TestCase):
    """#373: the flat plugin sets Year to the series' production year on an
    episode payload - carried as series_year so _resolve_show_for_episode can
    pick between two shows that share a title."""

    def test_flat_episode_carries_the_series_year(self):
        data = parse_jellyfin_payload({
            "NotificationType": "PlaybackStop", "ItemType": "Episode",
            "Name": "The Holy Trinity", "SeriesName": "The Grand Tour",
            "Year": 2026, "SeasonNumber": 1, "EpisodeNumber": 1,
        })
        self.assertEqual(data["series_year"], 2026)

    def test_flat_movie_has_no_series_year(self):
        data = parse_jellyfin_payload({
            "NotificationType": "PlaybackStop", "ItemType": "Movie",
            "Name": "The Matrix", "Year": 1999,
        })
        self.assertIsNone(data["series_year"])

    def test_nested_episode_has_no_series_year(self):
        # item.ProductionYear there is the episode's year, not the series'.
        data = parse_jellyfin_payload({
            "Event": "playback.stop",
            "Item": {"Id": "ep1", "Name": "Ep", "Type": "Episode", "ProductionYear": 2026},
            "Session": {"Id": "s", "PlayState": {}},
        })
        self.assertIsNone(data["series_year"])


class PickShowByYearTests(unittest.TestCase):
    """#373: from same-title Show candidates, pick the one matching the
    payload's series year (within a year), else fall back to the first."""

    def _show(self, tmdb_id, first_air_date):
        return SimpleNamespace(tmdb_id=tmdb_id, first_air_date=first_air_date)

    def test_single_candidate_is_returned_as_is(self):
        s = self._show(1, "2016-01-01")
        self.assertIs(webhooks._pick_show_by_year([s], 2020), s)

    def test_no_year_returns_the_first(self):
        a, b = self._show(1, "2016"), self._show(2, "2026")
        self.assertIs(webhooks._pick_show_by_year([a, b], None), a)

    def test_year_within_one_matches(self):
        a, b = self._show(1, "2016-05-13"), self._show(2, "2025-12-31")
        self.assertIs(webhooks._pick_show_by_year([a, b], 2026), b)

    def test_no_match_falls_back_to_the_first(self):
        a, b = self._show(1, "2016"), self._show(2, "2018")
        self.assertIs(webhooks._pick_show_by_year([a, b], 2030), a)

    def test_empty_is_none(self):
        self.assertIsNone(webhooks._pick_show_by_year([], 2020))


class ResolveShowForEpisodeYearTests(IsolatedAsyncioTestCase):
    """#373: an episode of a show whose title collides with another show's
    (a remake/reboot) was attributed to whichever row came back first."""

    def _db(self, shows):
        async def execute(_stmt):
            return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: list(shows)))
        return SimpleNamespace(execute=execute)

    def _data(self, **over):
        d = {
            "media_type": "episode", "series_name": "The Grand Tour",
            "series_year": 2026, "series_tmdb_id": None,
        }
        d.update(over)
        return d

    async def test_local_year_match_wins_over_the_first_row(self):
        old = SimpleNamespace(id=1, tmdb_id=67557, first_air_date="2016-05-13")
        new = SimpleNamespace(id=2, tmdb_id=329471, first_air_date="2026-01-01")
        created = SimpleNamespace(id=2, tmdb_id=329471)
        with patch("routers.webhooks._find_or_create_show", AsyncMock(return_value=created)) as find_show:
            show, series_tmdb_id = await webhooks._resolve_show_for_episode(self._data(), self._db([old, new]))
        self.assertEqual(series_tmdb_id, 329471)
        self.assertIs(show, created)
        self.assertEqual(find_show.await_args.args[1], 329471)

    async def test_no_series_year_keeps_the_first_row(self):
        old = SimpleNamespace(id=1, tmdb_id=67557, first_air_date="2016-05-13")
        new = SimpleNamespace(id=2, tmdb_id=329471, first_air_date="2026-01-01")
        with patch("routers.webhooks._find_or_create_show",
                   AsyncMock(return_value=SimpleNamespace(id=1, tmdb_id=67557))):
            _, series_tmdb_id = await webhooks._resolve_show_for_episode(
                self._data(series_year=None), self._db([old, new])
            )
        self.assertEqual(series_tmdb_id, 67557)

    async def test_tmdb_search_fallback_is_year_scoped_first(self):
        search = AsyncMock(return_value={"results": [{"id": 329471}]})
        with patch("routers.webhooks.tmdb.search_shows", search), \
             patch("routers.webhooks._find_or_create_show",
                   AsyncMock(return_value=SimpleNamespace(id=9, tmdb_id=329471))):
            _, series_tmdb_id = await webhooks._resolve_show_for_episode(self._data(), self._db([]))
        self.assertEqual(series_tmdb_id, 329471)
        self.assertEqual(search.await_args_list[0].kwargs.get("year"), 2026)


class FindOrCreateMediaJellyfinMultiTests(IsolatedAsyncioTestCase):
    """Regression tests for #138 follow-up (bittom's comment): scrobbling a
    combined multi-episode file previously only ever marked the first
    episode watched. find_or_create_media_jellyfin_multi is the piece that
    expands one webhook event into a resolve-per-episode call."""

    def _base_data(self, **overrides):
        data = {
            "media_type": "episode",
            "jellyfin_id": "file-1",
            "title": "Ep 1-2",
            "season_number": 1,
            "episode_number": 1,
            "episode_number_end": None,
            "tmdb_id": None,
            "series_tmdb_id": None,
        }
        data.update(overrides)
        return data

    async def test_single_episode_resolves_once(self):
        fake_media = object()
        mock_resolver = AsyncMock(return_value=fake_media)
        with patch("routers.webhooks.find_or_create_media_jellyfin", mock_resolver):
            result = await find_or_create_media_jellyfin_multi(self._base_data(), db=None)

        self.assertEqual(result, [fake_media])
        mock_resolver.assert_awaited_once()

    async def test_combined_span_resolves_one_call_per_episode(self):
        seen_episode_numbers = []

        async def fake_resolver(data, db, api_key=None, user_id=None):
            seen_episode_numbers.append(data["episode_number"])
            return object()

        mock_resolver = AsyncMock(side_effect=fake_resolver)
        data = self._base_data(episode_number=1, episode_number_end=3)
        with patch("routers.webhooks.find_or_create_media_jellyfin", mock_resolver):
            result = await find_or_create_media_jellyfin_multi(data, db=None)

        self.assertEqual(seen_episode_numbers, [1, 2, 3])
        self.assertEqual(len(result), 3)
        # The original event payload must be untouched for any other caller.
        self.assertEqual(data["episode_number"], 1)

    async def test_equal_start_and_end_resolves_once(self):
        mock_resolver = AsyncMock(return_value=object())
        data = self._base_data(episode_number=4, episode_number_end=4)
        with patch("routers.webhooks.find_or_create_media_jellyfin", mock_resolver):
            await find_or_create_media_jellyfin_multi(data, db=None)

        mock_resolver.assert_awaited_once()

    async def test_movie_never_expands_even_with_an_end_value(self):
        mock_resolver = AsyncMock(return_value=object())
        data = self._base_data(media_type="movie", episode_number=None, episode_number_end=2)
        with patch("routers.webhooks.find_or_create_media_jellyfin", mock_resolver):
            await find_or_create_media_jellyfin_multi(data, db=None)

        mock_resolver.assert_awaited_once()

    async def test_unresolvable_sub_episode_is_skipped_not_fatal(self):
        # One episode in the span can't be identified (e.g. TMDB lookup
        # failed for just that one) — the rest of the span must still land.
        async def fake_resolver(data, db, api_key=None, user_id=None):
            return None if data["episode_number"] == 2 else object()

        mock_resolver = AsyncMock(side_effect=fake_resolver)
        data = self._base_data(episode_number=1, episode_number_end=3)
        with patch("routers.webhooks.find_or_create_media_jellyfin", mock_resolver):
            result = await find_or_create_media_jellyfin_multi(data, db=None)

        self.assertEqual(len(result), 2)


class _FastPathScalars:
    def __init__(self, item):
        self._item = item

    def first(self):
        return self._item


class _FastPathResult:
    def __init__(self, item):
        self._item = item

    def scalars(self):
        return _FastPathScalars(self._item)


class _FastPathDB:
    """Fakes just enough of AsyncSession for find_or_create_media_jellyfin's
    CollectionFile fast-path query: a single execute() returning the queued
    Media match (or None)."""

    def __init__(self, media):
        self._media = media

    async def execute(self, stmt):
        return _FastPathResult(self._media)


class FindOrCreateMediaJellyfinBackfillShowLinkageTests(IsolatedAsyncioTestCase):
    """Regression tests for #192 follow-up: the CollectionFile fast-path match
    in find_or_create_media_jellyfin returned an existing episode Media row
    as-is even when it was missing show_id (e.g. synced/created before the
    series_name/CollectionSource.emby fixes existed, or because show
    resolution simply failed the first time). Since this fast path is hit on
    every subsequent webhook for an already-synced item, an unlinked episode
    stayed unlinked forever - Now Playing kept showing the bare episode title
    instead of the series - unless something backfills show_id here too, the
    same way the slower TMDB-ID match path a few lines down already did."""

    def _episode_data(self, **overrides):
        data = {
            "media_type": "episode",
            "jellyfin_id": "file-1",
            "title": "Ep 1",
            "series_name": "Entourage",
            "season_number": 1,
            "episode_number": 1,
            "tmdb_id": None,
            "series_tmdb_id": None,
        }
        data.update(overrides)
        return data

    async def test_fast_path_backfills_missing_show_id(self):
        episode = SimpleNamespace(id=99, media_type=MediaType.episode, show_id=None)
        show = SimpleNamespace(id=42, tvdb_id=None)
        db = _FastPathDB(episode)

        with patch("routers.webhooks._resolve_show_for_episode", AsyncMock(return_value=(show, 555))), \
             patch("routers.webhooks._resolve_tvdb_fallback", AsyncMock(return_value=(None, None, None))), \
             patch("routers.webhooks.enrich_media", AsyncMock()) as enrich_mock:
            result = await find_or_create_media_jellyfin(self._episode_data(), db, api_key="key")

        self.assertIs(result, episode)
        self.assertEqual(episode.show_id, 42)
        enrich_mock.assert_awaited_once()

    async def test_fast_path_leaves_already_linked_episode_untouched(self):
        episode = SimpleNamespace(id=100, media_type=MediaType.episode, show_id=7)
        db = _FastPathDB(episode)

        with patch("routers.webhooks._resolve_show_for_episode", AsyncMock()) as resolve_mock, \
             patch("routers.webhooks.enrich_media", AsyncMock()) as enrich_mock:
            result = await find_or_create_media_jellyfin(self._episode_data(), db, api_key="key")

        self.assertIs(result, episode)
        resolve_mock.assert_not_awaited()
        enrich_mock.assert_not_awaited()

    async def test_fast_path_show_resolution_failure_still_returns_media(self):
        # Show couldn't be resolved this time either (e.g. TMDB down) - must
        # still return the existing media match rather than losing it.
        episode = SimpleNamespace(id=101, media_type=MediaType.episode, show_id=None)
        db = _FastPathDB(episode)

        with patch("routers.webhooks._resolve_show_for_episode", AsyncMock(return_value=(None, None))), \
             patch("routers.webhooks.enrich_media", AsyncMock()) as enrich_mock:
            result = await find_or_create_media_jellyfin(self._episode_data(), db, api_key="key")

        self.assertIs(result, episode)
        self.assertIsNone(episode.show_id)
        enrich_mock.assert_not_awaited()


class _QueuedResultDB:
    """Fakes AsyncSession.execute() as a queue of .scalars().first()-style
    results, popped in call order."""

    def __init__(self, media_results):
        self._queue = list(media_results)

    async def execute(self, stmt):
        return _FastPathResult(self._queue.pop(0) if self._queue else None)


class ResolveTvdbEpisodeToTmdbPositionTests(IsolatedAsyncioTestCase):
    """#162: resolves a Jellyfin-reported TVDB-native (season, episode)
    position to the canonical TMDB one, computing/caching the mapping for
    just that season on demand when it isn't known yet."""

    def _show(self):
        return SimpleNamespace(id=9, tmdb_id=100, tvdb_id=389597)

    async def test_returns_none_without_tvdb_id_or_keys(self):
        db = AsyncMock()
        show_no_tvdb = SimpleNamespace(id=9, tmdb_id=100, tvdb_id=None)
        result = await _resolve_tvdb_episode_to_tmdb_position(db, show_no_tvdb, 2, 1, "tmdb-key", "tvdb-key")
        self.assertIsNone(result)
        db.execute.assert_not_awaited()

        result = await _resolve_tvdb_episode_to_tmdb_position(db, self._show(), 2, 1, "tmdb-key", None)
        self.assertIsNone(result)

    async def test_uses_an_existing_mapping_without_recomputing(self):
        db = AsyncMock()
        mapping = SimpleNamespace(tmdb_season_number=1, tmdb_episode_number=25)
        with (
            patch("routers.webhooks.get_mapping_by_tvdb_position", AsyncMock(return_value=mapping)),
            patch("routers.webhooks.ensure_episode_order_mapping_for_season", AsyncMock()) as compute_mock,
        ):
            result = await _resolve_tvdb_episode_to_tmdb_position(db, self._show(), 2, 1, "tmdb-key", "tvdb-key")
        self.assertEqual(result, (1, 25))
        compute_mock.assert_not_awaited()

    async def test_computes_on_demand_and_reconciles_when_no_mapping_exists_yet(self):
        db = AsyncMock()
        new_mapping = SimpleNamespace(
            tmdb_season_number=1, tmdb_episode_number=25, tvdb_season_number=2, tvdb_episode_number=1,
        )
        show = self._show()
        with (
            patch("routers.webhooks.get_mapping_by_tvdb_position", AsyncMock(return_value=None)),
            patch("routers.webhooks.ensure_episode_order_mapping_for_season", AsyncMock(return_value=[new_mapping])),
            patch("routers.webhooks.reconcile_divergent_episode_media", AsyncMock()) as reconcile_mock,
        ):
            result = await _resolve_tvdb_episode_to_tmdb_position(db, show, 2, 1, "tmdb-key", "tvdb-key")
        self.assertEqual(result, (1, 25))
        reconcile_mock.assert_awaited_once_with(db, show, season_number=2)

    async def test_returns_none_when_genuinely_unmapped(self):
        # Real TVDB-only content (#101) - must fall through cleanly, not force a match.
        db = AsyncMock()
        with (
            patch("routers.webhooks.get_mapping_by_tvdb_position", AsyncMock(return_value=None)),
            patch("routers.webhooks.ensure_episode_order_mapping_for_season", AsyncMock(return_value=[])),
        ):
            result = await _resolve_tvdb_episode_to_tmdb_position(db, self._show(), 2, 1, "tmdb-key", "tvdb-key")
        self.assertIsNone(result)

    async def test_swallows_exceptions_and_returns_none(self):
        db = AsyncMock()
        with patch("routers.webhooks.get_mapping_by_tvdb_position", AsyncMock(side_effect=RuntimeError("boom"))):
            result = await _resolve_tvdb_episode_to_tmdb_position(db, self._show(), 2, 1, "tmdb-key", "tvdb-key")
        self.assertIsNone(result)




class FindOrCreateMediaJellyfinTvdbTranslationTests(IsolatedAsyncioTestCase):
    """#162: find_or_create_media_jellyfin must match/create the episode at
    its canonical TMDB position when one can be resolved, not Jellyfin's raw
    (potentially TVDB-native) SeasonNumber/EpisodeNumber."""

    def _episode_data(self, **overrides):
        data = {
            "media_type": "episode",
            "jellyfin_id": None,  # skip the CollectionFile fast path
            "title": "Ep 1",
            "series_name": "Jujutsu Kaisen",
            "season_number": 2,
            "episode_number": 1,
            "tmdb_id": None,
            "series_tmdb_id": None,
        }
        data.update(overrides)
        return data

    async def test_translated_position_is_used_for_the_media_match(self):
        show = SimpleNamespace(id=9, tmdb_id=100, tvdb_id=389597)
        found_media = SimpleNamespace(id=1, media_type=MediaType.episode, show_id=9, season_number=1, episode_number=25)
        data = self._episode_data()
        db = _QueuedResultDB([found_media])  # step 3's match, at the translated position

        with (
            patch("routers.webhooks._resolve_show_for_episode", AsyncMock(return_value=(show, 100))),
            patch("routers.webhooks._resolve_tvdb_fallback", AsyncMock(return_value=(389597, "tvdb-key", "en"))),
            patch("routers.webhooks._resolve_tvdb_episode_to_tmdb_position", AsyncMock(return_value=(1, 25))),
        ):
            result = await find_or_create_media_jellyfin(data, db, api_key="tmdb-key")

        self.assertIs(result, found_media)
        # The raw TVDB-native numbers Jellyfin sent must have been replaced
        # with the canonical TMDB position before the match/create step.
        self.assertEqual(data["season_number"], 1)
        self.assertEqual(data["episode_number"], 25)

    async def test_unresolvable_position_falls_through_to_raw_numbers_unchanged(self):
        show = SimpleNamespace(id=9, tmdb_id=100, tvdb_id=None)
        found_media = SimpleNamespace(id=1, media_type=MediaType.episode, show_id=9, season_number=2, episode_number=1)
        data = self._episode_data()
        db = _QueuedResultDB([found_media])

        with (
            patch("routers.webhooks._resolve_show_for_episode", AsyncMock(return_value=(show, 100))),
            patch("routers.webhooks._resolve_tvdb_fallback", AsyncMock(return_value=(None, None, None))),
            patch("routers.webhooks._resolve_tvdb_episode_to_tmdb_position", AsyncMock(return_value=None)) as resolve_mock,
        ):
            result = await find_or_create_media_jellyfin(data, db, api_key="tmdb-key")

        self.assertIs(result, found_media)
        self.assertEqual(data["season_number"], 2)
        self.assertEqual(data["episode_number"], 1)
        resolve_mock.assert_awaited_once()


class _FakeSessionCommitDB:
    """Fakes just enough of AsyncSession for _commit_playback_session_update:
    commit() either succeeds or raises a queued exception; rollback() is
    recorded so tests can assert it was called to recover the session."""

    def __init__(self, commit_side_effect=None):
        self._commit_side_effect = commit_side_effect
        self.rollback_called = False
        self.refreshed = []

    async def commit(self):
        if self._commit_side_effect:
            raise self._commit_side_effect

    async def rollback(self):
        self.rollback_called = True

    async def refresh(self, obj):
        if isinstance(obj, Exception):
            raise obj
        self.refreshed.append(obj)


class CommitPlaybackSessionUpdateTests(IsolatedAsyncioTestCase):
    """Regression tests for a live crash hit while testing #138: Jellyfin
    sends no dedup protection on webhook deliveries, so an overlapping
    PlaybackProgress tick can race a PlaybackStop for the same session_key -
    the stop's _close_session() deletes the PlaybackSession row, and the
    progress tick's later UPDATE against that now-gone row raises
    sqlalchemy.orm.exc.StaleDataError, crashing the whole request with a 500
    instead of just no-op'ing (the session is closed either way)."""

    async def test_normal_commit_succeeds(self):
        db = _FakeSessionCommitDB()
        result = await _commit_playback_session_update(db)
        self.assertTrue(result)
        self.assertFalse(db.rollback_called)

    async def test_stale_data_error_is_caught_and_rolled_back(self):
        db = _FakeSessionCommitDB(commit_side_effect=StaleDataError("0 were matched"))
        result = await _commit_playback_session_update(db)
        self.assertFalse(result)
        self.assertTrue(db.rollback_called)

    async def test_kept_objects_are_reloaded_after_rollback(self):
        # #410: the rollback expires settings/media, and the scrobble
        # forwarders that run next would lazy-load them (MissingGreenlet).
        db = _FakeSessionCommitDB(commit_side_effect=StaleDataError("0 were matched"))
        settings, media = object(), object()
        await _commit_playback_session_update(db, settings, None, media)
        self.assertEqual(db.refreshed, [settings, media])

    async def test_kept_objects_are_not_touched_on_normal_commit(self):
        db = _FakeSessionCommitDB()
        await _commit_playback_session_update(db, object())
        self.assertEqual(db.refreshed, [])

    async def test_kept_object_whose_row_is_gone_is_skipped(self):
        db = _FakeSessionCommitDB(commit_side_effect=StaleDataError("0 were matched"))
        gone, alive = InvalidRequestError("Could not refresh instance"), object()
        result = await _commit_playback_session_update(db, gone, alive)
        self.assertFalse(result)
        self.assertEqual(db.refreshed, [alive])

    async def test_other_exceptions_still_propagate(self):
        db = _FakeSessionCommitDB(commit_side_effect=RuntimeError("unrelated failure"))
        with self.assertRaises(RuntimeError):
            await _commit_playback_session_update(db)
        self.assertFalse(db.rollback_called)


class EpisodeForProgressTests(unittest.TestCase):
    """Regression tests for the Now Playing bar showing only the first
    episode of a combined file the whole way through, instead of switching
    as the file-wide progress crosses each episode's boundary (e.g. a
    3-episode file: ep1 for the first third, ep2 for the next, ep3 for the
    rest), each with its own 0->100% segment progress."""

    def test_single_episode_is_a_pass_through(self):
        media = [SimpleNamespace(id=1)]
        episode, pct, secs = _episode_for_progress(media, 0.42, 600)
        self.assertIs(episode, media[0])
        self.assertAlmostEqual(pct, 0.42)
        self.assertEqual(secs, 600)

    def test_two_episodes_first_half_stays_on_episode_one(self):
        media = [SimpleNamespace(id=1), SimpleNamespace(id=2)]
        episode, pct, secs = _episode_for_progress(media, 0.25, 300)
        self.assertIs(episode, media[0])
        self.assertAlmostEqual(pct, 0.5)  # 25% of the file = 50% into ep1's half

    def test_two_episodes_right_at_the_boundary_switches_to_episode_two(self):
        media = [SimpleNamespace(id=1), SimpleNamespace(id=2)]
        episode, pct, secs = _episode_for_progress(media, 0.5, 660)
        self.assertIs(episode, media[1])
        self.assertAlmostEqual(pct, 0.0)
        self.assertEqual(secs, 0)

    def test_three_episodes_crossing_the_first_third_boundary(self):
        media = [SimpleNamespace(id=1), SimpleNamespace(id=2), SimpleNamespace(id=3)]
        # Just under a third - still episode 1, nearly done with its segment.
        episode, pct, _ = _episode_for_progress(media, 0.333, 1)
        self.assertIs(episode, media[0])
        self.assertGreater(pct, 0.9)
        # Just past a third - now episode 2, just starting its segment.
        episode, pct, _ = _episode_for_progress(media, 0.34, 1)
        self.assertIs(episode, media[1])
        self.assertLess(pct, 0.1)

    def test_seconds_are_renormalized_to_the_current_episode_segment(self):
        # 44-minute combined file, 22 minutes into episode 2 (75% overall).
        media = [SimpleNamespace(id=1), SimpleNamespace(id=2)]
        episode, pct, secs = _episode_for_progress(media, 0.75, 1980)
        self.assertIs(episode, media[1])
        self.assertAlmostEqual(pct, 0.5)
        self.assertEqual(secs, 660)  # 11 of episode 2's own 22 minutes

    def test_full_progress_clamps_to_the_last_episode(self):
        media = [SimpleNamespace(id=1), SimpleNamespace(id=2)]
        episode, pct, _ = _episode_for_progress(media, 1.0, 1320)
        self.assertIs(episode, media[1])
        self.assertAlmostEqual(pct, 1.0)

    def test_zero_progress_is_safe(self):
        media = [SimpleNamespace(id=1), SimpleNamespace(id=2)]
        episode, pct, secs = _episode_for_progress(media, 0.0, 0)
        self.assertIs(episode, media[0])
        self.assertEqual(pct, 0.0)
        self.assertEqual(secs, 0)

    def test_none_progress_is_safe(self):
        media = [SimpleNamespace(id=1), SimpleNamespace(id=2)]
        episode, pct, secs = _episode_for_progress(media, None, 0)
        self.assertIs(episode, media[0])
        self.assertEqual(pct, 0.0)
        self.assertEqual(secs, 0)








class ParseJellyfinRuntimeTicksTests(unittest.TestCase):
    """#383: the parser now surfaces RunTimeTicks so the handler can backfill
    Media.runtime from it, instead of only using it for the progress ratio."""

    _MIN = 600_000_000  # RunTimeTicks per minute

    def test_nested_payload_carries_runtime_ticks(self):
        data = parse_jellyfin_payload({
            "Event": "playback.progress",
            "Item": {"Id": "m1", "Name": "Heat", "Type": "Movie", "RunTimeTicks": 170 * self._MIN},
            "Session": {"Id": "s", "PlayState": {"PositionTicks": 0}},
        })
        self.assertEqual(data["runtime_ticks"], 170 * self._MIN)

    def test_flat_payload_carries_runtime_ticks(self):
        data = parse_jellyfin_payload({
            "NotificationType": "PlaybackProgress", "ItemType": "Episode", "ItemId": "e1",
            "Name": "Ep", "SeasonNumber": 1, "EpisodeNumber": 1, "RunTimeTicks": 22 * self._MIN,
        })
        self.assertEqual(data["runtime_ticks"], 22 * self._MIN)

    def test_absent_runtime_ticks_is_none(self):
        data = parse_jellyfin_payload({
            "NotificationType": "PlaybackStop", "ItemType": "Movie", "ItemId": "m2", "Name": "x",
        })
        self.assertIsNone(data["runtime_ticks"])


class BackfillJellyfinRuntimesTests(IsolatedAsyncioTestCase):
    """#383: Jellyfin/Emby used RunTimeTicks only for the progress ratio and
    never wrote Media.runtime, so an item enriched before #169 kept the
    column NULL however many times it was replayed - freezing the Now
    Playing bar. Mirrors what Plex already does."""

    _MIN = 600_000_000

    def _movie(self, **overrides):
        defaults = dict(runtime=None, media_type=MediaType.movie, tmdb_id=550,
                        show_id=None, season_number=None, episode_number=None)
        return SimpleNamespace(**{**defaults, **overrides})

    def _episode(self, **overrides):
        defaults = dict(runtime=None, media_type=MediaType.episode, tmdb_id=None,
                        show_id=1, season_number=2, episode_number=3)
        return SimpleNamespace(**{**defaults, **overrides})

    async def test_fills_from_runtime_ticks_and_commits(self):
        media = self._movie()
        db = _FakeDB([])
        await _backfill_jellyfin_runtimes(db, [media], {"runtime_ticks": 53 * self._MIN}, "tmdb-key")
        self.assertEqual(media.runtime, 53)
        self.assertEqual(db.commits, 1)

    async def test_noop_when_runtime_already_set(self):
        media = self._movie(runtime=90)
        db = _FakeDB([])
        with patch("core.tmdb.get_movie", new_callable=AsyncMock) as get_movie:
            await _backfill_jellyfin_runtimes(db, [media], {"runtime_ticks": 10 * self._MIN}, "tmdb-key")
        self.assertEqual(media.runtime, 90)
        self.assertEqual(db.commits, 0)
        get_movie.assert_not_called()

    async def test_falls_back_to_tmdb_when_no_ticks(self):
        media = self._episode(show_id=7)
        show = SimpleNamespace(id=7, tmdb_id=999)
        db = _FakeDB([show])
        with patch("core.tmdb.get_episode", new_callable=AsyncMock, return_value={"runtime": 45}) as get_episode:
            await _backfill_jellyfin_runtimes(db, [media], {"runtime_ticks": None}, "tmdb-key")
        get_episode.assert_awaited_once_with(999, 2, 3, api_key="tmdb-key")
        self.assertEqual(media.runtime, 45)

    async def test_multi_episode_file_fills_every_row(self):
        a, b = self._episode(id=1, episode_number=3), self._episode(id=2, episode_number=4)
        db = _FakeDB([])
        await _backfill_jellyfin_runtimes(db, [a, b], {"runtime_ticks": 44 * self._MIN}, "tmdb-key")
        # Each row of a combined file gets the file duration (the Now Playing
        # bar divides it across episodes at display time), same as Plex.
        self.assertEqual((a.runtime, b.runtime), (44, 44))
        self.assertEqual(db.commits, 1)

    async def test_only_the_missing_rows_are_touched(self):
        got, missing = self._episode(id=1, runtime=30), self._episode(id=2, runtime=None)
        db = _FakeDB([])
        await _backfill_jellyfin_runtimes(db, [got, missing], {"runtime_ticks": 22 * self._MIN}, "tmdb-key")
        self.assertEqual((got.runtime, missing.runtime), (30, 22))

    async def test_nothing_resolvable_leaves_runtime_none_without_committing(self):
        media = self._movie(tmdb_id=None)
        db = _FakeDB([])
        await _backfill_jellyfin_runtimes(db, [media], {"runtime_ticks": None}, "tmdb-key")
        self.assertIsNone(media.runtime)
        self.assertEqual(db.commits, 0)










class FindOrCreateShowRaceTests(IsolatedAsyncioTestCase):
    """#446: one media server feeding two Scrob accounts delivers the same
    webhook to both at once, so both decide a brand-new show is missing and
    both insert it. The loser must get the winner's row back, not a failed
    session and a 500 (which dropped the event for that user)."""

    SHOW = {"name": "Deadwood", "external_ids": {}, "seasons": []}

    async def test_creates_the_show_inside_a_savepoint(self) -> None:
        db = _OpenSessionFakeDB([None])
        with patch("routers.webhooks.tmdb.get_show", AsyncMock(return_value=self.SHOW)):
            show = await webhooks._find_or_create_show(db, 1406, "k")
        self.assertEqual(show.tmdb_id, 1406)
        # add() happens inside the savepoint, never before it.
        self.assertEqual(db.events, ["begin_nested", "add"])

    async def test_loser_of_the_insert_race_gets_the_winners_row(self) -> None:
        winner = SimpleNamespace(id=7, tmdb_id=1406)
        db = _OpenSessionFakeDB([None, winner], flush_raises=IntegrityError("insert", {}, Exception("dup tmdb_id")))
        with patch("routers.webhooks.tmdb.get_show", AsyncMock(return_value=self.SHOW)):
            show = await webhooks._find_or_create_show(db, 1406, "k")
        self.assertIs(show, winner)

    async def test_an_integrity_error_with_no_winning_row_still_raises(self) -> None:
        # e.g. a tvdb_id clash: nothing exists for this tmdb_id to fall back to.
        db = _OpenSessionFakeDB([None, None], flush_raises=IntegrityError("insert", {}, Exception("dup tvdb_id")))
        with patch("routers.webhooks.tmdb.get_show", AsyncMock(return_value=self.SHOW)):
            with self.assertRaises(IntegrityError):
                await webhooks._find_or_create_show(db, 1406, "k")






if __name__ == "__main__":
    unittest.main()


class JellyfinEventUserFilterTests(unittest.TestCase):
    """#405: a Jellyfin/Emby webhook raised by another server user must not be
    attributed to this connection's Scrob account."""

    def test_flat_and_nested_payloads_expose_the_server_user_id(self):
        from routers.webhooks import parse_jellyfin_payload
        flat = parse_jellyfin_payload({"NotificationType": "PlaybackStop", "ItemType": "Movie", "UserId": "abc"})
        nested = parse_jellyfin_payload({
            "NotificationType": "PlaybackStop",
            "Item": {"Type": "Movie", "Id": "1"},
            "Session": {"UserId": "def"},
        })
        self.assertEqual(flat["server_user_id"], "abc")
        self.assertEqual(nested["server_user_id"], "def")

    def test_other_user_is_detected_ignoring_dashes_and_case(self):
        from routers.webhooks import _jellyfin_event_for_other_user
        conn = SimpleNamespace(server_user_id="AAAAAAAA-1111-2222-3333-444444444444")
        self.assertFalse(_jellyfin_event_for_other_user({"server_user_id": "aaaaaaaa111122223333444444444444"}, conn))
        self.assertTrue(_jellyfin_event_for_other_user({"server_user_id": "bbbbbbbb111122223333444444444444"}, conn))

    def test_missing_id_on_either_side_is_accepted(self):
        from routers.webhooks import _jellyfin_event_for_other_user
        self.assertFalse(_jellyfin_event_for_other_user({"server_user_id": None}, SimpleNamespace(server_user_id="x")))
        self.assertFalse(_jellyfin_event_for_other_user({"server_user_id": "x"}, SimpleNamespace(server_user_id=None)))
        self.assertFalse(_jellyfin_event_for_other_user({"server_user_id": "x"}, None))
