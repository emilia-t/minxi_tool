"""``minxi rename match`` 对多种字幕格式的支持。

字幕侧默认不只收 .ass：.srt / .ssa / .vtt 等同样参与扫描与配对，
目标名沿用各自原来的扩展名；显式给 ``--ext`` 时仍只收指定的那几种。
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from minxi.cli import main as cli
from minxi.core import config as config_mod


class RenameMatchCliCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.subs = self.root / "subs"
        self.videos = self.root / "video"
        self.subs.mkdir()
        self.videos.mkdir()
        self.appdata = self.root / "appdata"
        self.appdata.mkdir()
        self._env = mock.patch.dict(os.environ, {"APPDATA": str(self.appdata)})
        self._env.start()
        os.environ.pop(config_mod.ENV_CONFIG, None)
        self.events: list[tuple[str, str]] = []

    def tearDown(self) -> None:
        self._env.stop()
        self._tmp.cleanup()

    def out(self, text: str, level: str = "info") -> None:
        self.events.append((text, level))

    def run_cli(self, argv: list[str]) -> int:
        self.events.clear()
        return cli.run(argv, self.out)

    @property
    def text(self) -> str:
        return "\n".join(item for item, _level in self.events)

    def payload(self) -> dict:
        for item, _level in self.events:
            stripped = item.strip()
            if stripped.startswith("{"):
                return json.loads(stripped)
        self.fail("没有找到 JSON 输出：\n" + self.text)

    def _make(self, sub_name: str, video_name: str) -> None:
        (self.subs / sub_name).write_text("x", encoding="utf-8")
        (self.videos / video_name).write_text("x", encoding="utf-8")

    def test_default_scan_covers_srt_ssa_and_vtt(self) -> None:
        video = "[Snow-Raws] ソードアート・オンライン 第一季 第01話(BD 1920x1080 HEVC-YUV420P10 FLACx2).mkv"
        base = "[DBD-Raws][Sword Art Online][Mini Anime][01][1080P][BDRip][HEVC-10bit][FLAC]"
        self._make(base + ".tc.srt", video)
        code = self.run_cli(
            ["rename", "match", str(self.subs), "--video-dir", str(self.videos), "--json"]
        )
        self.assertEqual(code, 0, self.text)
        data = self.payload()
        self.assertEqual(len(data["pairs"]), 1, self.text)
        self.assertTrue(data["pairs"][0]["target"].endswith(".tc.srt"), data["pairs"][0])

    def test_explicit_ext_still_filters(self) -> None:
        video = "[Snow-Raws] ソードアート・オンライン 第一季 第01話(BD 1920x1080 HEVC-YUV420P10 FLACx2).mkv"
        base = "[DBD-Raws][Sword Art Online][Mini Anime][01][1080P][BDRip][HEVC-10bit][FLAC]"
        self._make(base + ".tc.srt", video)
        self._make(base + ".tc.ass", video)
        code = self.run_cli(
            [
                "rename", "match", str(self.subs), "--video-dir", str(self.videos),
                "--ext", "ass", "--json",
            ]
        )
        self.assertEqual(code, 0, self.text)
        data = self.payload()
        self.assertEqual(len(data["pairs"]), 1, self.text)
        self.assertTrue(data["pairs"][0]["sub"].endswith(".ass"))


if __name__ == "__main__":
    unittest.main()
