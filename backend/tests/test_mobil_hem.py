"""Scrob Mobil – ren logik för Hem (routers/mobil_hem.py). Fork-egen fil."""
import os
import unittest
from datetime import date, datetime, timedelta
from types import SimpleNamespace

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")

from routers.mobil_hem import (
    HoppaIn, _installningar_ut, _sla_ihop, aktiva, film_fortsatt, kommande, nyckel_film, nyckel_sasong, nytt_fran_radarr,
    nytt_fran_sonarr, ordna_nytt, rensa_kallor, sasong_fardigsand, sasong_klar, sen_sist, smart_ordning, sortera_ko,
    styrning_for,
)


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


class KommandeTests(unittest.TestCase):
    def test_forsta_per_serie_och_bara_framat(self):
        e = [
            {"show_id": 10, "show_title": "Solsidan", "air_date": "2027-01-06", "season_number": 10, "episode_number": 2},
            {"show_id": 10, "show_title": "Solsidan", "air_date": "2026-12-30", "season_number": 10, "episode_number": 1},
            {"show_id": 11, "show_title": "Gammal", "air_date": "2026-12-01", "season_number": 1, "episode_number": 3},
        ]
        ut = kommande(e, IDAG)
        self.assertEqual(len(ut), 1)
        self.assertEqual((ut[0]["datum"], ut[0]["premiar"], ut[0]["antal"]), ("2026-12-30", True, 2))


NU = datetime(2026, 12, 4, 18, 0)


class SenSistTests(unittest.TestCase):
    def test_forsta_besoket(self):
        jamfor, spara = sen_sist({}, NU)
        self.assertIsNone(jamfor)
        self.assertEqual(spara["hem_senast"], NU.isoformat())

    def test_nytt_besok_jamfor_med_forra(self):
        tidigare = NU - timedelta(days=2)
        jamfor, spara = sen_sist({"hem_senast": tidigare.isoformat()}, NU)
        self.assertEqual(jamfor, tidigare)
        self.assertEqual(spara["hem_forra"], tidigare.isoformat())

    def test_inom_samma_session_behalls_jamforelsen(self):
        forra = NU - timedelta(days=2)
        mobil = {"hem_forra": forra.isoformat(), "hem_senast": (NU - timedelta(minutes=5)).isoformat()}
        jamfor, _ = sen_sist(mobil, NU)
        self.assertEqual(jamfor, forra)


class AktivaTests(unittest.TestCase):
    def test_bara_senaste_tva_veckorna(self):
        poster = [
            {"show_id": 1, "last_watched_at": "2026-12-01T20:00:00"},
            {"show_id": 2, "last_watched_at": "2026-10-01T20:00:00"},
            {"show_id": 3, "last_watched_at": None},
        ]
        self.assertEqual([p["show_id"] for p in aktiva(poster, NU)], [1])


def _avsnitt(s, a, dag, fil=False, id_=None, tmdb=100):
    return {"id": id_ or s * 100 + a, "seasonNumber": s, "episodeNumber": a, "hasFile": fil, "monitored": True,
            "airDateUtc": f"2026-12-{dag:02d}T02:00:00Z",
            "series": {"title": "Serien", "tmdbId": tmdb, "tvdbId": 9, "images": [{"coverType": "poster", "remoteUrl": "https://x/p.jpg"}]}}


class SonarrTests(unittest.TestCase):
    def test_slas_ihop_per_serie_och_sedda_hoppas_over(self):
        avsnitt = [_avsnitt(2, 3, 1, fil=True), _avsnitt(2, 4, 2, fil=True), _avsnitt(2, 2, 1)]
        ut = nytt_fran_sonarr(avsnitt, set(), {("tmdb", 100, 2, 2)}, NU - timedelta(days=5))
        self.assertEqual(len(ut), 1)
        k = ut[0]
        self.assertEqual((k["antal"], k["sasong"], k["avsnitt"], k["status"], k["text"]), (2, 2, 3, "jellyfin", "2 nya avsnitt"))
        self.assertTrue(k["ny"])

    def test_status_laddas_och_saknas(self):
        self.assertEqual(nytt_fran_sonarr([_avsnitt(1, 1, 3, id_=7)], {7}, set(), None)[0]["status"], "laddas")
        k = nytt_fran_sonarr([_avsnitt(1, 1, 3)], set(), set(), None)[0]
        self.assertEqual((k["status"], k["ny"], k["text"]), ("saknas", False, "Säsong 1, avsnitt 1"))

    def test_specialavsnitt_raknas_inte(self):
        self.assertEqual(nytt_fran_sonarr([_avsnitt(0, 1, 3)], set(), set(), None), [])


class RadarrTests(unittest.TestCase):
    START = NU - timedelta(days=14)

    def test_digital_release_i_fonstret(self):
        filmer = [
            {"id": 1, "tmdbId": 10, "title": "A", "year": 2026, "monitored": True, "hasFile": True, "digitalRelease": "2026-12-01T00:00:00Z"},
            {"id": 2, "tmdbId": 11, "title": "B", "monitored": True, "hasFile": False, "inCinemas": "2026-12-01T00:00:00Z"},
            {"id": 3, "tmdbId": 12, "title": "C", "monitored": True, "hasFile": False, "physicalRelease": "2026-11-30T00:00:00Z"},
            {"id": 4, "tmdbId": 13, "title": "D", "monitored": True, "hasFile": True, "digitalRelease": "2026-12-02T00:00:00Z"},
        ]
        ut = nytt_fran_radarr(filmer, {3}, {13}, None, self.START, NU)
        self.assertEqual([(k["tmdb_id"], k["status"]) for k in ut], [(10, "jellyfin"), (12, "laddas")])
        self.assertEqual(ut[0]["text"], "Film från 2026")

    def test_ordna_senast_forst(self):
        ut = ordna_nytt([{"tid": datetime(2026, 12, 1)}, {"tid": datetime(2026, 12, 3)}])
        self.assertEqual([k["datum"] for k in ut], ["2026-12-03T00:00:00", "2026-12-01T00:00:00"])


class FilmFortsattTests(unittest.TestCase):
    def test_tid_kvar(self):
        poster = [
            {"Name": "Dune", "ProviderIds": {"Tmdb": "693134"}, "RunTimeTicks": 166 * 600_000_000,
             "UserData": {"PlaybackPositionTicks": 94 * 600_000_000, "LastPlayedDate": "2026-12-03T21:00:00.000Z"}},
            {"Name": "Gammal", "ProviderIds": {"Tmdb": "1"}, "RunTimeTicks": 100,
             "UserData": {"PlaybackPositionTicks": 50, "LastPlayedDate": "2026-09-01T21:00:00Z"}},
        ]
        ut = film_fortsatt(poster, NU)
        self.assertEqual(len(ut), 1)
        self.assertEqual((ut[0]["tmdb_id"], ut[0]["kvar_min"]), (693134, 72))


class OrdningTests(unittest.TestCase):
    def test_mest_nytt_forst_annars_fast(self):
        self.assertEqual(smart_ordning({}), ["nytt", "fortsatt", "redo", "kommer"])
        self.assertEqual(smart_ordning({"redo": 2, "nytt": 1}), ["redo", "nytt", "fortsatt", "kommer"])

    def test_samma_titel_bara_en_gang(self):
        fortsatt = [{"typ": "serie", "tmdb_id": 1}]
        nytt = [{"typ": "serie", "tmdb_id": 1, "ny": True, "status": "laddas"}, {"typ": "film", "tmdb_id": 5, "ny": False}]
        redo = [{"typ": "film", "tmdb_id": 5}, {"typ": "film", "tmdb_id": 6}, {"typ": "serie", "tmdb_id": 1}]
        nytt, redo = _sla_ihop(fortsatt, nytt, redo)
        self.assertEqual([n["tmdb_id"] for n in nytt], [5])
        self.assertEqual([r["tmdb_id"] for r in redo], [6])
        self.assertEqual((fortsatt[0]["ny"], fortsatt[0]["status"]), (True, "laddas"))


class StyrningTests(unittest.TestCase):
    def test_standard_och_kanda_varden(self):
        self.assertEqual(styrning_for({}), "bada")
        self.assertEqual(styrning_for({"hog_styrning": "svep"}), "svep")
        self.assertEqual(styrning_for({"hog_styrning": "x"}), "bada")


class KallorValTests(unittest.TestCase):
    def test_saknas_ger_alla(self):
        self.assertEqual(rensa_kallor(None), ["imdb", "rt", "publik"])

    def test_okanda_bort_och_fast_ordning(self):
        self.assertEqual(rensa_kallor(["publik", "tmdb", "imdb"]), ["imdb", "publik"])

    def test_tom_lista_betyder_inga(self):
        self.assertEqual(rensa_kallor([]), [])
        ut = _installningar_ut({"tema": "x", "kallor": []})
        self.assertEqual((ut["tema"], ut["kallor"]), ("biograf", []))


if __name__ == "__main__":
    unittest.main()
