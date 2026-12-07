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
                                           "fordig_takt": "vecka", "utvalt_takt": "dag"})
        v = rensa_val({"gillar": ["scifi", "x"], "undvik": ["scifi", "skrack"], "fran_ar": 1999, "typ": "film", "fordig_takt": "dag"})
        self.assertEqual((v["gillar"], v["undvik"], v["fran_ar"], v["typ"], v["fordig_takt"]), (["scifi"], ["skrack"], None, "film", "dag"))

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
