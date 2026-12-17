"""离屏渲染动漫管理两页（真机索引），用于对照设计稿自查。"""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import Qt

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
    window.resize(1360, 900)
    window.show()
    pump(200)
    # 埋点：切到动漫管理页并等布局完成
    window._on_tool("library")
    pump(200)
    view = window.library_view
    view.refresh_settings()
    pump(150)
    print("view size:", view.size().toTuple(), "| viewport:", view.cards_page.scroll.viewport().width())
    print("mode:", view.page_mode(), "| fab:", view.fab.label(), view.fab.size().toTuple())
    print("cards:", view.cards_page.card_count(), "cols:", view.cards_page.column_count())
    print("filter texts:", [b.text() for b in view.cards_page._filter_buttons.values()])
    print("meta:", view.cards_page.meta_label.text())
    print("works tree rows:", view.works_tree.topLevelItemCount())

    # 1) 初始 = 扫描构建页（深色）
    view.grab().save(str(OUT / "render_build_dark.png"))

    # 2) 切到卡片列表（深色）
    view.fab.click()
    pump(250)
    print("after toggle -> mode:", view.page_mode(), "| fab:", view.fab.label())
    view.refresh_theme()
    pump(120)
    view.grab().save(str(OUT / "render_cards_dark.png"))

    # 3) 筛选：剧场版
    cards = view.cards_page
    cards.set_filter("movie")
    pump(150)
    kinds = {c.category for c in cards._cards}
    print("movie filter -> count:", cards.card_count(), "cats:", kinds)
    view.grab().save(str(OUT / "render_cards_movie_dark.png"))
    cards.set_filter("all")
    pump(120)

    # 4) 白昼主题下的卡片页
    theme.apply_theme(app, "light")
    window._refresh_theme_all()
    pump(200)
    view.grab().save(str(OUT / "render_cards_light.png"))

    # 5) 窄窗：一列
    window.resize(1020, 860)
    pump(250)
    print("narrow viewport cards cols:", cards.column_count(), "viewport:", cards.scroll.viewport().width())
    view.grab().save(str(OUT / "render_cards_light_narrow.png"))

    # 6) 双击卡片 -> 回到构建页并选中
    theme.apply_theme(app, "dark")
    window._refresh_theme_all()
    window.resize(1360, 900)
    pump(200)
    target = cards._cards[1].work_id
    cards._cards[1].activated.emit(target)
    pump(200)
    print("after activate -> mode:", view.page_mode(), "| selected:", view._selected_id, "| target:", target)
    view.grab().save(str(OUT / "render_build_selected_dark.png"))


if __name__ == "__main__":
    main()
