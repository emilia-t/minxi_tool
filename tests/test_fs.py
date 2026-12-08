"""M0 内核自测。用标准库 unittest，避免引入额外依赖。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from minxi.core import fs


class TestNormalize(unittest.TestCase):
    def test_exts_accepts_mixed_separators(self) -> None:
        self.assertEqual(
            fs.normalize_exts("ass, .srt；ssa"),
            (".ass", ".srt", ".ssa"),
        )

    def test_exts_falls_back_to_default(self) -> None:
        self.assertEqual(fs.normalize_exts("  "), fs.DEFAULT_EXTS)

    def test_excludes_lowercased(self) -> None:
        self.assertEqual(fs.normalize_excludes("Sample, NCOP"), ("sample", "ncop"))


class TestScan(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        for name in (
            "[SOSG&DMG][Sword Art Online][01][BIG5].ass",
            "[DMG][SAO][02v2][GB].ssa",
            "note.txt",
            "sample.mkv",
        ):
            (self.root / name).write_text("x", encoding="utf-8")
        sub = self.root / "S02"
        sub.mkdir()
        (sub / "03.ass").write_text("x", encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_non_recursive_ignores_subdir(self) -> None:
        result = fs.scan(self.root)
        self.assertEqual(len(result.files), 2)
        self.assertFalse(any("S02" in str(p) for p in result.files))

    def test_recursive_includes_subdir(self) -> None:
        result = fs.scan(self.root, recursive=True)
        self.assertEqual(len(result.files), 3)

    def test_ext_and_exclude_filtering(self) -> None:
        result = fs.scan(self.root)
        names = [p.name for p in result.files]
        self.assertIn("[SOSG&DMG][Sword Art Online][01][BIG5].ass", names)
        self.assertNotIn("note.txt", names)
        reasons = {p.name: r for p, r in result.skipped}
        self.assertIn("扩展名不符", reasons["note.txt"])

    def test_natural_order(self) -> None:
        result = fs.scan(self.root, recursive=True)
        names = [p.name for p in result.files]
        self.assertEqual(names, sorted(names, key=fs.natural_key))

    def test_natural_key_orders_numbers(self) -> None:
        self.assertLess(fs.natural_key("02.ass"), fs.natural_key("10.ass"))
        self.assertLess(fs.natural_key("[A][02].ass"), fs.natural_key("[A][10].ass"))

    def test_missing_dir_returns_empty(self) -> None:
        result = fs.scan(self.root / "nope")
        self.assertEqual(result.files, [])
        self.assertFalse(result.root.is_dir())


class TestNameCheck(unittest.TestCase):
    def test_rejects_illegal_chars(self) -> None:
        ok, reason = fs.check_name('刀剑神域 S01E01 [CHT]: 01.ass')
        self.assertFalse(ok)
        self.assertIn("非法字符", reason)

    def test_rejects_reserved_names(self) -> None:
        ok, _ = fs.check_name("CON.ass")
        self.assertFalse(ok)

    def test_accepts_normal_name(self) -> None:
        ok, reason = fs.check_name("刀剑神域 S01E01 [CHT].ass")
        self.assertTrue(ok, reason)

    def test_sanitize_strips_trailing(self) -> None:
        self.assertEqual(fs.sanitize('a<b>c. '), "a_b_c")


if __name__ == "__main__":
    unittest.main()
