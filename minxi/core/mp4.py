"""MP4（ISO BMFF / QuickTime）容器解析：只读出轨道表，判断里面有没有内嵌字幕。

和 ``mkv.py`` 一样是**零依赖的纯标准库解析**，不调用 ffprobe：MP4 的文件结构是
一层套一层的 box（4 字节长度 + 4 字节类型），轨道信息全在 ``moov/trak`` 里。
``moov`` 可能在文件头，也可能在几十 GB 的 ``mdat`` 之后——按 box 长度直接
``seek`` 跳过，所以只读头部或尾部几十 KB，几百集也是秒级。

读出每条轨道的：类型（视频 / 音频 / 字幕）、编码格式（stsd 里的 fourcc）、
语言（mdhd 的 ISO 639-2 打包码 + elng 的 BCP 47）、标题（udta / ilst ©nam，
没有就用 hdlr 里的轨道名）以及是否启用。

MP4 与 MKV 的差别：
* 没有强制的「默认轨」旗标：这里把每类轨道（视频 / 音频 / 字幕）里**第一条
  启用的轨道**记为 default，和播放器的默认选择一致。
* 没有 forced 旗标：标题或轨道名里写明 ``Forced`` / ``强制`` 的按强制字幕算。
* 章节也可能存成 ``text`` 轨：被 ``tref/chap`` 引用的轨道是章节，不是字幕，
  解析时排除掉。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import BinaryIO, Iterator

from .mkv import TRACK_AUDIO, TRACK_SUBTITLE, TRACK_VIDEO, MkvInfo, Track

# ------------------------------------------------------------------ box 常量

# 顶层可能出现的 box 类型（用来区分「不是 MP4」和「MP4 但结构坏了」）
_TOP_BOXES = frozenset({
    b"ftyp", b"styp", b"moov", b"mdat", b"free", b"skip", b"wide",
    b"pdin", b"sidx", b"moof", b"meta", b"uuid", b"junk",
})

# 轨道类型（mdia/hdlr 的 handler_type）
_HANDLER_VIDEO = frozenset({"vide"})
_HANDLER_AUDIO = frozenset({"soun"})
_HANDLER_SUBTITLE = frozenset({"sbtl", "subt", "text", "clcp", "subp"})

# stsd 的样本格式（fourcc）：handler 没写或认不出来时靠它兜底判断轨道类型
_FORMAT_VIDEO = frozenset({
    "avc1", "avc2", "avc3", "avc4", "hvc1", "hev1", "hvt1", "lhv1",
    "vp08", "vp09", "av01", "mp4v", "mjpa", "mjpb", "jpeg", "png ",
    "apch", "apcn", "apcs", "apco", "ap4h", "ap4x", "dvh1", "dvhe",
    "dvc ", "dvcp", "s263", "h263",
})
_FORMAT_AUDIO = frozenset({
    "mp4a", "ac-3", "ec-3", "ac3 ", "eac3", "Opus", "opus", "fLaC", "flac",
    "alac", "sowt", "twos", "lpcm", "in24", "in32", "fl32", "fl64",
    "raw ", "ulaw", "alaw", "samr", "sawb", "sevc", "sqcp", "ssmv",
    "dtsc", "dtsh", "dtsl", "dtse", "mlpa", ".mp3", "mp3 ", "mp3f",
    "mha1", "mhm1", "ac-4", "iamf",
})
_FORMAT_SUBTITLE = frozenset({
    "tx3g", "text", "sbtl", "subp", "stpp", "wvtt", "c608", "c708", "mp4s",
})

# fourcc → 人看的编码名（与 mkv.Track.codec_label 的输出风格保持一致）
_CODEC_LABELS = {
    # 字幕
    "tx3g": "mov_text",
    "text": "QT Text",
    "sbtl": "QT Subtitle",
    "subp": "subp",
    "stpp": "TTML",
    "wvtt": "WebVTT",
    "c608": "CEA-608",
    "c708": "CEA-708",
    "mp4s": "MP4S",
    # 视频
    "avc1": "H.264", "avc2": "H.264", "avc3": "H.264", "avc4": "H.264",
    "hvc1": "HEVC", "hev1": "HEVC", "hvt1": "HEVC", "lhv1": "HEVC",
    "vp08": "VP8", "vp09": "VP9", "av01": "AV1", "mp4v": "MPEG-4",
    "dvh1": "Dolby Vision", "dvhe": "Dolby Vision",
    # 音频
    "mp4a": "AAC", "ac-3": "AC-3", "ac3 ": "AC-3", "ec-3": "E-AC-3",
    "eac3": "E-AC-3", "Opus": "Opus", "opus": "Opus", "fLaC": "FLAC",
    "flac": "FLAC", "alac": "ALAC", "dtsc": "DTS", "dtsh": "DTS-HD",
    "dtsl": "DTS-HD", "dtse": "DTS Express", "mlpa": "TrueHD",
    "sowt": "PCM", "twos": "PCM", "lpcm": "PCM", "in24": "PCM",
    "in32": "PCM", "fl32": "PCM", "fl64": "PCM", "raw ": "PCM",
    ".mp3": "MP3", "mp3 ": "MP3", "mp3f": "MP3",
}

# 不同封装器给的通用 handler 名，不代表用户起的轨道名，忽略掉
_GENERIC_HANDLERS = frozenset({
    "videohandler", "soundhandler", "subtitlehandler", "texthandler",
    "core media video", "core media audio", "core media text",
    "quicktime video handler", "quicktime audio handler", "quicktime subtitle handler",
    "alias data handler", "datahandler", "hint handler", "timecode handler",
    "timecode media handler", "tmcd handler", "iso media handler", "mp4 handler",
    "gpac iso video handler", "gpac iso audio handler", "gpac iso subtitle handler",
    "gpac timed text handler", "l-smash video handler", "l-smash audio handler",
    "l-smash subtitle handler", "vide", "soun", "subt", "sbtl", "text",
})

# QuickTime 的旧式 Macintosh 语言码（mdhd 的 language < 0x400 时是它，不是 ISO 639-2）
_MAC_LANG = {
    0: "eng", 1: "fra", 2: "deu", 3: "ita", 4: "nld", 5: "swe", 6: "spa",
    7: "dan", 8: "por", 9: "nor", 10: "heb", 11: "jpn", 12: "ara", 13: "fin",
    14: "ell", 15: "isl", 16: "mlt", 17: "tur", 18: "hrv", 19: "zho",
    20: "urd", 21: "hin", 22: "tha", 23: "kor", 24: "lit", 25: "pol",
    26: "hun", 27: "est", 28: "lav", 29: "sme", 30: "fao", 31: "fas",
    32: "rus", 33: "zh-Hans", 34: "zh-Hant",
}

_FORCED_RE = re.compile(r"(?<![a-z])forced(?![a-z])|强制|強制", re.IGNORECASE)
_HANDLER_TYPES = ("vide", "soun", "sbtl", "subt", "text", "clcp", "subp")
_META_CHILD_TYPES = (b"hdlr", b"ilst", b"mhdr", b"keys", b"free", b"uuid")

_MAX_FIELD = 1 << 20  # 单个字段最多读 1 MB，防损坏文件报天文数字


class _BoxError(Exception):
    """容器结构异常，消息可直接展示给用户。"""


# ------------------------------------------------------------------ 基础读取


def _clean_text(text: str) -> str:
    """去掉 NUL 与控制字符，压掉首尾空白。"""
    cleaned = "".join(ch for ch in text if ch == " " or ch.isprintable())
    return cleaned.strip()


def _read(handle: BinaryIO, start: int, end: int, limit: int = _MAX_FIELD) -> bytes:
    length = min(max(0, end - start), limit)
    handle.seek(start)
    return handle.read(length)


def _box_header(handle: BinaryIO, limit: int) -> tuple[bytes, int, int, int] | None:
    """读一个 box 头，返回 ``(type, payload_start, box_end, box_start)``。

    文件/父容器到头返回 None。长度字段异常或超出边界时抛 ``_BoxError``，
    调用方转成 ``Mp4Info.error``，不向上抛。
    """
    start = handle.tell()
    if start >= limit:
        return None
    if limit - start < 8:
        raise _BoxError("MP4 结构不完整（box 头被截断，文件可能未下载完整）")
    head = handle.read(8)
    size = int.from_bytes(head[:4], "big")
    box_type = head[4:8]
    header = 8
    if size == 1:
        ext = handle.read(8)
        if len(ext) < 8:
            raise _BoxError("MP4 结构不完整（扩展长度被截断）")
        size = int.from_bytes(ext, "big")
        header = 16
    elif size == 0:
        # 长度 0 表示一直延伸到文件/父容器末尾
        size = limit - start
    if size < header:
        raise _BoxError("MP4 结构损坏（box 长度小于头部）")
    end = start + size
    if end > limit:
        raise _BoxError("MP4 结构不完整（box 超出文件范围，文件可能未下载完整）")
    return box_type, start + header, end, start


def _boxes(handle: BinaryIO, start: int, end: int) -> Iterator[tuple[bytes, int, int]]:
    """遍历 ``[start, end)`` 里的直接子 box，产出 ``(type, payload_start, box_end)``。"""
    pos = start
    while pos < end:
        handle.seek(pos)
        header = _box_header(handle, end)
        if header is None:
            break
        box_type, payload, box_end, _ = header
        yield box_type, payload, box_end
        pos = box_end


def _mem_boxes(buf: bytes) -> Iterator[tuple[bytes, bytes]]:
    """在内存字节串里遍历子 box，产出 ``(type, payload)``；结构不对就停。"""
    pos = 0
    total = len(buf)
    while pos + 8 <= total:
        size = int.from_bytes(buf[pos : pos + 4], "big")
        box_type = buf[pos + 4 : pos + 8]
        header = 8
        if size == 1:
            if pos + 16 > total:
                break
            size = int.from_bytes(buf[pos + 8 : pos + 16], "big")
            header = 16
        elif size == 0:
            size = total - pos
        if size < header or pos + size > total:
            break
        yield box_type, buf[pos + header : pos + size]
        pos += size


# ------------------------------------------------------------------ 字段解码


def _decode_tkhd(data: bytes) -> tuple[int, int, bool]:
    """返回 ``(track_ID, alternate_group, enabled)``。"""
    if len(data) < 4:
        return 0, 0, True
    version = data[0]
    flags = int.from_bytes(data[1:4], "big")
    enabled = bool(flags & 0x01)  # track_enabled
    if version == 1:
        if len(data) < 48:
            return 0, 0, enabled
        track_id = int.from_bytes(data[20:24], "big")
        alt_group = int.from_bytes(data[46:48], "big")
    else:
        if len(data) < 36:
            return 0, 0, enabled
        track_id = int.from_bytes(data[12:16], "big")
        alt_group = int.from_bytes(data[34:36], "big")
    return track_id, alt_group, enabled


def _decode_mdhd_lang(data: bytes) -> str:
    """mdhd 的语言字段 → ISO 639-2 / 旧式 Mac 码映射后的语言标记。"""
    if len(data) < 22:
        return ""
    offset = 20 if data[0] == 0 else 32
    if len(data) < offset + 2:
        return ""
    value = int.from_bytes(data[offset : offset + 2], "big") & 0x7FFF
    if value == 0:
        return ""
    if value < 0x400:
        return _MAC_LANG.get(value, "")
    chars = ((value >> 10) & 0x1F, (value >> 5) & 0x1F, value & 0x1F)
    if any(not 1 <= ch <= 26 for ch in chars):
        return ""
    return "".join(chr(0x60 + ch) for ch in chars)


def _decode_elng(data: bytes) -> str:
    """elng（扩展语言）是 FullBox，内容为以 NUL 结尾的 BCP 47 字符串。"""
    if len(data) < 5:
        return ""
    raw = data[4:].split(b"\x00", 1)[0]
    return _clean_text(raw.decode("utf-8", "replace"))


def _decode_hdlr(data: bytes) -> tuple[str, str]:
    """返回 ``(handler_type, 轨道名)``；通用占位名（SubtitleHandler 等）清成空串。"""
    if len(data) < 12:
        return "", ""
    handler = data[8:12].decode("latin-1").strip("\x00 ")
    if handler not in _HANDLER_TYPES:
        # 其它类型（meta / hint / tmcd / auxv …）也原样返回，交给分类逻辑忽略
        handler = "".join(ch for ch in handler if ch.isprintable())
    name = ""
    raw = data[24:]
    if raw:
        first = raw[0]
        # QuickTime 有时写 Pascal 字符串（首字节长度），ISO 写 NUL 结尾的 UTF-8
        if 1 <= first <= len(raw) - 1 and not any(raw[1 + first :]):
            name = raw[1 : 1 + first].decode("utf-8", "replace")
        else:
            name = raw.split(b"\x00", 1)[0].decode("utf-8", "replace")
        name = _clean_text(name)
    if name.casefold() in _GENERIC_HANDLERS:
        name = ""
    return handler, name


def _decode_stsd_format(data: bytes) -> str:
    """stsd 里第一条样本条目的 fourcc。样本条目本身也是 box（size + type）。"""
    if len(data) < 16:
        return ""
    count = int.from_bytes(data[4:8], "big")
    if count <= 0:
        return ""
    pos = 8
    if pos + 8 > len(data):
        return ""
    # size=1 时 fourcc 仍紧跟在前 4 字节长度后面，扩展的 8 字节长度排在 fourcc 之后
    fourcc = data[pos + 4 : pos + 8]
    return fourcc.decode("latin-1").strip("\x00 ")


def _parse_udta_title(data: bytes) -> str:
    """从 udta 里找轨道标题：``udta/name`` 或 ``udta/meta/ilst/©nam/data``。"""
    title = ""
    for box_type, payload in _mem_boxes(data):
        if box_type == b"name":
            title = _clean_text(payload.decode("utf-8", "replace"))
            if title:
                return title
        elif box_type == b"\xa9nam":
            title = _ilst_title(payload)
            if title:
                return title
        elif box_type == b"meta":
            title = _meta_title(payload)
            if title:
                return title
    return ""


def _meta_title(payload: bytes) -> str:
    if len(payload) < 8:
        return ""
    # ISO 的 meta 是 FullBox（前面多 4 字节 version/flags），QuickTime 的 meta 不是
    if len(payload) >= 12 and payload[8:12] in _META_CHILD_TYPES:
        inner = payload[4:]
    elif payload[4:8] in _META_CHILD_TYPES:
        inner = payload
    else:
        inner = payload[4:]
    for box_type, child in _mem_boxes(inner):
        if box_type == b"ilst":
            for item_type, item in _mem_boxes(child):
                if item_type == b"\xa9nam":
                    title = _ilst_title(item)
                    if title:
                        return title
        elif box_type == b"\xa9nam":
            title = _ilst_title(child)
            if title:
                return title
    return ""


def _ilst_title(payload: bytes) -> str:
    """ilst 的 ©nam 里面是 data box：8 字节类型/区域标识后跟 UTF-8 文本。"""
    for box_type, child in _mem_boxes(payload):
        if box_type != b"data":
            continue
        raw = child[8:] if len(child) >= 8 else child
        text = _clean_text(raw.decode("utf-8", "replace"))
        if text:
            return text
    return ""


# ------------------------------------------------------------------ 轨道表


def _classify_track(handler: str, fourcc: str) -> int | None:
    """handler 优先，认不出来再看样本格式；都不是媒体轨返回 None。"""
    key = handler.strip().lower()
    if key in _HANDLER_SUBTITLE:
        return TRACK_SUBTITLE
    if key in _HANDLER_AUDIO:
        return TRACK_AUDIO
    if key in _HANDLER_VIDEO:
        return TRACK_VIDEO
    if fourcc in _FORMAT_SUBTITLE:
        return TRACK_SUBTITLE
    if fourcc in _FORMAT_AUDIO:
        return TRACK_AUDIO
    if fourcc in _FORMAT_VIDEO:
        return TRACK_VIDEO
    return None


def _codec_label(fourcc: str) -> str:
    if not fourcc:
        return ""
    return _CODEC_LABELS.get(fourcc, fourcc)


def _parse_stbl_fourcc(handle: BinaryIO, start: int, end: int) -> str:
    """在 minf 里找 stbl/stsd，返回第一条样本格式。"""
    for btype, payload, box_end in _boxes(handle, start, end):
        if btype != b"stbl":
            continue
        for inner_type, inner_payload, inner_end in _boxes(handle, payload, box_end):
            if inner_type == b"stsd":
                return _decode_stsd_format(_read(handle, inner_payload, inner_end, 65536))
    return ""


@dataclass
class _RawTrack:
    """解析过程中的临时轨道字段（默认轨要等全部轨道读完再定）。"""

    track_id: int = 0
    enabled: bool = True
    handler: str = ""
    handler_name: str = ""
    title: str = ""
    language: str = ""
    elng: str = ""
    fourcc: str = ""
    refs: set[int] | None = None


def _scan_mdia(handle: BinaryIO, start: int, end: int, raw: _RawTrack) -> None:
    for btype, payload, box_end in _boxes(handle, start, end):
        if btype == b"mdhd":
            lang = _decode_mdhd_lang(_read(handle, payload, box_end, 128))
            if lang:
                raw.language = lang
        elif btype == b"elng":
            elng = _decode_elng(_read(handle, payload, box_end, 256))
            if elng:
                raw.elng = elng
        elif btype == b"hdlr":
            handler, name = _decode_hdlr(_read(handle, payload, box_end, 4096))
            if handler:
                raw.handler = handler
            if name:
                raw.handler_name = name
        elif btype == b"minf":
            fourcc = _parse_stbl_fourcc(handle, payload, box_end)
            if fourcc:
                raw.fourcc = fourcc
        elif btype == b"udta":
            title = _parse_udta_title(_read(handle, payload, box_end))
            if title:
                raw.title = title


def _parse_trak(handle: BinaryIO, start: int, end: int) -> _RawTrack:
    raw = _RawTrack(refs=set())
    for btype, payload, box_end in _boxes(handle, start, end):
        if btype == b"tkhd":
            track_id, _alt_group, enabled = _decode_tkhd(_read(handle, payload, box_end, 256))
            raw.track_id = track_id
            raw.enabled = enabled
        elif btype == b"mdia":
            _scan_mdia(handle, payload, box_end, raw)
        elif btype == b"udta":
            title = _parse_udta_title(_read(handle, payload, box_end))
            if title:
                raw.title = title
        elif btype == b"tref":
            data = _read(handle, payload, box_end, 65536)
            for ref_type, ref_payload in _mem_boxes(data):
                if ref_type != b"chap":
                    continue
                for index in range(0, len(ref_payload) - 3, 4):
                    raw.refs.add(int.from_bytes(ref_payload[index : index + 4], "big"))
    return raw


def _parse_moov(handle: BinaryIO, start: int, end: int) -> list[Track]:
    raw_tracks: list[_RawTrack] = []
    chapter_ids: set[int] = set()
    for btype, payload, box_end in _boxes(handle, start, end):
        if btype != b"trak":
            continue
        try:
            raw = _parse_trak(handle, payload, box_end)
        except _BoxError:
            continue  # 坏掉的单条轨道跳过，不拖累整部片子
        raw_tracks.append(raw)
        chapter_ids.update(raw.refs or ())

    # 第一遍定类型（章节轨可能是 text handler，先按类型挑出来，再凭 chap 引用排除）
    pending: list[tuple[_RawTrack, int]] = []
    for raw in raw_tracks:
        if raw.track_id and raw.track_id in chapter_ids:
            continue
        track_type = _classify_track(raw.handler, raw.fourcc)
        if track_type is None:
            continue
        pending.append((raw, track_type))

    tracks: list[Track] = []
    seen_types: set[int] = set()
    for index, (raw, track_type) in enumerate(pending, 1):
        name = raw.title or raw.handler_name
        language = raw.elng or raw.language
        default = raw.enabled and track_type not in seen_types
        if default:
            seen_types.add(track_type)
        tracks.append(
            Track(
                number=raw.track_id or index,
                type=track_type,
                codec=_codec_label(raw.fourcc),
                name=name,
                language=language,
                default=default,
                forced=bool(_FORCED_RE.search(name)),
                enabled=raw.enabled,
            )
        )
    return tracks


def _read_tracks(handle: BinaryIO, total: int) -> list[Track]:
    if total < 8:
        raise _BoxError("不是 MP4 容器")
    handle.seek(0)
    head = handle.read(8)
    first_type = head[4:8]
    if first_type not in _TOP_BOXES:
        raise _BoxError("不是 MP4 容器")

    pos = 0
    while pos < total:
        handle.seek(pos)
        header = _box_header(handle, total)
        if header is None:
            break
        box_type, payload, box_end, _ = header
        if box_type == b"moov":
            try:
                return _parse_moov(handle, payload, box_end)
            except _BoxError as exc:
                raise _BoxError(f"MP4 结构不完整：{exc}") from exc
        pos = box_end
    raise _BoxError("文件里没有找到 moov 轨道表")


# ------------------------------------------------------------------ 对外接口


@dataclass
class Mp4Info(MkvInfo):
    """一个 MP4 的轨道全貌；字段与 ``MkvInfo`` 相同，上层可以一套代码处理两种容器。"""


def read_info(path: str | Path) -> Mp4Info:
    """读一个 MP4 / M4V / MOV 的轨道表。任何异常都收进 ``Mp4Info.error``，不向上抛。"""
    file_path = Path(path)
    info = Mp4Info(path=file_path)
    try:
        with file_path.open("rb") as handle:
            total = os.fstat(handle.fileno()).st_size
            info.tracks = _read_tracks(handle, total)
    except _BoxError as exc:
        info.error = str(exc)
    except OSError as exc:
        info.error = f"读取失败：{exc.strerror or exc}"
    return info


def has_embedded_subtitle(path: str | Path) -> bool:
    """只有一个问题要回答时的快捷方式。"""
    return read_info(path).has_subtitle
