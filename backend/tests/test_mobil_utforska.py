"""Scrob Mobil – ren logik för Utforska (routers/mobil_utforska.py). Fork-egen fil."""
import os
import unittest
from datetime import date

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")

from routers.mobil_utforska import (
    basta_bild, betyg_text, bred_logo, blanda_rattvist, bra_forslag, externa_betyg, kort_fran_tmdb, motivering, nyckel_for, ovilja,
    regissorens_filmer, sortera_bort_ovilja, status_for, _minns_visade,
)


def _k(typ, tid):
    return {"typ": typ, "tmdb_id": tid, "titel": f"{typ}{tid}"}


class VisadeTests(unittest.TestCase):
    def test_nya_laggs_till_utan_dubbletter(self):
        mobil = {"fordig_visade": ["film:1"]}
        self.assertTrue(_minns_visade(mobil, [_k("film", 1), _k("serie", 2)]))
        self.assertEqual(mobil["fordig_visade"], ["film:1", "serie:2"])
        self.assertFalse(_minns_visade(mobil, [_k("film", 1)]))


class KortTests(unittest.TestCase):
    def test_film_ur_trending(self):
        k = kort_fran_tmdb({"id": 1, "title": "Dune", "release_date": "2021-09-15", "poster_path": "/p.jpg"}, "film")
        self.assertEqual((k["typ"], k["titel"], k["ar"], k["affisch"]), ("film", "Dune", 2021, "/p.jpg"))

    def test_serie_ur_multisok(self):
        k = kort_fran_tmdb({"id": 2, "media_type": "tv", "name": "Andor", "first_air_date": "2022-09-21"})
        self.assertEqual((k["typ"], k["titel"], k["ar"]), ("serie", "Andor", 2022))

    def test_person_blir_inget_kort(self):
        self.assertIsNone(kort_fran_tmdb({"id": 3, "media_type": "person", "name": "X"}))


class BetygTests(unittest.TestCase):
    def test_hela_och_halva(self):
        self.assertEqual(betyg_text(9.0), "9")
        self.assertEqual(betyg_text(7.5), "7,5")

    def test_externa_betyg(self):
        r = {"imdb": {"value": 8.0}, "tomatometer": {"value": 83.0}, "popcornmeter": {"value": 90.0}, "trakt": {"value": 81}}
        self.assertEqual(externa_betyg(r), {"imdb": 8.0, "rt": 83.0, "rt_publik": 90.0})

    def test_bara_trakt_ger_inget(self):
        self.assertIsNone(externa_betyg({"trakt": {"value": 72.0}}))
        self.assertIsNone(externa_betyg({}))


class ForslagTests(unittest.TestCase):
    def test_kvalitetsgrans(self):
        self.assertTrue(bra_forslag({"vote_count": 500, "vote_average": 7.1}))
        self.assertFalse(bra_forslag({"vote_count": 20, "vote_average": 8.0}))
        self.assertFalse(bra_forslag({"vote_count": 500, "vote_average": 5.9}))

    def test_pratshow_uteslutas(self):
        self.assertFalse(bra_forslag({"vote_count": 900, "vote_average": 7.5, "genre_ids": [10767]}))

    def test_turordning_mellan_froer(self):
        per_fro = [
            ("Eftersom du gav A 10", [_k("film", 1), _k("film", 2), _k("film", 3)]),
            ("Eftersom du gav B 9", [_k("film", 4), _k("film", 5)]),
        ]
        ut = blanda_rattvist(per_fro, 4, set())
        self.assertEqual([k["tmdb_id"] for k in ut], [1, 4, 2, 5])
        self.assertEqual(ut[1]["varfor"], "Eftersom du gav B 9")

    def test_sett_och_dubbletter_hoppas_over(self):
        per_fro = [
            ("A", [_k("film", 1), _k("film", 2)]),
            ("B", [_k("film", 2), _k("serie", 2), _k("film", 3)]),
        ]
        ut = blanda_rattvist(per_fro, 10, {("film", 1)})
        self.assertEqual([(k["typ"], k["tmdb_id"]) for k in ut], [("film", 2), ("serie", 2), ("film", 3)])


class MotiveringTests(unittest.TestCase):
    IDAG = date(2026, 12, 4)

    def test_premiar(self):
        self.assertEqual(motivering({"typ": "film", "datum": "2026-12-16"}, self.IDAG), "Premiär 16 dec")

    def test_ny(self):
        self.assertEqual(motivering({"typ": "serie", "datum": "2026-11-20"}, self.IDAG), "Ny serie, populär just nu")

    def test_aldre(self):
        self.assertEqual(motivering({"typ": "film", "datum": "2020-01-01"}, self.IDAG), "Populär just nu")


class StatusTests(unittest.TestCase):
    def test_status(self):
        self.assertEqual(status_for({"collection_pct": 50}), "jellyfin")
        self.assertEqual(status_for({"collection_pct": 0, "is_monitored": True}), "begard")
        self.assertIsNone(status_for({}))



class EjIntresseradTests(unittest.TestCase):
    def test_genrer_raknas(self):
        ej = [{"nyckel": "film:1", "genrer": [27, 53]}, {"nyckel": "film:2", "genrer": [27]}]
        self.assertEqual(ovilja(ej), {27: 2, 53: 1})

    def test_ofta_bortvalda_genrer_hamnar_sist(self):
        kort = [{"tmdb_id": 1, "genrer": [27]}, {"tmdb_id": 2, "genrer": [35]}, {"tmdb_id": 3, "genrer": [53]}]
        ut = sortera_bort_ovilja(kort, {27: 2, 53: 1})
        self.assertEqual([k["tmdb_id"] for k in ut], [2, 3, 1])

    def test_nyckel(self):
        self.assertEqual(nyckel_for("serie", 5), "serie:5")

    def test_kort_har_genrer(self):
        self.assertEqual(kort_fran_tmdb({"id": 1, "title": "X", "genre_ids": [27, 53]}, "film")["genrer"], [27, 53])



class RegissorTests(unittest.TestCase):
    def test_bara_regi_kanda_och_inte_samma(self):
        crew = [
            {"id": 1, "job": "Director", "title": "Dune", "vote_count": 9000, "poster_path": "/a"},
            {"id": 2, "job": "Writer", "title": "Skriven", "vote_count": 9000, "poster_path": "/b"},
            {"id": 3, "job": "Director", "title": "Okänd", "vote_count": 150, "poster_path": "/c"},
            {"id": 4, "job": "Director", "title": "Arrival", "vote_count": 12000, "poster_path": "/d"},
            {"id": 4, "job": "Director", "title": "Arrival", "vote_count": 12000, "poster_path": "/d"},
        ]
        self.assertEqual([k["titel"] for k in regissorens_filmer(crew, utom=1)], ["Arrival"])


if __name__ == "__main__":
    unittest.main()


class BastaBildTests(unittest.TestCase):
    BILDER = [
        {"file_path": "/en-lag.png", "iso_639_1": "en", "vote_average": 3.0},
        {"file_path": "/en-hog.png", "iso_639_1": "en", "vote_average": 5.5},
        {"file_path": "/textlos.jpg", "iso_639_1": None, "vote_average": 4.0},
        {"file_path": "/xx.jpg", "iso_639_1": "xx", "vote_average": 6.0},
    ]

    def test_forsta_spraket_som_har_bilder_vinner(self):
        self.assertEqual(basta_bild(self.BILDER, ["sv", "en", None]), "/en-hog.png")

    def test_textlos_raknar_xx_som_utan_sprak(self):
        self.assertEqual(basta_bild(self.BILDER, [None]), "/xx.jpg")

    def test_inget_svar_utan_traff(self):
        self.assertIsNone(basta_bild(self.BILDER, ["sv"]))
        self.assertIsNone(basta_bild([], [None]))


class BredLogoTests(unittest.TestCase):
    def test_emblem_valjs_bort(self):
        logos = [
            {"file_path": "/emblem.png", "iso_639_1": "en", "vote_average": 9, "aspect_ratio": 1.05},
            {"file_path": "/namn.png", "iso_639_1": "en", "vote_average": 4, "aspect_ratio": 3.2},
        ]
        self.assertEqual(bred_logo(logos, ["en"]), "/namn.png")

    def test_png_fore_svg(self):
        logos = [
            {"file_path": "/a.svg", "iso_639_1": "en", "vote_average": 9, "aspect_ratio": 3},
            {"file_path": "/b.png", "iso_639_1": "en", "vote_average": 2, "aspect_ratio": 3},
            {"file_path": "/sv.svg", "iso_639_1": "sv", "vote_average": 1, "aspect_ratio": 3},
        ]
        self.assertEqual(bred_logo(logos, ["en"]), "/b.png")
        self.assertEqual(bred_logo(logos, ["sv", "en"]), "/sv.svg")

    def test_bara_emblem_ger_ingen_logo(self):
        self.assertIsNone(bred_logo([{"file_path": "/e.png", "iso_639_1": "en", "width": 500, "height": 480}], ["en", None]))


class TesthogTests(unittest.TestCase):
    def test_nya_med_trailer_blandat(self):
        import asyncio
        from unittest import mock
        from routers import mobil_utforska as mu

        def k(typ, i, ar):
            return {"typ": typ, "tmdb_id": i, "titel": f"{typ}{i}", "ar": ar}
        listor = {
            "filmer": [k("film", i, 2026 if i < 15 else 2010) for i in range(1, 20)],
            "nya_serier": [k("serie", i, 2026) for i in range(1, 10)],
            "serier": [k("serie", i, 2026) for i in range(5, 15)],
        }

        async def berika(db, uid, kort, **_):
            return kort

        async def hog(api, lang, kort):
            for x in kort:
                x["trailer"] = None if x["tmdb_id"] % 4 == 0 else "abcdefghijk"

        with mock.patch.object(mu, "_berika", berika), mock.patch.object(mu.mobil_fordig, "berika_hog", hog), \
                mock.patch.object(mu.mobil_fordig, "ska_doljas", lambda k: False):
            ut = asyncio.run(mu._testhog(None, 1, None, "sv-SE", listor, {"film:1"}))
        self.assertEqual(len(ut), 15)
        self.assertTrue(all(x["trailer"] for x in ut))
        self.assertNotIn(("film", 1), {(x["typ"], x["tmdb_id"]) for x in ut})
        self.assertEqual({x["typ"] for x in ut[:4]}, {"film", "serie"})
        self.assertTrue(all(x["ar"] == 2026 for x in ut))
        self.assertTrue(all(x["liknar"] == "Testförslag" for x in ut))
