"""文件批量删除：选目录 → 扫描 → 按类型勾选 → 移到回收站 / 永久删除。

顺序刻意是「先看清楚，再勾，再删」：扫描结束不给任何默认勾选，表格是空的，
用户必须自己按类型选——一个默认全选的删除工具，点错一次就够受的。

两个落盘按钮挨在一起，后果却完全不同：

* **执行删除** —— 不可逆，弹窗二次确认，默认按钮是「取消」；
* **移到回收站** —— 还能还原，不再问一遍（问了也只会让人习惯性点「是」）。

扫描与删除都在后台线程里跑：整库几万个文件的目录，扫一遍就要几秒。
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QPalette
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..core import cleanup
from ..core import config as config_mod
from . import theme
from .console import ConsoleWidget
from .task import Task
from .widgets import page_header, set_variant

COLOR_SIZE = theme.Q_AI
TYPE_ITEM_HEIGHT = 26
# 类型框的基础高度（没类型或只有一排时保持原样）；最多直接露出几排，再多就滚动
TYPE_BOX_MIN_HEIGHT = 62
TYPE_BOX_MAX_ROWS = 6
# 确认弹窗里最多列几个文件名：再多也读不完，能看出「删的是哪一批」就够了
SAMPLE_LIMIT = 6

COLUMNS = ("文件名", "类型", "大小", "修改时间", "位置")
# 0 拉伸；其余给固定/可拖动宽度
WIDTHS = (None, 92, 84, 128, 200)
# 类型条排序方式在提示文案里的说法
SORT_WORDS = {
    cleanup.SORT_COUNT: "按数量",
    cleanup.SORT_SIZE: "按大小",
    cleanup.SORT_EXT: "按首字母",
}


def _mtime_text(value: float) -> str:
    try:
        return datetime.fromtimestamp(value).strftime("%Y-%m-%d %H:%M")
    except (OSError, OverflowError, ValueError):
        return "—"


class CleanupView(QWidget):
    """「文件批量删除」页。判定与删除都在 core.cleanup 里，这里只管呈现与确认。"""

    def __init__(
        self,
        console: ConsoleWidget,
        cfg: config_mod.Config,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("page")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.console = console
        self.cfg = cfg

        self._scan: cleanup.CleanScan | None = None
        self._tasks: list[Task] = []
        self._busy = False
        # 每种类型这次是否勾选。**默认全是 False**：扫描完表格是空的，
        # 勾哪种才把哪种的文件放进表里。
        self._checked: dict[str, bool] = {}
        self._loading_types = False
        # 类型条的排列方式：按数量 / 按大小 / 按首字母
        self._type_sort = (
            cfg.cleanup_sort
            if cfg.cleanup_sort in cleanup.SORT_MODES
            else cleanup.SORT_COUNT
        )
        # 表格排序：0 文件名 / 2 大小 / 3 修改时间
        self._sort_column = 0
        self._sort_desc = False

        # --- 目录 ---
        self.dir_edit = QLineEdit(self)
        self.dir_edit.setPlaceholderText("要清理的目录")
        self.dir_edit.setText(cfg.cleanup_dir)
        self.dir_edit.setCursorPosition(0)
        self.dir_edit.setClearButtonEnabled(True)

        browse_btn = QPushButton("浏览…", self)
        browse_btn.clicked.connect(self._browse)

        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6)
        grid.addWidget(QLabel("扫描目录", self), 0, 0)
        grid.addWidget(self.dir_edit, 0, 1)
        grid.addWidget(browse_btn, 0, 2)
        grid.setColumnStretch(1, 1)

        # --- 动作条 ---
        self.recursive = QCheckBox("含子目录", self)
        self.recursive.setChecked(bool(cfg.cleanup_recursive))
        self.recursive.setToolTip("连子目录一起扫；关掉只看这一层")

        self.scan_btn = QPushButton("开始扫描", self)
        self.scan_btn.setDefault(True)
        self.scan_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.scan_btn.clicked.connect(self.scan_all)
        set_variant(self.scan_btn, "primary")

        bar = QHBoxLayout()
        bar.setSpacing(8)
        bar.addWidget(self.recursive)
        bar.addSpacing(6)
        bar.addWidget(self.scan_btn)
        bar.addStretch(1)

        hint = QLabel(
            "扫描只读不写：先把目录里的文件按类型数清楚，默认一个都不勾。"
            "勾哪种类型，哪种文件才进下表。「执行删除」不可逆（会二次确认）；"
            "「移到回收站」随时能还原。",
            self,
        )
        hint.setStyleSheet("color: palette(mid);")
        hint.setWordWrap(True)

        # --- 类型勾选 ---
        self.types_caption = QLabel("", self)
        self.types_caption.setStyleSheet("color: palette(mid);")
        self.types_caption.setWordWrap(True)

        self.types_all_btn = QToolButton(self)
        self.types_all_btn.setText("全选")
        self.types_all_btn.setAutoRaise(True)
        self.types_all_btn.setCursor(Qt.PointingHandCursor)
        self.types_all_btn.setToolTip("勾选全部类型（表格会列出所有文件，删除前请再确认一遍）")
        self.types_all_btn.clicked.connect(lambda: self._set_all_types(True))
        self.types_all_btn.setEnabled(False)

        self.types_none_btn = QToolButton(self)
        self.types_none_btn.setText("全不选")
        self.types_none_btn.setAutoRaise(True)
        self.types_none_btn.setCursor(Qt.PointingHandCursor)
        self.types_none_btn.setToolTip("取消全部勾选（不删任何东西）")
        self.types_none_btn.clicked.connect(lambda: self._set_all_types(False))
        self.types_none_btn.setEnabled(False)

        types_row = QHBoxLayout()
        types_row.setSpacing(6)
        types_row.addWidget(self.types_caption, 1)
        types_row.addWidget(self.types_all_btn, 0)
        types_row.addWidget(self.types_none_btn, 0)

        # 排序方式：三个互斥的选项按钮，始终有一个按着（排序总得有个顺序）。
        # 切换只重排类型条，不重扫，勾选状态原样保留。
        self._sort_buttons: dict[str, QPushButton] = {}
        sort_label = QLabel("类型排序", self)
        sort_label.setStyleSheet("color: palette(mid);")
        sort_row = QHBoxLayout()
        sort_row.setSpacing(6)
        sort_row.addWidget(sort_label, 0)
        for mode, text, tip in (
            (cleanup.SORT_EXT, "按照首字母排序", "按扩展名字母顺序 A→Z，无扩展名的排最后"),
            (cleanup.SORT_SIZE, "按照文件大小排序", "总体积大的类型排前面"),
            (cleanup.SORT_COUNT, "按照文件数量排序", "文件数量多的类型排前面（默认）"),
        ):
            button = QPushButton(text, self)
            button.setCheckable(True)
            button.setChecked(mode == self._type_sort)
            button.setToolTip(tip)
            button.clicked.connect(
                lambda _checked=False, m=mode: self._on_type_sort_clicked(m)
            )
            button.setStyleSheet(
                "QPushButton { padding: 0 14px; }"
                "QPushButton:checked {"
                " background: rgba(70,211,182,0.16);"
                " border: 1px solid #2E8E7F; color: #66E1C9; font-weight: 600; }"
            )
            self._sort_buttons[mode] = button
            sort_row.addWidget(button, 0)
        sort_row.addStretch(1)

        self.types = QListWidget(self)
        self.types.setObjectName("types")
        self.types.setFrameShape(QFrame.StyledPanel)
        self.types.setSelectionMode(QAbstractItemView.NoSelection)
        self.types.setFocusPolicy(Qt.NoFocus)
        self.types.setViewMode(QListView.IconMode)
        self.types.setFlow(QListView.LeftToRight)
        self.types.setWrapping(True)
        self.types.setResizeMode(QListView.Adjust)
        self.types.setMovement(QListView.Static)
        self.types.setWordWrap(False)
        self.types.setSpacing(2)
        self.types.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.types.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.types.setFixedHeight(TYPE_BOX_MIN_HEIGHT)
        self.types.itemChanged.connect(self._on_type_changed)

        # 宽度变化会让类型条重新换行，推迟到布局稳定后再按内容调高度
        self._fit_timer = QTimer(self)
        self._fit_timer.setSingleShot(True)
        self._fit_timer.setInterval(0)
        self._fit_timer.timeout.connect(self._fit_types_height)

        # --- 待删文件表 ---
        self.table = QTableWidget(0, len(COLUMNS), self)
        self.table.setObjectName("plan")
        self.table.setFrameShape(QFrame.NoFrame)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setWordWrap(False)
        self.table.setTextElideMode(Qt.ElideMiddle)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(30)
        self.table.setSortingEnabled(False)  # 排序自己做，见 _on_header_clicked

        header = self.table.horizontalHeader()
        for column, width in enumerate(WIDTHS):
            if width is None:
                header.setSectionResizeMode(column, QHeaderView.Stretch)
            else:
                header.setSectionResizeMode(column, QHeaderView.Interactive)
                self.table.setColumnWidth(column, width)
        header.setHighlightSections(False)
        header.setSortIndicatorShown(False)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.sectionClicked.connect(self._on_header_clicked)
        self.table.cellDoubleClicked.connect(lambda row, _col: self._reveal_row(row))
        self.table.itemSelectionChanged.connect(self._update_open_selected)

        # --- 底栏：说明 + 打开目录 + 两个落盘按钮 ---
        self.summary = QLabel("尚未扫描", self)
        self.summary.setStyleSheet("color: palette(mid);")
        self.summary.setWordWrap(True)

        self.open_selected_btn = QPushButton("打开选中文件所在目录", self)
        self.open_selected_btn.setToolTip("打开表格里选中那一行文件所在的文件夹（双击行也行）")
        self.open_selected_btn.setEnabled(False)
        self.open_selected_btn.clicked.connect(self.reveal_selected)

        self.trash_btn = QPushButton("移到回收站", self)
        self.trash_btn.setToolTip("把下表里的文件丢进回收站，之后还能从回收站还原")
        self.trash_btn.setEnabled(False)
        self.trash_btn.clicked.connect(self.trash_now)

        self.delete_btn = QPushButton("执行删除", self)
        self.delete_btn.setToolTip("永久删除下表里的文件，不进回收站，删除前会二次确认")
        self.delete_btn.setEnabled(False)
        self.delete_btn.clicked.connect(self.delete_now)
        set_variant(self.delete_btn, "danger")

        footer = QHBoxLayout()
        footer.setSpacing(8)
        footer.addWidget(self.summary, 1)
        footer.addWidget(self.open_selected_btn, 0)
        footer.addWidget(self.trash_btn, 0)
        footer.addWidget(self.delete_btn, 0)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(8)
        layout.addWidget(
            page_header(
                "文件批量删除",
                "按文件类型统计目录内容，勾选后删除或丢进回收站；扫描只读，默认一个都不勾。",
            )
        )
        layout.addLayout(grid)
        layout.addLayout(bar)
        layout.addWidget(hint)
        layout.addLayout(types_row)
        layout.addLayout(sort_row)
        layout.addWidget(self.types)
        layout.addWidget(self.table, 1)
        layout.addLayout(footer)

        self._update_types_caption()
        self._refresh_header_labels()

    # ------------------------------------------------------------------ 目录

    def _browse(self) -> None:
        current = self.dir_edit.text().strip()
        start = current if current and Path(current).is_dir() else str(Path.home())
        chosen = QFileDialog.getExistingDirectory(self, "选择要清理的目录", start)
        if chosen:
            self.dir_edit.setText(chosen)

    def _folder(self) -> Path | None:
        text = self.dir_edit.text().strip()
        return Path(text).expanduser() if text else None

    # ------------------------------------------------------------------ 任务

    def _start_task(self, fn, on_done) -> None:
        task = Task(fn)
        task.finished.connect(on_done)
        task.failed.connect(self._on_failed)
        task.finished.connect(lambda _value, t=task: self._forget(t))
        task.failed.connect(lambda _msg, t=task: self._forget(t))
        self._tasks.append(task)
        task.start()

    def _forget(self, task: Task) -> None:
        if task in self._tasks:
            self._tasks.remove(task)

    def _on_failed(self, message: str) -> None:
        self._set_busy(False)
        self.console.write(f"操作失败：{message}", "error")
        self.summary.setText("操作失败，详情见下方终端")

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        for widget in (
            self.scan_btn, self.recursive, self.types,
            self.types_all_btn, self.types_none_btn,
            *self._sort_buttons.values(),
        ):
            widget.setEnabled(not busy)
        self._update_actions()

    def is_busy(self) -> bool:
        return self._busy

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        # 只有宽度变了换行才会变；高度变化不需要重算（避免 setFixedHeight 来回触发）
        if event.size().width() != event.oldSize().width():
            self._fit_timer.start()

    # ------------------------------------------------------------------ 扫描

    def scan_all(self) -> None:
        if self._busy:
            return
        folder = self._folder()
        if folder is None:
            self.console.write("请先选择要清理的目录。", "error")
            self.summary.setText("还没选目录")
            return

        problem = cleanup.root_problem(folder)
        if problem:
            self.console.write(f"{problem}：{folder}", "error")
            self.summary.setText(problem)
            return

        argv = ["cleanup", "scan", str(folder)]
        if self.recursive.isChecked():
            argv.append("-r")
        self.console.echo(argv)

        self._set_busy(True)
        self.summary.setText("正在扫描…")
        self.types.clear()
        self._fit_types_height()
        self.table.setRowCount(0)
        self._scan = None

        recursive = self.recursive.isChecked()

        def work() -> cleanup.CleanScan:
            return cleanup.scan(folder, recursive=recursive)

        self._start_task(work, self._on_scanned)

    def _on_scanned(self, result: cleanup.CleanScan) -> None:
        self._set_busy(False)
        self._scan = result
        self.cfg.cleanup_dir = str(result.root)
        self.cfg.cleanup_recursive = self.recursive.isChecked()
        self._save_cfg()

        self._refresh_types()
        self._fill_table()

        if not result.total:
            self.console.write(f"目录里没有文件：{result.root}", "warn")
            self.summary.setText("目录里没有文件")
            return
        self.console.write(f"扫描完成：{result.summary()}", "ok")
        ordered = cleanup.sort_types(result.types, self._type_sort)
        for stat in ordered[:8]:
            self.console.write(f"  {stat.text()}", "info")
        if len(ordered) > 8:
            self.console.write(f"  ... 其余 {len(ordered) - 8} 种见上方类型条", "info")
        self.console.write("勾选要删的类型，表格里会列出对应文件。", "info")

    def _save_cfg(self) -> None:
        try:
            self.cfg.save()
        except OSError:
            pass

    # ------------------------------------------------------------------ 类型

    def _refresh_types(self) -> None:
        """按扫描结果重建类型勾选框。**新类型一律不勾**，老选择保留。"""
        scan = self._scan
        found = cleanup.sort_types(scan.types, self._type_sort) if scan else []
        for stat in found:
            self._checked.setdefault(stat.ext, False)

        self._loading_types = True
        scroll = self.types.verticalScrollBar().value()
        try:
            self.types.clear()
            for stat in found:
                text = stat.text()
                item = QListWidgetItem(text)
                item.setData(Qt.UserRole, stat.ext)
                item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
                item.setCheckState(
                    Qt.Checked if self._checked.get(stat.ext) else Qt.Unchecked
                )
                item.setToolTip(self._type_tooltip(stat))
                width = self.types.fontMetrics().horizontalAdvance(text) + 52
                item.setSizeHint(QSize(width, TYPE_ITEM_HEIGHT))
                self.types.addItem(item)
        finally:
            self._loading_types = False
        self._fit_types_height()
        self.types.verticalScrollBar().setValue(scroll)

        has = bool(found)
        self.types_all_btn.setEnabled(has and not self._busy)
        self.types_none_btn.setEnabled(has and not self._busy)
        self._update_types_caption()

    def _fit_types_height(self) -> None:
        """类型框高度随内容长：一排时保持原高度，多了自动加高；
        最多直接露出 ``TYPE_BOX_MAX_ROWS`` 整排，再多的出现滚动条。"""
        count = self.types.count()
        if not count:
            self.types.setFixedHeight(TYPE_BOX_MIN_HEIGHT)
            return
        bar = self.types.verticalScrollBar()
        scroll = bar.value()
        if scroll:
            bar.setValue(0)
        self.types.doItemsLayout()
        # 按 top 归排（同一排各项 top 相同），每排记最靠下的底边；
        # 只算前 TYPE_BOX_MAX_ROWS 排，刚好整排收口，不露出下一排的半截
        rows: dict[int, int] = {}
        for index in range(count):
            rect = self.types.visualItemRect(self.types.item(index))
            rows[rect.top()] = max(rows.get(rect.top(), 0), rect.bottom())
        tops = sorted(rows)
        shown_all = len(tops) <= TYPE_BOX_MAX_ROWS
        bottom = rows[tops[min(len(tops), TYPE_BOX_MAX_ROWS) - 1]]
        frame = 2 * self.types.frameWidth()
        # 全部露完时多给 1px，免得差一像素又冒出滚动条；截断时不给，
        # 下一排刚好落在视口外，不露半截
        needed = bottom + self.types.spacing() + frame + (1 if shown_all else 0)
        self.types.setFixedHeight(max(TYPE_BOX_MIN_HEIGHT, needed))
        if scroll:
            bar.setValue(scroll)

    def _on_type_sort_clicked(self, mode: str) -> None:
        """三个排序按钮互斥且始终有一个生效；只重排类型条，不重扫。"""
        if mode not in cleanup.SORT_MODES:
            return
        self._type_sort = mode
        for other_mode, button in self._sort_buttons.items():
            button.setChecked(other_mode == mode)
        self.cfg.cleanup_sort = mode
        if self._scan is not None:
            self._save_cfg()
        self._refresh_types()

    def _type_tooltip(self, stat: cleanup.TypeStat) -> str:
        lines = [f"{stat.label}：{stat.count} 个文件 · {cleanup.format_size(stat.size)}"]
        if stat.samples:
            lines.append("例如：")
            lines.extend(f"  {item.name}" for item in stat.samples)
        lines.append("勾选后这些文件会出现在下表里")
        return "\n".join(lines)

    def _update_types_caption(self) -> None:
        total = self.types.count()
        if not total:
            word = SORT_WORDS.get(self._type_sort, "按数量")
            self.types_caption.setText(f"文件类型：扫描后{word}列出")
            return
        picked = len(self._checked_exts())
        self.types_caption.setText(
            f"文件类型（勾选的才进表、才会被删）：已勾选 {picked}/{total} 种"
        )

    def _checked_exts(self) -> set[str]:
        return {ext for ext, on in self._checked.items() if on}

    def _set_all_types(self, checked: bool) -> None:
        if self._busy or not self.types.count():
            return
        self._loading_types = True
        try:
            for row in range(self.types.count()):
                item = self.types.item(row)
                item.setCheckState(Qt.Checked if checked else Qt.Unchecked)
                self._checked[item.data(Qt.UserRole) or ""] = checked
        finally:
            self._loading_types = False
        self._update_types_caption()
        self._fill_table()

    def _on_type_changed(self, item: QListWidgetItem) -> None:
        if self._loading_types:
            return
        ext = item.data(Qt.UserRole) or ""
        self._checked[ext] = item.checkState() == Qt.Checked
        self._update_types_caption()
        self._fill_table()

    # ------------------------------------------------------------------ 表格

    def _checked_items(self) -> list[cleanup.FileItem]:
        scan = self._scan
        if scan is None:
            return []
        picked = self._checked_exts()
        items = [item for item in scan.files if item.ext in picked]
        items.sort(key=self._sort_key, reverse=self._sort_desc)
        return items

    def _sort_key(self, item: cleanup.FileItem):
        if self._sort_column == 2:
            return (item.size, item.path.name.lower())
        if self._sort_column == 3:
            return (item.mtime, item.path.name.lower())
        return item.path.name.lower()

    def _on_header_clicked(self, column: int) -> None:
        if column not in (0, 2, 3):
            return
        if column == self._sort_column:
            self._sort_desc = not self._sort_desc
        else:
            self._sort_column = column
            # 大小和修改时间默认大的/新的在前，文件名默认正序
            self._sort_desc = column in (2, 3)
        self._refresh_header_labels()
        self._fill_table()

    def _refresh_header_labels(self) -> None:
        arrows = {0: " ↑", 2: " ↑", 3: " ↑"}
        for column, label in enumerate(COLUMNS):
            text = label
            if column == self._sort_column:
                text = label + (" ↓" if self._sort_desc else " ↑")
            self.table.setHorizontalHeaderItem(column, QTableWidgetItem(text))

    def _fill_table(self) -> None:
        items = self._checked_items()
        self.table.setUpdatesEnabled(False)
        try:
            self.table.setRowCount(0)
            self.table.setRowCount(len(items))
            for row, item in enumerate(items):
                self._add_row(row, item)
        finally:
            self.table.setUpdatesEnabled(True)
        self._update_actions(items)

    def _add_row(self, row: int, item: cleanup.FileItem) -> None:
        name = QTableWidgetItem(item.path.name)
        name.setToolTip(str(item.path))
        # 行里带上完整路径：选中 / 双击时直接认这一行的文件，不怕排序变了对错行
        name.setData(Qt.UserRole, str(item.path))

        kind = QTableWidgetItem(item.type_label)
        kind.setToolTip(item.type_label)

        size = QTableWidgetItem(cleanup.format_size(item.size))
        size.setForeground(COLOR_SIZE)
        size.setToolTip(f"{item.size} 字节")
        size.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)

        modified = QTableWidgetItem(_mtime_text(item.mtime))
        modified.setToolTip(str(item.mtime))

        root = self._scan.root if self._scan else item.path.parent
        try:
            rel = item.path.parent.relative_to(root)
        except ValueError:
            rel = item.path.parent
        folder = "." if str(rel) in {"", "."} else str(rel)
        where = QTableWidgetItem(folder)
        where.setToolTip(str(item.path.parent))
        where.setForeground(self.palette().color(QPalette.Mid))

        for column, cell in enumerate((name, kind, size, modified, where)):
            self.table.setItem(row, column, cell)

    def _update_actions(self, items: list[cleanup.FileItem] | None = None) -> None:
        chosen = self._checked_items() if items is None else items
        count = len(chosen)
        self.delete_btn.setEnabled(not self._busy and count > 0)
        self.trash_btn.setEnabled(not self._busy and count > 0)
        self._update_open_selected()

        scan = self._scan
        if scan is None:
            self.summary.setText("尚未扫描")
            return
        size = sum(item.size for item in chosen)
        if not count:
            self.summary.setText(
                f"目录共 {scan.total} 个文件 · {cleanup.format_size(scan.total_size)}"
                f" · {len(scan.types)} 种类型；勾选类型后这里显示待删清单"
            )
            return
        self.summary.setText(
            f"待处理 {count} 个文件 · {cleanup.format_size(size)}"
            f"（目录共 {scan.total} 个 · {cleanup.format_size(scan.total_size)}）"
        )

    # ------------------------------------------------------------------ 执行

    def _run_delete(self, items: list[cleanup.FileItem], *, to_trash: bool) -> None:
        paths = [item.path for item in items]
        self._set_busy(True)
        self.summary.setText("正在处理…")

        def work() -> cleanup.DeleteResult:
            return cleanup.delete_files(paths, to_trash=to_trash)

        def done(result: cleanup.DeleteResult) -> None:
            self._on_deleted(result)

        self._start_task(work, done)

    def _on_deleted(self, result: cleanup.DeleteResult) -> None:
        self._set_busy(False)
        self.console.write(result.summary(), "ok" if not result.failed else "warn")
        for path, reason in result.failed[:10]:
            self.console.write(f"  失败 {path.name}：{reason}", "error")
        if len(result.failed) > 10:
            self.console.write(f"  ... 其余 {len(result.failed) - 10} 个见日志", "error")
        # 删完重扫一遍：类型数量、总大小、剩余文件都以硬盘为准
        if self._folder() is not None:
            self.scan_all()

    def trash_now(self) -> None:
        """丢回收站：不二次确认（能还原，问了只会让人习惯性点「是」）。"""
        if self._busy:
            return
        items = self._checked_items()
        if not items:
            self.console.write("表格里没有文件，先勾选类型。", "warn")
            return
        self.console.write(
            f"把 {len(items)} 个文件移到回收站（{cleanup.format_size(sum(i.size for i in items))}）",
            "info",
        )
        self._run_delete(items, to_trash=True)

    def delete_now(self) -> None:
        """永久删除：不可逆，必须明确点「永久删除」。"""
        if self._busy:
            return
        items = self._checked_items()
        if not items:
            self.console.write("表格里没有文件，先勾选类型。", "warn")
            return
        if not self._confirm_delete(items):
            self.console.write("已取消，没有删除任何文件。", "info")
            return
        self._run_delete(items, to_trash=False)

    def _confirm_delete(self, items: list[cleanup.FileItem]) -> bool:
        size = cleanup.format_size(sum(item.size for item in items))
        box = QMessageBox(self)
        box.setWindowTitle("确认永久删除")
        box.setIcon(QMessageBox.Warning)
        box.setText(f"将永久删除 {len(items)} 个文件（{size}）。")
        detail = [
            "此操作不可逆：文件不会进回收站，删掉就没了。",
            "",
        ]
        detail.extend(item.path.name for item in items[:SAMPLE_LIMIT])
        if len(items) > SAMPLE_LIMIT:
            detail.append(f"…… 其余 {len(items) - SAMPLE_LIMIT} 个")
        detail.append("")
        detail.append(f"目录：{self._scan.root if self._scan else items[0].path.parent}")
        box.setInformativeText("\n".join(detail))

        delete_btn = box.addButton("永久删除", QMessageBox.DestructiveRole)
        cancel_btn = box.addButton("取消", QMessageBox.RejectRole)
        delete_btn.setToolTip("直接 unlink，不进回收站")
        box.setDefaultButton(cancel_btn)
        box.exec()
        return box.clickedButton() is delete_btn

    def _row_path(self, row: int) -> Path | None:
        cell = self.table.item(row, 0)
        raw = cell.data(Qt.UserRole) if cell is not None else None
        return Path(raw) if raw else None

    def _update_open_selected(self) -> None:
        self.open_selected_btn.setEnabled(
            not self._busy and self.table.currentRow() >= 0
        )

    def reveal_selected(self) -> None:
        """打开表格里选中那一行文件所在的文件夹（只看不删）。"""
        row = self.table.currentRow()
        if row < 0:
            self.console.write("先在表格里选中一行，再打开它所在的目录。", "warn")
            return
        self._reveal_row(row)

    def _reveal_row(self, row: int) -> None:
        path = self._row_path(row)
        if path is None:
            return
        folder = path.parent
        if folder.is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))
            self.console.write(f"打开目录：{folder}", "info")
        else:
            self.console.write(f"目录不存在：{folder}", "warn")
