"""MKV 剧集字幕检查：内嵌 / 外挂 / 疑似 / 分组 / 导出。

样本目录照真实发布结构搭：视频和字幕同名，字幕带 ``.scjp`` 语言标记；
``Subs`` 子目录里放一份命名不一致的字幕，用来验证「疑似外挂」。
"""

from __future__ import annotations

import csv
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from minxi.core import subcheck
from tests.fixture_mkv import build_mkv

SHOW = "Show Name"


def video_name(show: str, episode: int) -> str:
    return f"[SUB][{show}][{episode:02d}][1080p][FLAC]"


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def video(self, episode: int, *, show: str = SHOW, container: str = "mkv",
              embedded: tuple[str, ...] = (), directory: Path | None = None) -> Path:
        folder = directory or self.root
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{video_name(show, episode)}.{container}"
        if container == "mkv":
            path.write_bytes(
                build_mkv(subtitles=tuple((code, "", False) for code in embedded))
            )
        else:
            path.write_bytes(b"fake container")
        return path

    def subtitle(self, episode: int, *, show: str = SHOW, suffix: str = ".scjp.ass",
                 directory: Path | None = None) -> Path:
        folder = directory or self.root
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{video_name(show, episode)}{suffix}"
        path.write_text("[Script Info]\n", encoding="utf-8")
        return path


class TestExternal(_Base):
    def test_same_stem_with_language_suffix(self) -> None:
        self.video(1)
        self.subtitle(1, suffix=".scjp.ass")
        self.subtitle(1, suffix=".tcjp.ass")

        report = subcheck.scan(self.root)
        entry = report.entries[0]
        self.assertEqual(len(entry.external), 2)
        self.assertEqual(entry.status, subcheck.STATUS_EXTERNAL)
        self.assertEqual(entry.external_text, "2 个 · 简日 / 繁日")
        self.assertTrue(entry.ok)

    def test_plain_same_name_subtitle(self) -> None:
        self.video(1)
        self.subtitle(1, suffix=".ass")
        entry = subcheck.scan(self.root).entries[0]
        self.assertEqual(len(entry.external), 1)
        self.assertEqual(entry.external_text, "1 个 · 未标注")
        self.assertEqual(entry.status, subcheck.STATUS_EXTERNAL)

    def test_subs_subdir_found_even_without_recursive(self) -> None:
        self.video(1)
        self.subtitle(1, suffix=".ass", directory=self.root / "Subs")
        report = subcheck.scan(self.root, recursive=False)
        entry = report.entries[0]
        self.assertTrue(entry.has_external)

    def test_no_subtitle(self) -> None:
        self.video(1)
        entry = subcheck.scan(self.root).entries[0]
        self.assertEqual(entry.status, subcheck.STATUS_NONE)
        self.assertEqual(entry.embedded_text, "无")
        self.assertEqual(entry.external_text, "无")
        self.assertFalse(entry.ok)

    def test_external_check_can_be_disabled(self) -> None:
        self.video(1)
        self.subtitle(1)
        entry = subcheck.scan(self.root, check_external=False).entries[0]
        self.assertFalse(entry.external)
        self.assertEqual(entry.external_text, "未检查")
        # 只查了内嵌，结论就只说内嵌，不冒充「无字幕」
        self.assertEqual(entry.status, subcheck.STATUS_NO_EMBEDDED)
        self.assertFalse(entry.ok)


class TestEmbedded(_Base):
    def test_embedded_only(self) -> None:
        self.video(1, embedded=("chi", "jpn"))
        entry = subcheck.scan(self.root).entries[0]
        self.assertEqual(len(entry.embedded), 2)
        self.assertEqual(entry.embedded_text, "2 轨 · 中/日")
        self.assertEqual(entry.status, subcheck.STATUS_EMBEDDED)
        self.assertEqual(entry.external_text, "无")

    def test_embedded_plus_external(self) -> None:
        self.video(1, embedded=("chi",))
        self.subtitle(1)
        entry = subcheck.scan(self.root).entries[0]
        self.assertEqual(entry.status, subcheck.STATUS_BOTH)

    def test_embedded_check_can_be_disabled(self) -> None:
        self.video(1, embedded=("chi",))
        entry = subcheck.scan(self.root, check_embedded=False).entries[0]
        self.assertIsNone(entry.info)
        self.assertEqual(entry.embedded_text, "未检查")
        self.assertEqual(entry.status, subcheck.STATUS_NO_EXTERNAL)

    def test_embedded_check_disabled_with_external(self) -> None:
        self.video(1)
        self.subtitle(1)
        entry = subcheck.scan(self.root, check_embedded=False).entries[0]
        self.assertEqual(entry.status, subcheck.STATUS_EXTERNAL)
        self.assertTrue(entry.ok)

    def test_both_checks_disabled(self) -> None:
        self.video(1)
        entry = subcheck.scan(self.root, check_embedded=False, check_external=False).entries[0]
        self.assertEqual(entry.status, subcheck.STATUS_SKIPPED)
        self.assertEqual(entry.embedded_text, "未检查")
        self.assertEqual(entry.external_text, "未检查")

    def test_unsupported_container(self) -> None:
        self.video(1, container="mp4")
        report = subcheck.scan(self.root, video_exts=(".mp4",))
        entry = report.entries[0]
        self.assertTrue(entry.unsupported)
        self.assertEqual(entry.embedded_text, "未支持")

    def test_broken_mkv_reports_error(self) -> None:
        path = self.root / f"{video_name(SHOW, 1)}.mkv"
        path.write_bytes(b"definitely not matroska")
        entry = subcheck.scan(self.root).entries[0]
        self.assertEqual(entry.status, subcheck.STATUS_ERROR)
        self.assertIn("Matroska", entry.detail)

    def test_broken_mkv_with_external_subtitle(self) -> None:
        """容器读不开时，外挂还是算数的，只是内嵌那半边没结论。"""
        path = self.root / f"{video_name(SHOW, 1)}.mkv"
        path.write_bytes(b"broken")
        self.subtitle(1)
        entry = subcheck.scan(self.root).entries[0]
        self.assertEqual(entry.status, subcheck.STATUS_PARTIAL)
        self.assertTrue(entry.ok)


class TestLoose(_Base):
    def test_differently_named_subtitle_in_subs_dir(self) -> None:
        self.video(3)
        (self.root / "Subs").mkdir()
        (self.root / "Subs" / "03.ass").write_text("x", encoding="utf-8")
        entry = subcheck.scan(self.root).entries[0]
        self.assertEqual(entry.status, subcheck.STATUS_LOOSE)
        self.assertEqual(entry.external_text, "疑似 1 个 · 未标注")
        self.assertTrue(entry.ok)  # 疑似也算「有线索」，不算彻底缺失

    def test_loose_ignored_when_episode_differs(self) -> None:
        self.video(3)
        (self.root / "Subs").mkdir()
        (self.root / "Subs" / "04.ass").write_text("x", encoding="utf-8")
        entry = subcheck.scan(self.root).entries[0]
        self.assertEqual(entry.status, subcheck.STATUS_NONE)

    def test_loose_not_used_when_already_matched(self) -> None:
        self.video(3)
        self.subtitle(3)
        (self.root / "Subs").mkdir()
        (self.root / "Subs" / "03.ass").write_text("x", encoding="utf-8")
        entry = subcheck.scan(self.root).entries[0]
        self.assertEqual(len(entry.external), 1)
        self.assertEqual(entry.loose, [])

    def test_loose_requires_same_title(self) -> None:
        self.video(3, show="Show Name")
        (self.root / "Subs").mkdir()
        (self.root / "Subs" / "[SUB][Other Show][03].ass").write_text("x", encoding="utf-8")
        entry = subcheck.scan(self.root).entries[0]
        self.assertEqual(entry.status, subcheck.STATUS_NONE)


class TestGrouping(_Base):
    def test_grouped_by_title_sorted_by_episode(self) -> None:
        for episode in (10, 2, 1):
            self.video(episode)
        for episode in (1, 2):
            self.video(episode, show="Another Show")

        report = subcheck.scan(self.root)
        self.assertEqual(len(report.groups), 2)
        first, second = report.groups
        self.assertEqual(first.title, "Another Show")
        self.assertEqual([e.episode_label for e in first.episodes], ["01", "02"])
        self.assertEqual(second.title, SHOW)
        self.assertEqual([e.episode_label for e in second.episodes], ["01", "02", "10"])
        self.assertEqual(report.total, 5)
        self.assertEqual(first.header_text(), "Another Show（2 集，2 集无字幕）")

    def test_recursive_off_ignores_subdirectories(self) -> None:
        self.video(1)
        self.video(2, directory=self.root / "season2")
        report = subcheck.scan(self.root, recursive=False)
        self.assertEqual(report.total, 1)
        report = subcheck.scan(self.root, recursive=True)
        self.assertEqual(report.total, 2)

    def test_hash_tag_episodes_share_one_group(self) -> None:
        # 异域-11番小队 一类发布：[组][作品名 2009][01][BDRIP][720P][X264-10bit_AAC][CRC32]
        # CRC 块不能被当成标题，否则 28 集会被拆成 28 个「1 集的作品」
        for ep, crc in ((1, "1BF88527"), (2, "62EB2A1A"), (3, "0A443004")):
            path = self.root / (
                f"[YYDM-11FANS][Suzumiya Haruhi no Yuuutsu 2009][{ep:02d}]"
                f"[BDRIP][720P][X264-10bit_AAC][{crc}].mp4"
            )
            path.write_bytes(b"fake container")
        report = subcheck.scan(self.root, video_exts=(".mp4",), check_embedded=False)
        self.assertEqual(len(report.groups), 1)
        group = report.groups[0]
        self.assertEqual(group.title, "Suzumiya Haruhi no Yuuutsu 2009")
        self.assertEqual([e.episode_label for e in group.episodes], ["01", "02", "03"])

    def test_missing_directory(self) -> None:
        report = subcheck.scan(self.root / "nope")
        self.assertTrue(report.missing_root)
        self.assertIn("目录不存在", report.summary())

    def test_empty_directory(self) -> None:
        report = subcheck.scan(self.root)
        self.assertEqual(report.total, 0)
        self.assertIn("没有找到视频", report.summary())

    def test_summary_counts(self) -> None:
        self.video(1, embedded=("chi",))
        self.video(2)
        self.subtitle(2)
        self.video(3)
        report = subcheck.scan(self.root)
        self.assertEqual(report.total, 3)
        self.assertEqual(report.with_subtitle, 2)
        self.assertEqual(report.embedded_count, 1)
        self.assertEqual(report.external_count, 1)
        self.assertEqual(len(report.without_subtitle), 1)
        self.assertIn("无字幕 1", report.summary())


class TestGroupHeadText(_Base):
    """树里那行作品标题：折叠后它就是唯一线索，文案得说清缺哪几集。"""

    def _group(self) -> subcheck.EpisodeGroup:
        for episode in (1, 2, 3):
            self.video(episode)
        self.subtitle(1)
        return subcheck.scan(self.root).groups[0]

    def test_all_present(self) -> None:
        self.video(1)
        self.subtitle(1)
        group = subcheck.scan(self.root).groups[0]
        self.assertEqual(
            subcheck.group_head_text(group), f"{SHOW} · 1 集 · 全部有字幕"
        )

    def test_lists_missing_episodes(self) -> None:
        group = self._group()
        self.assertEqual(subcheck.group_head_text(group), f"{SHOW} · 3 集 · 缺 02/03")

    def test_folder_is_prefixed_when_given(self) -> None:
        group = self._group()
        self.assertTrue(
            subcheck.group_head_text(group, folder="NCOP&NCED").startswith(
                f"{SHOW} · NCOP&NCED · 3 集"
            )
        )

    def test_uses_filtered_subset(self) -> None:
        # 按了「仅显示缺字幕」时，组头也该只报剩下那几集
        group = self._group()
        only_missing = subcheck.filter_episodes(group.episodes, subcheck.FILTER_MISSING)
        self.assertEqual(
            subcheck.group_head_text(group, only_missing), f"{SHOW} · 2 集 · 缺 02/03"
        )

    def test_duplicate_labels_fall_back_to_count(self) -> None:
        # 没有集号的特典，episode_label 会退化成同一个类型标签，这时不列集号
        group = SimpleNamespace(
            title=SHOW,
            episodes=[
                SimpleNamespace(ok=True, episode_label="01"),
                SimpleNamespace(ok=False, episode_label="预告/PV"),
                SimpleNamespace(ok=False, episode_label="预告/PV"),
                SimpleNamespace(ok=False, episode_label="预告/PV"),
            ],
        )
        self.assertEqual(
            subcheck.group_head_text(group), f"{SHOW} · 4 集 · 缺 3 集"
        )

    def test_too_many_missing_reports_count(self) -> None:
        for episode in range(1, 11):
            self.video(episode)
        group = subcheck.scan(self.root).groups[0]
        self.assertEqual(
            subcheck.group_head_text(group), f"{SHOW} · 10 集 · 缺 10 集"
        )


class TestFilterEpisodes(_Base):
    """两个筛选按钮背后的逻辑：只挑行，不改结论，也不重扫。"""

    def _entries(self) -> list[subcheck.EpisodeCheck]:
        self.video(1)
        self.subtitle(1)            # 仅外挂
        self.video(2, embedded=("chi",))  # 内嵌
        self.video(3)               # 无字幕
        return subcheck.scan(self.root).entries

    def test_all_keeps_everything(self) -> None:
        entries = self._entries()
        self.assertEqual(len(subcheck.filter_episodes(entries)), len(entries))
        # 认不出的筛选值按「全部」处理，界面两个按钮都不按时也走这条路
        self.assertEqual(len(subcheck.filter_episodes(entries, "whatever")), len(entries))

    def test_missing_keeps_only_without_subtitle(self) -> None:
        entries = self._entries()
        kept = subcheck.filter_episodes(entries, subcheck.FILTER_MISSING)
        self.assertEqual([entry.episode_label for entry in kept], ["03"])

    def test_has_keeps_only_with_subtitle(self) -> None:
        entries = self._entries()
        kept = subcheck.filter_episodes(entries, subcheck.FILTER_HAS)
        self.assertEqual([entry.episode_label for entry in kept], ["01", "02"])

    def test_returns_new_list(self) -> None:
        # 界面会就地对返回的列表排序，不能把报告里的原始顺序弄乱
        entries = self._entries()
        kept = subcheck.filter_episodes(entries)
        kept.reverse()
        self.assertEqual(
            [entry.episode_label for entry in entries], ["01", "02", "03"]
        )


class TestCsv(_Base):
    def test_write_csv_has_bom_and_rows(self) -> None:
        self.video(1, embedded=("chi",))
        self.video(2)
        self.subtitle(2, suffix=".scjp.ass")
        report = subcheck.scan(self.root)

        target = subcheck.write_csv(report, self.root / "out" / "report.csv")
        raw = target.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), "CSV 要带 BOM，否则 Excel 认成乱码")

        with target.open(encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.reader(handle))
        self.assertEqual(tuple(rows[0]), subcheck.CSV_HEADERS)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[1][0], SHOW)
        self.assertEqual(rows[1][5], subcheck.STATUS_EMBEDDED)
        self.assertEqual(rows[2][5], subcheck.STATUS_EXTERNAL)


class TestExternalSubParsing(unittest.TestCase):
    def test_language_tokens(self) -> None:
        sub = subcheck.external_sub(Path("x.scjp.ass"))
        self.assertEqual({code for code, _ in sub.languages}, {"zh", "ja"})
        self.assertEqual(sub.labels, ("简", "日"))
        self.assertEqual(sub.describe(), "简日·ASS")

    def test_forced_flag(self) -> None:
        sub = subcheck.external_sub(Path("x.sc.forced.ass"))
        self.assertEqual(sub.flags, ("forced",))
        self.assertIn("forced", sub.describe())


class TestSortHelpers(_Base):
    """界面按「结论」排序靠这两把尺子，顺序错了整张表就没意义了。"""

    def test_status_rank_puts_missing_first(self) -> None:
        order = [
            subcheck.STATUS_NONE,
            subcheck.STATUS_ERROR,
            subcheck.STATUS_LOOSE,
            subcheck.STATUS_PARTIAL,
            subcheck.STATUS_EXTERNAL,
            subcheck.STATUS_EMBEDDED,
            subcheck.STATUS_BOTH,
        ]
        ranks = [subcheck.status_rank(status) for status in order]
        self.assertEqual(ranks, sorted(ranks), "无字幕要排最前，内嵌+外挂排最后")
        self.assertEqual(len(set(ranks)), len(ranks))

    def test_status_rank_unknown_status_is_last(self) -> None:
        self.assertGreater(subcheck.status_rank("天知道"), subcheck.status_rank(subcheck.STATUS_BOTH))

    def test_episode_sort_key_orders_specials_after_main(self) -> None:
        self.video(2)
        self.video(10)
        report = subcheck.scan(self.root)
        keyed = sorted(report.entries, key=subcheck.episode_sort_key)
        self.assertEqual([entry.parsed.episode for entry in keyed], [2, 10])

    def test_sorting_by_status_groups_missing(self) -> None:
        self.video(1, embedded=("chi",))
        self.video(2)
        self.video(3)
        self.subtitle(3)
        report = subcheck.scan(self.root)
        # 界面就是这样排的：结论严重度 → 集号
        ordered = sorted(
            report.entries,
            key=lambda entry: (subcheck.status_rank(entry.status), subcheck.episode_sort_key(entry)),
        )
        self.assertEqual([entry.parsed.episode for entry in ordered], [2, 3, 1])
        self.assertEqual(ordered[0].status, subcheck.STATUS_NONE)


class TestEpisodeLabel(unittest.TestCase):
    """集号列：正片是「01」，特典要带类型前缀，否则 OVA02 和正片第 2 集分不清。"""

    def label(self, name: str) -> str:
        from minxi.core import media

        path = Path("D:/anime") / name
        return subcheck.EpisodeCheck(video=path, parsed=media.parse(path)).episode_label

    def test_normal(self) -> None:
        self.assertEqual(self.label("[G][Show][05][BD].mkv"), "05")
        self.assertEqual(self.label("Show S02E05.mkv"), "S02E05")

    def test_specials_carry_kind(self) -> None:
        self.assertEqual(self.label("[G][Show][OVA02][BD].mkv"), "OVA02")
        self.assertEqual(self.label("[G][Show][menu][03][BD].mkv"), "Menu03")
        self.assertEqual(self.label("[G][Show][NC][01][BD].mkv"), "NC01")
        self.assertEqual(self.label("[G][Show][CM Collection 02][BD].mkv"), "CM02")

    def test_kind_without_number(self) -> None:
        self.assertEqual(self.label("[G][Show][OVA][Another World][BD].mkv"), "OVA")
        self.assertEqual(self.label("[G] 劇場版 Show [BDRip].mkv"), "剧场版")


if __name__ == "__main__":
    unittest.main()
