"""文件批量删除的核心逻辑：统计要准，删除清单要只说真话。"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from minxi.core import cleanup


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def make(self, name: str, size: int = 1, *, folder: Path | None = None) -> Path:
        folder = folder or self.root
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / name
        path.write_bytes(b"x" * size)
        return path


class TestFormatSize(unittest.TestCase):
    def test_units(self) -> None:
        self.assertEqual(cleanup.format_size(0), "0 B")
        self.assertEqual(cleanup.format_size(999), "999 B")
        self.assertEqual(cleanup.format_size(1024), "1.0 KB")
        self.assertEqual(cleanup.format_size(1024 * 1024 * 3 // 2), "1.5 MB")
        # 三位数不带小数，免得 1234.5 MB 这种读起来费劲
        self.assertEqual(cleanup.format_size(1024**3 * 120), "120 GB")


class TestScan(_Base):
    def test_counts_by_type_and_size(self) -> None:
        self.make("a.mkv", 2048)
        self.make("b.MKV", 1024)  # 大小写不同也算同一类
        self.make("c.ass", 10)
        found = cleanup.scan(self.root)
        self.assertEqual(found.total, 3)
        self.assertEqual(found.total_size, 2048 + 1024 + 10)
        self.assertEqual([stat.ext for stat in found.types], [".mkv", ".ass"])
        mkv = found.types[0]
        self.assertEqual(mkv.count, 2)
        self.assertEqual(mkv.size, 3072)

    def test_files_without_extension_get_their_own_bucket(self) -> None:
        self.make("README", 6)
        found = cleanup.scan(self.root)
        self.assertEqual([stat.ext for stat in found.types], [cleanup.NO_EXT])
        self.assertIn("无扩展名", found.types[0].label)

    def test_recursive_switch(self) -> None:
        self.make("top.mkv", 3)
        self.make("deep.mkv", 5, folder=self.root / "S01")
        self.assertEqual(cleanup.scan(self.root, recursive=False).total, 1)
        deep = cleanup.scan(self.root, recursive=True)
        self.assertEqual(deep.total, 2)
        self.assertEqual(deep.by_ext(".mkv")[0].path.name, "deep.mkv")

    def test_types_sorted_by_count_then_size(self) -> None:
        for index in range(3):
            self.make(f"{index}.mkv", 10)
        self.make("one.ass", 500)
        self.make("two.srt", 100)
        self.assertEqual(
            [stat.ext for stat in cleanup.scan(self.root).types],
            [".mkv", ".ass", ".srt"],
        )

    def test_missing_dir_is_empty_not_error(self) -> None:
        found = cleanup.scan(self.root / "nope")
        self.assertEqual(found.total, 0)
        self.assertEqual(found.root, self.root / "nope")

    def test_samples_are_capped(self) -> None:
        for index in range(5):
            self.make(f"{index}.mkv")
        stat = cleanup.scan(self.root).types[0]
        self.assertEqual(len(stat.samples), 3)

    def test_summary_mentions_types_and_size(self) -> None:
        self.make("a.mkv", 1024)
        text = cleanup.scan(self.root).summary()
        self.assertIn("1 种类型", text)
        self.assertIn("1.0 KB", text)


class TestSplitExts(unittest.TestCase):
    def test_mixed_input(self) -> None:
        self.assertEqual(
            cleanup.split_exts("mkv, .SRT；none".replace("；", ",")),
            (".mkv", ".srt", ""),
        )

    def test_none_means_no_extension(self) -> None:
        self.assertEqual(cleanup.split_exts("无后缀"), (cleanup.NO_EXT,))

    def test_empty(self) -> None:
        self.assertEqual(cleanup.split_exts(""), ())
        self.assertEqual(cleanup.split_exts(None), ())


class TestSortTypes(unittest.TestCase):
    def setUp(self) -> None:
        self.stats = [
            cleanup.TypeStat(ext=".txt", count=1, size=900),
            cleanup.TypeStat(ext=cleanup.NO_EXT, count=4, size=10),
            cleanup.TypeStat(ext=".mkv", count=4, size=1024),
            cleanup.TypeStat(ext=".ass", count=2, size=500),
        ]

    def test_by_count_prefers_more_files_then_bigger(self) -> None:
        ordered = cleanup.sort_types(self.stats, cleanup.SORT_COUNT)
        self.assertEqual([s.ext for s in ordered], [".mkv", "", ".ass", ".txt"])

    def test_by_size_prefers_bigger_total(self) -> None:
        ordered = cleanup.sort_types(self.stats, cleanup.SORT_SIZE)
        self.assertEqual([s.ext for s in ordered], [".mkv", ".txt", ".ass", ""])

    def test_by_ext_is_alphabetical_without_extension_last(self) -> None:
        ordered = cleanup.sort_types(self.stats, cleanup.SORT_EXT)
        self.assertEqual([s.ext for s in ordered], [".ass", ".mkv", ".txt", ""])

    def test_default_is_count_and_does_not_touch_input(self) -> None:
        before = [s.ext for s in self.stats]
        ordered = cleanup.sort_types(self.stats)
        self.assertEqual([s.ext for s in ordered], [".mkv", "", ".ass", ".txt"])
        self.assertEqual([s.ext for s in self.stats], before)

    def test_unknown_mode_falls_back_to_count(self) -> None:
        self.assertEqual(
            [s.ext for s in cleanup.sort_types(self.stats, "bogus")],
            [s.ext for s in cleanup.sort_types(self.stats, cleanup.SORT_COUNT)],
        )


class TestRootProblem(_Base):
    def test_normal_folder_is_fine(self) -> None:
        self.assertEqual(cleanup.root_problem(self.root), "")

    def test_missing_and_file(self) -> None:
        self.assertIn("不存在", cleanup.root_problem(self.root / "nope"))
        target = self.make("a.txt")
        self.assertIn("不是目录", cleanup.root_problem(target))

    def test_drive_root_is_refused(self) -> None:
        drive = Path(os.path.abspath(os.sep))
        self.assertIn("盘符根目录", cleanup.root_problem(drive))

    def test_first_level_folder_below_drive_is_allowed(self) -> None:
        # 盘符下一层（如 D:\Downloads）不再被「层级太浅」挡住
        drive = Path(os.path.abspath(os.sep))
        candidates = [
            item
            for item in drive.iterdir()
            if item.is_dir() and item.name.casefold() not in cleanup._SAFE_ROOT_NAMES
        ]
        if not candidates:
            self.skipTest("盘符下没有可用的目录")
        self.assertEqual(cleanup.root_problem(candidates[0]), "")


class TestDelete(_Base):
    def test_permanent_delete_reports_done_and_missing(self) -> None:
        keep = self.make("keep.mkv", 5)
        gone = self.make("gone.mkv", 7)
        result = cleanup.delete_files([gone, self.root / "nope.mkv"])
        self.assertEqual(result.mode, "永久删除")
        self.assertEqual(result.done, [gone])
        self.assertFalse(gone.exists())
        self.assertTrue(keep.exists())
        self.assertEqual(len(result.failed), 1)
        self.assertIn("不存在", result.failed[0][1])
        self.assertEqual(result.freed, 7)
        self.assertIn("释放", result.summary())

    def test_directory_is_not_deleted(self) -> None:
        folder = self.root / "sub"
        folder.mkdir()
        result = cleanup.delete_files([folder])
        self.assertFalse(result.done)
        self.assertIn("不是普通文件", result.failed[0][1])
        self.assertTrue(folder.is_dir())

    def test_read_only_file_is_still_deleted(self) -> None:
        path = self.make("locked.mkv", 3)
        path.chmod(0o444)
        result = cleanup.delete_files([path])
        self.assertEqual(result.done, [path])
        self.assertFalse(path.exists())

    def test_empty_list_is_noop(self) -> None:
        result = cleanup.delete_files([])
        self.assertFalse(result.done)
        self.assertFalse(result.failed)
        self.assertFalse(result.ok)

    def test_trash_uses_injected_mover(self) -> None:
        moved: list[Path] = []
        first = self.make("a.mkv", 4)
        second = self.make("b.mkv", 6)
        result = cleanup.delete_files(
            [first, second], to_trash=True, trash=lambda paths: moved.extend(paths)
        )
        self.assertEqual(result.mode, "移到回收站")
        self.assertEqual(moved, [first, second])
        self.assertEqual(result.done, [first, second])
        self.assertEqual(result.freed, 10)
        # 注入了搬运函数，所以文件还在原地——移动是那个函数的事
        self.assertTrue(first.exists())

    def test_trash_failure_marks_every_target_failed(self) -> None:
        first = self.make("a.mkv", 4)
        second = self.make("b.mkv", 6)

        def boom(_paths: list[Path]) -> None:
            raise cleanup.CleanError("回收站坏了")

        result = cleanup.delete_files([first, second], to_trash=True, trash=boom)
        self.assertFalse(result.done)
        self.assertEqual(len(result.failed), 2)
        self.assertTrue(all("回收站坏了" in reason for _p, reason in result.failed))
        self.assertEqual(result.freed, 0)
        self.assertTrue(first.exists() and second.exists())

    def test_trash_unsupported_platform_says_so(self) -> None:
        original = cleanup._TRASH_SUPPORTED
        cleanup._TRASH_SUPPORTED = False
        try:
            with self.assertRaises(cleanup.CleanError) as caught:
                cleanup.trash_paths([self.make("a.mkv")])
            self.assertIn("回收站", str(caught.exception))
        finally:
            cleanup._TRASH_SUPPORTED = original

    @unittest.skipUnless(os.name == "nt", "回收站只在 Windows 上验证")
    def test_real_trash_removes_file(self) -> None:
        # 真的丢进回收站：文件从原处消失，但还能从回收站还原
        path = self.make("trash-me.txt", 10)
        result = cleanup.delete_files([path], to_trash=True)
        self.assertEqual(result.done, [path])
        self.assertFalse(path.exists())
        self.assertFalse(result.failed)


if __name__ == "__main__":
    unittest.main()
