from __future__ import annotations
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer
import nav_icon_schemes as S
from PySide6.QtWidgets import QApplication

app = QApplication(sys.argv)

def render(body, color, size):
    markup = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
              f'stroke="{color}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">{body}</svg>')
    r = QSvgRenderer(QByteArray(markup.encode()))
    img = QImage(size, size, QImage.Format.Format_ARGB32)
    img.fill(QColor("#0C1219"))
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    r.render(p, QRectF(0, 0, size, size))
    p.end()
    return img

W, H = 1080, 560
sheet = QImage(W, H, QImage.Format.Format_ARGB32)
sheet.fill(QColor("#0C1219"))
p = QPainter(sheet)
p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
font = QFont("Microsoft YaHei UI", 10)
p.setFont(font)
for row, s in enumerate(S.SCHEMES):
    y = 20 + row * 130
    p.setPen(QColor("#E8F0F6"))
    p.drawText(16, y + 30, f"{s['key']} · {s['name']}")
    for col, (body, active) in enumerate(((s["manage"], True), (s["warehouse"], True), (s["manage"], False), (s["warehouse"], False))):
        colr = "#66E1C9" if active else "#7F93A7"
        img21 = render(body, colr, 21)
        zoom = img21.scaled(84, 84, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.FastTransformation)
        x = 180 + col * 220
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#132B2B" if active else "#101A24"))
        p.drawRoundedRect(QRectF(x - 4, y, 92, 92), 8, 8)
        p.drawImage(x, y + 4, zoom)
        p.setPen(QColor("#8597AA"))
        p.drawText(x + 96, y + 44, "21px×4")
        p.drawImage(x + 130, y + 30, img21)
        p.setPen(QColor("#5F7285"))
        p.drawText(x + 130, y + 70, "实寸")
p.end()
out = Path(__file__).resolve().parent / "nav_icons_21px_zoom.png"
sheet.save(str(out))
print("saved", out)
