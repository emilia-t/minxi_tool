"""字幕文件的编码与换行处理。

字幕文件的编码相当混乱：新一点的都是 UTF-8（多数带 BOM），老字幕常是
GBK/GB18030，个别从 Windows 记事本存出来的是 UTF-16。读的时候要认出来，
写的时候要原样还回去——否则用户拿到的文件在播放器里就是一堆乱码，
而这种错误很难在界面上看出来。
"""

from __future__ import annotations

from pathlib import Path

UTF8_BOM = b"\xef\xbb\xbf"
UTF16LE_BOM = b"\xff\xfe"
UTF16BE_BOM = b"\xfe\xff"


def decode(raw: bytes) -> tuple[str, str, bool]:
    """返回 (文本, 编码名, 是否带 BOM)。"""
    if raw.startswith(UTF8_BOM):
        return raw[len(UTF8_BOM):].decode("utf-8", errors="replace"), "utf-8", True
    if raw.startswith(UTF16LE_BOM):
        return raw[len(UTF16LE_BOM):].decode("utf-16-le", errors="replace"), "utf-16-le", True
    if raw.startswith(UTF16BE_BOM):
        return raw[len(UTF16BE_BOM):].decode("utf-16-be", errors="replace"), "utf-16-be", True
    try:
        return raw.decode("utf-8"), "utf-8", False
    except UnicodeDecodeError:
        pass
    # 老字幕几乎都是 GBK；GB18030 是它的超集，先试这个能多救几个生僻字
    for enc in ("gb18030", "cp936", "big5"):
        try:
            return raw.decode(enc), enc, False
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace"), "utf-8", False


def encode(text: str, encoding: str, bom: bool) -> bytes:
    data = text.encode(encoding, errors="replace")
    if not bom:
        return data
    if encoding == "utf-8":
        return UTF8_BOM + data
    if encoding == "utf-16-le":
        return UTF16LE_BOM + data
    if encoding == "utf-16-be":
        return UTF16BE_BOM + data
    return data


def read(path: Path) -> tuple[str, str, bool, str]:
    """读一份文本文件，返回 (内容, 编码, 是否 BOM, 换行符)。"""
    text, encoding, bom = decode(path.read_bytes())
    newline = "\r\n" if "\r\n" in text else "\n"
    return text.replace("\r\n", "\n"), encoding, bom, newline


def write(path: Path, text: str, encoding: str, bom: bool, newline: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # 先把已经存在的换行统一成 \n 再转换，否则 "\r\n" 会被再插一次 \r
    body = text.replace("\r\n", "\n")
    if newline != "\n":
        body = body.replace("\n", newline)
    path.write_bytes(encode(body, encoding, bom))
