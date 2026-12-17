"""离屏自检：动漫仓库独立页 + 动漫管理页无悬浮键，真实索引渲染截图。"""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QEventLoop, Qt, QTimer
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from minxi import app as app_mod  # noqa: E402
from minxi.gui import theme  # noqa: E402
from minxi.gui.main_window import TOOL_CRUMBS, MainWindow  # noqa: E402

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
    pump(220)

    print("tools:", [(s.key, s.name) for s in app_mod.TOOLS])
    print("views:", len(window._views), "| crumbs warehouse:", TOOL_CRUMBS.get("warehouse"))
    print("nav order:", [b.key for b in window.rail._buttons] if hasattr(window.rail, "_buttons") else sorted(window.rail.__dict__.keys()))

    # 动漫管理页：不再有切换键 / 页栈
    window._on_tool("library")
    pump(220)
    v = window.library_view
    print("library has fab/stack:", hasattr(v, "fab"), hasattr(v, "stack"), "cards_page:", hasattr(v, "cards_page"))
    print("library works rows:", v.works_tree.topLevelItemCount())
    v.grab().save(str(OUT / "warehouse_library_dark.png"))

    # 动漫仓库页
    window._on_tool("warehouse")
    pump(260)
    w = window.warehouse_view
    cards = w.cards
    print("warehouse current:", window.stack.currentWidget() is w)
    print("warehouse cards:", cards.card_count(), "cols:", cards.column_count())
    print("filters:", [b.text() for b in cards._filter_buttons.values()], "| meta:", cards.meta_label.text())
    print("viewport:", cards.scroll.viewport().width(), "| status:", repr(cards.status.text()))
    w.grab().save(str(OUT / "warehouse_cards_dark.png"))

    # 筛选
    cards._filter_buttons["movie"].click()
    pump(160)
    print("movie:", cards.card_count(), {c.category for c in cards._cards}, [b.isChecked() for b in cards._filter_buttons.values()])
    w.grab().save(str(OUT / "warehouse_cards_movie_dark.png"))
    cards._filter_buttons["tv"].click()
    pump(160)
    print("tv:", cards.card_count(), {c.category for c in cards._cards})
    cards._filter_buttons["all"].click()
    pump(160)
    print("all:", cards.card_count())

    # 白昼
    theme.apply_theme(app, "light")
    window._refresh_theme_all()
    pump(200)
    w.grab().save(str(OUT / "warehouse_cards_light.png"))

    # 窄窗
    window.resize(1020, 860)
    pump(240)
    print("narrow cols:", cards.column_count())
    w.grab().save(str(OUT / "warehouse_cards_light_narrow.png"))

    # 双击卡片 → 切到动漫管理页并选中
    theme.apply_theme(app, "dark")
    window._refresh_theme_all()
    window.resize(1360, 900)
    pump(220)
    target = cards._cards[3].work_id
    cards._cards[3].activated.emit(target)
    pump(260)
    print(
        "after activate -> current is library:",
        window.stack.currentWidget() is window.library_view,
        "| target:", target,
        "| selected:", v._selected_id,
        "| detail rows:", v.detail_tree.topLevelItemCount(),
    )

    # 空索引状态：临时改索引路径
    saved = window.cfg.library_index_path
    window.cfg.library_index_path = str(OUT / "不存在的索引.json")
    window._on_tool("warehouse")
    pump(150)
    print("empty state:", cards.card_count(), cards._empty is not None, [b.isEnabled() for b in cards._filter_buttons.values()])
    w.grab().save(str(OUT / "warehouse_cards_empty_dark.png"))
    window.cfg.library_index_path = saved


if __name__ == "__main__":
    main()
