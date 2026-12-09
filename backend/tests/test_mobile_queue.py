"""Percent for what is downloading (core/mobile_sources.py, Home). Fork-only file."""

import os
import unittest
from datetime import datetime

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")

from core.mobile_sources import percent, queue_by_tmdb
from routers.mobile_home import new_from_radarr, new_from_sonarr

NOW = datetime(2026, 12, 6, 12)  # naive UTC, as in mobile_home


class PercentTests(unittest.TestCase):
    def test_percent(self):
        self.assertEqual(percent(1000, 580), 42)
        self.assertEqual(percent(1000, 0), 100)
        self.assertIsNone(percent(0, 0))

    def test_by_tmdb_sums_episodes(self):
        records = [
            {"series": {"tmdbId": 5}, "size": 100, "sizeleft": 50},
            {"series": {"tmdbId": 5}, "size": 100, "sizeleft": 0},
            {"movie": {"tmdbId": 9}, "size": 10, "sizeleft": 10},
        ]
        self.assertEqual(queue_by_tmdb(records, "series"), {5: (200.0, 50.0)})
        self.assertEqual(queue_by_tmdb(records, "movie"), {9: (10.0, 10.0)})


class HomePercentTests(unittest.TestCase):
    EPISODE = {"id": 7, "seasonNumber": 1, "episodeNumber": 3, "airDateUtc": "2026-12-05T20:00:00Z",
               "series": {"tmdbId": 1, "title": "X"}, "hasFile": False}

    def test_series_gets_percent(self):
        k = new_from_sonarr([dict(self.EPISODE)], {7: (1000.0, 250.0)}, set(), None)[0]
        self.assertEqual((k["status"], k["percent"]), ("downloading", 75))

    def test_set_without_size_gives_no_percent(self):
        k = new_from_sonarr([dict(self.EPISODE)], {7}, set(), None)[0]
        self.assertEqual((k["status"], k["percent"]), ("downloading", None))

    def test_movie_gets_percent(self):
        f = {"id": 3, "tmdbId": 11, "title": "Y", "digitalRelease": "2026-12-01T00:00:00Z", "hasFile": False}
        k = new_from_radarr([f], {3: (100.0, 40.0)}, set(), None, datetime(2026, 11, 20), NOW)[0]
        self.assertEqual((k["status"], k["percent"]), ("downloading", 60))
