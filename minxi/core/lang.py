"""判断一段字幕文本属于哪种语言，以及解析文件名里的语言标记。

**文本判定**只看字符所属的书写系统（script），不做统计模型。理由很实际：
一条字幕通常只有十几个字，任何概率语言识别器在这种样本上都不如一条硬规则
——「出现假名就是日语，出现谚文就是韩语」在这点字数上几乎不出错，而且结果
可解释、可复现。短句偶尔误判不要紧，调用方按「一组文本」累加后再判定，会
被大量正常样本纠正回来。

拉丁字母是唯一的例外：它同时承载英语、法语、德语、西语……只看字母分不出来。
所以对拉丁文本额外做一次**功能词计分**（the/and、le/la/les、der/die/das……），
分数差距不够大就退回英语——字幕里拉丁文本绝大多数是英语，宁可保守。

**语言标记**（文件名末尾的 ``.scjp``、``.chs``、``.zh-Hant``）用另一张表，
因为它不是一回事：ISO 639-1 只有 ``zh``，而字幕圈习惯用 ``sc``/``tc`` 区分
简繁（虽然 ISO 里 ``sc`` 是撒丁语、``tc`` 根本不存在），播放器却都认。
这两套写法都要认，而且拆分时要**沿用源文件那一套**，不能把 ``.tcjp`` 拆成
``.zh``/``.ja``——那样既丢了简繁信息，简日和繁日两份还会撞名。
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field

UND = "und"

LANG_LABELS: dict[str, str] = {
    "zh": "中文",
    "ja": "日语",
    "en": "英语",
    "ko": "韩语",
    "fr": "法语",
    "de": "德语",
    "es": "西班牙语",
    "pt": "葡萄牙语",
    "it": "意大利语",
    "ru": "俄语",
    "uk": "乌克兰语",
    "th": "泰语",
    "ar": "阿拉伯语",
    "el": "希腊语",
    "he": "希伯来语",
    "hi": "印地语",
    "vi": "越南语",
    "id": "印尼语",
    "ms": "马来语",
    "nl": "荷兰语",
    "pl": "波兰语",
    "tr": "土耳其语",
    "sv": "瑞典语",
    "da": "丹麦语",
    "no": "挪威语",
    "fi": "芬兰语",
    "cs": "捷克语",
    "sk": "斯洛伐克语",
    "hu": "匈牙利语",
    "ro": "罗马尼亚语",
    "bg": "保加利亚语",
    "hr": "克罗地亚语",
    "sr": "塞尔维亚语",
    "mk": "马其顿语",
    "sl": "斯洛文尼亚语",
    "lt": "立陶宛语",
    "lv": "拉脱维亚语",
    "et": "爱沙尼亚语",
    "ca": "加泰罗尼亚语",
    "gl": "加利西亚语",
    "fa": "波斯语",
    "ur": "乌尔都语",
    "bn": "孟加拉语",
    "ta": "泰米尔语",
    "te": "泰卢固语",
    "ml": "马拉雅拉姆语",
    "kn": "卡纳达语",
    "fil": "菲律宾语",
    "sw": "斯瓦希里语",
    UND: "未识别",
}

# 输出文件名里用的语言代码。CLI 的 --langs 也接受这些词，所以保持稳定。
LANG_CODES: tuple[str, ...] = (
    "zh", "ja", "en", "ko", "fr", "de", "es", "pt", "it", "ru", "uk",
    "th", "ar", "el", "he", "hi", "vi", "id", "ms", "nl", "pl", "tr",
    "sv", "da", "no", "fi", "cs", "sk", "hu", "ro", "bg", "hr", "sr", "mk",
    "sl", "lt", "lv", "et", "ca", "gl", "fa", "ur", "bn", "ta", "te",
    "ml", "kn", "fil", "sw",
)


def label(code: str) -> str:
    return LANG_LABELS.get(code, code)


def short(code: str) -> str:
    """"中文" → "zh" 之类的反向查找留给调用方；这里只保证代码合法。"""
    return code if code in LANG_LABELS else UND


# ------------------------------------------------------------ 文件名语言标记
#
# token → (语言代码, 中文变体)。变体只对中文有意义：hans=简体、hant=繁体。
# 这些写法来自两套体系，实际字幕文件里都在用：
#   ISO 639-1        zh / ja / en / ko / fr / de ...
#   ISO 639-2        chi / jpn / eng / kor / fre / ger ...
#   BCP 47           zh-Hans / zh-Hant / pt-BR
#   字幕圈习惯       chs / cht / sc / tc / gb / big5 / jp / kr / eng
#                  （sc 在 ISO 里其实是撒丁语、tc 不存在，但播放器只认这个）


def _alias(code: str, variant: str, *names: str) -> None:
    for name in names:
        TOKEN_ALIASES[name] = (code, variant)


TOKEN_ALIASES: dict[str, tuple[str, str]] = {}
_ALIASES: list[tuple[str, str, tuple[str, ...]]] = [
    ("zh", "hans", ("chs", "sc", "cn", "gb", "hans",
                    "zh-hans", "zh_cn", "zh-cn", "简", "简中", "简体", "简体中文", "简中字")),
    ("zh", "hant", ("cht", "tc", "tw", "hk", "big5", "hant",
                    "zh-hant", "zh_tw", "zh-tw", "繁", "繁中", "繁体", "繁體", "繁体中文", "繁中字")),
    ("zh", "", ("zh", "chi", "zho", "chinese", "中文", "汉语", "漢語")),
    ("ja", "", ("ja", "jp", "jpn", "jap", "japanese", "日语", "日文", "日本語")),
    ("en", "", ("en", "eng", "english", "英语", "英文", "英語")),
    ("ko", "", ("ko", "kor", "kr", "korean", "韩语", "韩文", "韓語", "韩")),
    ("fr", "", ("fr", "fre", "fra", "french", "法语", "法語")),
    ("de", "", ("de", "ger", "deu", "german", "德语", "德語")),
    ("es", "", ("es", "spa", "spanish", "西班牙语", "西语")),
    ("pt", "", ("pt", "por", "portuguese", "葡萄牙语", "葡语", "葡語")),
    ("it", "", ("it", "ita", "italian", "意大利语", "意语")),
    ("ru", "", ("ru", "rus", "russian", "俄语", "俄語")),
    ("uk", "", ("uk", "ukr", "ukrainian", "乌克兰语")),
    ("th", "", ("th", "tha", "thai", "泰语", "泰語")),
    ("ar", "", ("ar", "ara", "arabic", "阿拉伯语")),
    ("el", "", ("el", "gre", "ell", "greek", "希腊语", "希臘語")),
    ("he", "", ("he", "heb", "hebrew", "希伯来语")),
    # hi 在 Jellyfin 一类播放器里是「听障字幕」旗标（.en.hi），单独用才指印地语。
    # 为避免把旗标当语言摘掉，这里只认 hin / hindi。
    ("hi", "", ("hin", "hindi", "印地语")),
    ("vi", "", ("vi", "vie", "vietnamese", "越南语", "越南語")),
    ("id", "", ("id", "ind", "indonesian", "印尼语")),
    ("ms", "", ("ms", "may", "msa", "malay", "马来语", "馬來語")),
    ("nl", "", ("nl", "dut", "nld", "dutch", "荷兰语")),
    ("pl", "", ("pl", "pol", "polish", "波兰语")),
    ("tr", "", ("tr", "tur", "turkish", "土耳其语")),
    ("sv", "", ("sv", "swe", "swedish", "瑞典语")),
    ("da", "", ("da", "dan", "danish", "丹麦语")),
    ("no", "", ("no", "nor", "norwegian", "挪威语")),
    ("fi", "", ("fi", "fin", "finnish", "芬兰语")),
    ("cs", "", ("cs", "cze", "ces", "czech", "捷克语")),
    ("sk", "", ("sk", "slo", "slk", "slovak", "斯洛伐克语")),
    ("hu", "", ("hu", "hun", "hungarian", "匈牙利语")),
    ("ro", "", ("ro", "rum", "ron", "romanian", "罗马尼亚语")),
    ("bg", "", ("bg", "bul", "bulgarian", "保加利亚语")),
    ("hr", "", ("hr", "hrv", "croatian", "克罗地亚语")),
    ("sr", "", ("sr", "srp", "serbian", "塞尔维亚语")),
    ("sl", "", ("sl", "slv", "slovenian", "斯洛文尼亚语")),
    ("lt", "", ("lt", "lit", "lithuanian", "立陶宛语")),
    ("lv", "", ("lv", "lav", "latvian", "拉脱维亚语")),
    ("et", "", ("et", "est", "estonian", "爱沙尼亚语")),
    ("ca", "", ("ca", "cat", "catalan", "加泰罗尼亚语")),
    ("gl", "", ("gl", "glg", "galician", "加利西亚语")),
    ("fa", "", ("fa", "per", "fas", "persian", "波斯语")),
    ("ur", "", ("ur", "urd", "urdu", "乌尔都语")),
    ("bn", "", ("bn", "ben", "bengali", "孟加拉语")),
    ("ta", "", ("ta", "tam", "tamil", "泰米尔语")),
    ("te", "", ("te", "tel", "telugu", "泰卢固语")),
    ("ml", "", ("ml", "mal", "malayalam", "马拉雅拉姆语")),
    ("kn", "", ("kn", "kan", "kannada", "卡纳达语")),
    ("fil", "", ("fil", "tl", "tgl", "tagalog", "filipino", "菲律宾语")),
    ("sw", "", ("sw", "swa", "swahili", "斯瓦希里语")),
]
for _code, _variant, _names in _ALIASES:
    _alias(_code, _variant, *_names)

# 非语言的尾部旗标：拆分时应原样带到每个输出名后面
FLAGS: frozenset[str] = frozenset({
    "forced", "sdh", "cc", "hi", "default", "signs", "songs",
    "commentary", "dub", "foreign", "full", "alt",
})


def token_of(token: str) -> tuple[str, str] | None:
    """单个语言标记 → (语言代码, 中文变体)；不是语言标记则返回 None。"""
    return TOKEN_ALIASES.get(token.strip().lower())


def _consume(text: str) -> list[tuple[str, str, str]] | None:
    """把一段连续字母切成若干语言标记（``scjp`` → sc + jp）。切不开就返回 None。

    字幕圈常把两个标记直接连写（``scjp`` = 简中+日），也常加 ``&`` 连接，
    所以这里要能回溯：优先长标记，走不通再换短的。
    """
    size = len(text)
    memo: dict[int, list[tuple[str, str, str]] | None] = {}

    def walk(start: int) -> list[tuple[str, str, str]] | None:
        if start == size:
            return []
        if start in memo:
            return memo[start]
        memo[start] = None
        for end in range(size, start, -1):
            found = TOKEN_ALIASES.get(text[start:end])
            if found is None:
                continue
            rest = walk(end)
            if rest is not None:
                memo[start] = [(text[start:end], found[0], found[1])] + rest
                break
        return memo[start]

    return walk(0)


_REGION = re.compile(r"^([a-z]{2,3})[-_]([a-z]{2}|\d{3})$")


def split_tokens(segment: str) -> list[tuple[str, str, str]] | None:
    """解析一个点段里的语言标记。返回 [(写法, 语言代码, 变体)]，失败返回 None。"""
    text = segment.strip().lower()
    if not text or len(text) > 24:
        return None
    found: list[tuple[str, str, str]] = []
    for piece in re.split(r"[&+]", text):
        part = _consume(piece)
        if part is None:
            # pt-BR / en-US / es-419 这类带地区的标签，整段当标记，保留地区写法
            region = _REGION.match(piece)
            base = TOKEN_ALIASES.get(region.group(1)) if region else None
            if base is None:
                return None
            part = [(piece, base[0], base[1])]
        found.extend(part)
    return found or None


# ---------------------------------------------------------------- 字符归类

_HAN = (
    (0x3400, 0x4DBF),   # 扩展 A
    (0x4E00, 0x9FFF),   # 基本区
    (0xF900, 0xFAFF),   # 兼容汉字
    (0x20000, 0x2A6DF),  # 扩展 B
)
_KANA = (
    (0x3040, 0x309F),   # 平假名
    (0x30A0, 0x30FF),   # 片假名
    (0x31F0, 0x31FF),   # 片假名语音扩展
    (0xFF66, 0xFF9D),   # 半角片假名
)
_HANGUL = ((0x1100, 0x11FF), (0x3130, 0x318F), (0xAC00, 0xD7AF))
_CYRILLIC = ((0x0400, 0x04FF), (0x0500, 0x052F))
_THAI = ((0x0E00, 0x0E7F),)
_ARABIC = ((0x0600, 0x06FF), (0x0750, 0x077F), (0xFB50, 0xFDFF))
_GREEK = ((0x0370, 0x03FF), (0x1F00, 0x1FFF))
_HEBREW = ((0x0590, 0x05FF),)
_DEVANAGARI = ((0x0900, 0x097F),)

# 覆盖标签 {..}；以及绘图指令 \p1 之后的矢量路径（不是文本，不该计入语言）
_OVERRIDE = re.compile(r"\{[^}]*\}")
_DRAWING = re.compile(r"\\p[1-9]\d*", re.IGNORECASE)
# 换行与硬空格，属于排版记号而不是文字
_BREAKS = re.compile(r"\\[Nnh]")
# 拉丁单词：只取字母串，数字与符号不参与语言计分
_WORD = re.compile(r"[^\W\d_]+", re.UNICODE)


def _in(ch: str, ranges: tuple[tuple[int, int], ...]) -> bool:
    code = ord(ch)
    for low, high in ranges:
        if low <= code <= high:
            return True
    return False


def is_latin(ch: str) -> bool:
    code = ord(ch)
    return (
        ("a" <= ch <= "z")
        or ("A" <= ch <= "Z")
        or (0x00C0 <= code <= 0x024F)   # 西欧 / 中欧
        or (0x1E00 <= code <= 0x1EFF)   # 越南语等扩展附加
    )


def _fold(text: str) -> str:
    """去掉重音符并转小写，``é``/``e``、``Đ``/``d`` 视为同一个词。"""
    text = unicodedata.normalize("NFKD", text.lower())
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return text.replace("đ", "d")


@dataclass
class ScriptCount:
    """一组文本的书写系统统计。可累加，最后再判定语言。"""

    han: int = 0
    kana: int = 0
    hangul: int = 0
    latin: int = 0
    cyrillic: int = 0
    thai: int = 0
    arabic: int = 0
    greek: int = 0
    hebrew: int = 0
    devanagari: int = 0
    # 拉丁单词计数，用来在英 / 法 / 德 / 西 … 之间做区分
    words: Counter = field(default_factory=Counter)
    # 只在某些语言里出现的西里尔字母（і ї є ґ / ђ ћ џ / ѓ ќ），用来分乌、塞、马其顿
    special: str = ""

    def add(self, text: str) -> "ScriptCount":
        if not text:
            return self
        for ch in text:
            if _in(ch, _HAN) or ch in "々〇":
                self.han += 1
            elif _in(ch, _KANA):
                self.kana += 1
            elif _in(ch, _HANGUL):
                self.hangul += 1
            elif is_latin(ch):
                self.latin += 1
            elif _in(ch, _CYRILLIC):
                self.cyrillic += 1
                if ch.lower() in "іїєґўђћџљњѓќѕ":
                    self.special += ch.lower()
            elif _in(ch, _THAI):
                self.thai += 1
            elif _in(ch, _ARABIC):
                self.arabic += 1
            elif _in(ch, _GREEK):
                self.greek += 1
            elif _in(ch, _HEBREW):
                self.hebrew += 1
            elif _in(ch, _DEVANAGARI):
                self.devanagari += 1

        if self.latin:
            for word in _WORD.findall(text):
                if is_latin(word[0]) and len(word) <= 24:
                    self.words[_fold(word)] += 1
        return self

    def merge(self, other: "ScriptCount") -> "ScriptCount":
        for name in _FIELDS:
            setattr(self, name, getattr(self, name) + getattr(other, name))
        self.words.update(other.words)
        self.special += other.special
        return self

    @property
    def total(self) -> int:
        return (
            self.han + self.kana + self.hangul + self.latin + self.cyrillic
            + self.thai + self.arabic + self.greek + self.hebrew + self.devanagari
        )

    def lang(self) -> str:
        if self.total == 0:
            return UND
        if self.hangul:
            return "ko"
        if self.kana:
            # 纯假名当然是日语；汉字里夹一两个假名（人名、拟声）也算日语。
            # 但中文句子里偶尔混进「さん」这类写法时，假名占比会很低。
            if self.han == 0 or self.kana * 100 >= (self.kana + self.han) * 8:
                return "ja"
            return "zh"
        if self.han:
            return "zh"
        if self.thai:
            return "th"
        if self.arabic:
            return "ar"
        if self.cyrillic:
            if any(ch in self.special for ch in "іїєґў"):
                return "uk"
            if any(ch in self.special for ch in "ђћџљњ"):
                return "sr"
            if any(ch in self.special for ch in "ѓќѕ"):
                return "mk"
            return "ru"
        if self.hebrew:
            return "he"
        if self.devanagari:
            return "hi"
        if self.greek and not self.latin:
            return "el"
        if self.latin:
            return _latin_lang(self.words)
        return UND


_FIELDS = tuple(
    name for name in ScriptCount.__dataclass_fields__ if name not in ("words", "special")
)


# 拉丁语言的功能词。只放「高频且短」的虚词——它们在任何一段正常文本里都会
# 反复出现，比字母组合特征稳得多。单字母（a / i / o / e / y）故意不收：
# 它们在几种语言里都常见，纳入反而互相污染。
_STOPWORDS: dict[str, frozenset[str]] = {
    "en": frozenset("""
        the and you that was for are with this have from not but they what all were
        when there can which your will would could should about into than then them
        these those been being has had did does doing just know like dont is it to of
        in on at as by or an be he she we my me our their his her its no so if up out
        who whom whose why how because while after before again here very only own same
        too also more most some any each other such
    """.split()),
    "fr": frozenset("""
        le la les de des et un une est que qui dans pour pas vous nous il elle sur avec
        ce cette ces je tu au du en se son sa ses mais plus ne par comme tout tous toute
        mes tes leur leurs mon ma notre votre aux quel quelle quels etait sont etre avoir
        fait encore bien deux meme si oui non merci bonjour
    """.split()),
    "de": frozenset("""
        der die das und ist nicht ein eine ich du er sie es wir ihr mit auf fuer von zu
        den dem des sich aber auch wie was wenn nur noch ja so bin habe hat hatte werden
        wird wurde sind sein meine meine dein deine sein ihre unser eure diese dieser
        dieses kann koennen muss soll will hier dort sehr schon immer etwas nichts
    """.split()),
    "es": frozenset("""
        el la los las de que y en un una es por con para no se su al del lo como mas
        pero sus le ya o este esta estos estas entre cuando muy sin sobre tambien me
        hasta hay donde quien desde todo todos nos durante uno les ni contra otros ese
        eso ellos esto porque ahora aqui asi cada nunca siempre
    """.split()),
    "pt": frozenset("""
        os de que e do da em um uma para com nao se na por mais dos como mas foi ao ele
        das tem seu sua ou ser quando muito ha nos ja esta eu tambem so pelo pela ate
        isso ela entre era depois sem mesmo aos ter seus quem nas me esse eles estao
        voce tinha foram essa nem suas meu minha tem pelos elas havia seja qual sera
        tenho lhe deles essas esses pelas fosse dele agora aqui assim cada nunca sempre
    """.split()),
    "it": frozenset("""
        il di che e la per un in non una da a con si ma ho le lo gli del come piu questo
        quello al dei delle sono essere anche se ha aveva quando molto puo fare bene io
        tu lui lei noi voi loro mio mia tuo tua suo sua nostro vostra adesso ancora
        sempre ogni nessuno tutto tutti cosi dove perche
    """.split()),
    "nl": frozenset("""
        het een en van is dat op te in met voor niet zijn er maar om ook als dan hij zij
        wij ik was worden wordt door naar bij uit over kan zou deze dit die hebben heeft
        had mijn jouw zijn haar ons jullie hun nog al weer hier daar wat wie hoe waarom
        omdat tussen tegen zonder
    """.split()),
    "pl": frozenset("""
        i w nie na z do to ze sie jest o a jak po co tak dla od za ale przez ich byc juz
        tylko jeszcze moze mi ty on ona my wy oni ten ta te tego tej moj twoj swoj jego
        jej nas was gdy gdzie kiedy bardzo teraz tutaj takze oraz albo
    """.split()),
    "id": frozenset("""
        yang dan di itu dengan untuk tidak ini dari akan pada juga saya kami kita mereka
        ada bisa karena ke dalam adalah sudah atau tapi jika saat lebih belum harus
        hanya masih saja kalau seperti sudah kami engkau dia nya atas bawah sini sana
    """.split()),
    "vi": frozenset("""
        va cua la co khong duoc trong nhung nguoi mot cho voi nay khi da de ra den nhu
        tu ve se cac cung nhung hay thi ma neu rat do o anh em toi ban minh chung ta
        cung nhu thoi gian moi luc nao bao gio vi sao
    """.split()),
    "tr": frozenset("""
        ve bir bu da de icin ile cok daha ne var yok ama gibi kadar sonra sey ben sen o
        biz siz onlar olarak mi mu degil miydi neden nasil boyle simdi hep hic
    """.split()),
}


def _latin_lang(words: Counter) -> str:
    """按功能词命中数猜拉丁语言；分数不够集中就退回英语。"""
    if not words:
        return "en"
    scores: dict[str, int] = {}
    for code, table in _STOPWORDS.items():
        hit = 0
        for word, count in words.items():
            if word in table:
                hit += count
        if hit:
            scores[code] = hit
    if not scores:
        return "en"

    ranked = sorted(scores.items(), key=lambda item: -item[1])
    best, score = ranked[0]
    second = ranked[1][1] if len(ranked) > 1 else 0
    # 一句话只有几个词的时候别硬猜；整组统计时英语字幕动辄几百个命中
    if score >= 3 and score >= second * 1.3:
        return best
    return "en"


def visible(text: str) -> str:
    """去掉覆盖标签与换行记号，只留观众真正看到的文字。"""
    if not text:
        return ""
    if _DRAWING.search(text):
        # \p1 之后是矢量绘图（画个 logo、画个箭头），里面没有自然语言
        return ""
    plain = _OVERRIDE.sub("", text)
    return _BREAKS.sub(" ", plain)


def count(text: str) -> ScriptCount:
    return ScriptCount().add(visible(text))


def detect(text: str) -> str:
    """单条文本的语言。批量判定请用 :func:`detect_many`。"""
    return count(text).lang()


def detect_many(texts) -> str:
    """把多条文本的字符数汇总后再判定——短句误判会被整体样本纠正。"""
    total = ScriptCount()
    for text in texts:
        total.add(visible(text))
    return total.lang()


def split_lines(text: str) -> list[str]:
    """按 ``\\N`` 硬换行切成多行。``\\n`` 是软换行，不当分隔符。"""
    return re.split(r"\\N", text)
