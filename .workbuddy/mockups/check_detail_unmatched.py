import copy, sys
from pathlib import Path
from PySide6.QtCore import QEventLoop, Qt, QTimer
from PySide6.QtWidgets import QApplication
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from minxi.gui import theme
from minxi.gui.main_window import MainWindow
OUT = Path(__file__).resolve().parent

def pump(ms=150):
    loop = QEventLoop(); QTimer.singleShot(ms, loop.quit); loop.exec()

app = QApplication(sys.argv)
theme.apply_theme(app, "dark")
w = MainWindow(); w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True); w.resize(1440, 900); w.show(); pump(250)
w._on_tool("warehouse"); pump(250)
view = w.warehouse_view; cards = view.cards; panel = w.detail_panel
lib = copy.deepcopy(view.library())
target = next(x for x in lib["works"] if x["id"] == "tv:Clannad after story 第二部")
target["metadata"] = None
view._install(lib)
pump(200)
card = next(c for c in cards._cards if c.work_id == target["id"])
print("unmatched card:", card.work_id, "matched:", card.matched)
card.clicked.emit(card.work_id); pump(350)
print("state:", panel._state, "badge:", panel.unmatched_badge.isVisible(), "hint:", panel.unmatched_hint.isVisible(), "meta:", panel.meta_label.isVisible())
print("title:", panel.title_label.text(), "| orig:", repr(panel.orig_label.text()), "| entries:", len(panel.resource_list._entries))
panel.grab().save(str(OUT / "detail_unmatched_dark.png"))
panel.close_btn.click(); pump(300)
print("after hide visible:", panel.isVisible(), "dock visible:", w.dock.isVisible(), "console visible:", w.console.isVisible())
assert not panel.isVisible() and w.dock.isVisible() and w.console.isVisible()
card.clicked.emit(card.work_id); pump(350)
w._apply_dock_width(300); pump(180)
print("min width:", w.dock.width(), panel.geometry().getRect())
assert panel.width() == w.dock.width() and panel.x() == 0
print("OK")
