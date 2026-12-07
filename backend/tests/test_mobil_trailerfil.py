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
        self.gammal = (tf.MAPP, tf.MAX_BYTES, tf.YTDLP)
        tf.MAPP = Path(self.tmp.name)
        tf._aktuella.clear()
        tf._pagar.clear()
        tf._misslyckad.clear()

    def tearDown(self):
        tf.MAPP, tf.MAX_BYTES, tf.YTDLP = self.gammal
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
