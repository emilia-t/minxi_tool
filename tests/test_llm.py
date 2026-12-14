"""大模型接入层：解析返回值、越界下标丢弃、缓存。用假响应，不联网。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from minxi.core import llm


def fake_response(content: str) -> dict:
    return {"choices": [{"message": {"content": content}}]}


class TestLlmMapping(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.config = llm.LlmConfig(api_key="test", model="deepseek-chat")
        self.cache_patch = mock.patch.object(
            llm, "_cache_dir", return_value=Path(self._tmp.name)
        )
        self.cache_patch.start()

    def tearDown(self) -> None:
        self.cache_patch.stop()
        self._tmp.cleanup()

    def test_valid_mapping_converted_to_zero_based(self) -> None:
        with mock.patch.object(
            llm, "_post", return_value=fake_response('{"pairs":[{"sub":1,"video":2}]}')
        ):
            pairs, unmatched, cached = llm.request_mapping(
                self.config, ["a.ass", "b.ass"], ["v1.mkv", "v2.mkv"], use_cache=False
            )
        self.assertEqual(pairs, {0: 1})
        self.assertEqual(unmatched, {1})
        self.assertFalse(cached)

    def test_out_of_range_indices_dropped(self) -> None:
        with mock.patch.object(
            llm, "_post", return_value=fake_response('{"pairs":[{"sub":9,"video":1}]}')
        ):
            pairs, unmatched, _ = llm.request_mapping(
                self.config, ["a.ass"], ["v1.mkv"], use_cache=False
            )
        self.assertEqual(pairs, {})
        self.assertEqual(unmatched, {0})

    def test_same_video_accepts_multiple_subtitles(self) -> None:
        """一集常同时有 .sc/.tc 两份字幕，模型都给同一视频时必须全部保留。"""
        payload = '{"pairs":[{"sub":1,"video":1},{"sub":2,"video":1}]}'
        with mock.patch.object(llm, "_post", return_value=fake_response(payload)):
            pairs, unmatched, _ = llm.request_mapping(
                self.config, ["01.sc.ass", "01.tc.ass"], ["第01話.mkv"], use_cache=False
            )
        self.assertEqual(pairs, {0: 0, 1: 0})
        self.assertEqual(unmatched, set())

    def test_duplicate_sub_subtitle_keeps_first(self) -> None:
        payload = '{"pairs":[{"sub":1,"video":1},{"sub":1,"video":2}]}'
        with mock.patch.object(llm, "_post", return_value=fake_response(payload)):
            pairs, _, _ = llm.request_mapping(
                self.config, ["a.ass"], ["v1.mkv", "v2.mkv"], use_cache=False
            )
        self.assertEqual(pairs, {0: 0})

    def test_one_video_cannot_take_unbounded_subtitles(self) -> None:
        """模型乱配时不要把几十条全压到一个视频上。"""
        items = ",".join(f'{{"sub":{i},"video":1}}' for i in range(1, 8))
        with mock.patch.object(llm, "_post", return_value=fake_response(f'{{"pairs":[{items}]}}')):
            pairs, _, _ = llm.request_mapping(
                self.config, [f"s{i}.ass" for i in range(7)], ["v1.mkv"], use_cache=False
            )
        self.assertEqual(len(pairs), 4)

    def test_code_fence_is_tolerated(self) -> None:
        payload = '```json\n{"pairs":[{"sub":1,"video":1}]}\n```'
        with mock.patch.object(llm, "_post", return_value=fake_response(payload)):
            pairs, _, _ = llm.request_mapping(
                self.config, ["a.ass"], ["v1.mkv"], use_cache=False
            )
        self.assertEqual(pairs, {0: 0})

    def test_bad_json_raises(self) -> None:
        with mock.patch.object(llm, "_post", return_value=fake_response("不是 JSON")):
            with self.assertRaises(llm.LlmError):
                llm.request_mapping(self.config, ["a.ass"], ["v1.mkv"], use_cache=False)

    def test_cache_hit_skips_second_call(self) -> None:
        with mock.patch.object(
            llm, "_post", return_value=fake_response('{"pairs":[{"sub":1,"video":1}]}')
        ) as post:
            llm.request_mapping(self.config, ["a.ass"], ["v1.mkv"])
            pairs, _, cached = llm.request_mapping(self.config, ["a.ass"], ["v1.mkv"])
        self.assertEqual(post.call_count, 1)
        self.assertTrue(cached)
        self.assertEqual(pairs, {0: 0})

    def test_cache_file_is_json(self) -> None:
        with mock.patch.object(
            llm, "_post", return_value=fake_response('{"pairs":[{"sub":1,"video":1}]}')
        ):
            llm.request_mapping(self.config, ["a.ass"], ["v1.mkv"])
        files = list(Path(self._tmp.name).glob("*.json"))
        self.assertEqual(len(files), 1)
        data = json.loads(files[0].read_text(encoding="utf-8"))
        self.assertEqual(data["pairs"], {"0": 0})


class TestRequestJson(unittest.TestCase):
    """通用 JSON 对话：代码块容错 + 同一请求第二次走缓存。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.config = llm.LlmConfig(api_key="test", model="deepseek-chat")
        self.cache_patch = mock.patch.object(
            llm, "_cache_dir", return_value=Path(self._tmp.name)
        )
        self.cache_patch.start()

    def tearDown(self) -> None:
        self.cache_patch.stop()
        self._tmp.cleanup()

    def test_code_fence_tolerated_and_second_call_cached(self) -> None:
        calls: list[dict] = []

        def fake_post(_cfg, payload):
            calls.append(payload)
            return fake_response('```json\n{"renames":[{"index":1,"name":"a.ass"}]}\n```')

        with mock.patch.object(llm, "_post", side_effect=fake_post):
            data, cached = llm.request_json(self.config, "sys", "user", namespace="t")
            again, cached_again = llm.request_json(self.config, "sys", "user", namespace="t")

        self.assertFalse(cached)
        self.assertTrue(cached_again)
        self.assertEqual(len(calls), 1)
        self.assertEqual(data, again)
        self.assertEqual(data["renames"][0]["name"], "a.ass")

    def test_namespace_file_name(self) -> None:
        with mock.patch.object(llm, "_post", return_value=fake_response("{}")):
            llm.request_json(self.config, "sys", "user", namespace="ainame")
        files = list(Path(self._tmp.name).glob("ainame-*.json"))
        self.assertEqual(len(files), 1)


class TestKeyResolution(unittest.TestCase):
    def test_env_overrides_config(self) -> None:
        with mock.patch.dict("os.environ", {"MINXI_LLM_API_KEY": "from-env"}):
            self.assertEqual(llm.resolve_key("from-file"), "from-env")

    def test_falls_back_to_config(self) -> None:
        with mock.patch.dict("os.environ", {}, clear=True):
            self.assertEqual(llm.resolve_key("from-file"), "from-file")


if __name__ == "__main__":
    unittest.main()
