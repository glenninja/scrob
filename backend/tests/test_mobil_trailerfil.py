"""Scrob Mobil – trailers som filer (routers/mobil_trailerfil.py). Fork-egen fil."""
import asyncio
import os
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")

from routers import mobil_trailerfil as tf

MB = 1024 * 1024


class Bas(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.gammal = (tf.MAPP, tf.MAX_BYTES, tf.YTDLP, tf.FFMPEG)
        tf.MAPP = Path(self.tmp.name)
        tf._aktuella.clear()
        tf._pagar.clear()
        tf._misslyckad.clear()
        tf._titlar.clear()
        tf._tid.clear()

    def tearDown(self):
        tf.MAPP, tf.MAX_BYTES, tf.YTDLP, tf.FFMPEG = self.gammal
        tf._aktuella.clear()
        self.tmp.cleanup()

    def skapa(self, namn, storlek=1, alder=0.0):
        p = tf.MAPP / namn
        p.write_bytes(b"x" * storlek)
        t = time.time() - alder
        os.utime(p, (t, t))
        return p


class GiltigTests(Bas):
    def test_youtube_nycklar(self):
        self.assertTrue(tf.giltig("dQw4w9WgXcQ"))
        self.assertTrue(tf.giltig("a-b_c123456"))
        self.assertFalse(tf.giltig(None))
        self.assertFalse(tf.giltig("kort"))
        self.assertFalse(tf.giltig("../../etc/pa"))
        self.assertFalse(tf.giltig("dQw4w9WgXcQ.mp4"))

    def test_markera(self):
        self.skapa("aaaaaaaaaaa.mp4")
        kort = [{"trailer": "aaaaaaaaaaa"}, {"trailer": "bbbbbbbbbbb"}, {"trailer": None}]
        tf.markera(kort)
        self.assertEqual([k["trailer_fil"] for k in kort], [True, False, False])


class StadaTests(Bas):
    def test_gamla_som_inte_visas_tas_bort(self):
        self.skapa("aaaaaaaaaaa.mp4", alder=tf.MAX_ALDER + 60)
        self.skapa("bbbbbbbbbbb.mp4", alder=tf.MAX_ALDER + 60)
        self.skapa("ccccccccccc.mp4", alder=60)
        tf._aktuella.add("bbbbbbbbbbb")
        borta = tf.stada()
        self.assertEqual(borta, ["aaaaaaaaaaa.mp4"])
        self.assertTrue((tf.MAPP / "bbbbbbbbbbb.mp4").exists())
        self.assertTrue((tf.MAPP / "ccccccccccc.mp4").exists())

    def test_halvfardiga_tas_bort_efter_en_timme(self):
        self.skapa(".tmp-aaaaaaaaaaa.f137.mp4", alder=tf.HALV_ALDER + 60)
        self.skapa(".tmp-bbbbbbbbbbb.f137.mp4", alder=60)
        self.assertEqual(tf.stada(), [".tmp-aaaaaaaaaaa.f137.mp4"])

    def test_tak_tar_aldst_och_det_som_inte_visas_forst(self):
        tf.MAX_BYTES = 3 * MB
        self.skapa("aaaaaaaaaaa.mp4", MB, alder=300)   # visas, äldst
        self.skapa("bbbbbbbbbbb.mp4", MB, alder=200)
        self.skapa("ccccccccccc.mp4", MB, alder=100)
        self.skapa("ddddddddddd.mp4", MB, alder=50)
        tf._aktuella.add("aaaaaaaaaaa")
        self.assertEqual(tf.stada(), ["bbbbbbbbbbb.mp4"])

    def test_tom_mapp(self):
        tf.MAPP = tf.MAPP / "finns-inte"
        self.assertEqual(tf.stada(), [])


class ForberedTests(Bas):
    def test_utan_ytdlp_hamtas_inget_men_aktuella_satts(self):
        tf.YTDLP = "/finns/inte/yt-dlp"
        tf.forbered(["aaaaaaaaaaa", None, "aaaaaaaaaaa", "ogiltig"])
        self.assertEqual(tf._aktuella, {"aaaaaaaaaaa"})
        self.assertEqual(tf._pagar, set())

    def test_hamtar_med_verktyget_och_byter_namn(self):
        # Ett låtsas-yt-dlp som skriver filen dit -o pekar.
        skript = tf.MAPP / "yt"
        skript.write_text('#!/bin/sh\nfor a; do last="$o"; o="$a"; done\nf=$(echo "$last" | sed "s/%(ext)s/mp4/")\necho data > "$f"\n')
        skript.chmod(0o755)
        tf.YTDLP = str(skript)

        async def kor():
            tf.forbered(["aaaaaaaaaaa"])
            await asyncio.gather(*list(tf._uppgifter))

        asyncio.run(kor())
        self.assertTrue((tf.MAPP / "aaaaaaaaaaa.mp4").is_file())
        self.assertEqual(tf._pagar, set())

    def test_misslyckad_forsoks_inte_genast_igen(self):
        skript = tf.MAPP / "yt"
        skript.write_text("#!/bin/sh\necho fel >&2\nexit 1\n")
        skript.chmod(0o755)
        tf.YTDLP = str(skript)

        async def kor():
            tf.forbered(["aaaaaaaaaaa"])
            await asyncio.gather(*list(tf._uppgifter))
            tf.forbered(["aaaaaaaaaaa"])
            self.assertEqual(tf._pagar, set())
            await asyncio.gather(*list(tf._uppgifter))

        asyncio.run(kor())
        self.assertIn("aaaaaaaaaaa", tf._misslyckad)
        self.assertFalse((tf.MAPP / "aaaaaaaaaaa.mp4").exists())


if __name__ == "__main__":
    unittest.main()


class StatusTests(Bas):
    def test_lagen(self):
        tf.YTDLP = "/finns/inte/yt-dlp"
        tf.forbered(["aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc", "ddddddddddd"],
                    {"aaaaaaaaaaa": "Utvalt · A", "bbbbbbbbbbb": "För dig · B"})
        self.skapa("aaaaaaaaaaa.mp4", MB)
        tf._pagar.add("bbbbbbbbbbb")
        tf._misslyckad["ccccccccccc"] = time.time()
        tf._fel["ccccccccccc"] = "Sign in to confirm your age"
        s = tf.status()
        self.assertTrue(s["mapp_mb"] >= 1)
        lagen = [(r["namn"], r["lage"]) for r in s["trailers"]]
        self.assertEqual(lagen, [("Utvalt · A", "klar"), ("För dig · B", "hamtas"), ("ccccccccccc", "fel"), ("ddddddddddd", "vantar")])
        self.assertEqual(s["trailers"][2]["fel"], "Sign in to confirm your age")
        self.assertEqual(s["trailers"][0]["mb"], 1.0)


class MatningTests(unittest.TestCase):
    UT = (
        "  Stream #0:0[0x1](und): Video: h264 (High) (avc1 / 0x31637661), yuv420p(tv, bt709, progressive), 1280x720 [SAR 1:1 DAR 16:9], 1500 kb/s, 24 fps\n"
        "[Parsed_cropdetect_0 @ 0x1] x1:0 x2:1279 y1:92 y2:627 w:1280 h:528 x:0 y:96 pts:1 t:0.5 crop=1280:528:0:96\n"
        "[Parsed_cropdetect_0 @ 0x1] x1:0 x2:1279 y1:92 y2:627 w:1280 h:536 x:0 y:92 pts:2 t:9.5 crop=1280:536:0:92\n"
    )

    def test_storlek_och_crop(self):
        st = tf.tolka_storlek(self.UT)
        self.assertEqual(st, (1280, 720))
        self.assertEqual(tf.tolka_crop(self.UT, st), [0, 92, 1280, 536])

    def test_crop_utan_kanter_eller_orimlig(self):
        self.assertIsNone(tf.tolka_crop("crop=1280:720:0:0", (1280, 720)))
        self.assertIsNone(tf.tolka_crop("crop=1280:200:0:260", (1280, 720)))  # nästan helt mörk
        self.assertIsNone(tf.tolka_crop("crop=1280:536:0:300", (1280, 720)))  # utanför bilden
        self.assertIsNone(tf.tolka_crop("", (1280, 720)))
        self.assertIsNone(tf.tolka_crop("crop=1280:536:0:92", None))

    def test_start_efter_loggor(self):
        text = ("[blackdetect @ 0x1] black_start:0 black_end:1.5 black_duration:1.5\n"
                "[blackdetect @ 0x1] black_start:4.5 black_end:5.04 black_duration:0.54\n"
                "[blackdetect @ 0x1] black_start:11 black_end:11.5 black_duration:0.5\n")
        self.assertEqual(tf.tolka_svart(text), [(0.0, 1.5), (4.5, 5.04), (11.0, 11.5)])
        self.assertEqual(tf.valj_start(tf.tolka_svart(text)), 5.04)
        self.assertEqual(tf.valj_start([]), tf.STANDARD_START)


class InfoTests(Bas):
    def test_markera_med_matning(self):
        self.skapa("aaaaaaaaaaa.mp4")
        (tf.MAPP / "aaaaaaaaaaa.json").write_text('{"start": 5.0, "crop": [0, 92, 1280, 536], "storlek": [1280, 720]}')
        self.skapa("bbbbbbbbbbb.mp4")
        (tf.MAPP / "bbbbbbbbbbb.json").write_text('{"start": 2.0, "crop": null, "storlek": [1280, 720]}')
        kort = [{"trailer": "aaaaaaaaaaa"}, {"trailer": "bbbbbbbbbbb"}]
        tf.markera(kort)
        self.assertEqual(kort[0]["trailer_start"], 5.0)
        self.assertEqual(kort[0]["trailer_crop"], [0, 92, 1280, 536, 1280, 720])
        self.assertEqual(kort[1]["trailer_start"], 2.0)
        self.assertNotIn("trailer_crop", kort[1])

    def test_stada_tar_bort_ensam_json(self):
        (tf.MAPP / "ccccccccccc.json").write_text("{}")
        tf.stada()
        self.assertFalse((tf.MAPP / "ccccccccccc.json").exists())


class TitelsidanTests(Bas):
    def ytdlp(self):
        skript = tf.MAPP / "yt"
        skript.write_text('#!/bin/sh\nfor a; do last="$o"; o="$a"; done\nf=$(echo "$last" | sed "s/%(ext)s/mp4/")\necho data > "$f"\n')
        skript.chmod(0o755)
        tf.YTDLP = str(skript)

    def test_hamta_en_paverkar_inte_utvalt_och_tidmats(self):
        self.ytdlp()
        tf.FFMPEG = "/finns/inte/ffmpeg"

        async def kor():
            tf.forbered(["aaaaaaaaaaa"])
            tf.hamta_en("bbbbbbbbbbb", "Titelsidan · B")
            self.assertTrue(tf.lage("bbbbbbbbbbb")["hamtas"])
            await asyncio.gather(*list(tf._uppgifter))

        asyncio.run(kor())
        self.assertEqual(tf._aktuella, {"aaaaaaaaaaa"})
        self.assertEqual(tf.lage("bbbbbbbbbbb"), {"klar": True, "hamtas": False, "start": None})
        rader = {r["nyckel"]: r for r in tf.status()["trailers"]}
        self.assertEqual(rader["bbbbbbbbbbb"]["namn"], "Titelsidan · B")
        self.assertIn("sek", rader["bbbbbbbbbbb"])

    def test_titelns_fil_stadas_inte_bort_direkt(self):
        tf._titlar.append("bbbbbbbbbbb")
        self.skapa("bbbbbbbbbbb.mp4", alder=2 * tf.MAX_ALDER)
        tf.stada()
        self.assertTrue((tf.MAPP / "bbbbbbbbbbb.mp4").is_file())

    def test_ogiltig_och_redan_klar(self):
        tf.hamta_en("ogiltig")
        self.assertEqual(tf._titlar, [])
        self.skapa("ccccccccccc.mp4")
        self.ytdlp()
        tf.hamta_en("ccccccccccc")
        self.assertEqual(tf._pagar, set())
        self.assertEqual(tf.lage("ogiltig"), {"klar": False, "hamtas": False})
