"""测试用：手工拼一个最小可用的 Matroska 文件。

不拿真片子当样本——几百 MB 的二进制不该进版本库，也不该让测试依赖 ffmpeg。
这里按 EBML 规范拼出「头 + 段 + 轨道表 + 一团 Cluster 垃圾」，只保留
``mkv.py`` 真正要读的那几个元素。长度故意用 EBML 变长整数写成不同宽度，
顺带把变长整数的解析也一起测了。
"""

from __future__ import annotations

ID_EBML_HEADER = b"\x1a\x45\xdf\xa3"
ID_SEGMENT = b"\x18\x53\x80\x67"
ID_TRACKS = b"\x16\x54\xae\x6b"
ID_TRACK_ENTRY = b"\xae"
ID_CLUSTER = b"\x1f\x43\xb6\x75"
ID_VOID = b"\xec"

TRACK_NUMBER = b"\xd7"
TRACK_TYPE = b"\x83"
CODEC_ID = b"\x86"
TRACK_NAME = b"\x53\x6e"
LANGUAGE = b"\x22\xb5\x9c"
LANGUAGE_IETF = b"\x22\xb5\x9d"
FLAG_DEFAULT = b"\x88"
FLAG_FORCED = b"\x55\xaa"


def vint(value: int, *, width: int | None = None) -> bytes:
    """EBML 变长整数。width 不给就取能装下的最短宽度。"""
    size = width
    if size is None:
        size = 1
        while value >= (1 << (7 * size)) - 1:
            size += 1
    raw = bytearray((value >> (8 * (size - 1 - index))) & 0xFF for index in range(size))
    raw[0] |= 0x80 >> (size - 1)
    return bytes(raw)


def elem(element_id: bytes, payload: bytes) -> bytes:
    return element_id + vint(len(payload)) + payload


def unknown_elem(element_id: bytes, payload: bytes) -> bytes:
    """长度未知（全 1）。流式写出的 Segment / Cluster 就是这样。"""
    return element_id + b"\xff" + payload


def uint(value: int) -> bytes:
    return value.to_bytes(max(1, (value.bit_length() + 7) // 8), "big")


def text(value: str) -> bytes:
    return value.encode("utf-8")


def track_entry(
    number: int,
    track_type: int,
    *,
    codec: str = "S_TEXT/ASS",
    language: str = "",
    name: str = "",
    forced: bool = False,
    default: bool = False,
) -> bytes:
    payload = b"".join(
        [
            elem(TRACK_NUMBER, uint(number)),
            elem(TRACK_TYPE, uint(track_type)),
            elem(CODEC_ID, text(codec)),
            elem(FLAG_DEFAULT, uint(1 if default else 0)),
            elem(FLAG_FORCED, uint(1 if forced else 0)),
        ]
    )
    if name:
        payload += elem(TRACK_NAME, text(name))
    if language:
        payload += elem(LANGUAGE, text(language))
    return elem(ID_TRACK_ENTRY, payload)


def build_mkv(
    *,
    subtitles: tuple[tuple[str, str, bool], ...] = (),
    audio: int = 1,
    segments: int = 1,
    unknown_segment_size: bool = True,
    cluster_first: bool = False,
) -> bytes:
    """拼一个 MKV。

    subtitles 每项是 (语言, 轨道名, 是否强制)，例如 ``("chi", "简体", False)``。
    cluster_first=True 把 Cluster 放到轨道表前面，用来验证「按长度跳过」而不是
    「只读文件头」。
    """
    entries = [track_entry(1, 1, codec="V_MPEG4/ISO/AVC", default=True)]
    for index in range(audio):
        entries.append(
            track_entry(2 + index, 2, codec="A_AAC", language="jpn" if index else "jpn",
                        default=index == 0)
        )
    for index, (language, name, forced) in enumerate(subtitles):
        entries.append(
            track_entry(
                100 + index,
                17,
                language=language,
                name=name,
                forced=forced,
                default=index == 0,
            )
        )

    tracks = elem(ID_TRACKS, b"".join(entries))
    cluster = elem(ID_CLUSTER, b"\x00" * 4096)
    body = (cluster + tracks) if cluster_first else (tracks + cluster)

    segment = (
        unknown_elem(ID_SEGMENT, body)
        if unknown_segment_size
        else elem(ID_SEGMENT, body)
    )
    header = elem(ID_EBML_HEADER, elem(b"\x42\x82", text("matroska")))
    return header + (segment * segments)


def write_mkv(path, **kwargs) -> None:
    import os

    path = os.fspath(path)
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(build_mkv(**kwargs))
