"""文件名解析与字幕-视频配对。用的是真实发布命名。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from minxi.core import match, media

DBD_DIR = "[DBD-Raws][刀剑神域][01-25TV全集+SP][1080P][BDRip][HEVC-10bit][简繁外挂][FLAC][MKV]"


def sub_name(ep: int, lang: str = "tc") -> str:
    return (
        f"[DBD-Raws][Sword Art Online][Mini Anime][{ep:02d}]"
        f"[1080P][BDRip][HEVC-10bit][FLAC].{lang}.ass"
    )


def video_name(ep: int) -> str:
    return (
        f"[Snow-Raws] ソードアート・オンライン 第一季 第{ep:02d}話"
        f"(BD 1920x1080 HEVC-YUV420P10 FLACx2).mkv"
    )


class TestParse(unittest.TestCase):
    def test_japanese_episode(self) -> None:
        info = media.parse(Path(video_name(3)))
        self.assertEqual(info.episode, 3)
        self.assertEqual(info.kind, media.KIND_NORMAL)
        self.assertEqual(info.confidence, 0.95)
        self.assertEqual(info.title, "ソードアート・オンライン 第一季")

    def test_bracket_episode_and_lang(self) -> None:
        info = media.parse(Path(DBD_DIR) / "迷你动画" / sub_name(2))
        self.assertEqual(info.episode, 2)
        self.assertEqual(info.lang, "tc")
        self.assertEqual(info.kind, media.KIND_MINI)
        self.assertEqual(info.title, "Sword Art Online")

    def test_sxxexx(self) -> None:
        info = media.parse(Path("[Group][Show][S02E11][1080p].ass"))
        self.assertEqual(info.episode, 11)
        self.assertEqual(info.season, 2)

    def test_nced_is_not_episode_number(self) -> None:
        info = media.parse(Path("[Group][Show][NCOP][1080p].mkv"))
        self.assertEqual(info.kind, media.KIND_NC)

    def test_lang_from_suffix_chain(self) -> None:
        self.assertEqual(media.detect_lang(Path("a.tc.ass")), "tc")
        self.assertEqual(media.detect_lang(Path("a.sc.ass")), "sc")
        self.assertIsNone(media.detect_lang(Path("a.ass")))

    def test_ova_and_sp_pair_up(self) -> None:
        """视频叫 [OVA]、字幕叫 [SP01] 是常态：拆细类型后不能反而配不上。"""
        video = Path("[Group][Show][OVA01][BD].mkv")
        sub = Path("[Group][Show][SP01][BD].tc.ass")
        result = match.match([sub], [video], policy="strict")
        self.assertEqual(len(result.pairs), 1, result.unmatched)
        self.assertEqual(result.pairs[0].video.kind, media.KIND_OVA)
        self.assertEqual(result.pairs[0].sub.kind, media.KIND_SP)

    def test_cm_subtitle_does_not_steal_main_episode(self) -> None:
        video = Path("[Group][Show][01][BD].mkv")
        sub = Path("[Group][Show][CM01][BD].ass")
        result = match.match([sub], [video], policy="strict")
        self.assertEqual(result.pairs, [], "CM01 不该配到正片第 1 集")

    def test_cm_also_blocked_under_auto(self) -> None:
        """auto 策略会跨类型凑合，但 CM / 菜单这类不该跟着凑。"""
        video = Path("[Group][Show][01][BD].mkv")
        sub = Path("[Group][Show][CM01][BD].ass")
        menu = Path("[Group][Show][Menu01][BD].ass")
        result = match.match([sub, menu], [video], policy="auto")
        self.assertEqual(result.pairs, [])
        self.assertEqual(len(result.unmatched), 2)

    def test_movie_subtitle_pairs_with_single_movie_video(self) -> None:
        """剧场版没有集号：同类型无集号视频只有一个时直接配对。"""
        video = Path("[Group] Movie [1080P].mp4")
        sub = Path("[Group] Movie [简繁].ass")
        result = match.match([sub], [video])
        self.assertEqual(len(result.pairs), 1, result.unmatched)
        self.assertEqual(result.pairs[0].target, video.with_name("[Group] Movie [1080P].ass"))
        self.assertIn("无集号", result.pairs[0].reason)

    def test_episode_less_movies_are_paired_by_title(self) -> None:
        """同一系列有多部剧场版时，按文件名里的标题挑对应的那一部。"""
        v1 = Path("[空之境界][俯瞰风景][1080P].mp4")
        v2 = Path("[空之境界][矛盾螺旋][1080P].mp4")
        s1 = Path("[空之境界][矛盾螺旋][简繁].ass")
        s2 = Path("[空之境界][俯瞰风景][简繁].ass")
        result = match.match([s1, s2], [v1, v2])
        pairs = {p.sub.path.name: p.video.path.name for p in result.pairs}
        self.assertEqual(
            pairs,
            {
                "[空之境界][矛盾螺旋][简繁].ass": "[空之境界][矛盾螺旋][1080P].mp4",
                "[空之境界][俯瞰风景][简繁].ass": "[空之境界][俯瞰风景][1080P].mp4",
            },
        )

    def test_episode_less_subtitle_does_not_pair_with_numbered_episode(self) -> None:
        result = match.match(
            [Path("[Group] Show 特别篇.ass")],
            [Path("[Group] Show [01][1080p].mkv")],
        )
        self.assertEqual(result.pairs, [])
        self.assertIn("无法从文件名识别集号", result.unmatched[0][1])


class TestMatch(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.video_dir = self.root / "video"
        self.sub_dir = self.root / "subs" / DBD_DIR / "迷你动画"
        self.video_dir.mkdir(parents=True)
        self.sub_dir.mkdir(parents=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _make(self, episodes: list[int], langs: tuple[str, ...] = ("tc",)) -> tuple[list[Path], list[Path]]:
        subs: list[Path] = []
        videos: list[Path] = []
        for ep in episodes:
            videos.append(self.video_dir / video_name(ep))
            for lang in langs:
                subs.append(self.sub_dir / sub_name(ep, lang))
        for path in (*subs, *videos):
            path.write_text("x", encoding="utf-8")
        return subs, videos

    def test_pairs_episode_across_naming_systems(self) -> None:
        subs, videos = self._make([1, 2, 3, 4])
        result = match.match(subs, videos)
        self.assertEqual(len(result.pairs), 4)
        self.assertFalse(result.unmatched)
        for pair in result.pairs:
            self.assertEqual(pair.sub.episode, pair.video.episode)
            self.assertIn(match.CROSS_KIND, pair.reason)

    def test_target_equals_video_name_with_lang(self) -> None:
        subs, videos = self._make([1])
        result = match.match(subs, videos)
        expected = videos[0].with_name(videos[0].stem + ".tc.ass")
        self.assertEqual(result.pairs[0].target, expected)

    def test_strict_policy_rejects_cross_kind(self) -> None:
        subs, videos = self._make([1, 2])
        result = match.match(subs, videos, policy="strict")
        self.assertEqual(len(result.pairs), 0)
        self.assertEqual(len(result.unmatched), 2)

    def test_missing_episode_is_unmatched(self) -> None:
        subs, _ = self._make([9])
        videos = [self.video_dir / video_name(1)]
        videos[0].write_text("x", encoding="utf-8")
        result = match.match(subs, videos)
        self.assertEqual(len(result.pairs), 0)
        self.assertIn("没有第 09 集", result.unmatched[0][1])

    def test_two_languages_get_distinct_targets(self) -> None:
        subs, videos = self._make([1], langs=("tc", "sc"))
        result = match.match(subs, videos)
        targets = {p.target.name for p in result.pairs}
        self.assertEqual(len(targets), 2)
        self.assertTrue(any(t.endswith(".tc.ass") for t in targets))
        self.assertTrue(any(t.endswith(".sc.ass") for t in targets))

    def test_unused_videos_reported(self) -> None:
        subs, videos = self._make([1])
        extra = self.video_dir / video_name(2)
        extra.write_text("x", encoding="utf-8")
        result = match.match(subs, [*videos, extra])
        self.assertEqual(len(result.unused_videos), 1)
        self.assertEqual(result.unused_videos[0].episode, 2)


class TestChineseNumeral(unittest.TestCase):
    def test_chinese_episode_numeral(self) -> None:
        cases = {"第一集": 1, "第二集": 2, "第十集": 10, "第十二集": 12, "第二十一集": 21}
        for text, expected in cases.items():
            info = media.parse(Path(f"[DBD-Raws][Sword Art Online][{text}][1080P].tc.ass"))
            self.assertEqual(info.episode, expected, text)
            self.assertEqual(info.lang, "tc", text)

    def test_cn_to_int_forms(self) -> None:
        self.assertEqual(media.cn_to_int("十二"), 12)
        self.assertEqual(media.cn_to_int("二十一"), 21)
        self.assertEqual(media.cn_to_int("一百零八"), 108)
        self.assertEqual(media.cn_to_int("7"), 7)
        self.assertIsNone(media.cn_to_int("甲"))

    def test_title_ignores_episode_block(self) -> None:
        info = media.parse(Path("[DBD-Raws][Sword Art Online][第十二話][1080P].tc.ass"))
        self.assertEqual(info.title, "Sword Art Online")


class TestFlattenedDirectory(unittest.TestCase):
    """目录名被并进文件名：前一段的 [01-12TV全集+SP] 不能污染类型和集号。"""

    def _parse(self, ep_token: str) -> media.MediaInfo:
        name = (
            f"{DBD_DIR}[DBD-Raws][Sword Art Online][{ep_token}]"
            f"[1080P][BDRip][HEVC-10bit][FLAC].sc.ass"
        )
        return media.parse(Path(name))

    def test_container_prefix_is_stripped(self) -> None:
        info = self._parse("05")
        self.assertEqual(info.episode, 5)
        self.assertEqual(info.lang, "sc")

    def test_scope_tag_does_not_change_kind(self) -> None:
        self.assertEqual(self._parse("05").kind, media.KIND_NORMAL)

    def test_chinese_episode_after_container_prefix(self) -> None:
        self.assertEqual(self._parse("第三集").episode, 3)

    def test_title_not_polluted_by_container(self) -> None:
        self.assertEqual(self._parse("05").title, "Sword Art Online")

    def test_scope_tag_alone_is_ignored(self) -> None:
        info = media.parse(Path(f"{DBD_DIR}/[DBD-Raws][Sword Art Online][07][FLAC].tc.ass"))
        self.assertEqual(info.kind, media.KIND_NORMAL)
        self.assertEqual(info.episode, 7)


class TestFullSeasonBatch(unittest.TestCase):
    """用户实测那批：24 个字幕（简繁各一）对 12 个视频，规则层必须全配。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.sub_dir = root / "subs"
        self.video_dir = root / "videos"
        self.sub_dir.mkdir()
        self.video_dir.mkdir()

        self.subs: list[Path] = []
        self.videos: list[Path] = []
        for ep in range(1, 13):
            token = f"{ep:02d}" if ep >= 5 else ["第一集", "第二集", "第三集", "第四集"][ep - 1]
            video = self.video_dir / video_name(ep)
            video.write_text("x", encoding="utf-8")
            self.videos.append(video)
            for lang in ("sc", "tc"):
                sub = self.sub_dir / (
                    f"{DBD_DIR}[DBD-Raws][Sword Art Online][{token}]"
                    f"[1080P][BDRip][HEVC-10bit][FLAC].{lang}.ass"
                )
                sub.write_text("x", encoding="utf-8")
                self.subs.append(sub)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_all_paired_without_llm(self) -> None:
        result = match.match(self.subs, self.videos)
        self.assertEqual(len(result.pairs), 24)
        self.assertFalse(result.unmatched)
        self.assertFalse(result.unused_videos)
        self.assertFalse(result.conflicts)

    def test_each_video_takes_both_languages(self) -> None:
        result = match.match(self.subs, self.videos)
        per_video: dict[str, set[str]] = {}
        for pair in result.pairs:
            per_video.setdefault(str(pair.video.path), set()).add(pair.sub.lang or "")
        self.assertEqual(len(per_video), 12)
        self.assertTrue(all(langs == {"sc", "tc"} for langs in per_video.values()))

    def test_no_cross_kind_false_alarm(self) -> None:
        result = match.match(self.subs, self.videos)
        self.assertFalse(any(match.CROSS_KIND in p.reason for p in result.pairs))

    def test_every_target_is_unique(self) -> None:
        result = match.match(self.subs, self.videos)
        self.assertEqual(len({p.target.name for p in result.pairs}), 24)


class TestBracketLang(unittest.TestCase):
    def test_lang_from_bracket_tag(self) -> None:
        self.assertEqual(media.detect_lang(Path("[SOSG][某动画][01][BIG5].ass")), "tc")
        self.assertEqual(media.detect_lang(Path("[A][B][01][GB].ass")), "sc")


if __name__ == "__main__":
    unittest.main()
