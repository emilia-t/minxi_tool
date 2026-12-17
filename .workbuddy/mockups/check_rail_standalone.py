"""独立导航轨：在 546..680 px 区间（175% 缩放实测约 576 px）验证动态阈值与紧凑排布。"""
from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QEventLoop, Qt, QTimer
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from minxi.gui import theme  # noqa: E402
from minxi.gui.widgets import IconRail  # noqa: E402

OUT = Path(__file__).resolve().parent


def pump(ms=60):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def overlaps(a, b) -> bool:
    return a.intersects(b)


app = QApplication(sys.argv)
theme.apply_theme(app, "dark")
rail = IconRail()
rail.show()
pump(100)
print("normal_min_h:", rail._normal_min_h(), "main:", len(rail._main), "bottom:", len(rail._bottom))
for h in list(range(240, 830, 10)):
    rail.resize(76, h)
    pump(12)
    assert rail.height() == h
    items = list(rail._entries())
    bad = []
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            if overlaps(items[i][1], items[j][1]):
                bad.append((items[i][0], items[j][0]))
    sw = rail.theme_switch.geometry()
    for k, r in items:
        if overlaps(r, sw):
            bad.append((k, "switch"))
        if r.top() < -0.01 or r.bottom() > h + 0.01:
            bad.append((k, "oob"))
        if rail._key_at(r.center()) != k:
            bad.append((k, "hit"))
        if r.right() > rail.width() + 0.01:
            bad.append((k, "oob_x"))
    assert not bad, (h, rail._compact(), bad)
print("layout sweep 240..820 ok")
for h in (576, 620, 674, 700):
    rail.resize(76, h)
    pump(60)
    rail.select_key("settings")
    rail._hover = None
    pump(40)
    img = rail.grab().toImage()
    img.scaled(152, h * 2, Qt.AspectRatioMode.KeepAspectRatio,
               Qt.TransformationMode.SmoothTransformation).save(str(OUT / f"rail_fixed_{h}.png"))
    items = list(rail._entries())
    print(h, "compact=", rail._compact(), "item_h=", round(items[0][1].height(), 1),
          "settings=", [tuple(round(v, 1) for v in dict(items)["settings"].getRect())],
          "switch=", rail.theme_switch.geometry().getRect(), "toggle_vis=", rail.toggle.isVisible())
print("OK")
