"""Tests for the watchlist cleanup (routers/mobile_watchlist.py). Fork-owned file."""

import os
import unittest
from datetime import datetime

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")

from routers.mobile_watchlist import series_complete, series_ended, watched_after


class SeriesCompleteTests(unittest.TestCase):
    def test_all_watched(self):
        self.assertTrue(series_complete({1: 8, 2: 10}, {1: 8, 2: 10}))

    def test_one_left(self):
        self.assertFalse(series_complete({1: 8, 2: 10}, {1: 8, 2: 9}))

    def test_specials_do_not_count(self):
        self.assertTrue(series_complete({0: 3, 1: 8}, {1: 8}))

    def test_more_watched_than_tmdb_knows_about(self):
        self.assertTrue(series_complete({1: 8}, {1: 9}))

    def test_without_episode_data_never_complete(self):
        self.assertFalse(series_complete({}, {1: 3}))
        self.assertFalse(series_complete({0: 2}, {0: 2}))


class WatchedAfterTests(unittest.TestCase):
    T = datetime(2026, 11, 1, 20, 0)

    def test_watched_after_added(self):
        self.assertTrue(watched_after(datetime(2026, 11, 2), self.T))

    def test_watched_before_added_stays(self):
        # Added to the watchlist to rewatch: stays until I watch it again.
        self.assertFalse(watched_after(datetime(2026, 10, 1), self.T))

    def test_never_watched(self):
        self.assertFalse(watched_after(None, self.T))

    def test_unknown_when_added(self):
        self.assertTrue(watched_after(datetime(2026, 10, 1), None))


class SeriesEndedTests(unittest.TestCase):
    def test_ended(self):
        self.assertTrue(series_ended("Ended"))
        self.assertTrue(series_ended("Canceled"))

    def test_ongoing_and_unknown(self):
        self.assertFalse(series_ended("Returning Series"))
        self.assertFalse(series_ended("In Production"))
        self.assertFalse(series_ended(None))
