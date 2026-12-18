"""顶栏里的播放标签页条：切换 / 关闭多个常驻的播放页面。

每个标签代表一个独立的 ``PlayerView``：左侧播放状态图标（播放 / 暂停 / 加载 /
出错）、中间可省略的标题、右侧关闭叉。标签用自绘胶囊呈现——当前可见的播放页
青绿描边加浅青底，其余保持低饱和；标签太多时等比压缩并在内部横向滚动（滚轮），
始终保证当前标签完整可见。
"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QMenu, QWidget

from . import theme

TAB_HEIGHT = 28
TAB_Y = 6
BAR_INSET = 4
BAR_PAD = 3
TAB_GAP = 4
MIN_TAB_W = 86
MAX_TAB_W = 212
ICON_SIZE = 14.0
CLOSE_SIZE = 16.0


@dataclass
class PlayerTab:
    tab_id: str
    title: str
    tooltip: str = ""
    state: str = "idle"


class PlayerTabsBar(QWidget):
    """顶栏中部的播放标签组。没有标签时收起成一个灵活占位，不画边框。"""

    activated = Signal(str)
    close_requested = Signal(str)
    close_others_requested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("playerTabs")
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, False)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMinimumWidth(220)
        self.setFixedHeight(40)
        self._tabs: list[PlayerTab] = []
        self._active_id: str | None = None
        self._hover_id: str | None = None
        self._hover_close = False
        self._scroll = 0.0
        self._layout_cache: list[tuple[PlayerTab, QRectF, QRectF]] = []

    # ------------------------------------------------------------------ 数据

    def tab_ids(self) -> list[str]:
        return [tab.tab_id for tab in self._tabs]

    def count(self) -> int:
        return len(self._tabs)

    def active_id(self) -> str | None:
        return self._active_id

    def add_tab(
        self, tab_id: str, title: str, *, tooltip: str = "", state: str = "idle"
    ) -> None:
        existing = self._find(tab_id)
        if existing is not None:
            existing.title = title
            existing.tooltip = tooltip
            existing.state = state
        else:
            self._tabs.append(
                PlayerTab(tab_id=tab_id, title=title, tooltip=tooltip, state=state)
            )
            self._active_id = tab_id
        self._clamp_scroll()
        self._ensure_visible(tab_id)
        self.update()

    def update_tab(
        self,
        tab_id: str,
        *,
        title: str | None = None,
        tooltip: str | None = None,
        state: str | None = None,
    ) -> None:
        tab = self._find(tab_id)
        if tab is None:
            return
        changed = False
        if title is not None and title != tab.title:
            tab.title = title
            changed = True
        if tooltip is not None and tooltip != tab.tooltip:
            tab.tooltip = tooltip
            changed = True
        if state is not None and state != tab.state:
            tab.state = state
            changed = True
        if changed:
            self._clamp_scroll()
            if self._active_id == tab_id:
                self._ensure_visible(tab_id)
            self.update()

    def remove_tab(self, tab_id: str) -> None:
        before = len(self._tabs)
        self._tabs = [tab for tab in self._tabs if tab.tab_id != tab_id]
        if len(self._tabs) == before:
            return
        if self._active_id == tab_id:
            self._active_id = None
        if self._hover_id == tab_id:
            self._hover_id = None
            self._hover_close = False
        self._clamp_scroll()
        self._ensure_active_visible()
        self.update()

    def set_active(self, tab_id: str | None) -> None:
        if tab_id is not None and self._find(tab_id) is None:
            tab_id = None
        if tab_id == self._active_id:
            return
        self._active_id = tab_id
        if tab_id is not None:
            self._ensure_visible(tab_id)
        self.update()

    def refresh_theme(self) -> None:
        self.update()

    def _find(self, tab_id: str) -> PlayerTab | None:
        for tab in self._tabs:
            if tab.tab_id == tab_id:
                return tab
        return None

    # ------------------------------------------------------------------ 几何

    def _bar_rect(self) -> QRectF:
        return QRectF(BAR_INSET, BAR_INSET, max(1.0, self.width() - 2 * BAR_INSET), self.height() - 2 * BAR_INSET)

    def _inner_rect(self) -> QRectF:
        bar = self._bar_rect()
        return bar.adjusted(BAR_PAD, BAR_PAD, -BAR_PAD, -BAR_PAD)

    def _title_font(self, active: bool):
        return theme.ui_font(11.5, 600 if active else 500)

    def _preferred_width(self, tab: PlayerTab) -> float:
        fm = QFontMetrics(self._title_font(False))
        text_w = fm.horizontalAdvance(tab.title)
        # 左内边距 + 图标 + 间距 + 文本 + 间距 + 关闭叉 + 右内边距
        width = 10.0 + ICON_SIZE + 7.0 + text_w + 8.0 + CLOSE_SIZE + 6.0
        return float(max(MIN_TAB_W, min(MAX_TAB_W, int(round(width)))))

    def _tab_widths(self, available: float) -> list[float]:
        if not self._tabs:
            return []
        preferred = [self._preferred_width(tab) for tab in self._tabs]
        gaps = TAB_GAP * max(0, len(self._tabs) - 1)
        usable = max(40.0, available - gaps)
        total = sum(preferred)
        if total <= usable:
            return preferred
        # 所有标签一起等比收缩，直到最小宽度；再放不下就横向滚动
        scale = usable / total if total > 0 else 1.0
        return [max(float(MIN_TAB_W), round(width * scale, 1)) for width in preferred]

    def _recompute_layout(self) -> None:
        inner = self._inner_rect()
        widths = self._tab_widths(inner.width())
        x = inner.left() - self._scroll
        y = inner.top() + (inner.height() - TAB_HEIGHT) / 2.0
        cache: list[tuple[PlayerTab, QRectF, QRectF]] = []
        for tab, width in zip(self._tabs, widths):
            rect = QRectF(x, y, width, TAB_HEIGHT)
            close = QRectF(
                rect.right() - 6.0 - CLOSE_SIZE,
                rect.center().y() - CLOSE_SIZE / 2.0,
                CLOSE_SIZE,
                CLOSE_SIZE,
            )
            cache.append((tab, rect, close))
            x += width + TAB_GAP
        self._layout_cache = cache

    def _content_width(self) -> float:
        widths = self._tab_widths(self._inner_rect().width())
        if not widths:
            return 0.0
        return sum(widths) + TAB_GAP * (len(widths) - 1)

    def _max_scroll(self) -> float:
        inner = self._inner_rect()
        return max(0.0, self._content_width() - inner.width())

    def _clamp_scroll(self) -> None:
        self._scroll = max(0.0, min(self._max_scroll(), self._scroll))

    def _ensure_visible(self, tab_id: str) -> None:
        self._recompute_layout()
        inner = self._inner_rect()
        for tab, rect, _close in self._layout_cache:
            if tab.tab_id != tab_id:
                continue
            target = self._scroll
            if rect.left() < inner.left():
                target = self._scroll + (rect.left() - inner.left())
            elif rect.right() > inner.right():
                target = self._scroll + (rect.right() - inner.right())
            self._scroll = max(0.0, min(self._max_scroll(), target))
            self._recompute_layout()
            return

    def _ensure_active_visible(self) -> None:
        if self._active_id:
            self._ensure_visible(self._active_id)

    def _hit(self, pos: QPointF) -> tuple[PlayerTab | None, bool]:
        self._recompute_layout()
        inner = self._inner_rect()
        if not inner.contains(pos):
            return None, False
        for tab, rect, close in self._layout_cache:
            if rect.contains(pos):
                return tab, close.contains(pos)
        return None, False

    # ------------------------------------------------------------------ 交互

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if self._hover_id is not None or self._hover_close:
            self._hover_id = None
            self._hover_close = False
            self.update()
        super().leaveEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        tab, over_close = self._hit(event.position())
        hover_id = tab.tab_id if tab is not None else None
        changed = hover_id != self._hover_id or over_close != self._hover_close
        self._hover_id = hover_id
        self._hover_close = bool(over_close and hover_id is not None)
        if changed:
            self.update()
        if tab is not None:
            labels = {
                "playing": "正在播放",
                "paused": "已暂停",
                "loading": "加载中",
                "error": "播放出错",
            }
            status = labels.get(tab.state, "已停止")
            self.setToolTip(tab.tooltip or f"{tab.title}\n{status}  点击切换 / 点 × 关闭")
        else:
            self.setToolTip("")
        self.setCursor(
            Qt.CursorShape.PointingHandCursor
            if tab is not None
            else Qt.CursorShape.ArrowCursor
        )
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            tab, over_close = self._hit(event.position())
            if tab is not None:
                if over_close:
                    self.close_requested.emit(tab.tab_id)
                else:
                    self.activated.emit(tab.tab_id)
                event.accept()
                return
        elif event.button() == Qt.MouseButton.MiddleButton:
            tab, _over_close = self._hit(event.position())
            if tab is not None:
                self.close_requested.emit(tab.tab_id)
                event.accept()
                return
        elif event.button() == Qt.MouseButton.RightButton:
            tab, _over_close = self._hit(event.position())
            if tab is not None:
                self._show_menu(tab.tab_id, event.globalPosition().toPoint())
                event.accept()
                return
        super().mousePressEvent(event)

    def _show_menu(self, tab_id: str, global_pos) -> None:
        menu = QMenu(self)
        close_action = menu.addAction("关闭此播放页")
        others_action = menu.addAction("关闭其他播放页")
        chosen = menu.exec(global_pos)
        if chosen is close_action:
            self.close_requested.emit(tab_id)
        elif chosen is others_action:
            self.close_others_requested.emit(tab_id)

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if self._max_scroll() <= 0.0:
            event.ignore()
            return
        delta = event.angleDelta().y() or event.pixelDelta().y()
        if not delta:
            event.ignore()
            return
        self._scroll = max(
            0.0, min(self._max_scroll(), self._scroll - delta / 120.0 * 56.0)
        )
        self.update()
        event.accept()

    # ------------------------------------------------------------------ 绘制

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if not self._tabs:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        bar = self._bar_rect()
        painter.setPen(QPen(theme.qc("TOP_TABS_LINE"), 1.0))
        painter.setBrush(theme.qc("TOP_TABS_BG"))
        painter.drawRoundedRect(bar.adjusted(0.5, 0.5, -0.5, -0.5), 10.0, 10.0)

        self._recompute_layout()
        painter.save()
        painter.setClipRect(self._inner_rect())
        for tab, rect, close in self._layout_cache:
            self._paint_tab(painter, tab, rect, close)
        painter.restore()
        painter.end()

    def _paint_tab(
        self, painter: QPainter, tab: PlayerTab, rect: QRectF, close: QRectF
    ) -> None:
        active = tab.tab_id == self._active_id
        hovered = tab.tab_id == self._hover_id
        radius = rect.height() / 2.0 - 1.0

        if active:
            painter.setPen(QPen(theme.qc("TOP_TAB_ACTIVE_LINE"), 1.2))
            painter.setBrush(theme.qc("TOP_TAB_ACTIVE_BG"))
            painter.drawRoundedRect(rect.adjusted(0.6, 0.6, -0.6, -0.6), radius, radius)
        elif hovered:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(theme.qc("TOP_TAB_IDLE_HOVER_BG"))
            painter.drawRoundedRect(rect, radius, radius)

        # 左侧状态图标
        icon_rect = QRectF(
            rect.left() + 10.0,
            rect.center().y() - ICON_SIZE / 2.0,
            ICON_SIZE,
            ICON_SIZE,
        )
        self._paint_state_icon(painter, tab.state, icon_rect)

        # 标题（截断到关闭叉之前）
        text_left = icon_rect.right() + 7.0
        text_right = close.left() - 5.0
        text_rect = QRectF(text_left, rect.top(), max(1.0, text_right - text_left), rect.height())
        font = self._title_font(active)
        painter.setFont(font)
        color = theme.qc("TOP_TAB_ACTIVE_TEXT" if active else "TOP_TAB_IDLE_TEXT")
        if not active and not hovered:
            color.setAlpha(225)
        painter.setPen(color)
        fm = QFontMetrics(font)
        title = fm.elidedText(tab.title, Qt.TextElideMode.ElideRight, int(text_rect.width()))
        painter.drawText(
            text_rect,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            title,
        )

        # 关闭叉
        close_hover = hovered and self._hover_close
        if close_hover:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(theme.qc("TOP_TAB_CLOSE_HOVER_BG"))
            painter.drawRoundedRect(close, 4.5, 4.5)
        line_color = theme.qc("TOP_TAB_CLOSE_HOVER" if close_hover else "TOP_TAB_CLOSE")
        if not active and not hovered and not close_hover:
            line_color.setAlpha(165)
        pen = QPen(line_color, 1.45)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        cx, cy = close.center().x(), close.center().y()
        arm = 3.4
        painter.drawLine(QPointF(cx - arm, cy - arm), QPointF(cx + arm, cy + arm))
        painter.drawLine(QPointF(cx + arm, cy - arm), QPointF(cx - arm, cy + arm))

    def _paint_state_icon(self, painter: QPainter, state: str, rect: QRectF) -> None:
        painter.save()
        color_key = {
            "playing": "TOP_TAB_ICON_PLAYING",
            "paused": "TOP_TAB_ICON_PAUSED",
            "loading": "TOP_TAB_ICON_IDLE",
            "error": "TOP_TAB_ICON_ERROR",
        }.get(state, "TOP_TAB_ICON_IDLE")
        color = theme.qc(color_key)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        cx, cy = rect.center().x(), rect.center().y()
        if state == "playing":
            # 小圆底 + 白色播放三角：一眼看出正在播放
            painter.setBrush(color)
            painter.drawEllipse(rect.adjusted(1.0, 1.0, -1.0, -1.0))
            ink = theme.qc("TEAL_INK")
            painter.setBrush(ink)
            tri = [
                QPointF(cx - 2.3, cy - 3.4),
                QPointF(cx + 3.4, cy),
                QPointF(cx - 2.3, cy + 3.4),
            ]
            painter.drawPolygon(QPolygonF(tri))
        elif state == "paused":
            painter.drawRoundedRect(QRectF(cx - 3.8, cy - 4.2, 2.8, 8.4), 1.0, 1.0)
            painter.drawRoundedRect(QRectF(cx + 1.0, cy - 4.2, 2.8, 8.4), 1.0, 1.0)
        elif state == "loading":
            pen = QPen(color, 1.6)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawArc(rect.adjusted(2.0, 2.0, -2.0, -2.0), 30 * 16, 260 * 16)
        elif state == "error":
            pen = QPen(color, 1.6)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawLine(QPointF(cx, cy - 4.0), QPointF(cx, cy + 1.0))
            painter.drawPoint(QPointF(cx, cy + 3.8))
        else:
            # 停止 / 待播：空心播放三角
            pen = QPen(color, 1.5)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            tri = [
                QPointF(cx - 2.8, cy - 3.8),
                QPointF(cx + 3.8, cy),
                QPointF(cx - 2.8, cy + 3.8),
            ]
            painter.drawPolygon(QPolygonF(tri))
        painter.restore()

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        return QSize(420, 40)
