"""控制台把参数拼回一条命令：含空格与引号的参数要能原样粘回终端。"""

from __future__ import annotations

import argparse
import unittest

from minxi.cli.main import build_parser
from minxi.gui.console import HELP_TEXT, _quote_argv


class TestQuoteArgv(unittest.TestCase):
    def test_plain_arguments_are_not_quoted(self) -> None:
        self.assertEqual(
            _quote_argv(["ainame", "plan", r"D:\Anime", "--yes"]),
            r"ainame plan D:\Anime --yes",
        )

    def test_spaces_are_quoted(self) -> None:
        self.assertEqual(
            _quote_argv(["plan", r"D:\my anime", "--need", "补上作品名"]),
            r'plan "D:\my anime" --need 补上作品名',
        )

    def test_inner_quotes_are_doubled(self) -> None:
        # cmd 与 PowerShell 都把 "" 还原成一个 "
        need = '将"[A]"替换为" B "'
        self.assertEqual(_quote_argv(["--need", need]), '--need "将""[A]""替换为"" B """')

    def test_shell_operators_are_quoted(self) -> None:
        self.assertEqual(_quote_argv(["E:\\a&b"]), '"E:\\a&b"')

    def test_empty_argument_survives(self) -> None:
        self.assertEqual(_quote_argv(["", "x"]), '"" x')


class TestHelpText(unittest.TestCase):
    def test_help_lists_every_cli_command(self) -> None:
        parser = build_parser()
        sub = next(
            action
            for action in parser._actions
            if isinstance(action, argparse._SubParsersAction)
        )
        lines = [line.strip() for line in HELP_TEXT.splitlines()]
        for command in sub.choices:
            self.assertTrue(
                any(line == command or line.startswith(command + " ") for line in lines),
                f"HELP_TEXT 缺少命令：{command}",
            )
        # 动漫管理 / 番剧下载的子动作也要有示例
        for verb in (
            "scan",
            "build",
            "fetch-meta",
            "bind-meta",
            "unbind-meta",
            "search",
        ):
            self.assertIn(f"library {verb}", HELP_TEXT)
        for verb in ("search", "get", "add"):
            self.assertIn(f"anime {verb}", HELP_TEXT)


if __name__ == "__main__":
    unittest.main()
