"""种子文件（.torrent）解析：只为了看清「里面到底有没有字幕」。

字幕补齐的 BT 路线上，资源标题写着「简繁日双语外挂」也可能只是压制组的
宣传语。真正可靠的证据是种子里的文件清单——有几十个 ``.ass`` 才叫有外挂字幕。
所以这里自己实现 bencode 解码（标准库不带，也不想为几十行引入依赖），
拿到文件列表就够了：不解压、不连 tracker、不下载任何内容。

解析只做「读」：任何结构异常都转成 ``TorrentError``，由上层提示用户
「种子文件损坏」，而不是让界面崩在某个下标越界上。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path

from .subcheck import EXTERNAL_EXTS

# 单个种子的嵌套层数上限。正常种子不超过 5 层，超过基本是坏文件或恶意构造。
_MAX_DEPTH = 32

# 群晖等工具会在种子里塞占位文件，别把它们当成真文件念给用户
_PADDING = "_____padding_file_"


class TorrentError(ValueError):
    """种子解析失败，消息可直接展示给用户。"""


def _decode(
    data: bytes, index: int, depth: int = 0, spans: dict[str, tuple[int, int]] | None = None
) -> tuple[object, int]:
    """解码一个 bencode 值。

    ``spans`` 只给内部用：顺手记下顶层 ``info`` 值在原始字节里的起止位置，
    info_hash 必须按原始字节算 SHA1——重新编码有可能和原种子字节不一致。
    """
    if depth > _MAX_DEPTH:
        raise TorrentError("种子嵌套层数异常")
    if index >= len(data):
        raise TorrentError("种子内容意外结束")

    tag = data[index : index + 1]
    if tag == b"i":
        end = data.find(b"e", index)
        if end < 0:
            raise TorrentError("整数缺少结束符")
        try:
            return int(data[index + 1 : end]), end + 1
        except ValueError as exc:
            raise TorrentError("整数格式错误") from exc

    if tag == b"l":
        items: list[object] = []
        index += 1
        while True:
            if index >= len(data):
                raise TorrentError("列表缺少结束符")
            if data[index : index + 1] == b"e":
                return items, index + 1
            value, index = _decode(data, index, depth + 1, spans)
            items.append(value)

    if tag == b"d":
        mapping: dict[bytes, object] = {}
        index += 1
        while True:
            if index >= len(data):
                raise TorrentError("字典缺少结束符")
            if data[index : index + 1] == b"e":
                return mapping, index + 1
            key, index = _decode(data, index, depth + 1, spans)
            if not isinstance(key, bytes):
                raise TorrentError("字典的键不是字符串")
            value_start = index
            value, index = _decode(data, index, depth + 1, spans)
            if spans is not None and depth == 0 and key == b"info":
                spans["info"] = (value_start, index)
            mapping[key] = value

    if tag.isdigit():
        colon = data.find(b":", index)
        if colon < 0:
            raise TorrentError("字符串缺少长度分隔符")
        try:
            length = int(data[index:colon])
        except ValueError as exc:
            raise TorrentError("字符串长度格式错误") from exc
        start = colon + 1
        end = start + length
        if length < 0 or end > len(data):
            raise TorrentError("字符串长度超出文件范围")
        return data[start:end], end

    raise TorrentError(f"无法识别的内容：{tag!r}")


def _encode(value: object) -> bytes:
    if isinstance(value, int):
        return b"i%de" % value
    if isinstance(value, bytes):
        return b"%d:%s" % (len(value), value)
    if isinstance(value, str):
        raw = value.encode("utf-8")
        return b"%d:%s" % (len(raw), raw)
    if isinstance(value, list):
        return b"l" + b"".join(_encode(item) for item in value) + b"e"
    if isinstance(value, dict):
        body = b"".join(
            _encode(key) + _encode(item)
            for key, item in sorted(value.items(), key=lambda kv: kv[0])
        )
        return b"d" + body + b"e"
    raise TorrentError(f"无法编码的类型：{type(value).__name__}")


def _text(raw: object) -> str:
    if isinstance(raw, bytes):
        return raw.decode("utf-8", "replace")
    return "" if raw is None else str(raw)


@dataclass(frozen=True)
class TorrentFile:
    """种子里的一个文件。``path`` 是相对根目录的路径，用 ``/`` 连接。"""

    path: str
    size: int = 0

    @property
    def suffix(self) -> str:
        return Path(self.path).suffix.lower()

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[-1]


@dataclass
class TorrentMeta:
    name: str = ""
    files: list[TorrentFile] = field(default_factory=list)
    announce: str = ""
    comment: str = ""
    created_by: str = ""
    info_hash: str = ""

    # ---------------------------------------------------------------- 统计

    @property
    def total_size(self) -> int:
        return sum(item.size for item in self.files)

    @property
    def size_text(self) -> str:
        """给界面看的体积。超过 1 GB 用 GB，免得「15.6 GB」写成 16000 MB。"""
        total = float(self.total_size)
        for unit in ("B", "KB", "MB", "GB"):
            if total < 1024 or unit == "GB":
                if unit == "B":
                    return f"{int(total)} B"
                return f"{total:.1f} {unit}"
            total /= 1024
        return f"{total:.1f} GB"

    def subtitle_files(self, exts: tuple[str, ...] = EXTERNAL_EXTS) -> list[TorrentFile]:
        """种子里的外挂字幕文件。这一条才是「有没有外挂」的硬证据。"""
        return [item for item in self.files if item.suffix in exts]

    def subtitle_summary(self) -> str:
        """一句话说明字幕情况，用于结果列表的备注列。"""
        subs = self.subtitle_files()
        if not subs:
            return "种子里没有外挂字幕"
        kinds: dict[str, int] = {}
        for item in subs:
            kinds[item.suffix.lstrip(".").upper()] = kinds.get(item.suffix.lstrip(".").upper(), 0) + 1
        detail = " / ".join(f"{ext} {count}" for ext, count in sorted(kinds.items()))
        return f"含 {len(subs)} 个字幕文件（{detail}）"

    def describe(self, limit: int = 12) -> str:
        """tooltip / 终端用：文件名 + 体积，外加字幕清单。"""
        lines = [f"{self.name or '（未命名种子）'} · {len(self.files)} 个文件 · {self.size_text}"]
        subs = self.subtitle_files()
        if subs:
            lines.append(f"外挂字幕 {len(subs)} 个：")
            lines.extend(f"  {item.path}" for item in subs[:limit])
            if len(subs) > limit:
                lines.append(f"  ... 其余 {len(subs) - limit} 个")
        else:
            lines.append("种子里没有 .ass/.srt 等外挂字幕")
        return "\n".join(lines)


def parse(data: bytes) -> TorrentMeta:
    """解析种子字节。结构不对就抛 ``TorrentError``。"""
    if not data:
        raise TorrentError("种子内容为空")
    root, _index = _decode(data, 0)
    if not isinstance(root, dict):
        raise TorrentError("种子根节点不是字典")

    info = root.get(b"info")
    if not isinstance(info, dict):
        raise TorrentError("种子缺少 info 段")

    name = _text(info.get(b"name.utf-8") or info.get(b"name"))
    files: list[TorrentFile] = []

    entries = info.get(b"files")
    if isinstance(entries, list):
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            parts = entry.get(b"path.utf-8") or entry.get(b"path")
            if not isinstance(parts, list):
                continue
            path = "/".join(_text(part) for part in parts if isinstance(part, bytes))
            if not path or _PADDING in path:
                continue
            length = entry.get(b"length")
            size = length if isinstance(length, int) else 0
            files.append(TorrentFile(path=path, size=size))
    else:
        # 单文件种子：文件名就在 info.name 里
        length = info.get(b"length")
        if name:
            files.append(TorrentFile(path=name, size=length if isinstance(length, int) else 0))

    try:
        digest = hashlib.sha1(_encode(info)).hexdigest().upper()
    except TorrentError:
        digest = ""

    return TorrentMeta(
        name=name,
        files=files,
        announce=_text(root.get(b"announce")),
        comment=_text(root.get(b"comment") or root.get(b"comment.utf-8")),
        created_by=_text(root.get(b"created by")),
        info_hash=digest,
    )


def read(path: str | Path) -> TorrentMeta:
    """读一个本地 .torrent。"""
    target = Path(path).expanduser()
    try:
        data = target.read_bytes()
    except OSError as exc:
        raise TorrentError(f"读不到种子文件：{exc}") from exc
    return parse(data)


# ---------------------------------------------------------------- 完整种子（BT 下载用）

# 有些客户端用 attr=p 标出填充文件（BEP 47），bencode 种子里的 padding 名也按填充处理
_PAD_ATTR = b"p"


def bdecode(data: bytes) -> object:
    """公开的 bencode 解码入口（tracker 响应等）。"""
    value, _index = _decode(data, 0)
    return value


def bencode(value: object) -> bytes:
    """公开的 bencode 编码入口。"""
    return _encode(value)


@dataclass(frozen=True)
class TorrentEntry:
    """完整种子里的一个文件：带相对路径、大小和在拼接数据流里的起始偏移。"""

    path: str
    size: int
    offset: int
    index: int
    pad: bool = False

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[-1]


@dataclass
class TorrentDetail:
    """BT 下载器需要的全部种子信息：分片哈希、文件布局、tracker 列表。"""

    name: str
    info_hash: bytes
    piece_length: int
    piece_hashes: list[bytes]
    files: list[TorrentEntry]
    announce: str = ""
    trackers: list[str] = field(default_factory=list)
    comment: str = ""
    created_by: str = ""
    private: bool = False

    @property
    def info_hash_hex(self) -> str:
        return self.info_hash.hex().upper()

    @property
    def total_size(self) -> int:
        return sum(item.size for item in self.files)

    @property
    def piece_count(self) -> int:
        return len(self.piece_hashes)

    @property
    def size_text(self) -> str:
        total = float(self.total_size)
        for unit in ("B", "KB", "MB", "GB"):
            if total < 1024 or unit == "GB":
                if unit == "B":
                    return f"{int(total)} B"
                return f"{total:.1f} {unit}"
            total /= 1024
        return f"{total:.1f} GB"

    def piece_size(self, index: int) -> int:
        """第 index 块的实际长度（最后一块通常短一些）。"""
        if index < 0 or index >= len(self.piece_hashes):
            raise IndexError(index)
        if index == len(self.piece_hashes) - 1:
            tail = self.total_size - self.piece_length * index
            return tail if 0 < tail <= self.piece_length else self.piece_length
        return self.piece_length

    @property
    def single_file(self) -> bool:
        return len(self.files) == 1 and self.files[0].path == self.name

    def data_files(self) -> list[TorrentEntry]:
        return [item for item in self.files if not item.pad]


def _is_pad_entry(entry: dict, path: str) -> bool:
    attr = entry.get(b"attr")
    if isinstance(attr, bytes) and _PAD_ATTR in attr:
        return True
    return _PADDING in path


def parse_detail(data: bytes) -> TorrentDetail:
    """解析完整种子，供内置 BT 下载器使用。任何结构异常都抛 ``TorrentError``。"""
    if not data:
        raise TorrentError("种子内容为空")
    spans: dict[str, tuple[int, int]] = {}
    root, _index = _decode(data, 0, 0, spans)
    if not isinstance(root, dict):
        raise TorrentError("种子根节点不是字典")
    info = root.get(b"info")
    if not isinstance(info, dict):
        raise TorrentError("种子缺少 info 段")
    span = spans.get("info")
    if span is None:
        raise TorrentError("无法定位 info 段，算不出 info_hash")
    info_hash = hashlib.sha1(data[span[0] : span[1]]).digest()

    piece_length = info.get(b"piece length")
    if not isinstance(piece_length, int) or piece_length <= 0:
        raise TorrentError("种子缺少有效的 piece length")
    pieces_raw = info.get(b"pieces")
    if not isinstance(pieces_raw, bytes) or not pieces_raw or len(pieces_raw) % 20:
        raise TorrentError("种子的 pieces 字段缺失或长度不是 20 的倍数")
    piece_hashes = [pieces_raw[i : i + 20] for i in range(0, len(pieces_raw), 20)]

    name = _text(info.get(b"name.utf-8") or info.get(b"name"))
    entries: list[TorrentEntry] = []
    offset = 0
    listed = info.get(b"files")
    if isinstance(listed, list):
        for raw in listed:
            if not isinstance(raw, dict):
                continue
            length = raw.get(b"length")
            if not isinstance(length, int) or length < 0:
                continue
            parts = raw.get(b"path.utf-8") or raw.get(b"path")
            if not isinstance(parts, list):
                continue
            path = "/".join(_text(part) for part in parts if isinstance(part, bytes))
            if not path:
                continue
            entries.append(
                TorrentEntry(
                    path=path,
                    size=length,
                    offset=offset,
                    index=len(entries),
                    pad=_is_pad_entry(raw, path),
                )
            )
            offset += length
    else:
        length = info.get(b"length")
        if not isinstance(length, int) or length < 0 or not name:
            raise TorrentError("单文件种子缺少 length 或 name")
        entries.append(TorrentEntry(path=name, size=length, offset=0, index=0))
        offset = length

    if not entries or offset <= 0:
        raise TorrentError("种子里没有有效文件")
    if not name:
        name = entries[0].path.split("/", 1)[0]
    expected = (offset + piece_length - 1) // piece_length
    if expected != len(piece_hashes):
        raise TorrentError(
            f"种子分片数不符：按文件大小应为 {expected} 块，pieces 里却有 {len(piece_hashes)} 块"
        )

    trackers: list[str] = []
    announce = _text(root.get(b"announce")).strip()
    if announce:
        trackers.append(announce)
    tiers = root.get(b"announce-list")
    if isinstance(tiers, list):
        for tier in tiers:
            if isinstance(tier, list):
                for item in tier:
                    url = _text(item).strip()
                    if url and url not in trackers:
                        trackers.append(url)
    for url in list(trackers):
        scheme = url.split(":", 1)[0].lower()
        if scheme not in ("http", "https", "udp"):
            trackers.remove(url)
    trackers = [url for url in trackers if url.startswith(("http://", "https://", "udp://"))]

    return TorrentDetail(
        name=name,
        info_hash=info_hash,
        piece_length=piece_length,
        piece_hashes=piece_hashes,
        files=entries,
        announce=announce,
        trackers=trackers,
        comment=_text(root.get(b"comment") or root.get(b"comment.utf-8")),
        created_by=_text(root.get(b"created by")),
        private=bool(info.get(b"private")),
    )


def read_detail(path: str | Path) -> TorrentDetail:
    target = Path(path).expanduser()
    try:
        data = target.read_bytes()
    except OSError as exc:
        raise TorrentError(f"读不到种子文件：{exc}") from exc
    return parse_detail(data)
