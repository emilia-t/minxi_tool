"""MKV 容器解析：变长整数、轨道表定位、字幕轨识别。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from minxi.core import mkv
from tests.fixture_mkv import build_mkv, elem, unknown_elem, vint


class TestVint(unittest.TestCase):
    def test_shortest_width(self) -> None:
        self.assertEqual(vint(0), b"\x80")
        self.assertEqual(vint(1), b"\x81")
        self.assertEqual(vint(126), b"\xfe")

    def test_wide_values(self) -> None:
        self.assertEqual(vint(127), b"\x40\x7f")
        self.assertEqual(vint(0x1234), b"\x52\x34")


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def write(self, name: str, data: bytes) -> Path:
        path = self.root / name
        path.write_bytes(data)
        return path


class TestReadInfo(_Base):
    def test_reads_embedded_subtitles(self) -> None:
        path = self.write(
            "ep01.mkv",
            build_mkv(subtitles=(("chi", "简体中文", False), ("jpn", "日本語", True))),
        )
        info = mkv.read_info(path)
        self.assertTrue(info.ok, info.error)
        self.assertEqual(len(info.tracks), 4)  # 1 视频 + 1 音频 + 2 字幕
        self.assertEqual(len(info.subtitles), 2)
        self.assertTrue(info.has_subtitle)
        self.assertEqual(info.subtitle_summary(), "2 轨 · 中/日")

        chi, jpn = info.subtitles
        self.assertEqual(chi.lang_code, "zh")
        self.assertEqual(chi.codec_label, "ASS")
        self.assertEqual(chi.name, "简体中文")
        self.assertFalse(chi.forced)
        self.assertTrue(jpn.forced)
        self.assertEqual(jpn.lang_label, "日")

    def test_video_without_subtitle(self) -> None:
        info = mkv.read_info(self.write("plain.mkv", build_mkv()))
        self.assertTrue(info.ok)
        self.assertFalse(info.has_subtitle)
        self.assertEqual(info.subtitle_summary(), "无")
        self.assertEqual(len(info.audios), 1)

    def test_unknown_size_segment(self) -> None:
        """流式写出的 Segment 长度是全 1，得靠往里走而不是跳过。"""
        info = mkv.read_info(
            self.write("stream.mkv", build_mkv(subtitles=(("eng", "", False),),
                                               unknown_segment_size=True))
        )
        self.assertTrue(info.ok, info.error)
        self.assertTrue(info.has_subtitle)

    def test_known_size_segment(self) -> None:
        info = mkv.read_info(
            self.write("sized.mkv", build_mkv(subtitles=(("eng", "", False),),
                                              unknown_segment_size=False))
        )
        self.assertTrue(info.ok, info.error)
        self.assertEqual(info.subtitles[0].lang_label, "英")

    def test_cluster_before_tracks(self) -> None:
        """轨道表不在最前面时，也要靠 seek 跳过 Cluster 找到它。"""
        info = mkv.read_info(
            self.write("late.mkv", build_mkv(subtitles=(("chi", "", False),),
                                             cluster_first=True))
        )
        self.assertTrue(info.ok, info.error)
        self.assertTrue(info.has_subtitle)

    def test_bcp47_language_preferred(self) -> None:
        """同时带 chi 与 zh-Hant 时，用更精确的 BCP 47 那个。"""
        fields = (
            elem(b"\xd7", b"\x01")
            + elem(b"\x83", b"\x11")
            + elem(b"\x86", b"S_TEXT/ASS")
            + elem(b"\x22\xb5\x9c", b"chi")
            + elem(b"\x22\xb5\x9d", b"zh-Hant")
        )
        data = (
            elem(b"\x1a\x45\xdf\xa3", elem(b"\x42\x82", b"matroska"))
            + unknown_elem(b"\x18\x53\x80\x67", elem(b"\x16\x54\xae\x6b", elem(b"\xae", fields)))
        )
        info = mkv.read_info(self.write("hant.mkv", data))
        self.assertTrue(info.ok, info.error)
        self.assertEqual(info.subtitles[0].language, "zh-Hant")
        self.assertEqual(info.subtitles[0].lang_code, "zh")

    def test_absurd_field_length_is_ignored(self) -> None:
        """损坏的文件可能报一个天文数字般的字段长度，不能照着读。"""
        fields = (
            elem(b"\xd7", b"\x01")
            + elem(b"\x83", b"\x11")
            + elem(b"\x86", b"x" * 5000)  # CodecID 长度远超正常值
        )
        data = (
            elem(b"\x1a\x45\xdf\xa3", elem(b"\x42\x82", b"matroska"))
            + unknown_elem(b"\x18\x53\x80\x67", elem(b"\x16\x54\xae\x6b", elem(b"\xae", fields)))
        )
        info = mkv.read_info(self.write("huge.mkv", data))
        self.assertTrue(info.ok, info.error)
        self.assertEqual(len(info.subtitles), 1)
        self.assertEqual(info.subtitles[0].codec, "")
        self.assertEqual(info.subtitles[0].codec_label, "未知编码")

    def test_not_matroska(self) -> None:
        info = mkv.read_info(self.write("fake.mkv", b"not a mkv file at all"))
        self.assertFalse(info.ok)
        self.assertIn("Matroska", info.error)

    def test_empty_file(self) -> None:
        info = mkv.read_info(self.write("empty.mkv", b""))
        self.assertFalse(info.ok)

    def test_truncated_file_does_not_raise(self) -> None:
        data = build_mkv(subtitles=(("chi", "", False),))
        info = mkv.read_info(self.write("cut.mkv", data[: len(data) // 3]))
        self.assertIsInstance(info, mkv.MkvInfo)  # 读到哪算哪，不抛异常

    def test_missing_file(self) -> None:
        info = mkv.read_info(self.root / "nope.mkv")
        self.assertFalse(info.ok)
        self.assertTrue(info.error)

    def test_has_embedded_subtitle_helper(self) -> None:
        with_sub = self.write("a.mkv", build_mkv(subtitles=(("chi", "", False),)))
        without = self.write("b.mkv", build_mkv())
        self.assertTrue(mkv.has_embedded_subtitle(with_sub))
        self.assertFalse(mkv.has_embedded_subtitle(without))


class TestTrackLabels(unittest.TestCase):
    def test_codec_labels(self) -> None:
        cases = {
            "S_TEXT/UTF8": "SRT",
            "S_TEXT/ASS": "ASS",
            "S_HDMV/PGS": "PGS",
            "S_VOBSUB": "VobSub",
            "S_TEXT/UNKNOWNX": "UNKNOWNX",
            "": "未知编码",
        }
        for codec, expected in cases.items():
            self.assertEqual(mkv.Track(codec=codec).codec_label, expected)

    def test_language_labels(self) -> None:
        self.assertEqual(mkv.Track(language="jpn").lang_label, "日")
        self.assertEqual(mkv.Track(language="chi").lang_label, "中")
        self.assertEqual(mkv.Track(language="eng").lang_label, "英")
        self.assertEqual(mkv.Track(language="und").lang_label, "未标注")
        self.assertEqual(mkv.Track(language="").lang_label, "未标注")


if __name__ == "__main__":
    unittest.main()
