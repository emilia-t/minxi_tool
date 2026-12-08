"""输出格式：等宽对齐的表格 / 纯文本 / JSON。"""

from __future__ import annotations

import json
import unicodedata
from typing import Any, Callable, Sequence

OutFn = Callable[[str, str], None]


def disp_width(text: str) -> int:
    """终端显示宽度，中日韩字符按 2 计。"""
    width = 0
    for ch in text:
        width += 2 if unicodedata.east_asian_width(ch) in {"W", "F"} else 1
    return width


def pad(text: str, width: int) -> str:
    return text + " " * max(0, width - disp_width(text))


def table(headers: Sequence[str], rows: Sequence[Sequence[str]], out: OutFn) -> None:
    widths = [disp_width(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            if i < len(widths):
                widths[i] = max(widths[i], disp_width(str(cell)))

    out("  ".join(pad(h, widths[i]) for i, h in enumerate(headers)), "info")
    out("  ".join("-" * w for w in widths), "info")
    for row in rows:
        out("  ".join(pad(str(c), widths[i]) for i, c in enumerate(row)), "info")


def emit_json(payload: Any, out: OutFn) -> None:
    out(json.dumps(payload, ensure_ascii=False, indent=2), "info")
