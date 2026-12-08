"""运行日志：把终端里看到的每一行同时落到文件。

设计上刻意做得极简：
  * 每天一个文件（minxi-20261209.log），不做轮转，便于按日期翻查；
  * 写失败绝不抛异常 —— 日志本身不该成为新的故障点；
  * 目录可配置，改完立即生效，不需要重启。
"""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

_LEVEL_TAG = {"ok": "OK  ", "warn": "WARN", "error": "ERR ", "cmd": "CMD "}
_enabled = True
_failed_dir: str | None = None
_override: Path | None = None


def default_log_dir() -> Path:
    # 延迟导入，避免 config 与 logfile 互相 import 成环
    from .config import app_dir

    return app_dir() / "logs"


def set_dir(raw: str | Path | None) -> None:
    """设置日志目录。空值表示回到默认位置。"""
    global _override, _failed_dir
    text = str(raw or "").strip()
    _failed_dir = None
    _override = Path(os.path.expandvars(os.path.expanduser(text))) if text else None


def log_dir() -> Path:
    return _override or default_log_dir()


def log_path(when: datetime | None = None) -> Path:
    day = (when or datetime.now()).strftime("%Y%m%d")
    return log_dir() / f"minxi-{day}.log"


def write(level: str, text: str) -> None:
    """追加一行。任何异常都吞掉，最多提示一次。"""
    global _failed_dir
    if not _enabled or not text:
        return

    directory = log_dir()
    if _failed_dir == str(directory):
        return  # 这个目录已经失败过，别每行都重试

    now = datetime.now()
    tag = _LEVEL_TAG.get(level, "INFO")
    line = f"{now:%Y-%m-%d %H:%M:%S} [{tag}] {text}\n"
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with open(log_path(now), "a", encoding="utf-8", errors="replace") as fp:
            fp.write(line)
    except OSError:
        _failed_dir = str(directory)


def tail(limit: int = 200) -> list[str]:
    """读当天日志的最后若干行，供界面预览。"""
    path = log_path()
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return text.splitlines()[-limit:]
