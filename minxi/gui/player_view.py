"""内置视频播放器：播放 MP4 / MKV，自动挂载视频同目录的同名字幕并叠加显示。

播放用 QtMultimedia（PySide6 自带 FFmpeg 后端，MP4 / MKV 都能解），画面通过
``QGraphicsVideoItem`` 呈现在自绘画布里；字幕由 ``core.player`` 解析成统一毫秒
时间轴，画布上方覆盖一层透明 ``SubtitleOverlay`` 按 ``QMediaPlayer.position()``
绘制。没有 QtMultimedia 的环境会退化成提示页，不影响其它工具启动。
"""

from __future__ import annotations

import html
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSizeF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QColor,
    QFontMetrics,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QGraphicsScene,
    QGraphicsView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QSlider,
    QStyle,
    QStyleOptionSlider,
    QVBoxLayout,
    QWidget,
)

from ..core import config as config_mod
from ..core import player as player_mod
from . import theme
from .console import ConsoleWidget
from .widgets import NoWheelComboBox, page_header, set_variant

try:  # 播放器是可选的 QtMultimedia 模块，缺了也要能打开主界面
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
    from PySide6.QtMultimediaWidgets import QGraphicsVideoItem

    _MULTIMEDIA_ERROR = ""
except Exception as exc:  # noqa: BLE001 - 缺模块或 DLL 缺失都走降级页
    QAudioOutput = None  # type: ignore[assignment]
    QMediaPlayer = None  # type: ignore[assignment]
    QGraphicsVideoItem = None  # type: ignore[assignment]
    _MULTIMEDIA_ERROR = f"{type(exc).__name__}: {exc}"

SPEEDS: tuple[tuple[str, float], ...] = (
    ("0.5x", 0.5),
    ("0.75x", 0.75),
    ("1.0x", 1.0),
    ("1.25x", 1.25),
    ("1.5x", 1.5),
    ("2.0x", 2.0),
)
POLL_MS = 50
STATUS_TOKENS = {
    "muted": "MUTED_INK",
    "ok": "OK_INK",
    "warn": "WARN_INK",
    "error": "ERROR_INK",
}


class SubtitleOverlay(QWidget):
    """覆盖在视频上的透明字幕层：白字黑描边，按视频实际显示区域底部居中。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self._text = ""
        self._video_rect = QRectF()
        self._placeholder = True
        self._placeholder_title = "打开 MP4 / MKV 视频开始播放"
        self._placeholder_sub = "点「浏览…」选择文件，或把视频拖进窗口；同名字幕会自动挂载"

    def set_text(self, text: str) -> None:
        text = text or ""
        if text != self._text:
            self._text = text
            self.update()

    def set_video_rect(self, rect: QRectF) -> None:
        if rect != self._video_rect:
            self._video_rect = QRectF(rect)
            self.update()

    def set_placeholder(self, visible: bool, title: str = "", sub: str = "") -> None:
        self._placeholder = bool(visible)
        if title:
            self._placeholder_title = title
        if sub:
            self._placeholder_sub = sub
        self.update()

    @staticmethod
    def _wrap(line: str, fm: QFontMetrics, max_width: float) -> list[str]:
        if fm.horizontalAdvance(line) <= max_width:
            return [line]
        out: list[str] = []
        current = ""
        for char in line:
            candidate = current + char
            if current and fm.horizontalAdvance(candidate) > max_width:
                # 英文尽量在空格处折行，中文直接逐字折
                cut = current.rfind(" ")
                if 0 < cut < len(current) - 1:
                    out.append(current[:cut].rstrip())
                    current = current[cut + 1 :] + char
                else:
                    out.append(current.rstrip())
                    current = char.lstrip()
            else:
                current = candidate
        if current.strip():
            out.append(current.strip())
        return out or [line]

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing
        )
        viewport = QRectF(self.rect())
        if self._placeholder:
            self._paint_placeholder(painter, viewport)
            painter.end()
            return
        if not self._text:
            painter.end()
            return

        rect = self._video_rect
        if rect.width() <= 20 or rect.height() <= 20:
            rect = viewport
        bottom = rect.bottom() - max(10.0, rect.height() * 0.045)
        max_width = max(60.0, rect.width() * 0.90)
        font_px = int(round(max(16, min(56, rect.height() * 0.052))))
        font = theme.ui_font(font_px, 600)
        fm = QFontMetrics(font)
        lines: list[str] = []
        for paragraph in self._text.split("\n"):
            if paragraph.strip():
                lines.extend(self._wrap(paragraph.strip(), fm, max_width))
        if not lines:
            painter.end()
            return

        line_gap = max(2.0, font_px * 0.16)
        line_height = fm.height()
        total_height = len(lines) * line_height + (len(lines) - 1) * line_gap
        top = max(rect.top() + 4, bottom - total_height)

        path = QPainterPath()
        y = top
        for line in lines:
            width = fm.horizontalAdvance(line)
            x = rect.center().x() - width / 2.0
            path.addText(QPointF(x, y + fm.ascent()), font, line)
            y += line_height + line_gap

        outline = QPen(
            QColor(0, 0, 0, 235),
            max(3.0, font_px * 0.13),
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
        painter.strokePath(path, outline)
        painter.fillPath(path, QColor("#F7FAFC"))
        painter.end()

    def _paint_placeholder(self, painter: QPainter, rect: QRectF) -> None:
        # 视频画布固定黑底，占位文案不跟随主题翻成深色，否则白昼模式下看不清
        center = rect.center()
        badge_r = 27.0
        badge = QRectF(
            center.x() - badge_r, center.y() - badge_r - 52, badge_r * 2, badge_r * 2
        )
        painter.setPen(QPen(QColor(255, 255, 255, 56), 1.4))
        painter.setBrush(QColor("#111C26"))
        painter.drawEllipse(badge)
        triangle = QPainterPath()
        tx = center.x() + 2.0
        ty = badge.center().y()
        triangle.moveTo(tx - 7.0, ty - 10.0)
        triangle.lineTo(tx + 10.0, ty)
        triangle.lineTo(tx - 7.0, ty + 10.0)
        triangle.closeSubpath()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#46D3B6"))
        painter.drawPath(triangle)

        title_font = theme.ui_font(16, 600)
        sub_font = theme.ui_font(12, 400)
        painter.setFont(title_font)
        painter.setPen(QColor("#F1F6FB"))
        title_rect = QRectF(
            rect.left() + 12, badge.bottom() + 16, rect.width() - 24, 28
        )
        painter.drawText(
            title_rect,
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
            self._placeholder_title,
        )
        painter.setFont(sub_font)
        painter.setPen(QColor("#93A7BA"))
        sub_rect = QRectF(rect.left() + 16, title_rect.bottom() + 2, rect.width() - 32, 40)
        painter.drawText(
            sub_rect,
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop
            | Qt.TextFlag.TextWordWrap,
            self._placeholder_sub,
        )


class VideoCanvas(QGraphicsView):
    """视频画布：黑底 + QGraphicsVideoItem 等比居中 + 字幕覆盖层。"""

    native_size_changed = Signal(int, int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("videoCanvas")
        self.scene = QGraphicsScene(self)
        self.setScene(self.scene)
        self.video_item = None
        if QGraphicsVideoItem is not None:
            self.video_item = QGraphicsVideoItem()
            self.video_item.setAspectRatioMode(Qt.AspectRatioMode.KeepAspectRatio)
            self.video_item.setSize(QSizeF(1280, 720))
            self.video_item.setPos(0, 0)
            self.scene.addItem(self.video_item)
            self.video_item.nativeSizeChanged.connect(self._on_native_size)
        self.scene.setSceneRect(0, 0, 1280, 720)

        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setBackgroundBrush(QColor("#000000"))
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
        )
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.FullViewportUpdate)
        self.setStyleSheet(
            "QGraphicsView#videoCanvas { background: #000000; border: none; "
            "border-radius: 8px; }"
        )
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumSize(300, 180)

        self.overlay = SubtitleOverlay(self.viewport())
        self.overlay.setGeometry(self.viewport().rect())
        self.overlay.raise_()
        self._has_video = False
        self._fit()

    # ---- 视频项尺寸 / 布局 ----
    def _on_native_size(self, size: QSizeF) -> None:
        if size.width() <= 0 or size.height() <= 0:
            return
        if self.video_item is not None:
            self.video_item.setSize(size)
            self.video_item.setPos(0, 0)
        self.scene.setSceneRect(0, 0, size.width(), size.height())
        self._fit()
        self.native_size_changed.emit(int(size.width()), int(size.height()))

    def _fit(self) -> None:
        rect = self.scene.sceneRect()
        if rect.width() > 0 and rect.height() > 0:
            self.fitInView(rect, Qt.AspectRatioMode.KeepAspectRatio)
        self._sync_overlay()

    def _sync_overlay(self) -> None:
        viewport = self.viewport().rect()
        self.overlay.setGeometry(viewport)
        if self.video_item is not None and self._has_video:
            mapped = self.mapFromScene(self.video_item.sceneBoundingRect()).boundingRect()
            self.overlay.set_video_rect(QRectF(mapped.intersected(viewport)))
        else:
            self.overlay.set_video_rect(QRectF(viewport))
        self.overlay.raise_()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._fit()

    def prepare_video(self) -> None:
        """开始加载视频：收起占位提示，露出视频项。"""
        self._has_video = True
        if self.video_item is not None:
            self.video_item.setVisible(True)
        self.overlay.set_placeholder(False)
        self.overlay.set_text("")
        self.scene.setSceneRect(0, 0, 1280, 720)
        if self.video_item is not None:
            self.video_item.setSize(QSizeF(1280, 720))
        self._fit()

    def show_placeholder(self) -> None:
        self._has_video = False
        if self.video_item is not None:
            self.video_item.setVisible(False)
        self.overlay.set_placeholder(True)
        self.overlay.set_text("")
        self._sync_overlay()

    def refresh_theme(self) -> None:
        self.overlay.update()


class SeekSlider(QSlider):
    """支持点哪跳哪的进度条：按下/拖动只预览，松开时发出跳转请求。"""

    seek_requested = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.setObjectName("seekSlider")
        self.setRange(0, 0)
        self.setSingleStep(1000)
        self.setPageStep(10000)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(22)
        self._dragging_click = False

    def _groove_rect(self) -> QRectF:
        option = QStyleOptionSlider()
        self.initStyleOption(option)
        rect = self.style().subControlRect(
            QStyle.ComplexControl.CC_Slider,
            option,
            QStyle.SubControl.SC_SliderGroove,
            self,
        )
        return QRectF(rect)

    def _value_at(self, x: float) -> int:
        groove = self._groove_rect()
        span = max(1.0, groove.width())
        ratio = (x - groove.left()) / span
        ratio = max(0.0, min(1.0, ratio))
        return int(
            round(self.minimum() + ratio * (self.maximum() - self.minimum()))
        )

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self.maximum() > self.minimum()
            and self.isEnabled()
        ):
            self._dragging_click = True
            self.setSliderDown(True)
            self.setValue(self._value_at(event.position().x()))
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if self._dragging_click:
            self.setValue(self._value_at(event.position().x()))
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if self._dragging_click and event.button() == Qt.MouseButton.LeftButton:
            self._dragging_click = False
            self.setValue(self._value_at(event.position().x()))
            self.setSliderDown(False)
            self.seek_requested.emit(self.value())
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        before = self.value()
        super().keyPressEvent(event)
        if self.value() != before:
            self.seek_requested.emit(self.value())


class PlayerView(QWidget):
    """「视频播放器」工具页。"""

    def __init__(
        self,
        console: ConsoleWidget,
        cfg: config_mod.Config,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("page")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAcceptDrops(True)
        self.console = console
        self.cfg = cfg
        self._available = QMediaPlayer is not None
        self._video_path: Path | None = None
        self._sub_paths: list[Path] = []
        self._track: player_mod.SubtitleTrack | None = None
        self._duration_ms = 0
        self._video_size: tuple[int, int] = (0, 0)
        self._last_dir = ""
        self._updating_slider = False
        self._sub_status_text = ""
        self._sub_status_tone = "muted"

        # ---- 视频路径行 ----
        self.path_edit = QLineEdit(self)
        self.path_edit.setPlaceholderText("选择或拖入 MP4 / MKV 视频文件，回车加载")
        self.path_edit.setClearButtonEnabled(True)
        self.path_edit.returnPressed.connect(self.load_from_edit)

        self.browse_btn = QPushButton("浏览…", self)
        self.browse_btn.setToolTip("选择要播放的 MP4 / MKV 视频（也会自动查找同名字幕）")
        self.browse_btn.clicked.connect(self.browse)

        self.load_btn = QPushButton("加载播放", self)
        self.load_btn.setToolTip("加载路径框里的视频并开始播放")
        self.load_btn.clicked.connect(self.load_from_edit)

        path_row = QHBoxLayout()
        path_row.setSpacing(8)
        path_row.addWidget(QLabel("视频", self))
        path_row.addWidget(self.path_edit, 1)
        path_row.addWidget(self.browse_btn)
        path_row.addWidget(self.load_btn)

        # ---- 信息与字幕状态 ----
        self.info_label = QLabel("尚未打开视频", self)
        self.info_label.setProperty("role", "hint")
        self.info_label.setWordWrap(False)

        self.sub_status = QLabel(self)
        self.sub_status.setProperty("role", "hint")
        self.sub_status.setTextFormat(Qt.TextFormat.RichText)
        self.sub_status.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self.sub_status.setMaximumWidth(440)
        self._set_sub_status("同名字幕：未检测", "muted")

        info_row = QHBoxLayout()
        info_row.setSpacing(10)
        info_row.addWidget(self.info_label, 1)
        info_row.addWidget(self.sub_status, 0)

        # ---- 画布 ----
        self.video = VideoCanvas(self)
        self.video.native_size_changed.connect(self._on_video_size_changed)

        # ---- 播放控件第一行：播放 / 停止 / 进度 / 时间 ----
        self.play_btn = QPushButton("播放", self)
        self.play_btn.setToolTip("播放 / 暂停（没有视频时会打开文件选择框）")
        self.play_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.play_btn.clicked.connect(self.play_pause)
        set_variant(self.play_btn, "primary")

        self.stop_btn = QPushButton("停止", self)
        self.stop_btn.setToolTip("停止播放并回到开头")
        self.stop_btn.clicked.connect(self.stop)

        self.seek_slider = SeekSlider(self)
        self.seek_slider.setToolTip("点击或拖动调整播放进度")
        self.seek_slider.valueChanged.connect(self._on_slider_value_changed)
        self.seek_slider.seek_requested.connect(self._seek_to)

        self.time_label = QLabel("00:00 / 00:00", self)
        self.time_label.setProperty("role", "mono")
        self.time_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self.time_label.setMinimumWidth(104)

        controls_a = QHBoxLayout()
        controls_a.setSpacing(8)
        controls_a.addWidget(self.play_btn)
        controls_a.addWidget(self.stop_btn)
        controls_a.addWidget(self.seek_slider, 1)
        controls_a.addWidget(self.time_label)

        # ---- 播放控件第二行：倍速 / 字幕选择 / 音量 ----
        self.speed_combo = NoWheelComboBox(self)
        self.speed_combo.setToolTip("播放倍速")
        for label, rate in SPEEDS:
            self.speed_combo.addItem(label, rate)
        self.speed_combo.setCurrentIndex(
            next((i for i, (_l, rate) in enumerate(SPEEDS) if rate == 1.0), 0)
        )
        self.speed_combo.setFixedWidth(82)
        self.speed_combo.currentIndexChanged.connect(self._on_speed_changed)

        self.sub_combo = NoWheelComboBox(self)
        self.sub_combo.setToolTip("同名字幕列表：默认优先简体中文 / ASS")
        self.sub_combo.setMinimumWidth(160)
        self.sub_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.sub_combo.setMaximumWidth(360)
        self.sub_combo.addItem("关闭字幕", "")
        self.sub_combo.currentIndexChanged.connect(self._on_subtitle_selected)

        self.mute_btn = QPushButton("静音", self)
        self.mute_btn.setToolTip("静音 / 取消静音")
        self.mute_btn.setCheckable(True)
        self.mute_btn.toggled.connect(self._on_mute_toggled)

        self.volume_slider = QSlider(Qt.Orientation.Horizontal, self)
        self.volume_slider.setObjectName("volumeSlider")
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(80)
        self.volume_slider.setFixedWidth(96)
        self.volume_slider.setToolTip("音量")
        self.volume_slider.valueChanged.connect(self._on_volume_changed)

        controls_b = QHBoxLayout()
        controls_b.setSpacing(8)
        controls_b.addWidget(QLabel("倍速", self))
        controls_b.addWidget(self.speed_combo)
        controls_b.addSpacing(8)
        controls_b.addWidget(QLabel("字幕", self))
        controls_b.addWidget(self.sub_combo, 1)
        controls_b.addStretch(1)
        controls_b.addWidget(self.mute_btn)
        controls_b.addWidget(self.volume_slider)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(8)
        layout.addWidget(
            page_header(
                "视频播放器",
                "内置 MP4 / MKV 播放器；自动解析视频同目录的同名字幕（ASS / SSA / SRT / VTT）并叠加显示。",
            )
        )
        layout.addLayout(path_row)
        layout.addLayout(info_row)
        layout.addWidget(self.video, 1)
        layout.addLayout(controls_a)
        layout.addLayout(controls_b)

        # ---- 播放后端 ----
        self.player = None
        self.audio = None
        self._tick = QTimer(self)
        self._tick.setInterval(POLL_MS)
        self._tick.timeout.connect(self._on_tick)
        if self._available:
            self.player = QMediaPlayer(self)
            self.audio = QAudioOutput(self)
            self.audio.setVolume(self.volume_slider.value() / 100.0)
            self.player.setAudioOutput(self.audio)
            if self.video.video_item is not None:
                self.player.setVideoOutput(self.video.video_item)
            self.player.positionChanged.connect(self._on_position_changed)
            self.player.durationChanged.connect(self._on_duration_changed)
            self.player.playbackStateChanged.connect(self._on_state_changed)
            self.player.mediaStatusChanged.connect(self._on_media_status_changed)
            self.player.errorOccurred.connect(self._on_error)
            self.player.metaDataChanged.connect(self._on_metadata_changed)
            self.player.setPlaybackRate(self._speed_rate())
        else:
            self.video.show_placeholder()
            self.video.overlay.set_placeholder(
                True,
                "当前环境缺少 QtMultimedia",
                f"无法使用内置播放器：{_MULTIMEDIA_ERROR}",
            )
            self._set_controls_enabled(False)
            self.info_label.setText("QtMultimedia 不可用")

    # ------------------------------------------------------------------ 启停 / 状态

    def _set_controls_enabled(self, enabled: bool) -> None:
        for widget in (
            self.load_btn,
            self.play_btn,
            self.stop_btn,
            self.seek_slider,
            self.speed_combo,
            self.sub_combo,
            self.mute_btn,
            self.volume_slider,
        ):
            widget.setEnabled(enabled)

    def _set_sub_status(self, text: str, tone: str = "muted") -> None:
        self._sub_status_text = text
        self._sub_status_tone = tone if tone in STATUS_TOKENS else "muted"
        self.sub_status.setToolTip(text)
        self._paint_sub_status()

    def _paint_sub_status(self) -> None:
        token = STATUS_TOKENS.get(self._sub_status_tone, "MUTED_INK")
        color = theme.qc(token).name()
        self.sub_status.setText(
            f"<span style='color:{color}'>{html.escape(self._sub_status_text)}</span>"
        )

    def refresh_theme(self) -> None:
        self.video.refresh_theme()
        self._paint_sub_status()

    def _speed_rate(self) -> float:
        data = self.speed_combo.currentData()
        try:
            return float(data)
        except (TypeError, ValueError):
            return 1.0

    # ------------------------------------------------------------------ 文件选择 / 打开

    def _default_open_dir(self) -> str:
        if self._last_dir and Path(self._last_dir).is_dir():
            return self._last_dir
        for attr in ("library_tv_root", "library_movie_root"):
            raw = str(getattr(self.cfg, attr, "") or "").strip()
            if raw:
                candidate = Path(raw).expanduser()
                if candidate.is_dir():
                    return str(candidate)
        return str(Path.home())

    def browse(self) -> None:
        if not self._available:
            return
        chosen, _filter = QFileDialog.getOpenFileName(
            self,
            "选择视频文件",
            self._default_open_dir(),
            "视频文件 (*.mp4 *.mkv);;MP4 (*.mp4);;MKV (*.mkv);;所有文件 (*.*)",
        )
        if chosen:
            self.open_video(chosen)

    def load_from_edit(self) -> None:
        text = self.path_edit.text().strip().strip('"').strip("'")
        if text:
            self.open_video(text)

    def open_video(self, raw_path: str | Path) -> bool:
        """加载视频并自动匹配同目录同名字幕，随后开始播放。"""
        if not self._available:
            self.console.write("内置播放器不可用：缺少 QtMultimedia。" + _MULTIMEDIA_ERROR, "error")
            return False
        path = Path(str(raw_path).strip().strip('"').strip("'")).expanduser()
        if not path.is_absolute():
            path = path.resolve()
        if not path.is_file():
            self._set_sub_status(f"文件不存在：{path.name}", "warn")
            self.console.write(f"视频不存在：{path}", "warn")
            return False
        if path.suffix.lower() not in player_mod.VIDEO_EXTS:
            self._set_sub_status(
                f"只支持 MP4 / MKV：{path.name}", "warn"
            )
            self.console.write(
                f"不支持的视频格式：{path.name}（只支持 .mp4 / .mkv）", "warn"
            )
            return False

        self._tick.stop()
        self.player.stop()
        self.player.setSource(QUrl())
        self._video_path = path
        self._last_dir = str(path.parent)
        self._duration_ms = 0
        self._video_size = (0, 0)
        self._track = None
        self.path_edit.setText(str(path))
        self.path_edit.setCursorPosition(0)
        self.info_label.setText(f"{path.name} · 正在加载…")
        self.video.prepare_video()

        self._load_same_name_subtitles(path)

        self.player.setSource(QUrl.fromLocalFile(str(path)))
        self.player.setPlaybackRate(self._speed_rate())
        self.console.write(f"打开视频：{path}", "info")
        self.player.play()
        return True

    # ------------------------------------------------------------------ 字幕

    def _load_same_name_subtitles(self, video_path: Path) -> None:
        subs = player_mod.find_subtitles(video_path)
        self._sub_paths = subs
        self.sub_combo.blockSignals(True)
        try:
            self.sub_combo.clear()
            self.sub_combo.addItem("关闭字幕", "")
            for sub in subs:
                self.sub_combo.addItem(sub.name, str(sub))
            if subs:
                self.sub_combo.setCurrentIndex(1)
                self.sub_combo.setEnabled(True)
                self.sub_combo.setToolTip(
                    "检测到同名字幕（可切换 / 关闭）：\n"
                    + "\n".join(str(item) for item in subs)
                )
            else:
                self.sub_combo.setCurrentIndex(0)
                self.sub_combo.setEnabled(False)
                self.sub_combo.setToolTip("未找到与视频同名的 .ass / .ssa / .srt / .vtt 字幕")
        finally:
            self.sub_combo.blockSignals(False)

        if subs:
            self._apply_subtitle(subs[0], auto=True)
        else:
            self._track = None
            self.video.overlay.set_text("")
            self._set_sub_status("未找到同名字幕（.ass / .ssa / .srt / .vtt）", "muted")

    def _apply_subtitle(self, path: Path, *, auto: bool = False) -> None:
        track = player_mod.load_track(path)
        self._track = track if track.ok else None
        if not track.ok:
            self._set_sub_status(f"字幕解析失败：{path.name}", "warn")
            self.console.write(f"字幕解析失败：{path}：{track.error}", "warn")
            self.video.overlay.set_text("")
            return
        count = len(self._sub_paths)
        extra = f" · 同名字幕 {count} 个可选" if count > 1 else ""
        prefix = "已自动挂载" if auto else "已切换"
        self._set_sub_status(
            f"{prefix}：{path.name}（{track.kind.upper()} · {track.cue_count} 条）{extra}",
            "ok",
        )
        self.console.write(
            f"{prefix}字幕：{path.name}（{track.kind.upper()} · {track.cue_count} 条）",
            "ok",
        )
        self._update_subtitle(self.player.position() if self.player else 0)

    def _on_subtitle_selected(self, index: int) -> None:
        if index < 0:
            return
        data = self.sub_combo.itemData(index)
        if not data:
            self._track = None
            self.video.overlay.set_text("")
            self._set_sub_status("字幕已关闭", "muted")
            return
        self._apply_subtitle(Path(str(data)))

    def _update_subtitle(self, position_ms: int) -> None:
        text = self._track.text_at(position_ms) if self._track is not None else ""
        self.video.overlay.set_text(text)

    # ------------------------------------------------------------------ 播放控制

    def play_pause(self) -> None:
        if not self._available:
            return
        if self._video_path is None:
            self.browse()
            return
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
            return
        if self._duration_ms and self.player.position() >= self._duration_ms - 50:
            self.player.setPosition(0)
        self.player.play()

    def stop(self) -> None:
        if not self._available or self.player is None:
            return
        self._tick.stop()
        self.player.stop()
        self._sync_position_ui(0)
        self._update_subtitle(0)

    def _seek_to(self, position_ms: int) -> None:
        if not self._available or self.player is None:
            return
        target = max(0, int(position_ms))
        if self._duration_ms:
            target = min(target, self._duration_ms)
        self.player.setPosition(target)
        self._sync_position_ui(target)
        self._update_subtitle(target)

    def _on_speed_changed(self, index: int) -> None:
        if self.player is not None:
            self.player.setPlaybackRate(self._speed_rate())

    def _on_volume_changed(self, value: int) -> None:
        if self.audio is not None:
            self.audio.setVolume(max(0, min(100, int(value))) / 100.0)
            if value > 0 and self.audio.isMuted():
                self.audio.setMuted(False)
                self.mute_btn.blockSignals(True)
                self.mute_btn.setChecked(False)
                self.mute_btn.setText("静音")
                self.mute_btn.blockSignals(False)

    def _on_mute_toggled(self, muted: bool) -> None:
        if self.audio is not None:
            self.audio.setMuted(bool(muted))
        self.mute_btn.setText("取消静音" if muted else "静音")

    # ------------------------------------------------------------------ 播放器信号

    def _on_tick(self) -> None:
        if self.player is not None and self.player.playbackState() == (
            QMediaPlayer.PlaybackState.PlayingState
        ):
            self._on_position_changed(self.player.position())

    def _on_position_changed(self, position_ms: int) -> None:
        if not self.seek_slider.isSliderDown():
            self._sync_position_ui(position_ms)
        self._update_subtitle(position_ms)

    def _sync_position_ui(self, position_ms: int) -> None:
        pos = max(0, int(position_ms))
        if self._duration_ms:
            pos = min(pos, self._duration_ms)
        self._updating_slider = True
        try:
            self.seek_slider.setValue(pos)
        finally:
            self._updating_slider = False
        self._update_time_label(pos)

    def _update_time_label(self, position_ms: int) -> None:
        self.time_label.setText(
            f"{player_mod.format_ms(position_ms)} / {player_mod.format_ms(self._duration_ms)}"
        )

    def _on_slider_value_changed(self, value: int) -> None:
        if self._updating_slider:
            return
        self._update_time_label(value)

    def _on_duration_changed(self, duration_ms: int) -> None:
        self._duration_ms = max(0, int(duration_ms))
        self.seek_slider.setRange(0, self._duration_ms)
        self._sync_position_ui(self.player.position() if self.player else 0)
        self._update_info()

    def _on_state_changed(self, state) -> None:
        playing = state == QMediaPlayer.PlaybackState.PlayingState
        self.play_btn.setText("暂停" if playing else "播放")
        if playing:
            self._tick.start()
        else:
            self._tick.stop()

    def _on_media_status_changed(self, status) -> None:
        if status == QMediaPlayer.MediaStatus.EndOfMedia:
            self._tick.stop()
            self.play_btn.setText("播放")
            self.video.overlay.set_text("")
        elif status == QMediaPlayer.MediaStatus.InvalidMedia:
            self._tick.stop()
            self.play_btn.setText("播放")
            self.info_label.setText("无法播放：文件损坏或编码不受支持")
            self.console.write(
                f"无法播放：{self._video_path.name if self._video_path else ''}"
                f"（{self.player.errorString() or '不支持的媒体'}）",
                "error",
            )
        elif status in (
            QMediaPlayer.MediaStatus.LoadedMedia,
            QMediaPlayer.MediaStatus.BufferingMedia,
            QMediaPlayer.MediaStatus.BufferedMedia,
        ):
            self._update_info()

    def _on_error(self, error, error_string: str = "") -> None:
        if error == QMediaPlayer.Error.NoError:
            return
        self._tick.stop()
        self.play_btn.setText("播放")
        message = error_string or str(error)
        self.info_label.setText(f"播放失败：{message}")
        self.console.write(f"播放失败：{message}", "error")

    def _on_metadata_changed(self) -> None:
        self._update_info()

    def _on_video_size_changed(self, width: int, height: int) -> None:
        self._video_size = (width, height)
        self._update_info()

    def _update_info(self) -> None:
        if self._video_path is None:
            return
        bits = [self._video_path.name]
        if self._video_size[0] > 0 and self._video_size[1] > 0:
            bits.append(f"{self._video_size[0]}×{self._video_size[1]}")
        self.info_label.setText(" · ".join(bits))

    # ------------------------------------------------------------------ 页面生命周期

    def pause_playback(self) -> None:
        """切到别的工具页时暂停（保留播放进度，回来接着看）。"""
        if self.player is not None and self._video_path is not None:
            if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
                self.player.pause()

    def shutdown(self) -> None:
        self._tick.stop()
        if self.player is not None:
            try:
                self.player.stop()
                self.player.setSource(QUrl())
            except Exception:  # noqa: BLE001 - 退出时别被播放器卡住
                pass

    # ------------------------------------------------------------------ 拖放视频

    def dragEnterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        mime = event.mimeData()
        if mime.hasUrls():
            for url in mime.urls():
                if url.isLocalFile() and Path(url.toLocalFile()).suffix.lower() in (
                    player_mod.VIDEO_EXTS
                ):
                    event.acceptProposedAction()
                    return
        event.ignore()

    def dropEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        for url in event.mimeData().urls():
            if not url.isLocalFile():
                continue
            path = Path(url.toLocalFile())
            if path.suffix.lower() in player_mod.VIDEO_EXTS:
                event.acceptProposedAction()
                self.open_video(path)
                return
        event.ignore()
