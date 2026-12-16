"""主窗口（夜航 · 剪辑台）：顶栏 / 左侧图标轨 / 中央工作区 / 右侧终端坞。

工作区用 QStackedWidget 切换各工具页；右侧终端坞固定 348px：
上半是命令终端（界面动作的等价命令都回显在这里），下半是「本次运行」步骤面板。
"""

from __future__ import annotations

import shlex
import sys

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .. import __version__, app
from ..cli.main import run as run_command
from ..core import config as config_mod
from . import theme
from .ainame_view import AiRenameView
from .anime_view import AnimeView
from .cleanup_view import CleanupView
from .console import ConsoleWidget
from .rename_view import RenameView
from .settings_view import SettingsView
from .split_view import SplitView
from .subcheck_view import SubcheckView
from .widgets import IconRail, RunPanel, TopBar

# key -> (面包屑序号, 标题)
TOOL_CRUMBS: dict[str, tuple[str, str]] = {
    "rename": ("01", "字幕文件批量重命名"),
    "ainame": ("02", "文件批量重命名AI"),
    "split": ("03", "多语言字幕批量拆分"),
    "subcheck": ("04", "MKV剧集字幕检查"),
    "cleanup": ("05", "文件批量删除"),
    "anime": ("06", "动漫番剧搜索下载"),
    "settings": ("", "设置"),
}


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.cfg = config_mod.Config.load()

        self.setWindowTitle(f"minxi_tool {__version__}")
        self.resize(1440, 900)
        self.setMinimumSize(1160, 720)

        # ---------------- 终端坞（先建 console，各页面都要往里写） ----------------
        self.console = ConsoleWidget(self)
        self.console.submitted.connect(self._on_command)

        self.rename_view = RenameView(self.console, self.cfg, self)
        self.rename_view.settings_requested.connect(self._open_settings)
        self.rename_view.run_changed.connect(self._on_run_state)
        self.ainame_view = AiRenameView(self.console, self.cfg, self)
        self.ainame_view.settings_requested.connect(self._open_settings)
        self.split_view = SplitView(self.console, self.cfg, self)
        self.subcheck_view = SubcheckView(self.console, self.cfg, self)
        self.cleanup_view = CleanupView(self.console, self.cfg, self)
        self.anime_view = AnimeView(self.console, self.cfg, self)
        self.anime_view.settings_requested.connect(self._open_settings)
        self.settings_view = SettingsView(self.cfg, self.console, self)

        self.stack = QStackedWidget(self)
        for page in (
            self.rename_view,
            self.ainame_view,
            self.split_view,
            self.subcheck_view,
            self.cleanup_view,
            self.anime_view,
            self.settings_view,
        ):
            self.stack.addWidget(page)
        self.stack.setCurrentWidget(self.rename_view)

        self.rail = IconRail(self)
        self.rail.chosen.connect(self._on_tool)
        self.rail.select_key("rename")

        self.topbar = TopBar(self)

        # ---------------- 右侧终端坞 ----------------
        self.run_panel = RunPanel(self)
        self.dock_split = QSplitter(Qt.Orientation.Vertical, self)
        self.dock_split.setObjectName("dockSplit")
        self.dock_split.setHandleWidth(1)
        self.dock_split.setChildrenCollapsible(False)
        self.dock_split.addWidget(self.console)
        self.dock_split.addWidget(self.run_panel)
        self.dock_split.setStretchFactor(0, 0)
        self.dock_split.setStretchFactor(1, 1)
        term_h = int(getattr(self.cfg, "console_height", 360) or 360)
        if term_h < 300:
            term_h = 360
        self._term_h = min(term_h, 560)
        self.dock_split.setSizes([self._term_h, 900 - self._term_h])

        self.dock = QWidget(self)
        self.dock.setObjectName("dock")
        self.dock.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.dock.setFixedWidth(348)
        dock_layout = QVBoxLayout(self.dock)
        dock_layout.setContentsMargins(0, 0, 0, 0)
        dock_layout.setSpacing(0)
        dock_layout.addWidget(self._build_dock_head())
        dock_layout.addWidget(self.dock_split, 1)

        # ---------------- 总装 ----------------
        body = QWidget(self)
        row = QHBoxLayout(body)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        row.addWidget(self.rail, 0)
        row.addWidget(self.stack, 1)
        row.addWidget(self.dock, 0)

        root = QWidget(self)
        column = QVBoxLayout(root)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(self.topbar, 0)
        column.addWidget(body, 1)
        self.setCentralWidget(root)

        # ---------------- 快捷键与开场白 ----------------
        shortcut = QShortcut(QKeySequence("Ctrl+K"), self)
        shortcut.activated.connect(self.console.focus_input)

        self.console.write(f"minxi_tool {__version__} · 命令行与界面共用同一内核", "muted")
        self.console.write("输入 help 查看用法，Ctrl+K 聚焦终端", "muted")
        self._on_tool("rename")

    def _build_dock_head(self) -> QWidget:
        head = QWidget(self.dock)
        head.setObjectName("dockHead")
        head.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        head.setFixedHeight(44)

        title = QLabel("命令终端", head)
        title.setObjectName("dockTitle")

        live = QLabel("<span style='color:#5E9E92'>●</span>&nbsp;实时回显", head)
        live.setObjectName("dockLive")
        live.setTextFormat(Qt.TextFormat.RichText)

        kbd = QLabel("Ctrl+K", head)
        kbd.setObjectName("dockKbd")
        kbd.setToolTip("聚焦终端输入框")

        layout = QHBoxLayout(head)
        layout.setContentsMargins(14, 0, 14, 0)
        layout.setSpacing(8)
        layout.addWidget(title)
        layout.addWidget(live)
        layout.addStretch(1)
        layout.addWidget(kbd)
        return head

    # ------------------------------------------------------------------ 导航

    def _on_tool(self, key: str) -> None:
        spec = app.find(key)
        pages = {
            "rename": self.rename_view,
            "ainame": self.ainame_view,
            "split": self.split_view,
            "subcheck": self.subcheck_view,
            "cleanup": self.cleanup_view,
            "anime": self.anime_view,
            "settings": self.settings_view,
        }
        page = pages.get(key)
        if page is None:
            return
        if key == "anime":
            self.anime_view.refresh_settings()
        elif key == "settings":
            self.settings_view.reload()
        self.stack.setCurrentWidget(page)
        self.rail.select_key(key)

        index, title = TOOL_CRUMBS.get(key, ("", spec.name if spec else key))
        self.topbar.set_crumb(index, title)
        if key == "rename":
            self.run_panel.set_state(self.rename_view.run_state())
        else:
            self.run_panel.set_overview(title)

    def _on_run_state(self, state: dict) -> None:
        if self.stack.currentWidget() is self.rename_view:
            self.run_panel.set_state(state)

    def _open_settings(self) -> None:
        self._on_tool("settings")

    # ------------------------------------------------------------------ 命令

    def _on_command(self, text: str) -> None:
        try:
            argv = [a.strip('"').strip("'") for a in shlex.split(text, posix=False)]
        except ValueError as exc:
            self.console.write(f"命令解析失败：{exc}", "error")
            return
        if not argv:
            return
        if argv[0].lower() in {"minxi", "minxi.exe"}:
            argv = argv[1:]

        self.console.echo(argv)
        try:
            code = run_command(argv, self.console.write)
        except SystemExit:
            return
        except Exception as exc:  # 终端里不该因为异常就崩掉
            self.console.write(f"{type(exc).__name__}: {exc}", "error")
            return
        if code:
            self.console.write(f"[退出码 {code}]", "warn")

    def closeEvent(self, event):  # noqa: N802 - Qt 命名
        sizes = self.dock_split.sizes()
        if sizes:
            self.cfg.console_height = max(80, sizes[0])
        try:
            self.anime_view.shutdown()
        except Exception:  # noqa: BLE001 - 退出时别因为下载线程卡住关窗
            pass
        try:
            self.cfg.save()
        except OSError:
            pass
        super().closeEvent(event)


def run_gui(argv: list[str] | None = None) -> int:
    QApplication.setApplicationName("minxi_tool")
    qapp = QApplication(sys.argv[:1])
    theme.apply_theme(qapp)
    window = MainWindow()
    window.show()
    return qapp.exec()
