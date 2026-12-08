"""文件系统操作：扫描、过滤、名称合法性校验。

这一层只读不写，重命名的实际写盘在 rename/execute.py 里。
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_EXTS: tuple[str, ...] = (".ass", ".srt", ".ssa", ".vtt", ".sub")
DEFAULT_EXCLUDES: tuple[str, ...] = (
    "sample", "ncop", "nced", "preview", "trailer", "menu", "credit",
)

_WIN_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WIN_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
_SEP = r"[,;，；、\s\u3000]+"
MAX_NAME_LEN = 200
MAX_PATH_LEN = 259


@dataclass
class ScanResult:
    root: Path
    files: list[Path] = field(default_factory=list)
    skipped: list[tuple[Path, str]] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.files) + len(self.skipped)


def normalize_exts(raw: str | Iterable[str] | None) -> tuple[str, ...]:
    """把 'ass, .srt，ssa' 这类输入整理成 ('.ass', '.srt', '.ssa')。"""
    if raw is None:
        return DEFAULT_EXTS
    parts = [raw] if isinstance(raw, str) else list(raw)
    out: list[str] = []
    for part in parts:
        # 序列里也可能塞着 "ass, srt" 这样的合集，统一再拆一次
        for piece in re.split(_SEP, str(part)):
            piece = piece.strip().lower().replace("．", ".").lstrip("*")
            if not piece:
                continue
            if not piece.startswith("."):
                piece = "." + piece
            out.append(piece)
    return tuple(dict.fromkeys(out)) or DEFAULT_EXTS


def normalize_excludes(raw: str | list[str] | None) -> tuple[str, ...]:
    if raw is None:
        return DEFAULT_EXCLUDES
    parts = raw if isinstance(raw, list) else re.split(_SEP, raw)
    return tuple(p.strip().lower() for p in parts if p.strip())


def long_path(path: Path) -> str:
    """Windows 上超过 MAX_PATH 的路径需要 \\\\?\\ 前缀。"""
    text = str(path.absolute())
    if os.name != "nt":
        return text
    if text.startswith("\\\\?\\"):
        return text
    if text.startswith("\\\\"):
        return "\\\\?\\UNC\\" + text[2:]
    return "\\\\?\\" + text


def is_excluded(name: str, keywords: tuple[str, ...]) -> str | None:
    """命中则返回命中的关键词，否则 None。"""
    stem = Path(name).stem.lower()
    for kw in keywords:
        if kw and kw in stem:
            return kw
    return None


def scan(
    root: str | Path,
    *,
    recursive: bool = False,
    exts: tuple[str, ...] = DEFAULT_EXTS,
    excludes: tuple[str, ...] = DEFAULT_EXCLUDES,
) -> ScanResult:
    """扫描目录，按扩展名筛选并排除样本类文件。

    不抛异常：目录不存在时返回空结果，由调用方判断。
    """
    root_path = Path(root).expanduser()
    result = ScanResult(root=root_path)

    if not root_path.is_dir():
        return result

    walker = root_path.rglob("*") if recursive else root_path.iterdir()
    for entry in walker:
        try:
            if not entry.is_file():
                continue
        except OSError:
            result.skipped.append((entry, "无法访问"))
            continue

        name = entry.name
        if name.startswith("."):
            result.skipped.append((entry, "隐藏文件"))
            continue

        if entry.suffix.lower() not in exts:
            result.skipped.append((entry, "扩展名不符"))
            continue

        hit = is_excluded(name, excludes)
        if hit:
            result.skipped.append((entry, f"命中排除词 {hit}"))
            continue

        result.files.append(entry)

    result.files.sort(key=lambda p: natural_key(p.name))
    return result


def natural_key(text: str) -> tuple:
    """让 02 排在 10 前面。"""
    parts = re.split(r"(\d+)", text.lower())
    return tuple(int(p) if p.isdigit() else p for p in parts)


def check_name(name: str) -> tuple[bool, str]:
    """校验一个目标文件名在 Windows 上是否可用。"""
    if not name or not name.strip():
        return False, "文件名为空"
    if len(name) > MAX_NAME_LEN:
        return False, f"文件名超过 {MAX_NAME_LEN} 字符"
    bad = _WIN_BAD_CHARS.search(name)
    if bad:
        return False, f"含非法字符 {bad.group()!r}"
    if name.endswith(" ") or name.endswith("."):
        return False, "结尾不能是空格或点"
    if Path(name).stem.upper() in _WIN_RESERVED:
        return False, f"{Path(name).stem} 是系统保留名"
    return True, ""


def sanitize(name: str, replacement: str = "_") -> str:
    """尽最大努力产出一个合法文件名，用于规则链末端的兜底。"""
    cleaned = _WIN_BAD_CHARS.sub(replacement, name)
    cleaned = re.sub(r"\s+", " ", cleaned).strip().rstrip(". ")
    if Path(cleaned).stem.upper() in _WIN_RESERVED:
        cleaned = "_" + cleaned
    return cleaned[:MAX_NAME_LEN]
