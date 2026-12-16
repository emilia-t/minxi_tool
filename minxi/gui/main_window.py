"""主窗口：左侧工具菜单 / 中上工作区 / 中下命令终端。

工作区用 QStackedWidget 切换，「字幕文件批量重命名」和「设置」各占一页，
终端始终在下方，因为界面上每个按钮都要能对应到一条可复制的命令。
"""

from __future__ import annotations

import shlex
import sys

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QKeySequence, QPalette, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFrame,
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QSplitter,
    QStackedWidget,
    QWidget,
)

from .. import __version__, app
from ..cli.main import run as run_command
from ..core import config as config_mod
from .ainame_view import AiRenameView
from .anime_view import AnimeView
from .cleanup_view import CleanupView
from .console import ConsoleWidget
from .rename_view import RenameView
from .settings_view import SettingsView
from .split_view import SplitView
from .subcheck_view import SubcheckView


class RailWidget(QListWidget):
    """左侧工具菜单。未实现的工具置灰但保留位置。"""

    chosen = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("rail")
        self.setFixedWidth(176)
        self.setFrameShape(QFrame.NoFrame)
        self.setFocusPolicy(Qt.NoFocus)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setSpacing(0)
        self.setViewportMargins(0, 8, 0, 8)

        self._items: dict[str, QListWidgetItem] = {}

        self._add_header("工具")
        for spec in app.TOOLS:
            self._add_tool(spec)
        self._add_header("系统")
        for spec in app.SYSTEM_TOOLS:
            self._add_tool(spec)

        self.currentItemChanged.connect(self._on_current)

    def _add_header(self, text: str) -> None:
        item = QListWidgetItem(text)
        item.setFlags(Qt.NoItemFlags)
        item.setData(Qt.UserRole, None)
        font = item.font()
        font.setPointSizeF(max(7.5, font.pointSizeF() - 1.0))
        item.setFont(font)
        item.setForeground(self.palette().color(QPalette.Mid))
        item.setSizeHint(QSize(0, 26))
        self.addItem(item)

    def _add_tool(self, spec: app.ToolSpec) -> None:
        label = spec.name if spec.ready else f"{spec.name}（未实现）"
        item = QListWidgetItem(label)
        item.setData(Qt.UserRole, spec.key)
        item.setToolTip(spec.summary)
        item.setSizeHint(QSize(0, 30))
        if not spec.ready:
            item.setFlags(Qt.NoItemFlags)
        self.addItem(item)
        self._items[spec.key] = item
        if spec.ready and spec.key == "rename":
            self.setCurrentItem(item)

    def select_key(self, key: str) -> None:
        item = self._items.get(key)
        if item is not None and item.flags() != Qt.NoItemFlags:
            self.setCurrentItem(item)

    def _on_current(self, current: QListWidgetItem | None, _previous) -> None:
        if current is None:
            return
        key = current.data(Qt.UserRole)
        if key:
            self.chosen.emit(str(key))


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.cfg = config_mod.Config.load()

        self.setWindowTitle(f"minxi_tool {__version__}")
        self.resize(1120, 760)

        self.console = ConsoleWidget(self)
        self.console.submitted.connect(self._on_command)

        self.rename_view = RenameView(self.console, self.cfg, self)
        self.rename_view.settings_requested.connect(self._open_settings)
        self.ainame_view = AiRenameView(self.console, self.cfg, self)
        self.ainame_view.settings_requested.connect(self._open_settings)
        self.split_view = SplitView(self.console, self.cfg, self)
        self.subcheck_view = SubcheckView(self.console, self.cfg, self)
        self.cleanup_view = CleanupView(self.console, self.cfg, self)
        self.anime_view = AnimeView(self.console, self.cfg, self)
        self.anime_view.settings_requested.connect(self._open_settings)
        self.settings_view = SettingsView(self.cfg, self.console, self)

        self.stack = QStackedWidget(self)
        self.stack.addWidget(self.rename_view)
        self.stack.addWidget(self.ainame_view)
        self.stack.addWidget(self.split_view)
        self.stack.addWidget(self.subcheck_view)
        self.stack.addWidget(self.cleanup_view)
        self.stack.addWidget(self.anime_view)
        self.stack.addWidget(self.settings_view)
        self.stack.setCurrentWidget(self.rename_view)

        self.splitter = QSplitter(Qt.Vertical, self)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.addWidget(self.stack)
        self.splitter.addWidget(self.console)
        self.splitter.setSizes([560, self.cfg.console_height + 120])

        self.rail = RailWidget(self)
        self.rail.chosen.connect(self._on_tool)

        body = QWidget(self)
        row = QHBoxLayout(body)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        row.addWidget(self.rail)
        row.addWidget(self.splitter, 1)
        self.setCentralWidget(body)

        self.statusBar().showMessage("就绪")
        shortcut = QShortcut(QKeySequence("Ctrl+K"), self)
        shortcut.activated.connect(self.console.focus_input)

        self.console.write(f"minxi_tool {__version__} · 命令行与界面共用同一内核", "cmd")
        self.console.write("输入 help 查看用法，Ctrl+K 聚焦终端", "cmd")

    # ------------------------------------------------------------------ 导航

    def _on_tool(self, key: str) -> None:
        spec = app.find(key)
        if key == "rename":
            self.stack.setCurrentWidget(self.rename_view)
            self.statusBar().showMessage("字幕文件批量重命名")
            return
        if key == "ainame":
            self.stack.setCurrentWidget(self.ainame_view)
            self.statusBar().showMessage("文件批量重命名AI")
            return
        if key == "split":
            self.stack.setCurrentWidget(self.split_view)
            self.statusBar().showMessage("多语言字幕批量拆分")
            return
        if key == "subcheck":
            self.stack.setCurrentWidget(self.subcheck_view)
            self.statusBar().showMessage("MKV剧集字幕检查")
            return
        if key == "cleanup":
            self.stack.setCurrentWidget(self.cleanup_view)
            self.statusBar().showMessage("文件批量删除")
            return
        if key == "anime":
            self.anime_view.refresh_settings()
            self.stack.setCurrentWidget(self.anime_view)
            self.statusBar().showMessage("动漫番剧搜索下载")
            return
        if key == "settings":
            self.settings_view.reload()
            self.stack.setCurrentWidget(self.settings_view)
            self.statusBar().showMessage("设置 · AI 与文件位置")
            return
        self.statusBar().showMessage(f"{spec.name if spec else key}：未实现")

    def _open_settings(self) -> None:
        self.rail.select_key("settings")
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
        self.cfg.console_height = max(80, self.splitter.sizes()[1])
        try:
            self.anime_view.shutdown()
        except Exception:  # noqa: BLE001 - 退出时别因为下载线程卡住关窗
            pass
        try:
            self.cfg.save()
        except OSError:
            pass
        super().closeEvent(event)


STYLE_SHEET = """
QListWidget#rail { background: palette(alternate-base); border: none; }
QListWidget#rail::item { padding: 0px 10px; border-radius: 6px; }
QListWidget#rail::item:selected {
    background: palette(highlight); color: palette(highlighted-text);
}
QPlainTextEdit#console { background: palette(base); }
QSplitter::handle:vertical { height: 1px; background: palette(mid); }
QTableWidget#plan { border: none; }
QTableWidget#plan::item { padding: 0px 6px; }
QTreeWidget#plan { border: none; }
QTreeWidget#plan::item { padding: 0px 4px; }
QHeaderView::section {
    background: palette(window);
    border: none;
    border-bottom: 1px solid palette(mid);
    padding: 5px 6px;
}
"""


def run_gui(argv: list[str] | None = None) -> int:
    QApplication.setApplicationName("minxi_tool")
    qapp = QApplication(sys.argv[:1])
    qapp.setStyle("Fusion")
    qapp.setStyleSheet(STYLE_SHEET)
    window = MainWindow()
    window.show()
    return qapp.exec()
