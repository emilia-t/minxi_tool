"""AI 字幕配对测试：两轮模型判断 + 本地安全否决，不联网。

用假响应替代 ``llm._post``：系统提示里带「复核员」的是第二轮挑刺复核，
其余是第一轮配对。重点验证「宁可漏配也不写错」：非 high、复核拒绝、
漏答、自相矛盾、集号冲突都不会产生配对。
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from minxi.core import llm, subai


def fake_response(content: str) -> dict:
    return {"choices": [{"message": {"content": content}}]}


class FakeLlm:
    """按调用轮次返回预定 JSON，并记下完整提示词。"""

    def __init__(self, pair_data: dict, verify_data: dict | None = None) -> None:
        self.pair_data = pair_data
        self.verify_data = verify_data
        self.calls: list[tuple[str, str]] = []

    def __call__(self, _cfg, payload):
        system = payload["messages"][0]["content"]
        user = payload["messages"][1]["content"]
        self.calls.append((system, user))
        if "复核员" in system:
            data = self.verify_data if self.verify_data is not None else {"results": []}
        else:
            data = self.pair_data
        return fake_response(json.dumps(data, ensure_ascii=False))

    @property
    def pair_calls(self) -> int:
        return sum(1 for system, _user in self.calls if "复核员" not in system)

    @property
    def verify_calls(self) -> int:
        return sum(1 for system, _user in self.calls if "复核员" in system)


class TestSubAiMatch(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.cache = self.root / "cache"
        self.cache.mkdir()
        self.cfg = llm.LlmConfig(api_key="test-key", model="deepseek-chat")
        self.cache_patch = mock.patch.object(llm, "_cache_dir", return_value=self.cache)
        self.cache_patch.start()

    def tearDown(self) -> None:
        self.cache_patch.stop()
        self._tmp.cleanup()

    def make(self, *names: str) -> list[Path]:
        paths = []
        for name in names:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x", encoding="utf-8")
            paths.append(path)
        return paths

    def run_match(
        self,
        fake: FakeLlm,
        subs: list[Path],
        videos: list[Path],
        **kwargs,
    ):
        with mock.patch.object(llm, "_post", side_effect=fake):
            return subai.match_subtitles(subs, videos, self.cfg, **kwargs)

    def test_high_confidence_pair_needs_review_and_is_kept(self) -> None:
        subs = self.make("字幕包/第一季/01.ass")
        videos = self.make("[Group] Show - 01 [1080p].mkv")
        fake = FakeLlm(
            {"pairs": [{"sub": 1, "video": 1, "confidence": "high", "reason": "同作品第1集"}]},
            {"results": [{"id": 1, "verdict": "keep", "reason": "一致"}]},
        )
        result, cached = self.run_match(
            fake,
            subs,
            videos,
            work_title="某作品",
            pack_title="某作品 全集字幕包",
            sub_base=self.root,
        )
        self.assertEqual(len(result.pairs), 1)
        self.assertTrue(result.pairs[0].by_llm)
        self.assertIn("同作品第1集", result.pairs[0].reason)
        self.assertEqual(result.unmatched, [])
        self.assertFalse(cached)
        self.assertEqual(fake.pair_calls, 1)
        self.assertEqual(fake.verify_calls, 1)
        # 提示词里要带上相对路径、作品名、包标题，方便模型判断作品身份
        pair_user = next(user for system, user in fake.calls if "复核员" not in system)
        self.assertIn("第一季/01.ass", pair_user)
        self.assertIn("本次目标作品：某作品", pair_user)
        self.assertIn("某作品 全集字幕包", pair_user)

    def test_multi_season_video_names_keep_relative_folders_in_prompt(self) -> None:
        # 合集目录：正传与续作分目录存放，提示词必须带上目录名，模型才能分辨季数
        subs = self.make(
            "Steins;Gate 2011 EP01.sc.ass",
            "Steins;Gate 2011 EP02.sc.ass",
        )
        videos = self.make(
            "Steins;Gate S1/[Seed-Raws] Steins;Gate S1 [01][BD].mp4",
            "Steins;Gate S1/[Seed-Raws] Steins;Gate S1 [02][BD].mp4",
            "Steins;Gate 0/[Seed-Raws] Steins;Gate 0 [01][BD].mp4",
            "Steins;Gate 0/[Seed-Raws] Steins;Gate 0 [02][BD].mp4",
        )
        fake = FakeLlm(
            {
                "pairs": [
                    {"sub": 1, "video": 1, "confidence": "high", "reason": "正传第1集"},
                    {"sub": 2, "video": 2, "confidence": "high", "reason": "正传第2集"},
                ],
                "unmatched": [],
            },
            {
                "results": [
                    {"id": 1, "verdict": "keep", "reason": "正传 S1 第1集"},
                    {"id": 2, "verdict": "keep", "reason": "正传 S1 第2集"},
                ]
            },
        )
        result, _cached = self.run_match(
            fake, subs, videos, work_title="命运石之门", pack_title="命运石之门 第一季"
        )
        self.assertEqual([pair.video.path for pair in result.pairs], videos[:2])
        self.assertEqual(result.unmatched, [])
        pair_system, pair_user = fake.calls[0]
        # 目录前缀出现在视频列表里；同目录的普通作品仍只显示文件名
        self.assertIn("Steins;Gate S1/[Seed-Raws] Steins;Gate S1 [01][BD].mp4", pair_user)
        self.assertIn("Steins;Gate 0/[Seed-Raws] Steins;Gate 0 [01][BD].mp4", pair_user)
        self.assertNotIn("Steins;Gate S1/Steins;Gate S1/", pair_user)
        self.assertIn("同一系列的多部作品", pair_system)
        verify_system = next(system for system, _user in fake.calls if "复核员" in system)
        self.assertIn("同一季 / 同一部", verify_system)

    def test_single_folder_video_names_stay_plain_names(self) -> None:
        subs = self.make("01.ass")
        videos = self.make("show/[Group] Show - 01.mkv", "show/[Group] Show - 02.mkv")
        fake = FakeLlm(
            {"pairs": [{"sub": 1, "video": 1, "confidence": "high", "reason": "第1集"}]},
            {"results": [{"id": 1, "verdict": "keep", "reason": "一致"}]},
        )
        result, _cached = self.run_match(fake, subs, videos)
        self.assertEqual(len(result.pairs), 1)
        _system, pair_user = fake.calls[0]
        self.assertIn("1. [Group] Show - 01.mkv", pair_user)
        self.assertNotIn("show/[Group] Show - 01.mkv", pair_user)

    def test_medium_confidence_is_rejected_without_verify_call(self) -> None:
        subs = self.make("01.ass")
        videos = self.make("[Group] Show - 01.mkv")
        fake = FakeLlm(
            {"pairs": [{"sub": 1, "video": 1, "confidence": "medium", "reason": "可能是"}]}
        )
        result, _ = self.run_match(fake, subs, videos)
        self.assertEqual(result.pairs, [])
        self.assertIn("置信度不足", result.unmatched[0][1])
        self.assertEqual(fake.verify_calls, 0)

    def test_missing_confidence_is_rejected(self) -> None:
        subs = self.make("01.ass")
        videos = self.make("[Group] Show - 01.mkv")
        fake = FakeLlm({"pairs": [{"sub": 1, "video": 1, "reason": "没写置信度"}]})
        result, _ = self.run_match(fake, subs, videos)
        self.assertEqual(result.pairs, [])
        self.assertIn("未标注", result.unmatched[0][1])

    def test_verifier_reject_is_skipped(self) -> None:
        subs = self.make("Steins;Gate 2011 EP01.ass")
        videos = self.make("[Seed-Raws] Steins;Gate 0 [01][BD].mp4")
        fake = FakeLlm(
            {
                "pairs": [
                    {"sub": 1, "video": 1, "confidence": "high", "reason": "都是第1集"}
                ]
            },
            {
                "results": [
                    {"id": 1, "verdict": "reject", "reason": "Steins;Gate 0 不是 Steins;Gate"}
                ]
            },
        )
        result, _ = self.run_match(fake, subs, videos, work_title="命运石之门")
        self.assertEqual(result.pairs, [])
        self.assertIn("复核未通过", result.unmatched[0][1])
        self.assertIn("Steins;Gate 0 不是 Steins;Gate", result.unmatched[0][1])

    def test_missing_verdict_fails_closed(self) -> None:
        subs = self.make("01.ass")
        videos = self.make("[Group] Show - 01.mkv")
        fake = FakeLlm(
            {"pairs": [{"sub": 1, "video": 1, "confidence": "high", "reason": "同集"}]},
            {"results": []},
        )
        result, _ = self.run_match(fake, subs, videos)
        self.assertEqual(result.pairs, [])
        self.assertIn("未给出明确结论", result.unmatched[0][1])

    def test_conflicting_answers_for_same_sub_are_rejected(self) -> None:
        subs = self.make("01.ass")
        videos = self.make("[Group] Show - 01.mkv", "[Group] Show - 02.mkv")
        fake = FakeLlm(
            {
                "pairs": [
                    {"sub": 1, "video": 1, "confidence": "high", "reason": "a"},
                    {"sub": 1, "video": 2, "confidence": "high", "reason": "b"},
                ]
            }
        )
        result, _ = self.run_match(fake, subs, videos)
        self.assertEqual(result.pairs, [])
        self.assertIn("多个候选视频", result.unmatched[0][1])
        self.assertEqual(fake.verify_calls, 0)

    def test_out_of_range_indices_dropped(self) -> None:
        subs = self.make("01.ass")
        videos = self.make("[Group] Show - 01.mkv")
        fake = FakeLlm(
            {"pairs": [{"sub": 9, "video": 1, "confidence": "high", "reason": "越界"}]},
            {"results": [{"id": 1, "verdict": "keep"}]},
        )
        result, _ = self.run_match(fake, subs, videos)
        self.assertEqual(result.pairs, [])
        self.assertIn("宁缺毋滥", result.unmatched[0][1])

    def test_episode_mismatch_is_vetoed(self) -> None:
        subs = self.make("[Group][Show][01][简].ass")
        videos = self.make("[Group] Show - 02 [1080p].mkv")
        fake = FakeLlm(
            {"pairs": [{"sub": 1, "video": 1, "confidence": "high", "reason": "模型看错"}]},
            {"results": [{"id": 1, "verdict": "keep", "reason": "放行"}]},
        )
        result, _ = self.run_match(fake, subs, videos)
        self.assertEqual(result.pairs, [])
        self.assertIn("集号不一致", result.unmatched[0][1])
        self.assertIn("第 01 集", result.unmatched[0][1])
        self.assertIn("第 02 集", result.unmatched[0][1])

    def test_kind_mismatch_ncop_is_vetoed(self) -> None:
        subs = self.make("[Group][Show][NCOP01].ass")
        videos = self.make("[Group] Show - 01 [1080p].mkv")
        fake = FakeLlm(
            {"pairs": [{"sub": 1, "video": 1, "confidence": "high", "reason": "都是01"}]},
            {"results": [{"id": 1, "verdict": "keep", "reason": "放行"}]},
        )
        result, _ = self.run_match(fake, subs, videos)
        self.assertEqual(result.pairs, [])
        self.assertIn("类型不一致", result.unmatched[0][1])

    def test_same_video_with_two_different_episodes_drops_all(self) -> None:
        subs = self.make("[Group] Show [01].ass", "[Group] Show [02].ass")
        videos = self.make("[Group] Show.mkv")  # 视频没有可解析集号
        fake = FakeLlm(
            {
                "pairs": [
                    {"sub": 1, "video": 1, "confidence": "high", "reason": "第一集"},
                    {"sub": 2, "video": 1, "confidence": "high", "reason": "第二集"},
                ]
            },
            {
                "results": [
                    {"id": 1, "verdict": "keep"},
                    {"id": 2, "verdict": "keep"},
                ]
            },
        )
        result, _ = self.run_match(fake, subs, videos)
        self.assertEqual(result.pairs, [])
        reasons = [reason for _path, reason in result.unmatched]
        self.assertEqual(len(reasons), 2)
        self.assertTrue(all("多个不同集号" in reason for reason in reasons))

    def test_multiple_languages_same_video_allowed(self) -> None:
        subs = self.make("[Group] Show - 01 [简].ass", "[Group] Show - 01 [繁].ass")
        videos = self.make("[Group] Show - 01 [1080p].mkv")
        fake = FakeLlm(
            {
                "pairs": [
                    {"sub": 1, "video": 1, "confidence": "high", "reason": "第1集简中"},
                    {"sub": 2, "video": 1, "confidence": "high", "reason": "第1集繁中"},
                ]
            },
            {
                "results": [
                    {"id": 1, "verdict": "keep"},
                    {"id": 2, "verdict": "keep"},
                ]
            },
        )
        result, _ = self.run_match(fake, subs, videos)
        self.assertEqual(len(result.pairs), 2)
        self.assertEqual({str(pair.video.path) for pair in result.pairs}, {str(videos[0])})
        self.assertEqual(result.unused_videos, [])

    def test_too_many_subtitles_on_one_video_are_dropped(self) -> None:
        subs = self.make(*[f"[Group] Show - 01 [{i}].ass" for i in range(subai.MAX_PER_VIDEO + 1)])
        videos = self.make("[Group] Show - 01 [1080p].mkv")
        fake = FakeLlm(
            {
                "pairs": [
                    {"sub": i + 1, "video": 1, "confidence": "high", "reason": "同集"}
                    for i in range(len(subs))
                ]
            },
            {
                "results": [
                    {"id": i + 1, "verdict": "keep"} for i in range(len(subs))
                ]
            },
        )
        result, _ = self.run_match(fake, subs, videos)
        self.assertEqual(result.pairs, [])
        self.assertTrue(all("候选字幕过多" in reason for _path, reason in result.unmatched))

    def test_backward_sequence_mapping_is_rejected(self) -> None:
        # 22 文件压缩包把 8 集八月压成 2 个文件：13 号标 TV 19，后面 14 号不能
        # 再按开头序号配到视频 14（会倒退），这类顺延推断要整段否决。
        subs = self.make(
            "12_某故事【前篇】TV 12.ass",
            "13_某故事【後篇】TV 19.ass",
            "14_某故事 II.ass",
            "15_某故事 III.ass",
        )
        videos = self.make(
            "[Group] Show [12].mkv",
            "[Group] Show [13].mkv",
            "[Group] Show [14].mkv",
            "[Group] Show [15].mkv",
            "[Group] Show [19].mkv",
        )
        fake = FakeLlm(
            {
                "pairs": [
                    {"sub": 1, "video": 1, "confidence": "high", "reason": "TV 12"},
                    {"sub": 2, "video": 5, "confidence": "high", "reason": "标了 TV 19"},
                    {"sub": 3, "video": 3, "confidence": "high", "reason": "按序号 14"},
                    {"sub": 4, "video": 4, "confidence": "high", "reason": "按序号 15"},
                ]
            },
            {
                "results": [
                    {"id": 1, "verdict": "keep"},
                    {"id": 2, "verdict": "keep"},
                    {"id": 3, "verdict": "keep"},
                    {"id": 4, "verdict": "keep"},
                ]
            },
        )
        result, _ = self.run_match(fake, subs, videos)
        self.assertEqual(
            {pair.sub.path.name for pair in result.pairs},
            {"12_某故事【前篇】TV 12.ass", "13_某故事【後篇】TV 19.ass"},
        )
        rejected = {path.name: reason for path, reason in result.unmatched}
        self.assertIn("顺序不一致", rejected["14_某故事 II.ass"])
        self.assertIn("顺序不一致", rejected["15_某故事 III.ass"])

    def test_model_unmatched_reason_preserved(self) -> None:
        subs = self.make("Nyoron Churuya san - 01.ass")
        videos = self.make("[YYDM] Suzumiya Haruhi no Yuuutsu 2009 [01].mp4")
        fake = FakeLlm(
            {
                "pairs": [],
                "unmatched": [{"sub": 1, "reason": "不同作品：Nyoron Churya san 不是凉宫正传"}],
            }
        )
        result, _ = self.run_match(fake, subs, videos)
        self.assertEqual(result.pairs, [])
        self.assertIn("不同作品", result.unmatched[0][1])
        self.assertEqual(fake.verify_calls, 0)

    def test_second_call_uses_cache(self) -> None:
        subs = self.make("[Group] Show - 01 [简].ass")
        videos = self.make("[Group] Show - 01 [1080p].mkv")
        fake = FakeLlm(
            {"pairs": [{"sub": 1, "video": 1, "confidence": "high", "reason": "第1集"}]},
            {"results": [{"id": 1, "verdict": "keep"}]},
        )
        first, cached_first = self.run_match(fake, subs, videos)
        second, cached_second = self.run_match(fake, subs, videos)
        self.assertFalse(cached_first)
        self.assertTrue(cached_second)
        self.assertEqual(len(first.pairs), 1)
        self.assertEqual(len(second.pairs), 1)
        self.assertEqual(fake.pair_calls, 1)
        self.assertEqual(fake.verify_calls, 1)

    def test_unconfigured_raises(self) -> None:
        subs = self.make("01.ass")
        videos = self.make("[Group] Show - 01.mkv")
        cfg = llm.LlmConfig(api_key="", model="deepseek-chat")
        with self.assertRaises(llm.LlmError) as ctx:
            subai.match_subtitles(subs, videos, cfg)
        self.assertIn("尚未配置 AI 服务", str(ctx.exception))

    def test_hard_llm_error_propagates(self) -> None:
        subs = self.make("01.ass")
        videos = self.make("[Group] Show - 01.mkv")
        with mock.patch.object(llm, "_post", side_effect=llm.LlmError("网络不可达")):
            with self.assertRaises(llm.LlmError):
                subai.match_subtitles(subs, videos, self.cfg)

    def test_verify_format_error_raises_not_silently_kept(self) -> None:
        subs = self.make("01.ass")
        videos = self.make("[Group] Show - 01.mkv")
        fake = FakeLlm(
            {"pairs": [{"sub": 1, "video": 1, "confidence": "high", "reason": "第1集"}]},
            {"oops": "not a results list"},
        )
        with self.assertRaises(llm.LlmError) as ctx:
            self.run_match(fake, subs, videos)
        self.assertIn("复核返回缺少 results", str(ctx.exception))

    def test_no_videos_marks_all_unmatched(self) -> None:
        subs = self.make("01.ass")
        result, cached = subai.match_subtitles(subs, [], self.cfg)
        self.assertEqual(result.pairs, [])
        self.assertFalse(cached)
        self.assertIn("没有可供配对", result.unmatched[0][1])


if __name__ == "__main__":
    unittest.main()
