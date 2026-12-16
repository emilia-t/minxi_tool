"""下载任务管理器的测试：去重、落盘、重启恢复、续传、外部客户端记录。

用假的 ``BtDownloader`` 代替真实下载线程，消息传递与持久化逻辑在毫秒级验证；
真实下载性能由 ``tests/test_bt.py`` 在本机回环上覆盖。
"""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from minxi.core import bt, btclient, btmanager, torrent
from tests.test_bt import build_torrent


class StubDownloader:
    """假下载器：只有状态机，不联网。"""

    instances: list["StubDownloader"] = []

    def __init__(self, source, save_dir, *, port=6881, max_peers=50, state_dir=None, **kwargs) -> None:
        self.detail = source
        self.save_dir = Path(save_dir)
        self.port = port
        self.max_peers = max_peers
        self.state_dir = state_dir
        self.state = bt.ST_QUEUED
        self.started = False
        self.paused = False
        self.cancelled = False
        self.downloaded = 0
        self.total = source.total_size
        self.name = source.name
        self.output_dir = str(bt.target_dir(source, save_dir))
        self.message = ""
        self.error = ""
        self._alive = False
        StubDownloader.instances.append(self)

    def start(self) -> None:
        self.started = True
        self._alive = True
        self.state = bt.ST_DOWNLOADING
        self.message = "下载中"

    def pause(self) -> None:
        self.paused = True
        self._alive = False
        self.state = bt.ST_PAUSED
        self.message = "已暂停"

    def cancel(self) -> None:
        self.cancelled = True
        self._alive = False
        self.state = bt.ST_CANCELLED
        self.message = "已取消"

    def wait(self, timeout=None):
        return self.snapshot()

    @property
    def is_alive(self) -> bool:
        return self._alive

    def finish(self) -> None:
        self.downloaded = self.total
        self.state = bt.ST_COMPLETED
        self._alive = False
        self.message = "下载完成"

    def fail(self, message: str = "节点过少或资源已失效") -> None:
        self.state = bt.ST_FAILED
        self.error = message
        self.message = message
        self._alive = False

    def snapshot(self) -> bt.BtStats:
        return bt.BtStats(
            state=self.state,
            name=self.name,
            info_hash=self.detail.info_hash_hex,
            total=self.total,
            downloaded=self.downloaded,
            speed=2048.0 if self.state == bt.ST_DOWNLOADING else 0.0,
            peers=3 if self._alive else 0,
            message=self.message,
            error=self.error,
            save_dir=str(self.save_dir),
            output_dir=self.output_dir,
        )


class ManagerCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.base = self.root / "bt"
        self.save_dir = self.root / "downloads"
        self.save_dir.mkdir()
        self.payload, self.joined = build_torrent(
            [b"A" * 40000, b"B" * 25000], announce="http://127.0.0.1:1/announce"
        )
        StubDownloader.instances = []
        self._patch = mock.patch("minxi.core.bt.BtDownloader", StubDownloader)
        self._patch.start()
        self._managers: list[btmanager.DownloadManager] = []

    def tearDown(self) -> None:
        for manager in self._managers:
            try:
                manager.shutdown(wait=0.2)
            except Exception:
                pass
        self._patch.stop()
        self._tmp.cleanup()

    def manager(self, **kwargs) -> btmanager.DownloadManager:
        mgr = btmanager.DownloadManager(self.base, **kwargs)
        self._managers.append(mgr)
        return mgr

    def add(self, mgr: btmanager.DownloadManager, **kwargs) -> btmanager.TaskRecord:
        title = kwargs.pop("title", "第01话")
        return mgr.add_builtin(
            self.payload, title=title, source="dmhy", page="https://example.com/1",
            save_dir=self.save_dir, **kwargs,
        )


class TestBuiltinTasks(ManagerCase):
    def test_add_starts_runner_and_caches_torrent(self) -> None:
        mgr = self.manager(port=7001, max_peers=17)
        self.assertEqual(mgr.configure(port=99999, max_peers=0), None)
        mgr.configure(port=7002, max_peers=12)
        self.assertEqual((mgr.port, mgr.max_peers), (7002, 12))

        record = self.add(mgr)
        self.assertEqual(record.engine, btclient.ENGINE_BUILTIN)
        self.assertEqual(record.title, "第01话")
        self.assertEqual(record.state, bt.ST_QUEUED)
        self.assertEqual(record.total, 65000)
        self.assertEqual(record.output_dir, str(self.save_dir / "Test Show"))
        self.assertEqual(mgr.active_count(), 1)

        runner = StubDownloader.instances[-1]
        self.assertTrue(runner.started)
        self.assertEqual(runner.port, 7002)
        self.assertEqual(runner.max_peers, 12)
        self.assertEqual(runner.state_dir, mgr.state_dir)

        detail = torrent.parse_detail(self.payload)
        cached = self.base / "torrents" / f"{detail.info_hash_hex.lower()}.torrent"
        self.assertTrue(cached.is_file())
        self.assertEqual(record.torrent_file, str(cached))
        self.assertTrue(self.base.joinpath("tasks.json").is_file())

        # 快照同步：进行中 → 速度 / 进度可见
        runner.downloaded = 13000
        records = mgr.refresh()
        self.assertEqual(records[0].state, bt.ST_DOWNLOADING)
        self.assertEqual(records[0].downloaded, 13000)
        self.assertAlmostEqual(records[0].percent, 20.0)
        self.assertEqual(records[0].speed, 2048.0)
        self.assertEqual(records[0].peers, 3)
        self.assertIn("20.0%", records[0].progress_text)

        runner.finish()
        records = mgr.refresh()
        self.assertEqual(records[0].state, bt.ST_COMPLETED)
        self.assertEqual(records[0].progress_text, "100.0%（63.5 KB）")
        self.assertEqual(mgr.active_count(), 0)
        saved = json.loads((self.base / "tasks.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["tasks"][0]["state"], bt.ST_COMPLETED)

    def test_same_info_hash_is_deduplicated(self) -> None:
        mgr = self.manager()
        first = self.add(mgr)
        second = self.add(mgr, title="重复")
        self.assertEqual(first.id, second.id)
        self.assertEqual(len(mgr.list_tasks()), 1)
        self.assertEqual(len(StubDownloader.instances), 1)
        # 不同种子照常新增
        other, _ = build_torrent([b"C" * 20000], name="Other Show")
        third = mgr.add_builtin(other, save_dir=self.save_dir)
        self.assertNotEqual(third.id, first.id)
        self.assertEqual(len(mgr.list_tasks()), 2)

    def test_pause_cancel_and_remove(self) -> None:
        mgr = self.manager()
        record = self.add(mgr)
        runner = StubDownloader.instances[-1]

        self.assertTrue(mgr.pause(record.id))
        self.assertTrue(runner.paused)
        mgr.refresh()
        self.assertEqual(mgr.get(record.id).state, bt.ST_PAUSED)
        self.assertFalse(mgr.pause("no-such-id"))
        # 暂停后 runner 已收尾退出，不再接受取消
        self.assertFalse(mgr.cancel(record.id))

        # 另起一个任务：取消 → 移除
        other_base = self.root / "bt2"
        mgr2 = btmanager.DownloadManager(other_base)
        self._managers.append(mgr2)
        second = self.add(mgr2)
        runner2 = StubDownloader.instances[-1]
        self.assertTrue(mgr2.cancel(second.id))
        self.assertTrue(runner2.cancelled)
        mgr2.refresh()
        self.assertEqual(mgr2.get(second.id).state, bt.ST_CANCELLED)

        self.assertTrue(mgr2.remove(second.id))
        self.assertIsNone(mgr2.get(second.id))
        self.assertFalse(mgr2.remove(second.id))
        saved = json.loads((other_base / "tasks.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["tasks"], [])
        # 移除任务不删下载目录
        self.assertTrue(self.save_dir.exists())

    def test_resume_only_builtin_resumable(self) -> None:
        mgr = self.manager()
        record = self.add(mgr)
        self.assertFalse(mgr.resume(record.id))  # 还在跑，不能重复启动
        mgr.pause(record.id)
        mgr.refresh()
        self.assertEqual(mgr.active_count(), 0)
        self.assertEqual(mgr.get(record.id).state, bt.ST_PAUSED)

        self.assertTrue(mgr.resume(record.id))
        self.assertEqual(mgr.get(record.id).state, bt.ST_QUEUED)
        self.assertEqual(len(StubDownloader.instances), 2)
        self.assertTrue(StubDownloader.instances[-1].started)

    def test_resume_missing_torrent_marks_failed(self) -> None:
        mgr = self.manager()
        record = self.add(mgr)
        runner = StubDownloader.instances[-1]
        runner.pause()
        runner._alive = False
        mgr.refresh()
        Path(record.torrent_file).unlink()
        self.assertFalse(mgr.resume(record.id))
        failed = mgr.get(record.id)
        self.assertEqual(failed.state, bt.ST_FAILED)
        self.assertIn("种子缓存文件不存在", failed.error)


class TestPersistence(ManagerCase):
    def test_restart_marks_active_as_paused_and_can_resume(self) -> None:
        mgr = self.manager()
        record = self.add(mgr)
        runner = StubDownloader.instances[-1]
        runner.downloaded = 20000
        mgr.refresh()
        # 不调用 shutdown，模拟进程直接退出：内存里的状态是「下载中」
        self.assertEqual(mgr.get(record.id).state, bt.ST_DOWNLOADING)
        # 但 refresh 已落盘的记录可能是下载中——新实例加载时统一改成已暂停
        restarted = self.manager()
        loaded = restarted.get(record.id)
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.state, bt.ST_PAUSED)
        self.assertEqual(loaded.speed, 0.0)
        self.assertEqual(loaded.peers, 0)
        self.assertIn("继续", loaded.message)
        self.assertEqual(loaded.title, "第01话")

        self.assertTrue(restarted.resume(record.id))
        self.assertEqual(len(StubDownloader.instances), 2)
        self.assertEqual(restarted.get(record.id).state, bt.ST_QUEUED)

    def test_shutdown_pauses_all_and_saves(self) -> None:
        mgr = self.manager()
        record = self.add(mgr)
        runner = StubDownloader.instances[-1]
        mgr.shutdown(wait=0.5)
        self.assertTrue(runner.paused)
        saved = json.loads((self.base / "tasks.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["tasks"][0]["state"], bt.ST_PAUSED)

    def test_completed_task_stays_completed_after_restart(self) -> None:
        mgr = self.manager()
        record = self.add(mgr)
        StubDownloader.instances[-1].finish()
        mgr.refresh()
        restarted = self.manager()
        self.assertEqual(restarted.get(record.id).state, bt.ST_COMPLETED)

    def test_bad_tasks_json_is_ignored(self) -> None:
        self.base.mkdir(parents=True, exist_ok=True)
        (self.base / "tasks.json").write_text("{not json", encoding="utf-8")
        mgr = self.manager()
        self.assertEqual(mgr.list_tasks(), [])
        (self.base / "tasks.json").write_text(
            json.dumps({"tasks": [{"title": "无 id"}, "garbage", {"id": "k1", "title": "ok", "state": "bogus"}]}),
            encoding="utf-8",
        )
        mgr2 = self.manager()
        records = mgr2.list_tasks()
        self.assertEqual([item.id for item in records], ["k1"])
        self.assertEqual(records[0].state, "bogus")


class TestAutoRetry(ManagerCase):
    def test_failure_schedules_retry_then_succeeds(self) -> None:
        mgr = self.manager(max_retries=2, retry_delay=0)
        self.add(mgr)
        StubDownloader.instances[-1].fail("节点过少")
        records = mgr.refresh()
        waiting = records[0]
        self.assertEqual(waiting.state, bt.ST_RETRYING)
        self.assertEqual(waiting.retries, 1)
        self.assertIn("第 1/2 次", waiting.message)
        self.assertIn("节点过少", waiting.message)
        self.assertEqual(mgr.active_count(), 1)

        # 间隔为 0：下一次刷新立即启动第 1 次重试
        records = mgr.refresh()
        self.assertEqual(len(StubDownloader.instances), 2)
        self.assertTrue(StubDownloader.instances[-1].started)
        self.assertEqual(records[0].state, bt.ST_DOWNLOADING)
        self.assertEqual(records[0].retries, 1)

        StubDownloader.instances[-1].finish()
        records = mgr.refresh()
        self.assertEqual(records[0].state, bt.ST_COMPLETED)
        self.assertEqual(mgr.active_count(), 0)

    def test_retry_waits_for_delay(self) -> None:
        mgr = self.manager(max_retries=2, retry_delay=100)
        record = self.add(mgr)
        StubDownloader.instances[-1].fail("超时")
        records = mgr.refresh()
        self.assertEqual(records[0].state, bt.ST_RETRYING)
        self.assertGreater(records[0].retry_at, time.time() + 50)

        # 还没到点：再刷新也不会新建下载器
        records = mgr.refresh()
        self.assertEqual(len(StubDownloader.instances), 1)
        self.assertEqual(records[0].state, bt.ST_RETRYING)
        self.assertEqual(mgr.active_count(), 1)

        # 把时间拨到点：自动开始
        with mgr._lock:
            mgr._records[record.id].retry_at = time.time() - 1
        records = mgr.refresh()
        self.assertEqual(len(StubDownloader.instances), 2)
        self.assertEqual(records[0].state, bt.ST_DOWNLOADING)

    def test_exhausted_retries_end_as_failed(self) -> None:
        mgr = self.manager(max_retries=2, retry_delay=0)
        self.add(mgr)
        StubDownloader.instances[-1].fail("节点过少")
        records = mgr.refresh()
        self.assertEqual(records[0].state, bt.ST_RETRYING)

        records = mgr.refresh()  # 启动第 1 次重试
        self.assertEqual(len(StubDownloader.instances), 2)
        StubDownloader.instances[-1].fail("还是节点过少")
        records = mgr.refresh()
        self.assertEqual(records[0].state, bt.ST_RETRYING)
        self.assertEqual(records[0].retries, 2)
        self.assertIn("第 2/2 次", records[0].message)

        records = mgr.refresh()  # 启动第 2 次重试
        self.assertEqual(len(StubDownloader.instances), 3)
        StubDownloader.instances[-1].fail("依然失败")
        records = mgr.refresh()  # 次数用尽 → 最终失败
        final = records[0]
        self.assertEqual(final.state, bt.ST_FAILED)
        self.assertEqual(final.retries, 2)
        self.assertEqual(final.retry_at, 0.0)
        self.assertIn("已自动重试 2 次仍失败", final.message)
        self.assertIn("依然失败", final.message)
        self.assertEqual(mgr.active_count(), 0)
        self.assertEqual(len(StubDownloader.instances), 3)

    def test_permanent_failure_not_retried(self) -> None:
        mgr = self.manager(max_retries=3, retry_delay=0)
        self.add(mgr)
        StubDownloader.instances[-1].fail("种子包含不安全的路径：../escape.mkv")
        records = mgr.refresh()
        final = records[0]
        self.assertEqual(final.state, bt.ST_FAILED)
        self.assertEqual(final.retries, 0)
        self.assertIn("不安全", final.error)
        self.assertEqual(len(StubDownloader.instances), 1)
        self.assertEqual(mgr.active_count(), 0)

    def test_retry_disabled(self) -> None:
        mgr = self.manager(max_retries=0, retry_delay=0)
        self.add(mgr)
        StubDownloader.instances[-1].fail("节点过少")
        records = mgr.refresh()
        self.assertEqual(records[0].state, bt.ST_FAILED)
        self.assertEqual(records[0].retries, 0)
        self.assertEqual(len(StubDownloader.instances), 1)

    def test_manual_resume_resets_retries_after_final_failure(self) -> None:
        mgr = self.manager(max_retries=1, retry_delay=0)
        record = self.add(mgr)
        StubDownloader.instances[-1].fail("节点过少")
        mgr.refresh()  # 排第 1 次重试
        mgr.refresh()  # 启动第 1 次重试
        self.assertEqual(len(StubDownloader.instances), 2)
        StubDownloader.instances[-1].fail("节点过少")
        records = mgr.refresh()
        self.assertEqual(records[0].state, bt.ST_FAILED)
        self.assertEqual(records[0].retries, 1)

        self.assertTrue(mgr.resume(record.id))
        resumed = mgr.get(record.id)
        self.assertEqual(resumed.state, bt.ST_QUEUED)
        self.assertEqual(resumed.retries, 0)
        self.assertEqual(len(StubDownloader.instances), 3)

    def test_pause_and_cancel_while_waiting_retry(self) -> None:
        mgr = self.manager(max_retries=2, retry_delay=100)
        record = self.add(mgr)
        StubDownloader.instances[-1].fail("超时")
        mgr.refresh()
        self.assertEqual(mgr.get(record.id).state, bt.ST_RETRYING)

        self.assertTrue(mgr.pause(record.id))
        paused = mgr.get(record.id)
        self.assertEqual(paused.state, bt.ST_PAUSED)
        self.assertEqual(paused.retry_at, 0.0)
        self.assertEqual(mgr.active_count(), 0)
        self.assertEqual(mgr.refresh()[0].state, bt.ST_PAUSED)
        self.assertEqual(len(StubDownloader.instances), 1)

        other, _ = build_torrent([b"D" * 10000], name="Other Show")
        second = mgr.add_builtin(other, save_dir=self.save_dir)
        StubDownloader.instances[-1].fail("也超时")
        mgr.refresh()
        self.assertEqual(mgr.get(second.id).state, bt.ST_RETRYING)
        self.assertTrue(mgr.cancel(second.id))
        self.assertEqual(mgr.get(second.id).state, bt.ST_CANCELLED)
        self.assertEqual(mgr.active_count(), 0)
        self.assertEqual(len(StubDownloader.instances), 2)

    def test_restart_converts_waiting_retry_to_paused(self) -> None:
        mgr = self.manager(max_retries=2, retry_delay=100)
        record = self.add(mgr)
        StubDownloader.instances[-1].fail("超时")
        mgr.refresh()
        self.assertEqual(mgr.get(record.id).state, bt.ST_RETRYING)

        restarted = self.manager(max_retries=2, retry_delay=100)
        loaded = restarted.get(record.id)
        self.assertEqual(loaded.state, bt.ST_PAUSED)
        self.assertEqual(loaded.retry_at, 0.0)
        self.assertIn("继续", loaded.message)
        self.assertEqual(restarted.active_count(), 0)
        self.assertEqual(len(StubDownloader.instances), 1)

    def test_shutdown_clears_waiting_retry(self) -> None:
        mgr = self.manager(max_retries=2, retry_delay=100)
        record = self.add(mgr)
        StubDownloader.instances[-1].fail("超时")
        mgr.refresh()
        mgr.shutdown(wait=0.2)
        after = mgr.get(record.id)
        self.assertEqual(after.state, bt.ST_PAUSED)
        self.assertEqual(after.retry_at, 0.0)
        self.assertEqual(mgr.active_count(), 0)

    def test_configure_updates_retry_settings(self) -> None:
        mgr = self.manager()
        mgr.configure(max_retries=5, retry_delay=1.5)
        self.assertEqual((mgr.max_retries, mgr.retry_delay), (5, 1.5))
        mgr.configure(max_retries=-3, retry_delay=-2)
        self.assertEqual((mgr.max_retries, mgr.retry_delay), (0, 0.0))


class TestExternalTasks(ManagerCase):
    def test_add_external_records_bitcomet_task(self) -> None:
        mgr = self.manager()
        fake_exe = self.root / "BitComet.exe"
        fake_exe.write_bytes(b"MZ")
        torrent_file = self.root / "show.torrent"
        torrent_file.write_bytes(self.payload)
        with mock.patch("minxi.core.btclient.launch_bitcomet", return_value=fake_exe) as launch:
            record = mgr.add_external(
                torrent_file, bitcomet_dir=str(self.root), title="", source="mikan",
                page="https://example.com/p", save_dir=self.save_dir,
            )
        launch.assert_called_once()
        self.assertEqual(launch.call_args.args[1], str(torrent_file))
        self.assertEqual(record.engine, btclient.ENGINE_BITCOMET)
        self.assertEqual(record.state, bt.ST_EXTERNAL)
        self.assertEqual(record.title, "show")
        self.assertEqual(record.progress_text, "由比特彗星下载")
        self.assertIn("BitComet.exe", record.message)
        self.assertEqual(mgr.active_count(), 0)
        self.assertFalse(mgr.resume(record.id))

    def test_add_external_with_magnet(self) -> None:
        mgr = self.manager()
        fake_exe = self.root / "BitComet.exe"
        fake_exe.write_bytes(b"MZ")
        magnet = "magnet:?xt=urn:btih:" + "d" * 40
        with mock.patch("minxi.core.btclient.launch_bitcomet", return_value=fake_exe):
            record = mgr.add_external(magnet, bitcomet_dir=str(self.root), save_dir=self.save_dir)
        self.assertEqual(record.title, "磁力任务")
        self.assertEqual(record.magnet, magnet)

    def test_add_external_failure_raises_and_keeps_no_record(self) -> None:
        mgr = self.manager()
        with mock.patch(
            "minxi.core.btclient.launch_bitcomet",
            side_effect=btclient.ClientError("比特彗星不可用"),
        ):
            with self.assertRaises(btclient.ClientError):
                mgr.add_external("magnet:?xt=urn:btih:" + "e" * 40, bitcomet_dir="")
        self.assertEqual(mgr.list_tasks(), [])


if __name__ == "__main__":
    unittest.main()
