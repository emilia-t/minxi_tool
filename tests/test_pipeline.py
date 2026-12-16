"""配对流水线：扫描、规则配对、模型仲裁三条路径。全部离线。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from minxi.core import llm, pipeline

VIDEO = "[Snow-Raws] ソードアート・オンライン 第一季 第{:02d}話(BD 1920x1080 HEVC-YUV420P10 FLACx2).mkv"
SUB = "[DBD-Raws][Sword Art Online][Mini Anime][{:02d}][1080P][BDRip][HEVC-10bit][FLAC].tc.ass"


class PipelineCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.subs = root / "subs"
        self.videos = root / "video"
        self.subs.mkdir()
        self.videos.mkdir()
        for episode in range(1, 5):
            (self.subs / SUB.format(episode)).write_text("x", encoding="utf-8")
            (self.videos / VIDEO.format(episode)).write_text("x", encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def scan(self) -> pipeline.MatchRun:
        return pipeline.scan_inputs(
            self.subs,
            self.videos,
            sub_exts=pipeline.DEFAULT_SUB_EXTS,
            video_exts=pipeline.DEFAULT_VIDEO_EXTS,
        )


class TestScan(PipelineCase):
    def test_several_subtitle_formats_are_taken_and_others_ignored(self) -> None:
        (self.subs / "readme.txt").write_text("x", encoding="utf-8")
        (self.subs / "cover.jpg").write_text("x", encoding="utf-8")
        (self.subs / "extra.srt").write_text("x", encoding="utf-8")
        (self.subs / "extra.ssa").write_text("x", encoding="utf-8")
        (self.subs / "extra.vtt").write_text("x", encoding="utf-8")
        (self.subs / "extra.sub").write_text("x", encoding="utf-8")
        (self.subs / "extra.smi").write_text("x", encoding="utf-8")
        (self.videos / "cover.jpg").write_text("x", encoding="utf-8")

        run = self.scan()
        self.assertEqual(len(run.subs), 9)
        self.assertEqual(len(run.videos), 4)
        suffixes = {p.suffix for p in run.subs}
        self.assertTrue({".ass", ".srt", ".ssa", ".vtt", ".sub", ".smi"} <= suffixes)
        self.assertTrue(all(p.suffix == ".mkv" for p in run.videos))

    def test_missing_dir_reported_not_raised(self) -> None:
        run = pipeline.scan_inputs(self.subs / "nope", self.videos)
        self.assertTrue(run.sub_missing)
        self.assertEqual(run.subs, [])

    def test_subdir_recursion_is_opt_in_for_both_sides(self) -> None:
        nested_subs = self.subs / "迷你动画"
        nested_subs.mkdir()
        (nested_subs / "nested.ass").write_text("x", encoding="utf-8")
        nested_videos = self.videos / "第一季"
        nested_videos.mkdir()
        (nested_videos / "extra.mkv").write_text("x", encoding="utf-8")

        flat = pipeline.scan_inputs(
            self.subs, self.videos,
            sub_exts=pipeline.DEFAULT_SUB_EXTS, video_exts=pipeline.DEFAULT_VIDEO_EXTS,
        )
        deep = pipeline.scan_inputs(
            self.subs, self.videos, recursive=True,
            sub_exts=pipeline.DEFAULT_SUB_EXTS, video_exts=pipeline.DEFAULT_VIDEO_EXTS,
        )
        self.assertEqual(len(flat.subs), 4)
        self.assertEqual(len(flat.videos), 4)
        self.assertEqual(len(deep.subs), 5)
        self.assertEqual(len(deep.videos), 5)

    def test_subdir_evidence_accepts_multiple_extensions(self) -> None:
        nested = self.subs / "第二季"
        nested.mkdir()
        (nested / "nested.srt").write_text("x", encoding="utf-8")
        evidence = pipeline.subdir_evidence(self.subs, pipeline.DEFAULT_SUB_EXTS)
        self.assertIn("第二季", evidence)
        self.assertIn(".srt", evidence)
        self.assertEqual(pipeline.subdir_evidence(self.subs, ".ass"), "")


class TestPairRules(PipelineCase):
    def test_rules_pair_all_and_are_idempotent(self) -> None:
        run = pipeline.pair(self.scan(), policy="auto")
        self.assertEqual(run.paired, 4)
        self.assertEqual(run.pending, 0)
        self.assertEqual(run.llm_status, "未请求")
        self.assertTrue(all(not pair.by_llm for pair in run.result.pairs))

        targets = sorted(pair.target.name for pair in run.result.pairs)
        again = pipeline.pair(run, policy="auto")
        self.assertEqual(sorted(p.target.name for p in again.result.pairs), targets)
        self.assertEqual(len(again.result.pairs), 4)

    def test_no_llm_call_when_rules_cover_everything(self) -> None:
        cfg = llm.LlmConfig(api_key="test")
        with mock.patch.object(llm, "request_mapping") as called:
            run = pipeline.pair(self.scan(), llm_cfg=cfg)
        called.assert_not_called()
        self.assertEqual(run.llm_status, "无需调用")

    def test_non_ass_formats_pair_and_keep_their_own_extension(self) -> None:
        for episode in (1, 2):
            (self.subs / SUB.format(episode)).unlink()
        (self.subs / SUB.format(1).replace(".tc.ass", ".tc.srt")).write_text("x", encoding="utf-8")
        (self.subs / SUB.format(2).replace(".tc.ass", ".sc.vtt")).write_text("x", encoding="utf-8")

        run = pipeline.pair(self.scan(), policy="auto")
        self.assertEqual(run.paired, 4)
        self.assertEqual(run.pending, 0)
        targets = {p.sub.path.suffix: p.target.name for p in run.result.pairs if p.sub.path.suffix != ".ass"}
        self.assertTrue(targets[".srt"].endswith(".tc.srt"), targets)
        self.assertTrue(targets[".vtt"].endswith(".sc.vtt"), targets)

    def test_mixed_formats_for_same_episode_do_not_conflict(self) -> None:
        base = self.subs / SUB.format(1).replace(".tc.ass", "")
        (self.subs / (base.name + ".ass")).write_text("x", encoding="utf-8")
        (self.subs / (base.name + ".srt")).write_text("x", encoding="utf-8")
        (self.subs / (base.name + ".vtt")).write_text("x", encoding="utf-8")
        run = pipeline.pair(self.scan(), policy="auto")
        self.assertEqual(run.pending, 0)
        self.assertEqual(run.result.conflicts, [])
        self.assertEqual(sum(1 for p in run.result.pairs if p.sub.path.stem == base.name), 3)


class TestPairWithLlm(PipelineCase):
    def _with_pending(self) -> pipeline.MatchRun:
        (self.subs / "特典 无编号.ass").write_text("x", encoding="utf-8")
        (self.videos / VIDEO.format(5)).write_text("x", encoding="utf-8")
        return pipeline.pair(self.scan(), policy="auto")

    def test_model_fills_pending_and_is_marked(self) -> None:
        run = self._with_pending()
        self.assertEqual(run.pending, 1)

        with mock.patch.object(
            llm, "request_mapping", return_value=({0: 0}, set(), False)
        ) as called:
            run = pipeline.pair(run, llm_cfg=llm.LlmConfig(api_key="test"), use_cache=False)

        called.assert_called_once()
        self.assertEqual(run.llm_status, "在线")
        self.assertEqual(run.llm_added, 1)
        self.assertEqual(run.pending, 0)
        self.assertTrue(any(pair.by_llm for pair in run.result.pairs))

    def test_cached_call_is_labelled(self) -> None:
        run = self._with_pending()
        with mock.patch.object(
            llm, "request_mapping", return_value=({0: 0}, set(), True)
        ):
            run = pipeline.pair(run, llm_cfg=llm.LlmConfig(api_key="test"))
        self.assertEqual(run.llm_status, "缓存")

    def test_llm_error_keeps_rule_result(self) -> None:
        run = self._with_pending()
        with mock.patch.object(
            llm, "request_mapping", side_effect=llm.LlmError("APIConnectionError: timeout")
        ):
            run = pipeline.pair(run, llm_cfg=llm.LlmConfig(api_key="test"))
        self.assertEqual(run.llm_status, "失败")
        self.assertIn("timeout", run.llm_detail)
        self.assertEqual(run.paired, 4)
        self.assertEqual(run.pending, 1)

    def test_missing_key_does_not_call_model(self) -> None:
        run = self._with_pending()
        with mock.patch.object(llm, "request_mapping") as called:
            run = pipeline.pair(run, llm_cfg=llm.LlmConfig(api_key=""))
        called.assert_not_called()
        self.assertEqual(run.llm_status, "未配置")

    def test_no_unused_video_means_no_candidate(self) -> None:
        (self.subs / "特典 无编号.ass").write_text("x", encoding="utf-8")
        run = pipeline.pair(self.scan(), policy="auto")
        with mock.patch.object(llm, "request_mapping") as called:
            run = pipeline.pair(run, llm_cfg=llm.LlmConfig(api_key="test"))
        called.assert_not_called()
        self.assertEqual(run.llm_status, "无候选")


class TestProbe(unittest.TestCase):
    def test_probe_requires_key(self) -> None:
        with self.assertRaises(llm.LlmError):
            llm.test_connection(llm.LlmConfig(api_key=""))

    def test_probe_reports_model(self) -> None:
        cfg = llm.LlmConfig(api_key="test", model="deepseek-chat")
        with mock.patch.object(
            llm, "_post",
            return_value={"model": "deepseek-chat", "choices": [{"message": {"content": ""}}]},
        ):
            detail = llm.test_connection(cfg)
        self.assertIn("连接正常", detail)
        self.assertIn("deepseek-chat", detail)

    def test_probe_surfaces_http_error(self) -> None:
        cfg = llm.LlmConfig(api_key="bad")
        with mock.patch.object(llm, "_post", side_effect=llm.LlmError("API Key 无效或已过期")):
            with self.assertRaises(llm.LlmError):
                llm.test_connection(cfg)


if __name__ == "__main__":
    unittest.main()
