"""内置 BT 下载器的测试：种子完整解析、tracker 协议、选块下载与断点续传。

全部在本机回环上跑：测试自己起一个 HTTP tracker 和一个只应答的种子节点，
不联网、不依赖任何外部客户端。断点续传用「先把第一块写好 + 写侧车」来构造，
校验原则是：侧车记录不可信，重读分片哈希对得上才算数。
"""

from __future__ import annotations

import asyncio
import hashlib
import http.server
import json
import os
import socket
import struct
import tempfile
import threading
import time
import unittest
from pathlib import Path

from minxi.core import bt, torrent


def benc(value: object) -> bytes:
    if isinstance(value, int):
        return b"i%de" % value
    if isinstance(value, str):
        value = value.encode("utf-8")
    if isinstance(value, bytes):
        return b"%d:%s" % (len(value), value)
    if isinstance(value, list):
        return b"l" + b"".join(benc(item) for item in value) + b"e"
    if isinstance(value, dict):
        body = b"".join(
            benc(key) + benc(item) for key, item in sorted(value.items(), key=lambda kv: kv[0])
        )
        return b"d" + body + b"e"
    raise TypeError(type(value))


PIECE = 16384


def build_torrent(parts: list[bytes], *, name: str = "Test Show", announce: str = "",
                  tracks: list[str] | None = None, extra_files: list[tuple[str, bytes]] | None = None) -> tuple[bytes, bytes]:
    """造一个多文件种子，返回 (torrent_bytes, 拼接数据)。

    ``parts`` 默认放在 ``<name>/01.mkv``、``<name>/02.mkv``…；
    ``extra_files`` 追加 (相对路径, 内容)，用于测跨文件分片与填充文件。
    """
    data = b"".join(parts)
    pieces = b"".join(hashlib.sha1(data[i : i + PIECE]).digest() for i in range(0, len(data), PIECE))
    files = []
    for index, part in enumerate(parts):
        files.append({b"length": len(part), b"path": [name.encode(), f"{index + 1:02d}.mkv".encode()]})
    for path, content in extra_files or ():
        files.append({b"length": len(content), b"path": [p.encode() for p in path.split("/")]})
    info = {b"name": name, b"piece length": PIECE, b"pieces": pieces, b"files": files}
    root: dict = {b"info": info}
    if announce:
        root[b"announce"] = announce.encode()
    if tracks:
        root[b"announce-list"] = [[item.encode()] for item in tracks]
    return benc(root), data


def build_custom_torrent(
    name: str, files: list[tuple[str, bytes]], *, announce: str = ""
) -> tuple[bytes, bytes]:
    """按给定相对路径造种子（支持单文件 / 无公共顶层目录等布局）。"""
    data = b"".join(content for _path, content in files)
    pieces = b"".join(hashlib.sha1(data[i : i + PIECE]).digest() for i in range(0, len(data), PIECE))
    entries = []
    for path, content in files:
        entries.append(
            {b"length": len(content), b"path": [part.encode() for part in path.split("/")]}
        )
    info: dict = {b"name": name, b"piece length": PIECE, b"pieces": pieces}
    if len(files) == 1 and files[0][0] == name:
        info[b"length"] = len(files[0][1])  # 单文件种子
    else:
        info[b"files"] = entries
    root: dict = {b"info": info}
    if announce:
        root[b"announce"] = announce.encode()
    return benc(root), data


class FakeSeeder:
    """本机回环上的只应答节点：握手 → bitfield → unchoke → 应答 request。"""

    def __init__(self, data: bytes, piece_count: int, delay: float = 0.0) -> None:
        self.data = data
        self.piece_count = piece_count
        self.delay = delay
        self.requests: list[int] = []
        self._loop: asyncio.AbstractEventLoop | None = None
        self._server: asyncio.AbstractServer | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self.port = 0

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self._ready.wait(5)

    def stop(self) -> None:
        loop, server = self._loop, self._server
        if loop is not None and server is not None and loop.is_running():
            async def shutdown() -> None:
                server.close()
                await server.wait_closed()

            try:
                asyncio.run_coroutine_threadsafe(shutdown(), loop).result(3)
            except Exception:
                pass
            try:
                loop.call_soon_threadsafe(loop.stop)
            except RuntimeError:
                pass
        if self._thread is not None:
            self._thread.join(3)

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._serve())
        finally:
            try:
                loop.close()
            except Exception:
                pass

    async def _serve(self) -> None:
        server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self._server = server
        self.port = server.sockets[0].getsockname()[1]
        self._ready.set()
        try:
            await server.serve_forever()
        except asyncio.CancelledError:
            pass

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            handshake = await reader.readexactly(68)
            info_hash = handshake[28:48]
            writer.write(
                bytes([19]) + b"BitTorrent protocol" + b"\x00" * 8 + info_hash + b"-SEED01-123456789012"
            )
            bits = bytearray((self.piece_count + 7) // 8)
            for index in range(self.piece_count):
                bits[index // 8] |= 0x80 >> (index % 8)
            writer.write(struct.pack(">I", 1 + len(bits)) + bytes([5]) + bytes(bits))
            await writer.drain()
            while True:
                head = await reader.readexactly(4)
                length = struct.unpack(">I", head)[0]
                if length == 0:
                    continue
                payload = await reader.readexactly(length)
                mid = payload[0]
                if mid == 2:  # interested
                    writer.write(struct.pack(">I", 1) + bytes([1]))
                    await writer.drain()
                elif mid == 6:  # request
                    index, begin, size = struct.unpack(">III", payload[1:13])
                    self.requests.append(index)
                    if self.delay:
                        await asyncio.sleep(self.delay)
                    chunk = self.data[index * PIECE + begin : index * PIECE + begin + size]
                    writer.write(
                        struct.pack(">I", 9 + len(chunk))
                        + bytes([7])
                        + struct.pack(">II", index, begin)
                        + chunk
                    )
                    await writer.drain()
        except Exception:
            pass
        finally:
            try:
                writer.close()
            except Exception:
                pass


class FakeTracker:
    """最小 HTTP tracker：任何路径都回同一个 compact peer 列表。"""

    def __init__(self, peer: tuple[str, int]) -> None:
        self.body = b"d8:intervali60e5:peers6:" + socket.inet_aton(peer[0]) + struct.pack(">H", peer[1]) + b"e"
        body = self.body

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args) -> None:
                pass

        self.server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class TestTorrentDetail(unittest.TestCase):
    def test_detail_layout_and_hash(self) -> None:
        parts = [b"A" * 20000, b"B" * 12000]
        data, _joined = build_torrent(parts, tracks=["udp://tracker.example:80/announce", "wss://bad"])
        detail = torrent.parse_detail(data)
        self.assertEqual(detail.name, "Test Show")
        self.assertEqual(detail.piece_length, PIECE)
        self.assertEqual(detail.piece_count, 2)
        self.assertEqual(detail.total_size, 32000)
        self.assertEqual([item.offset for item in detail.files], [0, 20000])
        self.assertEqual(detail.files[1].path, "Test Show/02.mkv")
        self.assertEqual(detail.piece_size(0), PIECE)
        self.assertEqual(detail.piece_size(1), 32000 - PIECE)
        self.assertEqual(len(detail.info_hash), 20)
        self.assertEqual(detail.trackers, ["udp://tracker.example:80/announce"])
        self.assertFalse(detail.single_file)

    def test_padding_entry_is_marked(self) -> None:
        # 手工造一个带 attr=p 填充文件的种子：数据流里要留出偏移，但不写到磁盘
        data = b"Z" * (PIECE + 100)
        pieces = b"".join(hashlib.sha1(data[i : i + PIECE]).digest() for i in range(0, len(data), PIECE))
        info = {
            b"name": b"Pad",
            b"piece length": PIECE,
            b"pieces": pieces,
            b"files": [
                {b"length": 5000, b"path": [b"Pad", b"a.mkv"]},
                {b"length": 2000, b"path": [b"Pad", b"_____padding_file_0"], b"attr": b"p"},
                {b"length": len(data) - 7000, b"path": [b"Pad", b"b.mkv"]},
            ],
        }
        detail = torrent.parse_detail(benc({b"info": info}))
        self.assertEqual([item.pad for item in detail.files], [False, True, False])
        self.assertEqual([item.offset for item in detail.files], [0, 5000, 7000])

    def test_bad_torrents_raise_clear_errors(self) -> None:
        with self.assertRaises(torrent.TorrentError):
            torrent.parse_detail(b"not a torrent")
        info = {b"name": b"X", b"piece length": PIECE, b"pieces": b"\x00" * 20, b"length": 99999}
        with self.assertRaises(torrent.TorrentError):
            torrent.parse_detail(benc({b"info": info}))


class TestAnnounce(unittest.TestCase):
    def test_http_compact_and_dict_peers(self) -> None:
        info_hash = b"\x01" * 20
        peer_id = b"-MX0100-abcdefghijkl"
        received: list[str] = []
        captured = {}

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                received.append(self.path)
                if "dict" in self.path:
                    captured["body"] = benc(
                        {b"interval": 900, b"peers": [{b"ip": b"10.0.0.5", b"port": 6881}]}
                    )
                elif "fail" in self.path:
                    captured["body"] = benc({b"failure reason": b"torrent not registered"})
                else:
                    captured["body"] = (
                        b"d8:completei7e10:incompletei3e8:intervali120e5:peers6:"
                        + socket.inet_aton("1.2.3.4")
                        + struct.pack(">H", 6881)
                        + b"e"
                    )
                body = captured["body"]
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args) -> None:
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            reply = bt.announce(
                f"http://127.0.0.1:{port}/announce?passkey=abc",
                info_hash, peer_id, 6881, 1000, 500, "started", timeout=5,
            )
            self.assertEqual(reply.peers, [("1.2.3.4", 6881)])
            self.assertEqual(reply.interval, 120)
            self.assertEqual(reply.seeders, 7)
            self.assertEqual(reply.leechers, 3)
            query = received[-1]
            self.assertIn("passkey=abc", query)
            self.assertIn("info_hash=%01%01", query)
            self.assertIn("peer_id=-MX0100-abcdefghijkl", query)
            self.assertIn("event=started", query)
            self.assertIn("left=1000", query)

            reply = bt.announce(f"http://127.0.0.1:{port}/dict", info_hash, peer_id, 6881, 1, 0, "", timeout=5)
            self.assertEqual(reply.peers, [("10.0.0.5", 6881)])
            self.assertEqual(reply.interval, 900)

            with self.assertRaises(bt.BtError) as ctx:
                bt.announce(f"http://127.0.0.1:{port}/fail", info_hash, peer_id, 6881, 1, 0, "", timeout=5)
            self.assertIn("torrent not registered", str(ctx.exception))
        finally:
            server.shutdown()
            server.server_close()

    def test_udp_announce(self) -> None:
        info_hash = b"\x02" * 20
        peer_id = b"-MX0100-abcdefghijkl"
        seen = {}

        def serve(sock: socket.socket) -> None:
            try:
                data, addr = sock.recvfrom(2048)
                seen["connect_len"] = len(data)
                txid = struct.unpack(">I", data[12:16])[0]
                sock.sendto(struct.pack(">IIQ", 0, txid, 0x1122334455667788), addr)
                data, addr = sock.recvfrom(2048)
                seen["announce"] = data
                txid = struct.unpack(">I", data[12:16])[0]
                peers = socket.inet_aton("127.0.0.1") + struct.pack(">H", 6881)
                sock.sendto(struct.pack(">IIIII", 1, txid, 900, 3, 4) + peers, addr)
            except OSError:
                pass

        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("127.0.0.1", 0))
        sock.settimeout(5)
        port = sock.getsockname()[1]
        thread = threading.Thread(target=serve, args=(sock,), daemon=True)
        thread.start()
        try:
            reply = bt.announce(
                f"udp://127.0.0.1:{port}/announce", info_hash, peer_id, 6881, 5000, 100, "started", timeout=5
            )
            thread.join(5)
        finally:
            sock.close()
        self.assertEqual(reply.peers, [("127.0.0.1", 6881)])
        self.assertEqual(reply.interval, 900)
        self.assertEqual(reply.seeders, 4)
        self.assertEqual(reply.leechers, 3)
        packet = seen["announce"]
        self.assertEqual(len(packet), 98)
        self.assertEqual(struct.unpack(">Q", packet[:8])[0], 0x1122334455667788)
        self.assertEqual(packet[16:36], info_hash)
        self.assertEqual(packet[36:56], peer_id)
        self.assertEqual(struct.unpack(">QQQ", packet[56:80]), (100, 5000, 0))
        self.assertEqual(struct.unpack(">I", packet[80:84])[0], 2)  # started
        self.assertEqual(struct.unpack(">H", packet[96:98])[0], 6881)


class TestDownloadEngine(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.save_dir = self.root / "downloads"
        self.state_dir = self.root / "state"
        self.files_data = [os.urandom(40000), os.urandom(25000)]
        self.seeder = FakeSeeder(b"".join(self.files_data), piece_count=4)
        self.seeder.start()
        self.tracker = FakeTracker(("127.0.0.1", self.seeder.port))
        self.torrent_bytes, self.joined = build_torrent(
            self.files_data, announce=f"http://127.0.0.1:{self.tracker.port}/announce"
        )

    def tearDown(self) -> None:
        self.seeder.stop()
        self.tracker.close()
        self._tmp.cleanup()

    def test_full_download_multifile(self) -> None:
        seen: list[str] = []

        def progress(stats: bt.BtStats) -> None:
            seen.append(stats.state)

        stats = bt.download(
            self.torrent_bytes,
            self.save_dir,
            progress=progress,
            state_dir=self.state_dir,
            idle_timeout=20,
        )
        self.assertEqual(stats.state, bt.ST_COMPLETED, stats.error)
        self.assertEqual(stats.percent, 100.0)
        self.assertIn(bt.ST_VERIFYING, seen)
        self.assertIn(bt.ST_DOWNLOADING, seen)
        folder = self.save_dir / "Test Show"
        self.assertEqual((folder / "01.mkv").read_bytes(), self.files_data[0])
        self.assertEqual((folder / "02.mkv").read_bytes(), self.files_data[1])
        self.assertFalse(list(folder.glob("*.downloading")))
        self.assertEqual(stats.output_dir, str(folder))
        self.assertFalse((self.state_dir / f"{stats.info_hash.lower()}.json").exists())
        self.assertGreaterEqual(len(self.seeder.requests), 4)

        detail = torrent.parse_detail(self.torrent_bytes)
        self.assertEqual(
            bt.target_dir(detail, self.save_dir),
            self.save_dir / "Test Show",
        )

    def test_resume_uses_verified_pieces_only(self) -> None:
        detail = torrent.parse_detail(self.torrent_bytes)
        # 先把第 0 块和第 2 块写进目标文件：状态记录写 0、1、2，
        # 其中第 1 块内容被故意写坏——恢复时必须只信哈希对得上的 0、2
        from minxi.core.bt import _Storage

        storage = _Storage(detail, self.save_dir)
        p0 = self.joined[0:PIECE]
        p2 = self.joined[PIECE * 2 : PIECE * 3]
        storage.write_piece(0, p0)
        storage.write_piece(1, b"\x00" * PIECE)  # 坏数据
        storage.write_piece(2, p2)
        storage.close()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        (self.state_dir / f"{detail.info_hash_hex.lower()}.json").write_text(
            json.dumps({"info_hash": detail.info_hash_hex, "have": [0, 1, 2]}), encoding="utf-8"
        )

        stats = bt.download(
            self.torrent_bytes, self.save_dir, state_dir=self.state_dir, idle_timeout=20
        )
        self.assertEqual(stats.state, bt.ST_COMPLETED, stats.error)
        folder = self.save_dir / "Test Show"
        self.assertEqual((folder / "01.mkv").read_bytes(), self.files_data[0])
        self.assertEqual((folder / "02.mkv").read_bytes(), self.files_data[1])
        # 每个块至少被请求一块；已校验的 0、2 不该重下（只检查首块偏移 0 没出现）
        self.assertNotIn(0, self.seeder.requests)

    def test_pause_keeps_partial_and_resume_finishes(self) -> None:
        slow = FakeSeeder(os.urandom(160000), piece_count=10, delay=0.1)
        slow.start()
        try:
            tracker = FakeTracker(("127.0.0.1", slow.port))
            try:
                payload, joined = build_torrent(
                    [joined_part for joined_part in [slow.data[:80000], slow.data[80000:]]],
                    announce=f"http://127.0.0.1:{tracker.port}/announce",
                )
                engine = bt.BtDownloader(
                    payload, self.save_dir, state_dir=self.state_dir, idle_timeout=20
                )
                engine.start()
                deadline = time.time() + 10
                while time.time() < deadline:
                    snap = engine.snapshot()
                    if snap.pieces_done >= 2:
                        break
                    time.sleep(0.01)
                engine.pause()
                final = engine.wait(10)
                self.assertEqual(final.state, bt.ST_PAUSED)
                self.assertGreater(final.pieces_done, 0)
                self.assertLess(final.pieces_done, 10)
                # 暂停时没下载完的文件带 .downloading 后缀
                folder = self.save_dir / "Test Show"
                self.assertTrue(list(folder.glob("*.downloading")))
                detail = torrent.parse_detail(payload)
                state_file = self.state_dir / f"{detail.info_hash_hex.lower()}.json"
                self.assertTrue(state_file.exists())

                stats = bt.download(payload, self.save_dir, state_dir=self.state_dir, idle_timeout=20)
                self.assertEqual(stats.state, bt.ST_COMPLETED, stats.error)
                folder = self.save_dir / detail.name
                self.assertEqual((folder / "01.mkv").read_bytes() + (folder / "02.mkv").read_bytes(), joined)
                self.assertFalse(list(folder.glob("*.downloading")))
            finally:
                tracker.close()
        finally:
            slow.stop()

    def test_single_file_torrent_gets_own_folder(self) -> None:
        seeder = FakeSeeder(self.files_data[0][:35000], piece_count=3)
        seeder.start()
        tracker = FakeTracker(("127.0.0.1", seeder.port))
        try:
            payload, data = build_custom_torrent(
                "Movie.mkv",
                [("Movie.mkv", seeder.data)],
                announce=f"http://127.0.0.1:{tracker.port}/announce",
            )
            stats = bt.download(
                payload, self.save_dir, state_dir=self.state_dir, idle_timeout=20
            )
            self.assertEqual(stats.state, bt.ST_COMPLETED, stats.error)
            detail = torrent.parse_detail(payload)
            folder = self.save_dir / "Movie.mkv"
            self.assertEqual(bt.target_dir(detail, self.save_dir), folder)
            self.assertEqual(stats.output_dir, str(folder))
            self.assertEqual((folder / "Movie.mkv").read_bytes(), data)
            self.assertFalse(list(folder.glob("*.downloading")))
        finally:
            tracker.close()
            seeder.stop()

    def test_downloading_suffix_is_per_file_and_renamed_on_complete(self) -> None:
        from minxi.core.bt import _Storage

        payload, joined = build_custom_torrent(
            "Pack",
            [("01.mkv", b"A" * PIECE), ("02.mkv", b"B" * PIECE)],
        )
        detail = torrent.parse_detail(payload)
        storage = _Storage(detail, self.save_dir)
        try:
            root = self.save_dir / "Pack"
            self.assertTrue(root.is_dir())
            self.assertTrue((root / "01.mkv.downloading").is_file())
            self.assertTrue((root / "02.mkv.downloading").is_file())

            storage.write_piece(0, joined[:PIECE])
            storage.promote_complete({0})
            self.assertTrue((root / "01.mkv").is_file())
            self.assertFalse((root / "01.mkv.downloading").exists())
            self.assertEqual(storage.read_at(0, 4), b"AAAA")
            # 第二个文件还没下完，仍保留 .downloading
            self.assertTrue((root / "02.mkv.downloading").is_file())
            self.assertFalse((root / "02.mkv").exists())

            storage.write_piece(1, joined[PIECE:])
            storage.promote_complete({0, 1})
            self.assertEqual((root / "02.mkv").read_bytes(), b"B" * PIECE)
            self.assertFalse(list(root.glob("*.downloading")))
        finally:
            storage.close()

    def test_rejects_path_traversal(self) -> None:
        info = {
            b"name": b"Evil",
            b"piece length": PIECE,
            b"pieces": hashlib.sha1(b"x" * PIECE).digest(),
            b"files": [{b"length": PIECE, b"path": [b"..", b"escape.mkv"]}],
        }
        payload = benc({b"info": info})
        stats = bt.download(
            payload, self.save_dir, state_dir=self.state_dir, peers=[("127.0.0.1", 1)],
            idle_timeout=2,
        )
        self.assertEqual(stats.state, bt.ST_FAILED)
        self.assertIn("不安全", stats.error)
        self.assertFalse((self.root / "escape.mkv").exists())

    def test_failure_when_no_tracker(self) -> None:
        payload, _data = build_torrent([b"x" * 100])
        stats = bt.download(payload, self.save_dir, state_dir=self.state_dir)
        self.assertEqual(stats.state, bt.ST_FAILED)
        self.assertIn("tracker", stats.error)


class TestPermanentFailure(unittest.TestCase):
    def test_hints(self) -> None:
        self.assertTrue(bt.is_permanent_failure("种子包含不安全的路径：../escape.mkv"))
        self.assertTrue(bt.is_permanent_failure("目标位置已存在同名目录，无法写入文件"))
        self.assertTrue(bt.is_permanent_failure("无法创建保存目录 X"))
        self.assertFalse(bt.is_permanent_failure("超过 60 秒没有收到有效数据（节点过少或资源已失效）"))
        self.assertFalse(bt.is_permanent_failure("下载器内部错误：OSError"))
        self.assertFalse(bt.is_permanent_failure(""))
        self.assertFalse(bt.is_permanent_failure(None))


if __name__ == "__main__":
    unittest.main()
