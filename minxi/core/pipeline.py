"""配对流水线：扫描两侧目录 → 规则配对 → 可选大模型仲裁。

CLI 与 GUI 共用这一段。两边只是呈现方式不同，判定结果必须一致；
否则「界面一套、命令行另一套」是迟早会出事故的根源。

这里不打印、不抛给用户看的异常：只把状态和细节塞进 MatchRun，
由调用方决定用终端表格还是预览表呈现。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from . import fs, llm, match, media

# 字幕侧默认收常见外挂字幕格式（与「剧集字幕检查」的外挂字幕集合一致）。
# 配对只看文件名，目标名沿用每份字幕自己的扩展名，所以 ASS / SRT / VTT 各归各的格式。
DEFAULT_SUB_EXTS: tuple[str, ...] = (
    ".ass", ".ssa", ".srt", ".vtt", ".sub", ".idx", ".sup", ".smi", ".ttml",
)
DEFAULT_VIDEO_EXTS: tuple[str, ...] = (".mkv",)


@dataclass
class MatchRun:
    """一次「扫描 + 配对」的完整结果。"""

    sub_root: Path
    video_root: Path
    sub_exts: tuple[str, ...] = DEFAULT_SUB_EXTS
    video_exts: tuple[str, ...] = DEFAULT_VIDEO_EXTS
    recursive: bool = False
    subs: list[Path] = field(default_factory=list)
    videos: list[Path] = field(default_factory=list)
    sub_skipped: list[tuple[Path, str]] = field(default_factory=list)
    video_skipped: list[tuple[Path, str]] = field(default_factory=list)
    result: match.MatchResult = field(default_factory=match.MatchResult)
    llm_status: str = "未请求"
    llm_detail: str = ""
    llm_added: int = 0
    applied: int = 0

    @property
    def sub_missing(self) -> bool:
        return not self.sub_root.is_dir()

    @property
    def video_missing(self) -> bool:
        return not self.video_root.is_dir()

    @property
    def pending(self) -> int:
        return len(self.result.unmatched)

    @property
    def paired(self) -> int:
        return len(self.result.pairs)

    def summary(self) -> str:
        bits = [
            f"字幕 {len(self.subs)} 个",
            f"视频 {len(self.videos)} 个",
            f"配对 {self.paired} 条",
        ]
        if self.pending:
            bits.append(f"待定 {self.pending} 条")
        if self.llm_added:
            bits.append(f"AI 补配 {self.llm_added} 条")
        return " · ".join(bits)


def scan_inputs(
    sub_dir: str | Path,
    video_dir: str | Path,
    *,
    recursive: bool = False,
    sub_exts: tuple[str, ...] = DEFAULT_SUB_EXTS,
    video_exts: tuple[str, ...] = DEFAULT_VIDEO_EXTS,
) -> MatchRun:
    """扫描字幕与视频目录。字幕侧不套排除词，避免误伤正片字幕。"""
    run = MatchRun(
        sub_root=Path(sub_dir).expanduser(),
        video_root=Path(video_dir).expanduser(),
        sub_exts=sub_exts,
        video_exts=video_exts,
        recursive=recursive,
    )
    if run.sub_missing or run.video_missing:
        return run

    sub_scan = fs.scan(run.sub_root, recursive=recursive, exts=sub_exts, excludes=())
    video_scan = fs.scan(run.video_root, recursive=recursive, exts=video_exts, excludes=())

    run.subs = sub_scan.files
    run.videos = video_scan.files
    run.sub_skipped = sub_scan.skipped
    run.video_skipped = video_scan.skipped
    return run


def subdir_evidence(root: Path, exts: str | Iterable[str]) -> str:
    """子目录里有目标文件时返回证据句，供 CLI 与界面各自补上建议。

    典型场景：用户没勾递归，但 BDRip 的视频都在「第一季/」「Vol.1/」里，
    界面直接回一句「0 个」会让人以为目录选错了。``exts`` 可以是单个扩展名
    或一组扩展名（字幕侧可能同时收 ass / srt / vtt 等多种格式）。
    """
    if isinstance(exts, str):
        wanted: tuple[str, ...] = (exts,)
    else:
        wanted = tuple(ext for ext in exts if ext)
    if not wanted:
        return ""
    try:
        for entry in root.iterdir():
            if not entry.is_dir():
                continue
            if any(next(entry.rglob(f"*{ext}"), None) is not None for ext in wanted):
                label = " / ".join(wanted)
                return f"「{entry.name}」等子目录里有 {label} 文件"
    except OSError:
        return ""
    return ""


def pair(
    run: MatchRun,
    *,
    policy: str = "auto",
    llm_cfg: llm.LlmConfig | None = None,
    use_cache: bool = True,
) -> MatchRun:
    """在已扫描的结果上做规则配对，必要时把待定项交给大模型。

    每次都从零重算规则部分，所以重复调用不会产生重复条目。
    """
    run.result = match.match(run.subs, run.videos, policy)
    run.llm_status = "未请求"
    run.llm_detail = ""
    run.llm_added = 0

    if llm_cfg is None:
        return run

    pending = [p for p, _ in run.result.unmatched]
    remaining = [v.path for v in run.result.unused_videos]

    if not pending:
        run.llm_status = "无需调用"
        run.llm_detail = "规则已全部配上"
        return run
    if not remaining:
        run.llm_status = "无候选"
        run.llm_detail = "没有剩余视频可供模型选择"
        return run
    if not llm_cfg.ready:
        run.llm_status = "未配置"
        run.llm_detail = "缺少 API Key"
        return run

    try:
        mapping, _still, cached = llm.request_mapping(
            llm_cfg,
            [p.name for p in pending],
            [v.name for v in remaining],
            use_cache=use_cache,
        )
    except llm.LlmError as exc:
        run.llm_status = "失败"
        run.llm_detail = str(exc)
        return run

    reasons = {p: r for p, r in run.result.unmatched}
    used = {p.target.name.lower() for p in run.result.pairs}
    used.update(v.name.lower() for v in remaining)

    recovered: list[Path] = []
    dropped: dict[Path, str] = {}
    # 一个视频可以收简、繁、日多份字幕，不同格式（.ass / .srt）也各有各的名字；
    # 同一视频 + 同一语言 + 同一扩展名出现两次才是冲突。
    taken: dict[tuple[str, str, str], Path] = {}
    for sub_idx, video_idx in sorted(mapping.items()):
        sub_path = pending[sub_idx]
        video_path = remaining[video_idx]
        sub_info = media.parse(sub_path)
        video_info = media.parse(video_path)

        slot = (str(video_path).lower(), sub_info.lang or "", sub_path.suffix.lower())
        if slot in taken:
            dropped[sub_path] = f"与 {taken[slot].name} 语言相同，同一视频只保留一份"
            continue
        taken[slot] = sub_path

        run.result.pairs.append(
            match.Pair(
                sub=sub_info,
                video=video_info,
                target=match.target_name(video_path, sub_path, sub_info.lang, used),
                score=0.5,
                reason="大模型判定",
                by_llm=True,
            )
        )
        recovered.append(sub_path)

    run.result.unmatched = [
        (p, dropped.get(p) or reasons.get(p, "")) for p in pending if p not in recovered
    ]
    matched = {str(p.video.path).lower() for p in run.result.pairs}
    run.result.unused_videos = [
        v for v in run.result.unused_videos if str(v.path).lower() not in matched
    ]
    run.llm_added = len(recovered)
    run.llm_status = "缓存" if cached else "在线"
    detail = f"模型补上 {len(recovered)} 条，仍待定 {len(run.result.unmatched)} 条"
    if dropped:
        detail += f"（{len(dropped)} 条因同视频同语言被退回）"
    run.llm_detail = detail
    return run
