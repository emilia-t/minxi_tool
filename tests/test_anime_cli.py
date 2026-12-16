"""「动漫番剧搜索下载」命令行入口的测试。

* 搜索 / 预演：用假的结果列表检查文本与 JSON 输出，不联网；
* 内置下载器：起本机回环假 tracker + 假种子节点，完整跑一遍 ``anime add --yes``；
* 比特彗星路线：拦截 ``launch_bitcomet`` 检查交给它的参数（种子缓存路径 / 磁力链接）。
"""

from __future__ import annotations

import json
import os
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from minxi.cli import main as cli
from minxi.core import bt, btclient, btsearch, config as config_mod
from minxi.core import torrent
from tests.test_bt import FakeSeeder, FakeTracker, build_torrent


def _release(
    provider: str = "dmhy",
    title: str = "葬送的芙莉莲 第01话",
    *,
    torrent_url: str = "https://example.com/1.torrent",
    magnet: str = "",
) -> btsearch.Release:
    return btsearch.Release(
        provider=provider,
        title=title,
        page="https://example.com/topic/1",
        torrent=torrent_url,
        magnet=magnet,
        size="1.2GB",
        date="2026-12-01",
        category="动画",
        publisher="测试字幕组",
        seeders=12,
        leechers=3,
        downloads=100,
    )


class CliCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.appdata = self.root / "appdata"
        self.appdata.mkdir()
        self.save_dir = self.root / "downloads"
        self._env = mock.patch.dict(os.environ, {"APPDATA": str(self.appdata)})
        self._env.start()
        os.environ.pop(config_mod.ENV_CONFIG, None)
        self.events: list[tuple[str, str]] = []
        # 进度回调走的是控制台输出，这里一并收进 events，既方便断言也不往测试日志刷屏
        self._console_patch = mock.patch("minxi.cli.main._console_out", side_effect=self.out)
        self._console_patch.start()
        self.root_cfg = config_mod.Config.load()
        self.root_cfg.bt_port = self._free_port()
        self.root_cfg.save()

    def tearDown(self) -> None:
        self._console_patch.stop()
        self._env.stop()
        self._tmp.cleanup()

    def _free_port(self) -> int:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(("127.0.0.1", 0))
            return sock.getsockname()[1]
        finally:
            sock.close()

    def out(self, text: str, level: str = "info") -> None:
        self.events.append((text, level))

    def run_cli(self, argv: list[str]) -> int:
        self.events.clear()
        return cli.run(argv, self.out)

    @property
    def text(self) -> str:
        return "\n".join(item for item, _level in self.events)

    def json_payload(self) -> dict:
        for item, _level in reversed(self.events):
            stripped = item.strip()
            if stripped.startswith("{"):
                return json.loads(stripped)
        self.fail("没有找到 JSON 输出：\n" + self.text)


class TestAnimeSearch(CliCase):
    def test_table_output(self) -> None:
        reports = [
            btsearch.SearchReport(
                provider="dmhy",
                releases=[
                    _release(),
                    _release(title="葬送的芙莉莲 第02话", magnet="magnet:?xt=urn:btih:" + "b" * 40, torrent_url=""),
                ],
            ),
            btsearch.SearchReport(provider="mikan", error="连接超时"),
        ]
        with mock.patch("minxi.core.btsearch.search", return_value=reports) as search:
            code = self.run_cli(["anime", "search", "葬送的", "芙莉莲", "--source", "dmhy,mikan", "--limit", "5"])
        self.assertEqual(code, cli.EXIT_OK)
        search.assert_called_once_with("葬送的 芙莉莲", sources=("dmhy", "mikan"), limit=5)
        text = self.text
        self.assertIn("■ 动漫花园", text)
        self.assertIn("葬送的芙莉莲 第02话", text)
        self.assertIn("仅磁力", text)
        self.assertIn("■ 蜜柑计划", text)
        self.assertIn("连接超时", text)
        self.assertIn("anime get", text)

    def test_json_output(self) -> None:
        reports = [btsearch.SearchReport(provider="nyaa", releases=[_release("nyaa", "Frieren 01 [1080p]", torrent_url="")])]
        with mock.patch("minxi.core.btsearch.search", return_value=reports):
            code = self.run_cli(["anime", "search", "Frieren", "--json", "--source", "all"])
        self.assertEqual(code, cli.EXIT_OK)
        payload = self.json_payload()
        self.assertEqual(payload["query"], "Frieren")
        self.assertEqual(payload["reports"][0]["provider"], "nyaa")
        self.assertEqual(payload["reports"][0]["label"], "Nyaa")
        item = payload["reports"][0]["releases"][0]
        self.assertEqual(item["title"], "Frieren 01 [1080p]")
        self.assertEqual(item["source"], "待解析")
        self.assertEqual(item["seeders"], 12)

    def test_no_hits_returns_failed(self) -> None:
        reports = [btsearch.SearchReport(provider="dmhy", releases=[])]
        with mock.patch("minxi.core.btsearch.search", return_value=reports):
            code = self.run_cli(["anime", "search", "不存在的东西"])
        self.assertEqual(code, cli.EXIT_FAILED)
        self.assertIn("没有搜到结果", self.text)

    def test_no_hits_json_returns_failed(self) -> None:
        with mock.patch("minxi.core.btsearch.search", return_value=[]):
            code = self.run_cli(["anime", "search", "x", "--json"])
        self.assertEqual(code, cli.EXIT_FAILED)
        self.assertEqual(self.json_payload()["reports"], [])


class TestAnimeGet(CliCase):
    def setUp(self) -> None:
        super().setUp()
        self.reports = [
            btsearch.SearchReport(
                provider="dmhy",
                releases=[
                    _release(title="第一条"),
                    _release(title="第二条", torrent_url="https://example.com/2.torrent"),
                ],
            )
        ]

    def test_preview_does_not_fetch(self) -> None:
        with mock.patch("minxi.core.btsearch.search", return_value=self.reports) as search, \
                mock.patch("minxi.core.btsearch.fetch_torrent") as fetch:
            code = self.run_cli(["anime", "get", "葬送的芙莉莲", "--index", "2", "--save", str(self.save_dir)])
        self.assertEqual(code, cli.EXIT_OK)
        fetch.assert_not_called()
        search.assert_called_once_with("葬送的芙莉莲", sources=btsearch.PROVIDER_KEYS, limit=20)
        text = self.text
        self.assertIn("第二条", text)
        self.assertIn("内置下载器", text)
        self.assertIn(str(self.save_dir), text)
        self.assertIn("预演", text)
        self.assertFalse(self.save_dir.exists())

    def test_preview_json(self) -> None:
        with mock.patch("minxi.core.btsearch.search", return_value=self.reports):
            code = self.run_cli(["anime", "get", "葬送的芙莉莲", "--json"])
        self.assertEqual(code, cli.EXIT_OK)
        payload = self.json_payload()
        self.assertTrue(payload["preview"])
        self.assertEqual(payload["engine"], "builtin")
        self.assertEqual(payload["release"]["title"], "第一条")
        self.assertEqual(payload["release"]["source"], "种子")

    def test_index_out_of_range(self) -> None:
        with mock.patch("minxi.core.btsearch.search", return_value=self.reports):
            code = self.run_cli(["anime", "get", "葬送的芙莉莲", "--index", "5"])
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertIn("--index 超出范围", self.text)

    def test_no_results(self) -> None:
        with mock.patch("minxi.core.btsearch.search", return_value=[btsearch.SearchReport(provider="dmhy", error="超时")]):
            code = self.run_cli(["anime", "get", "x"])
        self.assertEqual(code, cli.EXIT_FAILED)
        self.assertIn("动漫花园：超时", self.text)
        self.assertIn("没有搜到结果", self.text)

    def test_fetch_failure(self) -> None:
        with mock.patch("minxi.core.btsearch.search", return_value=self.reports), \
                mock.patch(
                    "minxi.core.btsearch.fetch_torrent",
                    side_effect=btsearch.SearchError("该资源只有磁力链接，内置下载器不支持"),
                ):
            code = self.run_cli(["anime", "get", "葬送的芙莉莲", "--yes", "--json", "--save", str(self.save_dir)])
        self.assertEqual(code, cli.EXIT_FAILED)
        payload = self.json_payload()
        self.assertFalse(payload["ok"])
        self.assertIn("内置下载器不支持", payload["error"])
        self.assertIn("获取种子失败", self.text)

    def test_builtin_download_with_stub_engine(self) -> None:
        payload, _joined = build_torrent([b"Z" * 33000], name="Stub Show", announce="http://127.0.0.1:1/announce")
        seen = {}

        class StubDownloader:
            def __init__(self, source, save_dir, **kwargs) -> None:
                seen["detail"] = source
                seen["save_dir"] = Path(save_dir)
                seen.update(kwargs)

            def run(self) -> bt.BtStats:
                on_update = seen.get("on_update")
                if on_update:
                    on_update(bt.BtStats(state=bt.ST_VERIFYING, message="校验已有数据"))
                on_update and on_update(bt.BtStats(state=bt.ST_DOWNLOADING, message="下载中", total=33000, downloaded=33000, speed=1))
                return bt.BtStats(
                    state=bt.ST_COMPLETED,
                    name="Stub Show",
                    info_hash="f" * 40,
                    total=33000,
                    downloaded=33000,
                    save_dir=str(seen["save_dir"]),
                    output_dir=str(seen["save_dir"] / "Stub Show"),
                )

        release = _release(title="第一条")
        with mock.patch("minxi.core.btsearch.search", return_value=self.reports), \
                mock.patch("minxi.core.btsearch.fetch_torrent", return_value=(release, payload)), \
                mock.patch("minxi.cli.main.bt.BtDownloader", StubDownloader):
            code = self.run_cli(
                ["anime", "get", "葬送的芙莉莲", "--yes", "--json", "--save", str(self.save_dir), "--timeout", "7"]
            )
        self.assertEqual(code, cli.EXIT_OK, self.text)
        self.assertEqual(seen["save_dir"], self.save_dir)
        self.assertEqual(seen["port"], self.root_cfg.bt_port)
        self.assertEqual(seen["max_peers"], self.root_cfg.bt_max_peers)
        self.assertEqual(seen["idle_timeout"], 7.0)
        self.assertEqual(seen["detail"].name, "Stub Show")
        payload_json = self.json_payload()
        self.assertTrue(payload_json["ok"])
        self.assertEqual(payload_json["state"], bt.ST_COMPLETED)
        self.assertEqual(payload_json["percent"], 100.0)
        self.assertEqual(payload_json["release"]["title"], "第一条")
        text = self.text
        self.assertIn("选中    动漫花园 · 第一条", text)
        self.assertIn("保存到", text)
        self.assertIn("下载完成", text)
        self.assertIn("[校验已有数据] 校验已有数据", text)

    def test_bitcomet_handoff_caches_torrent(self) -> None:
        payload, _joined = build_torrent([b"Q" * 20000], name="Comet Show")
        release = _release(title="第一条")
        fake_exe = self.root / "BitComet.exe"
        fake_exe.write_bytes(b"MZ")
        with mock.patch("minxi.core.btsearch.search", return_value=self.reports), \
                mock.patch("minxi.core.btsearch.fetch_torrent", return_value=(release, payload)), \
                mock.patch("minxi.core.btclient.launch_bitcomet", return_value=fake_exe) as launch:
            code = self.run_cli(
                [
                    "anime", "get", "葬送的芙莉莲", "--yes", "--json",
                    "--engine", "bitcomet", "--save", str(self.save_dir),
                ]
            )
        self.assertEqual(code, cli.EXIT_OK, self.text)
        launch.assert_called_once()
        app_dir_arg, target = launch.call_args.args
        self.assertEqual(app_dir_arg, "")
        detail = torrent.parse_detail(payload)
        expected = self.appdata / "minxi" / "bt" / "torrents" / f"{detail.info_hash_hex.lower()}.torrent"
        self.assertEqual(Path(target), expected)
        self.assertEqual(expected.read_bytes(), payload)
        self.assertTrue(self.save_dir.is_dir())
        data = self.json_payload()
        self.assertTrue(data["ok"])
        self.assertEqual(data["engine"], "bitcomet")
        self.assertEqual(Path(data["exe"]), fake_exe)
        self.assertIn("已交给比特彗星（BitComet.exe）", self.text)

    def test_bitcomet_handoff_magnet_only(self) -> None:
        magnet = "magnet:?xt=urn:btih:" + "a" * 40
        reports = [btsearch.SearchReport(provider="dmhy", releases=[_release(title="只有磁力", torrent_url="", magnet=magnet)])]
        fake_exe = self.root / "BitComet.exe"
        fake_exe.write_bytes(b"MZ")
        with mock.patch("minxi.core.btsearch.search", return_value=reports), \
                mock.patch("minxi.core.btsearch.fetch_torrent", side_effect=btsearch.SearchError("只有磁力")), \
                mock.patch("minxi.core.btclient.launch_bitcomet", return_value=fake_exe) as launch:
            code = self.run_cli(
                ["anime", "get", "x", "--yes", "--json", "--engine", "bitcomet", "--save", str(self.save_dir)]
            )
        self.assertEqual(code, cli.EXIT_OK, self.text)
        self.assertEqual(launch.call_args.args[1], magnet)
        self.assertEqual(self.json_payload()["target"], magnet)
        self.assertIn("磁力链接", self.text)

    def test_bitcomet_launch_failure(self) -> None:
        payload, _joined = build_torrent([b"W" * 10000])
        release = _release(title="第一条")
        with mock.patch("minxi.core.btsearch.search", return_value=self.reports), \
                mock.patch("minxi.core.btsearch.fetch_torrent", return_value=(release, payload)), \
                mock.patch(
                    "minxi.core.btclient.launch_bitcomet",
                    side_effect=btclient.ClientError("比特彗星不可用：还没有填写比特彗星程序目录"),
                ):
            code = self.run_cli(["anime", "get", "x", "--yes", "--json", "--engine", "bitcomet"])
        self.assertEqual(code, cli.EXIT_FAILED)
        self.assertIn("交给比特彗星失败", self.text)
        self.assertFalse(self.json_payload()["ok"])


class TestAnimeAdd(CliCase):
    def test_local_torrent_preview(self) -> None:
        payload, _joined = build_torrent([b"P" * 30000], name="Local Show")
        torrent_file = self.root / "local.torrent"
        torrent_file.write_bytes(payload)
        code = self.run_cli(["anime", "add", str(torrent_file), "--save", str(self.save_dir)])
        self.assertEqual(code, cli.EXIT_OK, self.text)
        text = self.text
        self.assertIn("Local Show", text)
        self.assertIn("预演", text)
        self.assertFalse(self.save_dir.exists())

    def test_missing_file(self) -> None:
        code = self.run_cli(["anime", "add", str(self.root / "nope.torrent")])
        self.assertEqual(code, cli.EXIT_FAILED)
        self.assertIn("找不到种子文件", self.text)

    def test_magnet_needs_bitcomet(self) -> None:
        magnet = "magnet:?xt=urn:btih:" + "1" * 40
        code = self.run_cli(["anime", "add", magnet, "--save", str(self.save_dir)])
        self.assertEqual(code, cli.EXIT_FAILED)
        self.assertIn("内置下载器需要 .torrent 种子文件", self.text)
        self.assertIn("--engine bitcomet", self.text)

    def test_magnet_bitcomet_preview_then_launch(self) -> None:
        magnet = "magnet:?xt=urn:btih:" + "2" * 40
        code = self.run_cli(["anime", "add", magnet, "--engine", "bitcomet", "--save", str(self.save_dir)])
        self.assertEqual(code, cli.EXIT_OK, self.text)
        self.assertIn("预演", self.text)
        self.assertFalse(self.save_dir.exists())

        fake_exe = self.root / "BitComet.exe"
        fake_exe.write_bytes(b"MZ")
        with mock.patch("minxi.core.btclient.launch_bitcomet", return_value=fake_exe) as launch:
            code = self.run_cli(
                ["anime", "add", magnet, "--engine", "bitcomet", "--save", str(self.save_dir), "--yes", "--json"]
            )
        self.assertEqual(code, cli.EXIT_OK, self.text)
        self.assertEqual(launch.call_args.args[1], magnet)
        self.assertTrue(self.save_dir.is_dir())
        data = self.json_payload()
        self.assertTrue(data["ok"])
        self.assertEqual(data["target"], magnet)

    def test_local_torrent_bitcomet_launches_original_path(self) -> None:
        payload, _joined = build_torrent([b"R" * 15000], name="Comet Local")
        torrent_file = self.root / "comet.torrent"
        torrent_file.write_bytes(payload)
        fake_exe = self.root / "BitComet.exe"
        fake_exe.write_bytes(b"MZ")
        with mock.patch("minxi.core.btclient.launch_bitcomet", return_value=fake_exe) as launch:
            code = self.run_cli(
                ["anime", "add", str(torrent_file), "--engine", "bitcomet", "--save", str(self.save_dir), "--yes"]
            )
        self.assertEqual(code, cli.EXIT_OK, self.text)
        self.assertEqual(Path(launch.call_args.args[1]), torrent_file.resolve())
        self.assertIn("已交给比特彗星", self.text)

    def test_url_torrent_bitcomet_caches_and_launches(self) -> None:
        payload, _joined = build_torrent([b"S" * 16000], name="Comet URL")
        fake_exe = self.root / "BitComet.exe"
        fake_exe.write_bytes(b"MZ")
        with mock.patch("minxi.core.btsearch.subsearch._http_get", return_value=payload) as get, \
                mock.patch("minxi.core.btclient.launch_bitcomet", return_value=fake_exe) as launch:
            code = self.run_cli(
                [
                    "anime", "add", "https://example.com/x.torrent", "--engine", "bitcomet",
                    "--save", str(self.save_dir), "--yes",
                ]
            )
        self.assertEqual(code, cli.EXIT_OK, self.text)
        get.assert_called_once()
        target = Path(launch.call_args.args[1])
        self.assertEqual(target.parent.name, "torrents")
        self.assertEqual(target.read_bytes(), payload)
        self.assertIn("已交给比特彗星", self.text)

    def test_real_builtin_download_end_to_end(self) -> None:
        files_data = [os.urandom(40000), os.urandom(25000)]
        seeder = FakeSeeder(b"".join(files_data), piece_count=4)
        seeder.start()
        tracker = FakeTracker(("127.0.0.1", seeder.port))
        try:
            payload, _joined = build_torrent(
                files_data, name="Cli Show", announce=f"http://127.0.0.1:{tracker.port}/announce"
            )
            torrent_file = self.root / "cli.torrent"
            torrent_file.write_bytes(payload)
            code = self.run_cli(
                [
                    "anime", "add", str(torrent_file), "--save", str(self.save_dir),
                    "--title", "测试任务", "--yes", "--json", "--timeout", "20",
                ]
            )
            self.assertEqual(code, cli.EXIT_OK, self.text)
            data = self.json_payload()
            self.assertTrue(data["ok"], data)
            self.assertEqual(data["state"], bt.ST_COMPLETED)
            self.assertEqual(data["percent"], 100.0)
            self.assertEqual(data["name"], "Cli Show")
            folder = self.save_dir / "Cli Show"
            self.assertEqual((folder / "01.mkv").read_bytes(), files_data[0])
            self.assertEqual((folder / "02.mkv").read_bytes(), files_data[1])
            self.assertIn("任务    测试任务", self.text)
            self.assertIn("下载完成", self.text)
        finally:
            seeder.stop()
            tracker.close()


class TestCliRetry(CliCase):
    def setUp(self) -> None:
        super().setUp()
        self.payload, _joined = build_torrent(
            [b"T" * 33000], name="Retry Show", announce="http://127.0.0.1:1/announce"
        )
        self.torrent_file = self.root / "retry.torrent"
        self.torrent_file.write_bytes(self.payload)
        self.root_cfg.bt_max_retries = 2
        self.root_cfg.bt_retry_delay = 0
        self.root_cfg.save()

    def _engine(self, outcomes: list[str], calls: dict, error: str = "节点过少或资源已失效"):
        class Stub:
            def __init__(self, source, save_dir, **kwargs) -> None:
                calls["init"] += 1
                self.save_dir = Path(save_dir)
                self.outcome = outcomes[min(calls["init"] - 1, len(outcomes) - 1)]
                self.error = error

            def run(self) -> bt.BtStats:
                calls["runs"] += 1
                if self.outcome == bt.ST_FAILED:
                    return bt.BtStats(
                        state=bt.ST_FAILED,
                        name="Retry Show",
                        total=33000,
                        error=self.error,
                        message=self.error,
                        save_dir=str(self.save_dir),
                        output_dir=str(self.save_dir / "Retry Show"),
                    )
                return bt.BtStats(
                    state=bt.ST_COMPLETED,
                    name="Retry Show",
                    total=33000,
                    downloaded=33000,
                    save_dir=str(self.save_dir),
                    output_dir=str(self.save_dir / "Retry Show"),
                )

        return Stub

    def _add(self, extra: list[str] | None = None) -> int:
        argv = ["anime", "add", str(self.torrent_file), "--save", str(self.save_dir), "--yes", "--json"]
        return self.run_cli(argv + (extra or []))

    def test_retry_then_success(self) -> None:
        calls = {"init": 0, "runs": 0}
        with mock.patch(
            "minxi.cli.main.bt.BtDownloader",
            self._engine([bt.ST_FAILED, bt.ST_COMPLETED], calls),
        ):
            code = self._add()
        self.assertEqual(code, cli.EXIT_OK, self.text)
        self.assertEqual(calls["runs"], 2)
        data = self.json_payload()
        self.assertTrue(data["ok"])
        self.assertEqual(data["state"], bt.ST_COMPLETED)
        self.assertEqual(data["retries"], 1)
        text = self.text
        self.assertIn("自动重试（第 1/2 次）", text)
        self.assertIn("下载完成", text)
        self.assertNotIn("【提醒】", text)

    def test_retries_exhausted_reminds_user(self) -> None:
        calls = {"init": 0, "runs": 0}
        with mock.patch(
            "minxi.cli.main.bt.BtDownloader",
            self._engine([bt.ST_FAILED], calls),
        ):
            code = self._add()
        self.assertEqual(code, cli.EXIT_FAILED)
        self.assertEqual(calls["runs"], 3)  # 1 次原始 + 2 次重试
        data = self.json_payload()
        self.assertFalse(data["ok"])
        self.assertEqual(data["retries"], 2)
        self.assertIn("节点过少", data["error"])
        text = self.text
        self.assertIn("第 1/2 次", text)
        self.assertIn("第 2/2 次", text)
        self.assertIn("已自动重试 2 次", text)
        self.assertIn("【提醒】下载没有完成：Retry Show", text)

    def test_retry_disabled_and_reminder_off(self) -> None:
        self.root_cfg.bt_max_retries = 0
        self.root_cfg.bt_notify = False
        self.root_cfg.save()
        calls = {"init": 0, "runs": 0}
        with mock.patch(
            "minxi.cli.main.bt.BtDownloader",
            self._engine([bt.ST_FAILED], calls),
        ):
            code = self._add()
        self.assertEqual(code, cli.EXIT_FAILED)
        self.assertEqual(calls["runs"], 1)
        self.assertNotIn("【提醒】", self.text)
        self.assertNotIn("自动重试（", self.text)
        self.assertEqual(self.json_payload()["retries"], 0)

    def test_permanent_failure_not_retried(self) -> None:
        calls = {"init": 0, "runs": 0}
        with mock.patch(
            "minxi.cli.main.bt.BtDownloader",
            self._engine([bt.ST_FAILED], calls, error="种子包含不安全的路径：../escape.mkv"),
        ):
            code = self._add()
        self.assertEqual(code, cli.EXIT_FAILED)
        self.assertEqual(calls["runs"], 1)
        self.assertNotIn("自动重试（", self.text)
        self.assertIn("【提醒】", self.text)


if __name__ == "__main__":
    unittest.main()
