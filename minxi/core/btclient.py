"""外部 BT 客户端适配（目前支持比特彗星 BitComet）与下载方式选择。

内置下载器（``core.bt``）是默认方式，不需要装任何东西；但少数只有磁力链接的
资源、或者用户本来就习惯用比特彗星时，可以在设置里切换成外部客户端：

  * **内置下载器**：mx_anime_tool 自己下，进度、暂停、续传都在界面里；
  * **比特彗星**：设置里填程序目录（含 ``BitComet.exe`` 的文件夹），
    点下载时把 ``.torrent`` 文件或磁力链接作为启动参数交给 BitComet。

这里只做「找程序、验目录、把参数交出去」，不解析 BitComet 的界面，也不去
猜它有没有真的开始下载——那属于 BitComet 自己的事。
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

ENGINE_BUILTIN = "builtin"
ENGINE_BITCOMET = "bitcomet"
ENGINE_LABELS: dict[str, str] = {
    ENGINE_BUILTIN: "内置下载器",
    ENGINE_BITCOMET: "比特彗星 BitComet",
}
ENGINE_KEYS: tuple[str, ...] = (ENGINE_BUILTIN, ENGINE_BITCOMET)

# BitComet 安装 / 便携版里常见的可执行文件名（按优先顺序）
_BITCOMET_NAMES: tuple[str, ...] = ("bitcomet.exe", "bitcomet_x64.exe", "bitcomet64.exe")


class ClientError(RuntimeError):
    """BT 客户端配置或启动失败，消息可直接展示给用户。"""


def normalize_engine(raw: str | None) -> str:
    text = (raw or "").strip().lower()
    return text if text in ENGINE_KEYS else ENGINE_BUILTIN


def engine_label(raw: str | None) -> str:
    return ENGINE_LABELS[normalize_engine(raw)]


def default_download_dir() -> Path:
    """默认下载目录：``<用户目录>/Downloads/minxi_anime``。"""
    return Path.home() / "Downloads" / "minxi_anime"


def resolve_save_dir(raw: str | None) -> Path:
    """把设置里的下载目录展开成绝对路径；留空用默认目录。"""
    text = (raw or "").strip().strip('"').strip("'")
    if not text:
        return default_download_dir()
    return Path(os.path.expandvars(os.path.expanduser(text)))


# ------------------------------------------------------------------ 比特彗星


def find_bitcomet(app_dir: str | Path | None) -> Path | None:
    """在用户填的目录里找 BitComet 可执行文件。

    允许直接填 ``BitComet.exe`` 的完整路径，或填它所在的文件夹。
    找不到返回 None，不抛异常。
    """
    raw = str(app_dir or "").strip().strip('"').strip("'")
    if not raw:
        return None
    path = Path(os.path.expandvars(os.path.expanduser(raw)))
    try:
        if path.is_file():
            name = path.name.lower()
            if path.suffix.lower() == ".exe" and name.startswith("bitcomet"):
                return path
            return None
        if not path.is_dir():
            return None
        entries = {item.name.lower(): item for item in path.iterdir() if item.is_file()}
    except OSError:
        return None
    for name in _BITCOMET_NAMES:
        if name in entries:
            return entries[name]
    for name in sorted(entries):
        if name.startswith("bitcomet") and name.endswith(".exe"):
            return entries[name]
    return None


@dataclass(frozen=True)
class BitCometProbe:
    ok: bool
    exe: str = ""
    message: str = ""

    def text(self) -> str:
        return self.message


def probe_bitcomet(app_dir: str | Path | None) -> BitCometProbe:
    """检查设置的目录是否可用，返回给设置页 / doctor 显示的结果。"""
    raw = str(app_dir or "").strip().strip('"').strip("'")
    if not raw:
        return BitCometProbe(False, "", "还没有填写比特彗星程序目录")
    path = Path(os.path.expandvars(os.path.expanduser(raw)))
    if not path.exists():
        return BitCometProbe(False, "", f"路径不存在：{path}")
    exe = find_bitcomet(path)
    if exe is None:
        where = path if path.is_dir() else path.parent
        return BitCometProbe(
            False, "", f"在 {where} 里没有找到 BitComet.exe（请选择安装目录）"
        )
    try:
        size = exe.stat().st_size
    except OSError as exc:
        return BitCometProbe(False, "", f"无法读取 {exe}：{exc}")
    return BitCometProbe(
        True,
        str(exe),
        f"已找到 {exe.name}（{size / 1024 / 1024:.1f} MB）：{exe.parent}",
    )


def launch_bitcomet(app_dir: str | Path | None, target: str | Path) -> Path:
    """把 .torrent 文件路径 / 磁力链接 / 种子 URL 作为参数交给 BitComet。

    返回实际启动的 exe 路径。失败抛 ``ClientError``。
    """
    probe = probe_bitcomet(app_dir)
    if not probe.ok:
        raise ClientError(f"比特彗星不可用：{probe.message}")

    argument = str(target).strip()
    if not argument:
        raise ClientError("没有可交给比特彗星的种子或磁力链接")
    lowered = argument.lower()
    if lowered.startswith("magnet:") or lowered.startswith(("http://", "https://")):
        pass  # 直接作为参数传给 BitComet
    else:
        local = Path(argument).expanduser()
        if not local.is_file():
            raise ClientError(f"种子文件不存在：{local}")
        argument = str(local.resolve())
        if local.suffix.lower() != ".torrent":
            raise ClientError(f"不是 .torrent 文件：{local}")

    exe = Path(probe.exe)
    try:
        subprocess.Popen(  # noqa: S603 - exe 来自用户明确配置的目录
            [str(exe), argument],
            cwd=str(exe.parent),
            close_fds=True,
        )
    except OSError as exc:
        raise ClientError(f"启动比特彗星失败：{exc}") from exc
    return exe


# ------------------------------------------------------------------ 交给外部客户端的目标


def cache_torrent_bytes(data: bytes, cache_dir: str | Path) -> Path:
    """把种子字节缓存到 ``<cache_dir>/bt/torrents/<info_hash>.torrent``。"""
    from .torrent import parse_detail

    detail = parse_detail(data)
    folder = Path(cache_dir).expanduser() / "bt" / "torrents"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{detail.info_hash_hex.lower()}.torrent"
    target.write_bytes(data)
    return target


def prepare_target(release, cache_dir: str | Path) -> tuple[str, object]:
    """给比特彗星准备参数：优先缓存好的 .torrent 路径，只有磁力时传磁力链接。"""
    from . import btsearch

    try:
        resolved, data = btsearch.fetch_torrent(release)
        return str(cache_torrent_bytes(data, cache_dir)), resolved
    except btsearch.SearchError:
        if getattr(release, "magnet", ""):
            return release.magnet, release
        resolved = btsearch.resolve(release)
        if getattr(resolved, "magnet", "") and not getattr(resolved, "torrent", ""):
            return resolved.magnet, resolved
        raise
