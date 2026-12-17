from __future__ import annotations
import sys
from pathlib import Path
from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication

app = QApplication(sys.argv)
variants = {
    "C2 现版 卡匣": (
        '<rect x="3.6" y="8.8" width="16.8" height="11.4" rx="2.2"/>'
        '<path d="M7.2 8.8V5.3A1.5 1.5 0 0 1 8.7 3.8h3A1.5 1.5 0 0 1 13.2 5.3v3.5"/>'
        '<path d="M13.2 8.8V6.5a1.4 1.4 0 0 1 1.4-1.4h2.2a1.4 1.4 0 0 1 1.4 1.4v2.3"/>'
        '<path d="M9.4 14h5.2"/>'
    ),
    "C2b 抽屉柜": (
        '<rect x="4" y="4.2" width="16" height="7.2" rx="2"/>'
        '<rect x="4" y="13.4" width="16" height="7.2" rx="2"/>'
        '<path d="M10.2 7.8h3.6"/><path d="M10.2 17h3.6"/>'
    ),
    "C2c 开口卡盒": (
        '<path d="M4.2 9.6v8.6A2.2 2.2 0 0 0 6.4 20.4h11.2a2.2 2.2 0 0 0 2.2-2.2V9.6"/>'
        '<path d="M7.4 9.6V5.4A1.5 1.5 0 0 1 8.9 3.9h2.8A1.5 1.5 0 0 1 13.2 5.4v4.2"/>'
        '<path d="M13.2 9.6V6.6a1.5 1.5 0 0 1 1.5-1.5h1.8a1.5 1.5 0 0 1 1.5 1.5v3"/>'
        '<path d="M9.2 14.8h5.6"/>'
    ),
    "C2d 三张卡": (
        '<rect x="7.2" y="4.4" width="9.6" height="15.2" rx="2"/>'
        '<path d="M4.2 7.2v11a1.8 1.8 0 0 0 1.8 1.8h1.4"/>'
        '<path d="M19.8 7.2v11a1.8 1.8 0 0 1-1.8 1.8h-1.4"/>'
        '<path d="M10.4 9l3 2-3 2z"/><path d="M9.8 15.8h4.4"/>'
    ),
}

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

sheet = QImage(980, 210, QImage.Format.Format_ARGB32)
sheet.fill(QColor("#0A0F15"))
p = QPainter(sheet)
p.setFont(QFont("Microsoft YaHei UI", 10))
for i, (name, body) in enumerate(variants.items()):
    x = 20 + i * 240
    big = render(body, "#66E1C9", 96)
    p.drawImage(x, 20, big)
    ink = render(body, "#7F93A7", 96)
    p.drawImage(x + 100, 20, ink)
    z = render(body, "#66E1C9", 21).scaled(42, 42, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.FastTransformation)
    p.drawImage(x, 130, z)
    p.drawImage(x + 50, 130, render(body, "#66E1C9", 21))
    p.setPen(QColor("#E8F0F6"))
    p.drawText(x, 190, name)
p.end()
out = Path(__file__).resolve().parent / "c_variants.png"
sheet.save(str(out))
print("saved", out)
