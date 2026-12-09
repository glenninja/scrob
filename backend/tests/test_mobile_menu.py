import os
import unittest

os.environ.setdefault("SECRET_KEY", "test-" + "x" * 40)
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://u:p@localhost/test")

from routers.mobile_menu import has_files, missing_seasons  # noqa: E402


class HasFilesTests(unittest.TestCase):
    def test_movie(self):
        self.assertTrue(has_files("movie", {"id": 1, "hasFile": True}))
        self.assertFalse(has_files("movie", {"id": 1, "hasFile": False}))
        self.assertFalse(has_files("movie", None))

    def test_series(self):
        self.assertTrue(has_files("series", {"id": 2, "statistics": {"episodeFileCount": 3}}))
        self.assertFalse(has_files("series", {"id": 2, "statistics": {"episodeFileCount": 0}}))
        self.assertFalse(has_files("series", {"statistics": {"episodeFileCount": 3}}))


class MissingSeasonsTests(unittest.TestCase):
    def test_unmonitored_with_episodes(self):
        item = {"id": 5, "seasons": [
            {"seasonNumber": 0, "monitored": False, "statistics": {"totalEpisodeCount": 4}},
            {"seasonNumber": 1, "monitored": True, "statistics": {"totalEpisodeCount": 9}},
            {"seasonNumber": 2, "monitored": False, "statistics": {"totalEpisodeCount": 10}},
            {"seasonNumber": 3, "monitored": False, "statistics": {"totalEpisodeCount": 0}},
        ]}
        self.assertEqual(missing_seasons(item), [2])

    def test_not_in_sonarr(self):
        self.assertEqual(missing_seasons(None), [])
        self.assertEqual(missing_seasons({"seasons": []}), [])
