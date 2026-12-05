"""Scrob Mobil – ren logik för begäran (routers/mobil_begaran.py). Fork-egen fil."""
import os
import unittest

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")

from routers.mobil_begaran import (
    bevaka_nya, film_status, forval, profiler_ut, rotmappar_ut, sasonger_fran_sonarr, serie_status, tid_kvar,
    valda_sasonger,
)


class TidKvarTests(unittest.TestCase):
    def test_minuter_timmar_dagar(self):
        self.assertEqual(tid_kvar("00:12:30"), "12 min")
        self.assertEqual(tid_kvar("00:00:20"), "1 min")
        self.assertEqual(tid_kvar("02:05:00"), "2 h 5 min")
        self.assertEqual(tid_kvar("03:00:00"), "3 h")
        self.assertEqual(tid_kvar("1.04:00:00"), "1 d 4 h")

    def test_saknas_eller_trasig(self):
        self.assertIsNone(tid_kvar(None))
        self.assertIsNone(tid_kvar("snart"))


class FilmStatusTests(unittest.TestCase):
    def test_finns_inte(self):
        self.assertEqual(film_status(None, []), {"steg": "ingen"})

    def test_klar(self):
        self.assertEqual(film_status({"id": 1, "hasFile": True, "monitored": True}, [])["steg"], "klar")

    def test_hamtas_med_procent(self):
        s = film_status({"id": 1, "monitored": True, "isAvailable": True},
                        [{"size": 1000, "sizeleft": 250, "timeleft": "00:10:00"}])
        self.assertEqual(s, {"steg": "hamtas", "procent": 75, "kvar": "10 min"})

    def test_vantar_pa_release(self):
        self.assertEqual(film_status({"id": 1, "monitored": True, "isAvailable": False}, [])["steg"], "vantar")

    def test_begard(self):
        self.assertEqual(film_status({"id": 1, "monitored": True, "isAvailable": True}, [])["steg"], "begard")

    def test_obevakad_utan_fil_raknas_inte(self):
        self.assertEqual(film_status({"id": 1, "monitored": False, "isAvailable": True}, [])["steg"], "ingen")


class SerieStatusTests(unittest.TestCase):
    def _s(self, filer, avsnitt, bevakad=True):
        return {"id": 5, "monitored": True, "statistics": {"episodeFileCount": filer, "episodeCount": avsnitt},
                "seasons": [{"seasonNumber": 0, "monitored": False}, {"seasonNumber": 1, "monitored": bevakad}]}

    def test_klar(self):
        self.assertEqual(serie_status(self._s(10, 10), [])["steg"], "klar")

    def test_begard(self):
        self.assertEqual(serie_status(self._s(3, 10), [])["steg"], "begard")

    def test_vantar_nar_inget_sants(self):
        self.assertEqual(serie_status(self._s(0, 0), [])["steg"], "vantar")

    def test_hamtas_summerar_ko(self):
        s = serie_status(self._s(3, 10), [{"size": 100, "sizeleft": 100, "timeleft": "00:05:00"},
                                          {"size": 100, "sizeleft": 0, "timeleft": "00:20:00"}])
        self.assertEqual(s, {"steg": "hamtas", "procent": 50, "kvar": "20 min"})

    def test_finns_inte(self):
        self.assertEqual(serie_status(None, [])["steg"], "ingen")


class SasongTests(unittest.TestCase):
    def test_utan_specialavsnitt(self):
        s = sasonger_fran_sonarr([
            {"seasonNumber": 2, "monitored": False, "statistics": {"episodeFileCount": 0, "totalEpisodeCount": 8}},
            {"seasonNumber": 0, "monitored": False},
            {"seasonNumber": 1, "monitored": True, "statistics": {"episodeFileCount": 10, "totalEpisodeCount": 10}},
        ])
        self.assertEqual([x["nummer"] for x in s], [1, 2])
        self.assertEqual(s[0], {"nummer": 1, "bevakad": True, "filer": 10, "avsnitt": 10})

    def test_valda_sasonger(self):
        self.assertEqual(valda_sasonger([0, 1, 2, 3], "alla", None), {1, 2, 3})
        self.assertEqual(valda_sasonger([1, 2, 3], "kommande", None), set())
        self.assertEqual(valda_sasonger([1, 2, 3], "valda", [2, 9]), {2})

    def test_tar_aldrig_bort_bevakning(self):
        self.assertEqual(valda_sasonger([1, 2, 3], "valda", [3], redan={1}), {1, 3})
        self.assertEqual(valda_sasonger([1, 2, 3], "kommande", None, redan={2}), {2})

    def test_bevaka_nya(self):
        self.assertEqual(bevaka_nya("alla"), "all")
        self.assertEqual(bevaka_nya("kommande"), "all")
        self.assertEqual(bevaka_nya("valda"), "none")


class ForvalTests(unittest.TestCase):
    P = profiler_ut([{"id": 1, "name": "HD-1080p"}, {"id": 4, "name": "Ultra-HD"}])
    R = rotmappar_ut([{"path": "/filmer", "freeSpace": 5e12}, {"path": "/barn"}])

    def test_senaste_valet_forst(self):
        f = forval({"profil": 4, "rotmapp": "/barn", "sasonger": "kommande"}, self.P, self.R, 1, "/filmer")
        self.assertEqual(f, {"profil": 4, "rotmapp": "/barn", "sasonger": "kommande"})

    def test_standard_om_inget_sparat(self):
        self.assertEqual(forval(None, self.P, self.R, "1", "/filmer"), {"profil": 1, "rotmapp": "/filmer", "sasonger": "alla"})

    def test_borttagen_profil_faller_tillbaka(self):
        f = forval({"profil": 99, "rotmapp": "/borta"}, self.P, self.R, None, None)
        self.assertEqual((f["profil"], f["rotmapp"]), (1, "/filmer"))

    def test_ledigt_utrymme(self):
        self.assertEqual(self.R[0], {"sokvag": "/filmer", "ledigt_gb": 5000})
        self.assertEqual(self.R[1]["ledigt_gb"], None)


if __name__ == "__main__":
    unittest.main()
