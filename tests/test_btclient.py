"""BT 下载方式与比特彗星适配的测试：目录探测、参数交接、种子缓存。

不启动真实 BitComet，也不访问网络：启动用假的 Popen 记录参数；
种子用 ``tests.test_bt.build_torrent`` 现造。
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from minxi.core import btclient
from tests.test_bt import build_torrent


class TestEngineAndDirs(unittest.TestCase):
    def test_normalize_engine(self) -> None:
        self.assertEqual(btclient.normalize_engine("BitComet"), btclient.ENGINE_BITCOMET)
        self.assertEqual(btclient.normalize_engine(" builtin "), btclient.ENGINE_BUILTIN)
        self.assertEqual(btclient.normalize_engine(""), btclient.ENGINE_BUILTIN)
        self.assertEqual(btclient.normalize_engine(None), btclient.ENGINE_BUILTIN)
        self.assertEqual(btclient.normalize_engine("utorrent"), btclient.ENGINE_BUILTIN)

    def test_engine_label(self) -> None:
        self.assertEqual(btclient.engine_label("builtin"), "内置下载器")
        self.assertEqual(btclient.engine_label("bitcomet"), "比特彗星 BitComet")
        self.assertEqual(btclient.engine_label("bogus"), "内置下载器")

    def test_resolve_save_dir(self) -> None:
        self.assertEqual(btclient.resolve_save_dir(""), btclient.default_download_dir())
        self.assertEqual(btclient.resolve_save_dir("   "), btclient.default_download_dir())
        self.assertEqual(btclient.resolve_save_dir('"D:\\Anime"'), Path("D:\\Anime"))
        expanded = btclient.resolve_save_dir("~/anime_dl")
        self.assertTrue(expanded.is_absolute())
        self.assertEqual(expanded.name, "anime_dl")

    def test_default_download_dir_under_home(self) -> None:
        default = btclient.default_download_dir()
        self.assertTrue(default.is_absolute())
        self.assertEqual(default.parent.name, "Downloads")
        self.assertEqual(default.name, "minxi_anime")


class TestBitComet(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.app = self.root / "BitComet"
        self.app.mkdir()
        self.exe = self.app / "BitComet.exe"
        self.exe.write_bytes(b"MZ" + b"\x00" * 2046)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_find_in_directory(self) -> None:
        self.assertEqual(btclient.find_bitcomet(self.app), self.exe)
        # 也接受带引号的路径
        self.assertEqual(btclient.find_bitcomet(f'"{self.app}"'), self.exe)

    def test_find_prefers_plain_name(self) -> None:
        (self.app / "BitComet_x64.exe").write_bytes(b"MZ")
        self.assertEqual(btclient.find_bitcomet(self.app), self.exe)

    def test_find_falls_back_to_any_bitcomet_exe(self) -> None:
        self.exe.unlink()
        portable = self.app / "BitCometPortable.exe"
        portable.write_bytes(b"MZ")
        (self.app / "uninst.exe").write_bytes(b"MZ")
        self.assertEqual(btclient.find_bitcomet(self.app), portable)

    def test_find_accepts_exe_path_and_rejects_others(self) -> None:
        self.assertEqual(btclient.find_bitcomet(self.exe), self.exe)
        other = self.app / "uninst.exe"
        other.write_bytes(b"MZ")
        self.assertIsNone(btclient.find_bitcomet(other))
        self.assertIsNone(btclient.find_bitcomet(self.app / "missing.exe"))
        self.assertIsNone(btclient.find_bitcomet(self.root / "empty"))
        self.assertIsNone(btclient.find_bitcomet(""))
        self.assertIsNone(btclient.find_bitcomet(None))

    def test_probe(self) -> None:
        empty = btclient.probe_bitcomet("")
        self.assertFalse(empty.ok)
        self.assertIn("还没有填写", empty.message)

        missing = btclient.probe_bitcomet(self.root / "nope")
        self.assertFalse(missing.ok)
        self.assertIn("不存在", missing.message)

        bare = self.root / "bare"
        bare.mkdir()
        none = btclient.probe_bitcomet(bare)
        self.assertFalse(none.ok)
        self.assertIn("没有找到", none.message)
        self.assertIn(str(bare), none.message)

        ok = btclient.probe_bitcomet(self.app)
        self.assertTrue(ok.ok, ok.message)
        self.assertEqual(Path(ok.exe), self.exe)
        self.assertIn("BitComet.exe", ok.text())
        self.assertIn(str(self.app), ok.text())

    def _patch_popen(self):
        calls: list[tuple[tuple, dict]] = []

        class _FakePopen:
            def __init__(self, args, **kwargs) -> None:  # noqa: ANN001
                calls.append((args, kwargs))

        return calls, mock.patch("minxi.core.btclient.subprocess.Popen", _FakePopen)

    def test_launch_torrent_file(self) -> None:
        torrent = self.root / "show.torrent"
        torrent.write_bytes(b"d4:infod4:name1:Xee")
        calls, patcher = self._patch_popen()
        with patcher:
            exe = btclient.launch_bitcomet(self.app, torrent)
        self.assertEqual(exe, self.exe)
        self.assertEqual(len(calls), 1)
        args, kwargs = calls[0]
        self.assertEqual(args[0], str(self.exe))
        self.assertEqual(args[1], str(torrent.resolve()))
        self.assertEqual(kwargs["cwd"], str(self.app))
        self.assertTrue(kwargs["close_fds"])

    def test_launch_passes_magnet_and_url_through(self) -> None:
        calls, patcher = self._patch_popen()
        with patcher:
            btclient.launch_bitcomet(self.app, "magnet:?xt=urn:btih:" + "a" * 40)
            btclient.launch_bitcomet(self.app, "https://example.com/1.torrent")
        self.assertEqual(calls[0][0][1], "magnet:?xt=urn:btih:" + "a" * 40)
        self.assertEqual(calls[1][0][1], "https://example.com/1.torrent")

    def test_launch_errors(self) -> None:
        with self.assertRaises(btclient.ClientError) as ctx:
            btclient.launch_bitcomet("", self.root / "x.torrent")
        self.assertIn("不可用", str(ctx.exception))

        with self.assertRaises(btclient.ClientError):
            btclient.launch_bitcomet(self.app, "")

        with self.assertRaises(btclient.ClientError) as ctx:
            btclient.launch_bitcomet(self.app, self.root / "missing.torrent")
        self.assertIn("不存在", str(ctx.exception))

        wrong = self.root / "readme.txt"
        wrong.write_text("hi", encoding="utf-8")
        with self.assertRaises(btclient.ClientError) as ctx:
            btclient.launch_bitcomet(self.app, wrong)
        self.assertIn(".torrent", str(ctx.exception))


class TestTorrentCache(unittest.TestCase):
    def test_cache_torrent_bytes_name_and_content(self) -> None:
        payload, _joined = build_torrent([b"x" * 5000], announce="http://127.0.0.1:1/announce")
        from minxi.core import torrent

        detail = torrent.parse_detail(payload)
        with tempfile.TemporaryDirectory() as tmp:
            path = btclient.cache_torrent_bytes(payload, tmp)
            self.assertEqual(path, Path(tmp) / "bt" / "torrents" / f"{detail.info_hash_hex.lower()}.torrent")
            self.assertEqual(path.read_bytes(), payload)

    def test_prepare_target_prefers_cached_torrent(self) -> None:
        payload, _joined = build_torrent([b"y" * 3000])
        from minxi.core import btsearch

        release = btsearch.Release(provider="nyaa", title="x", torrent="https://example.com/1.torrent")
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch("minxi.core.btsearch.fetch_torrent", return_value=(release, payload)):
                target, resolved = btclient.prepare_target(release, tmp)
            self.assertTrue(target.endswith(".torrent"))
            self.assertTrue(Path(target).is_file())
            self.assertIs(resolved, release)

    def test_prepare_target_falls_back_to_magnet(self) -> None:
        from minxi.core import btsearch

        release = btsearch.Release(
            provider="dmhy", title="magnet only", magnet="magnet:?xt=urn:btih:" + "c" * 40
        )
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch(
                "minxi.core.btsearch.fetch_torrent",
                side_effect=btsearch.SearchError("只有磁力"),
            ):
                target, resolved = btclient.prepare_target(release, tmp)
        self.assertTrue(target.startswith("magnet:"))
        self.assertIs(resolved, release)


if __name__ == "__main__":
    unittest.main()
