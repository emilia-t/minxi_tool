"""内置轻量 BT 下载器：纯标准库，不依赖外部 BT 客户端。

集成在 mx_anime_tool 里的理由：下番不该为了一个下载动作再装一个客户端。
能力边界写得直白些——

  做：解析 .torrent（含多文件与填充文件）→ HTTP(S) / UDP tracker 获取节点 →
      BEP 3 握手与 peer wire 协议 → 选块（稀有优先，收尾阶段允许多节点抢同一块）→
      SHA1 校验分片 → 按文件偏移写盘 → 基本上传应答（别人请求时给数据，
      这样对方才愿意对我们解除阻塞）→ 断点续传（侧车记录 + 重读校验）。
  不做：DHT / PEX / 磁力元数据交换（BEP 9）、做种、限速、文件选择性下载、IPv6 节点。

设计约束：
  * 事件循环跑在独立线程里，``start()`` 立即返回，界面只管轮询 ``snapshot()``；
  * ``pause()`` / ``cancel()`` 线程安全；暂停或取消时把已校验的块号写进侧车，
    下次先用 SHA1 复核再接着下——不信任上一次的进度记录；
  * 写盘前先校验分片哈希，坏块直接丢弃重下，不会把坏数据留在成品文件里。
"""

from __future__ import annotations

import asyncio
import bisect
import hashlib
import json
import random
import socket
import struct
import threading
import time
import urllib.parse
import urllib.request
from collections import deque
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable

from . import config as config_mod
from . import fs
from .torrent import (
    TorrentDetail,
    TorrentError,
    bdecode,
    parse_detail,
    read_detail,
)

BLOCK_SIZE = 16 * 1024
PIPELINE = 8
ENDGAME_WINDOW = 8
# 没下载完的文件统一带这个后缀；整份文件的分片都校验通过后再去掉
DOWNLOADING_SUFFIX = ".downloading"

ST_QUEUED = "queued"
ST_VERIFYING = "verifying"
ST_CONNECTING = "connecting"
ST_DOWNLOADING = "downloading"
ST_PAUSED = "paused"
ST_COMPLETED = "completed"
ST_FAILED = "failed"
ST_CANCELLED = "cancelled"
ST_EXTERNAL = "external"
ST_RETRYING = "retrying"

STATE_LABELS: dict[str, str] = {
    ST_QUEUED: "等待中",
    ST_VERIFYING: "校验已有数据",
    ST_CONNECTING: "连接节点中",
    ST_DOWNLOADING: "下载中",
    ST_PAUSED: "已暂停",
    ST_COMPLETED: "已完成",
    ST_FAILED: "失败",
    ST_CANCELLED: "已取消",
    ST_EXTERNAL: "已交给比特彗星",
    ST_RETRYING: "等待重试",
}

# 这些状态说明线程还在跑
ACTIVE_STATES = frozenset({ST_QUEUED, ST_VERIFYING, ST_CONNECTING, ST_DOWNLOADING})
# 这些状态允许「继续 / 重试」
RESUMABLE_STATES = frozenset({ST_PAUSED, ST_CANCELLED, ST_FAILED, ST_RETRYING})

# 这些错误重试也没用（参数 / 路径 / 磁盘布局问题），遇到直接判失败，不浪费时间重试
_PERMANENT_ERROR_HINTS: tuple[str, ...] = (
    "不安全",
    "路径越界",
    "无法使用",
    "目标位置已存在同名目录",
    "无法创建保存目录",
)


def is_permanent_failure(error: str | None) -> bool:
    """判断失败原因是不是「重试也不会好」的那种。"""
    text = (error or "").lower()
    return any(hint.lower() in text for hint in _PERMANENT_ERROR_HINTS)

PEER_ID_PREFIX = b"-MX0100-"
_UA = "mx_anime_tool bt/1.0"


class BtError(RuntimeError):
    """BT 下载相关错误，消息可直接展示给用户。"""


# ------------------------------------------------------------------ 格式化


def format_speed(bytes_per_sec: float) -> str:
    if not bytes_per_sec or bytes_per_sec <= 0:
        return "—"
    value = float(bytes_per_sec)
    for unit in ("B/s", "KB/s", "MB/s", "GB/s"):
        if value < 1024 or unit == "GB/s":
            return f"{value:.0f} {unit}" if unit == "B/s" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB/s"


def format_size(size: float) -> str:
    value = float(max(0, size))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{int(value)} B" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


def format_eta(seconds: float | None) -> str:
    if seconds is None or seconds <= 0 or seconds != seconds or seconds > 86400 * 30:
        return "—"
    total = int(seconds)
    if total < 60:
        return f"{total} 秒"
    if total < 3600:
        return f"{total // 60} 分 {total % 60} 秒"
    return f"{total // 3600} 小时 {total % 3600 // 60} 分"


# ------------------------------------------------------------------ 状态


@dataclass
class BtStats:
    """下载器对外快照。界面、命令行、任务管理器都只看这一份结构。"""

    state: str = ST_QUEUED
    name: str = ""
    info_hash: str = ""
    total: int = 0
    downloaded: int = 0
    speed: float = 0.0
    peers: int = 0
    seeders: int = 0
    leechers: int = 0
    eta: float | None = None
    message: str = ""
    error: str = ""
    piece_count: int = 0
    pieces_done: int = 0
    save_dir: str = ""
    output_dir: str = ""

    @property
    def percent(self) -> float:
        if self.total <= 0:
            return 0.0
        return min(100.0, self.downloaded * 100.0 / self.total)

    @property
    def state_label(self) -> str:
        return STATE_LABELS.get(self.state, self.state)


# ------------------------------------------------------------------ 存储


def _safe_parts(rel: str) -> tuple[str, ...]:
    """把种子里的相对路径拆成安全的路径分量；含 ``..`` 直接拒绝。"""
    parts: list[str] = []
    for raw in rel.replace("\\", "/").split("/"):
        if raw in ("", "."):
            continue
        if raw == "..":
            raise BtError(f"种子包含不安全的路径：{rel}")
        cleaned = fs.sanitize(raw)
        if not cleaned or cleaned in (".", ".."):
            raise BtError(f"种子包含无法使用的文件名：{raw!r}")
        parts.append(cleaned)
    if not parts:
        raise BtError(f"种子包含空的文件路径：{rel!r}")
    return tuple(parts)


def _torrent_folder_name(detail: TorrentDetail) -> str:
    """保存目录下为这个种子单独建的文件夹名：取种子名并清理非法字符。"""
    raw = (detail.name or "").strip()
    cleaned = fs.sanitize(raw) if raw else ""
    if not cleaned or cleaned in (".", ".."):
        cleaned = f"torrent-{detail.info_hash_hex[:8].lower()}"
    return cleaned


def target_dir(detail: TorrentDetail, save_dir: str | Path) -> Path:
    """每个种子独立落在一个以种子名命名的子目录：``<save_dir>/<种子名>``。

    多个任务同时下载时即使种子里有同名文件也不会互相覆盖。
    """
    return Path(save_dir).expanduser() / _torrent_folder_name(detail)


class _Storage:
    """把「分片数据流」映射到多文件磁盘布局，并负责预分配与读写。

    * 所有文件都放在 ``<save_dir>/<种子名>/`` 这个独立目录里，避免并发任务撞名；
    * 没下完的文件用 ``.downloading`` 后缀（``文件名.downloading``），
      某个文件的所有分片都校验通过后立刻改名去掉后缀，任务完成时全部改名完成；
    * 种子里的路径如果统一包了一层与种子名同名的顶层目录（多文件种子的常见布局），
      会把这层剥掉，直接放在独立目录下，避免出现 ``种子名/种子名/…``。
    """

    def __init__(self, detail: TorrentDetail, save_dir: str | Path) -> None:
        self.detail = detail
        self.root = target_dir(detail, save_dir)
        try:
            self.root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise BtError(f"无法创建保存目录 {self.root}：{exc}") from exc
        self._root_resolved = self.root.resolve()
        self._starts = [item.offset for item in detail.files]
        self.paths: list[Path | None] = []
        self.final_paths: list[Path | None] = []
        self._ranges: dict[int, range] = {}
        self._done: set[int] = set()
        self._handles: dict[int, object] = {}

        # 先解析全部相对路径：路径越界 / 非法文件名的错误要在落盘前报出来
        folder = _torrent_folder_name(detail)
        raw_parts: dict[int, tuple[str, ...]] = {}
        for entry in detail.files:
            if entry.pad:
                continue
            raw_parts[entry.index] = _safe_parts(entry.path)
        strip_top = False
        if raw_parts:
            all_parts = list(raw_parts.values())
            tops = {parts[0] for parts in all_parts}
            if (
                len(tops) == 1
                and all(len(parts) >= 2 for parts in all_parts)
                and next(iter(tops)) == folder
            ):
                strip_top = True

        for entry in detail.files:
            if entry.pad:
                self.paths.append(None)
                self.final_paths.append(None)
                continue
            parts = raw_parts[entry.index]
            if strip_top:
                parts = parts[1:]
            final = self.root.joinpath(*parts)
            try:
                final.parent.mkdir(parents=True, exist_ok=True)
                resolved = final.resolve()
                resolved.relative_to(self._root_resolved)
            except ValueError as exc:
                raise BtError(f"种子文件路径越界：{entry.path}") from exc
            except OSError as exc:
                raise BtError(f"无法创建目录 {final.parent}：{exc}") from exc
            if final.exists() and final.is_dir():
                raise BtError(f"目标位置已存在同名目录，无法写入文件：{final}")
            work = final.with_name(final.name + DOWNLOADING_SUFFIX)
            if work.exists() and work.is_dir():
                raise BtError(f"目标位置已存在同名目录，无法写入文件：{work}")
            try:
                if not work.exists():
                    if final.exists():
                        # 上一次没下完（或旧版本留下的成品名文件）：先按未完成文件对待
                        final.replace(work)
                    else:
                        work.touch()
                if work.stat().st_size != entry.size:
                    with open(work, "r+b") as handle:
                        handle.truncate(entry.size)
            except OSError as exc:
                raise BtError(f"无法创建目标文件 {work}：{exc}") from exc
            self.paths.append(work)
            self.final_paths.append(final)
            self._ranges[entry.index] = self._piece_range(entry)

    def _piece_range(self, entry) -> range:
        if entry.size <= 0:
            return range(0)
        piece_len = self.detail.piece_length
        first = entry.offset // piece_len
        last = (entry.offset + entry.size - 1) // piece_len
        return range(first, last + 1)

    def _promote(self, index: int) -> None:
        """文件所有分片完成：关掉句柄并把 ``.downloading`` 改回正式文件名。"""
        if index in self._done:
            return
        work = self.paths[index]
        final = self.final_paths[index]
        if work is None or final is None:
            return
        self._close_handle(index)
        try:
            if work.exists():
                work.replace(final)
            elif not final.exists():
                raise BtError(f"下载文件不存在，无法完成：{final}")
        except OSError as exc:
            raise BtError(f"重命名下载文件失败 {final}：{exc}") from exc
        self._done.add(index)

    def promote_complete(self, have: set[int]) -> None:
        """把分片已全部校验通过的文件去掉 ``.downloading`` 后缀。"""
        for index, pieces in self._ranges.items():
            if index in self._done:
                continue
            if all(piece in have for piece in pieces):
                self._promote(index)

    def promote_all(self) -> None:
        """任务完成时兜底：把剩下还带后缀的文件都改成正式文件名。"""
        for index in self._ranges:
            self._promote(index)

    def _close_handle(self, index: int) -> None:
        handle = self._handles.pop(index, None)
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass

    def _handle(self, index: int):
        handle = self._handles.get(index)
        if handle is None:
            path = self.paths[index]
            if path is None:
                raise BtError("填充文件没有磁盘句柄")
            if index in self._done and self.final_paths[index] is not None:
                path = self.final_paths[index]
            handle = open(path, "r+b")
            self._handles[index] = handle
        return handle

    def _write_at(self, offset: int, data: bytes) -> None:
        if not data:
            return
        base = offset
        pos = offset
        end = offset + len(data)
        view = memoryview(data)
        files = self.detail.files
        index = bisect.bisect_right(self._starts, pos) - 1
        if index < 0:
            index = 0
        while pos < end and index < len(files):
            entry = files[index]
            start = entry.offset
            stop = start + entry.size
            seg_start = max(pos, start)
            seg_end = min(end, stop)
            if seg_end > seg_start and not entry.pad:
                handle = self._handle(index)
                handle.seek(seg_start - start)
                handle.write(view[seg_start - base : seg_end - base])
            if seg_end > pos:
                pos = seg_end
            index += 1

    def _read_at(self, offset: int, length: int) -> bytes:
        if length < 0:
            raise BtError("读取长度非法")
        pos = offset
        end = offset + length
        out = bytearray()
        files = self.detail.files
        index = bisect.bisect_right(self._starts, pos) - 1
        if index < 0:
            index = 0
        while pos < end and index < len(files):
            entry = files[index]
            start = entry.offset
            stop = start + entry.size
            seg_start = max(pos, start)
            seg_end = min(end, stop)
            if seg_end > seg_start:
                count = seg_end - seg_start
                if entry.pad:
                    out.extend(b"\x00" * count)
                else:
                    handle = self._handle(index)
                    handle.seek(seg_start - start)
                    chunk = handle.read(count)
                    if len(chunk) != count:
                        raise BtError("读取本地文件失败：数据长度不足")
                    out.extend(chunk)
            if seg_end > pos:
                pos = seg_end
            index += 1
        if len(out) != length:
            raise BtError("读取越界")
        return bytes(out)

    def write_piece(self, index: int, data: bytes) -> None:
        self._write_at(index * self.detail.piece_length, data)

    def read_piece(self, index: int) -> bytes | None:
        try:
            return self._read_at(
                index * self.detail.piece_length, self.detail.piece_size(index)
            )
        except (BtError, OSError, IndexError):
            return None

    def read_at(self, offset: int, length: int) -> bytes:
        return self._read_at(offset, length)

    def close(self) -> None:
        for index in list(self._handles):
            self._close_handle(index)


# ------------------------------------------------------------------ Tracker


@dataclass
class TrackerReply:
    peers: list[tuple[str, int]] = field(default_factory=list)
    interval: int = 1800
    seeders: int = 0
    leechers: int = 0


def _parse_compact_peers(raw: bytes) -> list[tuple[str, int]]:
    peers: list[tuple[str, int]] = []
    for index in range(0, len(raw) - 5, 6):
        host = socket.inet_ntoa(raw[index : index + 4])
        port = struct.unpack(">H", raw[index + 4 : index + 6])[0]
        if port and not host.startswith("0."):
            peers.append((host, port))
    return peers


def _parse_peers(value: object) -> list[tuple[str, int]]:
    result: list[tuple[str, int]] = []
    if isinstance(value, bytes):
        result.extend(_parse_compact_peers(value))
    elif isinstance(value, list):
        for item in value:
            if not isinstance(item, dict):
                continue
            host_raw = item.get(b"ip")
            port_raw = item.get(b"port")
            if isinstance(host_raw, bytes):
                host = host_raw.decode("ascii", "replace").strip()
            elif isinstance(host_raw, str):
                host = host_raw.strip()
            else:
                continue
            try:
                port = int(port_raw) if isinstance(port_raw, (int, bytes, str)) else 0
            except ValueError:
                continue
            if host and 0 < port < 65536:
                result.append((host, port))
    return result


def _announce_http(
    url: str,
    info_hash: bytes,
    peer_id: bytes,
    port: int,
    left: int,
    downloaded: int,
    event: str,
    timeout: float,
) -> TrackerReply:
    parsed = urllib.parse.urlparse(url)
    pieces = [
        f"{k}={v}" for k, v in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    ]
    pieces.extend(
        [
            "info_hash=" + urllib.parse.quote_from_bytes(info_hash, safe=""),
            "peer_id=" + urllib.parse.quote_from_bytes(peer_id, safe=""),
            f"port={int(port)}",
            f"uploaded=0",
            f"downloaded={int(downloaded)}",
            f"left={max(0, int(left))}",
            "compact=1",
            "numwant=80",
        ]
    )
    if event:
        pieces.append(f"event={event}")
    query = "&".join(pieces)
    full = urllib.parse.urlunparse(
        (parsed.scheme, parsed.netloc, parsed.path or "/", parsed.params, query, "")
    )
    request = urllib.request.Request(
        full,
        headers={
            "User-Agent": _UA,
            "Accept-Encoding": "gzip",
            "Accept": "*/*",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(2 * 1024 * 1024)
    except Exception as exc:  # noqa: BLE001 - 各种 urllib 异常统一成 BtError
        raise BtError(f"tracker 请求失败：{exc}") from exc
    try:
        payload = bdecode(raw)
    except TorrentError as exc:
        raise BtError(f"tracker 响应不是 bencode：{exc}") from exc
    if not isinstance(payload, dict):
        raise BtError("tracker 响应结构异常")
    failure = payload.get(b"failure reason")
    if failure:
        text = failure.decode("utf-8", "replace") if isinstance(failure, bytes) else str(failure)
        raise BtError(f"tracker 拒绝：{text}")
    peers = _parse_peers(payload.get(b"peers"))
    interval_raw = payload.get(b"interval")
    interval = interval_raw if isinstance(interval_raw, int) else 1800
    seeders = payload.get(b"complete") if isinstance(payload.get(b"complete"), int) else 0
    leechers = payload.get(b"incomplete") if isinstance(payload.get(b"incomplete"), int) else 0
    return TrackerReply(peers=peers, interval=interval, seeders=seeders, leechers=leechers)


def _announce_udp(
    url: str,
    info_hash: bytes,
    peer_id: bytes,
    port: int,
    left: int,
    downloaded: int,
    event: str,
    timeout: float,
) -> TrackerReply:
    parsed = urllib.parse.urlparse(url)
    host = parsed.hostname
    udp_port = parsed.port or 80
    if not host:
        raise BtError("UDP tracker 地址缺少主机名")
    try:
        addrinfo = socket.getaddrinfo(host, udp_port, 0, socket.SOCK_DGRAM)
    except OSError as exc:
        raise BtError(f"无法解析 tracker 主机 {host}：{exc}") from exc
    family, socktype, proto, _canon, address = addrinfo[0]
    sock = socket.socket(family, socktype, proto)
    sock.settimeout(timeout)
    try:
        txid = random.getrandbits(32)
        sock.sendto(struct.pack(">QII", 0x41727101980, 0, txid), address)
        data, _ = sock.recvfrom(2048)
        if len(data) < 16:
            raise BtError("UDP tracker 连接响应过短")
        action, reply_txid, connection_id = struct.unpack(">IIQ", data[:16])
        if action != 0 or reply_txid != txid:
            raise BtError("UDP tracker 连接响应无效")

        txid2 = random.getrandbits(32)
        event_code = {"": 0, "completed": 1, "started": 2, "stopped": 3}.get(event, 0)
        key = random.getrandbits(32)
        head = struct.pack(">QII", connection_id, 1, txid2)
        head += info_hash + peer_id
        head += struct.pack(
            ">QQQIIIiH",
            max(0, int(downloaded)),
            max(0, int(left)),
            0,
            event_code,
            0,
            key,
            -1,
            int(port),
        )
        sock.sendto(head, address)
        data, _ = sock.recvfrom(4096)
        if len(data) < 20:
            raise BtError("UDP tracker 响应过短")
        action, reply_txid, interval, leechers, seeders = struct.unpack(">IIIII", data[:20])
        if action != 1 or reply_txid != txid2:
            raise BtError("UDP tracker 响应无效")
        return TrackerReply(
            peers=_parse_compact_peers(data[20:]),
            interval=interval or 1800,
            seeders=seeders,
            leechers=leechers,
        )
    except socket.timeout as exc:
        raise BtError("UDP tracker 请求超时") from exc
    except OSError as exc:
        raise BtError(f"UDP tracker 网络错误：{exc}") from exc
    finally:
        sock.close()


def announce(
    url: str,
    info_hash: bytes,
    peer_id: bytes,
    port: int,
    left: int,
    downloaded: int,
    event: str = "",
    timeout: float = 10.0,
) -> TrackerReply:
    """向一个 tracker 发 announce。支持 http / https / udp。"""
    scheme = urllib.parse.urlparse(url).scheme.lower()
    if scheme == "udp":
        return _announce_udp(url, info_hash, peer_id, port, left, downloaded, event, timeout)
    if scheme in ("http", "https"):
        return _announce_http(url, info_hash, peer_id, port, left, downloaded, event, timeout)
    raise BtError(f"不支持的 tracker 协议：{scheme or '未知'}")


# ------------------------------------------------------------------ 下载器


@dataclass
class _PieceWork:
    owners: set[int] = field(default_factory=set)
    blocks: dict[int, bytes] = field(default_factory=dict)
    received: int = 0


@dataclass
class _Peer:
    id: int
    host: str
    port: int
    reader: asyncio.StreamReader | None = None
    writer: asyncio.StreamWriter | None = None
    avail: set[int] = field(default_factory=set)
    peer_choking: bool = True
    peer_interested: bool = False
    cur_piece: int | None = None
    next_block: int = 0
    requests: dict[int, int] = field(default_factory=dict)
    closed: bool = False


class BtDownloader:
    """单个 .torrent 的下载任务。

    用法一（阻塞）：``BtDownloader(src, dir).run()``
    用法二（后台线程）：``dl.start()`` → 轮询 ``dl.snapshot()`` → ``dl.pause()``。
    """

    def __init__(
        self,
        torrent_source: bytes | str | Path | TorrentDetail,
        save_dir: str | Path,
        *,
        port: int = 6881,
        max_peers: int = 50,
        state_dir: str | Path | None = None,
        on_update: Callable[[BtStats], None] | None = None,
        peers: list[tuple[str, int]] | None = None,
        idle_timeout: float | None = None,
    ) -> None:
        if isinstance(torrent_source, TorrentDetail):
            self.detail = torrent_source
        elif isinstance(torrent_source, (str, Path)):
            self.detail = read_detail(torrent_source)
        else:
            self.detail = parse_detail(bytes(torrent_source))

        self.save_dir = Path(save_dir).expanduser()
        self.port = int(port)
        self.max_peers = max(1, int(max_peers))
        self.state_dir = (
            Path(state_dir).expanduser()
            if state_dir is not None
            else config_mod.app_dir() / "bt" / "state"
        )
        self.on_update = on_update
        self.extra_peers = [(str(h), int(p)) for h, p in (peers or [])]
        self.idle_timeout = idle_timeout
        self.peer_id = PEER_ID_PREFIX + bytes(
            random.choice(b"0123456789abcdefghijklmnopqrstuvwxyz") for _ in range(12)
        )

        self._lock = threading.RLock()
        self._stats = BtStats(
            state=ST_QUEUED,
            name=self.detail.name,
            info_hash=self.detail.info_hash_hex,
            total=self.detail.total_size,
            piece_count=self.detail.piece_count,
            save_dir=str(self.save_dir),
            output_dir=str(target_dir(self.detail, self.save_dir)),
            message="等待开始",
        )
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_event: asyncio.Event | None = None
        self._completed: asyncio.Event | None = None
        self._stop_kind: str | None = None
        self._stop_flag = False
        self._fail_message = ""

        # 以下结构只在事件循环线程里访问
        self._storage: _Storage | None = None
        self._have: set[int] = set()
        self._active: dict[int, _PieceWork] = {}
        self._avail: list[int] = [0] * self.detail.piece_count
        self._peers: dict[int, _Peer] = {}
        self._next_peer_id = 1
        self._peer_tasks: dict[asyncio.Task, tuple[str, int]] = {}
        self._peer_active: set[tuple[str, int]] = set()
        self._peer_next_try: dict[tuple[str, int], float] = {}
        self._connected = 0
        self._downloaded = 0
        self._tracker_seeders = 0
        self._tracker_leechers = 0
        self._last_progress_at = time.monotonic()
        self._speed_samples: deque[tuple[float, int]] = deque()
        self._last_save = 0.0
        self._last_stat = 0.0

    # ---------------------------------------------------------------- 对外接口

    def snapshot(self) -> BtStats:
        with self._lock:
            return replace(self._stats)

    def start(self) -> None:
        """在后台线程里启动，立即返回。"""
        if self._thread is not None:
            raise BtError("下载器已经启动过")
        self._thread = threading.Thread(target=self.run, name="minxi-bt", daemon=True)
        self._thread.start()

    def pause(self) -> None:
        self._request_stop("pause")

    def cancel(self) -> None:
        self._request_stop("cancel")

    def stop(self) -> None:
        """停下来的同时把状态标成已取消（取消任务用）。"""
        self.cancel()

    def wait(self, timeout: float | None = None) -> BtStats:
        if self._thread is not None:
            self._thread.join(timeout)
        return self.snapshot()

    @property
    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def run(self) -> BtStats:
        """阻塞运行，直到下载完成 / 失败 / 被暂停或取消。"""
        try:
            loop = asyncio.new_event_loop()
            self._loop = loop
            asyncio.set_event_loop(loop)
            try:
                loop.run_until_complete(self._main())
            finally:
                try:
                    loop.run_until_complete(loop.shutdown_asyncgens())
                except Exception:  # noqa: BLE001
                    pass
                loop.close()
                self._loop = None
        except Exception as exc:  # noqa: BLE001 - 线程里任何异常都要落到状态里
            self._fail(f"下载器内部错误：{type(exc).__name__}: {exc}")
        return self.snapshot()

    # ---------------------------------------------------------------- 状态

    def _set_state(self, state: str, message: str = "", *, error: str = "") -> None:
        with self._lock:
            self._stats.state = state
            if message:
                self._stats.message = message
            self._stats.error = error
        self._update(force=True)

    def _fail(self, message: str) -> None:
        with self._lock:
            if self._stop_kind is None:
                self._stop_kind = "error"
                self._fail_message = message
                self._stop_flag = True
            self._stats.state = ST_FAILED
            self._stats.error = message
            self._stats.message = message
            self._stats.speed = 0.0
            self._stats.eta = None
            snap = replace(self._stats)
        cb = self.on_update
        if cb is not None:
            try:
                cb(snap)
            except Exception:  # noqa: BLE001
                pass

    def _request_stop(self, kind: str) -> None:
        with self._lock:
            if self._stats.state in (ST_COMPLETED, ST_FAILED, ST_PAUSED, ST_CANCELLED):
                return
            if self._stop_kind is None:
                self._stop_kind = kind
            self._stop_flag = True
            loop = self._loop
            event = self._stop_event
        if loop is not None and event is not None:
            try:
                loop.call_soon_threadsafe(event.set)
            except RuntimeError:
                pass

    def _async_fail(self, message: str) -> None:
        with self._lock:
            if self._stop_kind is None:
                self._stop_kind = "error"
                self._fail_message = message
            self._stop_flag = True
            event = self._stop_event
        if event is not None:
            event.set()

    def _update(self, force: bool = False, **changes) -> None:
        with self._lock:
            for key, value in changes.items():
                setattr(self._stats, key, value)
            now = time.monotonic()
            if not force and now - self._last_stat < 0.4:
                return
            self._last_stat = now
            stats = self._stats
            downloaded = stats.downloaded
            if now - self._last_progress_at > 3.5 or stats.state != ST_DOWNLOADING:
                stats.speed = 0.0
            elif self._speed_samples:
                cutoff = now - 5.0
                while len(self._speed_samples) > 1 and self._speed_samples[0][0] < cutoff:
                    self._speed_samples.popleft()
                t0, b0 = self._speed_samples[0]
                elapsed = now - t0
                stats.speed = max(0.0, (downloaded - b0) / elapsed) if elapsed > 0.2 else 0.0
            remaining = max(0, stats.total - downloaded)
            stats.eta = remaining / stats.speed if stats.speed > 1 else None
            stats.pieces_done = len(self._have)
            snap = replace(stats)
        cb = self.on_update
        if cb is not None:
            try:
                cb(snap)
            except Exception:  # noqa: BLE001
                pass

    # ---------------------------------------------------------------- 主流程

    async def _main(self) -> None:
        self._set_state(ST_VERIFYING, "校验已有数据…")
        try:
            self._storage = await asyncio.to_thread(_Storage, self.detail, self.save_dir)
            await asyncio.to_thread(self._restore_state)
        except (BtError, OSError, TorrentError) as exc:
            self._fail(str(exc))
            return

        with self._lock:
            stop_kind = self._stop_kind
        if stop_kind is not None:
            self._finalize_stopped(stop_kind, close_storage=True)
            return

        if not self.detail.trackers and not self.extra_peers:
            self._fail("种子没有 tracker 地址，也不是纯磁力可处理的情况")
            await asyncio.to_thread(self._storage.close)
            return

        self._update(
            force=True,
            state=ST_CONNECTING,
            message="连接 tracker 与节点…",
            downloaded=self.downloaded_bytes,
        )

        self._stop_event = asyncio.Event()
        self._completed = asyncio.Event()
        if self._stop_flag:
            self._stop_event.set()

        background: list[asyncio.Task] = []
        for url in self.detail.trackers:
            background.append(asyncio.create_task(self._tracker_loop(url)))
        background.append(asyncio.create_task(self._ticker()))
        if self.extra_peers:
            self._offer_peers(self.extra_peers)

        stop_wait = asyncio.create_task(self._stop_event.wait())
        done_wait = asyncio.create_task(self._completed.wait())
        await asyncio.wait({stop_wait, done_wait}, return_when=asyncio.FIRST_COMPLETED)

        # 收尾：先取消所有子任务与连接
        for task in (*background, *self._peer_tasks, stop_wait, done_wait):
            if not task.done():
                task.cancel()
        await asyncio.gather(*background, *self._peer_tasks, stop_wait, done_wait, return_exceptions=True)
        for peer in list(self._peers.values()):
            peer.closed = True
            if peer.writer is not None:
                try:
                    peer.writer.close()
                except Exception:  # noqa: BLE001
                    pass
        self._peers.clear()
        self._active.clear()

        if self._completed.is_set() and self._stop_kind is None:
            try:
                await asyncio.to_thread(self._storage.promote_all)
            except (BtError, OSError) as exc:
                await asyncio.to_thread(self._storage.close)
                self._fail(str(exc))
                return
            await asyncio.to_thread(self._storage.close)
            await asyncio.to_thread(self._clear_state)
            with self._lock:
                self._stats.downloaded = self.detail.total_size
                self._stats.speed = 0.0
                self._stats.eta = 0.0
            self._set_state(ST_COMPLETED, f"下载完成：{self.detail.name}")
            return

        await asyncio.to_thread(self._save_state, True)
        await asyncio.to_thread(self._storage.close)
        kind = self._stop_kind or "pause"
        self._finalize_stopped(kind, close_storage=False)

    def _finalize_stopped(self, kind: str, *, close_storage: bool) -> None:
        if close_storage and self._storage is not None:
            try:
                self._save_state(True)
                self._storage.close()
            except OSError:
                pass
        if kind == "error":
            self._fail(self._fail_message or "下载失败")
            return
        if kind == "cancel":
            self._set_state(ST_CANCELLED, "已取消（已下载的部分保留，可继续）")
        else:
            self._set_state(ST_PAUSED, "已暂停（已下载的部分保留，可继续）")

    async def _ticker(self) -> None:
        while not self._stop_flag:
            await asyncio.sleep(0.5)
            if self._stop_flag:
                return
            self._update(force=True)
            if self.idle_timeout and time.monotonic() - self._last_progress_at > self.idle_timeout:
                self._async_fail(
                    f"超过 {int(self.idle_timeout)} 秒没有收到有效数据（节点过少或资源已失效）"
                )
                return

    # ---------------------------------------------------------------- 侧车状态

    def _state_file(self) -> Path:
        return self.state_dir / f"{self.detail.info_hash_hex.lower()}.json"

    @property
    def downloaded_bytes(self) -> int:
        return sum(self.detail.piece_size(index) for index in self._have)

    def _restore_state(self) -> None:
        path = self._state_file()
        indices: list[int] = []
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and raw.get("info_hash") == self.detail.info_hash_hex:
                indices = [int(item) for item in raw.get("have", []) if isinstance(item, int)]
        except (OSError, ValueError):
            indices = []

        have: set[int] = set()
        for index in indices:
            if not 0 <= index < self.detail.piece_count:
                continue
            data = self._storage.read_piece(index)
            if data is not None and hashlib.sha1(data).digest() == self.detail.piece_hashes[index]:
                have.add(index)
        self._have = have
        self._downloaded = sum(self.detail.piece_size(i) for i in have)
        # 上次暂停时已校验完成的文件（仍被临时改回 .downloading 做复核）恢复正式文件名
        self._storage.promote_complete(have)

    def _save_state(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._last_save < 2.0:
            return
        self._last_save = now
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            payload = {
                "info_hash": self.detail.info_hash_hex,
                "name": self.detail.name,
                "piece_count": self.detail.piece_count,
                "have": sorted(self._have),
                "updated": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
            target = self._state_file()
            temp = target.with_suffix(".tmp")
            temp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            temp.replace(target)
        except OSError:
            pass

    def _clear_state(self) -> None:
        try:
            self._state_file().unlink(missing_ok=True)
        except OSError:
            pass

    # ---------------------------------------------------------------- tracker

    async def _tracker_loop(self, url: str) -> None:
        event = "started"
        while not self._stop_flag:
            reply: TrackerReply | None = None
            try:
                reply = await asyncio.to_thread(
                    announce,
                    url,
                    self.detail.info_hash,
                    self.peer_id,
                    self.port,
                    max(0, self.detail.total_size - self.downloaded_bytes),
                    self.downloaded_bytes,
                    event,
                    10.0,
                )
            except BtError:
                reply = None
            except Exception:  # noqa: BLE001
                reply = None
            event = ""
            if reply is not None:
                self._tracker_seeders = max(self._tracker_seeders, reply.seeders)
                self._tracker_leechers = max(self._tracker_leechers, reply.leechers)
                self._update(
                    force=True,
                    seeders=self._tracker_seeders,
                    leechers=self._tracker_leechers,
                )
                self._offer_peers(reply.peers)
                interval = max(15, min(int(reply.interval or 1800), 1800))
            else:
                interval = 30
            try:
                await asyncio.sleep(interval)
            except asyncio.CancelledError:
                return

    def _offer_peers(self, peers: list[tuple[str, int]]) -> None:
        now = time.monotonic()
        for host, port in peers:
            if self._stop_flag:
                break
            if self._connected + len(self._peer_tasks) >= self.max_peers:
                break
            key = (host, int(port))
            if key in self._peer_active:
                continue
            if self._peer_next_try.get(key, 0.0) > now:
                continue
            task = asyncio.create_task(self._peer_task(host, int(port)))
            self._peer_tasks[task] = key
            self._peer_active.add(key)
            task.add_done_callback(lambda t, k=key: self._on_peer_task_done(t, k))

    def _on_peer_task_done(self, task: asyncio.Task, key: tuple[str, int]) -> None:
        self._peer_tasks.pop(task, None)
        self._peer_active.discard(key)
        ok = False
        if not task.cancelled():
            try:
                ok = bool(task.result())
            except Exception:  # noqa: BLE001
                ok = False
        self._peer_next_try[key] = time.monotonic() + (15.0 if ok else 30.0)

    # ---------------------------------------------------------------- 协议

    def _handshake(self) -> bytes:
        return (
            bytes([19])
            + b"BitTorrent protocol"
            + b"\x00" * 8
            + self.detail.info_hash
            + self.peer_id
        )

    def _send_msg(self, peer: _Peer, payload: bytes) -> None:
        if peer.closed or peer.writer is None:
            return
        try:
            peer.writer.write(struct.pack(">I", len(payload)) + payload)
        except Exception:  # noqa: BLE001 - 连接坏了由读循环收尾
            peer.closed = True

    def _send_bitfield(self, peer: _Peer) -> None:
        if not self._have:
            return
        bits = bytearray((self.detail.piece_count + 7) // 8)
        for index in self._have:
            bits[index // 8] |= 0x80 >> (index % 8)
        self._send_msg(peer, bytes([5]) + bytes(bits))

    async def _peer_task(self, host: str, port: int) -> bool:
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=8)
        except Exception:  # noqa: BLE001
            return False
        peer: _Peer | None = None
        ok = False
        try:
            peer = _Peer(id=self._next_peer_id, host=host, port=port)
            self._next_peer_id += 1
            writer.write(self._handshake())
            await asyncio.wait_for(writer.drain(), timeout=8)
            raw = await asyncio.wait_for(reader.readexactly(68), timeout=8)
            if (
                raw[0] != 19
                or raw[1:20] != b"BitTorrent protocol"
                or raw[28:48] != self.detail.info_hash
            ):
                return False
            peer.reader = reader
            peer.writer = writer
            self._peers[peer.id] = peer
            self._connected += 1
            ok = True
            self._send_bitfield(peer)
            self._send_msg(peer, bytes([2]))  # interested
            self._update(force=True, peers=self._connected)

            while not self._stop_flag and not peer.closed:
                try:
                    raw_len = await asyncio.wait_for(reader.readexactly(4), timeout=70)
                except asyncio.TimeoutError:
                    if peer.writer is not None and not peer.closed:
                        try:
                            peer.writer.write(b"\x00\x00\x00\x00")
                        except Exception:  # noqa: BLE001
                            break
                    continue
                length = struct.unpack(">I", raw_len)[0]
                if length == 0:
                    continue
                if length > 2 * 1024 * 1024:
                    break
                payload = await asyncio.wait_for(reader.readexactly(length), timeout=30)
                if not payload:
                    continue
                self._handle_message(peer, payload)
        except (asyncio.IncompleteReadError, asyncio.CancelledError, ConnectionError, OSError, asyncio.TimeoutError, BtError):
            pass
        finally:
            if peer is not None and peer.id in self._peers:
                self._drop_peer(peer)
            try:
                writer.close()
            except Exception:  # noqa: BLE001
                pass
        return ok

    def _drop_peer(self, peer: _Peer) -> None:
        peer.closed = True
        self._peers.pop(peer.id, None)
        for index in peer.avail:
            if 0 <= index < len(self._avail):
                self._avail[index] = max(0, self._avail[index] - 1)
        peer.avail.clear()
        if peer.cur_piece is not None:
            self._release_piece(peer)
        self._connected = max(0, self._connected - 1)
        self._update(force=True, peers=self._connected)
        for other in list(self._peers.values()):
            if other.cur_piece is None and not other.peer_choking:
                self._pump(other)

    def _handle_message(self, peer: _Peer, payload: bytes) -> None:
        mid = payload[0]
        body = payload[1:]
        if mid == 0:  # choke
            peer.peer_choking = True
            if peer.cur_piece is not None:
                self._release_piece(peer)
        elif mid == 1:  # unchoke
            peer.peer_choking = False
            self._pump(peer)
        elif mid == 2:  # interested
            peer.peer_interested = True
            self._send_msg(peer, b"\x01")  # 简单策略：来者不拒，直接 unchoke
        elif mid == 3:  # not interested
            peer.peer_interested = False
        elif mid == 4 and len(body) >= 4:  # have
            index = struct.unpack(">I", body[:4])[0]
            if 0 <= index < self.detail.piece_count and index not in peer.avail:
                peer.avail.add(index)
                self._avail[index] += 1
                self._pump(peer)
        elif mid == 5:  # bitfield
            self._apply_bitfield(peer, body)
            self._pump(peer)
        elif mid == 6 and len(body) >= 12:  # request
            index, begin, length = struct.unpack(">III", body[:12])
            self._serve_request(peer, index, begin, length)
        elif mid == 7 and len(body) >= 8:  # piece
            index, begin = struct.unpack(">II", body[:8])
            self._on_block(peer, index, begin, body[8:])
        # 8 cancel / 9 port / 20 extended 等暂不处理

    def _apply_bitfield(self, peer: _Peer, body: bytes) -> None:
        for index in range(self.detail.piece_count):
            byte_pos = index // 8
            if byte_pos >= len(body):
                break
            if body[byte_pos] & (0x80 >> (index % 8)) and index not in peer.avail:
                peer.avail.add(index)
                self._avail[index] += 1

    def _serve_request(self, peer: _Peer, index: int, begin: int, length: int) -> None:
        if length <= 0 or length > 128 * 1024:
            return
        if index not in self._have or index >= self.detail.piece_count:
            return
        if begin + length > self.detail.piece_size(index):
            return
        try:
            data = self._storage.read_at(index * self.detail.piece_length + begin, length)
        except (BtError, OSError):
            return
        self._send_msg(peer, bytes([7]) + struct.pack(">II", index, begin) + data)

    # ---------------------------------------------------------------- 选块与收块

    def _assign_piece(self, peer: _Peer) -> int | None:
        if not peer.avail:
            return None
        needed_total = self.detail.piece_count - len(self._have)
        candidates = [
            index
            for index in peer.avail
            if index not in self._have and index not in self._active
        ]
        chosen: int | None = None
        if candidates:
            chosen = min(candidates, key=lambda i: (self._avail[i], random.random()))
        elif len(self._active) >= needed_total and len(self._active) <= ENDGAME_WINDOW:
            # 收尾阶段：所有剩余块都有人在下了，允许再挂一个节点一起抢
            extra = [
                index
                for index, work in self._active.items()
                if index in peer.avail
                and index not in self._have
                and peer.id not in work.owners
            ]
            if extra:
                chosen = min(
                    extra,
                    key=lambda i: (len(self._active[i].owners), self._avail[i], random.random()),
                )
        if chosen is None:
            return None
        work = self._active.get(chosen)
        if work is None:
            work = _PieceWork()
            self._active[chosen] = work
        work.owners.add(peer.id)
        peer.cur_piece = chosen
        peer.next_block = 0
        peer.requests.clear()
        return chosen

    def _release_piece(self, peer: _Peer) -> None:
        index = peer.cur_piece
        peer.cur_piece = None
        peer.requests.clear()
        if index is None:
            return
        work = self._active.get(index)
        if work is None:
            return
        work.owners.discard(peer.id)
        if not work.owners:
            self._active.pop(index, None)

    def _pump(self, peer: _Peer) -> None:
        if peer.peer_choking or peer.closed:
            return
        if peer.cur_piece is None:
            self._assign_piece(peer)
        while not peer.peer_choking and peer.cur_piece is not None:
            if len(peer.requests) >= PIPELINE:
                break
            index = peer.cur_piece
            work = self._active.get(index)
            if work is None or index in self._have:
                peer.cur_piece = None
                peer.requests.clear()
                if self._assign_piece(peer) is None:
                    break
                continue
            size = self.detail.piece_size(index)
            blocks = (size + BLOCK_SIZE - 1) // BLOCK_SIZE
            if peer.next_block >= blocks:
                break
            begin = peer.next_block * BLOCK_SIZE
            peer.next_block += 1
            if begin in work.blocks or begin in peer.requests:
                continue
            length = min(BLOCK_SIZE, size - begin)
            peer.requests[begin] = length
            self._send_msg(peer, bytes([6]) + struct.pack(">III", index, begin, length))

    def _on_block(self, peer: _Peer, index: int, begin: int, block: bytes) -> None:
        if not block or len(block) > BLOCK_SIZE + 64:
            return
        work = self._active.get(index)
        if work is None or peer.id not in work.owners or index in self._have:
            return
        peer.requests.pop(begin, None)
        if begin not in work.blocks:
            work.blocks[begin] = block
            work.received += len(block)
        size = self.detail.piece_size(index)
        if work.received >= size:
            blocks = (size + BLOCK_SIZE - 1) // BLOCK_SIZE
            data = b"".join(work.blocks.get(i * BLOCK_SIZE, b"") for i in range(blocks))
            if len(data) == size and hashlib.sha1(data).digest() == self.detail.piece_hashes[index]:
                self._complete_piece(index, data)
            else:
                # 坏块：整块丢弃，让所有参与节点重新下（不把坏数据写进文件）
                owners = list(work.owners)
                self._active.pop(index, None)
                for owner_id in owners:
                    owner = self._peers.get(owner_id)
                    if owner is None:
                        continue
                    if owner.cur_piece == index:
                        owner.cur_piece = None
                        owner.requests.clear()
                self._update(force=True, message="收到损坏分片，已丢弃重下")
        if peer.cur_piece == index and index not in self._have:
            self._pump(peer)
        elif peer.cur_piece is None:
            self._pump(peer)

    def _complete_piece(self, index: int, data: bytes) -> None:
        try:
            self._storage.write_piece(index, data)
            self._have.add(index)
            # 某个文件的分片已经齐了：立刻去掉 .downloading 后缀
            self._storage.promote_complete(self._have)
        except (OSError, BtError) as exc:
            self._have.discard(index)
            self._async_fail(f"写入文件失败：{exc}")
            return
        self._downloaded += len(data)
        self._last_progress_at = time.monotonic()
        self._speed_samples.append((self._last_progress_at, self._downloaded))
        self._active.pop(index, None)
        have_msg = bytes([4]) + struct.pack(">I", index)
        for other in list(self._peers.values()):
            if other.cur_piece == index:
                other.cur_piece = None
                other.requests.clear()
            self._send_msg(other, have_msg)
        for other in list(self._peers.values()):
            if other.cur_piece is None and not other.peer_choking:
                self._pump(other)
        self._save_state()
        self._update(
            force=True,
            state=ST_DOWNLOADING,
            downloaded=self._downloaded,
            pieces_done=len(self._have),
            message=f"下载中：{self.detail.name}",
        )
        if len(self._have) >= self.detail.piece_count and self._completed is not None:
            self._completed.set()


def download(
    torrent_source: bytes | str | Path | TorrentDetail,
    save_dir: str | Path,
    *,
    progress: Callable[[BtStats], None] | None = None,
    idle_timeout: float | None = None,
    **kwargs,
) -> BtStats:
    """阻塞下载一个种子，返回最终状态。"""
    engine = BtDownloader(
        torrent_source,
        save_dir,
        on_update=progress,
        idle_timeout=idle_timeout,
        **kwargs,
    )
    return engine.run()
