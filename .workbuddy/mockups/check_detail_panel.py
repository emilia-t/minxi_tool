"""离屏自检：动漫仓库右侧详情抽屉（动效、尺寸跟随、隐藏/重复选中、内容与主题）。"""
from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QEventLoop, QPoint, QTimer, Qt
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


def main() -> None:
    app = QApplication(sys.argv)
    theme.apply_theme(app, "dark")
    window = MainWindow()
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    window.resize(1440, 900)
    window.show()
    pump(260)

    window._on_tool("warehouse")
    pump(260)
    view = window.warehouse_view
    cards = view.cards
    panel = window.detail_panel
    dock = window.dock
    print("dock size:", dock.size().toTuple(), "panel visible:", panel.isVisible(), "state:", panel._state)
    print("cards:", cards.card_count(), "cols:", cards.column_count(), "dock w:", window.dock_width())

    # 1) 初始隐藏
    assert not panel.isVisible(), "初始不应显示详情"

    # 2) 单击第一张卡片 → 滑入
    first = cards._cards[0]
    first_id = first.work_id
    print("click card:", first_id, "|", first.title)
    QTest.mouseClick(first, Qt.MouseButton.LeftButton, pos=first.rect().center())
    pump(70)
    mid_x = panel.x()
    mid_state = panel._state
    print("mid-anim:", mid_state, "x:", mid_x, "visible:", panel.isVisible(), "w:", panel.width())
    assert panel.isVisible() and mid_state == "showing" and mid_x > 0, "应从右向左滑入"
    pump(320)
    print("shown:", panel._state, "geom:", panel.geometry().getRect(), "dock:", dock.size().toTuple())
    assert panel._state == "shown"
    assert panel.geometry().getRect() == (0, 0, dock.width(), dock.height()), "尺寸应与终端完全一致"
    assert panel.title_label.text() == first.title
    assert panel.isAncestorOf(panel.scroll)
    print("content:", panel.title_label.text(), "|", panel.orig_label.text(), "|", panel.section_count.text())
    print("stats:", {k: (t.caption, t.value, t.tone) for k, t in panel.stats._tiles.items()})
    print("entries:", len(panel.resource_list._entries), "height:", panel.resource_list.height())
    window.grab().save(str(OUT / "detail_dark_window.png"))
    panel.grab().save(str(OUT / "detail_dark_panel.png"))

    # 3) 重复选中同一张卡（已展开）
    QTest.mouseClick(first, Qt.MouseButton.LeftButton, pos=first.rect().center())
    pump(120)
    assert panel._state == "shown" and panel.x() == 0 and panel.work_id == first_id

    # 4) 拖宽（与终端一致）
    window._apply_dock_width(560)
    pump(200)
    print("width 560 -> dock:", dock.width(), "panel:", panel.geometry().getRect(), "splitter:", window.body_split.sizes())
    assert panel.width() == dock.width() and panel.height() == dock.height() and panel.x() == 0
    window.grab().save(str(OUT / "detail_dark_wide.png"))

    window._apply_dock_width(310)
    pump(200)
    print("width 310 -> dock:", dock.width(), "panel:", panel.geometry().getRect())
    assert panel.width() == dock.width() and panel.x() == 0
    panel.grab().save(str(OUT / "detail_dark_narrow.png"))

    window._apply_dock_width(348)
    pump(200)

    # 5) 点击左上角按钮 → 向右滑出
    panel.close_btn.click()
    pump(70)
    hide_x = panel.x()
    print("mid-hide:", panel._state, "x:", hide_x, "visible:", panel.isVisible())
    assert panel._state == "hiding" and hide_x > 0 and panel.isVisible()
    pump(320)
    print("hidden:", panel._state, "visible:", panel.isVisible(), "selected:", cards._selected_id)
    assert panel._state == "hidden" and not panel.isVisible()
    assert cards._selected_id == first_id

    # 6) 再次单击同一张卡 → 重新滑入（哪怕重复选中同一个）
    QTest.mouseClick(first, Qt.MouseButton.LeftButton, pos=first.rect().center())
    pump(340)
    print("reopen same:", panel._state, "visible:", panel.isVisible(), "x:", panel.x(), "work:", panel.work_id)
    assert panel._state == "shown" and panel.isVisible() and panel.work_id == first_id

    # 7) 单击另一张卡 → 内容切换
    second = cards._cards[2]
    QTest.mouseClick(second, Qt.MouseButton.LeftButton, pos=second.rect().center())
    pump(160)
    print("switch card:", second.work_id, "-> title:", panel.title_label.text())
    assert panel.work_id == second.work_id and panel.title_label.text() == second.title
    assert panel._state == "shown"

    # 8) 白昼主题
    theme.apply_theme(app, "light")
    window._refresh_theme_all()
    pump(200)
    window.grab().save(str(OUT / "detail_light_window.png"))
    panel.grab().save(str(OUT / "detail_light_panel.png"))
    theme.apply_theme(app, "dark")
    window._refresh_theme_all()
    pump(160)

    # 9) 剧场版 + 章节提示（空之境界）
    movie = next((c for c in cards._cards if "空之境界" in c.work_id), None)
    if movie is None:
        cards._filter_buttons["movie"].click()
        pump(200)
        movie = next((c for c in cards._cards if "空之境界" in c.work_id), None)
    assert movie is not None
    movie.clicked.emit(movie.work_id)
    pump(360)
    print("movie:", movie.work_id, "chapters visible:", panel.chapters_label.isVisible(), "|", panel.chapters_label.text()[:60])
    window.grab().save(str(OUT / "detail_movie_dark.png"))
    assert panel.chapters_label.isVisible()

    # 10) 未匹配元数据作品
    unmatched = next((c for c in cards._cards if not c.matched), None)
    if unmatched is not None:
        unmatched.clicked.emit(unmatched.work_id)
        pump(260)
        print("unmatched:", unmatched.work_id, "badge visible:", panel.unmatched_badge.isVisible(), "meta visible:", panel.meta_label.isVisible())
        assert panel.unmatched_badge.isVisible() and not panel.meta_label.isVisible()
        panel.grab().save(str(OUT / "detail_unmatched_dark.png"))

    # 11) 切到别的工具页 → 立即隐藏；回来保持隐藏；单击重新滑入
    window._on_tool("library")
    pump(120)
    assert not panel.isVisible() and panel._state == "hidden"
    window._on_tool("warehouse")
    pump(240)
    assert not panel.isVisible() and panel._state == "hidden"
    cards = window.warehouse_view.cards
    card = cards._cards[0]
    QTest.mouseClick(card, Qt.MouseButton.LeftButton, pos=card.rect().center())
    pump(340)
    assert panel.isVisible() and panel._state == "shown"
    print("nav away/back ok; shown again:", panel.work_id)
    print("ALL OK")


if __name__ == "__main__":
    main()
