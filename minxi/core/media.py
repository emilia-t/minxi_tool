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
KIND_MOVIE = "movie"
KIND_MINI = "mini"
KIND_OVA = "ova"
KIND_SP = "sp"
KIND_NC = "nc"
KIND_PV = "pv"
KIND_CM = "cm"
KIND_MENU = "menu"
KIND_REMIX = "remix"
KIND_MUSIC = "music"
KIND_IV = "iv"
KIND_DRAMA = "drama"

KIND_LABELS = {
    KIND_NORMAL: "正片",
    KIND_MOVIE: "剧场版",
    KIND_MINI: "迷你动画",
    KIND_OVA: "OVA",
    KIND_SP: "SP",
    KIND_NC: "NC",
    KIND_PV: "预告/PV",
    KIND_CM: "CM",
    KIND_MENU: "菜单",
    KIND_REMIX: "Remix",
    KIND_MUSIC: "音乐",
    KIND_IV: "IV",
    KIND_DRAMA: "Drama",
}

# 表格「集号」列的前缀：`OVA02`、`Menu01`、`IV01` 比裸的「02」更能说明这行是什么。
# 正片留空，所以它仍然是「01、02、03」这套最熟的写法。
KIND_TAGS = {
    KIND_MOVIE: "剧场版",
    KIND_MINI: "迷你",
    KIND_OVA: "OVA",
    KIND_SP: "SP",
    KIND_NC: "NC",
    KIND_PV: "PV",
    KIND_CM: "CM",
    KIND_MENU: "Menu",
    KIND_REMIX: "Remix",
    KIND_MUSIC: "Music",
    KIND_IV: "IV",
    KIND_DRAMA: "Drama",
}

# 配对视作一类的类型。OVA 与 SP 一直混着用：同一批资源，视频叫 OVA、
# 字幕叫 SP 是常态，拆成两个类型后仍要能配上。
_KIND_FAMILY = {KIND_OVA: "extra", KIND_SP: "extra"}

# 这些类型和正片永远不是同一集，禁止「跨类型凑合」。
# `CM01` 的 1 和正片第 1 集只是数字偶然相同；把它改名挂到第 1 集上纯属破坏。
NO_CROSS_KIND = frozenset(
    {KIND_NC, KIND_CM, KIND_MENU, KIND_MUSIC, KIND_IV, KIND_DRAMA, KIND_REMIX}
)


def kind_family(kind: str) -> str:
    """该类型所属的「大类」。目前只有 OVA / SP 合成一类，其余各自独立。"""
    return _KIND_FAMILY.get(kind, kind)


LANG_LABELS = {"tc": "繁", "sc": "简", "jpn": "日", "eng": "英"}

LANG_ALIASES = {
    "tc": "tc", "cht": "tc", "big5": "tc", "zh-tw": "tc", "zhtw": "tc",
    "sc": "sc", "chs": "sc", "gb": "sc", "gbk": "sc", "zh-cn": "sc", "zhcn": "sc",
    "jpn": "jpn", "jp": "jpn", "ja": "jpn", "japanese": "jpn",
    "eng": "eng", "en": "eng", "english": "eng",
}

_GROUP_TAG = re.compile(r"[\[\(（【]([^\]\)）】]*)[\]\)）】]")

_OPEN_BRACKETS = "[（(【"
_CLOSE_BRACKETS = "]）)】"


def _strip_brackets(text: str) -> str:
    """去掉所有括号块，含嵌套的（`[Music01(All 4 You)]`）。

    正则版在嵌套括号上会错位：`[ED_EP45(O.A. Ver.)]` 只吃到第一个 `)`，
    剩下的 `)]` 会跑进标题里。按深度扫一遍最稳。
    """
    out: list[str] = []
    depth = 0
    for ch in text:
        if ch in _OPEN_BRACKETS:
            if depth == 0:
                out.append(" ")
            depth += 1
        elif ch in _CLOSE_BRACKETS:
            if depth:
                depth -= 1
                if depth == 0:
                    out.append(" ")
            # 落单的右括号（命名里常有多写的）直接丢掉
        elif depth == 0:
            out.append(ch)
    return "".join(out)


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
    # 「WEB予告 #01」「第 #12 話」这种写法：日系资源里很常见
    (re.compile(r"#\s*(\d{1,3})\b"), 0.60, "#NN"),
    # 「Show - 01 (BD 1280x720 AVC)」：集号后面直接跟括号，常见于 Seed-Raws 一类
    (re.compile(r"[-_]\s*(\d{1,3})(?:v\d)?\s*(?=[\(\[（【]|$)"), 0.60, "- NN ("),
    (re.compile(r"(?:^|\s)(\d{1,3})(?:v\d)?\s*$"), 0.55, "尾部数字"),
    # 「01_涼宮春日的憂鬱 I.ass」「12_某话.ass」：集号写最前面用下划线/点隔开。
    # 只认 2 位数字且紧跟 `_` 或 `.`（后面不能还是数字），避免把「86 - Eighty Six」
    # 这种标题开头的数字，或「2012_xxx」这类年份误当集号。
    (re.compile(r"^(\d{2})(?:v\d)?[_.]\s*(?=\D)"), 0.50, "开头 NN_"),
)

_SEASON_EP = re.compile(r"\bS(\d{1,2})\s*E(\d{1,4})\b", re.IGNORECASE)

# 类型标记的两种写法，认的顺序不一样：
#
#   ① `_TAG_RULES` —— **整块括号就是标记**：`[OVA]`、`[Menu1]`、`[IV01]`、`[TVCM2]`。
#      精确，先认。短标记（IV / CM / SP / OP）只能走这条路，否则 `SPY×FAMILY`、
#      `Symphogear IV` 这些作品名会被当成特典，连带把标题也吃掉。
#   ② `_KIND_RULES` —— **全文搜索**：`劇場版 聲の形`、`Tari Tari OVA`、`WEB予告 #01`
#      这类标记写在括号外面的情况。宽松，后认。
#
# 组里的第一个捕获组是「标记自带的编号」：`[IV01]` → 1、`[Menu1]` → 1。它比
# 另开一条集号规则更可靠——`[SP01]` 里那个 01 显然就是 SP 的第 1 集。
_TAG_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    # NC 片头 / 片尾：[NC]、[NCOP]、[NCOP1]、[NCED2]
    (re.compile(r"^nc(?:op|ed)?\s*(\d{0,3})(?!\s*[0-9A-Za-z])", re.IGNORECASE), KIND_NC),
    # 迷你动画：[Mini Anime]、[迷你]
    (re.compile(r"^(?:mini(?:\s*anime)?|迷你|ちび)\s*(\d{0,3})(?!\s*[0-9A-Za-z])", re.IGNORECASE), KIND_MINI),
    # BD 菜单：[menu]、[Menu1]、[Menu-A]（菜单按 A/B 分碟时是字母，不是集号）
    (re.compile(r"^menu(?:[\s_-]?[a-z])?\s*(\d{0,3})(?!\s*[0-9A-Za-z])", re.IGNORECASE), KIND_MENU),
    # PV / 予告：[PV]、[PV1]、[WEB予告]、[Trailer]
    (re.compile(r"^(?:pv|web\s*pv|(?:web)?(?:予告|預告|预告)|trailer|teaser)\s*(\d{0,3})(?!\s*[0-9A-Za-z])",
                re.IGNORECASE), KIND_PV),
    # CM：[CM]、[TVCM1]、[CM2]、[CM Collection 01]（宣传广告，通常 15~30 秒）
    (re.compile(r"^(?:tv|web)?cm(?:\s*collections?)?\s*(\d{0,3})(?!\s*[0-9A-Za-z])", re.IGNORECASE), KIND_CM),
    # OVA / OAD：[OVA]、[OVA02]、[OAD]
    (re.compile(r"^(?:ova|oad)\s*(\d{0,3})(?!\s*[0-9A-Za-z])", re.IGNORECASE), KIND_OVA),
    # SP / 特典：[SP]、[SP01]、[Special]、[特典映像]、[番外篇]
    (re.compile(r"^(?:sp|special|特典|番外[篇编]?)\s*(\d{0,3})(?!\s*[0-9A-Za-z])", re.IGNORECASE), KIND_SP),
    # 剧场版整块独占一格才认：`[劇場版]`、`[MOVIE]`、`[The Movie]`
    (re.compile(r"^(?:劇場版|剧场版|movie|the\s*movie)$", re.IGNORECASE), KIND_MOVIE),
    # Remix（重新剪辑版）：[Remix]
    (re.compile(r"^re-?\s*mix\s*(\d{0,3})(?!\s*[0-9A-Za-z])", re.IGNORECASE), KIND_REMIX),
    # 音乐短片 / 主题歌影像：[Music]、[Music01(曲名)]、[OP1]、[ED2]、[MV]
    (re.compile(r"^(?:music|mv|op|ed)\s*(\d{0,3})(?!\s*[0-9A-Za-z])", re.IGNORECASE), KIND_MUSIC),
    # 采访（真人特典）：[IV]、[IV01]、[Interview]
    (re.compile(r"^(?:iv|interview)\s*(\d{0,3})(?!\s*[0-9A-Za-z])", re.IGNORECASE), KIND_IV),
    # 广播剧：[Drama]、[Drama01]、[Drama CD]
    (re.compile(r"^drama(?:\s*(?:cd|disc))?\s*(\d{0,3})(?!\s*[0-9A-Za-z])", re.IGNORECASE), KIND_DRAMA),
)

# 全文兜底。顺序即优先级：菜单/预告/CM 这类「片子里的东西」要先于它们所属的作品类型。
_KIND_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"nco?p|nced|\bNC\b", re.IGNORECASE), KIND_NC),
    (re.compile(r"迷你|mini\s*anime|\bmini\b|ちび", re.IGNORECASE), KIND_MINI),
    (re.compile(r"\bmenu\s*\d*\b", re.IGNORECASE), KIND_MENU),
    (re.compile(r"\bPV\d*\b|trailer|teaser|preview|予告|預告|预告", re.IGNORECASE), KIND_PV),
    (re.compile(r"\b(?:TV|WEB)?CM\d*\b", re.IGNORECASE), KIND_CM),
    (re.compile(r"\b(?:OVA|OAD)\b", re.IGNORECASE), KIND_OVA),
    (re.compile(r"\bSP\d*\b|special|番外|特典", re.IGNORECASE), KIND_SP),
    (re.compile(r"劇場版|剧场版|\bthe\s+movie\b|\bmovie\b", re.IGNORECASE), KIND_MOVIE),
    (re.compile(r"\bre-?\s?mix\b", re.IGNORECASE), KIND_REMIX),
    (re.compile(r"\bmusic\b", re.IGNORECASE), KIND_MUSIC),
    (re.compile(r"\bIV\d{1,3}\b"), KIND_IV),          # 必须带编号，别抢「Season IV」
    (re.compile(r"\b(?:audio\s+)?drama\b", re.IGNORECASE), KIND_DRAMA),
)


# 判断同名块里哪些是「技术标签」，不算作品名
_NOISE_TAG = re.compile(
    r"^(?:\d{3,4}[pi]|\d{3,4}x\d{3,4}|b[dr]rip|(?:dvd|tv|web)-?rip|web-?dl|hevc.*|h\.?26[45].*|avc.*|x26[45].*|"
    r"\d+bit|flac.*|aac.*|ac3.*|dts.*|ma10p|hi10p?|yuv\d+p?\d*|bd|tv|v\d{1,2}|ch[s t]?|gb|sc|tc|big5|jpn|japanese|"
    r"简体|繁體|简繁|外挂|内嵌|字幕|全集|\d{1,2}-\d{1,3}.*|mkv|mp4|ass|srt|ssa)$",
    re.IGNORECASE,
)

# 压制组写在文件名末尾的校验码 / 哈希：`[YYDM-11FANS][...][01][BDRIP][720P][X264-10bit_AAC][1BF88527].mp4`
# 里的 `[1BF88527]`（CRC32 或哈希前缀，8 位十六进制）。它和标题一样在方括号里，
# 若当成作品名，同一部番每一集的「标题」都会变成各自的哈希，字幕检查分组被拆成
# 一集一组、在线搜字幕也只拿到 1 集。要求至少含一个数字，避免把 `DECADE` 这类
# 纯字母词误伤；纯数字的 `[12345678]` 已被 _title_like 的 isdigit 拦下。
_HASH_TAG = re.compile(r"^(?=[0-9A-F]*\d)[0-9A-F]{6,}$", re.IGNORECASE)

# 「发行范围」标记：说明这套资源覆盖哪些集，不代表这一个文件的类型或集号。
# 典型：[01-12TV全集+SP] —— 若照字面识别，24 个正片字幕会被整批误判成 SP。
_SCOPE_TAG = re.compile(
    r"\d{1,3}\s*[-~～]\s*\d{1,3}|全集|合集|全\s*\d+\s*[话話集]|\+\s*(?:SP|OVA|NC|特典)",
    re.IGNORECASE,
)

# 括号外面也会写发行范围：`[Seed-Raws] Steins;Gate - TV+SP+MOVIE [BD]`。
# 这类目录名一旦参与判定，整部正片都会被算成 SP，所以先抹掉。
_SCOPE_COMBO = re.compile(
    r"(?:\b(?:TV|WEB)\b\s*)?(?:\+\s*(?:SP|OVA|OAD|NC|MOVIE|CM|PV|特典))+",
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
    """抹掉「发行范围」标记后的文本，供类型判定使用。"""

    def repl(match: re.Match[str]) -> str:
        return " " if _SCOPE_TAG.search(match.group(1)) else match.group(0)

    return _SCOPE_COMBO.sub(" ", _GROUP_TAG.sub(repl, name))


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
    def kind_tag(self) -> str:
        """集号列的前缀，正片为空。"""
        return KIND_TAGS.get(self.kind, "")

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


def _kind_from_tags(tags: list[str]) -> tuple[str, int | None] | None:
    """整块括号里认类型。按规则优先级遍历，所以 `[MOVIE][SP01]` 判成 SP 而不是剧场版。"""
    for pattern, kind in _TAG_RULES:
        for tag in tags:
            match = pattern.match(tag)
            if not match:
                continue
            digits = match.group(1) if pattern.groups else ""
            return kind, int(digits) if digits else None
    return None


def _kind_of_text(text: str) -> tuple[str, int | None]:
    """这段文字里的类型标记，附带标记自带的编号（`[IV01]` → 1）。"""
    evidence = _kind_evidence(text)
    hit = _kind_from_tags(_bracket_tags(evidence))
    if hit is not None:
        return hit
    for pattern, kind in _KIND_RULES:
        if pattern.search(evidence):
            return kind, None
    return KIND_NORMAL, None


def _detect(path: Path, name: str | None = None) -> tuple[str, int | None]:
    kind, episode = _kind_of_text(name or path.name)
    if kind != KIND_NORMAL:
        return kind, episode
    for parent in list(path.parents)[:2]:
        kind, episode = _kind_of_text(parent.name)
        if kind != KIND_NORMAL:
            return kind, episode
    return KIND_NORMAL, None


def detect_kind(path: Path, name: str | None = None) -> str:
    """类型优先看文件名，其次看最近两级父目录（迷你动画常放在子目录里）。

    name 可传入已剥掉容器前缀的文件名；仍会先抹掉「发行范围」块，
    避免 [01-12TV全集+SP] 把整批正片判成 SP。
    """
    return _detect(path, name)[0]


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

# 标题里夹带的类型词：`劇場版 聲の形`、`冴えない彼女の育てかた WEB予告`、`Tari Tari OVA`。
# 这些词说明「这是什么内容」，但后面的名字仍然是作品名，所以去掉词、留下名字，
# 不能像纯类型块那样整块丢掉。
_KIND_WORD = re.compile(
    r"(?<![0-9A-Za-z])(?:"
    r"nc(?:op|ed)?|mini\s*anime|mini|menu|web\s*pv|pv|(?:web)?(?:予告|預告|预告)|"
    r"trailer|teaser|(?:tv|web)?cm(?:\s*collections?)?|ova|oad|special|特典|番外[篇编]?|"
    r"劇場版|剧场版|the\s*movie|movie|re-?\s?mix|music|interview|drama|迷你|ちび"
    r")\s*\d{0,3}(?!\s*[0-9A-Za-z])",
    re.IGNORECASE,
)

# 字母或 CJK；纯数字、纯符号不算作品名
_LETTER = re.compile(r"[^\W\d_]", re.UNICODE)


def _title_like(text: str, *, tag: bool = False) -> bool:
    text = text.strip().strip("[]()（）【】-_ ").strip()
    if len(text) < 2 or text.isdigit():
        return False
    if _NOISE_TAG.match(text) or _HASH_TAG.match(text) or _SEASON_ONLY.match(text) or _EP_ONLY.match(text):
        return False
    # 整块就是类型标记（[Mini Anime]、[SP]、[NCOP]）时不是作品名
    if tag and _kind_from_tags([text]) is not None:
        return False
    return bool(_LETTER.search(text))


def guess_title(stem: str) -> str:
    """挑最像作品名的片段。

    括号块与「括号外正文」按出现顺序排，取**最后一个**像作品名的：
    命名惯例是 `[字幕组][作品名][集号][参数]`，字幕组总在最前，作品名在其后；
    而 `[组] 作品名 第01話(参数)` 这种无括号写法，正文天然在最后。
    这样既不会把 `[SOSG]` 当标题，也不会把 `[Snow-Raws]` 当标题。
    """
    parts = [tag for tag in _bracket_tags(stem) if _title_like(tag, tag=True)]

    stripped = _strip_brackets(stem)
    stripped = _KIND_WORD.sub(" ", stripped)  # 劇場版 / WEB予告 / OVA 这类词不进标题
    stripped = re.sub(r"#\s*\d{1,3}\b", " ", stripped)  # 「WEB予告 #01」的编号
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

    kind, tag_episode = _detect(path, inner)
    if kind == KIND_MOVIE and episode is not None and 1900 <= episode <= 2100:
        # `[2017]` 这种数字多半是年份，不是集号——剧场版本身也没有集号
        episode, score, source = None, 0.0, "未命中"
    if episode is None and tag_episode is not None:
        # [OVA02] / [Menu1] / [IV01]：类型标记自带的编号就是集号
        episode, score, source = tag_episode, 0.70, "类型标记编号"

    return MediaInfo(
        path=path,
        episode=episode,
        season=season,
        kind=kind,
        lang=detect_lang(path),
        title=guess_title(inner),
        confidence=score,
        source=source,
    )
