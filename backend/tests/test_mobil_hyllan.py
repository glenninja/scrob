"""Scrob Mobil – ren logik för Hyllan och Historik (routers/mobil_hyllan.py). Fork-egen fil."""
import os
import unittest
from datetime import date, datetime

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")

from fastapi import HTTPException

from routers.mobil_hyllan import avsnitt_text, lokal, manad_steg, sla_ihop, tolka_manad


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


class ManadTests(unittest.TestCase):
    def test_tolka(self):
        self.assertEqual(tolka_manad(None, date(2026, 12, 4)), (2026, 12))
        self.assertEqual(tolka_manad("2026-11", date(2026, 12, 4)), (2026, 11))
        with self.assertRaises(HTTPException):
            tolka_manad("2026-13", date(2026, 12, 4))

    def test_steg_over_arsskifte(self):
        self.assertEqual(manad_steg(2026, 1, -1), (2025, 12))
        self.assertEqual(manad_steg(2026, 12, 1), (2027, 1))

    def test_svensk_dag(self):
        # 23.30 UTC den 21 nov är 00.30 den 22 nov i Stockholm.
        self.assertEqual(lokal(datetime(2026, 11, 21, 23, 30)).date(), date(2026, 11, 22))


if __name__ == "__main__":
    unittest.main()


class HyllanEllerSettTests(unittest.TestCase):
    def _p(self, sett=None, jf=False, att_se=False):
        return {"senast_sett": sett, "i_jellyfin": jf, "att_se": att_se}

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
