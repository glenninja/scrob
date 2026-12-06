"""Tester för städningen av Att se (routers/mobil_attse.py). Fork-egen fil."""

import os
import unittest
from datetime import datetime

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")

from routers.mobil_attse import sedd_efter, serie_klar


class SerieKlarTests(unittest.TestCase):
    def test_alla_sedda(self):
        self.assertTrue(serie_klar({1: 8, 2: 10}, {1: 8, 2: 10}))

    def test_ett_kvar(self):
        self.assertFalse(serie_klar({1: 8, 2: 10}, {1: 8, 2: 9}))

    def test_specialavsnitt_raknas_inte(self):
        self.assertTrue(serie_klar({0: 3, 1: 8}, {1: 8}))

    def test_fler_sedda_an_tmdb_vet_om(self):
        self.assertTrue(serie_klar({1: 8}, {1: 9}))

    def test_utan_avsnittsdata_aldrig_klar(self):
        self.assertFalse(serie_klar({}, {1: 3}))
        self.assertFalse(serie_klar({0: 2}, {0: 2}))


class SeddEfterTests(unittest.TestCase):
    T = datetime(2026, 11, 1, 20, 0)

    def test_sedd_efter_tillagd(self):
        self.assertTrue(sedd_efter(datetime(2026, 11, 2), self.T))

    def test_sedd_fore_tillagd_ligger_kvar(self):
        # Lagd i Att se för att se om: ligger kvar tills jag ser den igen.
        self.assertFalse(sedd_efter(datetime(2026, 10, 1), self.T))

    def test_aldrig_sedd(self):
        self.assertFalse(sedd_efter(None, self.T))

    def test_okant_nar_tillagd(self):
        self.assertTrue(sedd_efter(datetime(2026, 10, 1), None))


class SerieAvslutadTests(unittest.TestCase):
    def test_avslutade(self):
        from routers.mobil_attse import serie_avslutad
        self.assertTrue(serie_avslutad("Ended"))
        self.assertTrue(serie_avslutad("Canceled"))

    def test_pagaende_och_okand(self):
        from routers.mobil_attse import serie_avslutad
        self.assertFalse(serie_avslutad("Returning Series"))
        self.assertFalse(serie_avslutad("In Production"))
        self.assertFalse(serie_avslutad(None))
