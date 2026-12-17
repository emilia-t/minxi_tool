"""离屏自检：不同窗口高度（含 175% 缩放下的逻辑高度）下左侧导航轨不重叠且可点击。"""
from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QEventLoop, QPoint, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from minxi.gui import theme  # noqa: E402
from minxi.gui.main_window import MainWindow  # noqa: E402

OUT = Path(__file__).resolve().parent


def pump(ms: int = 120) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def overlaps(a, b) -> bool:
    return a.intersects(b) and not (a & b).isEmpty()


def main() -> None:
    app = QApplication(sys.argv)
    theme.apply_theme(app, "dark")
    w = MainWindow()
    w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    w.resize(1440, 900)
    w.show()
    pump(220)
    rail = w.rail
    print("main tools:", len(rail._main), "bottom:", len(rail._bottom),
          "normal_min_h:", rail._normal_min_h(), "rail h:", rail.height())

    chosen: list[str] = []
    rail.chosen.connect(chosen.append)

    for win_h in (1000, 900, 800, 766, 740, 720, 700, 690, 686, 680, 675, 674, 673,
                  660, 640, 620, 600, 560, 520, 480, 440, 400, 360, 330, 300, 270):
        w.resize(1440, win_h)
        pump(80)
        items = list(rail._entries())
        rects = [(k, r) for k, r in items]
        compact = rail._compact()
        bad = []
        for i in range(len(rects)):
            for j in range(i + 1, len(rects)):
                if overlaps(rects[i][1], rects[j][1]):
                    bad.append((rects[i][0], rects[j][0]))
        sw = rail.theme_switch.geometry()
        for k, r in rects:
            if overlaps(r, sw):
                bad.append((k, "theme_switch"))
            if r.top() < 0 or r.bottom() > rail.height():
                bad.append((k, "out_of_bounds"))
        tg = rail.toggle.geometry()
        if not compact:
            for k, r in rects[: len(rail._main)]:
                if overlaps(r, tg):
                    bad.append((k, "toggle"))
        # 每个条目的中心必须命中自己
        miss = []
        for k, r in rects:
            hit = rail._key_at(r.center())
            if hit != k:
                miss.append((k, hit))
        print(f"win={win_h:4d} rail={rail.height():3d} compact={compact} items={len(rects)} "
              f"item_h={rects[0][1].height():.1f} bad={bad} miss={miss}")
        assert not bad and not miss, (win_h, bad, miss)

    # 175% 缩放下的逻辑窗口高度：逐一点击设置 / 动漫管理 / 动漫仓库 应正常命中
    for win_h in (766, 680, 620, 560):
        w.resize(1440, win_h)
        pump(80)
        rail = w.rail
        for key in ("library", "warehouse", "settings", "anime"):
            rect = dict(rail._entries())[key]
            chosen.clear()
            QTest.mouseClick(rail, Qt.MouseButton.LeftButton, pos=rect.center().toPoint())
            pump(60)
            assert chosen == [key], (win_h, key, chosen, rect)
        print("clicks ok at win_h", win_h, "rail", rail.height())
        if win_h in (766, 620):
            w.grab().save(str(OUT / f"rail_fixed_{win_h}.png"))
    print("ALL OK")


if __name__ == "__main__":
    main()
