"""Scrob Mobil – fakta och teman för högen i För dig (routers/mobil_fordig.py). Fork-egen fil."""
import os
import unittest
from datetime import date

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")

from routers.mobil_fordig import (
    fakta, genitiv, genrer_text, gillade_forst, nasta_byte, omfang, passar, period_for, rensa_val, ska_doljas, teman, val_nyckel,
    vecka_for,
)

DUNE2 = {
    "id": 693134,
    "original_language": "en",
    "runtime": 166,
    "keywords": {"keywords": [{"name": "based on novel or book"}, {"name": "desert planet"}, {"name": "revenge"},
                              {"name": "prophecy"}, {"name": "duringcreditsstinger"}, {"name": "sandworm"}]},
    "credits": {"crew": [{"job": "Director", "name": "Denis Villeneuve"}, {"job": "Novel", "name": "Frank Herbert"}]},
}
DELAR = [{"id": 438631, "release_date": "2021-09-15"}, {"id": 693134, "release_date": "2024-02-27"}, {"id": 1170608}]


class FaktaTests(unittest.TestCase):
    def test_roman_med_forfattare_och_del(self):
        self.assertEqual(fakta(DUNE2, "film", DELAR), ["Bygger på Frank Herberts roman", "Del 2 av 3"])

    def test_sprak_nar_plats_finns(self):
        d = {"original_language": "ko", "keywords": {"keywords": []}}
        self.assertEqual(fakta(d, "film"), ["På koreanska"])

    def test_engelska_namns_inte(self):
        self.assertEqual(fakta({"original_language": "en"}, "film"), [])

    def test_sann_historia_och_serie_nyckelord(self):
        d = {"original_language": "da", "keywords": {"results": [{"name": "based on true story"}]}}
        self.assertEqual(fakta(d, "serie"), ["Bygger på en sann historia", "På danska"])

    def test_forlaga_utan_forfattare(self):
        d = {"keywords": {"keywords": [{"name": "based on video game"}]}}
        self.assertEqual(fakta(d, "film"), ["Bygger på ett dataspel"])

    def test_samling_med_en_del_raknas_inte(self):
        self.assertEqual(fakta({"id": 1}, "film", [{"id": 1}]), [])

    def test_genitiv(self):
        self.assertEqual(genitiv("Frank Herbert"), "Frank Herberts")
        self.assertEqual(genitiv("Charles Dickens"), "Charles Dickens")


class TemanTests(unittest.TestCase):
    def test_bara_kanda_ord_och_hogst_tre(self):
        self.assertEqual(teman(DUNE2), ["ökenplanet", "hämnd", "profetia"])

    def test_dubbletter_tas_bort(self):
        d = {"keywords": {"keywords": [{"name": "grief"}, {"name": "loss of loved one"}, {"name": "friendship"}]}}
        self.assertEqual(teman(d), ["sorg", "vänskap"])


class OvrigtTests(unittest.TestCase):
    def test_omfang(self):
        self.assertEqual(omfang({"runtime": 166}, "film"), "2 h 46 min")
        self.assertEqual(omfang({"runtime": 45}, "film"), "45 min")
        self.assertEqual(omfang({"number_of_seasons": 1}, "serie"), "1 säsong")
        self.assertEqual(omfang({"number_of_seasons": 3}, "serie"), "3 säsonger")
        self.assertIsNone(omfang({}, "film"))

    def test_genrer(self):
        self.assertEqual(genrer_text([878, 12, 18]), ["Sci-fi", "Äventyr"])

    def test_vecka(self):
        self.assertEqual(vecka_for(date(2026, 12, 7)), "2026-W50")
        self.assertEqual(vecka_for(date(2027, 1, 1)), "2026-W53")

    def test_doljs(self):
        self.assertTrue(ska_doljas({"status": "jellyfin"}))
        self.assertTrue(ska_doljas({"status": "begard"}))
        self.assertTrue(ska_doljas({"status": None, "att_se": True}))
        self.assertTrue(ska_doljas({"status": None, "sett": True}))
        self.assertFalse(ska_doljas({"status": None, "att_se": False, "sett": False}))


class InstallningTests(unittest.TestCase):
    def test_rensa_val_standard_och_okant(self):
        self.assertEqual(rensa_val(None), {"gillar": [], "undvik": [], "fran_ar": None, "typ": "bada",
                                           "utvalt_takt": "dag"})
        v = rensa_val({"gillar": ["scifi", "x"], "undvik": ["scifi", "skrack"], "fran_ar": 1999, "typ": "film", "utvalt_takt": "vecka"})
        self.assertEqual((v["gillar"], v["undvik"], v["fran_ar"], v["typ"], v["utvalt_takt"]), (["scifi"], ["skrack"], None, "film", "vecka"))

    def test_passar(self):
        val = rensa_val({"undvik": ["skrack"], "fran_ar": 2010, "typ": "film"})
        self.assertTrue(passar({"typ": "film", "ar": 2015, "genrer": [18]}, val))
        self.assertFalse(passar({"typ": "serie", "ar": 2015, "genrer": [18]}, val))
        self.assertFalse(passar({"typ": "film", "ar": 2005, "genrer": [18]}, val))
        self.assertFalse(passar({"typ": "film", "ar": 2015, "genrer": [27, 18]}, val))

    def test_gillade_forst_och_serie_genrer(self):
        val = rensa_val({"gillar": ["scifi"]})
        kort = [{"tmdb_id": 1, "genrer": [18]}, {"tmdb_id": 2, "genrer": [10765]}, {"tmdb_id": 3, "genrer": [878]}]
        self.assertEqual([k["tmdb_id"] for k in gillade_forst(kort, val)], [2, 3, 1])

    def test_period_och_nasta_byte(self):
        self.assertEqual(period_for("dag", date(2026, 12, 7)), "2026-12-07")
        self.assertEqual(period_for("vecka", date(2026, 12, 7)), "2026-W50")
        self.assertEqual(period_for("tvavecka", date(2026, 12, 7)), period_for("tvavecka", date(2026, 11, 30)))
        self.assertNotEqual(period_for("tvavecka", date(2026, 12, 7)), period_for("tvavecka", date(2026, 12, 14)))
        self.assertEqual(nasta_byte("dag", date(2026, 12, 7)), "i morgon")
        self.assertEqual(nasta_byte("vecka", date(2026, 12, 9)), "på måndag")
        self.assertEqual(nasta_byte("tvavecka", date(2026, 12, 14)), "måndag 28 dec")

    def test_val_nyckel_andras_med_val(self):
        self.assertNotEqual(val_nyckel(rensa_val({})), val_nyckel(rensa_val({"typ": "film"})))


if __name__ == "__main__":
    unittest.main()


class SmakTests(unittest.TestCase):
    """Fas 3: svepen som signaler."""

    def setUp(self):
        from datetime import datetime, timezone
        self.nu = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)

    def sig(self, handling, genrer, dagar=0, nyckel=None, **x):
        from datetime import timedelta
        t = (self.nu - timedelta(days=dagar)).isoformat()
        return {"nyckel": nyckel or f"film:{len(genrer)}{handling}{dagar}", "handling": handling, "genrer": genrer, "tid": t, **x}

    def test_vikt_avtar_med_tiden(self):
        from routers.mobil_fordig import signal_vikt
        self.assertAlmostEqual(signal_vikt(self.sig("begar", [18]), self.nu), 2.0)
        self.assertAlmostEqual(signal_vikt(self.sig("att_se", [18], dagar=30), self.nu), 0.5)
        self.assertAlmostEqual(signal_vikt(self.sig("nej", [18], dagar=60), self.nu), -0.25)
        self.assertEqual(signal_vikt({"handling": "nej"}, self.nu), 0.0)

    def test_smak_ar_begransad(self):
        from routers.mobil_fordig import genre_smak, SMAK_TAK
        smak = genre_smak([self.sig("begar", [878], nyckel=f"film:{i}") for i in range(20)] + [self.sig("nej", [27])], self.nu)
        self.assertLessEqual(smak[878], SMAK_TAK)
        self.assertGreater(smak[878], 1.9)
        self.assertLess(smak[27], 0)

    def test_sortering_smak_gillat_och_nytt(self):
        from routers.mobil_fordig import sortera_efter_smak, FORDIG_STD
        val = dict(FORDIG_STD, gillar=["drama"])
        kort = [
            {"tmdb_id": 1, "genrer": [27], "ar": 2026},      # skräck, nytt men ogillat
            {"tmdb_id": 2, "genrer": [878], "ar": 2012},     # sci-fi, gillat via svep men gammalt
            {"tmdb_id": 3, "genrer": [35], "ar": 2026},      # komedi, nytt
            {"tmdb_id": 4, "genrer": [18], "ar": 2025},      # drama: vald genre och nytt
            {"tmdb_id": 5, "genrer": [35], "ar": 2001},      # komedi, gammalt
        ]
        signaler = [self.sig("begar", [878], nyckel="a"), self.sig("att_se", [878], nyckel="b"),
                    self.sig("nej", [27], nyckel="c"), self.sig("nej", [27], nyckel="d")]
        ut = [k["tmdb_id"] for k in sortera_efter_smak(kort, signaler, val, self.nu)]
        # Vald genre och nytt först; gillat via svep före nytt i övrigt; bortvald genre sist trots att den är ny.
        self.assertEqual(ut, [4, 2, 3, 5, 1])

    def test_utan_signaler_nyast_forst_och_stabilt(self):
        from routers.mobil_fordig import sortera_efter_smak, FORDIG_STD
        kort = [{"tmdb_id": i, "genrer": [18], "ar": a} for i, a in enumerate([2005, 2026, 2005, 2023])]
        self.assertEqual([k["tmdb_id"] for k in sortera_efter_smak(kort, [], FORDIG_STD, self.nu)], [1, 3, 0, 2])

    def test_lagg_till_ersatter_och_klipper(self):
        from routers import mobil_fordig as f
        lista = [self.sig("nej", [1], nyckel=f"film:{i}") for i in range(f.MAX_SIGNALER)]
        lista = f.lagg_till_signal(lista, self.sig("begar", [1], nyckel="film:5"))
        self.assertEqual(len(lista), f.MAX_SIGNALER)
        self.assertEqual([s["handling"] for s in lista if s["nyckel"] == "film:5"], ["begar"])
        self.assertEqual(lista[-1]["nyckel"], "film:5")

    def test_signal_froer_senaste_positiva(self):
        from routers.mobil_fordig import signal_froer
        lista = [
            self.sig("begar", [1], nyckel="film:1", typ="film", tmdb_id=1),
            self.sig("nej", [1], nyckel="film:2", typ="film", tmdb_id=2),
            self.sig("att_se", [1], nyckel="serie:3", typ="serie", tmdb_id=3),
            self.sig("att_se", [1], nyckel="film:4", typ="film", tmdb_id=4),
            self.sig("att_se", [1], nyckel="film:5", typ="film", tmdb_id="x"),
        ]
        self.assertEqual([s["nyckel"] for s in signal_froer(lista, 2)], ["film:4", "serie:3"])
        self.assertEqual([s["nyckel"] for s in signal_froer(lista)], ["film:4", "serie:3", "film:1"])
