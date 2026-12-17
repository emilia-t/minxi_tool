"""内置播放器的外挂字幕测试：同名查找、ASS/SSA/SRT/VTT 解析、按时间取词。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from minxi.core import player


class PlayerSubtitleTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write(self, name: str, text: str) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_find_same_name_subtitles_ordering_and_scope(self) -> None:
        video = self.root / "[Group] Show - 01.mkv"
        video.write_bytes(b"")
        expected = [
            "[Group] Show - 01.sc.ass",
            "[Group] Show - 01.ass",
            "[Group] Show - 01.srt",
            "[Group] Show - 01.tc.ass",
            "[Group] Show - 01.ja.srt",
        ]
        for name in reversed(expected):
            self._write(name, "")
        # 不同集、不同目录、不支持的格式都不该被挂上
        self._write("[Group] Show - 02.ass", "")
        self._write("Subs/[Group] Show - 01.ass", "")
        self._write("[Group] Show - 01.sup", "")
        self._write("other.mkv", "")

        found = player.find_subtitles(video)
        self.assertEqual([path.name for path in found], expected)
        self.assertTrue(all(path.parent == self.root for path in found))

    def test_find_subtitles_missing_dir_is_empty(self) -> None:
        self.assertEqual(player.find_subtitles(self.root / "nope" / "a.mp4"), [])

    def test_ass_track_timing_and_text_cleanup(self) -> None:
        path = self._write(
            "ep.ass",
            """[Script Info]
Title: demo

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Comment: 0,0:00:00.00,0:00:05.00,Default,,0,0,0,,注释不该显示
Dialogue: 0,0:00:01.00,0:00:03.50,Default,,0,0,0,,{\\an8}你好，\\N世界
Dialogue: 0,0:00:02.00,0:00:04.00,Default,,0,0,0,,顶部歌词{\\pos(10,20)}
Dialogue: 0,0:00:05.10,0:00:06.00,Default,,0,0,0,,第三句
""",
        )
        track = player.load_track(path)
        self.assertTrue(track.ok, track.error)
        self.assertEqual(track.kind, "ass")
        self.assertEqual(track.cue_count, 3)
        self.assertEqual(track.cues[0].start_ms, 1000)
        self.assertEqual(track.cues[0].end_ms, 3500)
        self.assertEqual(track.cues[0].text, "你好，\n世界")
        self.assertEqual(track.cues[1].text, "顶部歌词")

        self.assertEqual(track.text_at(500), "")
        self.assertEqual(track.text_at(1000), "你好，\n世界")
        self.assertEqual(track.text_at(2000), "你好，\n世界\n顶部歌词")
        self.assertEqual(track.text_at(3600), "顶部歌词")
        self.assertEqual(track.text_at(4100), "")
        self.assertEqual(track.text_at(5100), "第三句")

    def test_srt_and_vtt_tracks(self) -> None:
        srt = self._write(
            "ep.srt",
            "1\n00:00:01,000 --> 00:00:02,000\n<i>Hello</i> &amp; world\n\n"
            "2\n00:00:02,500 --> 00:00:03,000\nSecond\n",
        )
        srt_track = player.load_track(srt)
        self.assertTrue(srt_track.ok, srt_track.error)
        self.assertEqual(srt_track.kind, "srt")
        self.assertEqual(srt_track.text_at(1200), "Hello & world")
        self.assertEqual(srt_track.text_at(2600), "Second")

        vtt = self._write(
            "ep.vtt",
            "WEBVTT\n\n00:00.000 --> 00:01.500 align:start\n<v Speaker>第一行</v>\n\n"
            "00:00:02.000 --> 00:00:04.000\n<00:00:02.500><c.yellow>第二行</c>\n",
        )
        vtt_track = player.load_track(vtt)
        self.assertTrue(vtt_track.ok, vtt_track.error)
        self.assertEqual(vtt_track.kind, "vtt")
        self.assertEqual(vtt_track.text_at(700), "第一行")
        self.assertEqual(vtt_track.text_at(2000), "第二行")

    def test_broken_or_unsupported_subtitle_reports_error(self) -> None:
        missing = player.load_track(self.root / "ghost.ass")
        self.assertFalse(missing.ok)
        self.assertIn("字幕解析失败", missing.error)

        unsupported = player.load_track(self._write("ep.sub", "x"))
        self.assertFalse(unsupported.ok)
        self.assertIn("不支持", unsupported.error)

        empty = player.load_track(self._write("empty.srt", "1\n00:00:01,000 --> 00:00:02,000\n\n"))
        self.assertFalse(empty.ok)
        self.assertIn("没有可显示", empty.error)
        self.assertEqual(empty.text_at(1000), "")

    def test_format_ms(self) -> None:
        self.assertEqual(player.format_ms(-5), "00:00")
        self.assertEqual(player.format_ms(65_000), "01:05")
        self.assertEqual(player.format_ms(3_665_000), "1:01:05")


if __name__ == "__main__":
    unittest.main()
