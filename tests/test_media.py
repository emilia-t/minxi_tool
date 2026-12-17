"""文件名类型判定：OVA / 剧场版 / 予告 / CM / Menu / Remix / Music / IV / Drama。

样本全部抄自真实资源名（`E:\\anime` 里跑出来的），不是凭空造的写法——
类型判定最怕的就是「按想象的格式写正则」，真实命名里的空格、连字符、
括号嵌套远比想象的乱。
"""

from __future__ import annotations

import unittest
from pathlib import Path

from minxi.core import media

BASE = Path(r"D:\anime")


def parse(name: str) -> media.MediaInfo:
    return media.parse(BASE / name)


class TestKindFromTags(unittest.TestCase):
    """整块括号就是类型标记的情况。"""

    def test_ova_and_oad(self) -> None:
        info = parse("[DBD-Raws][CLANNAD AFTER STORY][OVA][另一个世界 杏篇][1080P][BDRip][FLAC].mkv")
        self.assertEqual(info.kind, media.KIND_OVA)
        self.assertIsNone(info.episode, "OVA 没有编号，不该硬塞集号")

        info = parse("[Seto no Hanayome][OVA1][BDRIP][X264 AAC][720P].mp4")
        self.assertEqual(info.kind, media.KIND_OVA)
        self.assertEqual(info.episode, 1)

    def test_iv_needs_bracket_or_digits(self) -> None:
        info = parse("[VCB-Studio] Kaze ga Tsuyoku Fuiteiru [IV01][Ma10p_1080p][x265_aac].mkv")
        self.assertEqual(info.kind, media.KIND_IV)
        self.assertEqual(info.episode, 1)

        # 裸的 [IV]：Kami nomi 那张特典盘就是这么写的
        info = parse("[VCB-Studio] Kami nomi zo Shiru Sekai [IV][Ma10p_480p][x265_2aac].mkv")
        self.assertEqual(info.kind, media.KIND_IV)

    def test_drama_music_menu(self) -> None:
        info = parse("[VCB-Studio] Fullmetal Alchemist Brotherhood [Drama01][Ma10p_1080p][x265_flac].mkv")
        self.assertEqual((info.kind, info.episode), (media.KIND_DRAMA, 1))

        info = parse("[VCB-Studio] Kami nomi zo Shiru Sekai [Music01(All 4 You)][Ma10p_1080p][x265_flac].mkv")
        self.assertEqual((info.kind, info.episode), (media.KIND_MUSIC, 1))
        self.assertEqual(info.title, "Kami nomi zo Shiru Sekai", "嵌套括号不该漏进标题")

        info = parse("[DBD-Raws][CLANNAD AFTER STORY][menu][03][1080P][BDRip][HEVC-10bit][FLAC].mkv")
        self.assertEqual((info.kind, info.episode), (media.KIND_MENU, 3))

        info = parse("[DHR][Accel World][Blu-Ray BOX][Menu1][BDRip][1080P][HEVC_P10_FLAC].mkv")
        self.assertEqual((info.kind, info.episode), (media.KIND_MENU, 1))

    def test_cm_is_not_pv(self) -> None:
        info = parse("[SumiSora&MAGI_ATELIER&CASO][Fate_Zero][BDRip][TVCM1][x264_flac](9077F36D).mkv")
        self.assertEqual((info.kind, info.episode), (media.KIND_CM, 1))

        info = parse("[DHR][Accel World][INFINITE_BURST][CM2][BDRip][1080P][HEVC_P10_FLAC].mkv")
        self.assertEqual((info.kind, info.episode), (media.KIND_CM, 2))

        info = parse("[Airota][Go-Toubun no Hanayome S2][CM Collection][Ma10p_1080p][x265_flac].mkv")
        self.assertEqual(info.kind, media.KIND_CM)

    def test_menu_beats_movie(self) -> None:
        # 剧场版的菜单是「菜单」，不是剧场版本体
        info = parse("[DMG] 劇場版 冴えない彼女の育てかた Fine Menu-A [BDRip][HEVC_FLAC][1080P].mkv")
        self.assertEqual(info.kind, media.KIND_MENU)

    def test_special_beats_movie(self) -> None:
        # 剧场版的 SP 是特典
        info = parse("[XYCC][Short Stories][BDRIP][MOVIE][SP01][BIG5][1080P].mkv")
        self.assertEqual((info.kind, info.episode), (media.KIND_SP, 1))


class TestKindFromText(unittest.TestCase):
    """类型标记写在括号外面。"""

    def test_movie(self) -> None:
        info = parse("[DMG] 劇場版 聲の形 [BDRip][AVC_AAC][1080P][CHS](AB0AECEC).mp4")
        self.assertEqual(info.kind, media.KIND_MOVIE)
        self.assertEqual(info.title, "聲の形", "类型词不该留在标题里")

        info = parse("[FreeSub] Anohana Movie (CX 1280x720 x264 AAC)[GB].mp4")
        self.assertEqual(info.kind, media.KIND_MOVIE)

    def test_movie_year_is_not_episode(self) -> None:
        info = parse("[BYYM][No Game No Life the Movie Zero][2017][Web-Dl 4K][MP4].mp4")
        self.assertEqual(info.kind, media.KIND_MOVIE)
        self.assertIsNone(info.episode, "[2017] 是年份，不该当成第 2017 集")

    def test_web_yoyaku(self) -> None:
        info = parse("[DMG] 冴えない彼女の育てかた WEB予告 #01 [BDRip][HEVC_FLAC][1080P_Ma10P](07FA436F).mkv")
        self.assertEqual((info.kind, info.episode), (media.KIND_PV, 1))
        self.assertEqual(info.title, "冴えない彼女の育てかた")

    def test_forecast_in_special_disc(self) -> None:
        # 「特典映像」里装的是 PV，认 PV 更有用——「它是 PV」比「它是特典」信息量大
        info = parse("[DBD-Raws][言叶之庭][特典映像][PV2][1080P][BDRip][HEVC-10bit][FLAC].mkv")
        self.assertEqual((info.kind, info.episode), (media.KIND_PV, 2))

    def test_remix_and_music(self) -> None:
        info = parse("[DBD-Raws][Kara no Kyoukai][Remix][Gate of Seventh Heaven][1080P][BDRip].mkv")
        self.assertEqual(info.kind, media.KIND_REMIX)

        info = parse("[DBD-Raws][天空之城][ED][1080P][BDRip][HEVC-10bit][FLAC].mkv")
        self.assertEqual(info.kind, media.KIND_MUSIC)
        self.assertEqual(info.title, "天空之城", "以前标题会变成 ED")


class TestNoFalsePositive(unittest.TestCase):
    """类型判定宁可漏，不可把正片判成特典——那会让整部番在表里消失。"""

    def test_title_starting_with_sp(self) -> None:
        info = parse("[SOSG][SPY×FAMILY][01][BIG5][1080P].mkv")
        self.assertEqual(info.kind, media.KIND_NORMAL)
        self.assertEqual(info.title, "SPY×FAMILY")

    def test_roman_numeral_season(self) -> None:
        info = parse("[Group][Symphogear IV][03][BD][1080p].mkv")
        self.assertEqual(info.kind, media.KIND_NORMAL, "标题里的 IV 是第四季，不是采访")

    def test_title_word_drama_keeps_title(self) -> None:
        info = parse("[Group][Drama Club][01][BD].mkv")
        self.assertEqual(info.title, "Drama Club")

    def test_scope_folder(self) -> None:
        folder = Path(r"D:\anime\[Seed-Raws][2011-2018] Steins;Gate - TV+SP+MOVIE [BD][720p][AVC]")
        info = media.parse(folder / "[Seed-Raws] Steins;Gate - 01 (BD 1280x720 AVC AAC).mp4")
        self.assertEqual(info.kind, media.KIND_NORMAL, "「TV+SP+MOVIE」是发行范围，不是这一集的类型")
        self.assertEqual(info.episode, 1)

    def test_scope_block(self) -> None:
        info = parse("[DBD-Raws][CLANNAD][01-22TV全集+OVA+特别篇][1080P][BDRip][05].mkv")
        self.assertEqual(info.kind, media.KIND_NORMAL)


class TestKindMetadata(unittest.TestCase):
    def test_every_kind_has_label_and_family(self) -> None:
        kinds = [
            value
            for name, value in vars(media).items()
            if name.startswith("KIND_") and isinstance(value, str)
        ]
        self.assertGreaterEqual(len(kinds), 13)
        for kind in kinds:
            self.assertIn(kind, media.KIND_LABELS)
            self.assertTrue(media.kind_family(kind))

    def test_normal_has_no_tag(self) -> None:
        self.assertEqual(parse("Show 01.mkv").kind_tag, "")
        self.assertEqual(parse("[Group][Show][OVA02][BD].mkv").kind_tag, "OVA")

    def test_ova_and_sp_are_same_family(self) -> None:
        self.assertEqual(media.kind_family(media.KIND_OVA), media.kind_family(media.KIND_SP))
        self.assertNotEqual(media.kind_family(media.KIND_CM), media.kind_family(media.KIND_PV))


class TestTitleAndNoiseTags(unittest.TestCase):
    """标题提取：末尾的校验码/技术标签不能顶替作品名（真实样本见 异域-11番小队）。"""

    def test_crc_hash_tag_is_not_title(self) -> None:
        info = parse(
            "[YYDM-11FANS][Suzumiya Haruhi no Yuuutsu 2009][01][BDRIP]"
            "[720P][X264-10bit_AAC][1BF88527].mp4"
        )
        self.assertEqual(info.title, "Suzumiya Haruhi no Yuuutsu 2009", "末尾 CRC 校验码不该被当成作品名")
        self.assertEqual(info.episode, 1)

        info = parse("[YYDM-11FANS][Suzumiya Haruhi no Yuuutsu 2009][02][BDRIP][AAC][62EB2A1A].mp4")
        self.assertEqual(info.title, "Suzumiya Haruhi no Yuuutsu 2009")

    def test_pure_letter_hex_word_is_still_title(self) -> None:
        info = parse("[Group][DECADE][01][1080p].mkv")
        self.assertEqual(info.title, "DECADE", "全是字母的十六进制串（DECADE）是作品名，不是哈希")

    def test_technical_tail_tags_not_title(self) -> None:
        for tag in ("v2", "SC", "TC", "WEB-DL", "Hi10P", "DVDrip"):
            info = parse(f"[Group][Show Name][03][1080P][{tag}].mkv")
            self.assertEqual(info.title, "Show Name", f"[{tag}] 是技术标签，不该当作品名")
            self.assertEqual(info.episode, 3)

    def test_leading_number_episode_subtitle(self) -> None:
        info = parse("01_涼宮春日的憂鬱 I.ass")
        self.assertEqual(info.title, "01_涼宮春日的憂鬱 I", "标题不该被切")
        self.assertEqual(info.episode, 1)

        info = parse("12_某话.ass")
        self.assertEqual(info.episode, 12)

    def test_leading_number_not_episode_for_title_or_year(self) -> None:
        self.assertIsNone(parse("86 - Eighty Six.ass").episode, "标题开头的数字不是集号")
        self.assertIsNone(parse("2012_年度精选.ass").episode, "年份不是集号")
        self.assertIsNone(parse("99.9 刑事専門弁護士.ass").episode)


if __name__ == "__main__":
    unittest.main()
