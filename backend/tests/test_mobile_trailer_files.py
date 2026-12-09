"""Scrob Mobile – trailers as files (routers/mobile_trailer_files.py). Fork-owned file."""
import asyncio
import os
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")

from routers import mobile_trailer_files as tf

MB = 1024 * 1024
# Fake yt-dlp: writes the file where -o points (the second to last argument), or fails.
YTDLP_OK = '#!/bin/sh\nfor a; do last="$o"; o="$a"; done\nf=$(echo "$last" | sed "s/%(ext)s/mp4/")\necho data > "$f"\n'
YTDLP_FAIL = "#!/bin/sh\necho fel >&2\nexit 1\n"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = (tf.FOLDER, tf.MAX_BYTES, tf.YTDLP, tf.FFMPEG)
        tf.FOLDER = Path(self.tmp.name)
        tf._current.clear()
        tf._in_progress.clear()
        tf._failed.clear()
        tf._title_keys.clear()
        tf._durations.clear()

    def tearDown(self):
        tf.FOLDER, tf.MAX_BYTES, tf.YTDLP, tf.FFMPEG = self.old
        tf._current.clear()
        self.tmp.cleanup()

    def create(self, name, size=1, age=0.0):
        p = tf.FOLDER / name
        p.write_bytes(b"x" * size)
        t = time.time() - age
        os.utime(p, (t, t))
        return p

    def ytdlp(self, script=YTDLP_OK):
        f = tf.FOLDER / "yt"
        f.write_text(script)
        f.chmod(0o755)
        tf.YTDLP = str(f)


class IsValidTests(Base):
    def test_youtube_keys(self):
        self.assertTrue(tf.is_valid("dQw4w9WgXcQ"))
        self.assertTrue(tf.is_valid("a-b_c123456"))
        self.assertFalse(tf.is_valid(None))
        self.assertFalse(tf.is_valid("kort"))
        self.assertFalse(tf.is_valid("../../etc/pa"))
        self.assertFalse(tf.is_valid("dQw4w9WgXcQ.mp4"))

    def test_mark(self):
        self.create("aaaaaaaaaaa.mp4")
        cards = [{"trailer": "aaaaaaaaaaa"}, {"trailer": "bbbbbbbbbbb"}, {"trailer": None}]
        tf.mark(cards)
        self.assertEqual([c["trailer_file"] for c in cards], [True, False, False])


class CleanUpTests(Base):
    def test_old_ones_not_shown_are_removed(self):
        self.create("aaaaaaaaaaa.mp4", age=tf.MAX_AGE + 60)
        self.create("bbbbbbbbbbb.mp4", age=tf.MAX_AGE + 60)
        self.create("ccccccccccc.mp4", age=60)
        tf._current.add("bbbbbbbbbbb")
        removed = tf.clean_up()
        self.assertEqual(removed, ["aaaaaaaaaaa.mp4"])
        self.assertTrue((tf.FOLDER / "bbbbbbbbbbb.mp4").exists())
        self.assertTrue((tf.FOLDER / "ccccccccccc.mp4").exists())

    def test_partial_files_removed_after_an_hour(self):
        self.create(".tmp-aaaaaaaaaaa.f137.mp4", age=tf.PARTIAL_AGE + 60)
        self.create(".tmp-bbbbbbbbbbb.f137.mp4", age=60)
        self.assertEqual(tf.clean_up(), [".tmp-aaaaaaaaaaa.f137.mp4"])

    def test_cap_removes_oldest_and_not_shown_first(self):
        tf.MAX_BYTES = 3 * MB
        self.create("aaaaaaaaaaa.mp4", MB, age=300)   # shown, oldest
        self.create("bbbbbbbbbbb.mp4", MB, age=200)
        self.create("ccccccccccc.mp4", MB, age=100)
        self.create("ddddddddddd.mp4", MB, age=50)
        tf._current.add("aaaaaaaaaaa")
        self.assertEqual(tf.clean_up(), ["bbbbbbbbbbb.mp4"])

    def test_empty_folder(self):
        tf.FOLDER = tf.FOLDER / "does-not-exist"
        self.assertEqual(tf.clean_up(), [])


class PrepareTests(Base):
    def test_without_ytdlp_nothing_is_fetched_but_current_is_set(self):
        tf.YTDLP = "/does/not/exist/yt-dlp"
        tf.prepare(["aaaaaaaaaaa", None, "aaaaaaaaaaa", "invalid"])
        self.assertEqual(tf._current, {"aaaaaaaaaaa"})
        self.assertEqual(tf._in_progress, set())

    def test_fetches_with_the_tool_and_renames(self):
        self.ytdlp()

        async def run():
            tf.prepare(["aaaaaaaaaaa"])
            await asyncio.gather(*list(tf._tasks))

        asyncio.run(run())
        self.assertTrue((tf.FOLDER / "aaaaaaaaaaa.mp4").is_file())
        self.assertEqual(tf._in_progress, set())

    def test_failed_is_not_retried_immediately(self):
        self.ytdlp(YTDLP_FAIL)

        async def run():
            tf.prepare(["aaaaaaaaaaa"])
            await asyncio.gather(*list(tf._tasks))
            tf.prepare(["aaaaaaaaaaa"])
            self.assertEqual(tf._in_progress, set())
            await asyncio.gather(*list(tf._tasks))

        asyncio.run(run())
        self.assertIn("aaaaaaaaaaa", tf._failed)
        self.assertFalse((tf.FOLDER / "aaaaaaaaaaa.mp4").exists())


class StatusTests(Base):
    def test_states(self):
        tf.YTDLP = "/does/not/exist/yt-dlp"
        tf.prepare(["aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc", "ddddddddddd"],
                   {"aaaaaaaaaaa": "Utvalt · A", "bbbbbbbbbbb": "För dig · B"})
        self.create("aaaaaaaaaaa.mp4", MB)
        tf._in_progress.add("bbbbbbbbbbb")
        tf._failed["ccccccccccc"] = time.time()
        tf._errors["ccccccccccc"] = "Sign in to confirm your age"
        s = tf.status()
        self.assertTrue(s["folder_mb"] >= 1)
        states = [(r["name"], r["state"]) for r in s["trailers"]]
        self.assertEqual(states, [("Utvalt · A", "ready"), ("För dig · B", "downloading"), ("ccccccccccc", "failed"), ("ddddddddddd", "queued")])
        self.assertEqual(s["trailers"][2]["error"], "Sign in to confirm your age")
        self.assertEqual(s["trailers"][0]["mb"], 1.0)


class MeasuringTests(unittest.TestCase):
    OUT = (
        "  Stream #0:0[0x1](und): Video: h264 (High) (avc1 / 0x31637661), yuv420p(tv, bt709, progressive), 1280x720 [SAR 1:1 DAR 16:9], 1500 kb/s, 24 fps\n"
        "[Parsed_cropdetect_0 @ 0x1] x1:0 x2:1279 y1:92 y2:627 w:1280 h:528 x:0 y:96 pts:1 t:0.5 crop=1280:528:0:96\n"
        "[Parsed_cropdetect_0 @ 0x1] x1:0 x2:1279 y1:92 y2:627 w:1280 h:536 x:0 y:92 pts:2 t:9.5 crop=1280:536:0:92\n"
    )

    def test_size_and_crop(self):
        size = tf.parse_size(self.OUT)
        self.assertEqual(size, (1280, 720))
        self.assertEqual(tf.parse_crop(self.OUT, size), [0, 92, 1280, 536])

    def test_crop_without_borders_or_unreasonable(self):
        self.assertIsNone(tf.parse_crop("crop=1280:720:0:0", (1280, 720)))
        self.assertIsNone(tf.parse_crop("crop=1280:200:0:260", (1280, 720)))  # nearly all dark
        self.assertIsNone(tf.parse_crop("crop=1280:536:0:300", (1280, 720)))  # outside the picture
        self.assertIsNone(tf.parse_crop("", (1280, 720)))
        self.assertIsNone(tf.parse_crop("crop=1280:536:0:92", None))

    def test_start_after_logos(self):
        text = ("[blackdetect @ 0x1] black_start:0 black_end:1.5 black_duration:1.5\n"
                "[blackdetect @ 0x1] black_start:4.5 black_end:5.04 black_duration:0.54\n"
                "[blackdetect @ 0x1] black_start:11 black_end:11.5 black_duration:0.5\n")
        self.assertEqual(tf.parse_black(text), [(0.0, 1.5), (4.5, 5.04), (11.0, 11.5)])
        self.assertEqual(tf.pick_start(tf.parse_black(text)), 5.04)
        self.assertEqual(tf.pick_start([]), tf.DEFAULT_START)


class InfoTests(Base):
    def test_mark_with_measurement(self):
        self.create("aaaaaaaaaaa.mp4")
        (tf.FOLDER / "aaaaaaaaaaa.json").write_text('{"start": 5.0, "crop": [0, 92, 1280, 536], "size": [1280, 720]}')
        self.create("bbbbbbbbbbb.mp4")
        (tf.FOLDER / "bbbbbbbbbbb.json").write_text('{"start": 2.0, "crop": null, "size": [1280, 720]}')
        cards = [{"trailer": "aaaaaaaaaaa"}, {"trailer": "bbbbbbbbbbb"}]
        tf.mark(cards)
        self.assertEqual(cards[0]["trailer_start"], 5.0)
        self.assertEqual(cards[0]["trailer_crop"], [0, 92, 1280, 536, 1280, 720])
        self.assertEqual(cards[1]["trailer_start"], 2.0)
        self.assertNotIn("trailer_crop", cards[1])

    def test_mark_reads_old_size_field(self):
        # .json files written before the translation call the field `storlek`.
        self.create("aaaaaaaaaaa.mp4")
        (tf.FOLDER / "aaaaaaaaaaa.json").write_text('{"start": 5.0, "crop": [0, 92, 1280, 536], "storlek": [1280, 720]}')
        cards = [{"trailer": "aaaaaaaaaaa"}]
        tf.mark(cards)
        self.assertEqual(cards[0]["trailer_crop"], [0, 92, 1280, 536, 1280, 720])

    def test_clean_up_removes_lone_json(self):
        (tf.FOLDER / "ccccccccccc.json").write_text("{}")
        tf.clean_up()
        self.assertFalse((tf.FOLDER / "ccccccccccc.json").exists())


class TitlePageTests(Base):
    def test_fetch_one_does_not_affect_featured_and_is_timed(self):
        self.ytdlp()
        tf.FFMPEG = "/does/not/exist/ffmpeg"

        async def run():
            tf.prepare(["aaaaaaaaaaa"])
            tf.fetch_one("bbbbbbbbbbb", "Titelsidan · B")
            self.assertTrue(tf.state("bbbbbbbbbbb")["downloading"])
            await asyncio.gather(*list(tf._tasks))

        asyncio.run(run())
        self.assertEqual(tf._current, {"aaaaaaaaaaa"})
        self.assertEqual(tf.state("bbbbbbbbbbb"), {"ready": True, "downloading": False, "start": None})
        rows = {r["key"]: r for r in tf.status()["trailers"]}
        self.assertEqual(rows["bbbbbbbbbbb"]["name"], "Titelsidan · B")
        self.assertIn("seconds", rows["bbbbbbbbbbb"])

    def test_title_file_is_not_cleaned_up_right_away(self):
        tf._title_keys.append("bbbbbbbbbbb")
        self.create("bbbbbbbbbbb.mp4", age=2 * tf.MAX_AGE)
        tf.clean_up()
        self.assertTrue((tf.FOLDER / "bbbbbbbbbbb.mp4").is_file())

    def test_invalid_and_already_ready(self):
        tf.fetch_one("invalid")
        self.assertEqual(tf._title_keys, [])
        self.create("ccccccccccc.mp4")
        self.ytdlp()
        tf.fetch_one("ccccccccccc")
        self.assertEqual(tf._in_progress, set())
        self.assertEqual(tf.state("invalid"), {"ready": False, "downloading": False})


if __name__ == "__main__":
    unittest.main()
