import sys, time
from pathlib import Path
from PySide6.QtCore import QEventLoop, Qt, QTimer
from PySide6.QtWidgets import QApplication
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from minxi.gui import theme
from minxi.gui.main_window import MainWindow
OUT = Path(__file__).resolve().parent

def pump(ms=120):
    loop = QEventLoop(); QTimer.singleShot(ms, loop.quit); loop.exec()

app = QApplication(sys.argv)
theme.apply_theme(app, "dark")
w = MainWindow(); w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True); w.resize(1440, 900); w.show(); pump(240)
w._on_tool("warehouse"); pump(240)
view = w.warehouse_view; cards = view.cards; panel = w.detail_panel
lib = view.library(); idx = view.index_path()
t0 = time.time()
max_entries = (0, "")
for work in lib["works"]:
    panel._populate(work, idx, reset_scroll=False)
    n = len(panel.resource_list._entries)
    if n > max_entries[0]: max_entries = (n, work["id"])
print("populated all", len(lib["works"]), "works in %.2fs; max entries:" % (time.time() - t0), max_entries)

# 最小宽度下检查按钮 / 正文不溢出
card = cards._cards[3]
card.clicked.emit(card.work_id); pump(330)
w._apply_dock_width(300); pump(220)
panel.grab().save(str(OUT / "detail_dark_300.png"))
body_w = panel.scroll.viewport().width()
print("viewport:", body_w, "body:", panel.body.width())
for b in (panel.open_dir_btn, panel.meta_btn, panel.library_btn):
    g = b.geometry(); print(b.text(), g.getRect(), "right ok:", g.right() <= panel.body.width())
print("hero:", panel.hero.geometry().getRect(), "stats:", panel.stats.geometry().getRect())
# 滚动到底看列表底部
bar = panel.scroll.verticalScrollBar(); bar.setValue(bar.maximum()); pump(150)
print("scroll max:", bar.maximum(), "body h:", panel.body.height())
panel.grab().save(str(OUT / "detail_dark_300_bottom.png"))
print("OK")
