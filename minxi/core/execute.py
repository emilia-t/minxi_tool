"""两阶段提交执行重命名。

阶段 1：全部改成 .minxi_tmp_NNNN，把目标位腾干净；
阶段 2：从临时名落到目标名，os.replace 原子覆盖。

这样「01 改 02、02 改 01」这类互换不会互相顶掉。任何一步失败，
按已完成的记录逆序回滚，回到执行前的状态。

字幕挂到视频名这件事有两种落地方式，由 mode 决定：
  * move（默认）：移过去，原字幕目录不再保留；
  * copy：复制过去，原字幕目录仍留一份。
复制模式不走两阶段（源文件不动，没有互换问题），中途失败就删掉已复制的副本。
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import journal as journal_mod
from .fs import long_path

EventFn = Callable[[str, str], None]

MODE_MOVE = "move"
MODE_COPY = "copy"
MODE_LABELS = {MODE_MOVE: "移动", MODE_COPY: "复制"}


@dataclass
class ExecutionResult:
    total: int
    done: int
    state: str
    journal_id: str
    journal_path: Path | None = None
    mode: str = MODE_MOVE
    errors: list[str] = field(default_factory=list)


def _tmp_path(src: Path, index: int) -> Path:
    while True:
        candidate = src.with_name(f".minxi_tmp_{index:04d}{src.suffix}")
        if not candidate.exists():
            return candidate
        index += 1000


def precheck(pairs: list[tuple[Path, Path]], mode: str = MODE_MOVE) -> list[str]:
    """执行前体检。返回问题列表，非空则不该执行。

    移动模式下，目标文件已存在但本身也是本批次的源文件（互换/链式改名），
    属于正常情况——两阶段提交会先把它挪到临时名腾出位置。
    复制模式下源文件不动，任何已存在的目标都是真冲突，不能覆盖。
    """
    problems: list[str] = []
    sources = {str(src).lower() for src, _ in pairs}
    seen_sources: set[str] = set()
    seen_targets: set[str] = set()

    for src, dst in pairs:
        if not src.exists():
            problems.append(f"源文件不存在：{src}")
            continue
        key_src = str(src).lower()
        if key_src in seen_sources:
            problems.append(f"同一个源文件出现两次：{src}")
        seen_sources.add(key_src)

        key_dst = str(dst).lower()
        if key_dst in seen_targets:
            problems.append(f"目标名重复：{dst.name}")
        seen_targets.add(key_dst)

        if src == dst:
            problems.append(f"源和目标是同一个文件：{src.name}")
        elif dst.exists() and dst != src:
            if mode == MODE_COPY or key_dst not in sources:
                problems.append(f"目标已存在：{dst.name}")

        if len(str(dst)) > 259:
            problems.append(f"路径过长：{dst}")
    return problems


def apply(
    pairs: list[tuple[Path, Path]],
    on_event: EventFn | None = None,
    mode: str = MODE_MOVE,
) -> ExecutionResult:
    emit: EventFn = on_event or (lambda _msg, _level: None)
    total = len(pairs)
    if total == 0:
        return ExecutionResult(total=0, done=0, state="空计划", journal_id="", mode=mode)

    problems = precheck(pairs, mode)
    if problems:
        for problem in problems[:10]:
            emit(problem, "error")
        return ExecutionResult(
            total=total, done=0, state="未执行（体检未通过）", journal_id="",
            mode=mode, errors=problems,
        )

    journal = journal_mod.Journal(
        id=journal_mod.new_id(),
        created=datetime.now().isoformat(timespec="seconds"),
        root=str(pairs[0][0].parent),
        items=[{"from": str(src), "to": str(dst)} for src, dst in pairs],
        state="pending",
        mode=mode,
    )
    journal_mod.write_journal(journal)

    if mode == MODE_COPY:
        return _apply_copy(pairs, journal, emit)

    staged: list[tuple[Path, Path, Path]] = []  # (临时名, 目标名, 原名)
    try:
        for index, (src, dst) in enumerate(pairs):
            tmp = _tmp_path(src, index)
            os.replace(long_path(src), long_path(tmp))
            staged.append((tmp, dst, src))
            emit(f"阶段1 [{index + 1}/{total}] {src.name} → {tmp.name}", "info")

        for index, (tmp, dst, _src) in enumerate(staged):
            os.replace(long_path(tmp), long_path(dst))
            emit(f"阶段2 [{index + 1}/{total}] {tmp.name} → {dst.name}", "ok")
    except OSError as exc:
        emit(f"执行中断：{exc}，开始回滚", "error")
        for tmp, dst, src in reversed(staged):
            try:
                if tmp.exists():
                    os.replace(long_path(tmp), long_path(src))
                elif dst.exists() and not src.exists():
                    os.replace(long_path(dst), long_path(src))
            except OSError as rollback_exc:
                emit(f"回滚失败：{src.name}：{rollback_exc}", "error")
        journal.state = "rolled_back"
        journal_mod.write_journal(journal)
        return ExecutionResult(
            total=total, done=0, state="已回滚", journal_id=journal.id,
            mode=mode, errors=[str(exc)],
        )

    journal.state = "committed"
    path = journal_mod.write_journal(journal)
    return ExecutionResult(
        total=total, done=total, state="已完成", journal_id=journal.id,
        journal_path=path, mode=mode,
    )


def _apply_copy(
    pairs: list[tuple[Path, Path]],
    journal: journal_mod.Journal,
    emit: EventFn,
) -> ExecutionResult:
    """复制模式：源文件保留，直接写出目标副本；中途失败删掉已写的那些。"""
    total = len(pairs)
    copied: list[Path] = []
    try:
        for index, (src, dst) in enumerate(pairs):
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(long_path(src), long_path(dst))
            copied.append(dst)
            emit(f"[{index + 1}/{total}] {src.name} → {dst.name}（原文件保留）", "ok")
    except OSError as exc:
        emit(f"复制中断：{exc}，删除本次已写入的副本", "error")
        for path in copied:
            try:
                if path.exists():
                    path.unlink()
            except OSError as rollback_exc:
                emit(f"删除失败：{path.name}：{rollback_exc}", "error")
        journal.state = "rolled_back"
        journal_mod.write_journal(journal)
        return ExecutionResult(
            total=total, done=0, state="已回滚", journal_id=journal.id,
            mode=MODE_COPY, errors=[str(exc)],
        )

    journal.state = "committed"
    path = journal_mod.write_journal(journal)
    return ExecutionResult(
        total=total, done=total, state="已完成", journal_id=journal.id,
        journal_path=path, mode=MODE_COPY,
    )


def undo(journal: journal_mod.Journal, on_event: EventFn | None = None) -> ExecutionResult:
    """按日志反向执行。移动模式走两阶段搬回去，复制模式删掉复制出去的副本。"""
    emit: EventFn = on_event or (lambda _msg, _level: None)

    if getattr(journal, "mode", MODE_MOVE) == MODE_COPY:
        removed = 0
        missing = 0
        errors: list[str] = []
        for entry in journal.items:
            target = Path(entry["to"])
            if not target.exists():
                missing += 1
                continue
            try:
                target.unlink()
                removed += 1
                emit(f"删除副本 {target.name}", "ok")
            except OSError as exc:
                errors.append(f"{target.name}：{exc}")
                emit(f"删除失败：{target.name}：{exc}", "error")
        journal.state = "undone"
        journal_mod.write_journal(journal)
        return ExecutionResult(
            total=len(journal.items),
            done=removed,
            state=f"已删除 {removed} 个副本" + (f"，{missing} 个已不存在" if missing else ""),
            journal_id=journal.id,
            mode=MODE_COPY,
            errors=errors,
        )

    pairs = [(Path(item["to"]), Path(item["from"])) for item in journal.items]
    result = apply(pairs, on_event, MODE_MOVE)
    result.journal_id = journal.id
    return result
