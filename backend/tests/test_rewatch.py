import os
import unittest
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")

from sqlalchemy.sql.dml import Delete

from core.rewatch import capped_season_episode_counts, total_aired_episodes, record_rewatch_progress
from models.base import MediaType
from models.media import Media
from models.rewatch import ShowRewatch
from models.show import Show
from routers import history
from routers.webhooks import _handle_unwatch_toggle
from routers.sync import is_fresh_rewatch_play


class CappedSeasonEpisodeCountsTests(unittest.TestCase):
    """A rewatch's completion check (core.rewatch._maybe_complete_rewatch) relies
    on this to know the true episode total without a live TMDB call - it must
    match the season_ep_counts logic routers.shows.get_show used to compute
    inline (see AGENTS.md / the get_show refactor these tests guard)."""

    def test_sums_non_special_seasons_when_show_has_ended(self):
        show = SimpleNamespace(tmdb_data={
            "seasons": [
                {"season_number": 0, "episode_count": 5},
                {"season_number": 1, "episode_count": 10},
                {"season_number": 2, "episode_count": 8},
            ],
        })
        self.assertEqual(total_aired_episodes(show), 18)

    def test_caps_current_season_at_last_aired_episode(self):
        show = SimpleNamespace(tmdb_data={
            "seasons": [
                {"season_number": 1, "episode_count": 10},
                {"season_number": 2, "episode_count": 10},
            ],
            "last_episode_to_air": {"season_number": 2, "episode_number": 4},
        })
        counts = capped_season_episode_counts(show)
        self.assertEqual(counts[1], 10)
        self.assertEqual(counts[2], 4)

    def test_zeroes_out_seasons_after_the_currently_airing_one(self):
        show = SimpleNamespace(tmdb_data={
            "seasons": [
                {"season_number": 1, "episode_count": 10},
                {"season_number": 2, "episode_count": 10},
                {"season_number": 3, "episode_count": 10},
            ],
            "last_episode_to_air": {"season_number": 1, "episode_number": 6},
        })
        counts = capped_season_episode_counts(show)
        self.assertEqual(counts[1], 6)
        self.assertEqual(counts[2], 0)
        self.assertEqual(counts[3], 0)

    def test_no_tmdb_data_gives_zero_total(self):
        show = SimpleNamespace(tmdb_data=None)
        self.assertEqual(total_aired_episodes(show), 0)

    def test_excludes_a_whole_season_with_a_future_premiere(self):
        # #385: Silo's next season airs next July - no last_episode_to_air on
        # a TVDB-sourced show, so the future season must be dropped by its date.
        show = SimpleNamespace(tmdb_data={
            "seasons": [
                {"season_number": 1, "episode_count": 10, "air_date": "2023-05-05"},
                {"season_number": 2, "episode_count": 10, "air_date": "2024-11-15"},
                {"season_number": 3, "episode_count": 10, "air_date": "2026-01-01"},
                {"season_number": 4, "episode_count": 10, "air_date": "2027-07-01"},
            ],
        })
        counts = capped_season_episode_counts(show, today=date(2026, 9, 9))
        self.assertEqual(counts[3], 10)
        self.assertEqual(counts[4], 0)

    def test_ignores_last_episode_to_air_that_has_not_aired_yet(self):
        show = SimpleNamespace(tmdb_data={
            "seasons": [{"season_number": 1, "episode_count": 10}],
            "last_episode_to_air": {
                "season_number": 1, "episode_number": 6, "air_date": "2026-09-20",
            },
        })
        counts = capped_season_episode_counts(show, today=date(2026, 9, 9))
        self.assertEqual(counts[1], 5)

    def test_next_episode_to_air_caps_the_current_season(self):
        show = SimpleNamespace(tmdb_data={
            "seasons": [
                {"season_number": 1, "episode_count": 10},
                {"season_number": 2, "episode_count": 10},
            ],
            "next_episode_to_air": {"season_number": 2, "episode_number": 5},
        })
        counts = capped_season_episode_counts(show, today=date(2026, 9, 9))
        self.assertEqual(counts[1], 10)
        self.assertEqual(counts[2], 4)

    def test_excludes_an_unscheduled_placeholder_season_on_a_still_airing_show(self):
        # #385 follow-up: a still-airing show (status="Returning Series")
        # with neither last_episode_to_air nor next_episode_to_air set (both
        # already-aired seasons are fully accounted for, nothing new is
        # scheduled yet) can still have a placeholder next season on TMDB -
        # a nonzero episode_count with NO air_date at all, not a future one.
        # Reproduces the live TMDB shape for "One Piece" (tmdb_id 111110)
        # from the issue: season 3 pre-created with episode_count=1 and no
        # air_date while the show waits between seasons.
        show = SimpleNamespace(
            status="Returning Series",
            tmdb_data={
                "seasons": [
                    {"season_number": 1, "episode_count": 8, "air_date": "2023-08-31"},
                    {"season_number": 2, "episode_count": 8, "air_date": "2026-03-10"},
                    {"season_number": 3, "episode_count": 1},
                ],
            },
        )
        counts = capped_season_episode_counts(show, today=date(2026, 9, 13))
        self.assertEqual(counts[1], 8)
        self.assertEqual(counts[2], 8)
        self.assertEqual(counts[3], 0)

    def test_missing_air_date_still_assumed_fine_once_a_show_has_ended(self):
        # A concluded show has nothing left to announce - a season with no
        # air_date recorded there is an ordinary metadata gap, not a sign of
        # unaired content, so the stricter #385-follow-up check must not
        # apply to it.
        show = SimpleNamespace(
            status="Ended",
            tmdb_data={"seasons": [{"season_number": 1, "episode_count": 10}]},
        )
        counts = capped_season_episode_counts(show, today=date(2026, 9, 9))
        self.assertEqual(counts[1], 10)


class _Result:
    def __init__(self, item=None):
        self.item = item

    def scalar_one_or_none(self):
        return self.item

    def scalar(self):
        return self.item

    def all(self):
        if isinstance(self.item, list):
            return self.item
        return [] if self.item is None else [self.item]

    @property
    def rowcount(self):
        return len(self.item) if isinstance(self.item, list) else 0


class _FakeSession:
    """Same shape as the _FakeSession in test_history.py: queued results
    consumed in call order, plus a record of every statement executed so
    tests can assert whether a particular delete happened."""

    def __init__(self, results):
        self._results = list(results)
        self.executed_statements = []
        self.added = []
        self.flush = AsyncMock()
        self.commit = AsyncMock()
        self.refresh = AsyncMock()

    async def execute(self, stmt):
        self.executed_statements.append(stmt)
        item = self._results.pop(0) if self._results else None
        return _Result(item)

    def add(self, obj):
        # Mimics the server_default=func.now() a real commit would populate.
        if isinstance(obj, ShowRewatch) and obj.started_at is None:
            obj.started_at = datetime(2026, 1, 1, 12, 0, 0)
        self.added.append(obj)

    def _deleted_show_rewatch_ids(self) -> set:
        ids = set()
        for stmt in self.executed_statements:
            if isinstance(stmt, Delete) and stmt.table.name == "show_rewatches":
                # The single `ShowRewatch.id == X` where-clause built by
                # start_rewatch/cancel_rewatch - pull the literal id out.
                ids.add(stmt.whereclause.right.value)
        return ids


class RecordRewatchProgressTests(unittest.IsolatedAsyncioTestCase):
    """record_rewatch_progress is called after every completed episode
    WatchEvent across ~15 call sites (manual marks, webhooks, Trakt/Simkl/
    MDBList/Nuvio imports) - it must no-op cheaply and safely whenever a
    rewatch isn't actually in play."""

    async def test_noop_when_media_not_found(self):
        db = _FakeSession([None])
        await record_rewatch_progress(db, user_id=1, media_id=99, watch_event_id=1)
        self.assertEqual(len(db.executed_statements), 1)

    async def test_noop_for_movie_media(self):
        movie = Media(id=10, media_type=MediaType.movie, title="A Movie")
        db = _FakeSession([movie])
        await record_rewatch_progress(db, user_id=1, media_id=10, watch_event_id=1)
        self.assertEqual(len(db.executed_statements), 1)

    async def test_noop_for_episode_with_no_show_id(self):
        episode = Media(id=11, media_type=MediaType.episode, show_id=None, season_number=1, episode_number=1)
        db = _FakeSession([episode])
        await record_rewatch_progress(db, user_id=1, media_id=11, watch_event_id=1)
        self.assertEqual(len(db.executed_statements), 1)

    async def test_noop_when_show_has_no_active_rewatch(self):
        episode = Media(id=12, media_type=MediaType.episode, show_id=55, season_number=1, episode_number=1)
        db = _FakeSession([episode, None])  # media lookup, then get_active_rewatch -> none
        await record_rewatch_progress(db, user_id=1, media_id=12, watch_event_id=1)
        self.assertEqual(len(db.executed_statements), 2)

    async def test_records_progress_without_completing_when_under_total(self):
        episode = Media(id=13, media_type=MediaType.episode, show_id=55, season_number=1, episode_number=1)
        rewatch = ShowRewatch(id=7, user_id=1, show_id=55)
        show = Show(id=55, tmdb_data={"seasons": [{"season_number": 1, "episode_count": 10}]})
        db = _FakeSession([
            episode,   # media lookup
            rewatch,   # get_active_rewatch
            None,      # the upsert itself (result unused)
            show,      # _maybe_complete_rewatch: show lookup
            3,         # progress count so far
        ])
        await record_rewatch_progress(db, user_id=1, media_id=13, watch_event_id=100)
        self.assertEqual(db._deleted_show_rewatch_ids(), set())

    async def test_completes_and_deletes_rewatch_when_progress_reaches_total(self):
        episode = Media(id=14, media_type=MediaType.episode, show_id=55, season_number=1, episode_number=10)
        rewatch = ShowRewatch(id=8, user_id=1, show_id=55)
        show = Show(id=55, tmdb_data={"seasons": [{"season_number": 1, "episode_count": 10}]})
        db = _FakeSession([
            episode,
            rewatch,
            None,
            show,
            10,  # progress count == total
        ])
        await record_rewatch_progress(db, user_id=1, media_id=14, watch_event_id=101)
        self.assertEqual(db._deleted_show_rewatch_ids(), {8})


class StartAndCancelRewatchEndpointTests(unittest.IsolatedAsyncioTestCase):
    async def test_start_rewatch_404s_when_show_not_found(self):
        db = _FakeSession([None])
        with self.assertRaises(Exception):
            await history.start_rewatch(series_tmdb_id=999, db=db, current_user=SimpleNamespace(id=1))






class _DeletedTablesSession(_FakeSession):
    def _deleted_tables(self) -> list:
        return [s.table.name for s in self.executed_statements if isinstance(s, Delete)]





class _RowsResult:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class _ScalarResult:
    def __init__(self, value):
        self._value = value

    def scalar_one_or_none(self):
        return self._value


class _EventsFakeSession:
    """Each queued item is a ready-to-use result object (_RowsResult or
    _ScalarResult) rather than a raw value, since get_item_events calls
    both .all() and .scalar_one_or_none() on different queries."""

    def __init__(self, results):
        self._results = list(results)

    async def execute(self, stmt):
        return self._results.pop(0)




class _UnwatchFakeSession:
    def __init__(self, results, rowcount=1):
        self._results = list(results)
        self.executed_statements = []
        self._rowcount = rowcount

    async def execute(self, stmt):
        self.executed_statements.append(stmt)
        if isinstance(stmt, Delete):
            # Mimic a real Result: _handle_unwatch_toggle reads rowcount to
            # report whether state actually changed (#190 follow-up).
            return SimpleNamespace(rowcount=self._rowcount)
        item = self._results.pop(0) if self._results else None
        return _ScalarResult(item)

    def _deleted_tables(self):
        return [stmt.table.name for stmt in self.executed_statements if isinstance(stmt, Delete)]


class HandleUnwatchToggleTests(unittest.IsolatedAsyncioTestCase):
    """Regression tests for: a media server reporting "marked unwatched"
    (currently only Jellyfin's webhook plugin sends this) used to delete ALL
    watch history for the item unconditionally - including plays from before
    an active rewatch started."""

    async def test_movie_deletes_all_watch_events(self):
        movie = Media(id=10, media_type=MediaType.movie, title="A Movie")
        db = _UnwatchFakeSession([])
        await _handle_unwatch_toggle(db, user_id=1, media=movie)
        self.assertEqual(db._deleted_tables(), ["watch_events"])

    async def test_episode_without_active_rewatch_deletes_all_watch_events(self):
        episode = Media(id=11, media_type=MediaType.episode, show_id=55, season_number=1, episode_number=1)
        db = _UnwatchFakeSession([None])  # get_active_rewatch -> none
        await _handle_unwatch_toggle(db, user_id=1, media=episode)
        self.assertEqual(db._deleted_tables(), ["watch_events"])

    async def test_episode_with_active_rewatch_only_removes_progress(self):
        episode = Media(id=12, media_type=MediaType.episode, show_id=55, season_number=1, episode_number=1)
        rewatch = ShowRewatch(id=7, user_id=1, show_id=55)
        db = _UnwatchFakeSession([rewatch])
        await _handle_unwatch_toggle(db, user_id=1, media=episode)
        self.assertEqual(db._deleted_tables(), ["rewatch_progress"])

    async def test_returns_true_when_a_row_was_deleted(self):
        # Regression for #190 follow-up: callers gate the outbound
        # _push_watch_state re-push on this return value to avoid re-pushing
        # (and potentially ping-ponging between two two-way-sync connections)
        # on a no-op delivery.
        movie = Media(id=13, media_type=MediaType.movie, title="A Movie")
        db = _UnwatchFakeSession([], rowcount=1)
        changed = await _handle_unwatch_toggle(db, user_id=1, media=movie)
        self.assertTrue(changed)

    async def test_returns_false_when_already_unwatched(self):
        # Item was already unwatched (e.g. a duplicate/echoed webhook delivery)
        # - nothing to delete, so no row is actually affected.
        movie = Media(id=14, media_type=MediaType.movie, title="A Movie")
        db = _UnwatchFakeSession([], rowcount=0)
        changed = await _handle_unwatch_toggle(db, user_id=1, media=movie)
        self.assertFalse(changed)


class IsFreshRewatchPlayTests(unittest.TestCase):
    """Regression tests for: a full-library sync used to skip creating a new
    WatchEvent for any episode that already had watch history - true of
    almost every rewatch by definition - so rewatch progress never advanced
    from a sync, only from being online for the live playback webhook."""

    def test_false_when_not_already_recorded(self):
        # sync_items already lets a never-before-seen play through on its own -
        # this helper must not also claim it, or it'd double-count.
        rewatch = ShowRewatch(id=1, show_id=55, started_at=datetime(2026, 1, 1))
        self.assertFalse(is_fresh_rewatch_play(False, MediaType.episode, 55, 1, {55: rewatch}, set(), datetime(2026, 1, 2)))

    def test_false_for_movies(self):
        self.assertFalse(is_fresh_rewatch_play(True, MediaType.movie, None, 1, {}, set(), datetime(2026, 1, 2)))

    def test_false_without_show_id(self):
        self.assertFalse(is_fresh_rewatch_play(True, MediaType.episode, None, 1, {}, set(), datetime(2026, 1, 2)))

    def test_false_without_active_rewatch_for_show(self):
        self.assertFalse(is_fresh_rewatch_play(True, MediaType.episode, 55, 1, {}, set(), datetime(2026, 1, 2)))

    def test_false_when_already_progressed_this_cycle(self):
        rewatch = ShowRewatch(id=7, show_id=55, started_at=datetime(2026, 1, 1))
        self.assertFalse(is_fresh_rewatch_play(True, MediaType.episode, 55, 1, {55: rewatch}, {1}, datetime(2026, 1, 2)))

    def test_false_without_a_last_played_date(self):
        rewatch = ShowRewatch(id=7, show_id=55, started_at=datetime(2026, 1, 1))
        self.assertFalse(is_fresh_rewatch_play(True, MediaType.episode, 55, 1, {55: rewatch}, set(), None))

    def test_false_when_last_played_predates_the_rewatch(self):
        # The server's played flag stays true forever - an old play must not
        # be mistaken for a fresh rewatch play just because progress is empty.
        rewatch = ShowRewatch(id=7, show_id=55, started_at=datetime(2026, 1, 1))
        self.assertFalse(is_fresh_rewatch_play(True, MediaType.episode, 55, 1, {55: rewatch}, set(), datetime(2025, 6, 1)))

    def test_true_when_last_played_is_after_the_rewatch_started(self):
        rewatch = ShowRewatch(id=7, show_id=55, started_at=datetime(2026, 1, 1))
        self.assertTrue(is_fresh_rewatch_play(True, MediaType.episode, 55, 1, {55: rewatch}, set(), datetime(2026, 1, 2)))




if __name__ == "__main__":
    unittest.main()
