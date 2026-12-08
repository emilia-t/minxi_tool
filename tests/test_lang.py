"""语言识别的测试。

这些用例的价值在于「短句」：字幕一句就十几个字，规则必须在这种样本上
也稳。凡是从真实字幕里抄出来的句子都注明了出处性质（中日双语字幕）。
"""

from __future__ import annotations

import unittest

from minxi.core import lang


class TestDetect(unittest.TestCase):
    def test_japanese_with_kana(self) -> None:
        self.assertEqual(
            lang.detect("アジリティ万能論なんていうのは所詮単なる幻想なんですよ"), "ja"
        )
        self.assertEqual(lang.detect("確かにアジリティは重要なステータスです"), "ja")
        self.assertEqual(lang.detect("ご愁傷様 と"), "ja")

    def test_japanese_with_one_kana_among_kanji(self) -> None:
        # 「速射と回避」只有一个假名，但占汉字比例够高，仍应判日语
        self.assertEqual(lang.detect("速射と回避"), "ja")

    def test_chinese(self) -> None:
        self.assertEqual(lang.detect("敏捷万能论终究不过是一个幻想"), "zh")
        self.assertEqual(lang.detect("快速射击与回避"), "zh")
        self.assertEqual(lang.detect("BoB：Bullet of Bullets的簡稱"), "zh")

    def test_english(self) -> None:
        self.assertEqual(lang.detect("I thought it was sold out."), "en")
        self.assertEqual(lang.detect("Okay"), "en")

    def test_korean_russian_thai(self) -> None:
        self.assertEqual(lang.detect("안녕하세요"), "ko")
        self.assertEqual(lang.detect("Привет, мир"), "ru")
        self.assertEqual(lang.detect("สวัสดีครับ"), "th")

    def test_numbers_and_symbols_are_und(self) -> None:
        self.assertEqual(lang.detect("12345"), "und")
        self.assertEqual(lang.detect(""), "und")
        self.assertEqual(lang.detect("……！？"), "und")

    def test_override_tags_are_ignored(self) -> None:
        self.assertEqual(lang.detect(r"{\pos(640,550)\bord2}槍的世界"), "zh")
        self.assertEqual(lang.detect(r"{\i1}Hello{\i0}"), "en")

    def test_drawing_lines_are_und(self) -> None:
        # \p1 之后是矢量路径，里面没有自然语言，不该被当成英文或中文
        self.assertEqual(lang.detect(r"{\p1}m 0 0 l 200 0 200 100{\p0}"), "und")

    def test_hard_breaks_do_not_count(self) -> None:
        self.assertEqual(lang.detect("中文\\N日本語"), "zh")


class TestAggregate(unittest.TestCase):
    def test_one_short_line_can_be_outvoted(self) -> None:
        # 单看「喔」是中文，但同组全是日语时应该判成日语
        self.assertEqual(lang.detect("喔"), "zh")
        self.assertEqual(lang.detect_many(["喔", "そうですね", "はい"]), "ja")

    def test_merge_adds_fields(self) -> None:
        total = lang.ScriptCount()
        total.merge(lang.count("中文"))
        total.merge(lang.count("ええ"))
        self.assertEqual((total.han, total.kana), (2, 2))
        self.assertEqual(total.lang(), "ja")

    def test_empty_group(self) -> None:
        self.assertEqual(lang.ScriptCount().lang(), "und")


class TestLatinLanguages(unittest.TestCase):
    """拉丁字母要能分出英语之外的语言——不然法语字幕会被命名成 .en。"""

    SAMPLES = {
        "en": [
            "I don't know what you're talking about.",
            "This is not the right way to do it.",
        ],
        "fr": [
            "Je ne sais pas de quoi vous parlez.",
            "Ce n'est pas la bonne façon de faire.",
        ],
        "de": [
            "Ich weiß nicht, wovon du sprichst.",
            "Das ist nicht der richtige Weg.",
        ],
        "es": [
            "No sé de qué estás hablando.",
            "Esta no es la forma correcta de hacerlo.",
        ],
        "pt": [
            "Não sei do que você está falando.",
            "Esta não é a maneira correta.",
        ],
        "it": [
            "Non so di cosa stai parlando.",
            "Questo non è il modo giusto.",
        ],
        "nl": [
            "Ik weet niet waar je het over hebt.",
            "Dit is niet de juiste manier.",
        ],
        "pl": [
            "Nie wiem, o czym mówisz.",
            "To nie jest właściwy sposób.",
        ],
        "id": [
            "Saya tidak tahu apa yang kamu bicarakan.",
            "Ini bukan cara yang benar.",
        ],
        "vi": [
            "Tôi không biết bạn đang nói về cái gì.",
            "Đây không phải là cách đúng.",
        ],
        "tr": [
            "Ne hakkında konuştuğunu bilmiyorum.",
            "Bu bunu yapmanın doğru yolu değil.",
        ],
    }

    def test_each_language(self) -> None:
        for code, texts in self.SAMPLES.items():
            self.assertEqual(lang.detect_many(texts), code, f"{code} 被判错了")

    def test_short_english_line_stays_english(self) -> None:
        self.assertEqual(lang.detect("Okay"), "en")
        self.assertEqual(lang.detect("No way"), "en")

    def test_unknown_latin_defaults_to_english(self) -> None:
        # 分数不够集中时不硬猜，退回英语（字幕里拉丁文本绝大多数是英语）
        self.assertEqual(lang.detect("Sword Art Online"), "en")


class TestOtherScripts(unittest.TestCase):
    def test_ukrainian_serbian_macedonian(self) -> None:
        self.assertEqual(lang.detect("Привіт, як справи? Це не той шлях."), "uk")
        self.assertEqual(lang.detect("Ђорђе је рекао да ће доћи сутра."), "sr")
        self.assertEqual(lang.detect("Ќе дојде утре, не грижи се."), "mk")

    def test_russian_stays_russian(self) -> None:
        self.assertEqual(lang.detect("Привет, как дела? Это не тот путь."), "ru")


class TestLanguageMarkers(unittest.TestCase):
    def test_compound_marker_is_split_into_tokens(self) -> None:
        self.assertEqual(
            [(item[0], item[1]) for item in lang.split_tokens("scjp")],
            [("sc", "zh"), ("jp", "ja")],
        )
        self.assertEqual(lang.split_tokens("tcjp")[0], ("tc", "zh", "hant"))
        self.assertEqual(
            [item[0] for item in lang.split_tokens("chs&jpn")], ["chs", "jpn"]
        )

    def test_iso_and_bcp47_forms(self) -> None:
        self.assertEqual(lang.split_tokens("eng")[0], ("eng", "en", ""))
        self.assertEqual(lang.split_tokens("jpn")[0], ("jpn", "ja", ""))
        self.assertEqual(lang.split_tokens("zh-Hant")[0], ("zh-hant", "zh", "hant"))
        self.assertEqual(lang.split_tokens("pt-BR")[0], ("pt-br", "pt", ""))

    def test_non_language_segments(self) -> None:
        for segment in ("1080p", "BDrip", "FLAC", "x264", "2024"):
            self.assertIsNone(lang.split_tokens(segment), segment)


class TestLineSplit(unittest.TestCase):
    def test_split_on_hard_break_only(self) -> None:
        self.assertEqual(lang.split_lines("中文\\NEnglish"), ["中文", "English"])

    def test_soft_break_is_not_a_separator(self) -> None:
        self.assertEqual(lang.split_lines("一行\\n还是同一行"), ["一行\\n还是同一行"])


class TestLabels(unittest.TestCase):
    def test_known_labels(self) -> None:
        self.assertEqual(lang.label("zh"), "中文")
        self.assertEqual(lang.label("ja"), "日语")
        self.assertEqual(lang.label("und"), "未识别")

    def test_unknown_falls_back_to_code(self) -> None:
        self.assertEqual(lang.label("xx"), "xx")


if __name__ == "__main__":
    unittest.main()
