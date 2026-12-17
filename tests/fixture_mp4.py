"""测试用：手工拼一个最小可用的 MP4（ISO BMFF）文件。

和 ``fixture_mkv.py`` 一个思路——不拿真片子当样本，也不依赖 ffmpeg：
按 ISO 14496-12 拼出 ``ftyp + moov(trak…) + mdat``，只保留 ``mp4.py`` 真正
要读的那几个 box（tkhd / mdhd / elng / hdlr / stsd / udta / tref）。
"""

from __future__ import annotations

import os


def box(box_type: bytes | str, payload: bytes = b"", *, size64: bool = False,
        zero_size: bool = False, extra_header: bytes = b"") -> bytes:
    name = box_type.encode("latin-1") if isinstance(box_type, str) else box_type
    if zero_size:
        return b"\x00\x00\x00\x00" + name + extra_header + payload
    if size64:
        return (
            b"\x00\x00\x00\x01"
            + name
            + (16 + len(extra_header) + len(payload)).to_bytes(8, "big")
            + extra_header
            + payload
        )
    return (8 + len(extra_header) + len(payload)).to_bytes(4, "big") + name + extra_header + payload


def full_box(box_type: bytes | str, version: int, flags: int, payload: bytes = b"") -> bytes:
    return box(box_type, bytes([version]) + flags.to_bytes(3, "big") + payload)


def pack_lang(code: str) -> int:
    """ISO 639-2 三字母语言码 → mdhd 的 15 位打包整数。"""
    if not code:
        return 0
    value = 0
    for ch in code[:3].lower():
        value = (value << 5) | ((ord(ch) - 0x60) & 0x1F)
    return value


def tkhd(track_id: int, *, enabled: bool = True, alt_group: int = 0,
         version: int = 0) -> bytes:
    flags = 0x000007 if enabled else 0x000006
    volume = b"\x01\x00"
    zeros36 = b"\x00" * 36
    if version == 1:
        payload = (
            b"\x00" * 8          # creation
            + b"\x00" * 8        # modification
            + track_id.to_bytes(4, "big")
            + b"\x00" * 4        # reserved
            + b"\x00" * 8        # duration
            + b"\x00" * 8        # reserved
            + b"\x00\x00"        # layer
            + alt_group.to_bytes(2, "big")
            + volume
            + b"\x00\x00"        # reserved
            + zeros36            # matrix
            + b"\x00" * 8        # width + height
        )
    else:
        payload = (
            b"\x00" * 4          # creation
            + b"\x00" * 4        # modification
            + track_id.to_bytes(4, "big")
            + b"\x00" * 4        # reserved
            + b"\x00" * 4        # duration
            + b"\x00" * 8        # reserved
            + b"\x00\x00"        # layer
            + alt_group.to_bytes(2, "big")
            + volume
            + b"\x00\x00"        # reserved
            + zeros36            # matrix
            + b"\x00" * 8        # width + height
        )
    return full_box(b"tkhd", version, flags, payload)


def mdhd(*, language: str = "", mac_lang: int | None = None,
         version: int = 0) -> bytes:
    value = mac_lang if mac_lang is not None else pack_lang(language)
    body = value.to_bytes(2, "big") + b"\x00\x00"
    if version == 1:
        payload = b"\x00" * 16 + (1000).to_bytes(4, "big") + b"\x00" * 8 + body
    else:
        payload = b"\x00" * 8 + (1000).to_bytes(4, "big") + b"\x00" * 4 + body
    return full_box(b"mdhd", version, 0, payload)


def hdlr(handler: str, name: str = "", *, pascal: bool = False) -> bytes:
    encoded = name.encode("utf-8")
    if name:
        name_bytes = (bytes([len(encoded)]) + encoded) if pascal else (encoded + b"\x00")
    else:
        name_bytes = b"\x00"
    payload = (
        b"\x00" * 4 + handler.encode("latin-1").ljust(4, b" ") + b"\x00" * 12 + name_bytes
    )
    return full_box(b"hdlr", 0, 0, payload)


def stsd(fourcc: str, *, count: int | None = None) -> bytes:
    entry = box(fourcc, b"\x00" * 16)
    entries = count if count is not None else 1
    return full_box(b"stsd", 0, 0, entries.to_bytes(4, "big") + entry)


def udta(title: str, style: str = "name") -> bytes:
    if style == "name":
        return box(b"udta", box(b"name", title.encode("utf-8")))
    data = box(b"data", b"\x00\x00\x00\x01" + b"\x00" * 4 + title.encode("utf-8"))
    ilst = box(b"ilst", box(b"\xa9nam", data))
    if style == "meta":
        return box(b"udta", box(b"meta", b"\x00" * 4 + box(b"hdlr", b"\x00" * 4 + b"mdir" + b"appl" + b"\x00" * 9) + ilst))
    if style == "qt_meta":
        return box(b"udta", box(b"meta", box(b"hdlr", b"\x00" * 4 + b"mdir" + b"appl" + b"\x00" * 9) + ilst))
    raise ValueError(f"未知 udta 风格：{style}")


def track(
    track_id: int,
    handler: str,
    fourcc: str,
    *,
    language: str = "",
    mac_lang: int | None = None,
    elng: str = "",
    enabled: bool = True,
    alt_group: int = 0,
    title: str = "",
    handler_name: str = "",
    pascal_name: bool = False,
    udta_style: str = "name",
    tkhd_version: int = 0,
    mdhd_version: int = 0,
    refs: tuple[int, ...] = (),
) -> bytes:
    """拼一条完整的 trak。handler 传空串可测试「只靠 fourcc 兜底」。"""
    children = [tkhd(track_id, enabled=enabled, alt_group=alt_group, version=tkhd_version)]
    if refs:
        chap = b"".join(ref.to_bytes(4, "big") for ref in refs)
        children.append(box(b"tref", box(b"chap", chap)))
    mdia_children = [
        mdhd(language=language, mac_lang=mac_lang, version=mdhd_version),
        hdlr(handler, handler_name, pascal=pascal_name),
    ]
    if elng:
        mdia_children.append(full_box(b"elng", 0, 0, elng.encode("utf-8") + b"\x00"))
    mdia_children.append(box(b"minf", box(b"stbl", stsd(fourcc))))
    children.append(box(b"mdia", b"".join(mdia_children)))
    if title:
        children.append(udta(title, udta_style))
    return box(b"trak", b"".join(children))


def build_mp4(
    tracks: list[bytes],
    *,
    moov_first: bool = True,
    mdat_len: int = 2048,
    mdat_size64: bool = False,
    mdat_zero_size: bool = False,
    ftyp: bool = True,
) -> bytes:
    header = (
        box(b"ftyp", b"isom" + b"\x00\x00\x02\x00" + b"isomiso2avc1mp41")
        if ftyp else b""
    )
    moov = box(b"moov", b"".join(tracks))
    if mdat_zero_size:
        mdat = box(b"mdat", b"\x00" * mdat_len, zero_size=True)
    else:
        mdat = box(b"mdat", b"\x00" * mdat_len, size64=mdat_size64)
    return header + (moov + mdat if moov_first else mdat + moov)


def write_mp4(path, tracks: list[bytes], **kwargs) -> None:
    path = os.fspath(path)
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(build_mp4(tracks, **kwargs))
