"""用 Qt QSvgRenderer 按应用真实上色方式渲染四套图标（72px 放大 + 21px 实寸）。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

import nav_icon_schemes as S

OUT = Path(__file__).resolve().parent
DARK = {"bg": "#0A0F15", "panel": "#121A23", "line": "#1F2C3A", "ink": "#7F93A7", "active": "#66E1C9", "active_bg": "#132B2B"}
LIGHT = {"bg": "#EEF2F6", "panel": "#FFFFFF", "line": "#D6E0E9", "ink": "#5C7083", "active": "#0A7264", "active_bg": "#E1EFEC"}


def renderer(body: str, color: str) -> QSvgRenderer:
    markup = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
        f'stroke="{color}" stroke-width="1.7" stroke-linecap="round" '
        f'stroke-linejoin="round">{body}</svg>'
    )
    return QSvgRenderer(QByteArray(markup.encode("utf-8")))


def paint_icon(p: QPainter, body: str, color: str, x: float, y: float, size: float) -> None:
    renderer(body, color).render(p, QRectF(x, y, size, size))


def main() -> None:
    app = __import__("PySide6.QtWidgets", fromlist=["QApplication"]).QApplication(sys.argv)
    W, H = 1520, 760
    img = QImage(W, H, QImage.Format.Format_ARGB32)
    img.fill(QColor("#0A0F15"))
    p = QPainter(img)
    p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing | QPainter.RenderHint.SmoothPixmapTransform)
    title_font = QFont("Microsoft YaHei UI", 13, QFont.Weight.DemiBold)
    small = QFont("Microsoft YaHei UI", 9)
    for idx, s in enumerate(S.SCHEMES):
        cx = 24 + (idx % 2) * 748
        cy = 20 + (idx // 2) * 365
        card = QRectF(cx, cy, 724, 345)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#121A23"))
        p.drawRoundedRect(card, 14, 14)
        p.setPen(QColor("#1F2C3A"))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(card, 14, 14)

        p.setFont(title_font)
        p.setPen(QColor("#E8F0F6"))
        p.drawText(QRectF(cx + 20, cy + 14, 500, 24), int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), f"{s['key']} · {s['name']}")
        p.setFont(small)
        p.setPen(QColor("#8597AA"))
        p.drawText(QRectF(cx + 20, cy + 38, 600, 18), int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), s["tag"])

        # 放大 72px：两套主题各来一对，4 个方块
        for ti, (theme_name, pal) in enumerate((("dark", DARK), ("light", LIGHT))):
            bx = cx + 20 + ti * 342
            by = cy + 66
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(pal["panel"]))
            p.drawRoundedRect(QRectF(bx, by, 326, 112), 11, 11)
            for j, (label, body) in enumerate((("管理", s["manage"]), ("仓库", s["warehouse"]))):
                tx = bx + 16 + j * 158
                p.setBrush(QColor(pal["active_bg"]))
                p.drawRoundedRect(QRectF(tx, by + 10, 142, 92), 10, 10)
                paint_icon(p, body, pal["active"], tx + 39, by + 16, 64)
                p.setPen(QColor(pal["active"]))
                p.setFont(small)
                p.drawText(QRectF(tx, by + 78, 142, 18), int(Qt.AlignmentFlag.AlignCenter), label)

        # 21px 实寸：深色 3 件 + 白昼 3 件
        for ti, (pal, active_idx) in enumerate(((DARK, 0), (DARK, 1), (LIGHT, 0), (LIGHT, 1))):
            rx = cx + 20 + ti * 174
            ry = cy + 192
            if ti == 2:
                rx = cx + 20
                ry = cy + 268
            elif ti == 3:
                rx = cx + 20 + 174
                ry = cy + 268
            elif ti == 1:
                ry = cy + 268
                rx = cx + 20 + 2 * 174
            elif ti == 0:
                pass
            rail = QRectF(rx, ry, 76, 64)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(pal["bg"]))
            p.drawRoundedRect(rail, 10, 10)
            bodies = [s["manage"], s["warehouse"]]
            for k, body in enumerate(bodies):
                sx = rx + 8 + k * 30
                if k == active_idx:
                    p.setBrush(QColor(pal["active_bg"]))
                    p.drawRoundedRect(QRectF(sx, ry + 4, 30, 56), 7, 7)
                    p.setBrush(QColor(pal["active"]))
                    p.drawRoundedRect(QRectF(sx, ry + 17, 3, 30), 1.5, 1.5)
                    paint_icon(p, body, pal["active"], sx + 4.5, ry + 9, 21)
                else:
                    paint_icon(p, body, pal["ink"], sx + 4.5, ry + 9, 21)
    p.end()
    out = OUT / "nav_icons_qt.png"
    img.save(str(out))
    print("saved", out)


if __name__ == "__main__":
    main()
