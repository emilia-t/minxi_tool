"""目录清理：按文件类型数清楚，再按明确的清单删除。

这一层只做两件事：**统计**与**执行**。挑哪些文件永远由界面或命令行算好
再传进来——这里不做「智能挑选」，误删一次是回不来的。

删除有两条路：

* ``delete_files(paths)`` —— 直接 ``unlink``，不可逆；
* ``delete_files(paths, to_trash=True)`` —— 走 Windows 回收站
  （``SHFileOperationW`` + ``FOF_ALLOWUNDO``，纯 ctypes，不装第三方库）。

回收站这条路**不提供跨平台假装**：非 Windows 且没装 ``send2trash`` 时直接
报错，而不是悄悄改成永久删除——「移到回收站」和「删掉」差得很远。
"""

from __future__ import annotations

import ctypes
import os
import stat
import sys
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

# 没有扩展名的文件归到这一类，标签用界面上的说法
NO_EXT = ""
NO_EXT_LABEL = "（无扩展名）"
# 大小显示用 1024 进制，和资源管理器一致
_SIZE_UNITS = ("B", "KB", "MB", "GB", "TB", "PB")

# 类型条的排列方式：数量（默认）/ 总体积 / 扩展名字母
SORT_COUNT = "count"
SORT_SIZE = "size"
SORT_EXT = "ext"
SORT_MODES = (SORT_COUNT, SORT_SIZE, SORT_EXT)


class CleanError(RuntimeError):
    """扫描 / 删除失败，消息可直接展示给用户。"""


def format_size(size: int) -> str:
    """1536 → '1.5 KB'。整数部分够三位就进位，读起来比 1.5/1536.0 直观。"""
    value = float(max(0, size))
    unit = 0
    while value >= 1024 and unit < len(_SIZE_UNITS) - 1:
        value /= 1024
        unit += 1
    if unit == 0:
        return f"{int(value)} {_SIZE_UNITS[0]}"
    if value >= 100:
        return f"{value:.0f} {_SIZE_UNITS[unit]}"
    return f"{value:.1f} {_SIZE_UNITS[unit]}"


def ext_label(ext: str) -> str:
    """扩展名在表格里的写法：``.mkv`` / ``（无扩展名）``。"""
    return ext or NO_EXT_LABEL


@dataclass
class FileItem:
    path: Path
    size: int = 0
    mtime: float = 0.0

    @property
    def ext(self) -> str:
        return self.path.suffix.lower()

    @property
    def type_label(self) -> str:
        return ext_label(self.ext)


@dataclass
class TypeStat:
    """一种文件类型的统计。``ext`` 为空表示没有扩展名。"""

    ext: str
    count: int = 0
    size: int = 0
    # 落在哪几个子目录里（只记前几个，纯给 tooltip 用）
    samples: list[Path] = field(default_factory=list)

    @property
    def label(self) -> str:
        return ext_label(self.ext)

    def text(self) -> str:
        """类型勾选框上的文字：``.mkv · 12 个 · 3.2 GB``。"""
        return f"{self.label} · {self.count} 个 · {format_size(self.size)}"


@dataclass
class CleanScan:
    root: Path
    files: list[FileItem] = field(default_factory=list)
    types: list[TypeStat] = field(default_factory=list)
    skipped: list[tuple[Path, str]] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.files)

    @property
    def total_size(self) -> int:
        return sum(item.size for item in self.files)

    def by_ext(self, ext: str) -> list[FileItem]:
        return [item for item in self.files if item.ext == ext]

    def summary(self) -> str:
        return (
            f"{len(self.types)} 种类型 · {self.total} 个文件 · "
            f"{format_size(self.total_size)}"
        )


def _walk_files(root: Path, recursive: bool, skipped: list[tuple[Path, str]]):
    walker = root.rglob("*") if recursive else root.iterdir()
    for entry in walker:
        try:
            if not entry.is_file():
                continue
            info = entry.stat()
        except OSError as exc:
            skipped.append((entry, f"无法访问：{exc.strerror or exc}"))
            continue
        yield FileItem(path=entry, size=info.st_size, mtime=info.st_mtime)


def scan(root: str | Path, *, recursive: bool = True) -> CleanScan:
    """扫描目录下的全部文件，按类型统计。

    不按扩展名过滤：这个工具的用处正是「先看清楚有什么」，过滤交给界面上的
    类型勾选框。符号链接 / 目录本身不算文件，不删也不统计。
    """
    root_path = Path(root).expanduser()
    result = CleanScan(root=root_path)
    if not root_path.is_dir():
        return result

    stats: dict[str, TypeStat] = {}
    for item in _walk_files(root_path, recursive, result.skipped):
        if item.path.is_symlink():
            result.skipped.append((item.path, "符号链接"))
            continue
        result.files.append(item)
        bucket = stats.setdefault(item.ext, TypeStat(ext=item.ext))
        bucket.count += 1
        bucket.size += item.size
        if len(bucket.samples) < 3:
            bucket.samples.append(item.path)

    result.files.sort(key=lambda item: (item.ext, str(item.path).lower()))
    # 默认按数量排（数量多的在前），同数量按体积，再按名字，保证每次顺序一样
    result.types = sort_types(stats.values(), SORT_COUNT)
    return result


def sort_types(stats: Iterable[TypeStat], mode: str = SORT_COUNT) -> list[TypeStat]:
    """按指定方式给类型统计排序，返回新列表（不改 ``scan.types`` 的顺序）。

    * ``count``：文件数多的在前，同数量体积大的在前；
    * ``size``：总体积大的在前，同体积数量多的在前；
    * ``ext``：按扩展名字母序（A→Z），无扩展名的排最后。

    同分时用扩展名兜底，结果才稳定；未知 ``mode`` 当成 ``count``。
    """
    items = list(stats)
    if mode == SORT_EXT:
        return sorted(items, key=lambda stat: (stat.ext == NO_EXT, stat.ext))
    if mode == SORT_SIZE:
        return sorted(items, key=lambda stat: (-stat.size, -stat.count, stat.ext))
    return sorted(items, key=lambda stat: (-stat.count, -stat.size, stat.ext))


def split_exts(raw: str | list[str] | None) -> tuple[str, ...]:
    """把 ``'mkv, .srt，none'`` 整理成 ``('.mkv', '.srt', '')``。

    ``none`` / ``无`` 表示「没有扩展名」那一类——必须能写出来，否则
    这类文件永远删不掉。
    """
    if raw is None:
        return ()
    parts = [raw] if isinstance(raw, str) else list(raw)
    out: list[str] = []
    for part in parts:
        for piece in str(part).replace("，", ",").replace(";", ",").split(","):
            piece = piece.strip().lower().lstrip("*")
            if not piece:
                continue
            if piece in {"none", "noext", "无", "无后缀"}:
                out.append(NO_EXT)
                continue
            if piece == ".":
                out.append(NO_EXT)
                continue
            if not piece.startswith("."):
                piece = "." + piece
            out.append(piece)
    return tuple(dict.fromkeys(out))


# ------------------------------------------------------------------ 安全边界

_WINDOWS_HOME = os.environ.get("WINDIR") or os.environ.get("SystemRoot") or ""
_SAFE_ROOT_NAMES = ("windows", "program files", "program files (x86)", "programdata")


def root_problem(root: str | Path) -> str:
    """这个目录能不能被这个工具处理。返回原因文本，空串表示没问题。

    一个「扫描整个目录再按类型全删」的工具，最容易出的事故是把盘符根目录
    当成了某个下载目录去扫。这里只拦最要命的几处，不做白名单——
    白名单会让正常用途处处碰壁。
    """
    path = Path(root).expanduser()
    if not path.exists():
        return "目录不存在"
    if not path.is_dir():
        return "选中的不是目录"

    absolute = path.resolve()
    if absolute.parent == absolute:
        return "这是盘符根目录，选一个具体的文件夹"

    lowered = str(absolute).casefold()
    if _WINDOWS_HOME and lowered == _WINDOWS_HOME.casefold():
        return "这是系统目录"
    tail = absolute.name.casefold()
    if absolute.drive and tail in _SAFE_ROOT_NAMES and len(absolute.parts) <= 2:
        return "这是系统或装程序的目录"
    return ""


# ------------------------------------------------------------------ 删除

@dataclass
class DeleteResult:
    mode: str = "删除"
    done: list[Path] = field(default_factory=list)
    failed: list[tuple[Path, str]] = field(default_factory=list)
    freed: int = 0

    @property
    def ok(self) -> bool:
        return bool(self.done)

    def summary(self) -> str:
        bits = [f"{self.mode} {len(self.done)} 个文件"]
        if self.freed:
            bits.append(f"释放 {format_size(self.freed)}")
        if self.failed:
            bits.append(f"{len(self.failed)} 个失败")
        return " · ".join(bits)


def _unlink_force(path: Path) -> None:
    """删一个文件；只读的先去掉只读位再试一次（Windows 上很常见）。"""
    try:
        path.unlink()
        return
    except PermissionError:
        pass
    try:
        path.chmod(stat.S_IWRITE | stat.S_IREAD)
    except OSError:
        pass
    path.unlink()


def delete_files(
    paths: list[str | Path],
    *,
    to_trash: bool = False,
    trash=None,
) -> DeleteResult:
    """按清单删除文件。``to_trash`` 走回收站，否则永久删除。

    ``trash`` 只为测试注入：签名 ``(list[Path]) -> None``，抛异常即视为整批失败。
    """
    result = DeleteResult(mode="移到回收站" if to_trash else "永久删除")
    targets: list[Path] = []
    for raw in paths:
        path = Path(raw)
        try:
            if path.is_symlink() or not path.exists():
                result.failed.append((path, "文件不存在"))
                continue
            if not path.is_file():
                result.failed.append((path, "不是普通文件"))
                continue
            result.freed += path.stat().st_size
        except OSError as exc:
            result.failed.append((path, f"无法访问：{exc.strerror or exc}"))
            continue
        targets.append(path)

    if not targets:
        return result

    if to_trash:
        mover = trash or trash_paths
        try:
            mover(targets)
        except CleanError as exc:
            for path in targets:
                result.failed.append((path, str(exc)))
            result.freed = 0
            return result
        result.done.extend(targets)
        return result

    for path in targets:
        try:
            _unlink_force(path)
        except OSError as exc:
            result.failed.append((path, f"删除失败：{exc.strerror or exc}"))
            result.freed -= _size_of(path)
            continue
        result.done.append(path)
    return result


def _size_of(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


# ------------------------------------------------------------------ 回收站

_TRASH_SUPPORTED = sys.platform.startswith("win")


class _SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [
        ("hwnd", ctypes.c_void_p),
        ("wFunc", ctypes.c_uint),
        ("pFrom", ctypes.c_wchar_p),
        ("pTo", ctypes.c_wchar_p),
        ("fFlags", ctypes.c_ushort),
        ("fAnyOperationsAborted", ctypes.c_int),
        ("hNameMappings", ctypes.c_void_p),
        ("lpszProgressTitle", ctypes.c_wchar_p),
    ]


_FO_DELETE = 3
_FOF_SILENT = 0x0004
_FOF_NOCONFIRMATION = 0x0010
_FOF_ALLOWUNDO = 0x0040
_FOF_NOERRORUI = 0x0400
_FOF_NOCONFIRMMKDIR = 0x0200


def trash_paths(paths: list[Path]) -> None:
    """把文件丢进 Windows 回收站。失败抛 ``CleanError``。

    一次调用处理整批：``pFrom`` 是「路径\\0路径\\0\\0」的双空结尾字符串。
    系统自己弹「还原」对话框不合适（界面已经操作完了），所以静音 + 不确认；
    但 ``FOF_ALLOWUNDO`` 必须给——这是「进回收站」与「彻底删」的唯一区别。
    """
    if not _TRASH_SUPPORTED:
        raise CleanError("当前系统没有回收站接口，请改用永久删除")
    if not paths:
        return

    joined = "\0".join(str(path.absolute()) for path in paths) + "\0\0"
    operation = _SHFILEOPSTRUCTW()
    operation.wFunc = _FO_DELETE
    operation.pFrom = joined
    operation.fFlags = (
        _FOF_ALLOWUNDO | _FOF_NOCONFIRMATION | _FOF_SILENT | _FOF_NOERRORUI
        | _FOF_NOCONFIRMMKDIR
    )
    code = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(operation))
    if code != 0:
        raise CleanError(f"回收站操作失败（错误码 {code}）")
    if operation.fAnyOperationsAborted:
        raise CleanError("回收站操作被中断，可能有文件没移走")
