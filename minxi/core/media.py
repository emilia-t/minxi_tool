"""文件名解析：从视频/字幕文件名里提取集号、季、语言、类型。

刻意不追求「一个正则打天下」——不同字幕组的命名体系差异太大。
策略是多条规则按置信度打分，取最高分那次命中，并把置信度带出来，
好让上层决定「这条能自动配」还是「交给大模型仲裁」。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

KIND_NORMAL = "normal"
KIND_SP = "sp"
KIND_NC = "nc"
KIND_MINI = "mini"
KIND_PV = "pv"
KIND_MENU = "menu"

KIND_LABELS = {
    KIND_NORMAL: "正片",
    KIND_SP: "SP/OVA",
    KIND_NC: "NC",
    KIND_MINI: "迷你动画",
    KIND_PV: "PV/预告",
    KIND_MENU: "菜单",
}

LANG_LABELS = {"tc": "繁", "sc": "简", "jpn": "日", "eng": "英"}

LANG_ALIASES = {
    "tc": "tc", "cht": "tc", "big5": "tc", "zh-tw": "tc", "zhtw": "tc",
    "sc": "sc", "chs": "sc", "gb": "sc", "gbk": "sc", "zh-cn": "sc", "zhcn": "sc",
    "jpn": "jpn", "jp": "jpn", "ja": "jpn", "japanese": "jpn",
    "eng": "eng", "en": "eng", "english": "eng",
}

_BRACKETS = re.compile(r"[\[\(（【][^\]\)）】]*[\]\)）】]")
_GROUP_TAG = re.compile(r"[\[\(（【]([^\]\)）】]*)[\]\)）】]")

# 集号既可以写阿拉伯数字，也可以写中文数字（第一集 / 第十二話）。
_NUM_CHARS = r"0-9一二三四五六七八九十百零〇两"
_CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3,
              "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CN_UNITS = {"十": 10, "百": 100, "千": 1000}

_EP_RULES: tuple[tuple[re.Pattern[str], float, str], ...] = (
    (re.compile(rf"第\s*([{_NUM_CHARS}]{{1,4}})\s*[話话集幕回]"), 0.95, "第N話/集"),
    (re.compile(r"\[(\d{1,4})(?:v\d)?\]"), 0.85, "[NN]"),
    (re.compile(r"\b(?:EP|EPISODE)\.?\s*(\d{1,4})\b", re.IGNORECASE), 0.80, "EPnn"),
    (re.compile(r"[-_]\s*(\d{1,3})(?:v\d)?\s*[-_]"), 0.65, "-NN-"),
    (re.compile(r"(?:^|\s)(\d{1,3})(?:v\d)?\s*$"), 0.55, "尾部数字"),
)

_SEASON_EP = re.compile(r"\bS(\d{1,2})\s*E(\d{1,4})\b", re.IGNORECASE)

_KIND_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"nco?p|nced|\bNC\b", re.IGNORECASE), KIND_NC),
    (re.compile(r"迷你|mini\s*anime|\bmini\b|ちび", re.IGNORECASE), KIND_MINI),
    (re.compile(r"\bSP\d*\b|special|番外|特典|\bOVA\b|\bOAD\b", re.IGNORECASE), KIND_SP),
    (re.compile(r"\bPV\d*\b|trailer|preview|预告|\bCM\b", re.IGNORECASE), KIND_PV),
    (re.compile(r"\bmenu\b", re.IGNORECASE), KIND_MENU),
)

# 判断同名块里哪些是「技术标签」，不算作品名
_NOISE_TAG = re.compile(
    r"^(?:\d{3,4}[pi]|\d{3,4}x\d{3,4}|b[dr]rip|web-?rip|hevc.*|h\.?26[45].*|avc.*|x26[45].*|"
    r"\d+bit|flac.*|aac.*|ac3.*|dts.*|ma10p|yuv\d+p?\d*|bd|tv|ch[s t]?|gb|big5|jpn|japanese|"
    r"简体|繁體|简繁|外挂|内嵌|字幕|全集|\d{1,2}-\d{1,3}.*|mkv|mp4|ass|srt|ssa)$",
    re.IGNORECASE,
)

# 「发行范围」标记：说明这套资源覆盖哪些集，不代表这一个文件的类型或集号。
# 典型：[01-12TV全集+SP] —— 若照字面识别，24 个正片字幕会被整批误判成 SP。
_SCOPE_TAG = re.compile(
    r"\d{1,3}\s*[-~～]\s*\d{1,3}|全集|合集|全\s*\d+\s*[话話集]|\+\s*(?:SP|OVA|NC|特典)",
    re.IGNORECASE,
)


def cn_to_int(token: str) -> int | None:
    """把阿拉伯数字或中文数字转成整数。支持 十二、二十一、一百零八 这类写法。"""
    token = token.strip()
    if not token:
        return None
    if token.isdigit():
        return int(token)
    total = 0
    current = 0
    for ch in token:
        if ch in _CN_DIGITS:
            current = _CN_DIGITS[ch]
        elif ch in _CN_UNITS:
            total += (current or 1) * _CN_UNITS[ch]
            current = 0
        else:
            return None
    return total + current


def strip_container_prefix(name: str) -> str:
    """切掉「整段目录名被并进文件名」的前缀。

    真实场景：`[DBD-Raws][刀剑神域][01-12TV全集+SP][...]/[DBD-Raws][Sword Art Online][05][...].ass`
    被复制或解压成单个文件后，前一段的 `[01-12TV全集+SP]` 会被误当成类型标记（判成 SP），
    标题也成一长串拼接。这类文件的特征是**某个非技术性的方括号块出现了两次**
    （通常就是字幕组名），从第二次出现处切起，后半段才是这个文件自己的名字。
    """
    tags = [(m.start(), m.group(1).strip()) for m in _GROUP_TAG.finditer(name)]
    seen: set[str] = set()
    for pos, text in tags:
        key = text.lower()
        if not key or text.isdigit() or _NOISE_TAG.match(text):
            continue  # 技术标签重复是常态（[1080P] 出现两次），不能当分隔点
        if key in seen:
            tail = name[pos:]
            return tail if tail.strip() else name
        seen.add(key)
    return name


def _kind_evidence(name: str) -> str:
    """抹掉「发行范围」方块后的文本，供类型判定使用。"""

    def repl(match: re.Match[str]) -> str:
        return " " if _SCOPE_TAG.search(match.group(1)) else match.group(0)

    return _GROUP_TAG.sub(repl, name)


@dataclass(frozen=True)
class MediaInfo:
    path: Path
    episode: int | None
    season: int | None
    kind: str
    lang: str | None
    title: str
    confidence: float
    source: str

    @property
    def kind_label(self) -> str:
        return KIND_LABELS.get(self.kind, self.kind)

    @property
    def is_episode(self) -> bool:
        return self.episode is not None

    def describe(self) -> str:
        bits = [self.kind_label]
        if self.season is not None:
            bits.append(f"S{self.season:02d}")
        if self.episode is not None:
            bits.append(f"E{self.episode:02d}")
        if self.lang:
            bits.append(self.lang)
        return " · ".join(bits)


def _bracket_tags(name: str) -> list[str]:
    """方括号块的**内容**（不含括号本身）。带括号会让 [BIG5] 这类语言标签永远匹配不上。"""
    return [m.group(1).strip() for m in _GROUP_TAG.finditer(name)]


def _kind_of_text(text: str) -> str:
    for pattern, kind in _KIND_RULES:
        if pattern.search(_kind_evidence(text)):
            return kind
    return KIND_NORMAL


def detect_kind(path: Path, name: str | None = None) -> str:
    """类型优先看文件名，其次看最近两级父目录（迷你动画常放在子目录里）。

    name 可传入已剥掉容器前缀的文件名；仍会先抹掉「发行范围」块，
    避免 [01-12TV全集+SP] 把整批正片判成 SP。
    """
    kind = _kind_of_text(name or path.name)
    if kind != KIND_NORMAL:
        return kind
    for parent in list(path.parents)[:2]:
        kind = _kind_of_text(parent.name)
        if kind != KIND_NORMAL:
            return kind
    return KIND_NORMAL


def detect_lang(path: Path) -> str | None:
    """语言标签优先取扩展名链（file.tc.ass），其次看括号标签。"""
    suffixes = [s.lstrip(".").lower() for s in path.suffixes]
    for token in reversed(suffixes[:-1]):
        if token in LANG_ALIASES:
            return LANG_ALIASES[token]
    for tag in _bracket_tags(path.name):
        token = tag.strip().lower()
        if token in LANG_ALIASES:
            return LANG_ALIASES[token]
    return None


def extract_episode(stem: str) -> tuple[int | None, int | None, float, str]:
    """返回 (集号, 季, 置信度, 命中规则)。"""
    match = _SEASON_EP.search(stem)
    if match:
        return int(match.group(2)), int(match.group(1)), 0.95, "SxxExx"

    for pattern, score, label in _EP_RULES:
        match = pattern.search(stem)
        if not match:
            continue
        episode = cn_to_int(match.group(1))
        if episode is None:
            continue
        return episode, None, score, label
    return None, None, 0.0, "未命中"


_SEASON_ONLY = re.compile(
    r"^(?:season\s*\d+|s\d{1,2}|第\s*[一二三四五六七八九十\d]{1,3}\s*[季期部]|"
    r"vol\.?\s*\d+|part\s*\d+|\d{1,2}(?:st|nd|rd|th)\s*season)$",
    re.IGNORECASE,
)

# 单独占一块的集号，如「第十二話」「01」，不是作品名
_EP_ONLY = re.compile(rf"^(?:第\s*[{_NUM_CHARS}]{{1,4}}\s*[話话集幕回]|\d{{1,4}}(?:v\d)?)$")

# 字母或 CJK；纯数字、纯符号不算作品名
_LETTER = re.compile(r"[^\W\d_]", re.UNICODE)


def _title_like(text: str) -> bool:
    text = text.strip().strip("[]()（）【】-_ ").strip()
    if len(text) < 2 or text.isdigit():
        return False
    if _NOISE_TAG.match(text) or _SEASON_ONLY.match(text) or _EP_ONLY.match(text):
        return False
    # [Mini Anime]、[SP]、[NCOP] 这类是类型标记，不是作品名
    if _kind_of_text(text) != KIND_NORMAL:
        return False
    return bool(_LETTER.search(text))


def guess_title(stem: str) -> str:
    """挑最像作品名的片段。

    括号块与「括号外正文」按出现顺序排，取**最后一个**像作品名的：
    命名惯例是 `[字幕组][作品名][集号][参数]`，字幕组总在最前，作品名在其后；
    而 `[组] 作品名 第01話(参数)` 这种无括号写法，正文天然在最后。
    这样既不会把 `[SOSG]` 当标题，也不会把 `[Snow-Raws]` 当标题。
    """
    parts = [tag for tag in _bracket_tags(stem) if _title_like(tag)]

    stripped = _BRACKETS.sub(" ", stem)
    stripped = re.sub(rf"第\s*[{_NUM_CHARS}]{{1,4}}\s*[話话集幕回]", " ", stripped)
    stripped = re.sub(r"[Ss]\d{1,2}[Ee]\d{1,4}", " ", stripped)
    stripped = re.sub(r"\s+", " ", stripped).strip(" -_.")
    if _title_like(stripped):
        parts.append(stripped)

    return parts[-1] if parts else ""


def parse(path: Path) -> MediaInfo:
    stem = path.stem
    # 去掉语言后缀，避免 .tc 参与集号判断
    for suffix in path.suffixes[:-1]:
        token = suffix.lstrip(".").lower()
        if token in LANG_ALIASES:
            stem = stem[: -(len(token) + 1)]

    # 目录名被并进文件名时，只认后半段
    inner = strip_container_prefix(stem)

    episode, season, score, source = extract_episode(inner)
    return MediaInfo(
        path=path,
        episode=episode,
        season=season,
        kind=detect_kind(path, inner),
        lang=detect_lang(path),
        title=guess_title(inner),
        confidence=score,
        source=source,
    )
