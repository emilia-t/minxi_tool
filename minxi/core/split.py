"""多语言字幕文件拆分：把一个双语 / 多语字幕拆成各自单语的文件。

**为什么要先探测再拆**：现实里的「多语言字幕」至少有三种写法，混在一起
硬拆会出错：

1. **按样式分**（最稳）：每种语言一套 Style，例如 ``ZWDB`` 放中文、
   ``JPDB`` 放日文，时间轴两两对应。文本本身是单语的，只要按样式归类即可，
   一个字的正文都不用改。本工具处理的样本（``*.scjp.ass``）就是这种。
2. **按行分**：一个条目里两行文字，用 ``\\N`` 换行，通常是「中文在上、
   日文在下」。这种情况必须按行切开，每个输出只保留对应语言那一行。
3. **按分隔符分**：打轴稿里常见的 ``中文 | English`` 单行写法。分隔符可能
   本来就在正文里（"A | B"），所以这一档只在用户明确指定时才用。

探测顺序是「样式 → 行 → 分隔符」，越靠前越安全：样式分不动文本，行分只丢
多余的行，分隔符分要把一行劈成两半。自动模式下，前一种能拆出两种以上语言
就不再往下试。

**未识别的内容**（纯符号、``[Picture]`` 绘图、只有特效标签的条目）不属于任何
语言，但要保证不丢：这类条目会原样出现在每一个输出文件里。拆字幕最怕的
不是多一行，而是少一个字。
"""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Iterable

from . import ass as ass_mod
from . import fs, lang, srt as srt_mod

UND = lang.UND

MODE_AUTO = "auto"
MODE_STYLE = "style"
MODE_LINE = "line"
MODE_INLINE = "inline"

MODE_NONE = "none"

MODE_LABELS = {
    MODE_AUTO: "自动",
    MODE_STYLE: "按样式",
    MODE_LINE: "按行",
    MODE_INLINE: "按分隔符",
    MODE_NONE: "未拆分",
}

SUBTITLE_EXTS = (".ass", ".ssa", ".srt", ".vtt")

# 拆分后的语言顺序：按 lang.LANG_CODES 的顺序（zh、ja 打头），其余排后面
_LANG_ORDER = {code: i for i, code in enumerate(lang.LANG_CODES)}

# 行内分隔符：竖线，中英文稿都常见。斜杠不认——"N/A"、"1/2" 太容易误伤。
_INLINE = re.compile(r"\s*[|｜]\s*")

# 样式名里的族编号（ZWZJ 1 / ZWZJ 2 同族），见 _family
_STYLE_INDEX = re.compile(r"[\s_\-]*\d+$")

# 少于这么多个字，自己的判断不足信，跟着同一行序的整体语言走
_WEAK = 8

OutFn = Callable[[str, str], None]


# ------------------------------------------------------------------ 数据结构


@dataclass
class Group:
    """一种语言在某个文件里的产出。"""

    lang: str
    target: Path
    count: int = 0          # 条目数
    chars: int = 0          # 可见字符数
    styles: tuple[str, ...] = ()
    sample: str = ""        # 第一条正文，供界面预览
    items: list = field(default_factory=list, repr=False)   # 待渲染的条目
    badge: str = ""         # 输出名的语言段，如 ".sc"、".jp.forced"
    signature: str = ""     # 条目指纹：同名输出是否真是同一份，靠它判断
    duplicate: str = ""     # 与哪个源文件的输出重名且内容一致（自动合并）
    conflict: str = ""      # 与哪个源文件的输出重名但内容不同（拒绝覆盖）


@dataclass
class Plan:
    """一个源文件的拆分方案。"""

    source: Path
    kind: str                       # ass / ssa / srt / vtt
    mode: str                       # style / line / inline / none
    groups: list[Group] = field(default_factory=list)
    und: int = 0                    # 无法判定语言的条目数（会进每个输出）
    und_items: list = field(default_factory=list, repr=False)
    note: str = ""
    error: str = ""
    doc: object = field(default=None, repr=False)

    @property
    def ok(self) -> bool:
        return not self.error and len(self.groups) >= 2

    @property
    def langs(self) -> list[str]:
        return [g.lang for g in self.groups]

    @property
    def files(self) -> int:
        return sum(
            1 for g in self.groups
            if g.count and not g.duplicate and not g.conflict
        )

    def summary(self) -> str:
        if self.error:
            return self.error
        if not self.ok:
            return self.note or "只有一种语言"
        parts = " · ".join(f"{lang.label(g.lang)} {g.count}" for g in self.groups)
        text = f"{MODE_LABELS.get(self.mode, self.mode)}：{parts}"
        if self.und:
            text += f"（另 {self.und} 条无语种内容随每份输出保留）"
        return text


@dataclass
class ScanResult:
    root: Path
    out_root: Path | None
    plans: list[Plan] = field(default_factory=list)
    skipped: list[tuple[Path, str]] = field(default_factory=list)

    @property
    def ready(self) -> list[Plan]:
        return [p for p in self.plans if p.ok]

    @property
    def outputs(self) -> int:
        return sum(p.files for p in self.ready)

    def summary(self) -> str:
        if not self.plans:
            return "没有可拆分的字幕文件"
        ready = self.ready
        langs = sorted(
            {g.lang for p in ready for g in p.groups},
            key=lambda code: (_LANG_ORDER.get(code, 99), code),
        )
        names = "、".join(lang.label(code) for code in langs) or "无"
        text = f"{len(ready)}/{len(self.plans)} 个文件可拆分 · 产出 {self.outputs} 份 · {names}"
        merged = sum(1 for plan in ready for group in plan.groups if group.duplicate)
        if merged:
            text += f" · 合并重复 {merged} 份"
        rest = len(self.plans) - len(ready)
        if rest:
            text += f" · {rest} 个未拆"
        return text


@dataclass
class WriteResult:
    written: list[Path] = field(default_factory=list)
    skipped: list[tuple[Path, str]] = field(default_factory=list)
    failed: list[tuple[Path, str]] = field(default_factory=list)

    @property
    def state(self) -> str:
        if self.failed:
            return "部分失败"
        if self.written:
            return "已完成"
        return "没有写入"


# ------------------------------------------------------------------ 文件名
#
# 拆分前后的文件名只应差在「语言标记」这一段：
#   xxx.scjp.ass     →  xxx.sc.ass    +  xxx.jp.ass
#   xxx.tcjp.ass     →  xxx.tc.ass    +  xxx.jp.ass
#   xxx.chs&jpn.ass  →  xxx.chs.ass   +  xxx.jpn.ass
#   xxx.ass          →  xxx.zh.ass    +  xxx.ja.ass
# 也就是**沿用源文件自己那套标记**（sc/tc、chs/cht、zh-Hant、ISO 三字母都认），
# 只有源文件没写标记时才退回 zh / ja / en。这样 .tcjp 不会变成 .zh，
# 简繁信息不丢，简日和繁日两份也不会撞成同名。


@dataclass(frozen=True)
class Token:
    """文件名里的一个语言标记。"""

    token: str          # 原写法（小写）
    code: str           # 语言代码
    variant: str = ""   # 中文变体：hans / hant


@dataclass(frozen=True)
class Suffix:
    """文件名末尾的语言标记与旗标。"""

    base: str
    tokens: tuple[Token, ...] = ()
    flags: tuple[str, ...] = ()

    def token_for(self, code: str) -> str:
        """该语言用哪个写法：源文件写了就用它，没写就用 ISO 639-1。"""
        for item in self.tokens:
            if item.code == code:
                if item.token.isascii():
                    return item.token
                # 「繁中」「日语」这类中文写法认得出、播放器认不出，落回短码
                if item.code == "zh":
                    return "tc" if item.variant == "hant" else "sc"
                return item.code
        return code

    @property
    def flag_text(self) -> str:
        return "".join(f".{flag}" for flag in self.flags)


def parse_suffix(stem: str) -> Suffix:
    """从文件名主干尾部摘出语言标记：``ep01.tcjp`` → ``ep01`` + [tc, jp]。

    从右往左吃：先吃 ``forced``/``sdh`` 这类旗标，再吃语言标记。碰到第一个
    不是标记的段就停，所以 ``1080p``、``[BDrip 1920x1080 x264 FLAC]``、``2024``
    都不会被误删。
    """
    parts = stem.split(".")
    index = len(parts) - 1
    flags: list[str] = []
    tokens: list[Token] = []

    while index >= 0 and parts[index].strip().lower() in lang.FLAGS:
        flags.insert(0, parts[index].strip().lower())
        index -= 1

    while index >= 0:
        found = lang.split_tokens(parts[index])
        if not found:
            break
        tokens[:0] = [Token(*item) for item in found]
        index -= 1

    base = ".".join(parts[: index + 1])

    # 方括号 / 书名号写法也认：[chs&jpn]、[SCJP]、【繁中】
    while base and base[-1] in "]】":
        opener = "[" if base[-1] == "]" else "【"
        start = base.rfind(opener)
        if start < 0:
            break
        found = lang.split_tokens(base[start + 1 : -1])
        if not found:
            break
        tokens[:0] = [Token(*item) for item in found]
        base = base[:start].rstrip()

    if not base and tokens:
        # 整段名字都是标记（``zh``、``scjp``）：留最左边那个当主干，免得输出
        # 变成 ``.sc.ass`` 这种没有主名的文件
        base, tokens = tokens[0].token, tokens[1:]
    return Suffix(base=base or stem, tokens=tuple(tokens), flags=tuple(flags))


def strip_lang_suffix(stem: str) -> str:
    """只留主干，去掉尾部的语言标记与旗标。"""
    return parse_suffix(stem).base


def target_for(
    source: Path,
    code: str,
    out_root: Path | None = None,
    root: Path | None = None,
    suffix: Suffix | None = None,
) -> Path:
    """算出某个语言的输出路径。给了输出目录就镜像源目录的相对结构。"""
    suffix = suffix if suffix is not None else parse_suffix(source.stem)
    token = suffix.token_for(code)
    name = fs.sanitize(f"{suffix.base}.{token}{suffix.flag_text}{source.suffix}")
    if out_root is None:
        return source.with_name(name)
    parent = out_root
    if root is not None:
        try:
            parent = out_root / source.parent.relative_to(root)
        except ValueError:
            pass
    return parent / name


# ------------------------------------------------------------------ 条目适配
#
# ASS 的 Event 和 SRT 的 Cue 结构不同，但「取正文 / 换正文」这两个动作一样。
# 这里用两个小函数抹平差异，拆分算法就只写一遍。


def _body(item) -> str:
    if hasattr(item, "values"):
        return item.text
    return "\\N".join(item.lines)


def _visible(item) -> str:
    return lang.visible(_body(item).replace("\\N", " "))


def _rebuild(item, segments: list[str]):
    if hasattr(item, "values"):
        return replace(item, values={**item.values, "Text": "\\N".join(segments)})
    return replace(item, lines=list(segments))


def _style_of(item) -> str:
    return getattr(item, "style", "") or ""


# ------------------------------------------------------------------ 探测


def _family(style: str) -> str:
    """``ZWZJ 1`` / ``ZWZJ_2`` 归到 ``ZWZJ``——同一样式族的语言是一样的。"""
    return _STYLE_INDEX.sub("", style).strip() or style


# 样式名的语言前缀（ZW / JP / EN …）。字幕组起名时基本都按这个来，
# 比文本统计可靠：样式叫 ``ZWZJ 1`` 的行里出现 "HecateⅡ" 是武器名，不是英语。
_NAME_HINTS: tuple[tuple[str, str], ...] = tuple(
    sorted(
        (
            ("chs", "zh"), ("cht", "zh"), ("big5", "zh"), ("zh", "zh"),
            ("cn", "zh"), ("gb", "zh"), ("sc", "zh"), ("tc", "zh"), ("zw", "zh"),
            ("jpn", "ja"), ("jp", "ja"), ("ja", "ja"),
            ("eng", "en"), ("en", "en"),
            ("kor", "ko"), ("kr", "ko"), ("ko", "ko"),
        ),
        key=lambda pair: len(pair[0]),
        reverse=True,
    )
)


def _name_hint(style: str) -> str | None:
    name = _family(style).lower().replace(" ", "").replace("_", "")
    for token, code in _NAME_HINTS:
        if name.startswith(token):
            return code
    return None


def _style_langs(events: list) -> dict[str, str]:
    per_style: dict[str, lang.ScriptCount] = defaultdict(lang.ScriptCount)
    per_family: dict[str, lang.ScriptCount] = defaultdict(lang.ScriptCount)
    for event in events:
        counted = lang.count(event.text)
        per_style[_style_of(event)].merge(counted)
        per_family[_family(_style_of(event))].merge(counted)

    result: dict[str, str] = {}
    for style, counted in per_style.items():
        # 这个样式只有一两条短句时自己判不准，交给同族样式一起判
        source = counted if counted.total >= _WEAK else per_family[_family(style)]
        code = source.lang()
        hint = _name_hint(style)
        if hint and (
            code == UND
            # 拉丁字母是这里最弱的证据：分不出英语、人名还是型号
            or (code == "en" and hint != "en")
            or source.total < _WEAK
        ):
            code = hint
        result[style] = code
    return result


def _by_lines(events: list) -> tuple[dict[str, list], list]:
    """按 ``\\N`` 切行后归类。返回 (语言 → 条目, 无法判定的条目)。

    「中文在上、日文在下」的双语字幕，行序在整个文件里是固定的。这个规律
    能救回纯汉字写的日文行——「速射」两个字自己看像中文，但同一位置上的
    其它行都是日文，那就还是日文。只有字数太少（判不准）时才让行序说了算，
    长句仍然信自己。
    """
    bodies = [(event, lang.split_lines(_body(event))) for event in events]

    positions: dict[int, lang.ScriptCount] = defaultdict(lang.ScriptCount)
    for _, segments in bodies:
        for index, segment in enumerate(segments):
            positions[index].merge(lang.count(segment))
    position_lang = {index: counted.lang() for index, counted in positions.items()}

    buckets: dict[str, list] = defaultdict(list)
    undecided: list = []

    for event, segments in bodies:
        if len(segments) <= 1:
            code = lang.detect(_body(event))
            if code == UND:
                undecided.append(event)
            else:
                buckets[code].append(event)
            continue

        parts: dict[str, list[str]] = defaultdict(list)
        for index, segment in enumerate(segments):
            counted = lang.count(segment)
            code = counted.lang()
            if code != UND and counted.total < _WEAK:
                guess = position_lang.get(index, UND)
                if guess != UND:
                    code = guess
            parts[code].append(segment)
        real = [code for code in parts if code != UND]

        if len(real) <= 1:
            # 多行但同一语言：只是排版换行，条目整体归过去
            code = real[0] if real else UND
            if code == UND:
                undecided.append(event)
            else:
                buckets[code].append(event)
            continue

        for code in real:
            # 只有标签的那半行（{\pos}…）跟着每种语言都留一份，宁重不漏
            pieces = parts[code] + parts.get(UND, [])
            buckets[code].append(_rebuild(event, pieces))
    return buckets, undecided


def _by_inline(events: list) -> tuple[dict[str, list], list]:
    buckets: dict[str, list] = defaultdict(list)
    undecided: list = []

    for event in events:
        pieces = _INLINE.split(_body(event))
        left = lang.detect(pieces[0]) if len(pieces) == 2 else UND
        right = lang.detect(pieces[1]) if len(pieces) == 2 else UND
        if len(pieces) == 2 and left != UND and right != UND and left != right:
            buckets[left].append(_rebuild(event, [pieces[0]]))
            buckets[right].append(_rebuild(event, [pieces[1]]))
            continue
        code = lang.detect(_body(event))
        if code == UND:
            undecided.append(event)
        else:
            buckets[code].append(event)
    return buckets, undecided


def _round_ass(value: str) -> float:
    """``0:01:06.08`` → 66.1 秒。"""
    try:
        part = value.strip().split(":")
        if len(part) == 3:
            return round(int(part[0]) * 3600 + int(part[1]) * 60 + float(part[2]), 1)
        if len(part) == 2:
            return round(int(part[0]) * 60 + float(part[1]), 1)
        return round(float(part[0]), 1)
    except (IndexError, ValueError):
        return 0.0


def _time_of(item) -> tuple[float, float]:
    if hasattr(item, "values"):
        return (
            _round_ass(item.values.get("Start", "")),
            _round_ass(item.values.get("End", "")),
        )
    return item.start, item.end


def _signature(items: list) -> str:
    """条目指纹。只取时间轴 / 样式 / 正文，不含文件头。

    同一集的简日和繁日两版，中文不同、日文完全一样；两版的样式表也略有差别。
    所以判断「同名输出是不是同一份」不能比整个文件，只能比这一组条目本身。
    """
    digest = hashlib.sha1()
    for item in items:
        start, end = _time_of(item)
        digest.update(f"{start:.3f}|{end:.3f}|{_style_of(item)}|{_body(item)}".encode("utf-8", "replace"))
        digest.update(b"\x1e")
    return digest.hexdigest()


# 两版字幕的轴常有几十毫秒的再导出误差（卡拉 OK 逐字时间尤其明显），
# 这种算「同一份」；差到 0.2 秒以上说明确实换过轴，不能合并。
_TIME_TOLERANCE = 0.2


def _same_track(left: "Group", right: "Group") -> bool:
    """两条同名输出是不是同一份内容：正文、样式一致，轴差在容差内。"""
    if left.count != right.count or left.lang != right.lang:
        return False
    if left.signature == right.signature:
        return True
    for a, b in zip(left.items, right.items):
        if _style_of(a) != _style_of(b) or _body(a) != _body(b):
            return False
        sa, ea = _time_of(a)
        sb, eb = _time_of(b)
        if abs(sa - sb) > _TIME_TOLERANCE or abs(ea - eb) > _TIME_TOLERANCE:
            return False
    return True


def _build_groups(
    buckets: dict[str, list],
    source: Path,
    out_root: Path | None,
    root: Path | None,
    suffix: Suffix | None = None,
) -> list[Group]:
    suffix = suffix if suffix is not None else parse_suffix(source.stem)
    groups: list[Group] = []
    for code, items in buckets.items():
        if not items or code == UND:
            # 无语种内容的条目不是一种「语言」，单独走 und_items
            continue
        sample = next((text for text in map(_visible, items) if text), "")
        token = suffix.token_for(code)
        groups.append(
            Group(
                lang=code,
                target=target_for(source, code, out_root, root, suffix),
                count=len(items),
                chars=sum(len(_visible(item)) for item in items),
                styles=tuple(dict.fromkeys(
                    _style_of(item) for item in items if _style_of(item)
                )),
                sample=sample[:42],
                items=items,
                badge=f".{token}{suffix.flag_text}",
                signature=_signature(items),
            )
        )
    groups.sort(key=lambda group: (_LANG_ORDER.get(group.lang, 99), -group.count, group.lang))
    return groups


def _only_one(groups: list[Group]) -> str:
    if not groups:
        return "没能识别出语言"
    only = groups[0]
    return f"只有{lang.label(only.lang)}（{only.count} 条），无需拆分"


# ------------------------------------------------------------------ ASS


def _plan_ass(path: Path, mode: str, out_root: Path | None, root: Path | None) -> Plan:
    doc = ass_mod.AssFile.parse(path)
    # 参与拆分的只有 Dialogue：Comment 按规范不会显示，往往是卡拉 OK 模板、
    # 章节书签或译者备注，逐语种归类只会把 "STAFF"/"OP_JP" 拆成一个英文文件
    dialogue = [event for event in doc.events if event.kind == "dialogue"]
    if not dialogue:
        return Plan(path, "ass", MODE_NONE, error="没有任何对白条目")

    # Comment / Picture / Sound / Movie / Command 全都原样跟着每份输出走
    others = [event for event in doc.events if event.kind != "dialogue"]

    style_map = _style_langs(dialogue)
    by_style: dict[str, list] = defaultdict(list)
    for event in dialogue:
        by_style[style_map.get(_style_of(event), UND)].append(event)
    und_text = by_style.pop(UND, [])
    style_groups = _build_groups(by_style, path, out_root, root)

    # 按样式最稳（不动文本），其次按行，最后才按分隔符
    if mode in (MODE_AUTO, MODE_STYLE) and len(style_groups) >= 2:
        return Plan(
            path, "ass", MODE_STYLE,
            groups=style_groups,
            und=len(und_text) + len(others),
            und_items=und_text + others,
            doc=doc,
        )

    line_groups: list[Group] = []
    line_und: list = []
    if mode in (MODE_AUTO, MODE_LINE):
        buckets, line_und = _by_lines(dialogue)
        line_groups = _build_groups(buckets, path, out_root, root)
        if len(line_groups) >= 2:
            return Plan(
                path, "ass", MODE_LINE,
                groups=line_groups,
                und=len(line_und) + len(others),
                und_items=line_und + others,
                doc=doc,
            )

    if mode in (MODE_AUTO, MODE_INLINE):
        buckets, inline_und = _by_inline(dialogue)
        inline_groups = _build_groups(buckets, path, out_root, root)
        if len(inline_groups) >= 2:
            return Plan(
                path, "ass", MODE_INLINE,
                groups=inline_groups,
                und=len(inline_und) + len(others),
                und_items=inline_und + others,
                doc=doc,
            )

    best = max((style_groups, line_groups), key=len)
    return Plan(
        path, "ass", MODE_NONE,
        groups=best,
        und=len(und_text) + len(others),
        und_items=und_text + others,
        note=_only_one(best),
        doc=doc,
    )


# ------------------------------------------------------------------ SRT / VTT


def _plan_srt(path: Path, mode: str, out_root: Path | None, root: Path | None) -> Plan:
    doc = srt_mod.SubtitleFile.parse(path)
    if not doc.cues:
        return Plan(path, doc.kind, MODE_NONE, error="没有任何字幕条目")

    # 这两种格式没有样式，只能按行或按分隔符
    line_groups: list[Group] = []
    line_und: list = []
    if mode in (MODE_AUTO, MODE_LINE):
        buckets, line_und = _by_lines(doc.cues)
        line_groups = _build_groups(buckets, path, out_root, root)
        if len(line_groups) >= 2:
            return Plan(
                path, doc.kind, MODE_LINE,
                groups=line_groups,
                und=len(line_und),
                und_items=line_und,
                doc=doc,
            )

    if mode in (MODE_AUTO, MODE_INLINE):
        buckets, inline_und = _by_inline(doc.cues)
        inline_groups = _build_groups(buckets, path, out_root, root)
        if len(inline_groups) >= 2:
            return Plan(
                path, doc.kind, MODE_INLINE,
                groups=inline_groups,
                und=len(inline_und),
                und_items=inline_und,
                doc=doc,
            )

    return Plan(
        path, doc.kind, MODE_NONE,
        groups=line_groups,
        und=len(line_und),
        und_items=line_und,
        note=_only_one(line_groups),
        doc=doc,
    )


# ------------------------------------------------------------------ 扫描


def plan_file(
    path: Path,
    mode: str = MODE_AUTO,
    out_root: Path | None = None,
    root: Path | None = None,
) -> Plan:
    """给单个文件出拆分方案。不抛异常：读不了就把原因写进 error。"""
    suffix = path.suffix.lower()
    try:
        if suffix in {".ass", ".ssa"}:
            return _plan_ass(path, mode, out_root, root)
        if suffix in {".srt", ".vtt"}:
            return _plan_srt(path, mode, out_root, root)
    except (OSError, ValueError) as exc:
        return Plan(path, suffix.lstrip("."), "none", error=f"读取失败：{exc}")
    return Plan(path, suffix.lstrip("."), "none", error=f"不支持的格式 {suffix}")


def scan(
    root: str | Path,
    *,
    recursive: bool = False,
    mode: str = MODE_AUTO,
    out_dir: str | Path | None = None,
    exts: Iterable[str] = SUBTITLE_EXTS,
) -> ScanResult:
    """扫描目录里所有字幕文件，逐个出拆分方案。"""
    root_path = Path(root).expanduser()
    out_root = Path(out_dir).expanduser() if out_dir else None
    result = ScanResult(root=root_path, out_root=out_root)
    if not root_path.is_dir():
        return result

    found = fs.scan(
        root_path,
        recursive=recursive,
        exts=tuple(exts),
        excludes=fs.DEFAULT_EXCLUDES,
    )
    result.skipped.extend(found.skipped)

    seen: dict[Path, tuple[Path, "Group", Plan]] = {}
    for path in found.files:
        plan = plan_file(path, mode, out_root, root_path)
        for group in plan.groups:
            owner = seen.get(group.target)
            if owner is None:
                seen[group.target] = (path, group, plan)
            elif owner[0] == path:
                continue
            elif _same_track(owner[1], group):
                # 同一集、同一语言、条目完全一致：简日和繁日共用一条日文轨，
                # 只写一份就够，另一份记下合并来源
                group.duplicate = owner[0].name
            else:
                group.conflict = (
                    f"输出重名：{group.target.name} 与 {owner[0].name} 内容不同"
                )
        result.plans.append(plan)

    # 若「主人」那一段方案其实不会执行，这份就不能算重复，得自己写
    ready = {id(plan) for plan in result.ready}
    for plan in result.plans:
        for group in plan.groups:
            if not group.duplicate:
                continue
            owner = seen.get(group.target)
            if owner is None or id(owner[2]) not in ready:
                group.duplicate = ""
    return result


# ------------------------------------------------------------------ 执行


def _render(plan: Plan, group: Group, strip_fonts: bool) -> str:
    doc = plan.doc
    items = list(group.items)
    # 无可判语种的条目（绘图、纯符号）跟着每份输出走，避免丢特效
    items.extend(plan.und_items)
    if plan.kind in {"ass", "ssa"}:
        items.sort(key=lambda item: getattr(item, "order", 0))
        drop = ("fonts", "graphics") if strip_fonts else ()
        return doc.render(items, doc.styles, drop_sections=drop)
    return doc.render(items)


def apply(
    result: ScanResult,
    on_event: OutFn | None = None,
    *,
    overwrite: bool = False,
    strip_fonts: bool = False,
    langs: Iterable[str] | None = None,
) -> WriteResult:
    """按方案写文件。默认不覆盖已存在的输出——宁可少写也不误伤。"""
    out = on_event or (lambda text, level="info": None)
    wanted = set(langs) if langs else None
    written = WriteResult()

    for plan in result.ready:
        for group in plan.groups:
            if not group.count:
                continue
            if wanted is not None and group.lang not in wanted:
                continue
            target = group.target
            if group.duplicate:
                out(f"合并 {target.name}：与 {group.duplicate} 的同语言输出一致，跳过", "info")
                continue
            if group.conflict:
                written.skipped.append((target, group.conflict))
                out(f"跳过 {target.name}：{group.conflict}", "warn")
                continue
            if target == plan.source:
                written.skipped.append((target, "与源文件同名"))
                out(f"跳过 {target.name}：与源文件同名", "warn")
                continue
            if target.exists() and not overwrite:
                written.skipped.append((target, "文件已存在"))
                out(f"跳过 {target.name}：已存在（要覆盖请勾选「覆盖同名文件」）", "warn")
                continue
            try:
                text = _render(plan, group, strip_fonts)
                plan.doc.write(target, text)
            except OSError as exc:
                written.failed.append((target, str(exc)))
                out(f"写入失败 {target.name}：{exc}", "error")
                continue
            written.written.append(target)
            out(f"{target.name}  ←  {lang.label(group.lang)} {group.count} 条", "ok")

    return written
