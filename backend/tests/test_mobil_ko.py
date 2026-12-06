"""Procent för det som laddas ner (core/mobil_kallor.py, Hem). Fork-egen fil."""

import os
import unittest
from datetime import datetime

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")

from core.mobil_kallor import ko_per_tmdb, procent
from routers.mobil_hem import nytt_fran_radarr, nytt_fran_sonarr

NU = datetime(2026, 12, 6, 12)  # naiv UTC, som i mobil_hem


class ProcentTests(unittest.TestCase):
    def test_procent(self):
        self.assertEqual(procent(1000, 580), 42)
        self.assertEqual(procent(1000, 0), 100)
        self.assertIsNone(procent(0, 0))

    def test_per_tmdb_summerar_avsnitt(self):
        poster = [
            {"series": {"tmdbId": 5}, "size": 100, "sizeleft": 50},
            {"series": {"tmdbId": 5}, "size": 100, "sizeleft": 0},
            {"movie": {"tmdbId": 9}, "size": 10, "sizeleft": 10},
        ]
        self.assertEqual(ko_per_tmdb(poster, "series"), {5: (200.0, 50.0)})
        self.assertEqual(ko_per_tmdb(poster, "movie"), {9: (10.0, 10.0)})


class HemProcentTests(unittest.TestCase):
    def test_serie_far_procent(self):
        e = {"id": 7, "seasonNumber": 1, "episodeNumber": 3, "airDateUtc": "2026-12-05T20:00:00Z",
             "series": {"tmdbId": 1, "title": "X"}, "hasFile": False}
        k = nytt_fran_sonarr([e], {7: (1000.0, 250.0)}, set(), None)[0]
        self.assertEqual((k["status"], k["procent"]), ("laddas", 75))

    def test_mangd_utan_storlek_ger_ingen_procent(self):
        e = {"id": 7, "seasonNumber": 1, "episodeNumber": 3, "airDateUtc": "2026-12-05T20:00:00Z",
             "series": {"tmdbId": 1, "title": "X"}, "hasFile": False}
        k = nytt_fran_sonarr([e], {7}, set(), None)[0]
        self.assertEqual((k["status"], k["procent"]), ("laddas", None))

    def test_film_far_procent(self):
        f = {"id": 3, "tmdbId": 11, "title": "Y", "digitalRelease": "2026-12-01T00:00:00Z", "hasFile": False}
        k = nytt_fran_radarr([f], {3: (100.0, 40.0)}, set(), None, datetime(2026, 11, 20), NU)[0]
        self.assertEqual((k["status"], k["procent"]), ("laddas", 60))
