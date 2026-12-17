"""MP4 容器解析：box 遍历、stsd 样本格式、语言、标题、章节轨排除与容错。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from minxi.core import mp4
from tests.fixture_mp4 import build_mp4, box, track, write_mp4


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

    def info(self, tracks, **kwargs) -> mp4.Mp4Info:
        return mp4.read_info(self.write("sample.mp4", build_mp4(tracks, **kwargs)))


class TestReadInfo(_Base):
    def test_reads_audio_video_and_embedded_subtitles(self) -> None:
        info = self.info([
            track(1, "vide", "avc1"),
            track(2, "soun", "mp4a", language="jpn"),
            track(3, "soun", "ac-3", language="jpn", title="5.1"),
            track(4, "sbtl", "tx3g", language="chi", title="简体中文"),
            track(5, "sbtl", "tx3g", language="jpn", title="日本語 Forced"),
            track(6, "sbtl", "tx3g", language="eng", enabled=False, title="English"),
        ])
        self.assertTrue(info.ok, info.error)
        self.assertTrue(info.has_subtitle)
        self.assertEqual(len(info.videos), 1)
        self.assertEqual(len(info.audios), 2)
        self.assertEqual(len(info.subtitles), 3)  # 未启用的轨道也照样列出来
        self.assertEqual(info.subtitle_summary(), "3 轨 · 中/日/英")

        video = info.videos[0]
        self.assertEqual(video.codec_label, "H.264")
        self.assertTrue(video.default)
        self.assertEqual(video.number, 1)

        audio_aac, audio_ac3 = info.audios
        self.assertEqual(audio_aac.codec_label, "AAC")
        self.assertEqual(audio_aac.lang_code, "ja")
        self.assertEqual(audio_aac.lang_label, "日")
        self.assertTrue(audio_aac.default)
        self.assertEqual(audio_ac3.codec_label, "AC-3")
        self.assertEqual(audio_ac3.name, "5.1")
        self.assertFalse(audio_ac3.default)

        zh, ja, en = info.subtitles
        self.assertEqual(zh.number, 4)
        self.assertEqual(zh.lang_code, "zh")
        self.assertEqual(zh.lang_label, "中")
        self.assertEqual(zh.codec_label, "mov_text")
        self.assertEqual(zh.name, "简体中文")
        self.assertTrue(zh.default)
        self.assertFalse(zh.forced)
        self.assertTrue(zh.enabled)

        self.assertEqual(ja.lang_label, "日")
        self.assertTrue(ja.forced)  # 标题里写了 Forced
        self.assertFalse(ja.default)  # 同一类里只有第一条启用的算默认

        self.assertEqual(en.lang_label, "英")
        self.assertFalse(en.enabled)
        self.assertFalse(en.default)

    def test_moov_after_large_mdat_and_64bit_mdat(self) -> None:
        """moov 在文件尾时，靠 box 长度 seek 跳过 mdat；顺带验证 64 位长度与 size=0。"""
        tracks = [
            track(1, "vide", "hvc1"),
            track(2, "soun", "ec-3", language="jpn"),
            track(3, "subt", "stpp", language="chi", title="简体"),
        ]
        info = self.info(tracks, moov_first=False, mdat_len=8192, mdat_size64=True)
        self.assertTrue(info.ok, info.error)
        self.assertEqual(info.videos[0].codec_label, "HEVC")
        self.assertEqual(info.audios[0].codec_label, "E-AC-3")
        self.assertEqual(info.subtitles[0].codec_label, "TTML")

        info2 = self.info(tracks, moov_first=True, mdat_len=4096, mdat_zero_size=True)
        self.assertTrue(info2.ok, info2.error)
        self.assertTrue(info2.has_subtitle)

    def test_video_without_subtitles(self) -> None:
        info = self.info([track(1, "vide", "avc1"), track(2, "soun", "mp4a")])
        self.assertTrue(info.ok, info.error)
        self.assertFalse(info.has_subtitle)
        self.assertEqual(info.subtitle_summary(), "无")
        self.assertEqual(mp4.has_embedded_subtitle(self.root / "sample.mp4"), False)

    def test_sample_formats_and_handler_fallbacks(self) -> None:
        info = self.info([
            track(1, "vide", "mp4v"),
            track(2, "soun", "Opus"),
            track(3, "subt", "stpp"),
            track(4, "sbtl", "wvtt"),
            track(5, "clcp", "c608"),
            track(6, "text", "text"),
            track(7, "sbtl", "tx3g"),  # 默认手写题目没给，用通用 handler 名
            track(8, "", "tx3g", language="chi"),  # handler 缺失：按 fourcc 推断
            track(9, "", "mp4a", language="jpn"),
            track(10, "", "avc1"),
        ])
        self.assertTrue(info.ok, info.error)
        self.assertEqual([t.codec_label for t in info.videos], ["MPEG-4", "H.264"])
        self.assertEqual([t.codec_label for t in info.audios], ["Opus", "AAC"])
        self.assertEqual(
            [t.codec_label for t in info.subtitles],
            ["TTML", "WebVTT", "CEA-608", "QT Text", "mov_text", "mov_text"],
        )

    def test_language_variants(self) -> None:
        info = self.info([
            track(1, "vide", "avc1"),
            track(2, "sbtl", "tx3g", language="chi"),
            track(3, "sbtl", "tx3g", language="jpn"),
            track(4, "sbtl", "tx3g", language="eng"),
            track(5, "sbtl", "tx3g", language="und"),
            track(6, "sbtl", "tx3g", language=""),
            track(7, "sbtl", "tx3g", language="chi", elng="zh-Hant"),
            track(8, "sbtl", "tx3g", mac_lang=11),
            track(9, "sbtl", "tx3g", mac_lang=33),
            track(10, "sbtl", "tx3g", language="chi", mdhd_version=1),
            track(11, "sbtl", "tx3g", language="jpn", tkhd_version=1),
        ])
        self.assertTrue(info.ok, info.error)
        subs = info.subtitles
        self.assertEqual([t.lang_code for t in subs[:4]], ["zh", "ja", "en", "und"])
        self.assertEqual([t.lang_label for t in subs[:4]], ["中", "日", "英", "未标注"])
        self.assertEqual(subs[4].lang_label, "未标注")
        self.assertEqual(subs[5].language, "zh-Hant")  # elng 的 BCP 47 优先
        self.assertEqual(subs[5].lang_code, "zh")
        self.assertEqual(subs[6].lang_label, "日")  # 旧式 Mac 语言码 11
        self.assertEqual(subs[7].lang_code, "zh")  # 33 = 简体中文
        self.assertEqual(subs[8].lang_label, "中")  # mdhd v1 的语言偏移
        self.assertEqual(subs[9].lang_label, "日")  # tkhd v1 的 track_id 偏移
        self.assertEqual(subs[9].number, 11)

    def test_track_titles_from_udta_and_handler_names(self) -> None:
        info = self.info([
            track(1, "vide", "avc1"),
            track(2, "sbtl", "tx3g", title="简体中文", udta_style="name"),
            track(3, "sbtl", "tx3g", title="繁体中文", udta_style="meta"),
            track(4, "sbtl", "tx3g", title="日本語", udta_style="qt_meta"),
            track(5, "sbtl", "tx3g", handler_name="English"),
            track(6, "sbtl", "tx3g", handler_name="SubtitleHandler"),  # 通用名不算轨道名
            track(7, "sbtl", "tx3g", handler_name="Pascal Name", pascal_name=True),
        ])
        self.assertTrue(info.ok, info.error)
        names = [t.name for t in info.subtitles]
        self.assertEqual(
            names, ["简体中文", "繁体中文", "日本語", "English", "", "Pascal Name"]
        )

    def test_chapter_text_track_is_excluded(self) -> None:
        """被 tref/chap 引用的 text 轨是章节，不是内嵌字幕。"""
        info = self.info([
            track(1, "vide", "avc1", refs=(4,)),
            track(2, "soun", "mp4a", language="jpn"),
            track(4, "text", "text", language="eng"),  # 章节轨
            track(5, "sbtl", "tx3g", language="chi", title="简体"),
        ])
        self.assertTrue(info.ok, info.error)
        self.assertEqual(len(info.subtitles), 1)
        self.assertEqual(info.subtitles[0].number, 5)
        self.assertEqual(info.subtitles[0].name, "简体")
        self.assertEqual(info.subtitles[0].lang_label, "中")

    def test_defaults_skip_disabled_tracks(self) -> None:
        info = self.info([
            track(1, "vide", "avc1"),
            track(2, "soun", "mp4a", language="jpn", enabled=False),
            track(3, "soun", "ac-3", language="eng"),
            track(4, "sbtl", "tx3g", language="chi", enabled=False),
            track(5, "sbtl", "tx3g", language="jpn"),
            track(6, "sbtl", "tx3g", language="eng"),
        ])
        self.assertTrue(info.ok, info.error)
        self.assertEqual([t.default for t in info.audios], [False, True])
        self.assertEqual([t.default for t in info.subtitles], [False, True, False])


class TestErrors(_Base):
    def test_not_mp4(self) -> None:
        for name, data in (
            ("movie", b"movie"),
            ("text.mp4", b"this is not an mp4 file at all, just plain text padding"),
            ("empty.mp4", b""),
        ):
            info = mp4.read_info(self.write(name, data))
            self.assertFalse(info.ok, name)
            self.assertIn("MP4", info.error)
            self.assertEqual(info.tracks, [])

    def test_no_moov(self) -> None:
        data = box(b"ftyp", b"isom" + b"\x00" * 8) + box(b"mdat", b"\x00" * 64)
        info = mp4.read_info(self.write("nomoov.mp4", data))
        self.assertFalse(info.ok)
        self.assertIn("moov", info.error)

    def test_truncated_moov_does_not_raise(self) -> None:
        data = build_mp4([
            track(1, "vide", "avc1"),
            track(2, "sbtl", "tx3g", language="chi", title="简体"),
        ], moov_first=False)
        # 文件只下到 moov 的一半：mdat 后是一个被截断的 moov
        info = mp4.read_info(self.write("cut.mp4", data[: len(data) - 40]))
        self.assertIsInstance(info, mp4.Mp4Info)
        self.assertFalse(info.ok)
        self.assertIn("MP4", info.error)

    def test_broken_box_length_does_not_raise(self) -> None:
        ftyp = box(b"ftyp", b"isom" + b"\x00" * 8)
        broken = (4).to_bytes(4, "big") + b"moov" + b"\x00" * 16
        info = mp4.read_info(self.write("broken.mp4", ftyp + broken))
        self.assertFalse(info.ok)
        self.assertIn("MP4", info.error)

    def test_missing_file(self) -> None:
        info = mp4.read_info(self.root / "nope.mp4")
        self.assertFalse(info.ok)
        self.assertIn("读取失败", info.error)

    def test_write_helper(self) -> None:
        path = self.root / "sub" / "ep.mp4"
        write_mp4(path, [track(1, "vide", "avc1"), track(2, "sbtl", "tx3g", language="chi")])
        info = mp4.read_info(path)
        self.assertTrue(info.ok, info.error)
        self.assertTrue(info.has_subtitle)


if __name__ == "__main__":
    unittest.main()
