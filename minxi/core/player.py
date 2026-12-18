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
# ASS 覆盖标签 {...}；里面可能带 \p1 矢量绘图、\pos / \move 坐标
_ASS_TAG = re.compile(r"\{([^}]*)\}")
_ASS_DRAWING = re.compile(r"\\p(\d+)")
_ASS_POS = re.compile(
    r"\\(?:pos|move)\(\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)"
)
# 注音 / 振假名样式在纯文本叠层里没法排在汉字上方，单独成行只会像杂字
_RUBY_STYLE = re.compile(
    r"furigana|ruby|rubi|注音|假名|振り仮名|ふりがな", re.IGNORECASE
)
# 同一行卡拉 OK 逐字事件允许的 y 抖动（像素）
_ROW_MERGE_TOLERANCE = 10.0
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
    """一条字幕：毫秒时间轴 + 已去掉样式标签的纯文本。

    ASS 里带 ``\\pos`` / ``\\move`` 的歌词或字幕会额外记录 ``style`` / ``x`` /
    ``row``（纵向坐标），叠加时把同一行的逐字事件按 x 拼回一行文字。
    """

    start_ms: int
    end_ms: int
    text: str
    style: str = ""
    x: float | None = None
    row: float | None = None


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
        return _compose_active(active)


def _compose_active(active: list[SubtitleCue]) -> str:
    """把同一时刻生效的字幕排成几行。

    - 普通字幕（无坐标）：按时间顺序每条一行，保持原有行为；
    - 带 ``\\pos`` 的逐字歌词 / 分列字幕（如 B 站式 OP 特效字幕）：同一纵向位置的
      碎片按 x 从左到右拼回一行，避免每个字各占一行；纵向按位置排序；
    - 行与行之间先按最早开始时间排，同一时间再按纵向坐标（上 → 下）。
    """
    blocks: list[tuple[tuple[int, float], str]] = []
    positioned: list[SubtitleCue] = []
    for order, cue in enumerate(active):
        text = (cue.text or "").strip()
        if not text:
            continue
        if cue.row is None or cue.x is None:
            # 无坐标字幕：保留每条一行；排序键先看开始时间，再看原始叠放顺序
            blocks.append(((int(cue.start_ms), 1e6 + order), text))
        else:
            positioned.append(cue)

    clusters: list[list[SubtitleCue]] = []
    for cue in sorted(
        positioned,
        key=lambda item: (
            item.row if item.row is not None else 0.0,
            item.x if item.x is not None else 0.0,
            item.start_ms,
        ),
    ):
        row = cue.row if cue.row is not None else 0.0
        if clusters:
            last = clusters[-1]
            last_row = sum((c.row if c.row is not None else 0.0) for c in last) / len(last)
            if abs(row - last_row) <= _ROW_MERGE_TOLERANCE:
                last.append(cue)
                continue
        clusters.append([cue])

    for cluster in clusters:
        cluster.sort(
            key=lambda item: (
                item.x if item.x is not None else 0.0,
                item.start_ms,
            )
        )
        single = len(cluster) == 1
        pieces: list[str] = []
        prev_text = ""
        prev_x: float | None = None
        for cue in cluster:
            part = cue.text if single else cue.text.replace("\n", " ").strip()
            part = part.strip()
            if not part:
                continue
            x = cue.x if cue.x is not None else 0.0
            # 同一行里不同图层重复写了同一个字（描边 / 阴影层）时不要叠成两遍
            if prev_x is not None and part == prev_text and abs(x - prev_x) <= 8.0:
                continue
            pieces.append(part)
            prev_text = part
            prev_x = x
        merged = "".join(pieces).strip()
        if not merged:
            continue
        start = min(int(cue.start_ms) for cue in cluster)
        avg_row = sum((c.row if c.row is not None else 0.0) for c in cluster) / len(cluster)
        blocks.append(((start, avg_row), merged))

    blocks.sort(key=lambda item: item[0])
    seen: list[str] = []
    for _key, text in blocks:
        if text not in seen:
            seen.append(text)
    return "\n".join(seen)


def _ass_position(raw: str) -> tuple[float | None, float | None]:
    """取 ASS 事件第一个 ``\\pos(x,y)`` 或 ``\\move(x1,y1,...)`` 的坐标。"""
    match = _ASS_POS.search(raw or "")
    if not match:
        return None, None
    return float(match.group(1)), float(match.group(2))


def _strip_ass_drawings(raw: str) -> str:
    """去掉覆盖标签，并丢弃 ``\\p1`` 等矢量绘图段的坐标命令文字。

    ASS 的标题特效 / 歌词底框会写 ``{\\p1}m 0 0 l 100 0 ...``，这些 m / l 坐标
    不是字幕文字；带 ``\\p0`` 的部分切回普通文字后照常保留。
    """
    raw = raw or ""
    pieces: list[str] = []
    drawing = 0
    pos = 0
    for match in _ASS_TAG.finditer(raw):
        if drawing == 0:
            pieces.append(raw[pos : match.start()])
        for mark in _ASS_DRAWING.finditer(match.group(1)):
            drawing = int(mark.group(1))
        pos = match.end()
    if drawing == 0:
        pieces.append(raw[pos:])
    return "".join(pieces)


def _ass_time_ms(value: str) -> int:
    match = _ASS_TIME.match(value or "")
    if not match:
        return 0
    hour, minute, second, frac = match.groups()
    millis = int(frac.ljust(3, "0")[:3])
    return ((int(hour) * 60 + int(minute)) * 60 + int(second)) * 1000 + millis


def _clean_ass_text(raw: str) -> str:
    text = _strip_ass_drawings(raw)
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
                style = str(event.values.get("Style") or "").strip()
                if _RUBY_STYLE.search(style):
                    continue
                start_ms = _ass_time_ms(event.values.get("Start", ""))
                end_ms = _ass_time_ms(event.values.get("End", ""))
                text = _clean_ass_text(event.text)
                if not text or end_ms <= start_ms:
                    continue
                x, row = _ass_position(event.text)
                cues.append(
                    SubtitleCue(
                        start_ms,
                        end_ms,
                        text,
                        style=style,
                        x=x,
                        row=row,
                    )
                )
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
