"""内置视频播放器的外挂字幕：查找同名字幕、解析成统一时间轴、按播放位置取词。

只依赖标准库与已有的 ``ass`` / ``srt`` 解析器，不碰 Qt，方便命令行与单元测试直接使用。

匹配规则与字幕检查 / 动漫管理保持一致：视频同目录下，字幕文件名主干与视频名相同，
或是「视频名 + 分隔符 + 语言标记」（如 ``video.sc.ass`` / ``video.chs.srt``）。
同名有多个时优先简体中文标记，其次无标记，再繁体、其他语言；同语言优先 ASS/SSA。
"""

from __future__ import annotations

import bisect
import html
import re
from dataclasses import dataclass, field
from pathlib import Path

from .ass import AssFile
from .srt import SubtitleFile

VIDEO_EXTS: tuple[str, ...] = (".mp4", ".mkv")
SUBTITLE_EXTS: tuple[str, ...] = (".ass", ".ssa", ".srt", ".vtt")

# ASS 里 `0:00:01.23`（百分之一秒，位数不定）
_ASS_TIME = re.compile(r"^\s*(\d+):(\d{2}):(\d{2})[.,](\d+)\s*$")
# ASS 覆盖标签 {\an8} {\pos(...)} 等
_ASS_TAG = re.compile(r"\{[^}]*\}")
# SRT / VTT 常见的内联标签 <i> <font ...> <c.xxx> 等
_PLAIN_TAG = re.compile(r"<[^>]+>")
_TOKEN_SPLIT = re.compile(r"[._\-\s]+")

_SIMPLIFIED_TAGS = frozenset(
    {"sc", "chs", "zh-cn", "zh-hans", "zhcn", "gb", "简", "简体", "简中", "简体中文"}
)
_TRADITIONAL_TAGS = frozenset(
    {"tc", "cht", "zh-tw", "zh-hk", "zh-hant", "zhhk", "繁", "繁體", "繁体", "繁體中文"}
)
_EXT_RANK = {".ass": 0, ".ssa": 1, ".srt": 2, ".vtt": 3}


@dataclass(frozen=True)
class SubtitleCue:
    """一条字幕：毫秒时间轴 + 已去掉样式标签的纯文本。"""

    start_ms: int
    end_ms: int
    text: str


@dataclass
class SubtitleTrack:
    """一份已解析的字幕轨道。解析失败时 ``cues`` 为空、``error`` 给出原因。"""

    path: Path
    kind: str = ""
    cues: list[SubtitleCue] = field(default_factory=list)
    error: str = ""
    _starts: list[int] = field(default_factory=list, init=False, repr=False)
    _max_span: int = field(default=0, init=False, repr=False)

    def __post_init__(self) -> None:
        self.cues.sort(key=lambda cue: (cue.start_ms, cue.end_ms))
        self._starts = [cue.start_ms for cue in self.cues]
        self._max_span = max(
            (max(0, cue.end_ms - cue.start_ms) for cue in self.cues), default=0
        )

    @property
    def ok(self) -> bool:
        return not self.error and bool(self.cues)

    @property
    def cue_count(self) -> int:
        return len(self.cues)

    def text_at(self, position_ms: int) -> str:
        """当前播放位置应显示的字幕文本；没有则返回空字符串。"""
        if not self.cues:
            return ""
        pos = int(position_ms)
        if pos < self._starts[0]:
            return ""
        index = bisect.bisect_right(self._starts, pos) - 1
        if index < 0:
            return ""
        lower = pos - self._max_span
        active: list[SubtitleCue] = []
        for cursor in range(index, -1, -1):
            cue = self.cues[cursor]
            if cue.start_ms < lower:
                break
            if cue.start_ms <= pos < cue.end_ms:
                active.append(cue)
        if not active:
            return ""
        active.reverse()
        # 同一时间点重叠的轨道（比如 ASS 的 OP 歌词 + 对白）按时间顺序叠在一起
        seen: list[str] = []
        for cue in active:
            if cue.text and cue.text not in seen:
                seen.append(cue.text)
        return "\n".join(seen)


def _ass_time_ms(value: str) -> int:
    match = _ASS_TIME.match(value or "")
    if not match:
        return 0
    hour, minute, second, frac = match.groups()
    millis = int(frac.ljust(3, "0")[:3])
    return ((int(hour) * 60 + int(minute)) * 60 + int(second)) * 1000 + millis


def _clean_ass_text(raw: str) -> str:
    text = _ASS_TAG.sub("", raw or "")
    text = text.replace("\\N", "\n").replace("\\n", "\n").replace("\\h", " ")
    lines = [line.strip() for line in text.split("\n")]
    return "\n".join(line for line in lines if line).strip()


def _clean_plain_text(raw: str) -> str:
    text = _PLAIN_TAG.sub("", raw or "")
    text = html.unescape(text)
    lines = [line.strip() for line in text.replace("\r\n", "\n").split("\n")]
    return "\n".join(line for line in lines if line).strip()


def load_track(path: Path | str) -> SubtitleTrack:
    """解析 ASS / SSA / SRT / VTT 字幕。任何损坏都收敛到 ``error``，不抛异常。"""
    target = Path(path)
    suffix = target.suffix.lower()
    kind = suffix.lstrip(".")
    if suffix not in SUBTITLE_EXTS:
        return SubtitleTrack(
            path=target,
            kind=kind,
            error=f"不支持的字幕格式：{suffix or '无后缀'}",
        )

    cues: list[SubtitleCue] = []
    try:
        if suffix in (".ass", ".ssa"):
            parsed = AssFile.parse(target)
            for event in parsed.events:
                if event.kind != "dialogue":
                    continue
                start_ms = _ass_time_ms(event.values.get("Start", ""))
                end_ms = _ass_time_ms(event.values.get("End", ""))
                text = _clean_ass_text(event.text)
                if text and end_ms > start_ms:
                    cues.append(SubtitleCue(start_ms, end_ms, text))
        else:
            parsed = SubtitleFile.parse(target)
            for cue in parsed.cues:
                start_ms = int(round(cue.start * 1000))
                end_ms = int(round(cue.end * 1000))
                text = _clean_plain_text(cue.text)
                if text and end_ms > start_ms:
                    cues.append(SubtitleCue(start_ms, end_ms, text))
    except Exception as exc:  # noqa: BLE001 - 坏字幕不能把播放器带崩
        return SubtitleTrack(
            path=target,
            kind=kind,
            error=f"字幕解析失败：{type(exc).__name__}: {exc}",
        )

    if not cues:
        return SubtitleTrack(path=target, kind=kind, error="字幕里没有可显示的文本。")
    return SubtitleTrack(path=target, kind=kind, cues=cues)


def _subtitle_rank(video_stem: str, subtitle: Path) -> tuple[int, int, str]:
    stem = subtitle.stem
    video_cf = video_stem.casefold()
    sub_cf = stem.casefold()
    if sub_cf == video_cf:
        extra = ""
    else:
        extra = sub_cf[len(video_cf) :].strip(" ._-")
    tokens = {token for token in _TOKEN_SPLIT.split(extra) if token}
    if tokens & _SIMPLIFIED_TAGS:
        lang = 0
    elif not tokens:
        lang = 1
    elif tokens & _TRADITIONAL_TAGS:
        lang = 2
    else:
        lang = 3
    ext = _EXT_RANK.get(subtitle.suffix.lower(), 9)
    return (lang, ext, subtitle.name.casefold())


def find_subtitles(video_path: Path | str) -> list[Path]:
    """找出与视频同目录、同名的字幕文件（含 ``视频名.语言.ass`` 这类变体）。"""
    video = Path(video_path)
    stem = video.stem
    if not stem:
        return []
    stem_cf = stem.casefold()
    try:
        entries = list(video.parent.iterdir())
    except OSError:
        return []

    found: list[Path] = []
    for entry in entries:
        try:
            if not entry.is_file():
                continue
        except OSError:
            continue
        if entry.suffix.lower() not in SUBTITLE_EXTS:
            continue
        sub_cf = entry.stem.casefold()
        if (
            sub_cf == stem_cf
            or sub_cf.startswith(stem_cf + ".")
            or sub_cf.startswith(stem_cf + " ")
        ):
            found.append(entry)
    found.sort(key=lambda path: _subtitle_rank(stem, path))
    return found


def format_ms(milliseconds: int) -> str:
    """毫秒 → ``MM:SS``（超过一小时为 ``H:MM:SS``）。"""
    total = max(0, int(milliseconds)) // 1000
    hours, rem = divmod(total, 3600)
    minutes, seconds = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"
