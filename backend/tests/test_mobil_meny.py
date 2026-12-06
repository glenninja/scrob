import os
import unittest

os.environ.setdefault("SECRET_KEY", "test-" + "x" * 40)
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://u:p@localhost/test")

from routers.mobil_meny import har_filer, saknade_sasonger  # noqa: E402


class HarFilerTests(unittest.TestCase):
    def test_film(self):
        self.assertTrue(har_filer("film", {"id": 1, "hasFile": True}))
        self.assertFalse(har_filer("film", {"id": 1, "hasFile": False}))
        self.assertFalse(har_filer("film", None))

    def test_serie(self):
        self.assertTrue(har_filer("serie", {"id": 2, "statistics": {"episodeFileCount": 3}}))
        self.assertFalse(har_filer("serie", {"id": 2, "statistics": {"episodeFileCount": 0}}))
        self.assertFalse(har_filer("serie", {"statistics": {"episodeFileCount": 3}}))


class SaknadeSasongerTests(unittest.TestCase):
    def test_obevakade_med_avsnitt(self):
        post = {"id": 5, "seasons": [
            {"seasonNumber": 0, "monitored": False, "statistics": {"totalEpisodeCount": 4}},
            {"seasonNumber": 1, "monitored": True, "statistics": {"totalEpisodeCount": 9}},
            {"seasonNumber": 2, "monitored": False, "statistics": {"totalEpisodeCount": 10}},
            {"seasonNumber": 3, "monitored": False, "statistics": {"totalEpisodeCount": 0}},
        ]}
        self.assertEqual(saknade_sasonger(post), [2])

    def test_inte_i_sonarr(self):
        self.assertEqual(saknade_sasonger(None), [])
        self.assertEqual(saknade_sasonger({"seasons": []}), [])
