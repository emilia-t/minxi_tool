"""夜航 · 剪辑台的公共控件：顶栏、图标导航轨、指标条、运行步骤面板等。

这些部件只负责呈现与发信号，不碰业务；业务状态仍由各页面（如 RenameView）持有。
"""

from __future__ import annotations

import html
from typing import Iterable

from PySide6.QtCore import QByteArray, QEvent, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QPainter,
    QPalette,
    QPen,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QStyle,
    QStyleOptionViewItem,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)

from .. import __version__, app as app_mod
from . import theme

# ------------------------------------------------------------------ 图标（24×24 线性图标，取自草稿）
NAV_ICON_BODIES: dict[str, str] = {
    "rename": (
        '<path d="M4 20h4L18.5 9.5a2.1 2.1 0 0 0-3-3L5 17v3Z"/><path d="M13.5 7.5l3 3"/>'
    ),
    "ainame": (
        '<path d="M11 3l1.7 4.8L17.5 9.5l-4.8 1.7L11 16l-1.7-4.8L4.5 9.5l4.8-1.7L11 3Z"/>'
        '<path d="M18.5 14.5l.9 2.4 2.4.9-2.4.9-.9 2.4-.9-2.4-2.4-.9 2.4-.9.9-2.4Z"/>'
    ),
    "split": (
        '<rect x="3.5" y="4.5" width="17" height="15" rx="2"/><path d="M12 4.5v15"/>'
        '<path d="M7 9h2M7 12h2M15 12h2M15 15h2"/>'
    ),
    "subcheck": (
        '<rect x="3" y="5" width="18" height="14" rx="2"/>'
        '<path d="M7 14.5h4M13 9.5h4M13 13h4M7 10h1"/>'
    ),
    "cleanup": (
        '<path d="M4 7h16M9 7V4.5h6V7M6.5 7l.9 12.5h9.2L17.5 7M10 11v5M14 11v5"/>'
    ),
    "anime": '<path d="M12 4v11M7.5 10.5L12 15l4.5-4.5M5 20h14"/>',
    "settings": (
        '<circle cx="12" cy="12" r="3"/>'
        '<path d="M12 3v3M12 18v3M3 12h3M18 12h3M5.6 5.6l2.1 2.1M16.3 16.3l2.1 2.1'
        'M18.4 5.6l-2.1 2.1M7.7 16.3l-2.1 2.1"/>'
    ),
}

# 导航轨里每个工具的小标签
NAV_LABELS: dict[str, str] = {
    "rename": "重命名",
    "ainame": "AI 改名",
    "split": "字幕拆分",
    "subcheck": "字幕检查",
    "cleanup": "文件清理",
    "anime": "番剧下载",
    "settings": "设置",
}

_SVG_CACHE: dict[tuple[str, str], QSvgRenderer] = {}


def nav_renderer(key: str, color: str) -> QSvgRenderer:
    cache_key = (key, color)
    renderer = _SVG_CACHE.get(cache_key)
    if renderer is None:
        body = NAV_ICON_BODIES.get(key, "")
        markup = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
            f'stroke="{color}" stroke-width="1.7" stroke-linecap="round" '
            f'stroke-linejoin="round">{body}</svg>'
        )
        renderer = QSvgRenderer(QByteArray(markup.encode("utf-8")))
        _SVG_CACHE[cache_key] = renderer
    return renderer


# ------------------------------------------------------------------ 小工具


def set_variant(button: QPushButton, variant: str) -> None:
    """给按钮设置样式变体：primary / ghost / danger / dangerSolid。"""
    button.setProperty("variant", variant)
    button.style().unpolish(button)
    button.style().polish(button)


def legend_chip(color: str, text: str) -> QLabel:
    label = QLabel(
        f"<span style='color:{color}; font-size:11px'>●</span>&nbsp;{html.escape(text)}"
    )
    label.setTextFormat(Qt.TextFormat.RichText)
    label.setStyleSheet(f"color: #8498AC; font-size: 11px;")
    label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
    return label


def page_header(title: str, lede: str = "", *, dialog: bool = False) -> QWidget:
    """页面抬头：25px 标题 + 一句说明（对话框用 20px）。"""
    box = QWidget()
    layout = QVBoxLayout(box)
    layout.setContentsMargins(0, 0, 0, 4)
    layout.setSpacing(5)
    label = QLabel(title)
    label.setProperty("role", "dialogTitle" if dialog else "title")
    layout.addWidget(label)
    if lede:
        sub = QLabel(lede)
        sub.setProperty("role", "lede")
        sub.setWordWrap(True)
        layout.addWidget(sub)
    return box


def make_hint(text: str) -> QLabel:
    label = QLabel(text)
    label.setProperty("role", "hint")
    label.setWordWrap(True)
    return label


# ------------------------------------------------------------------ 顶栏


class TopBar(QWidget):
    """48px 顶栏：标志 + 字标 + 面包屑 + 内核状态 + 版本药丸。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("topbar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(48)

        logo = QLabel("m", self)
        logo.setObjectName("logoBadge")
        logo.setFixedSize(24, 24)
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)

        wordmark = QLabel("minxi&nbsp;<span style='font-weight:400; color:#7F93A7'>tool</span>", self)
        wordmark.setObjectName("wordmark")
        wordmark.setTextFormat(Qt.TextFormat.RichText)

        divider = QFrame(self)
        divider.setFixedSize(1, 16)
        divider.setStyleSheet("background: #2A3B4D; border: none;")

        self.crumb = QLabel(self)
        self.crumb.setObjectName("crumb")
        self.crumb.setTextFormat(Qt.TextFormat.RichText)

        kernel = QLabel(
            "<span style='color:#46D3B6'>●</span>&nbsp; 内核就绪", self
        )
        kernel.setObjectName("kernelState")
        kernel.setTextFormat(Qt.TextFormat.RichText)

        self.version = QLabel(f"v{__version__}", self)
        self.version.setObjectName("verPill")

        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 0, 16, 0)
        layout.setSpacing(10)
        layout.addWidget(logo)
        layout.addWidget(wordmark)
        layout.addSpacing(4)
        layout.addWidget(divider)
        layout.addSpacing(4)
        layout.addWidget(self.crumb)
        layout.addStretch(1)
        layout.addWidget(kernel)
        layout.addWidget(self.version)

        self.set_crumb("01", "字幕文件批量重命名")

    def set_crumb(self, index: str, title: str) -> None:
        prefix = f"{html.escape(index)} " if index else ""
        self.crumb.setText(
            "本地工作台&nbsp;&nbsp;/&nbsp;&nbsp;"
            f"<span style='color:#C9D7E4; font-weight:500'>{prefix}{html.escape(title)}</span>"
        )


# ------------------------------------------------------------------ 图标导航轨


class IconRail(QWidget):
    """76px 图标轨：每个工具一个 60×58 的图标 + 短标签，选中项青绿竖条。"""

    chosen = Signal(str)

    WIDTH = 76
    ITEM_W = 60
    ITEM_H = 58
    ITEM_X = 8
    ITEM_GAP = 4
    TOP_PAD = 10
    BOTTOM_PAD = 12

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("rail")
        self.setFixedWidth(self.WIDTH)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)

        self._main: list[tuple[str, str]] = []
        for spec in app_mod.TOOLS:
            if spec.ready and spec.key in NAV_ICON_BODIES:
                self._main.append((spec.key, spec.name))
        self._bottom: list[tuple[str, str]] = []
        for spec in app_mod.SYSTEM_TOOLS:
            if spec.ready and spec.key in NAV_ICON_BODIES:
                self._bottom.append((spec.key, spec.name))

        self._active = self._main[0][0] if self._main else ""
        self._hover: str | None = None
        self._tips: dict[str, str] = {
            spec.key: spec.summary for spec in (*app_mod.TOOLS, *app_mod.SYSTEM_TOOLS)
        }

    # ---- 坐标 ----
    def _main_rect(self, index: int) -> QRectF:
        y = self.TOP_PAD + index * (self.ITEM_H + self.ITEM_GAP)
        return QRectF(self.ITEM_X, y, self.ITEM_W, self.ITEM_H)

    def _bottom_rect(self, index: int) -> QRectF:
        count = len(self._bottom)
        y = self.height() - self.BOTTOM_PAD - (count - index) * (self.ITEM_H + self.ITEM_GAP) + self.ITEM_GAP
        return QRectF(self.ITEM_X, y, self.ITEM_W, self.ITEM_H)

    def _entries(self):
        for index, item in enumerate(self._main):
            yield item[0], self._main_rect(index)
        for index, item in enumerate(self._bottom):
            yield item[0], self._bottom_rect(index)

    def _key_at(self, pos: QPointF) -> str | None:
        for key, rect in self._entries():
            if rect.contains(pos):
                return key
        return None

    # ---- 交互 ----
    def select_key(self, key: str) -> None:
        if key != self._active:
            self._active = key
            self.update()

    def current_key(self) -> str:
        return self._active

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            key = self._key_at(event.position())
            if key:
                self._active = key
                self.update()
                self.chosen.emit(key)
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        key = self._key_at(event.position())
        if key != self._hover:
            self._hover = key
            self.setCursor(
                Qt.CursorShape.PointingHandCursor if key else Qt.CursorShape.ArrowCursor
            )
            self.setToolTip(self._tips.get(key, "") if key else "")
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if self._hover is not None:
            self._hover = None
            self.update()
        super().leaveEvent(event)

    # ---- 绘制 ----
    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.fillRect(self.rect(), QColor(theme.RAIL))
        painter.setPen(QPen(QColor(theme.LINE), 1))
        painter.drawLine(self.width() - 1, 0, self.width() - 1, self.height())

        for key, rect in self._entries():
            self._paint_item(painter, key, rect)
        painter.end()

    def _paint_item(self, painter: QPainter, key: str, rect: QRectF) -> None:
        active = key == self._active
        hover = key == self._hover and not active

        if active:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(70, 211, 182, 28))
            painter.drawRoundedRect(rect, 8, 8)
            painter.setBrush(QColor(theme.TEAL))
            painter.drawRoundedRect(QRectF(0, rect.top() + 14, 3.4, 30), 1.7, 1.7)
        elif hover:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, 10))
            painter.drawRoundedRect(rect, 8, 8)

        color = "#66E1C9" if active else ("#B6C8D8" if hover else "#7F93A7")
        renderer = nav_renderer(key, color)
        icon_rect = QRectF(rect.center().x() - 10.5, rect.top() + 10, 21, 21)
        renderer.render(painter, icon_rect)

        font = theme.ui_font(10, 600 if active else 400)
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.2)
        painter.setFont(font)
        painter.setPen(QColor(color))
        text_rect = QRectF(rect.left(), rect.top() + 35, rect.width(), 15)
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter, NAV_LABELS.get(key, key))


# ------------------------------------------------------------------ 指标条


class MetricStrip(QFrame):
    """顶栏右侧的四格指标：字幕 / 视频 / 已配 / 待定。"""

    def __init__(self, specs: Iterable[tuple[str, str]], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("metricStrip")
        self.setFixedHeight(52)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._values: dict[str, QLabel] = {}
        for index, (key, caption) in enumerate(specs):
            if index:
                divider = QFrame(self)
                divider.setObjectName("metricDiv")
                divider.setFixedWidth(1)
                layout.addWidget(divider)
            cell = QWidget(self)
            cell.setMinimumWidth(64)
            column = QVBoxLayout(cell)
            column.setContentsMargins(14, 0, 14, 0)
            column.setSpacing(2)
            column.addStretch(1)
            label = QLabel(caption, cell)
            label.setObjectName("metricLabel")
            value = QLabel("—", cell)
            value.setObjectName("metricValue")
            column.addWidget(label)
            column.addWidget(value)
            column.addStretch(1)
            layout.addWidget(cell)
            self._values[key] = value

    def set_value(self, key: str, text: str, tone: str = "") -> None:
        label = self._values.get(key)
        if label is None:
            return
        label.setText(text)
        colors = {
            "ok": theme.TEAL,
            "wait": theme.AMBER,
            "dim": "#8A9EB2",
        }
        color = colors.get(tone, "#E1EBF4")
        label.setStyleSheet(f"color: {color};")


# ------------------------------------------------------------------ 目录字段


class FieldBox(QFrame):
    """带右侧「浏览…」块的输入框外壳；聚焦时整圈描边变青。"""

    def __init__(
        self,
        edit: QLineEdit,
        button: QPushButton,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("field")
        self.setFixedHeight(36)
        self._edit = edit
        edit.setParent(self)
        edit.setObjectName("pathEdit")
        button.setParent(self)
        button.setObjectName("browseBtn")
        button.setFixedWidth(58)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(edit, 1)
        layout.addWidget(button, 0)
        edit.installEventFilter(self)

    def eventFilter(self, obj, event):  # noqa: N802 - Qt 命名
        if obj is self._edit:
            if event.type() == QEvent.Type.FocusIn:
                self._set_focused(True)
            elif event.type() == QEvent.Type.FocusOut:
                self._set_focused(False)
        return super().eventFilter(obj, event)

    def _set_focused(self, focused: bool) -> None:
        self.setProperty("focused", "true" if focused else "false")
        self.style().unpolish(self)
        self.style().polish(self)


# ------------------------------------------------------------------ 运行步骤面板

STEP_TONES: dict[str, tuple[str, str, str, str, str]] = {
    # tone: (图标字符, 图标字色, 图标描边, 图标底色, 右侧标签色)
    "done": ("✓", theme.TEAL, "rgba(70,211,182,0.35)", "rgba(70,211,182,0.09)", "#6E9E93"),
    "attention": ("!", theme.AMBER, "rgba(242,182,90,0.4)", "rgba(242,182,90,0.09)", theme.AMBER),
    "idle": ("→", "#63778A", "#2A3B4D", "transparent", "#8A9DB0"),
    "running": ("…", theme.BLUE, "rgba(127,176,255,0.4)", "rgba(127,176,255,0.09)", theme.BLUE),
}


class StepCard(QFrame):
    """一条运行步骤：圆形状态图标 + 粗体标题 + 灰色细节 + 右对齐标签。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("stepCard")
        self.setFixedHeight(40)

        self.icon = QLabel("→", self)
        self.icon.setFixedSize(18, 18)
        self.icon.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.label = QLabel("", self)
        self.label.setObjectName("stepLabel")
        self.label.setTextFormat(Qt.TextFormat.RichText)
        self.label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.label.setMinimumWidth(0)

        self.tag = QLabel("", self)
        self.tag.setObjectName("stepTag")
        self.tag.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.tag.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 0, 10, 0)
        layout.setSpacing(8)
        layout.addWidget(self.icon)
        layout.addWidget(self.label, 1)
        layout.addWidget(self.tag, 0)

        self.update_step("", "", "idle", "")

    def update_step(self, title: str, detail: str = "", tone: str = "idle", tag: str = "") -> None:
        glyph, ink, border, fill, tag_color = STEP_TONES.get(tone, STEP_TONES["idle"])
        self.icon.setText(glyph)
        self.icon.setStyleSheet(
            "QLabel {"
            f" color: {ink}; border: 1px solid {border}; background: {fill};"
            " border-radius: 9px; font-size: 10px; font-weight: 700;"
            "}"
        )
        detail_html = (
            f" <span style='color:#8A9EB2'>{html.escape(detail)}</span>" if detail else ""
        )
        self.label.setText(
            f"<b style='color:#E8F0F6'>{html.escape(title)}</b>{detail_html}"
        )
        self.label.setToolTip(f"{title} {detail}".strip())
        self.tag.setText(tag)
        self.tag.setStyleSheet(f"color: {tag_color};")


class RunPanel(QWidget):
    """右侧终端下方的「本次运行」：五步流程或单步概览。"""

    TIP_DEFAULT = (
        "每个按钮都会生成一条等价命令，回显在终端里。"
        "执行改名会先询问：删除原字幕（移动），还是保留原字幕（复制）。"
    )

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("runPane")

        self.title = QLabel("本次运行 / RUN", self)
        self.title.setObjectName("runTitle")
        self.title.setFont(theme.ui_font(10.5, 600, mono=True, spacing=1.3))
        self.note = QLabel("只读预演，尚未落盘", self)
        self.note.setObjectName("runNote")

        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(8)
        title_row.addWidget(self.title)
        title_row.addStretch(1)
        title_row.addWidget(self.note)

        self._cards: list[StepCard] = []
        self._steps_layout = QVBoxLayout()
        self._steps_layout.setContentsMargins(0, 0, 0, 0)
        self._steps_layout.setSpacing(7)

        self.tip = QLabel(self.TIP_DEFAULT, self)
        self.tip.setObjectName("dockTip")
        self.tip.setWordWrap(True)
        self.tip.setTextFormat(Qt.TextFormat.PlainText)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 12)
        layout.setSpacing(0)
        layout.addLayout(title_row)
        layout.addSpacing(10)
        layout.addLayout(self._steps_layout)
        layout.addStretch(1)
        layout.addWidget(self.tip)

    def _ensure_cards(self, count: int) -> None:
        while len(self._cards) < count:
            card = StepCard(self)
            self._cards.append(card)
            self._steps_layout.addWidget(card)
        while len(self._cards) > count:
            card = self._cards.pop()
            self._steps_layout.removeWidget(card)
            card.setParent(None)
            card.deleteLater()

    def set_state(self, state: dict) -> None:
        steps = state.get("steps", [])
        note = state.get("note", "")
        self.note.setText(note)
        self._ensure_cards(len(steps))
        for card, spec in zip(self._cards, steps):
            card.update_step(
                spec.get("title", ""),
                spec.get("detail", ""),
                spec.get("tone", "idle"),
                spec.get("tag", ""),
            )
        if state.get("tip"):
            self.tip.setText(state["tip"])
        else:
            self.tip.setText(self.TIP_DEFAULT)

    def set_overview(self, title: str, detail: str = "等待操作") -> None:
        self.set_state(
            {
                "note": "当前工具",
                "steps": [
                    {"title": title, "detail": detail, "tone": "idle", "tag": "就绪"},
                ],
            }
        )


# ------------------------------------------------------------------ 表格状态列委托


class StatusDelegate(QStyledItemDelegate):
    """状态列：左侧 2×13 色条 + 半粗体文字（规则 / AI / 待定 / 已改名）。"""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""
        style = opt.widget.style() if opt.widget is not None else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)

        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        color = index.data(Qt.ItemDataRole.ForegroundRole)
        if not isinstance(color, QColor):
            color = opt.palette.color(QPalette.ColorRole.Text)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        center_y = opt.rect.center().y() + 0.5
        if text:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            painter.drawRoundedRect(QRectF(opt.rect.left() + 12, center_y - 6.5, 2, 13), 1, 1)

        font = theme.ui_font(12, 600)
        painter.setFont(font)
        painter.setPen(color)
        text_rect = opt.rect.adjusted(21, 0, -8, 0)
        painter.drawText(
            text_rect,
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            text,
        )
        painter.restore()
