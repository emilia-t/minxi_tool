"""双入口分发。

无参数或 `ui` 子命令 -> 拉起图形界面；
带其他子命令         -> 走命令行。
"""

from __future__ import annotations

import sys

from .cli.main import run as run_cli


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)

    if not argv or argv[0] in {"ui", "gui"}:
        rest = argv[1:] if argv else []
        try:
            from .gui.main_window import run_gui
        except ImportError as exc:  # pragma: no cover - 运行时环境问题
            if sys.stderr is not None:
                sys.stderr.write(
                    "无法启动图形界面：未安装 PySide6。\n"
                    "  安装：pip install PySide6\n"
                    f"  细节：{exc}\n"
                )
            return 1
        return run_gui(rest)

    return run_cli(argv)


if __name__ == "__main__":
    raise SystemExit(main())
