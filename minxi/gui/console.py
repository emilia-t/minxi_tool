"""中下终端面板：输出区 + 单行输入 + 历史翻页。

它承载的是本工具自己的命令语言，不是系统 shell —— 这样 GUI 与 CLI
永远共用同一套内核，也避开了 Windows 上伪终端那一堆坑。
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFontDatabase,
    QPalette,
    QTextCharFormat,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..core import logfile

LEVEL_COLORS = {
    "cmd": QColor(96, 128, 168),
    "ok": QColor(46, 140, 87),
    "warn": QColor(176, 118, 26),
    "error": QColor(196, 64, 64),
}

HELP_TEXT = """可用命令
  rename match <字幕目录> --video-dir <视频目录> [-r] [--llm] [--apply --yes]
  rename scan <目录> [-r] [--ext ass,mkv]       扫描文件
  rename undo                                   撤销上一次改名
  rename journal                                查看执行记录
  ainame plan <路径…> --need "需求"              按需求起名（预演，不动盘）
  ainame run  <路径…> --need "需求" --yes         执行起名方案
            「把 A 换成 B」这类替换需求在本地直接算，不调用模型
    可选：--no-recursive 不进子目录，--ext ass,mkv 只处理这些类型（none 表示无后缀）
  split scan <字幕目录> [-r] [--mode auto|style|line|inline] [--out 目录]
  split run  <字幕目录> [--langs zh,ja] [--strip-fonts] [--overwrite] --yes
  subcheck scan <视频目录> [-r] [--csv 文件]     检查每个视频有没有字幕
  subcheck search "作品名" [--source assrt,dmhy]  在线搜字幕
  subcheck grab "作品名" --index N --video-dir 目录 --yes
  cleanup scan <目录> [-r]                       按文件类型统计数量与体积
  cleanup delete <目录> --ext mkv,srt [-r] [--trash] --yes
            不给 --yes 只预演；--trash 丢回收站，否则永久删除
  doctor                                        环境自检
  ui                                            打开图形界面
  clear                                         清空终端
  help                                          显示这段说明
提示：界面上的每个按钮都会对应这里的一条等价命令。"""


_NEEDS_QUOTE = ' \t"&|<>^()'


def _quote_argv(argv: list[str]) -> str:
    """把参数拼成能直接粘回终端的一条命令。

    cmd 与 PowerShell 都用 ``""`` 表示参数里的一个双引号，所以含空格或引号的
    参数用双引号包起来、内部的 ``"`` 写成 ``""``。
    """
    parts: list[str] = []
    for item in argv:
        text = str(item)
        if not text:
            parts.append('""')
        elif any(char in text for char in _NEEDS_QUOTE):
            parts.append('"' + text.replace('"', '""') + '"')
        else:
            parts.append(text)
    return " ".join(parts)


class ConsoleWidget(QWidget):
    submitted = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._history: list[str] = []
        self._cursor = 0

        mono = QFontDatabase.systemFont(QFontDatabase.FixedFont)
        mono.setPointSizeF(9.5)

        self.output = QPlainTextEdit(self)
        self.output.setObjectName("console")
        self.output.setReadOnly(True)
        self.output.setMaximumBlockCount(5000)
        self.output.setFrameShape(QFrame.NoFrame)
        self.output.setFont(mono)
        self.output.setPlaceholderText("命令输出会显示在这里")

        self.prompt = QLabel("$", self)
        self.prompt.setContentsMargins(2, 0, 4, 0)

        self.input = QLineEdit(self)
        self.input.setFrame(False)
        self.input.setFont(mono)
        self.input.setPlaceholderText("输入命令后回车；输入 help 查看用法")
        self.input.returnPressed.connect(self._on_return)
        self.input.installEventFilter(self)

        bar = QHBoxLayout()
        bar.setContentsMargins(4, 2, 0, 2)
        bar.setSpacing(0)
        bar.addWidget(self.prompt)
        bar.addWidget(self.input, 1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 4)
        layout.setSpacing(2)
        layout.addWidget(self.output, 1)
        layout.addLayout(bar)

    def write(self, text: str, level: str = "info") -> None:
        fmt = QTextCharFormat()
        if level in LEVEL_COLORS:
            fmt.setForeground(LEVEL_COLORS[level])
        else:
            fmt.setForeground(self.palette().color(QPalette.Text))

        cursor = self.output.textCursor()
        cursor.movePosition(QTextCursor.End)
        self.output.setTextCursor(cursor)
        self.output.setCurrentCharFormat(fmt)
        self.output.insertPlainText(text + "\n")
        self.output.ensureCursorVisible()
        logfile.write(level, text)

    def echo(self, argv: list[str]) -> None:
        self.write(f"$ minxi {_quote_argv(argv)}", "cmd")

    def focus_input(self) -> None:
        self.input.setFocus(Qt.ShortcutFocusReason)
        self.input.selectAll()

    def _on_return(self) -> None:
        text = self.input.text().strip()
        self.input.clear()
        if not text:
            return
        self._history.append(text)
        self._cursor = len(self._history)

        lowered = text.lower()
        if lowered in {"help", "?"}:
            self.write("$ " + text, "cmd")
            self.write(HELP_TEXT)
            return
        if lowered in {"clear", "cls"}:
            self.output.clear()
            return

        self.submitted.emit(text)

    def eventFilter(self, obj, event):  # noqa: N802 - Qt 命名
        if obj is self.input and event.type() == QEvent.KeyPress:
            key = event.key()
            if key == Qt.Key_Up:
                self._recall(-1)
                return True
            if key == Qt.Key_Down:
                self._recall(1)
                return True
        return super().eventFilter(obj, event)

    def _recall(self, step: int) -> None:
        if not self._history:
            return
        self._cursor = max(0, min(len(self._history), self._cursor + step))
        if self._cursor == len(self._history):
            self.input.clear()
        else:
            self.input.setText(self._history[self._cursor])
