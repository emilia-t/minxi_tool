"""无控制台（pythonw / 图形界面内嵌终端）下 doctor 与默认输出不能崩溃。"""

from __future__ import annotations

import sys
import unittest
from unittest import mock

from minxi.cli import main as cli


class TestDoctorNoConsole(unittest.TestCase):
    def test_doctor_with_collector_when_stdout_is_none(self) -> None:
        seen: list[tuple[str, str]] = []
        with mock.patch("minxi.cli.main.logfile.write"):
            with mock.patch.object(sys, "stdout", None), mock.patch.object(
                sys, "stderr", None
            ):
                code = cli.run(["doctor"], out=lambda text, level="info": seen.append((text, level)))
        self.assertEqual(code, 0)
        text = "\n".join(line for line, _level in seen)
        self.assertIn("Python", text)
        self.assertIn("控制台编码", text)
        self.assertIn("无控制台", text)

    def test_default_console_out_survives_none_streams(self) -> None:
        with mock.patch("minxi.cli.main.logfile.write") as log_write:
            with mock.patch.object(sys, "stdout", None), mock.patch.object(
                sys, "stderr", None
            ):
                cli._console_out("普通消息", "info")
                cli._console_out("错误消息", "error")
                code = cli.run(["doctor"])
        self.assertEqual(code, 0)
        self.assertTrue(log_write.called)


if __name__ == "__main__":
    unittest.main()
