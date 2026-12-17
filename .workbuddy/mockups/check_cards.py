import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from PySide6.QtCore import QEventLoop, QTimer, Qt
from PySide6.QtWidgets import QApplication
from minxi.gui import theme
from minxi.gui.main_window import MainWindow

def pump(ms=150):
    loop = QEventLoop(); QTimer.singleShot(ms, loop.quit); loop.exec()

app = QApplication(sys.argv)
theme.apply_theme(app, "dark")
w = MainWindow()
w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
w.resize(1360, 900); w.show(); pump(200)
w._on_tool("library"); pump(200)
v = w.library_view
print("initial mode", v.page_mode(), v.stack.currentWidget() is v.build_page)
v.fab.click(); pump(250)
c = v.cards_page
print("cards mode", v.page_mode(), v.stack.currentWidget() is v.cards_page, "cols", c.column_count(), "cards", c.card_count())
btns = c._filter_buttons
btns["tv"].click(); pump(120)
print("tv filter:", c.current_filter(), c.card_count(), {x.category for x in c._cards}, [b.text() for b in btns.values()], [b.isChecked() for b in btns.values()])
btns["movie"].click(); pump(120)
print("movie filter:", c.current_filter(), c.card_count(), {x.category for x in c._cards})
# 再次点击已选中的按钮不应取消
btns["movie"].click(); pump(80)
print("re-click movie:", c.current_filter(), c.card_count(), btns["movie"].isChecked())
btns["all"].click(); pump(120)
print("all:", c.current_filter(), c.card_count())
# 选中态
wid = c._cards[5].work_id
c._cards[5].clicked.emit(wid)
print("selected:", wid, [x._selected for x in c._cards[:7]])
# 滚动到底，检查最后一排没有被悬浮键压住
bar = c.scroll.verticalScrollBar()
bar.setValue(bar.maximum()); pump(150)
last = c._cards[-1]
print("scroll max", bar.maximum(), "content h", c.host.height(), "last card bottom", last.geometry().bottom(), "viewport h", c.scroll.viewport().height())
# 空状态
saved = c._library
c.set_library(None, v._index_path); pump(120)
print("empty:", c.card_count(), c._empty is not None, c.meta_label.text(), [b.isEnabled() for b in btns.values()], [b.text() for b in btns.values()])
c.set_library(saved, v._index_path); pump(150)
print("restored:", c.card_count(), c.current_filter())
# 离线后收起卡片页，仍回到构建页初始
print("fab label:", v.fab.label(), v.fab.size().toTuple())
