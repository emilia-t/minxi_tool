"""「夜航 · 剪辑台」视觉令牌与全局样式。

色值取自 drafts/minxi_style/02-yehang.html：深墨蓝底、低饱和面板、
青绿（主操作 / 完成 / 当前项）、蓝（AI）、琥珀（待处理）。
界面里的颜色统一从这里取，避免各页面再各写一套色号。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QColor, QFont, QPalette

# ------------------------------------------------------------------ 色板
BG = "#0A0F15"
TOP = "#0D131B"
RAIL = "#0C1219"
PANEL = "#121A23"
PANEL_2 = "#0F161E"
INPUT = "#090E14"
RAISED = "#172230"
LINE = "#1F2C3A"
LINE_2 = "#2A3B4D"
CARD_LINE = "#223141"
INPUT_LINE = "#253445"

TEXT = "#E8F0F6"
TEXT_2 = "#C4D1DD"
MUTED = "#8597AA"
FAINT = "#6C8094"
HINT = "#7D91A5"

TEAL = "#46D3B6"
TEAL_INK = "#04231E"
BLUE = "#7FB0FF"
AMBER = "#F2B65A"
RED = "#FF7F7F"
PURPLE = "#B49CFF"

# 供各页面 QColor 常量使用（深底上的高亮版本）
Q_RULE = QColor(TEAL)
Q_AI = QColor(BLUE)
Q_PENDING = QColor(AMBER)
Q_APPLIED = QColor("#8A9EB2")
Q_OK = QColor(TEAL)
Q_WARN = QColor(AMBER)
Q_BAD = QColor(RED)
Q_IDLE = QColor("#8A9EB2")
Q_RUN = QColor(BLUE)
Q_EXT = QColor(PURPLE)

ASSETS = Path(__file__).resolve().parent / "assets"

# 字体族：按顺序回退
SANS_FAMILIES = ["MiSans", "Microsoft YaHei UI", "Noto Sans SC"]
MONO_FAMILIES = ["Cascadia Mono", "Consolas", "Courier New"]


def qcolor(value: str, alpha: int | None = None) -> QColor:
    color = QColor(value)
    if alpha is not None:
        color.setAlpha(alpha)
    return color


def _asset_uri(name: str) -> str:
    return (ASSETS / name).as_posix()


def build_stylesheet() -> str:
    check = _asset_uri("check.svg")
    check_dim = _asset_uri("check-dim.svg")
    chevron_down = _asset_uri("chevron-down.svg")
    chevron_up = _asset_uri("chevron-up.svg")
    chevron_right = _asset_uri("chevron-right.svg")
    return f"""
/* ── 基础 ───────────────────────────────────────────── */
* {{ outline: none; }}
QMainWindow, QDialog {{ background: {BG}; }}
QWidget#page {{ background: {BG}; }}
QStackedWidget {{ background: {BG}; }}
QWidget {{ selection-background-color: rgba(70, 211, 182, 0.25); selection-color: {TEXT}; }}

QLabel {{ color: {TEXT_2}; background: transparent; }}
QLabel[role="title"] {{ font-size: 25px; font-weight: 600; color: #EEF5FB; }}
QLabel[role="dialogTitle"] {{ font-size: 20px; font-weight: 600; color: #EEF5FB; }}
QLabel[role="lede"] {{ font-size: 12px; color: #879AAD; }}
QLabel[role="hint"] {{ font-size: 12px; color: {HINT}; }}
QLabel[role="section"] {{ font-size: 12.5px; font-weight: 600; color: #DCE7F1; }}
QLabel[role="muted"] {{ color: {HINT}; }}
QLabel[role="mono"] {{ font-family: "Cascadia Mono", Consolas, "Courier New"; font-size: 12px; color: #D5E2ED; }}

/* ── 按钮 ───────────────────────────────────────────── */
QPushButton {{
    min-height: 34px; max-height: 34px; padding: 0 15px; border-radius: 6px;
    border: 1px solid {LINE_2}; background: {RAISED}; color: #DCE8F2;
    font-family: "MiSans", "Microsoft YaHei UI", "Noto Sans SC";
    font-size: 12px; font-weight: 500;
}}
QPushButton:hover {{ background: #1D2B3C; border-color: #3A5068; }}
QPushButton:pressed {{ background: #121C28; }}
QPushButton:disabled {{ background: #111923; border-color: {LINE}; color: #5E7185; }}
QPushButton:focus {{ border-color: #3D8F83; }}
QPushButton[variant="primary"] {{
    background: {TEAL}; border-color: {TEAL}; color: {TEAL_INK};
    font-weight: 700; padding: 0 19px;
}}
QPushButton[variant="primary"]:hover {{ background: #5ADFC3; border-color: #5ADFC3; }}
QPushButton[variant="primary"]:pressed {{ background: #37BFA4; border-color: #37BFA4; }}
QPushButton[variant="primary"]:disabled {{ background: #143A36; border-color: #143A36; color: #4E7F77; }}
QPushButton[variant="ghost"] {{ background: transparent; border-color: transparent; color: #889CAF; padding: 0 10px; }}
QPushButton[variant="ghost"]:hover {{ background: #111923; color: #C7D5E3; border-color: transparent; }}
QPushButton[variant="ghost"]:disabled {{ background: transparent; border-color: transparent; color: #4E6072; }}
QPushButton[variant="danger"] {{ background: #1C1216; border-color: #4A2A2E; color: #FF8A8A; }}
QPushButton[variant="danger"]:hover {{ background: #2A171B; border-color: #7A3B42; }}
QPushButton[variant="danger"]:disabled {{ background: #130E11; border-color: #2A1D20; color: #6B4A4E; }}
QPushButton[variant="dangerSolid"] {{ background: #E5484D; border-color: #E5484D; color: #FFFFFF; font-weight: 700; }}
QPushButton[variant="dangerSolid"]:hover {{ background: #F05A5F; border-color: #F05A5F; }}

QToolButton {{
    background: transparent; border: none; border-radius: 4px; color: #8A9EB2;
    padding: 2px 6px; font-size: 11.5px;
}}
QToolButton:hover {{ color: #C7D5E3; background: {RAISED}; }}
QToolButton:pressed {{ background: #121C28; }}

/* ── 输入 ───────────────────────────────────────────── */
QLineEdit, QSpinBox, QComboBox {{
    min-height: 34px; max-height: 34px; background: {INPUT};
    border: 1px solid {INPUT_LINE}; border-radius: 6px; padding: 0 10px;
    color: #D5E2ED; font-size: 12px;
}}
QLineEdit:hover, QSpinBox:hover, QComboBox:hover {{ border-color: #31475D; }}
QLineEdit:focus, QSpinBox:focus, QComboBox:focus {{ border-color: #3D8F83; }}
QLineEdit:disabled, QSpinBox:disabled, QComboBox:disabled {{ background: #0E151D; color: #61748A; border-color: {LINE}; }}
QLineEdit[mono="true"] {{ font-family: "Cascadia Mono", Consolas, "Courier New"; font-size: 12px; }}

QSpinBox {{ padding-right: 22px; }}
QSpinBox::up-button, QSpinBox::down-button {{
    subcontrol-origin: border; width: 20px; background: #131D29;
    border-left: 1px solid {INPUT_LINE};
}}
QSpinBox::up-button {{ subcontrol-position: top right; border-top-right-radius: 5px; }}
QSpinBox::down-button {{ subcontrol-position: bottom right; border-bottom-right-radius: 5px; border-top: 1px solid {LINE}; }}
QSpinBox::up-button:hover, QSpinBox::down-button:hover {{ background: #1B2938; }}
QSpinBox::up-arrow {{ image: url("{chevron_up}"); width: 9px; height: 9px; }}
QSpinBox::down-arrow {{ image: url("{chevron_down}"); width: 9px; height: 9px; }}

QComboBox {{ padding-right: 26px; }}
QComboBox::drop-down {{ subcontrol-origin: border; subcontrol-position: top right; width: 26px; border: none; background: transparent; }}
QComboBox::down-arrow {{ image: url("{chevron_down}"); width: 11px; height: 11px; }}
QComboBox QAbstractItemView {{
    background: {PANEL}; border: 1px solid {LINE_2}; border-radius: 6px;
    selection-background-color: rgba(70, 211, 182, 0.18); selection-color: {TEXT};
    outline: none; padding: 4px;
}}

QPlainTextEdit, QTextEdit {{
    background: {INPUT}; color: #D5E2ED; border: 1px solid {INPUT_LINE};
    border-radius: 6px; selection-background-color: rgba(70, 211, 182, 0.25);
}}

QCheckBox {{ color: #C7D5E3; spacing: 7px; font-size: 12px; }}
QCheckBox:disabled {{ color: #5E7185; }}
QCheckBox::indicator, QListWidget::indicator, QListView::indicator,
QTreeWidget::indicator, QTreeView::indicator {{
    width: 15px; height: 15px; border-radius: 4px;
    border: 1px solid {LINE_2}; background: {INPUT};
}}
QCheckBox::indicator:hover, QListWidget::indicator:hover, QTreeWidget::indicator:hover {{ border-color: #3D556C; }}
QCheckBox::indicator:checked, QListWidget::indicator:checked, QTreeWidget::indicator:checked {{
    background: {TEAL}; border-color: {TEAL}; image: url("{check}");
}}
QCheckBox::indicator:disabled {{ background: #111923; border-color: {LINE}; }}
QCheckBox::indicator:checked:disabled {{ background: #1E4A44; border-color: #1E4A44; image: url("{check_dim}"); }}

/* ── 列表 / 表格 / 树 ───────────────────────────────── */
QTableWidget, QTreeWidget, QListWidget {{
    background: {PANEL}; alternate-background-color: {PANEL_2};
    border: 1px solid {CARD_LINE}; border-radius: 9px;
    color: #C9D7E4; gridline-color: transparent;
    selection-background-color: rgba(70, 211, 182, 0.14); selection-color: #EEF5FB;
    font-size: 12px;
}}
QTableWidget::item, QTreeWidget::item, QListWidget::item {{ padding: 0 10px; border: none; }}
QTableWidget::item:selected, QTreeWidget::item:selected, QListWidget::item:selected {{
    background: rgba(70, 211, 182, 0.14); color: #EEF5FB;
}}
QTableWidget::item:hover, QTreeWidget::item:hover {{ background: rgba(255, 255, 255, 0.025); }}
QTableWidget::item:selected:hover, QTreeWidget::item:selected:hover {{ background: rgba(70, 211, 182, 0.18); }}

QHeaderView {{ background: transparent; }}
QHeaderView::section {{
    background: #0E151D; color: #7C90A5; border: none;
    border-bottom: 1px solid #1C2835; padding: 0 10px; min-height: 30px;
    font-size: 11px; font-weight: 600;
}}
QHeaderView::section:first {{ border-top-left-radius: 7px; }}
QHeaderView::section:last {{ border-top-right-radius: 7px; }}
QTableCornerButton::section {{ background: #0E151D; border: none; }}

QTreeView::branch {{ background: transparent; }}
QTreeView::branch:has-children:!has-siblings:closed,
QTreeView::branch:closed:has-children:has-siblings {{ image: url("{chevron_right}"); }}
QTreeView::branch:open:has-children:!has-siblings,
QTreeView::branch:open:has-children:has-siblings {{ image: url("{chevron_down}"); }}

QListWidget#picked, QListWidget#history {{
    background: {INPUT}; border: 1px solid {INPUT_LINE}; border-radius: 6px;
    padding: 4px 2px; color: #C7D5E3;
}}
QListWidget#picked::item, QListWidget#history::item {{ padding: 0 4px; border-radius: 4px; color: #C7D5E3; }}
QListWidget#picked::item:hover, QListWidget#history::item:hover {{ background: #141F2B; }}
QListWidget#history::item:selected {{ background: rgba(70, 211, 182, 0.14); color: #EEF5FB; }}

QListWidget#types {{
    background: {PANEL_2}; border: 1px solid {LINE}; border-radius: 7px; padding: 4px;
}}
QListWidget#types::item {{ padding: 0 6px; border-radius: 5px; color: #C7D5E3; }}
QListWidget#types::item:hover {{ background: #141F2B; }}

/* ── 构图部件（直角内容 + 圆角卡片）────────────────── */
QFrame#card {{ background: {PANEL}; border: 1px solid {CARD_LINE}; border-radius: 9px; }}
QFrame#tablePanel {{ background: {PANEL}; border: 1px solid {CARD_LINE}; border-radius: 9px; }}
QFrame#tablePanel QTableWidget, QFrame#tablePanel QTreeWidget {{
    background: transparent; border: none; border-radius: 0;
}}
QWidget#panelBar {{
    background: {PANEL_2}; border: none;
    border-top-left-radius: 8px; border-top-right-radius: 8px;
}}
QWidget#tableFoot {{
    background: {PANEL_2}; border: none;
    border-bottom-left-radius: 8px; border-bottom-right-radius: 8px;
}}
QFrame#field {{ background: {INPUT}; border: 1px solid {INPUT_LINE}; border-radius: 6px; }}
QFrame#field[focused="true"] {{ border-color: #3D8F83; }}
QLineEdit#pathEdit {{
    background: transparent; border: none; border-radius: 0; padding: 0 10px;
    font-family: "Cascadia Mono", Consolas, "Courier New"; font-size: 12px; color: #D5E2ED;
    min-height: 0; max-height: 16777215px;
}}
QLineEdit#pathEdit:focus {{ border: none; }}
QPushButton#browseBtn {{
    background: {RAISED}; border: none; border-left: 1px solid {INPUT_LINE};
    border-top-right-radius: 5px; border-bottom-right-radius: 5px;
    color: #C7D5E3; font-size: 11.5px; padding: 0; min-height: 0; max-height: 16777215px;
}}
QPushButton#browseBtn:hover {{ background: #1D2B3C; color: #EEF5FB; border-left-color: {INPUT_LINE}; }}

QFrame#metricStrip {{ background: #111923; border: 1px solid {CARD_LINE}; border-radius: 9px; }}
QLabel#metricLabel {{ font-size: 10px; color: #7E92A6; }}
QLabel#metricValue {{ font-family: "Cascadia Mono", Consolas, "Courier New"; font-size: 15px; font-weight: 600; color: #E1EBF4; }}
QFrame#metricDiv {{ background: {CARD_LINE}; border: none; }}

QWidget#topbar {{ background: {TOP}; border-bottom: 1px solid {LINE}; }}
QLabel#logoBadge {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #62E3CA, stop:1 #2FB59B);
    border-radius: 7px; color: #05231E; font-size: 15px; font-weight: 800;
}}
QLabel#wordmark {{ color: #EDF4FA; font-size: 15px; font-weight: 600; }}
QLabel#crumb {{ color: #8296AA; font-size: 12px; }}
QLabel#kernelState {{ color: #9CB2C6; font-size: 11px; }}
QLabel#verPill {{
    font-family: "Cascadia Mono", Consolas, "Courier New"; font-size: 10.5px; color: #8094A8;
    border: 1px solid {LINE_2}; border-radius: 5px; padding: 3px 7px; background: #101923;
}}

QWidget#dock {{ background: #0B1118; border-left: 1px solid #1E2B39; }}
QWidget#dockHead {{ background: #0B1118; border-bottom: 1px solid #1E2B39; }}
QLabel#dockTitle {{ color: #DCE7F1; font-size: 12.5px; font-weight: 600; }}
QLabel#dockLive {{ color: #86A99E; font-size: 11px; }}
QLabel#dockKbd {{
    font-family: "Cascadia Mono", Consolas, "Courier New"; font-size: 10px; color: #8094A8;
    border: 1px solid {LINE_2}; border-radius: 4px; padding: 2px 6px; background: #111923;
}}

QWidget#consolePane {{ background: #080C11; }}
QPlainTextEdit#console {{
    background: #080C11; border: none; border-radius: 0; color: #C2D0DD; padding: 0;
    font-family: "Cascadia Mono", Consolas, "Courier New"; font-size: 12px;
    selection-background-color: rgba(70, 211, 182, 0.25);
}}
QWidget#termBar {{ background: #080C11; border-top: 1px solid #1E2B39; }}
QLabel#termPrompt {{ color: {TEAL}; font-family: "Cascadia Mono", Consolas, "Courier New"; font-size: 12.5px; font-weight: 700; }}
QLineEdit#termInput {{
    background: transparent; border: none; border-radius: 0; padding: 0;
    color: #DCE8F2; font-family: "Cascadia Mono", Consolas, "Courier New"; font-size: 12px;
    min-height: 0; max-height: 16777215px;
}}
QLineEdit#termInput:focus {{ border: none; }}

QLabel#runTitle {{
    font-family: "Cascadia Mono", Consolas, "Courier New"; font-size: 10.5px;
    font-weight: 600; color: #72869A;
}}
QLabel#runNote {{ color: #8297AB; font-size: 11px; }}
QFrame#stepCard {{ background: #111923; border: 1px solid {LINE}; border-radius: 7px; }}
QLabel#stepLabel {{ color: #C8D6E3; font-size: 12px; }}
QLabel#stepTag {{ font-family: "Cascadia Mono", Consolas, "Courier New"; font-size: 10px; }}
QLabel#dockTip {{ color: #8296AA; font-size: 12px; border-top: 1px solid #2F465C; padding-top: 9px; }}

QPushButton#legendChip {{
    background: transparent; border: none; color: #8498AC; font-size: 11px;
    padding: 0 2px; min-height: 0; max-height: 16777215px;
}}
QPushButton#legendChip:hover {{ color: #C7D5E3; background: transparent; border: none; }}
QPushButton#legendChip:checked {{ color: #C7D5E3; background: transparent; border: none; }}

/* ── 滚动条 / 分隔条 ───────────────────────────────── */
QScrollBar:vertical {{ width: 9px; background: transparent; margin: 2px 1px 2px 1px; }}
QScrollBar::handle:vertical {{ background: #26384A; border-radius: 3px; min-height: 28px; }}
QScrollBar::handle:vertical:hover {{ background: #35506A; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; background: transparent; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
QScrollBar:horizontal {{ height: 9px; background: transparent; margin: 1px 2px 1px 2px; }}
QScrollBar::handle:horizontal {{ background: #26384A; border-radius: 3px; min-width: 28px; }}
QScrollBar::handle:horizontal:hover {{ background: #35506A; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; background: transparent; }}
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{ background: transparent; }}

QSplitter::handle {{ background: #1E2B39; }}
QSplitter::handle:vertical {{ height: 1px; }}
QSplitter::handle:horizontal {{ width: 1px; }}
QSplitter#dockSplit::handle {{ background: #1E2B39; }}

/* ── 对话框 / 菜单 / 提示 ───────────────────────────── */
QMessageBox {{ background: {PANEL_2}; }}
QMessageBox QLabel {{ color: #D5E2ED; font-size: 12.5px; }}
QMessageBox QPushButton {{ min-width: 84px; }}
QMessageBox QPushButton:default {{ background: {TEAL}; border-color: {TEAL}; color: {TEAL_INK}; font-weight: 700; }}
QMessageBox QPushButton:default:hover {{ background: #5ADFC3; border-color: #5ADFC3; }}
QDialog QLabel {{ color: {TEXT_2}; }}

QMenu {{ background: {PANEL}; border: 1px solid {LINE_2}; padding: 4px; }}
QMenu::item {{ padding: 5px 18px; border-radius: 4px; color: {TEXT_2}; }}
QMenu::item:selected {{ background: rgba(70, 211, 182, 0.14); color: #EEF5FB; }}
QToolTip {{
    background-color: {RAISED}; color: {TEXT}; border: 1px solid {LINE_2};
    padding: 5px 8px; font-size: 12px;
}}
QScrollArea {{ background: transparent; border: none; }}
"""


STYLE_SHEET = build_stylesheet()


def build_palette() -> QPalette:
    """深色调色板：让 Fusion 自绘的弹窗、复选框、箭头也落在同一套色调里。"""
    palette = QPalette()
    window = QColor(BG)
    panel = QColor(PANEL)
    alternate = QColor(PANEL_2)
    text = QColor(TEXT)
    muted = QColor(HINT)

    for group in (QPalette.Active, QPalette.Inactive, QPalette.Disabled):
        palette.setColor(group, QPalette.Window, window)
        palette.setColor(group, QPalette.WindowText, text)
        palette.setColor(group, QPalette.Base, panel)
        palette.setColor(group, QPalette.AlternateBase, alternate)
        palette.setColor(group, QPalette.Text, text)
        palette.setColor(group, QPalette.Button, QColor(RAISED))
        palette.setColor(group, QPalette.ButtonText, QColor("#DCE8F2"))
        palette.setColor(group, QPalette.BrightText, QColor(RED))
        palette.setColor(group, QPalette.ToolTipBase, QColor(RAISED))
        palette.setColor(group, QPalette.ToolTipText, text)
        palette.setColor(group, QPalette.Highlight, QColor(TEAL))
        palette.setColor(group, QPalette.HighlightedText, QColor(TEAL_INK))
        palette.setColor(group, QPalette.Link, QColor(BLUE))
        palette.setColor(group, QPalette.BrightText, QColor(RED))
        palette.setColor(group, QPalette.Mid, muted)
        palette.setColor(group, QPalette.Midlight, QColor("#1B2938"))
        palette.setColor(group, QPalette.Dark, QColor("#05090D"))
        palette.setColor(group, QPalette.Light, QColor(LINE_2))
        palette.setColor(group, QPalette.Shadow, QColor("#000000"))
        palette.setColor(group, QPalette.PlaceholderText, QColor("#7D91A5"))

    palette.setColor(QPalette.Disabled, QPalette.WindowText, QColor("#5E7185"))
    palette.setColor(QPalette.Disabled, QPalette.Text, QColor("#5E7185"))
    palette.setColor(QPalette.Disabled, QPalette.ButtonText, QColor("#5E7185"))
    palette.setColor(QPalette.Disabled, QPalette.Highlight, QColor("#1E4A44"))
    return palette


def ui_font(px: int = 12, weight: int = 400, *, mono: bool = False, spacing: float = 0.0) -> QFont:
    """按像素给字号，避免不同 DPI 下字号漂移。"""
    font = QFont()
    font.setFamilies(MONO_FAMILIES if mono else SANS_FAMILIES)
    font.setPixelSize(px)
    font.setWeight(QFont.Weight(weight))
    if spacing:
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, spacing)
    return font


def apply_theme(app) -> None:
    """在 QApplication 上装好夜航主题：Fusion + 深色调色板 + 全局样式。"""
    app.setStyle("Fusion")
    app.setPalette(build_palette())
    app.setFont(ui_font(12))
    app.setStyleSheet(STYLE_SHEET)
