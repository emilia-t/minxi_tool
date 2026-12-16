"""MKV 剧集字幕检查：扫一个目录，回答「每个视频到底有没有字幕」。

字幕有两种存在方式，都要看，而且来历完全不同：

* **内嵌**（软字幕）：字幕轨封在 MKV 里，靠 ``mkv.py`` 解析容器得到。
  它和「硬字幕」不是一回事——压在画面里的硬字幕在容器里没有任何痕迹，
  这里不做判断，也不假装能判断。
* **外挂**：视频旁边放着同名（或以视频名打头）的 ``.ass/.srt/...``，
  播放器靠文件名自动挂载。这一类同时看语言标记，因为「有字幕」和
  「有中文字幕」往往是两个问题。

**分门别类**：同一个作品的多集归到一组，组内按季/集号排。作品名沿用
``media.guess_title`` 的判定——它已经在重命名工具里被大量真实命名验证过，
这里不另起一套，免得多一个「界面说 A、命令行说 B」的地方。

**疑似外挂**：字幕命名和视频对不上（常见于字幕组用了另一套命名）时，
只要在同一目录层级、集号相同、作品名对得上，就单独标成「疑似」。
它不等于「有字幕」，但比直接报「无字幕」有用得多——那正是需要人去改名的情况。
"""

from __future__ import annotations

import bisect
import csv
from dataclasses import dataclass, field
from pathlib import Path

from . import fs, mkv, media, split

# 视频默认只看 MKV（本功能的名字就叫 MKV 剧集字幕检查）
VIDEO_EXTS: tuple[str, ...] = (".mkv",)

# 外挂字幕的扩展名。.sub/.idx 是 VobSub 一对，.sup 是 PGS，都算外挂字幕。
EXTERNAL_EXTS: tuple[str, ...] = (
    ".ass", ".ssa", ".srt", ".vtt", ".sub", ".idx", ".sup", ".smi", ".ttml",
)

# 常见的外挂字幕子目录：BDRip 习惯把字幕单独放一层
SUB_DIR_NAMES: tuple[str, ...] = (
    "subs", "sub", "subtitles", "subtitle", "caption", "captions",
    "字幕", "字幕文件", "外挂字幕", "外挂",
)

# 能解析内嵌轨道的容器。别的容器照常统计外挂，但内嵌一栏写「未支持」
PARSEABLE_EXTS: tuple[str, ...] = (".mkv", ".webm", ".mka", ".mks")

STATUS_BOTH = "内嵌 + 外挂"
STATUS_EMBEDDED = "仅内嵌"
STATUS_EXTERNAL = "仅外挂"
STATUS_LOOSE = "疑似外挂"
STATUS_NONE = "无字幕"
STATUS_ERROR = "读取失败"
STATUS_PARTIAL = "外挂（容器读取失败）"
STATUS_NO_EXTERNAL = "无外挂"
STATUS_NO_EMBEDDED = "无内嵌"
STATUS_SKIPPED = "未检查"

# 算「有字幕」的结论：疑似也算有线索，容器读不开但外挂还在也算
_OK_STATUSES = frozenset(
    {STATUS_BOTH, STATUS_EMBEDDED, STATUS_EXTERNAL, STATUS_LOOSE, STATUS_PARTIAL}
)

# 组内排序：正片在前，剧场版/迷你动画跟着，其余特典按「离正片多远」往后排。
# 菜单、CM、采访这类纯附件性质的放最后，扫表时不该挡在前面。
_KIND_ORDER = {
    media.KIND_NORMAL: 0,
    media.KIND_MOVIE: 1,
    media.KIND_MINI: 2,
    media.KIND_OVA: 3,
    media.KIND_SP: 4,
    media.KIND_NC: 5,
    media.KIND_PV: 6,
    media.KIND_CM: 7,
    media.KIND_REMIX: 8,
    media.KIND_MUSIC: 9,
    media.KIND_IV: 10,
    media.KIND_DRAMA: 11,
    media.KIND_MENU: 12,
}

# 结论的严重程度：数字越小越需要人去处理。界面按「结论」排序时用它，
# 顺序是「压根没字幕」→「读不出来」→「疑似/只有外挂」→「内嵌齐全」。
_STATUS_RANK = {
    STATUS_NONE: 0,
    STATUS_ERROR: 1,
    STATUS_LOOSE: 2,
    STATUS_PARTIAL: 3,
    STATUS_EXTERNAL: 4,
    STATUS_EMBEDDED: 5,
    STATUS_BOTH: 6,
    STATUS_NO_EXTERNAL: 7,
    STATUS_NO_EMBEDDED: 8,
    STATUS_SKIPPED: 9,
}

_LANG_VARIANT = {"hans": "简", "hant": "繁"}


@dataclass(frozen=True)
class ExternalSub:
    """一个外挂字幕文件，连同从文件名里读出的语言标记。"""

    path: Path
    languages: tuple[tuple[str, str], ...] = ()  # (语言代码, 中文变体)
    flags: tuple[str, ...] = ()

    @property
    def labels(self) -> tuple[str, ...]:
        out: list[str] = []
        for code, variant in self.languages:
            label = _LANG_VARIANT.get(variant) if code == "zh" else None
            out.append(label or mkv.short_lang(code))
        return tuple(out)

    def describe(self) -> str:
        bits = ["".join(self.labels) or "未标注语言", self.path.suffix.lstrip(".").upper()]
        if self.flags:
            bits.append("/".join(self.flags))
        return "·".join(bits)


def external_sub(path: Path) -> ExternalSub:
    """从外挂字幕文件名里读语言。``…[FLAC].scjp.ass`` → 简 + 日。"""
    suffix = split.parse_suffix(path.stem)
    languages = tuple((token.code, token.variant) for token in suffix.tokens)
    return ExternalSub(path=path, languages=languages, flags=suffix.flags)


@dataclass
class EpisodeCheck:
    """一个视频的检查结果。"""

    video: Path
    parsed: media.MediaInfo
    info: mkv.MkvInfo | None = None
    external: list[ExternalSub] = field(default_factory=list)
    loose: list[ExternalSub] = field(default_factory=list)
    embedded_checked: bool = True
    external_checked: bool = True
    unsupported: bool = False

    # ---------------------------------------------------------------- 判定

    @property
    def embedded(self) -> list[mkv.Track]:
        return self.info.subtitles if self.info is not None else []

    @property
    def has_embedded(self) -> bool:
        return bool(self.embedded)

    @property
    def has_external(self) -> bool:
        return bool(self.external)

    @property
    def has_subtitle(self) -> bool:
        return self.has_embedded or self.has_external

    @property
    def status(self) -> str:
        """结论。某一侧没查时，结论只说查过的那一侧，不冒充「全都有」或「全没有」。"""
        if not self.embedded_checked and not self.external_checked:
            return STATUS_SKIPPED
        if self.embedded_checked and self.info is not None and self.info.error:
            # 容器读不开不代表没字幕，只代表这半边没结论
            return STATUS_PARTIAL if self.has_external else STATUS_ERROR
        if not self.embedded_checked:
            if self.has_external:
                return STATUS_EXTERNAL
            return STATUS_LOOSE if self.loose else STATUS_NO_EXTERNAL
        if self.has_embedded and self.has_external:
            return STATUS_BOTH
        if self.has_embedded:
            return STATUS_EMBEDDED
        if self.has_external:
            return STATUS_EXTERNAL
        if self.loose:
            return STATUS_LOOSE
        return STATUS_NONE if self.external_checked else STATUS_NO_EMBEDDED

    @property
    def ok(self) -> bool:
        """有字幕（含「疑似外挂」）。没有字幕或读不出来都算不 OK。"""
        return self.status in _OK_STATUSES

    # ---------------------------------------------------------------- 呈现

    @property
    def episode_label(self) -> str:
        """集号列。非正片类型带前缀，`OVA02`、`Menu1` 比裸的「02」说明问题。"""
        parsed = self.parsed
        tag = parsed.kind_tag
        if parsed.episode is None:
            # 没有编号的（SP、NC、剧场版）直接用类型名；正片没集号就留个破折号
            return parsed.kind_label if tag else "—"
        if parsed.season is not None:
            return f"S{parsed.season:02d}E{parsed.episode:02d}"
        if tag:
            return f"{tag}{parsed.episode:02d}"
        return f"{parsed.episode:02d}"

    @property
    def embedded_text(self) -> str:
        if not self.embedded_checked:
            return "未检查"
        if self.unsupported:
            return "未支持"
        if self.info is not None and self.info.error:
            return "读取失败"
        return self.info.subtitle_summary() if self.info is not None else "—"

    @property
    def external_text(self) -> str:
        if not self.external_checked:
            return "未检查"
        if self.external:
            # 按文件列出语言组合：「2 个 · 简日 / 繁日」比「2 个 · 简/日/繁」更贴近
            # 实际看到的东西——两种语言的组合就是两份不同的文件。
            combos: list[str] = []
            for sub in self.external:
                combo = "".join(sub.labels) or "未标注"
                if combo not in combos:
                    combos.append(combo)
            return f"{len(self.external)} 个 · {' / '.join(combos)}"
        if self.loose:
            label = "".join(self.loose[0].labels) or "未标注"
            return f"疑似 {len(self.loose)} 个 · {label}"
        return "无"

    @property
    def detail(self) -> str:
        """tooltip：把每条内嵌轨道和外挂文件都列出来。"""
        lines = [str(self.video)]
        if self.info is not None:
            if self.info.error:
                lines.append(f"容器：{self.info.error}")
            elif self.info.tracks:
                lines.append("容器轨道：")
                lines.extend("  " + line for line in self.info.describe_tracks().splitlines())
        if self.external:
            lines.append("外挂字幕：")
            lines.extend(f"  {sub.path.name}（{sub.describe()}）" for sub in self.external)
        if self.loose:
            lines.append("疑似外挂（命名不一致）：")
            lines.extend(f"  {sub.path}" for sub in self.loose)
        return "\n".join(lines)


def status_rank(status: str) -> int:
    """结论的严重程度，越小越该先看。表格按「结论」排序时用它。"""
    return _STATUS_RANK.get(status, 99)


def episode_sort_key(entry: EpisodeCheck) -> tuple:
    """默认顺序：正片按季/集号，特典排在后面，同集号按文件名自然序。

    界面和扫描结果共用这一份，免得「表格里的顺序」和「CSV 里的顺序」不一致。
    """
    parsed = entry.parsed
    return (
        _KIND_ORDER.get(parsed.kind, 9),
        parsed.season if parsed.season is not None else 0,
        parsed.episode if parsed.episode is not None else 9999,
        fs.natural_key(entry.video.name),
    )


@dataclass
class EpisodeGroup:
    """同一个作品的一组视频。"""

    title: str
    parent: Path
    episodes: list[EpisodeCheck] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.episodes)

    @property
    def ok_count(self) -> int:
        return sum(1 for entry in self.episodes if entry.ok)

    @property
    def missing(self) -> list[EpisodeCheck]:
        return [entry for entry in self.episodes if not entry.ok]

    def header_text(self) -> str:
        text = f"{self.title}（{self.total} 集"
        if self.missing:
            text += f"，{len(self.missing)} 集无字幕）"
        else:
            text += "，全部有字幕）"
        return text


# 树里那行组头最多列几个缺失集号，再多就只报数字
GROUP_HEAD_LIMIT = 8


def group_head_text(
    group: EpisodeGroup,
    episodes: list[EpisodeCheck] | None = None,
    folder: str = "",
) -> str:
    """作品行（树里的父节点）要显示的文字。

    episodes 传「当前筛选后要显示的那几集」，这样按了「仅显示缺字幕」时，
    组头的集数与缺集列表会跟着一起变，而不是永远报全量。

    缺集号会直接列出来——收起整部作品时，这一行就是唯一的线索。
    但没编号的特典集号会退化成同一个类型标签（三个「预告/PV」），
    这种情况退回数字，免得组头变成复读机。
    """
    items = list(group.episodes if episodes is None else episodes)
    text = group.title
    if folder:
        text += f" · {folder}"
    text += f" · {len(items)} 集"

    missing = [entry for entry in items if not entry.ok]
    if not missing:
        return text + " · 全部有字幕"

    labels: list[str] = []
    for entry in missing:
        if entry.episode_label not in labels:
            labels.append(entry.episode_label)
    if len(labels) == len(missing) and len(labels) <= GROUP_HEAD_LIMIT:
        return text + f" · 缺 {'/'.join(labels)}"
    return text + f" · 缺 {len(missing)} 集"


FILTER_ALL = "all"
FILTER_MISSING = "missing"
FILTER_HAS = "has"


def filter_episodes(
    episodes: list[EpisodeCheck], mode: str = FILTER_ALL
) -> list[EpisodeCheck]:
    """按「有没有字幕」筛一组结果。

    这是纯呈现层的筛选：结论早就判完了，这里只是挑哪几行显示。``mode``
    认不出来时原样返回，界面上「两个都不按」就等于 ``FILTER_ALL``。
    """
    if mode == FILTER_MISSING:
        return [entry for entry in episodes if not entry.ok]
    if mode == FILTER_HAS:
        return [entry for entry in episodes if entry.ok]
    return list(episodes)


@dataclass
class CheckReport:
    root: Path
    groups: list[EpisodeGroup] = field(default_factory=list)
    skipped: list[tuple[Path, str]] = field(default_factory=list)
    video_exts: tuple[str, ...] = VIDEO_EXTS
    recursive: bool = False
    embedded_checked: bool = True
    external_checked: bool = True

    @property
    def missing_root(self) -> bool:
        return not self.root.is_dir()

    @property
    def entries(self) -> list[EpisodeCheck]:
        return [entry for group in self.groups for entry in group.episodes]

    @property
    def total(self) -> int:
        return sum(group.total for group in self.groups)

    @property
    def with_subtitle(self) -> int:
        return sum(1 for entry in self.entries if entry.ok)

    @property
    def without_subtitle(self) -> list[EpisodeCheck]:
        return [entry for entry in self.entries if not entry.ok]

    @property
    def embedded_count(self) -> int:
        return sum(1 for entry in self.entries if entry.has_embedded)

    @property
    def external_count(self) -> int:
        return sum(1 for entry in self.entries if entry.has_external)

    @property
    def loose_count(self) -> int:
        return sum(1 for entry in self.entries if entry.loose and not entry.has_external)

    def count_of(self, status: str) -> int:
        return sum(1 for entry in self.entries if entry.status == status)

    def summary(self) -> str:
        if self.missing_root:
            return f"目录不存在：{self.root}"
        if not self.total:
            return "没有找到视频文件"
        bits = [
            f"{len(self.groups)} 部作品",
            f"{self.total} 个视频",
            f"有字幕 {self.with_subtitle}",
        ]
        if self.embedded_checked:
            bits.append(f"内嵌 {self.embedded_count}")
        if self.external_checked:
            bits.append(f"外挂 {self.external_count}")
            if self.loose_count:
                bits.append(f"疑似 {self.loose_count}")
        missing = len(self.without_subtitle)
        bits.append(f"无字幕 {missing}" if missing else "全部有字幕")
        return " · ".join(bits)


# ------------------------------------------------------------------ 扫描


class _StemIndex:
    """按文件名主干建索引，好让「同名 / 以视频名打头」的外挂字幕一次找全。

    外挂字幕的命名是 ``视频名.语言.ass``，所以主干带点——只做全等匹配会漏掉
    所有带语言标记的文件。用排序 + 二分把「同前缀」的那一段捞出来，
    上千集也不至于每集都扫一遍全表。
    """

    def __init__(self, paths: list[Path]) -> None:
        pairs = sorted((path.stem.lower(), path) for path in paths)
        self._keys = [key for key, _ in pairs]
        self._paths = [path for _, path in pairs]

    def match(self, stem: str) -> list[Path]:
        stem = stem.lower()
        start = bisect.bisect_left(self._keys, stem)
        found: list[Path] = []
        for index in range(start, len(self._keys)):
            key = self._keys[index]
            if key == stem or key.startswith(stem + ".") or key.startswith(stem + " "):
                found.append(self._paths[index])
                continue
            if not key.startswith(stem):
                break  # 已经走出同前缀区间
        return found


def _collect_subtitles(root: Path, recursive: bool, exts: tuple[str, ...]) -> list[Path]:
    """收集候选外挂字幕。

    不递归时也要看 ``Subs`` / ``字幕`` 这类子目录——字幕和视频分开放是常态，
    漏掉它们会让整批视频被误判成「无字幕」。
    """
    found: list[Path] = []

    def _take(directory: Path, *, deep: bool) -> None:
        try:
            entries = directory.rglob("*") if deep else directory.iterdir()
            for entry in entries:
                try:
                    if entry.is_file() and entry.suffix.lower() in exts:
                        found.append(entry)
                except OSError:
                    continue
        except OSError:
            return

    _take(root, deep=recursive)
    if recursive:
        return found

    try:
        children = [child for child in root.iterdir() if child.is_dir()]
    except OSError:
        return found

    for child in children:
        if child.name.lower() in SUB_DIR_NAMES or child.name.lower().startswith("sub"):
            _take(child, deep=True)
    return found


def _nearby(sub: Path, video: Path) -> bool:
    """疑似匹配的空间限制：同一个目录、字幕子目录、或视频目录的下一层。"""
    if sub.parent == video.parent:
        return True
    if sub.parent.name.lower() in SUB_DIR_NAMES:
        return True
    return sub.parent.parent == video.parent


def _loose_matches(
    entry: EpisodeCheck,
    candidates: list[ExternalSub],
    taken: set[Path],
) -> list[ExternalSub]:
    """命名对不上但集号/作品名对得上的字幕。只在完全没配到字幕时才用。"""
    if entry.parsed.episode is None:
        return []
    found: list[ExternalSub] = []
    video_title = entry.parsed.title.strip().casefold()
    for sub in candidates:
        if sub.path in taken:
            continue
        if not _nearby(sub.path, entry.video):
            continue
        parsed = media.parse(sub.path)
        if parsed.episode != entry.parsed.episode:
            continue
        if parsed.kind != entry.parsed.kind:
            continue
        sub_title = parsed.title.strip().casefold()
        if video_title and sub_title and video_title != sub_title:
            continue
        found.append(sub)
    return found


def scan(
    root: str | Path,
    *,
    recursive: bool = False,
    video_exts: tuple[str, ...] = VIDEO_EXTS,
    sub_exts: tuple[str, ...] = EXTERNAL_EXTS,
    check_embedded: bool = True,
    check_external: bool = True,
) -> CheckReport:
    """扫描目录，整理每个视频的字幕情况。不写盘、不抛异常。"""
    root_path = Path(root).expanduser()
    report = CheckReport(
        root=root_path,
        video_exts=video_exts,
        recursive=recursive,
        embedded_checked=check_embedded,
        external_checked=check_external,
    )
    if report.missing_root:
        return report

    video_scan = fs.scan(root_path, recursive=recursive, exts=video_exts, excludes=())
    report.skipped = list(video_scan.skipped)

    sub_paths = _collect_subtitles(root_path, recursive, sub_exts) if check_external else []
    subs = [external_sub(path) for path in sub_paths]
    index = _StemIndex(sub_paths)
    by_path = {sub.path: sub for sub in subs}

    taken: set[Path] = set()
    groups: dict[tuple[str, str], EpisodeGroup] = {}
    matches: list[tuple[EpisodeCheck, list[Path]]] = []

    for video in video_scan.files:
        parsed = media.parse(video)
        entry = EpisodeCheck(
            video=video,
            parsed=parsed,
            embedded_checked=check_embedded,
            external_checked=check_external,
            unsupported=video.suffix.lower() not in PARSEABLE_EXTS,
        )
        if check_embedded and not entry.unsupported:
            entry.info = mkv.read_info(video)

        if check_external:
            hit = index.match(video.stem)
            entry.external = [by_path[path] for path in hit if path in by_path]
            taken.update(hit)
            matches.append((entry, hit))

        title = parsed.title.strip() or video.parent.name
        key = (title.casefold(), str(video.parent).casefold())
        group = groups.get(key)
        if group is None:
            group = EpisodeGroup(title=title, parent=video.parent)
            groups[key] = group
        group.episodes.append(entry)

    if check_external:
        unused = [sub for sub in subs if sub.path not in taken]
        for entry, _hit in matches:
            if entry.external or entry.has_embedded:
                continue
            entry.loose = _loose_matches(entry, unused, taken)

    ordered = sorted(groups.values(), key=lambda group: (group.title.casefold(), str(group.parent)))
    for group in ordered:
        group.episodes.sort(key=episode_sort_key)
    report.groups = ordered
    return report


# ------------------------------------------------------------------ 导出


CSV_HEADERS = (
    "作品", "集号", "视频文件", "内嵌字幕", "外挂字幕", "结论", "视频路径", "外挂明细",
)


def csv_rows(report: CheckReport) -> list[tuple[str, ...]]:
    rows: list[tuple[str, ...]] = []
    for group in report.groups:
        for entry in group.episodes:
            rows.append(
                (
                    group.title,
                    entry.episode_label,
                    entry.video.name,
                    entry.embedded_text,
                    entry.external_text,
                    entry.status,
                    str(entry.video),
                    "；".join(sub.path.name for sub in (*entry.external, *entry.loose)),
                )
            )
    return rows


def write_csv(report: CheckReport, path: str | Path) -> Path:
    """导出 CSV。

    用 ``utf-8-sig``：Excel 只有看到 BOM 才认 UTF-8，否则中文全是乱码，
    而这张表本来就是给人拿 Excel 打开的。
    """
    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(CSV_HEADERS)
        writer.writerows(csv_rows(report))
    return target
