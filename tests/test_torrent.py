"""种子解析的测试：只看「读得对、错得清楚、字幕数得准」。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from minxi.core import torrent


def enc(value: object) -> bytes:
    """测试自带的 bencode 编码器。不借用被测模块，免得编码和解码一起错。"""
    if isinstance(value, int):
        return b"i%de" % value
    if isinstance(value, str):
        value = value.encode("utf-8")
    if isinstance(value, bytes):
        return b"%d:%s" % (len(value), value)
    if isinstance(value, list):
        return b"l" + b"".join(enc(item) for item in value) + b"e"
    if isinstance(value, dict):
        body = b"".join(
            enc(key) + enc(item) for key, item in sorted(value.items(), key=lambda kv: kv[0])
        )
        return b"d" + body + b"e"
    raise TypeError(type(value))


def multi_torrent() -> bytes:
    info = {
        b"name": b"[DBD-Raws] Show",
        b"files": [
            {b"length": 1024, b"path": [b"[DBD-Raws] Show", b"Show 01.mkv"]},
            {b"length": 2048, b"path": [b"[DBD-Raws] Show", b"Show 02.mkv"]},
            {b"length": 51, b"path": [b"[DBD-Raws] Show", b"Subs", b"Show 01.sc.ass"]},
            {b"length": 52, b"path": [b"[DBD-Raws] Show", b"Subs", b"Show 01.tc.ass"]},
            {b"length": 53, b"path": [b"[DBD-Raws] Show", b"Subs", b"Show 02.srt"]},
            {b"length": 0, b"path": [b"[DBD-Raws] Show", b"_____padding_file_0"]},
            {b"length": 900, b"path": [b"[DBD-Raws] Show", b"Fonts", b"f.ttf"]},
        ],
    }
    return enc(
        {
            b"announce": b"http://tracker.example/announce",
            b"comment": "简繁日双语外挂".encode(),
            b"created by": b"minxi-test",
            b"info": info,
        }
    )


class TestParse(unittest.TestCase):
    def test_multi_file_list(self) -> None:
        meta = torrent.parse(multi_torrent())
        self.assertEqual(meta.name, "[DBD-Raws] Show")
        self.assertEqual(len(meta.files), 6)  # padding 文件被丢掉
        self.assertEqual(meta.files[0].path, "[DBD-Raws] Show/Show 01.mkv")
        self.assertEqual(meta.files[0].size, 1024)
        self.assertEqual(meta.announce, "http://tracker.example/announce")
        self.assertEqual(meta.comment, "简繁日双语外挂")
        self.assertEqual(meta.created_by, "minxi-test")

    def test_subtitle_files(self) -> None:
        meta = torrent.parse(multi_torrent())
        subs = meta.subtitle_files()
        self.assertEqual([item.name for item in subs], ["Show 01.sc.ass", "Show 01.tc.ass", "Show 02.srt"])
        self.assertIn("3 个字幕文件", meta.subtitle_summary())
        self.assertIn("ASS 2", meta.subtitle_summary())
        self.assertIn("SRT 1", meta.subtitle_summary())

    def test_subtitle_summary_without_subs(self) -> None:
        info = {b"name": b"only.mkv", b"length": 10}
        meta = torrent.parse(enc({b"info": info}))
        self.assertEqual(meta.subtitle_files(), [])
        self.assertIn("没有外挂字幕", meta.subtitle_summary())
        self.assertIn("没有 .ass", meta.describe())

    def test_single_file(self) -> None:
        info = {b"name": b"[Group] Movie.mkv", b"length": 123456}
        meta = torrent.parse(enc({b"announce": b"udp://t", b"info": info}))
        self.assertEqual([item.path for item in meta.files], ["[Group] Movie.mkv"])
        self.assertEqual(meta.total_size, 123456)

    def test_size_text(self) -> None:
        info = {b"name": b"a.mkv", b"length": 15 * 1024 ** 3}
        meta = torrent.parse(enc({b"info": info}))
        self.assertEqual(meta.size_text, "15.0 GB")

        info = {b"name": b"b.mkv", b"length": 700 * 1024}
        self.assertEqual(torrent.parse(enc({b"info": info})).size_text, "700.0 KB")

    def test_info_hash_is_hex(self) -> None:
        meta = torrent.parse(multi_torrent())
        self.assertEqual(len(meta.info_hash), 40)
        int(meta.info_hash, 16)  # 不是十六进制会抛 ValueError

    def test_utf8_paths_preferred(self) -> None:
        info = {
            b"name": b"Show",
            b"files": [
                {
                    b"length": 10,
                    b"path": [b"Show", b"01.ass"],
                    b"path.utf-8": [b"Show", "异世界".encode() + b" 01.ass"],
                }
            ],
        }
        meta = torrent.parse(enc({b"info": info}))
        self.assertEqual(meta.files[0].path, "Show/异世界 01.ass")


class TestErrors(unittest.TestCase):
    def assert_error(self, data: bytes, keyword: str = "") -> None:
        with self.assertRaises(torrent.TorrentError) as ctx:
            torrent.parse(data)
        if keyword:
            self.assertIn(keyword, str(ctx.exception))

    def test_empty(self) -> None:
        self.assert_error(b"", "为空")

    def test_not_a_dict(self) -> None:
        self.assert_error(enc([b"a"]), "不是字典")

    def test_missing_info(self) -> None:
        self.assert_error(enc({b"announce": b"x"}), "缺少 info")

    def test_truncated(self) -> None:
        self.assert_error(multi_torrent()[:20])

    def test_bad_length(self) -> None:
        self.assert_error(b"d4:infod4:name999:abc e e", "长度")

    def test_read_missing_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(torrent.TorrentError):
                torrent.read(Path(temp) / "nope.torrent")


class TestRead(unittest.TestCase):
    def test_read_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / "show.torrent"
            target.write_bytes(multi_torrent())
            meta = torrent.read(target)
            self.assertEqual(len(meta.files), 6)


if __name__ == "__main__":
    unittest.main()
