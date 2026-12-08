"""执行层：两阶段提交、互换改名、失败回滚、撤销日志。"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from minxi.core import execute
from minxi.core import journal as journal_mod


class TestTwoPhase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.journal_dir = self.root / "_journal"
        self._patch = mock.patch.object(
            journal_mod, "journal_dir", return_value=self.journal_dir
        )
        self._patch.start()
        for name in ("01.ass", "02.ass"):
            (self.root / name).write_text(name, encoding="utf-8")

    def tearDown(self) -> None:
        self._patch.stop()
        self._tmp.cleanup()

    def test_swap_does_not_clobber(self) -> None:
        a = self.root / "01.ass"
        b = self.root / "02.ass"
        result = execute.apply([(a, b), (b, a)])

        self.assertEqual(result.state, "已完成")
        self.assertEqual((self.root / "01.ass").read_text(encoding="utf-8"), "02.ass")
        self.assertEqual((self.root / "02.ass").read_text(encoding="utf-8"), "01.ass")
        self.assertEqual(list(self.root.glob(".minxi_tmp*")), [])

    def test_precheck_blocks_existing_target(self) -> None:
        a = self.root / "01.ass"
        b = self.root / "02.ass"
        result = execute.apply([(a, b)])
        self.assertEqual(result.state, "未执行（体检未通过）")
        self.assertTrue(any("目标已存在" in p for p in result.errors))

    def test_precheck_blocks_missing_source(self) -> None:
        result = execute.apply([(self.root / "nope.ass", self.root / "x.ass")])
        self.assertEqual(result.state, "未执行（体检未通过）")

    def test_journal_written_on_success(self) -> None:
        a = self.root / "01.ass"
        b = self.root / "02.ass"
        execute.apply([(a, b), (b, a)])
        files = list(self.journal_dir.glob("*.json"))
        self.assertEqual(len(files), 1)
        data = json.loads(files[0].read_text(encoding="utf-8"))
        self.assertEqual(data["state"], "committed")
        self.assertEqual(len(data["items"]), 2)

    def test_rollback_restores_originals(self) -> None:
        a = self.root / "01.ass"
        b = self.root / "02.ass"
        original = (a.read_text(encoding="utf-8"), b.read_text(encoding="utf-8"))

        real_replace = os.replace
        calls = {"n": 0}

        def flaky(src, dst):
            calls["n"] += 1
            if calls["n"] == 3:  # 阶段 2 的第一次落位失败
                raise OSError("模拟写入失败")
            return real_replace(src, dst)

        with mock.patch.object(execute.os, "replace", side_effect=flaky):
            result = execute.apply([(a, b), (b, a)])

        self.assertEqual(result.state, "已回滚")
        self.assertEqual(a.read_text(encoding="utf-8"), original[0])
        self.assertEqual(b.read_text(encoding="utf-8"), original[1])
        self.assertEqual(list(self.root.glob(".minxi_tmp*")), [])


class TestCopyMode(unittest.TestCase):
    """复制模式：字幕进视频目录，原字幕目录仍留一份；撤销只删副本。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.sub_dir = self.root / "subs"
        self.video_dir = self.root / "videos"
        self.sub_dir.mkdir()
        self.video_dir.mkdir()
        self._patch = mock.patch.object(
            journal_mod, "journal_dir", return_value=self.root / "_journal"
        )
        self._patch.start()
        self.pairs = []
        for ep in (1, 2):
            src = self.sub_dir / f"sub{ep:02d}.tc.ass"
            src.write_text(f"ep{ep}", encoding="utf-8")
            dst = self.video_dir / f"video{ep:02d}.tc.ass"
            self.pairs.append((src, dst))

    def tearDown(self) -> None:
        self._patch.stop()
        self._tmp.cleanup()

    def test_copy_keeps_sources(self) -> None:
        result = execute.apply(self.pairs, mode=execute.MODE_COPY)
        self.assertEqual(result.state, "已完成")
        self.assertEqual(result.mode, execute.MODE_COPY)
        for src, dst in self.pairs:
            self.assertTrue(src.exists(), "原字幕应保留")
            self.assertTrue(dst.exists(), "副本应写入")
            self.assertEqual(dst.read_text(encoding="utf-8"), src.read_text(encoding="utf-8"))

    def test_undo_copy_deletes_copies_only(self) -> None:
        result = execute.apply(self.pairs, mode=execute.MODE_COPY)
        journal = journal_mod.list_journals(1)[0]
        self.assertEqual(journal.mode, execute.MODE_COPY)

        undone = execute.undo(journal)
        self.assertIn("已删除 2 个副本", undone.state)
        for src, dst in self.pairs:
            self.assertTrue(src.exists(), "撤销复制不应动原文件")
            self.assertFalse(dst.exists(), "撤销应删掉副本")
        self.assertTrue(result.journal_id)

    def test_precheck_rejects_existing_target_in_copy_mode(self) -> None:
        """复制模式下源文件不动，任何已存在的目标都是真冲突。"""
        src = self.sub_dir / "sub01.tc.ass"
        occupied = self.video_dir / "video01.tc.ass"
        occupied.write_text("已有内容", encoding="utf-8")
        problems = execute.precheck([(src, occupied)], execute.MODE_COPY)
        self.assertTrue(any("目标已存在" in p for p in problems))

    def test_move_mode_still_allows_swap(self) -> None:
        """移动模式要保留原来的互换豁免，不能被复制模式的严格判定带坏。"""
        a = self.sub_dir / "a.ass"
        b = self.sub_dir / "b.ass"
        a.write_text("a", encoding="utf-8")
        problems = execute.precheck([(a, b), (b, a)], execute.MODE_MOVE)
        self.assertFalse(any("目标已存在" in p for p in problems))

    def test_copy_failure_rolls_back_written_copies(self) -> None:
        pairs = self.pairs
        real_copy = execute.shutil.copy2
        calls = {"n": 0}

        def flaky(src, dst):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("模拟复制失败")
            return real_copy(src, dst)

        with mock.patch.object(execute.shutil, "copy2", side_effect=flaky):
            result = execute.apply(pairs, mode=execute.MODE_COPY)

        self.assertEqual(result.state, "已回滚")
        self.assertFalse(pairs[0][1].exists(), "已写入的副本要删掉")
        self.assertTrue(pairs[0][0].exists(), "原文件不能受损")


if __name__ == "__main__":
    unittest.main()
