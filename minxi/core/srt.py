"""SRT / WebVTT 字幕的解析与重写。

这两种格式的骨架比 ASS 简单得多：文件头 + 若干「条目」，条目之间用空行
分隔，每个条目是「序号（可选）/ 时间行 / 若干文本行」。

重写时只动文本行，序号、时间行、VTT 的 ``WEBVTT`` 头与行尾设置都原样
带回。序号不重新编号——拆分只会让条目变少、不会重排，原来的编号仍然
自洽，而重新编号反而会让人对不上原来的文件。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from . import textio

# 00:00:01,000 --> 00:00:03,500   （SRT 用逗号，VTT 用点；VTT 还允许省略小时 MM:SS.mmm）
_TIME_TOKEN = r"(?:\d{1,3}:)?\d{1,2}:\d{2}[,.]\d{1,3}"
_TIME = re.compile(
    rf"^\s*({_TIME_TOKEN})\s*-->\s*({_TIME_TOKEN})\s*(.*)$"
)
_TIMESTAMP = re.compile(r"^(?:(\d+):)?(\d{1,2}):(\d{2})[,.](\d{1,3})$")


def _seconds(stamp: str) -> float:
    match = _TIMESTAMP.match(stamp.strip())
    if not match:
        return 0.0
    hour, minute, second, milli = match.groups()
    return (
        int(hour or 0) * 3600
        + int(minute) * 60
        + int(second)
        + int(milli.ljust(3, "0")) / 1000
    )


@dataclass
class Cue:
    index: str = ""        # 原始序号；VTT 里也可能是 cue 标识符
    timing: str = ""       # 时间行原文
    settings: str = ""     # 时间行尾部的设置（VTT 的 align:start 之类）
    lines: list[str] = field(default_factory=list)
    start: float = 0.0
    end: float = 0.0

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


class SubtitleFile:
    """一份 SRT / VTT 文件的内存表示。"""

    def __init__(self, path: Path, kind: str) -> None:
        self.path = path
        self.kind = kind              # "srt" / "vtt"
        self.encoding = "utf-8"
        self.bom = False
        self.newline = "\n"
        self.header: list[str] = []   # 第一个条目之前的行（VTT 头、NOTE 块）
        self.cues: list[Cue] = []

    # ------------------------------------------------------------------ 解析

    @classmethod
    def parse(cls, path: Path) -> "SubtitleFile":
        kind = "vtt" if path.suffix.lower() == ".vtt" else "srt"
        self = cls(path, kind)
        text, self.encoding, self.bom, self.newline = textio.read(path)

        blocks = re.split(r"\n[ \t]*\n", text)
        started = False
        for block in blocks:
            lines = [line for line in block.split("\n")]
            while lines and not lines[0].strip():
                lines.pop(0)
            while lines and not lines[-1].strip():
                lines.pop()
            if not lines:
                continue

            position = next(
                (i for i, line in enumerate(lines) if _TIME.match(line)), None
            )
            if position is None:
                # 不是条目：VTT 头、"NOTE ..." 注释块、STYLE 块，都原样留着
                if not started:
                    self.header.extend(lines)
                else:
                    self.header.extend([""] + lines)
                continue

            started = True
            timing = lines[position]
            match = _TIME.match(timing)
            cue = Cue(
                index="\n".join(lines[:position]).strip(),
                timing=timing.rstrip(),
                settings=(match.group(3).strip() if match else ""),
                lines=lines[position + 1:],
            )
            if match:
                cue.start = _seconds(match.group(1))
                cue.end = _seconds(match.group(2))
            self.cues.append(cue)
        return self

    # ------------------------------------------------------------------ 重写

    def render(self, cues: list[Cue]) -> str:
        blocks: list[str] = []
        for cue in cues:
            block: list[str] = []
            if cue.index:
                block.append(cue.index)
            block.append(cue.timing)
            block.extend(cue.lines)
            blocks.append("\n".join(block))
        body = "\n\n".join(blocks)
        head = "\n".join(self.header).strip("\n")
        if head:
            return f"{head}\n\n{body}\n"
        return f"{body}\n" if body else ""

    def write(self, target: Path, text: str) -> None:
        textio.write(target, text, self.encoding, self.bom, self.newline)


def sniff(path: Path) -> str | None:
    """按扩展名和文件头判断是不是 SRT / VTT，返回类型名。"""
    suffix = path.suffix.lower()
    if suffix in {".srt", ".vtt"}:
        return suffix.lstrip(".")
    if suffix in {".ass", ".ssa"}:
        return None
    try:
        head = path.read_bytes()[:64]
    except OSError:
        return None
    if head.startswith(b"WEBVTT"):
        return "vtt"
    return "srt" if b"-->" in head else None
