"""Scrob Mobile – pure logic for Explore (routers/mobile_explore.py). Fork-owned file."""
import os
import unittest
from datetime import date

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")

from routers.mobile_explore import (
    best_image, card_from_tmdb, director_movies, dislikes, external_ratings_out, good_suggestion, interleave_fairly,
    key_for, rating_text, reason_for, sort_out_dislikes, status_for, wide_logo, _clear_test_mode, _remember_shown,
)


def _c(type_, tid):
    return {"type": type_, "tmdb_id": tid, "title": f"{type_}{tid}"}


class ShownTests(unittest.TestCase):
    def test_new_are_added_without_duplicates(self):
        mobile = {"for_you_shown": ["movie:1"]}
        self.assertTrue(_remember_shown(mobile, [_c("movie", 1), _c("series", 2)]))
        self.assertEqual(mobile["for_you_shown"], ["movie:1", "series:2"])
        self.assertFalse(_remember_shown(mobile, [_c("movie", 1)]))


class CardTests(unittest.TestCase):
    def test_movie_from_trending(self):
        c = card_from_tmdb({"id": 1, "title": "Dune", "release_date": "2021-09-15", "poster_path": "/p.jpg"}, "movie")
        self.assertEqual((c["type"], c["title"], c["year"], c["poster"]), ("movie", "Dune", 2021, "/p.jpg"))

    def test_series_from_multi_search(self):
        c = card_from_tmdb({"id": 2, "media_type": "tv", "name": "Andor", "first_air_date": "2022-09-21"})
        self.assertEqual((c["type"], c["title"], c["year"]), ("series", "Andor", 2022))

    def test_person_is_not_a_card(self):
        self.assertIsNone(card_from_tmdb({"id": 3, "media_type": "person", "name": "X"}))


class RatingTests(unittest.TestCase):
    def test_whole_and_half(self):
        self.assertEqual(rating_text(9.0), "9")
        self.assertEqual(rating_text(7.5), "7,5")

    def test_external_ratings(self):
        r = {"imdb": {"value": 8.0}, "tomatometer": {"value": 83.0}, "popcornmeter": {"value": 90.0}, "trakt": {"value": 81}}
        self.assertEqual(external_ratings_out(r), {"imdb": 8.0, "rt": 83.0, "rt_audience": 90.0})

    def test_only_trakt_gives_nothing(self):
        self.assertIsNone(external_ratings_out({"trakt": {"value": 72.0}}))
        self.assertIsNone(external_ratings_out({}))


class SuggestionTests(unittest.TestCase):
    def test_quality_threshold(self):
        self.assertTrue(good_suggestion({"vote_count": 500, "vote_average": 7.1}))
        self.assertFalse(good_suggestion({"vote_count": 20, "vote_average": 8.0}))
        self.assertFalse(good_suggestion({"vote_count": 500, "vote_average": 5.9}))

    def test_talk_show_excluded(self):
        self.assertFalse(good_suggestion({"vote_count": 900, "vote_average": 7.5, "genre_ids": [10767]}))

    def test_turns_between_seeds(self):
        per_seed = [
            ("Eftersom du gav A 10", [_c("movie", 1), _c("movie", 2), _c("movie", 3)]),
            ("Eftersom du gav B 9", [_c("movie", 4), _c("movie", 5)]),
        ]
        out = interleave_fairly(per_seed, 4, set())
        self.assertEqual([c["tmdb_id"] for c in out], [1, 4, 2, 5])
        self.assertEqual(out[1]["reason"], "Eftersom du gav B 9")

    def test_watched_and_duplicates_are_skipped(self):
        per_seed = [
            ("A", [_c("movie", 1), _c("movie", 2)]),
            ("B", [_c("movie", 2), _c("series", 2), _c("movie", 3)]),
        ]
        out = interleave_fairly(per_seed, 10, {("movie", 1)})
        self.assertEqual([(c["type"], c["tmdb_id"]) for c in out], [("movie", 2), ("series", 2), ("movie", 3)])


class ReasonTests(unittest.TestCase):
    TODAY = date(2026, 12, 4)

    def test_premiere(self):
        self.assertEqual(reason_for({"type": "movie", "date": "2026-12-16"}, self.TODAY), "Premiär 16 dec")

    def test_new(self):
        self.assertEqual(reason_for({"type": "series", "date": "2026-11-20"}, self.TODAY), "Ny serie, populär just nu")

    def test_older(self):
        self.assertEqual(reason_for({"type": "movie", "date": "2020-01-01"}, self.TODAY), "Populär just nu")


class StatusTests(unittest.TestCase):
    def test_status(self):
        self.assertEqual(status_for({"collection_pct": 50}), "jellyfin")
        self.assertEqual(status_for({"collection_pct": 0, "is_monitored": True}), "requested")
        self.assertIsNone(status_for({}))


class NotInterestedTests(unittest.TestCase):
    def test_genres_are_counted(self):
        items = [{"key": "movie:1", "genres": [27, 53]}, {"key": "movie:2", "genres": [27]}]
        self.assertEqual(dislikes(items), {27: 2, 53: 1})

    def test_often_dismissed_genres_end_up_last(self):
        cards = [{"tmdb_id": 1, "genres": [27]}, {"tmdb_id": 2, "genres": [35]}, {"tmdb_id": 3, "genres": [53]}]
        out = sort_out_dislikes(cards, {27: 2, 53: 1})
        self.assertEqual([c["tmdb_id"] for c in out], [2, 3, 1])

    def test_key(self):
        self.assertEqual(key_for("series", 5), "series:5")

    def test_card_has_genres(self):
        self.assertEqual(card_from_tmdb({"id": 1, "title": "X", "genre_ids": [27, 53]}, "movie")["genres"], [27, 53])


class DirectorTests(unittest.TestCase):
    def test_only_directing_well_known_and_not_the_same(self):
        crew = [
            {"id": 1, "job": "Director", "title": "Dune", "vote_count": 9000, "poster_path": "/a"},
            {"id": 2, "job": "Writer", "title": "Skriven", "vote_count": 9000, "poster_path": "/b"},
            {"id": 3, "job": "Director", "title": "Okänd", "vote_count": 150, "poster_path": "/c"},
            {"id": 4, "job": "Director", "title": "Arrival", "vote_count": 12000, "poster_path": "/d"},
            {"id": 4, "job": "Director", "title": "Arrival", "vote_count": 12000, "poster_path": "/d"},
        ]
        self.assertEqual([c["title"] for c in director_movies(crew, exclude=1)], ["Arrival"])


class BestImageTests(unittest.TestCase):
    IMAGES = [
        {"file_path": "/en-low.png", "iso_639_1": "en", "vote_average": 3.0},
        {"file_path": "/en-high.png", "iso_639_1": "en", "vote_average": 5.5},
        {"file_path": "/textless.jpg", "iso_639_1": None, "vote_average": 4.0},
        {"file_path": "/xx.jpg", "iso_639_1": "xx", "vote_average": 6.0},
    ]

    def test_first_language_with_images_wins(self):
        self.assertEqual(best_image(self.IMAGES, ["sv", "en", None]), "/en-high.png")

    def test_textless_counts_xx_as_no_language(self):
        self.assertEqual(best_image(self.IMAGES, [None]), "/xx.jpg")

    def test_no_answer_without_a_hit(self):
        self.assertIsNone(best_image(self.IMAGES, ["sv"]))
        self.assertIsNone(best_image([], [None]))


class WideLogoTests(unittest.TestCase):
    def test_emblem_is_rejected(self):
        logos = [
            {"file_path": "/emblem.png", "iso_639_1": "en", "vote_average": 9, "aspect_ratio": 1.05},
            {"file_path": "/name.png", "iso_639_1": "en", "vote_average": 4, "aspect_ratio": 3.2},
        ]
        self.assertEqual(wide_logo(logos, ["en"]), "/name.png")

    def test_png_before_svg(self):
        logos = [
            {"file_path": "/a.svg", "iso_639_1": "en", "vote_average": 9, "aspect_ratio": 3},
            {"file_path": "/b.png", "iso_639_1": "en", "vote_average": 2, "aspect_ratio": 3},
            {"file_path": "/sv.svg", "iso_639_1": "sv", "vote_average": 1, "aspect_ratio": 3},
        ]
        self.assertEqual(wide_logo(logos, ["en"]), "/b.png")
        self.assertEqual(wide_logo(logos, ["sv", "en"]), "/sv.svg")

    def test_only_emblem_gives_no_logo(self):
        self.assertIsNone(wide_logo([{"file_path": "/e.png", "iso_639_1": "en", "width": 500, "height": 480}], ["en", None]))


class TestModeTests(unittest.TestCase):
    def test_old_test_mode_is_cleared(self):
        # The test mode's keys are old stored keys and keep their Swedish names.
        mobile = {"fordig_test": True, "fordig_testhog": [{"type": "movie", "tmdb_id": 1}], "theme": "cinema"}
        self.assertTrue(_clear_test_mode(mobile))
        self.assertEqual(mobile, {"theme": "cinema"})
        self.assertFalse(_clear_test_mode(mobile))
        self.assertFalse(_clear_test_mode({}))
        self.assertTrue(_clear_test_mode({"fordig_test": False}))


if __name__ == "__main__":
    unittest.main()
