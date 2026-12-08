"""Scrob Mobil – ren logik för Hyllan och Historik (routers/mobil_hyllan.py). Fork-egen fil."""
import os
import unittest
from datetime import date, datetime

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")

from fastapi import HTTPException

from routers.mobil_hyllan import avsnitt_text, fonster, lokal, satt_betyg, sla_ihop


def _ep(serie, s, e, tid):
    return {"typ": "avsnitt", "serie_id": serie, "sasong": s, "avsnitt": e, "tid": tid, "titel": f"S{serie}"}


class AvsnittTextTests(unittest.TestCase):
    def test_ett(self):
        self.assertEqual(avsnitt_text(2, [3]), "Säsong 2, avsnitt 3")

    def test_i_folj(self):
        self.assertEqual(avsnitt_text(2, [8, 5, 6, 7]), "Säsong 2, avsnitt 5–8")

    def test_med_lucka(self):
        self.assertEqual(avsnitt_text(1, [1, 3, 4]), "Säsong 1, avsnitt 1, 3 och 4")


class SlaIhopTests(unittest.TestCase):
    def test_avsnitt_i_rad_blir_en_rad(self):
        rader = sla_ihop([_ep(1, 2, 8, "23.10"), _ep(1, 2, 7, "22.20"), _ep(1, 2, 6, "21.30")])
        self.assertEqual(len(rader), 1)
        self.assertEqual(rader[0]["text"], "Säsong 2, avsnitt 6–8")
        self.assertEqual((rader[0]["tid"], rader[0]["fran"]), ("23.10", "21.30"))

    def test_film_emellan_bryter_raden(self):
        film = {"typ": "film", "tid": "22.00", "titel": "Dune"}
        rader = sla_ihop([_ep(1, 1, 2, "23.00"), film, _ep(1, 1, 1, "20.00")])
        self.assertEqual([r["typ"] for r in rader], ["avsnitt", "film", "avsnitt"])

    def test_ny_sasong_ny_rad(self):
        rader = sla_ihop([_ep(1, 2, 1, "23.00"), _ep(1, 1, 10, "22.00")])
        self.assertEqual(len(rader), 2)


class FonsterTests(unittest.TestCase):
    IDAG = date(2026, 12, 6)  # en söndag

    def test_fem_veckor_som_slutar_idag(self):
        self.assertEqual(fonster(None, self.IDAG), (date(2026, 11, 2), date(2026, 12, 6)))

    def test_mitt_i_veckan_borjar_pa_mandag(self):
        self.assertEqual(fonster(None, date(2026, 12, 3)), (date(2026, 11, 2), date(2026, 12, 3)))

    def test_bakat(self):
        self.assertEqual(fonster("2026-11-01", self.IDAG), (date(2026, 9, 28), date(2026, 11, 1)))

    def test_framtid_blir_idag(self):
        self.assertEqual(fonster("2027-01-10", self.IDAG)[1], self.IDAG)

    def test_fel_datum(self):
        for v in ("2026-13-01", "2026-02-30", "igår"):
            with self.assertRaises(HTTPException):
                fonster(v, self.IDAG)

    def test_svensk_dag(self):
        # 23.30 UTC den 21 nov är 00.30 den 22 nov i Stockholm.
        self.assertEqual(lokal(datetime(2026, 11, 21, 23, 30)).date(), date(2026, 11, 22))


if __name__ == "__main__":
    unittest.main()


class HyllanEllerSettTests(unittest.TestCase):
    def _p(self, sett=None, jf=False, att_se=False, typ="film"):
        return {"senast_sett": sett, "i_jellyfin": jf, "att_se": att_se, "typ": typ}

    def test_sedd_film_ar_inte_kvar_i_att_se(self):
        from routers.mobil_hyllan import att_se_kvar, pa_hyllan
        self.assertTrue(att_se_kvar(self._p(att_se=True)))
        self.assertFalse(att_se_kvar(self._p(sett="2026-01-01", att_se=True)))
        self.assertTrue(att_se_kvar(self._p(sett="2026-01-01", att_se=True, typ="serie")))
        self.assertFalse(pa_hyllan(self._p(sett="2026-01-01", att_se=True)))

    def test_hyllan_ar_det_jag_har(self):
        from routers.mobil_hyllan import pa_hyllan
        self.assertTrue(pa_hyllan(self._p(jf=True)))
        self.assertTrue(pa_hyllan(self._p(sett="2026-01-01", jf=True)))
        self.assertTrue(pa_hyllan(self._p(att_se=True)))
        self.assertFalse(pa_hyllan(self._p(sett="2026-01-01")))

    def test_sett_ar_det_jag_sett_men_inte_har(self):
        from routers.mobil_hyllan import bara_sett
        self.assertTrue(bara_sett(self._p(sett="2026-01-01")))
        self.assertTrue(bara_sett(self._p(sett="2026-01-01", att_se=True)))
        self.assertFalse(bara_sett(self._p(sett="2026-01-01", jf=True)))
        self.assertFalse(bara_sett(self._p(jf=True)))


class KallorValTests(unittest.TestCase):
    def test_saknas_ger_alla(self):
        from routers.mobil_hem import rensa_kallor
        self.assertEqual(rensa_kallor(None), ["imdb", "rt", "publik"])

    def test_okanda_bort_och_fast_ordning(self):
        from routers.mobil_hem import rensa_kallor
        self.assertEqual(rensa_kallor(["publik", "tmdb", "imdb"]), ["imdb", "publik"])

    def test_tom_lista_betyder_inga(self):
        from routers.mobil_hem import rensa_kallor, _installningar_ut
        self.assertEqual(rensa_kallor([]), [])
        ut = _installningar_ut({"tema": "x", "kallor": []})
        self.assertEqual((ut["tema"], ut["kallor"]), ("biograf", []))


class BetygForAttSeTests(unittest.TestCase):
    def _p(self, typ, tmdb, att_se=True, sett=None):
        return {"typ": typ, "tmdb_id": tmdb, "att_se": att_se, "senast_sett": sett, "betyg": None}

    def test_betyg_ur_cachen_och_det_som_saknas(self):
        titlar = [self._p("film", 1), self._p("serie", 2), self._p("film", 3), self._p("film", 4, att_se=False)]
        cache = {
            ("movie", 1): {"imdb": {"value": 7.9}, "tomatometer": {"value": 91}, "popcornmeter": {"value": 85}},
            ("show", 2): {},
        }
        saknas = satt_betyg(titlar, cache)
        self.assertEqual(titlar[0]["betyg"], {"imdb": 7.9, "rt": 91, "rt_publik": 85})
        self.assertIsNone(titlar[1]["betyg"])  # finns i cachen men utan värden
        self.assertEqual(saknas, [("movie", 3)])  # bara det som saknas, och bara Att se
        self.assertIsNone(titlar[3]["betyg"])

    def test_sedd_film_ar_inte_i_att_se(self):
        titlar = [self._p("film", 1, sett="2026-01-01T00:00:00")]
        self.assertEqual(satt_betyg(titlar, {}), [])
