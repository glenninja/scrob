"""Scrob Mobile – pure logic for requests (routers/mobile_requests.py). Fork-only file."""
import os
import unittest

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")

from routers.mobile_requests import (
    defaults, monitor_new_items, movie_status, profiles_out, root_folders_out, seasons_from_sonarr, selected_seasons,
    series_status, time_left,
)


class TimeLeftTests(unittest.TestCase):
    def test_minutes_hours_days(self):
        self.assertEqual(time_left("00:12:30"), "12 min")
        self.assertEqual(time_left("00:00:20"), "1 min")
        self.assertEqual(time_left("02:05:00"), "2 h 5 min")
        self.assertEqual(time_left("03:00:00"), "3 h")
        self.assertEqual(time_left("1.04:00:00"), "1 d 4 h")

    def test_missing_or_broken(self):
        self.assertIsNone(time_left(None))
        self.assertIsNone(time_left("snart"))


class MovieStatusTests(unittest.TestCase):
    def test_not_there(self):
        self.assertEqual(movie_status(None, []), {"stage": "none"})

    def test_downloaded(self):
        self.assertEqual(movie_status({"id": 1, "hasFile": True, "monitored": True}, [])["stage"], "downloaded")

    def test_downloading_with_percent(self):
        s = movie_status({"id": 1, "monitored": True, "isAvailable": True},
                         [{"size": 1000, "sizeleft": 250, "timeleft": "00:10:00"}])
        self.assertEqual(s, {"stage": "downloading", "percent": 75, "time_left": "10 min"})

    def test_waiting_for_release(self):
        self.assertEqual(movie_status({"id": 1, "monitored": True, "isAvailable": False}, [])["stage"], "waiting")

    def test_requested(self):
        self.assertEqual(movie_status({"id": 1, "monitored": True, "isAvailable": True}, [])["stage"], "requested")

    def test_unmonitored_without_file_does_not_count(self):
        self.assertEqual(movie_status({"id": 1, "monitored": False, "isAvailable": True}, [])["stage"], "none")


class SeriesStatusTests(unittest.TestCase):
    def _s(self, files, episodes, monitored=True):
        return {"id": 5, "monitored": True, "statistics": {"episodeFileCount": files, "episodeCount": episodes},
                "seasons": [{"seasonNumber": 0, "monitored": False}, {"seasonNumber": 1, "monitored": monitored}]}

    def test_downloaded(self):
        self.assertEqual(series_status(self._s(10, 10), [])["stage"], "downloaded")

    def test_requested(self):
        self.assertEqual(series_status(self._s(3, 10), [])["stage"], "requested")

    def test_waiting_when_nothing_aired(self):
        self.assertEqual(series_status(self._s(0, 0), [])["stage"], "waiting")

    def test_downloading_sums_queue(self):
        s = series_status(self._s(3, 10), [{"size": 100, "sizeleft": 100, "timeleft": "00:05:00"},
                                           {"size": 100, "sizeleft": 0, "timeleft": "00:20:00"}])
        self.assertEqual(s, {"stage": "downloading", "percent": 50, "time_left": "20 min"})

    def test_not_there(self):
        self.assertEqual(series_status(None, [])["stage"], "none")


class SeasonTests(unittest.TestCase):
    def test_without_specials(self):
        s = seasons_from_sonarr([
            {"seasonNumber": 2, "monitored": False, "statistics": {"episodeFileCount": 0, "totalEpisodeCount": 8}},
            {"seasonNumber": 0, "monitored": False},
            {"seasonNumber": 1, "monitored": True, "statistics": {"episodeFileCount": 10, "totalEpisodeCount": 10}},
        ])
        self.assertEqual([x["number"] for x in s], [1, 2])
        self.assertEqual(s[0], {"number": 1, "monitored": True, "files": 10, "episodes": 10})

    def test_selected_seasons(self):
        self.assertEqual(selected_seasons([0, 1, 2, 3], "all", None), {1, 2, 3})
        self.assertEqual(selected_seasons([1, 2, 3], "future", None), set())
        self.assertEqual(selected_seasons([1, 2, 3], "selected", [2, 9]), {2})

    def test_never_removes_monitoring(self):
        self.assertEqual(selected_seasons([1, 2, 3], "selected", [3], already={1}), {1, 3})
        self.assertEqual(selected_seasons([1, 2, 3], "future", None, already={2}), {2})

    def test_monitor_new_items(self):
        self.assertEqual(monitor_new_items("all"), "all")
        self.assertEqual(monitor_new_items("future"), "all")
        self.assertEqual(monitor_new_items("selected"), "none")


class DefaultsTests(unittest.TestCase):
    P = profiles_out([{"id": 1, "name": "HD-1080p"}, {"id": 4, "name": "Ultra-HD"}])
    R = root_folders_out([{"path": "/filmer", "freeSpace": 5e12}, {"path": "/barn"}])

    def test_latest_choice_first(self):
        f = defaults({"profile": 4, "root_folder": "/barn", "seasons": "future"}, self.P, self.R, 1, "/filmer")
        self.assertEqual(f, {"profile": 4, "root_folder": "/barn", "seasons": "future"})

    def test_default_if_nothing_saved(self):
        self.assertEqual(defaults(None, self.P, self.R, "1", "/filmer"), {"profile": 1, "root_folder": "/filmer", "seasons": "all"})

    def test_removed_profile_falls_back(self):
        f = defaults({"profile": 99, "root_folder": "/borta"}, self.P, self.R, None, None)
        self.assertEqual((f["profile"], f["root_folder"]), (1, "/filmer"))

    def test_free_space(self):
        self.assertEqual(self.R[0], {"path": "/filmer", "free_gb": 5000})
        self.assertEqual(self.R[1]["free_gb"], None)


if __name__ == "__main__":
    unittest.main()
