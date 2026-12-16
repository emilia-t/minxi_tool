"""动漫下载任务表：管理内置 BT 任务的生命周期，并把任务清单落盘。

界面里的「下载任务」表读的就是这里。设计要点：

  * **按 info_hash 去重**：同一颗种子重复点下载只返回已有任务，不会开两条；
  * **记录落盘**：``%APPDATA%\\minxi\\bt\\tasks.json`` 记住任务清单与状态，
    重启后还能看到历史任务；上次退出时没下完的标成「已暂停」，点继续即可续传
    （实际进度以分片校验结果为准，不信任旧记录）；
  * **自动重试**：内置任务失败（且不是路径越界这类永久错误）会自动重新开始，最多
    ``max_retries`` 次，第 n 次等待 ``retry_delay × n`` 秒；等待期间状态为「等待重试」，
    重试用完才真正标成「失败」交给界面提醒。手动点「继续」会重置重试次数；
  * **种子缓存**：取回的 ``.torrent`` 存到 ``bt/torrents/<hash>.torrent``，
    续传和重试不再访问站点；
  * **外部客户端任务**（比特彗星）只记录「已交给比特彗星」，不轮询它的进度——
    那由 BitComet 自己显示；
  * 所有公开方法线程安全：GUI 会从后台线程添加任务，同时主线程定时刷新。
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from dataclasses import dataclass, fields, replace
from pathlib import Path

from . import bt, btclient, config as config_mod
from .torrent import TorrentDetail, TorrentError, parse_detail, read_detail


@dataclass
class TaskRecord:
    id: str
    title: str = ""
    engine: str = btclient.ENGINE_BUILTIN
    state: str = bt.ST_QUEUED
    save_dir: str = ""
    output_dir: str = ""
    name: str = ""
    info_hash: str = ""
    total: int = 0
    downloaded: int = 0
    speed: float = 0.0
    peers: int = 0
    # 自动重试：已经重试过几次；下一次自动重试的时间戳（time.time()，0 表示没在等）
    retries: int = 0
    retry_at: float = 0.0
    message: str = ""
    error: str = ""
    torrent_file: str = ""
    page: str = ""
    source: str = ""
    magnet: str = ""
    added_at: float = 0.0

    @property
    def percent(self) -> float:
        if self.total <= 0:
            return 0.0
        return min(100.0, self.downloaded * 100.0 / self.total)

    @property
    def state_label(self) -> str:
        return bt.STATE_LABELS.get(self.state, self.state)

    @property
    def progress_text(self) -> str:
        if self.engine == btclient.ENGINE_BITCOMET:
            return "由比特彗星下载"
        if self.state == bt.ST_COMPLETED:
            return f"100.0%（{bt.format_size(self.total)}）"
        if self.total <= 0:
            return "—"
        return (
            f"{self.percent:.1f}%（{bt.format_size(self.downloaded)} / "
            f"{bt.format_size(self.total)}）"
        )


_TASK_FIELDS = {item.name for item in fields(TaskRecord)}


class DownloadManager:
    """下载任务管理器。GUI 持有一个实例；CLI 直接使用 ``bt.BtDownloader``。"""

    def __init__(
        self,
        base_dir: str | Path | None = None,
        *,
        port: int = 6881,
        max_peers: int = 50,
        max_retries: int = 2,
        retry_delay: float = 5.0,
    ) -> None:
        self.base = (
            Path(base_dir).expanduser() if base_dir is not None else config_mod.app_dir() / "bt"
        )
        self.tasks_path = self.base / "tasks.json"
        self.torrent_dir = self.base / "torrents"
        self.state_dir = self.base / "state"
        self.port = int(port)
        self.max_peers = max(1, int(max_peers))
        self.max_retries = max(0, int(max_retries))
        self.retry_delay = max(0.0, float(retry_delay))
        self._lock = threading.RLock()
        self._records: dict[str, TaskRecord] = {}
        self._runners: dict[str, bt.BtDownloader] = {}
        self._load()

    # ---------------------------------------------------------------- 配置

    def configure(
        self,
        *,
        port: int | None = None,
        max_peers: int | None = None,
        max_retries: int | None = None,
        retry_delay: float | None = None,
    ) -> None:
        """更新之后新建任务 / 失败重试使用的参数（已在跑的任务不受影响）。"""
        if port is not None:
            self.port = max(1, min(65535, int(port)))
        if max_peers is not None:
            self.max_peers = max(1, int(max_peers))
        if max_retries is not None:
            self.max_retries = max(0, int(max_retries))
        if retry_delay is not None:
            self.retry_delay = max(0.0, float(retry_delay))

    # ---------------------------------------------------------------- 持久化

    def _load(self) -> None:
        try:
            raw = json.loads(self.tasks_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        items = raw.get("tasks") if isinstance(raw, dict) else raw
        if not isinstance(items, list):
            return
        for entry in items:
            if not isinstance(entry, dict):
                continue
            cleaned = {key: value for key, value in entry.items() if key in _TASK_FIELDS}
            if not cleaned.get("id"):
                continue
            cleaned["id"] = str(cleaned["id"])
            try:
                record = TaskRecord(**cleaned)
            except TypeError:
                continue
            if record.state in bt.ACTIVE_STATES or record.state == bt.ST_RETRYING:
                # 上次退出时还在跑 / 还在等重试：线程已经没了，标成已暂停，等用户点继续
                record.state = bt.ST_PAUSED
                record.speed = 0.0
                record.peers = 0
                record.retry_at = 0.0
                record.message = "上次退出时未完成，点「继续」续传"
            elif record.retry_at:
                record.retry_at = 0.0
            self._records[record.id] = record

    def _save(self) -> None:
        try:
            self.base.mkdir(parents=True, exist_ok=True)
            payload = {"version": 1, "tasks": [vars(item) for item in self._records.values()]}
            temp = self.tasks_path.with_suffix(".tmp")
            temp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
            temp.replace(self.tasks_path)
        except OSError:
            pass

    # ---------------------------------------------------------------- 查询

    def list_tasks(self) -> list[TaskRecord]:
        with self._lock:
            return [replace(item) for item in self._records.values()]

    def get(self, task_id: str) -> TaskRecord | None:
        with self._lock:
            record = self._records.get(task_id)
            return replace(record) if record is not None else None

    def active_count(self) -> int:
        """还在跑的任务数 + 正在等待自动重试的任务数（界面据此决定要不要继续轮询）。"""
        with self._lock:
            waiting = sum(1 for item in self._records.values() if item.state == bt.ST_RETRYING)
            return len(self._runners) + waiting

    # ---------------------------------------------------------------- 新增任务

    def store_torrent(self, data: bytes) -> tuple[TorrentDetail, Path]:
        """解析并缓存 .torrent，返回 (种子详情, 缓存路径)。"""
        detail = parse_detail(data)
        try:
            self.torrent_dir.mkdir(parents=True, exist_ok=True)
            target = self.torrent_dir / f"{detail.info_hash_hex.lower()}.torrent"
            if not target.exists() or target.stat().st_size != len(data):
                temp = target.with_suffix(".tmp")
                temp.write_bytes(data)
                temp.replace(target)
        except OSError as exc:
            raise TorrentError(f"缓存种子文件失败：{exc}") from exc
        return detail, target

    def add_builtin(
        self,
        torrent_bytes: bytes,
        *,
        title: str = "",
        source: str = "",
        page: str = "",
        save_dir: str | Path = "",
        magnet: str = "",
    ) -> TaskRecord:
        """新增一条内置下载任务。同 info_hash 已有任务时直接返回那一条。"""
        detail, torrent_path = self.store_torrent(torrent_bytes)
        save_path = btclient.resolve_save_dir(str(save_dir))
        with self._lock:
            for existing in self._records.values():
                if existing.engine == btclient.ENGINE_BUILTIN and existing.info_hash == detail.info_hash_hex:
                    return replace(existing)
            record = TaskRecord(
                id=uuid.uuid4().hex[:12],
                title=title or detail.name,
                engine=btclient.ENGINE_BUILTIN,
                state=bt.ST_QUEUED,
                save_dir=str(save_path),
                output_dir=str(bt.target_dir(detail, save_path)),
                name=detail.name,
                info_hash=detail.info_hash_hex,
                total=detail.total_size,
                torrent_file=str(torrent_path),
                page=page,
                source=source,
                magnet=magnet,
                added_at=time.time(),
                message="准备开始",
            )
            self._records[record.id] = record
            self._start_runner(record, detail)
            self._save()
            return replace(record)

    def add_external(
        self,
        target: str | Path,
        *,
        bitcomet_dir: str,
        title: str = "",
        source: str = "",
        page: str = "",
        save_dir: str | Path = "",
    ) -> TaskRecord:
        """把种子文件或磁力链接交给比特彗星，并记一条任务记录。"""
        save_path = btclient.resolve_save_dir(str(save_dir))
        target_text = str(target)
        exe = btclient.launch_bitcomet(bitcomet_dir, target_text)
        is_magnet = target_text.lower().startswith("magnet:")
        if title:
            shown_title = title
        elif is_magnet:
            shown_title = "磁力任务"
        elif target_text.lower().startswith(("http://", "https://")):
            shown_title = "种子链接"
        else:
            shown_title = Path(target_text).stem or "磁力任务"
        with self._lock:
            record = TaskRecord(
                id=uuid.uuid4().hex[:12],
                title=shown_title,
                engine=btclient.ENGINE_BITCOMET,
                state=bt.ST_EXTERNAL,
                save_dir=str(save_path),
                output_dir=str(save_path),
                magnet=target_text if is_magnet else "",
                page=page,
                source=source,
                added_at=time.time(),
                message=f"已交给比特彗星：{exe.name}",
            )
            self._records[record.id] = record
            self._save()
            return replace(record)

    def _start_runner(self, record: TaskRecord, detail: TorrentDetail | None = None) -> bool:
        try:
            if detail is None:
                detail = read_detail(record.torrent_file)
            runner = bt.BtDownloader(
                detail,
                record.save_dir,
                port=self.port,
                max_peers=self.max_peers,
                state_dir=self.state_dir,
            )
        except (TorrentError, OSError, bt.BtError) as exc:
            record.state = bt.ST_FAILED
            record.error = str(exc)
            record.message = f"无法开始：{exc}"
            return False
        record.info_hash = record.info_hash or detail.info_hash_hex
        record.name = record.name or detail.name
        record.total = record.total or detail.total_size
        record.output_dir = str(bt.target_dir(detail, record.save_dir))
        record.state = bt.ST_QUEUED
        record.error = ""
        record.speed = 0.0
        record.message = "等待开始"
        self._runners[record.id] = runner
        runner.start()
        return True

    # ---------------------------------------------------------------- 控制

    def pause(self, task_id: str) -> bool:
        with self._lock:
            runner = self._runners.get(task_id)
            if runner is None:
                # 正在等待自动重试：暂停 = 取消等待，之后可手动点「继续」
                record = self._records.get(task_id)
                if record is None or record.state != bt.ST_RETRYING:
                    return False
                record.state = bt.ST_PAUSED
                record.retry_at = 0.0
                record.message = "已暂停（自动重试已取消，点「继续」立即重试）"
                self._save()
                return True
        runner.pause()
        return True

    def cancel(self, task_id: str) -> bool:
        with self._lock:
            runner = self._runners.get(task_id)
            if runner is None:
                record = self._records.get(task_id)
                if record is None or record.state != bt.ST_RETRYING:
                    return False
                record.state = bt.ST_CANCELLED
                record.retry_at = 0.0
                record.message = "已取消"
                self._save()
                return True
        runner.cancel()
        return True

    def resume(self, task_id: str) -> bool:
        """手动继续 / 重试。非「等待重试」状态会重置自动重试次数，重新给一份额度。"""
        with self._lock:
            record = self._records.get(task_id)
            if record is None or task_id in self._runners:
                return False
            if record.engine != btclient.ENGINE_BUILTIN:
                return False
            if record.state not in bt.RESUMABLE_STATES:
                return False
            if not record.torrent_file or not Path(record.torrent_file).is_file():
                record.state = bt.ST_FAILED
                record.retry_at = 0.0
                record.error = "种子缓存文件不存在，无法续传；请重新添加任务"
                self._save()
                return False
            if record.state != bt.ST_RETRYING:
                record.retries = 0
            record.retry_at = 0.0
            started = self._start_runner(record)
            self._save()
            return started

    def remove(self, task_id: str) -> bool:
        """移除任务记录（不删已下载的文件）；还在跑的会先取消。"""
        with self._lock:
            record = self._records.pop(task_id, None)
            runner = self._runners.pop(task_id, None)
            if record is None:
                return False
            self._save()
        if runner is not None:
            runner.cancel()
        return True

    def refresh(self) -> list[TaskRecord]:
        """把后台下载器的快照同步进任务表，处理到点的自动重试，返回最新任务列表。"""
        self._start_due_retries()
        with self._lock:
            pairs = list(self._runners.items())
        dirty = False
        for task_id, runner in pairs:
            snap = runner.snapshot()
            with self._lock:
                record = self._records.get(task_id)
                if record is None:
                    continue
                changed = (
                    record.state != snap.state
                    or record.message != snap.message
                    or record.error != snap.error
                )
                record.state = snap.state
                record.downloaded = snap.downloaded
                record.total = snap.total or record.total
                record.speed = snap.speed
                record.peers = snap.peers
                record.message = snap.message
                record.error = snap.error
                if snap.name:
                    record.name = snap.name
                if snap.output_dir:
                    record.output_dir = snap.output_dir
                if snap.state not in bt.ACTIVE_STATES and not runner.is_alive:
                    self._runners.pop(task_id, None)
                    if snap.state == bt.ST_FAILED:
                        # 下载器自己失败了：由这里决定是安排自动重试还是最终判失败
                        self._handle_failure(record, snap.error, snap.message)
                    else:
                        record.retry_at = 0.0
                    dirty = True
                elif changed:
                    dirty = True
        if dirty:
            with self._lock:
                self._save()
        with self._lock:
            return [replace(item) for item in self._records.values()]

    # ---------------------------------------------------------------- 自动重试

    def _handle_failure(self, record: TaskRecord, error: str, message: str = "") -> bool:
        """内建任务失败后的处理：还能重试就安排下一次，否则标成最终失败。

        调用方必须持有 ``self._lock``。返回是否排进了自动重试。
        """
        reason = (error or message or record.error or record.message or "未知错误").strip()
        if record.engine != btclient.ENGINE_BUILTIN:
            return False
        if (
            self.max_retries <= 0
            or record.retries >= self.max_retries
            or bt.is_permanent_failure(reason)
        ):
            record.state = bt.ST_FAILED
            record.retry_at = 0.0
            record.speed = 0.0
            record.peers = 0
            record.error = reason
            if record.retries > 0:
                record.message = f"已自动重试 {record.retries} 次仍失败：{reason}"
            else:
                record.message = reason
            return False

        record.retries += 1
        wait = self.retry_delay * record.retries
        record.state = bt.ST_RETRYING
        record.retry_at = time.time() + wait
        record.speed = 0.0
        record.peers = 0
        record.error = reason
        when = f"{wait:.0f} 秒后" if wait >= 1 else "马上"
        record.message = (
            f"下载失败：{reason}；{when}自动重试（第 {record.retries}/{self.max_retries} 次）"
        )
        return True

    def _start_due_retries(self) -> None:
        """把到点的「等待重试」任务重新拉起来。由 refresh / 定时轮询驱动。"""
        now = time.time()
        with self._lock:
            due = [
                item
                for item in self._records.values()
                if item.state == bt.ST_RETRYING
                and item.retry_at > 0
                and item.retry_at <= now
                and item.id not in self._runners
            ]
            if not due:
                return
            for record in due:
                record.retry_at = 0.0
                if self._start_runner(record):
                    record.message = f"开始第 {record.retries} 次自动重试"
                else:
                    # 连启动都失败（种子丢了 / 目录建不了）：按又一次失败继续判断
                    self._handle_failure(record, record.error, record.message)
            self._save()

    def shutdown(self, wait: float = 2.5) -> None:
        """退出时暂停所有内置任务，给它们一点时间把进度侧车写下来。"""
        with self._lock:
            # 等待重试的任务不会自己再启动：转成已暂停，下次打开点「继续」
            for record in self._records.values():
                if record.state == bt.ST_RETRYING:
                    record.state = bt.ST_PAUSED
                    record.retry_at = 0.0
                    record.message = "已暂停（等待重试已取消，点「继续」立即重试）"
            runners = list(self._runners.values())
        for runner in runners:
            try:
                runner.pause()
            except Exception:  # noqa: BLE001
                pass
        deadline = time.monotonic() + wait
        for runner in runners:
            remaining = max(0.0, deadline - time.monotonic())
            try:
                runner.wait(remaining)
            except Exception:  # noqa: BLE001
                pass
        self.refresh()
        with self._lock:
            self._save()
