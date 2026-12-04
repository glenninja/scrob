"""Scrob Mobil – ren logik för Hem (routers/mobil_hem.py). Fork-egen fil."""
import os
import unittest
from datetime import date
from types import SimpleNamespace

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")

from routers.mobil_hem import HoppaIn, nyckel_film, nyckel_sasong, sasong_fardigsand, sasong_klar, sortera_ko


def _show(seasons, status="Ended", last=None, next_=None):
    data = {"seasons": seasons}
    if last:
        data["last_episode_to_air"] = last
    if next_:
        data["next_episode_to_air"] = next_
    return SimpleNamespace(tmdb_data=data, status=status)


IDAG = date(2026, 12, 4)


class SasongFardigsandTests(unittest.TestCase):
    def test_avslutad_serie_ger_fullt_antal(self):
        show = _show([{"season_number": 1, "episode_count": 8, "air_date": "2024-01-01"}])
        self.assertEqual(sasong_fardigsand(show, 1, IDAG), 8)

    def test_pagaende_sasong_ger_noll(self):
        show = _show(
            [{"season_number": 2, "episode_count": 10, "air_date": "2026-11-01"}],
            status="Returning Series",
            last={"season_number": 2, "episode_number": 5, "air_date": "2026-11-29"},
            next_={"season_number": 2, "episode_number": 6, "air_date": "2026-12-06"},
        )
        self.assertEqual(sasong_fardigsand(show, 2, IDAG), 0)

    def test_finalen_har_sants_ger_fullt_antal(self):
        show = _show(
            [{"season_number": 2, "episode_count": 10, "air_date": "2026-10-01"}],
            status="Returning Series",
            last={"season_number": 2, "episode_number": 10, "air_date": "2026-12-01"},
        )
        self.assertEqual(sasong_fardigsand(show, 2, IDAG), 10)

    def test_specialavsnitt_och_okand_sasong_ger_noll(self):
        show = _show([{"season_number": 0, "episode_count": 3}, {"season_number": 1, "episode_count": 6}])
        self.assertEqual(sasong_fardigsand(show, 0, IDAG), 0)
        self.assertEqual(sasong_fardigsand(show, 4, IDAG), 0)

    def test_saknad_metadata_ger_noll(self):
        self.assertEqual(sasong_fardigsand(SimpleNamespace(tmdb_data=None, status=None), 1, IDAG), 0)


class SasongKlarTests(unittest.TestCase):
    def test_alla_avsnitt_sedda(self):
        self.assertTrue(sasong_klar({1, 2, 3}, 3))

    def test_ett_avsnitt_saknas(self):
        self.assertFalse(sasong_klar({1, 3}, 3))

    def test_extra_avsnitt_gor_inget(self):
        self.assertTrue(sasong_klar({1, 2, 3, 4}, 3))

    def test_noll_avsnitt_ar_aldrig_klar(self):
        self.assertFalse(sasong_klar(set(), 0))


class KoTests(unittest.TestCase):
    def test_hoppade_tas_bort_och_senast_sett_forst(self):
        poster = [
            {"nyckel": nyckel_film(1), "sett": "2026-12-01T20:00:00"},
            {"nyckel": nyckel_sasong(7, 2), "sett": "2026-12-03T22:00:00"},
            {"nyckel": nyckel_film(2), "sett": "2026-12-02T21:00:00"},
        ]
        ko = sortera_ko(poster, {nyckel_film(2)})
        self.assertEqual([p["nyckel"] for p in ko], ["sasong:7:2", "film:1"])

    def test_nyckelformat_valideras(self):
        HoppaIn(nyckel="film:12")
        HoppaIn(nyckel="sasong:3:1")
        for fel in ("film:", "sasong:3", "serie:1", "film:1;drop"):
            with self.assertRaises(Exception):
                HoppaIn(nyckel=fel)


if __name__ == "__main__":
    unittest.main()
