"""Scrob Mobile – facts and themes for the For You stack (routers/mobile_for_you.py). Fork-owned file."""
import os
import unittest
from datetime import date, datetime, timedelta, timezone

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")

from routers.mobile_for_you import (
    FOR_YOU_DEFAULTS, MAX_SIGNALS, TASTE_CAP, add_signal, clean_prefs, extent, facts, genitive, genre_names, genre_taste,
    liked_first, matches, next_change, period_for, prefs_key, should_hide, signal_seeds, signal_weight, sort_by_taste,
    themes, tmdb_languages, week_for,
)

DUNE2 = {
    "id": 693134,
    "original_language": "en",
    "runtime": 166,
    "keywords": {"keywords": [{"name": "based on novel or book"}, {"name": "desert planet"}, {"name": "revenge"},
                              {"name": "prophecy"}, {"name": "duringcreditsstinger"}, {"name": "sandworm"}]},
    "credits": {"crew": [{"job": "Director", "name": "Denis Villeneuve"}, {"job": "Novel", "name": "Frank Herbert"}]},
}
PARTS = [{"id": 438631, "release_date": "2021-09-15"}, {"id": 693134, "release_date": "2024-02-27"}, {"id": 1170608}]


class FactsTests(unittest.TestCase):
    def test_novel_with_author_and_part(self):
        self.assertEqual(facts(DUNE2, "movie", PARTS), ["Bygger på Frank Herberts roman", "Del 2 av 3"])

    def test_language_when_there_is_room(self):
        d = {"original_language": "ko", "keywords": {"keywords": []}}
        self.assertEqual(facts(d, "movie"), ["På koreanska"])

    def test_english_is_not_mentioned(self):
        self.assertEqual(facts({"original_language": "en"}, "movie"), [])

    def test_true_story_and_series_keywords(self):
        d = {"original_language": "da", "keywords": {"results": [{"name": "based on true story"}]}}
        self.assertEqual(facts(d, "series"), ["Bygger på en sann historia", "På danska"])

    def test_source_without_author(self):
        d = {"keywords": {"keywords": [{"name": "based on video game"}]}}
        self.assertEqual(facts(d, "movie"), ["Bygger på ett dataspel"])

    def test_collection_with_one_part_does_not_count(self):
        self.assertEqual(facts({"id": 1}, "movie", [{"id": 1}]), [])

    def test_genitive(self):
        self.assertEqual(genitive("Frank Herbert"), "Frank Herberts")
        self.assertEqual(genitive("Charles Dickens"), "Charles Dickens")


class ThemesTests(unittest.TestCase):
    def test_only_known_words_and_at_most_three(self):
        self.assertEqual(themes(DUNE2), ["ökenplanet", "hämnd", "profetia"])

    def test_duplicates_are_removed(self):
        d = {"keywords": {"keywords": [{"name": "grief"}, {"name": "loss of loved one"}, {"name": "friendship"}]}}
        self.assertEqual(themes(d), ["sorg", "vänskap"])


class MiscTests(unittest.TestCase):
    def test_extent(self):
        self.assertEqual(extent({"runtime": 166}, "movie"), "2 h 46 min")
        self.assertEqual(extent({"runtime": 45}, "movie"), "45 min")
        self.assertEqual(extent({"number_of_seasons": 1}, "series"), "1 säsong")
        self.assertEqual(extent({"number_of_seasons": 3}, "series"), "3 säsonger")
        self.assertIsNone(extent({}, "movie"))

    def test_genres(self):
        self.assertEqual(genre_names([878, 12, 18]), ["Sci-fi", "Äventyr"])

    def test_tmdb_languages(self):
        self.assertEqual(tmdb_languages("sv-SE"), "sv,en,null")
        self.assertEqual(tmdb_languages("en-US"), "en,null")
        self.assertEqual(tmdb_languages(None), "en,null")

    def test_week(self):
        self.assertEqual(week_for(date(2026, 12, 7)), "2026-W50")
        self.assertEqual(week_for(date(2027, 1, 1)), "2026-W53")

    def test_hidden(self):
        self.assertTrue(should_hide({"status": "jellyfin"}))
        self.assertTrue(should_hide({"status": "requested"}))
        self.assertTrue(should_hide({"status": None, "in_watchlist": True}))
        self.assertTrue(should_hide({"status": None, "watched": True}))
        self.assertFalse(should_hide({"status": None, "in_watchlist": False, "watched": False}))


class SettingsTests(unittest.TestCase):
    def test_clean_prefs_default_and_unknown(self):
        self.assertEqual(clean_prefs(None), {"liked": [], "avoided": [], "from_year": None, "type": "both",
                                             "featured_cadence": "day"})
        v = clean_prefs({"liked": ["scifi", "x"], "avoided": ["scifi", "horror"], "from_year": 1999, "type": "movie", "featured_cadence": "week"})
        self.assertEqual((v["liked"], v["avoided"], v["from_year"], v["type"], v["featured_cadence"]), (["scifi"], ["horror"], None, "movie", "week"))

    def test_matches(self):
        prefs = clean_prefs({"avoided": ["horror"], "from_year": 2010, "type": "movie"})
        self.assertTrue(matches({"type": "movie", "year": 2015, "genres": [18]}, prefs))
        self.assertFalse(matches({"type": "series", "year": 2015, "genres": [18]}, prefs))
        self.assertFalse(matches({"type": "movie", "year": 2005, "genres": [18]}, prefs))
        self.assertFalse(matches({"type": "movie", "year": 2015, "genres": [27, 18]}, prefs))

    def test_liked_first_and_series_genres(self):
        prefs = clean_prefs({"liked": ["scifi"]})
        cards = [{"tmdb_id": 1, "genres": [18]}, {"tmdb_id": 2, "genres": [10765]}, {"tmdb_id": 3, "genres": [878]}]
        self.assertEqual([c["tmdb_id"] for c in liked_first(cards, prefs)], [2, 3, 1])

    def test_period_and_next_change(self):
        self.assertEqual(period_for("day", date(2026, 12, 7)), "2026-12-07")
        self.assertEqual(period_for("week", date(2026, 12, 7)), "2026-W50")
        self.assertEqual(period_for("biweek", date(2026, 12, 7)), period_for("biweek", date(2026, 11, 30)))
        self.assertNotEqual(period_for("biweek", date(2026, 12, 7)), period_for("biweek", date(2026, 12, 14)))
        self.assertEqual(next_change("day", date(2026, 12, 7)), "i morgon")
        self.assertEqual(next_change("week", date(2026, 12, 9)), "på måndag")
        self.assertEqual(next_change("biweek", date(2026, 12, 14)), "måndag 28 dec")

    def test_prefs_key_changes_with_prefs(self):
        self.assertNotEqual(prefs_key(clean_prefs({})), prefs_key(clean_prefs({"type": "movie"})))


class TasteTests(unittest.TestCase):
    """Phase 3: the swipes as signals."""

    def setUp(self):
        self.now = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)

    def sig(self, action, genres, days=0, key=None, **x):
        t = (self.now - timedelta(days=days)).isoformat()
        return {"key": key or f"movie:{len(genres)}{action}{days}", "action": action, "genres": genres, "time": t, **x}

    def test_weight_fades_over_time(self):
        self.assertAlmostEqual(signal_weight(self.sig("request", [18]), self.now), 2.0)
        self.assertAlmostEqual(signal_weight(self.sig("watchlist", [18], days=30), self.now), 0.5)
        self.assertAlmostEqual(signal_weight(self.sig("not_interested", [18], days=60), self.now), -0.25)
        self.assertEqual(signal_weight({"action": "not_interested"}, self.now), 0.0)

    def test_taste_is_capped(self):
        taste = genre_taste([self.sig("request", [878], key=f"movie:{i}") for i in range(20)] + [self.sig("not_interested", [27])], self.now)
        self.assertLessEqual(taste[878], TASTE_CAP)
        self.assertGreater(taste[878], 1.9)
        self.assertLess(taste[27], 0)

    def test_sorting_taste_liked_and_new(self):
        prefs = dict(FOR_YOU_DEFAULTS, liked=["drama"])
        cards = [
            {"tmdb_id": 1, "genres": [27], "year": 2026},      # horror, new but disliked
            {"tmdb_id": 2, "genres": [878], "year": 2012},     # sci-fi, liked via swipes but old
            {"tmdb_id": 3, "genres": [35], "year": 2026},      # comedy, new
            {"tmdb_id": 4, "genres": [18], "year": 2025},      # drama: chosen genre and new
            {"tmdb_id": 5, "genres": [35], "year": 2001},      # comedy, old
        ]
        signals = [self.sig("request", [878], key="a"), self.sig("watchlist", [878], key="b"),
                   self.sig("not_interested", [27], key="c"), self.sig("not_interested", [27], key="d")]
        out = [c["tmdb_id"] for c in sort_by_taste(cards, signals, prefs, self.now)]
        # Chosen genre and new first; liked via swipes before new otherwise; dismissed genre last even though it is new.
        self.assertEqual(out, [4, 2, 3, 5, 1])

    def test_without_signals_newest_first_and_stable(self):
        cards = [{"tmdb_id": i, "genres": [18], "year": a} for i, a in enumerate([2005, 2026, 2005, 2023])]
        self.assertEqual([c["tmdb_id"] for c in sort_by_taste(cards, [], FOR_YOU_DEFAULTS, self.now)], [1, 3, 0, 2])

    def test_add_replaces_and_trims(self):
        signals = [self.sig("not_interested", [1], key=f"movie:{i}") for i in range(MAX_SIGNALS)]
        signals = add_signal(signals, self.sig("request", [1], key="movie:5"))
        self.assertEqual(len(signals), MAX_SIGNALS)
        self.assertEqual([s["action"] for s in signals if s["key"] == "movie:5"], ["request"])
        self.assertEqual(signals[-1]["key"], "movie:5")

    def test_signal_seeds_latest_positive(self):
        signals = [
            self.sig("request", [1], key="movie:1", type="movie", tmdb_id=1),
            self.sig("not_interested", [1], key="movie:2", type="movie", tmdb_id=2),
            self.sig("watchlist", [1], key="series:3", type="series", tmdb_id=3),
            self.sig("watchlist", [1], key="movie:4", type="movie", tmdb_id=4),
            self.sig("watchlist", [1], key="movie:5", type="movie", tmdb_id="x"),
        ]
        self.assertEqual([s["key"] for s in signal_seeds(signals, 2)], ["movie:4", "series:3"])
        self.assertEqual([s["key"] for s in signal_seeds(signals)], ["movie:4", "series:3", "movie:1"])


if __name__ == "__main__":
    unittest.main()
