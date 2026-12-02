import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("musicsquare", ROOT / "scripts" / "musicsquare.py")
ms = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(ms)


class TestDuration(unittest.TestCase):
    def test_seconds(self):
        self.assertEqual(ms.parse_duration(267), 267)
        self.assertEqual(ms.parse_duration("267"), 267)

    def test_clock(self):
        self.assertEqual(ms.parse_duration("04:47"), 287)
        self.assertEqual(ms.parse_duration("1:02:03"), 3723)
        self.assertEqual(ms.parse_duration("bad"), 0)


class TestLyrics(unittest.TestCase):
    def test_multiple_timestamps(self):
        lines = ms.parse_lrc("[00:01.00][00:03.00]Hello")
        self.assertEqual([x["time"] for x in lines], [1.0, 3.0])
        self.assertEqual({x["text"] for x in lines}, {"Hello"})

    def test_offset(self):
        lines = ms.parse_lrc("[offset:500]\n[00:01.00]Hi")
        self.assertAlmostEqual(lines[0]["time"], 1.5, places=3)

    def test_srt(self):
        srt = ms.lrc_to_srt("[00:01.00]Hello\n[00:03.50]World")
        self.assertIn("00:00:01,000 --> 00:00:03,500", srt)
        self.assertIn("Hello", srt)

    def test_txt(self):
        self.assertEqual(ms.lyrics_to_text("[00:01.00]Hello", "txt"), "Hello")


class TestFormat(unittest.TestCase):
    def test_magic(self):
        self.assertEqual(ms.detect_format(b"fLaC" + b"\x00" * 8), "flac")
        self.assertEqual(ms.detect_format(b"ID3" + b"\x00" * 8), "mp3")
        self.assertEqual(ms.detect_format(b"OggS" + b"\x00" * 8), "ogg")

    def test_html_is_not_audio(self):
        self.assertIsNone(ms.detect_format(b"<!DOCTYPE html>", "text/html"))
        self.assertIsNone(ms.detect_format(b'{"error": 1}', "application/json"))


class TestFilename(unittest.TestCase):
    def test_illegal_chars(self):
        name = ms.safe_filename('a/b:c*?"<>|')
        for ch in '/\\:*?"<>|':
            self.assertNotIn(ch, name)

    def test_reserved(self):
        self.assertTrue(ms.safe_filename("CON").startswith("_"))


class TestTrack(unittest.TestCase):
    def test_serialize_and_library(self):
        track = ms.make_track(
            "kuwo",
            "MUSIC_1",
            "晴天",
            "周杰伦",
            album="叶惠美",
            duration_sec=269,
            quality_hint="flac",
            quality_label="LOSSLESS",
            keyword="周杰伦 晴天",
            index=1,
        )
        raw = ms.serialize_track(track)
        self.assertEqual(raw["uid"], "kuwo-MUSIC_1")
        self.assertEqual(raw["keyword"], "周杰伦 晴天")
        self.assertEqual(raw["displayIndex"], 1)
        self.assertEqual(raw["duration_sec"], 269)
        self.assertFalse(raw["detailsLoaded"])

        library = ms.make_library([track], "测试")
        self.assertEqual(library["version"], 1)
        self.assertEqual(library["playlists"][0]["name"], "测试")
        self.assertEqual(library["playlists"][0]["tracks"][0]["uid"], "kuwo-MUSIC_1")

    def test_site_payload(self):
        payload = {
            "favorites": [],
            "playlists": [
                {
                    "id": "pl-1",
                    "name": "p",
                    "tracks": [
                        {
                            "uid": "kuwo-MUSIC_1",
                            "source": "kuwo",
                            "displayIndex": 2,
                            "keyword": "kw",
                            "songid": "MUSIC_1",
                            "title": "t",
                            "artist": "a",
                        }
                    ],
                }
            ],
        }
        tracks = ms.tracks_from_payload(payload)
        self.assertEqual(len(tracks), 1)
        self.assertEqual(tracks[0]["locator"], {"keyword": "kw", "index": 2})


class TestQuality(unittest.TestCase):
    def test_fallback(self):
        warning = ms._quality_fallback_warning("lossless", {"declared_quality": "320K"})
        self.assertIsNotNone(warning)
        self.assertEqual(warning["code"], "QUALITY_FALLBACK")
        self.assertIsNone(
            ms._quality_fallback_warning("lossless", {"declared_quality": "LOSSLESS"})
        )


if __name__ == "__main__":
    unittest.main()
