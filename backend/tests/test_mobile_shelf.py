"""Scrob Mobile – pure logic for Shelf and History (routers/mobile_shelf.py). Fork-only file."""
import os
import unittest
from datetime import date, datetime

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")

from fastapi import HTTPException

from routers.mobile_shelf import episode_text, local, merge_rows, on_shelf, set_ratings, still_in_watchlist, watched_only, window


def _ep(show, s, e, time):
    return {"type": "episode", "show_id": show, "season": s, "episode": e, "time": time, "title": f"S{show}"}


class EpisodeTextTests(unittest.TestCase):
    def test_one(self):
        self.assertEqual(episode_text(2, [3]), "Säsong 2, avsnitt 3")

    def test_consecutive(self):
        self.assertEqual(episode_text(2, [8, 5, 6, 7]), "Säsong 2, avsnitt 5–8")

    def test_with_gap(self):
        self.assertEqual(episode_text(1, [1, 3, 4]), "Säsong 1, avsnitt 1, 3 och 4")


class MergeRowsTests(unittest.TestCase):
    def test_episodes_in_a_row_become_one_row(self):
        rows = merge_rows([_ep(1, 2, 8, "23.10"), _ep(1, 2, 7, "22.20"), _ep(1, 2, 6, "21.30")])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["text"], "Säsong 2, avsnitt 6–8")
        self.assertEqual(rows[0]["episodes"], [8, 7, 6])
        self.assertNotIn("episode", rows[0])
        self.assertEqual((rows[0]["time"], rows[0]["first_time"]), ("23.10", "21.30"))

    def test_movie_in_between_breaks_the_row(self):
        movie = {"type": "movie", "time": "22.00", "title": "Dune"}
        rows = merge_rows([_ep(1, 1, 2, "23.00"), movie, _ep(1, 1, 1, "20.00")])
        self.assertEqual([r["type"] for r in rows], ["episode", "movie", "episode"])

    def test_new_season_new_row(self):
        rows = merge_rows([_ep(1, 2, 1, "23.00"), _ep(1, 1, 10, "22.00")])
        self.assertEqual(len(rows), 2)


class WindowTests(unittest.TestCase):
    TODAY = date(2026, 12, 6)  # a Sunday

    def test_five_weeks_ending_today(self):
        self.assertEqual(window(None, self.TODAY), (date(2026, 11, 2), date(2026, 12, 6)))

    def test_mid_week_starts_on_monday(self):
        self.assertEqual(window(None, date(2026, 12, 3)), (date(2026, 11, 2), date(2026, 12, 3)))

    def test_backwards(self):
        self.assertEqual(window("2026-11-01", self.TODAY), (date(2026, 9, 28), date(2026, 11, 1)))

    def test_future_becomes_today(self):
        self.assertEqual(window("2027-01-10", self.TODAY)[1], self.TODAY)

    def test_bad_date(self):
        for v in ("2026-13-01", "2026-02-30", "igår"):
            with self.assertRaises(HTTPException):
                window(v, self.TODAY)

    def test_swedish_day(self):
        # 23.30 UTC on 21 Nov is 00.30 on 22 Nov in Stockholm.
        self.assertEqual(local(datetime(2026, 11, 21, 23, 30)).date(), date(2026, 11, 22))


class ShelfOrWatchedTests(unittest.TestCase):
    def _p(self, watched=None, jf=False, in_watchlist=False, type_="movie"):
        return {"last_watched_at": watched, "in_jellyfin": jf, "in_watchlist": in_watchlist, "type": type_}

    def test_watched_movie_is_not_left_in_watchlist(self):
        self.assertTrue(still_in_watchlist(self._p(in_watchlist=True)))
        self.assertFalse(still_in_watchlist(self._p(watched="2026-01-01", in_watchlist=True)))
        self.assertTrue(still_in_watchlist(self._p(watched="2026-01-01", in_watchlist=True, type_="series")))
        self.assertFalse(on_shelf(self._p(watched="2026-01-01", in_watchlist=True)))

    def test_shelf_is_what_i_have(self):
        self.assertTrue(on_shelf(self._p(jf=True)))
        self.assertTrue(on_shelf(self._p(watched="2026-01-01", jf=True)))
        self.assertTrue(on_shelf(self._p(in_watchlist=True)))
        self.assertFalse(on_shelf(self._p(watched="2026-01-01")))

    def test_watched_is_what_i_watched_but_do_not_have(self):
        self.assertTrue(watched_only(self._p(watched="2026-01-01")))
        self.assertTrue(watched_only(self._p(watched="2026-01-01", in_watchlist=True)))
        self.assertFalse(watched_only(self._p(watched="2026-01-01", jf=True)))
        self.assertFalse(watched_only(self._p(jf=True)))


class RatingsForWatchlistTests(unittest.TestCase):
    def _p(self, type_, tmdb, in_watchlist=True, watched=None):
        return {"type": type_, "tmdb_id": tmdb, "in_watchlist": in_watchlist, "last_watched_at": watched, "ratings": None}

    def test_ratings_from_cache_and_what_is_missing(self):
        titles = [self._p("movie", 1), self._p("series", 2), self._p("movie", 3), self._p("movie", 4, in_watchlist=False)]
        cache = {
            ("movie", 1): {"imdb": {"value": 7.9}, "tomatometer": {"value": 91}, "popcornmeter": {"value": 85}},
            ("show", 2): {},
        }
        missing = set_ratings(titles, cache)
        self.assertEqual(titles[0]["ratings"], {"imdb": 7.9, "rt": 91, "rt_audience": 85})
        self.assertIsNone(titles[1]["ratings"])  # in the cache but without values
        self.assertEqual(missing, [("movie", 3)])  # only what is missing, and only the watchlist
        self.assertIsNone(titles[3]["ratings"])

    def test_watched_movie_is_not_in_watchlist(self):
        titles = [self._p("movie", 1, watched="2026-01-01T00:00:00")]
        self.assertEqual(set_ratings(titles, {}), [])


if __name__ == "__main__":
    unittest.main()


def test_mark_season_finale(monkeypatch):
    from types import SimpleNamespace
    from routers import mobile_home, mobile_shelf
    monkeypatch.setattr(mobile_home, "season_fully_aired", lambda show, season: 12 if season == 2 else 0)
    show = SimpleNamespace(tmdb_id=83867)
    finale = {"type": "episode", "season": 2, "episodes": [10, 11, 12]}
    mobile_shelf.mark_season_finale(finale, show, {(83867, 2): 8.0})
    assert finale["season_finale"] is True and finale["season_rating"] == 8.0
    middle = {"type": "episode", "season": 2, "episodes": [9]}
    mobile_shelf.mark_season_finale(middle, show, {})
    assert "season_finale" not in middle
    running = {"type": "episode", "season": 3, "episodes": [1]}
    mobile_shelf.mark_season_finale(running, show, {})
    assert "season_finale" not in running
    unrated = {"type": "episode", "season": 2, "episodes": [12]}
    mobile_shelf.mark_season_finale(unrated, show, {})
    assert unrated["season_rating"] is None
