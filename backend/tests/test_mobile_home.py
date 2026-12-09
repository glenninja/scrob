"""Scrob Mobile – pure logic for Home (routers/mobile_home.py). Fork-only file."""
import copy
import os
import unittest
from datetime import date, datetime, timedelta
from types import SimpleNamespace

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")

from routers.mobile_home import (
    SkipIn, _dedupe, _read_mobile, _settings_out, _write_mobile, active, clean_sources, last_visit,
    migrate_mobile_preferences, movie_key, movies_in_progress, moved_preferences, new_from_radarr, new_from_sonarr,
    order_new, season_complete, season_fully_aired, season_key, smart_order, sort_queue, stack_controls_for, upcoming,
)


def _show(seasons, status="Ended", last=None, next_=None):
    data = {"seasons": seasons}
    if last:
        data["last_episode_to_air"] = last
    if next_:
        data["next_episode_to_air"] = next_
    return SimpleNamespace(tmdb_data=data, status=status)


TODAY = date(2026, 12, 4)


class SeasonFullyAiredTests(unittest.TestCase):
    def test_ended_series_gives_full_count(self):
        show = _show([{"season_number": 1, "episode_count": 8, "air_date": "2024-01-01"}])
        self.assertEqual(season_fully_aired(show, 1, TODAY), 8)

    def test_running_season_gives_zero(self):
        show = _show(
            [{"season_number": 2, "episode_count": 10, "air_date": "2026-11-01"}],
            status="Returning Series",
            last={"season_number": 2, "episode_number": 5, "air_date": "2026-11-29"},
            next_={"season_number": 2, "episode_number": 6, "air_date": "2026-12-06"},
        )
        self.assertEqual(season_fully_aired(show, 2, TODAY), 0)

    def test_finale_has_aired_gives_full_count(self):
        show = _show(
            [{"season_number": 2, "episode_count": 10, "air_date": "2026-10-01"}],
            status="Returning Series",
            last={"season_number": 2, "episode_number": 10, "air_date": "2026-12-01"},
        )
        self.assertEqual(season_fully_aired(show, 2, TODAY), 10)

    def test_specials_and_unknown_season_give_zero(self):
        show = _show([{"season_number": 0, "episode_count": 3}, {"season_number": 1, "episode_count": 6}])
        self.assertEqual(season_fully_aired(show, 0, TODAY), 0)
        self.assertEqual(season_fully_aired(show, 4, TODAY), 0)

    def test_missing_metadata_gives_zero(self):
        self.assertEqual(season_fully_aired(SimpleNamespace(tmdb_data=None, status=None), 1, TODAY), 0)


class SeasonCompleteTests(unittest.TestCase):
    def test_all_episodes_watched(self):
        self.assertTrue(season_complete({1, 2, 3}, 3))

    def test_one_episode_missing(self):
        self.assertFalse(season_complete({1, 3}, 3))

    def test_extra_episodes_do_not_matter(self):
        self.assertTrue(season_complete({1, 2, 3, 4}, 3))

    def test_zero_episodes_is_never_complete(self):
        self.assertFalse(season_complete(set(), 0))


class QueueTests(unittest.TestCase):
    def test_skipped_removed_and_most_recent_first(self):
        items = [
            {"key": movie_key(1), "watched_at": "2026-12-01T20:00:00"},
            {"key": season_key(7, 2), "watched_at": "2026-12-03T22:00:00"},
            {"key": movie_key(2), "watched_at": "2026-12-02T21:00:00"},
        ]
        q = sort_queue(items, {movie_key(2)})
        self.assertEqual([p["key"] for p in q], ["season:7:2", "movie:1"])

    def test_key_format_is_validated(self):
        SkipIn(key="movie:12")
        SkipIn(key="season:3:1")
        for bad in ("movie:", "season:3", "series:1", "movie:1;drop", "film:12", "sasong:3:1"):
            with self.assertRaises(Exception):
                SkipIn(key=bad)


class UpcomingTests(unittest.TestCase):
    def test_first_per_series_and_only_forward(self):
        e = [
            {"show_id": 10, "show_title": "Solsidan", "air_date": "2027-01-06", "season_number": 10, "episode_number": 2},
            {"show_id": 10, "show_title": "Solsidan", "air_date": "2026-12-30", "season_number": 10, "episode_number": 1},
            {"show_id": 11, "show_title": "Gammal", "air_date": "2026-12-01", "season_number": 1, "episode_number": 3},
        ]
        out = upcoming(e, TODAY)
        self.assertEqual(len(out), 1)
        self.assertEqual((out[0]["date"], out[0]["premiere"], out[0]["count"]), ("2026-12-30", True, 2))


NOW = datetime(2026, 12, 4, 18, 0)


class LastVisitTests(unittest.TestCase):
    def test_first_visit(self):
        compare, to_save = last_visit({}, NOW)
        self.assertIsNone(compare)
        self.assertEqual(to_save["home_last_visit"], NOW.isoformat())

    def test_new_visit_compares_with_previous(self):
        earlier = NOW - timedelta(days=2)
        compare, to_save = last_visit({"home_last_visit": earlier.isoformat()}, NOW)
        self.assertEqual(compare, earlier)
        self.assertEqual(to_save["home_previous_visit"], earlier.isoformat())

    def test_within_same_session_keeps_comparison(self):
        previous = NOW - timedelta(days=2)
        mobile = {"home_previous_visit": previous.isoformat(), "home_last_visit": (NOW - timedelta(minutes=5)).isoformat()}
        compare, _ = last_visit(mobile, NOW)
        self.assertEqual(compare, previous)


class ActiveTests(unittest.TestCase):
    def test_only_last_two_weeks(self):
        items = [
            {"show_id": 1, "last_watched_at": "2026-12-01T20:00:00"},
            {"show_id": 2, "last_watched_at": "2026-10-01T20:00:00"},
            {"show_id": 3, "last_watched_at": None},
        ]
        self.assertEqual([p["show_id"] for p in active(items, NOW)], [1])


def _episode(s, a, day, has_file=False, id_=None, tmdb=100):
    return {"id": id_ or s * 100 + a, "seasonNumber": s, "episodeNumber": a, "hasFile": has_file, "monitored": True,
            "airDateUtc": f"2026-12-{day:02d}T02:00:00Z",
            "series": {"title": "Serien", "tmdbId": tmdb, "tvdbId": 9, "images": [{"coverType": "poster", "remoteUrl": "https://x/p.jpg"}]}}


class SonarrTests(unittest.TestCase):
    def test_merged_per_series_and_watched_skipped(self):
        episodes = [_episode(2, 3, 1, has_file=True), _episode(2, 4, 2, has_file=True), _episode(2, 2, 1)]
        out = new_from_sonarr(episodes, set(), {("tmdb", 100, 2, 2)}, NOW - timedelta(days=5))
        self.assertEqual(len(out), 1)
        k = out[0]
        self.assertEqual((k["count"], k["season"], k["episode"], k["status"], k["text"]), (2, 2, 3, "jellyfin", "2 nya avsnitt"))
        self.assertTrue(k["is_new"])

    def test_status_downloading_and_missing(self):
        self.assertEqual(new_from_sonarr([_episode(1, 1, 3, id_=7)], {7}, set(), None)[0]["status"], "downloading")
        k = new_from_sonarr([_episode(1, 1, 3)], set(), set(), None)[0]
        self.assertEqual((k["status"], k["is_new"], k["text"]), ("missing", False, "Säsong 1, avsnitt 1"))

    def test_specials_do_not_count(self):
        self.assertEqual(new_from_sonarr([_episode(0, 1, 3)], set(), set(), None), [])


class RadarrTests(unittest.TestCase):
    START = NOW - timedelta(days=14)

    def test_digital_release_in_window(self):
        movies = [
            {"id": 1, "tmdbId": 10, "title": "A", "year": 2026, "monitored": True, "hasFile": True, "digitalRelease": "2026-12-01T00:00:00Z"},
            {"id": 2, "tmdbId": 11, "title": "B", "monitored": True, "hasFile": False, "inCinemas": "2026-12-01T00:00:00Z"},
            {"id": 3, "tmdbId": 12, "title": "C", "monitored": True, "hasFile": False, "physicalRelease": "2026-11-30T00:00:00Z"},
            {"id": 4, "tmdbId": 13, "title": "D", "monitored": True, "hasFile": True, "digitalRelease": "2026-12-02T00:00:00Z"},
        ]
        out = new_from_radarr(movies, {3}, {13}, None, self.START, NOW)
        self.assertEqual([(k["tmdb_id"], k["status"]) for k in out], [(10, "jellyfin"), (12, "downloading")])
        self.assertEqual(out[0]["text"], "Film från 2026")

    def test_order_most_recent_first(self):
        out = order_new([{"time": datetime(2026, 12, 1)}, {"time": datetime(2026, 12, 3)}])
        self.assertEqual([k["date"] for k in out], ["2026-12-03T00:00:00", "2026-12-01T00:00:00"])


class MoviesInProgressTests(unittest.TestCase):
    def test_time_left(self):
        items = [
            {"Name": "Dune", "ProviderIds": {"Tmdb": "693134"}, "RunTimeTicks": 166 * 600_000_000,
             "UserData": {"PlaybackPositionTicks": 94 * 600_000_000, "LastPlayedDate": "2026-12-03T21:00:00.000Z"}},
            {"Name": "Gammal", "ProviderIds": {"Tmdb": "1"}, "RunTimeTicks": 100,
             "UserData": {"PlaybackPositionTicks": 50, "LastPlayedDate": "2026-09-01T21:00:00Z"}},
        ]
        out = movies_in_progress(items, NOW)
        self.assertEqual(len(out), 1)
        self.assertEqual((out[0]["tmdb_id"], out[0]["minutes_left"]), (693134, 72))


class OrderTests(unittest.TestCase):
    def test_most_new_first_otherwise_fixed(self):
        self.assertEqual(smart_order({}), ["new", "continue", "ready", "upcoming"])
        self.assertEqual(smart_order({"ready": 2, "new": 1}), ["ready", "new", "continue", "upcoming"])

    def test_same_title_only_once(self):
        continue_ = [{"type": "series", "tmdb_id": 1}]
        new = [{"type": "series", "tmdb_id": 1, "is_new": True, "status": "downloading"}, {"type": "movie", "tmdb_id": 5, "is_new": False}]
        ready = [{"type": "movie", "tmdb_id": 5}, {"type": "movie", "tmdb_id": 6}, {"type": "series", "tmdb_id": 1}]
        new, ready = _dedupe(continue_, new, ready)
        self.assertEqual([n["tmdb_id"] for n in new], [5])
        self.assertEqual([r["tmdb_id"] for r in ready], [6])
        self.assertEqual((continue_[0]["is_new"], continue_[0]["status"]), (True, "downloading"))


class StackControlsTests(unittest.TestCase):
    def test_default_and_known_values(self):
        self.assertEqual(stack_controls_for({}), "both")
        self.assertEqual(stack_controls_for({"stack_controls": "swipe"}), "swipe")
        self.assertEqual(stack_controls_for({"stack_controls": "x"}), "both")


class SourcesChoiceTests(unittest.TestCase):
    def test_missing_gives_all(self):
        self.assertEqual(clean_sources(None), ["imdb", "rt", "audience"])

    def test_unknown_removed_and_fixed_order(self):
        self.assertEqual(clean_sources(["audience", "tmdb", "imdb"]), ["imdb", "audience"])

    def test_empty_list_means_none(self):
        self.assertEqual(clean_sources([]), [])
        out = _settings_out({"theme": "x", "sources": []})
        self.assertEqual((out["theme"], out["sources"]), ("cinema", []))


# ── The one-time move of preferences["mobil"] → preferences["mobile"] ─────────

OLD = {
    "tema": "biograf",
    "kallor": ["imdb", "publik"],
    "fordig_val": {"gillar": ["komedi", "scifi"], "undvik": ["skrack", "krig"], "fran_ar": 2000,
                   "typ": "serie", "utvalt_takt": "vecka"},
    "hog_styrning": "svep",
    "trailer_ljud": True,
    "hog_autostart": False,
    "betyg_hoppa": ["film:12", "sasong:3:1"],
    "hem_forra": "2026-12-01T10:00:00",
    "hem_senast": "2026-12-03T10:00:00",
    "begaran": {"film": {"profil": 4, "rotmapp": "/filmer"},
                "serie": {"profil": 1, "rotmapp": "/serier", "sasonger": "kommande"}},
    "begart": [{"typ": "film", "tmdb": 603, "tvdb": None}, {"typ": "serie", "tmdb": 83867, "tvdb": 393189}],
    "push": {"vapid": {"privat": "PRIVAT-NYCKEL", "publik": "PUBLIK-NYCKEL"}, "hemlig": "hemlighet-1234567890",
             "enheter": [{"endpoint": "https://web.push.apple.com/abc", "keys": {"p256dh": "P", "auth": "A"}}]},
    "ej_intresserad": [{"nyckel": "film:603", "genrer": [28, 878]}, {"nyckel": "serie:1399", "genrer": []}],
    "fordig_signaler": [{"nyckel": "serie:1399", "typ": "serie", "tmdb_id": 1399, "titel": "Game of Thrones",
                         "handling": "att_se", "genrer": [18], "tid": "2026-12-01T10:00:00"},
                        {"nyckel": "film:603", "typ": "film", "tmdb_id": 603, "titel": "Matrix",
                         "handling": "begar", "genrer": [28], "tid": "2026-12-02T10:00:00"},
                        {"nyckel": "film:604", "typ": "film", "tmdb_id": 604, "titel": "X",
                         "handling": "nej", "genrer": [], "tid": "2026-12-02T11:00:00"}],
    "fordig_visade": ["film:603", "serie:1399"],
    "utvalt": {"nyckel": "dag|2026-12-03", "kort": [{"typ": "film", "titel": "A"}]},
    "fordig": {"nyckel": "x", "kort": [{"typ": "film", "titel": "B"}]},
    "fordig_test": True,
    "fordig_testhog": [1, 2],
}

NEW = {
    "theme": "cinema",
    "sources": ["imdb", "audience"],
    "for_you_prefs": {"liked": ["comedy", "scifi"], "avoided": ["horror", "war"], "from_year": 2000,
                      "type": "series", "featured_cadence": "week"},
    "stack_controls": "swipe",
    "trailer_sound": True,
    "stack_autoplay": False,
    "rating_skipped": ["movie:12", "season:3:1"],
    "home_previous_visit": "2026-12-01T10:00:00",
    "home_last_visit": "2026-12-03T10:00:00",
    "request_defaults": {"movie": {"profile": 4, "root_folder": "/filmer"},
                         "series": {"profile": 1, "root_folder": "/serier", "seasons": "future"}},
    "requested": [{"type": "movie", "tmdb": 603, "tvdb": None}, {"type": "series", "tmdb": 83867, "tvdb": 393189}],
    "push": {"vapid": {"private": "PRIVAT-NYCKEL", "public": "PUBLIK-NYCKEL"}, "secret": "hemlighet-1234567890",
             "devices": [{"endpoint": "https://web.push.apple.com/abc", "keys": {"p256dh": "P", "auth": "A"}}]},
    "not_interested": [{"key": "movie:603", "genres": [28, 878]}, {"key": "series:1399", "genres": []}],
    "for_you_signals": [{"key": "series:1399", "type": "series", "tmdb_id": 1399, "title": "Game of Thrones",
                         "action": "watchlist", "genres": [18], "time": "2026-12-01T10:00:00"},
                        {"key": "movie:603", "type": "movie", "tmdb_id": 603, "title": "Matrix",
                         "action": "request", "genres": [28], "time": "2026-12-02T10:00:00"},
                        {"key": "movie:604", "type": "movie", "tmdb_id": 604, "title": "X",
                         "action": "not_interested", "genres": [], "time": "2026-12-02T11:00:00"}],
    "for_you_shown": ["movie:603", "series:1399"],
}


def _row(prefs):
    # A stand-in for the UserSettings row; flag_modified needs a mapped instance, so it is only
    # used for reading here, and writing is tested through moved_preferences.
    return SimpleNamespace(preferences=prefs)


class MigrateMobilePreferencesTests(unittest.TestCase):
    def test_old_data_becomes_new_data(self):
        self.assertEqual(migrate_mobile_preferences(copy.deepcopy(OLD)), NEW)

    def test_push_keys_secret_and_devices_are_kept_exactly(self):
        push = migrate_mobile_preferences(OLD)["push"]
        self.assertEqual(push["vapid"], {"private": OLD["push"]["vapid"]["privat"], "public": OLD["push"]["vapid"]["publik"]})
        self.assertEqual(push["secret"], OLD["push"]["hemlig"])
        self.assertEqual(push["devices"], OLD["push"]["enheter"])

    def test_cached_cards_and_test_mode_are_removed(self):
        out = migrate_mobile_preferences(OLD)
        for k in ("utvalt", "fordig", "fordig_test", "fordig_testhog", "featured", "for_you_stack"):
            self.assertNotIn(k, out)

    def test_old_input_is_not_changed(self):
        old = copy.deepcopy(OLD)
        migrate_mobile_preferences(old)
        self.assertEqual(old, OLD)

    def test_other_values_kept_and_unknown_keys_kept(self):
        out = migrate_mobile_preferences({"tema": "streaming", "kallor": ["rt"], "hog_styrning": "bada",
                                          "fordig_val": {"typ": "bada", "utvalt_takt": "dag", "gillar": ["action"]},
                                          "nagot_annat": 1})
        self.assertEqual(out["theme"], "streaming")
        self.assertEqual(out["sources"], ["rt"])
        self.assertEqual(out["stack_controls"], "both")
        self.assertEqual(out["for_you_prefs"], {"type": "both", "featured_cadence": "day", "liked": ["action"]})
        self.assertEqual(out["nagot_annat"], 1)

    def test_empty(self):
        self.assertEqual(migrate_mobile_preferences({}), {})
        self.assertEqual(migrate_mobile_preferences(None), {})


class MovedPreferencesTests(unittest.TestCase):
    def test_old_is_moved_and_removed(self):
        prefs = {"other": {"x": 1}, "mobil": copy.deepcopy(OLD)}
        out = moved_preferences(prefs)
        self.assertEqual(out, {"other": {"x": 1}, "mobile": NEW})
        self.assertIn("mobil", prefs)  # the input itself is left alone

    def test_already_moved_is_left_untouched(self):
        prefs = {"mobile": {"theme": "scrob", "for_you_prefs": {"liked": ["komedi"]}}}
        self.assertIsNone(moved_preferences(prefs))
        self.assertIsNone(moved_preferences({}))

    def test_new_values_win_when_both_exist(self):
        prefs = {"mobil": copy.deepcopy(OLD), "mobile": {"theme": "scrob", "stack_autoplay": True}}
        out = moved_preferences(prefs)
        self.assertNotIn("mobil", out)
        self.assertEqual(out["mobile"]["theme"], "scrob")
        self.assertTrue(out["mobile"]["stack_autoplay"])
        self.assertEqual(out["mobile"]["push"], NEW["push"])  # filled in from the old values

    def test_read_sees_moved_result_without_saving(self):
        row = _row({"mobil": copy.deepcopy(OLD)})
        self.assertEqual(_read_mobile(row), NEW)
        self.assertEqual(set(row.preferences), {"mobil"})

    def test_read_of_new_and_missing(self):
        self.assertEqual(_read_mobile(_row({"mobile": {"theme": "scrob"}})), {"theme": "scrob"})
        self.assertEqual(_read_mobile(_row(None)), {})
        self.assertEqual(_read_mobile(None), {})

    def test_write_saves_the_move(self):
        from models.users import UserSettings
        row = UserSettings(user_id=1, preferences={"other": 1, "mobil": copy.deepcopy(OLD)})
        mobile = _write_mobile(row)
        mobile["theme"] = "streaming"
        self.assertNotIn("mobil", row.preferences)
        self.assertEqual(row.preferences["other"], 1)
        self.assertEqual(row.preferences["mobile"], {**NEW, "theme": "streaming"})

    def test_write_leaves_moved_data_alone(self):
        from models.users import UserSettings
        row = UserSettings(user_id=1, preferences={"mobile": copy.deepcopy(NEW)})
        _write_mobile(row)
        self.assertEqual(row.preferences, {"mobile": NEW})


if __name__ == "__main__":
    unittest.main()
