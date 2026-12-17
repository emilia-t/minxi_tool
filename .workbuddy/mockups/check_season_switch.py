"""离屏自检：多季番剧在动漫仓库详情页的季度切换条。"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

SCRATCH = Path(tempfile.mkdtemp(prefix="mx_season_gui_"))
os.environ["APPDATA"] = str(SCRATCH / "appdata")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.makedirs(os.environ["APPDATA"], exist_ok=True)
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
TMP = SCRATCH

from tests.fixture_mkv import write_mkv  # noqa: E402
from minxi.core import library as library_mod  # noqa: E402

TV = TMP / "anime" / "B番剧"
MOVIE = TMP / "anime" / "A剧场版"
TV.mkdir(parents=True)
MOVIE.mkdir(parents=True)

sg = TV / "命运石之门"
write_mkv(sg / "第一季" / "[Sub] Steins;Gate - 01 [1080p].mkv")
write_mkv(sg / "第一季" / "[Sub] Steins;Gate - 02 [1080p].mkv")
write_mkv(sg / "第二季" / "[Sub] Steins;Gate 0 - 01 [1080p].mkv")
write_mkv(sg / "第二季" / "[Sub] Steins;Gate 0 - 02 [1080p].mkv")
write_mkv(sg / "剧场版" / "[Sub] Steins;Gate The Movie [1080p].mkv")
write_mkv(TV / "异世界舅舅" / "[Sub] Isekai Ojisan - 01 [1080p].mkv")
for i in range(1, 16):
    write_mkv(TV / f"单季作品{i:02d}" / f"[Sub] Single {i:02d} - 01 [1080p].mkv")

scan_result = library_mod.scan(str(TV), str(MOVIE))
idx = library_mod.build(scan_result, mode="local")
INDEX = TMP / "index.json"
library_mod.save_index(idx, INDEX)

SHOTS = Path(__file__).resolve().parent
SHOTS.mkdir(parents=True, exist_ok=True)

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtGui import QColor  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from minxi.gui import theme  # noqa: E402
from minxi.gui.main_window import MainWindow  # noqa: E402

app = QApplication(sys.argv[:1])
theme.apply_theme(app, "dark")
win = MainWindow()
win.cfg.library_index_path = str(INDEX)
win.cfg.library_tv_root = str(TV)
win.cfg.library_movie_root = str(MOVIE)
win.resize(1440, 900)
win.show()
QTest.qWait(300)
win._on_tool("warehouse")
QTest.qWait(300)

view = win.warehouse_view
cards = view.cards
panel = win.detail_panel
lib = view.library()
works = lib["works"]
multi = [w for w in works if w.get("series_id")]
series = library_mod.series_works(lib, multi[0])
print("series works:", [(w["id"], w["season_label"], w["stats"].get("video_count")) for w in series])
ids = [w["id"] for w in series]
single = next(w for w in works if not w.get("series_id"))
print("card_count:", cards.card_count(), "single:", single["id"])

errors = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("PASS " if cond else "FAIL ") + name + (f" :: {detail}" if detail else ""))
    if not cond:
        errors.append(name)


def card_of(work_id: str):
    return next(c for c in cards._cards if c.work_id == work_id)


def shot(name: str) -> None:
    path = SHOTS / name
    win.grab().save(str(path))
    print("shot:", path)


# 1) 点第一季卡片（滚到可见再点）
first_card = card_of(ids[0])
cards.select(ids[0])
cards.ensure_visible(ids[0])
QTest.qWait(150)
QTest.mouseClick(first_card, Qt.MouseButton.LeftButton, pos=first_card.rect().center())
QTest.qWait(650)
sw = panel.season_switcher
check("panel showing first", panel.is_showing() and panel.work_id == ids[0], panel.work_id)
check("switcher visible", sw.isVisible())
check("button count", len(sw._buttons) == len(series), str(len(sw._buttons)))
labels = [b.text() for b in sw._buttons]
check("button labels", labels == [w["season_label"] for w in series], str(labels))
checked = [b.text() for b in sw._buttons if b.isChecked()]
check("first checked", checked == [series[0]["season_label"]], str(checked))
check("first title label", series[0]["title"] in panel.title_label.text(), panel.title_label.text())
check("first card selected", first_card._selected)
shot("season_01_dark_s1.png")
sw.grab().save(str(SHOTS / "sw_dark_s1.png"))

# 像素采样：选中 / 未选按钮背景应有差异
sw_img = sw.grab().toImage()
b0, b1 = sw._buttons[0], sw._buttons[1]


def pixel(widget, qimage, dx: int = 8, dy: int = 14) -> QColor:
    g = widget.geometry()
    x = g.x() + dx
    y = g.y() + dy
    if x < 0 or y < 0 or x >= qimage.width() or y >= qimage.height():
        raise RuntimeError(f"sample out of image: ({x},{y}) vs {qimage.width()}x{qimage.height()}")
    return QColor(qimage.pixel(x, y))


c0 = pixel(b0, sw_img)
c1 = pixel(b1, sw_img)
check("dark checked/unchecked colors differ", c0.name() != c1.name(), f"{c0.name()} vs {c1.name()}")

# 2) 点击第二季按钮
btn2 = sw._buttons[1]
QTest.mouseClick(btn2, Qt.MouseButton.LeftButton, pos=btn2.rect().center())
QTest.qWait(500)
check("panel switched to season2", panel.work_id == ids[1], panel.work_id)
check("season2 title label", "Steins;Gate 0" in panel.title_label.text() or series[1]["title"] in panel.title_label.text(), panel.title_label.text())
check("season2 card selected", card_of(ids[1])._selected and not first_card._selected)
checked = [b.text() for b in sw._buttons if b.isChecked()]
check("season2 button checked", checked == [series[1]["season_label"]], str(checked))
# 卡片是否滚到可视区
vp = cards.scroll.viewport()
pos_in_vp = card_of(ids[1]).mapTo(vp, QPoint(0, 0))
check(
    "card scrolled into viewport",
    0 <= pos_in_vp.y() <= vp.height() - 40,
    f"y={pos_in_vp.y()} vp_h={vp.height()} card_rect_top={card_of(ids[1]).geometry().top()}",
)
shot("season_02_dark_s2.png")
sw.grab().save(str(SHOTS / "sw_dark_s2.png"))

# 3) 点击剧场版按钮
btn3 = sw._buttons[2]
QTest.mouseClick(btn3, Qt.MouseButton.LeftButton, pos=btn3.rect().center())
QTest.qWait(500)
check("panel switched to movie", panel.work_id == ids[2], panel.work_id)
shot("season_03_dark_movie.png")

# 4) 切回第一季，验证从第二季切回再点第一季
btn1 = sw._buttons[0]
QTest.mouseClick(btn1, Qt.MouseButton.LeftButton, pos=btn1.rect().center())
QTest.qWait(500)
check("panel switched back to season1", panel.work_id == ids[0], panel.work_id)

# 5) 单季作品：切换条应隐藏
single_card = card_of(single["id"])
cards.select(single["id"])
cards.ensure_visible(single["id"])
QTest.qWait(150)
QTest.mouseClick(single_card, Qt.MouseButton.LeftButton, pos=single_card.rect().center())
QTest.qWait(500)
check("single work shown", panel.work_id == single["id"], panel.work_id)
check("switcher hidden for single", not sw.isVisible())
shot("season_04_dark_single.png")

# 6) 浅色主题：重新选中多季第一季，检查样式刷新与像素
win.toggle_theme()
QTest.qWait(300)
cards.select(ids[0])
QTest.qWait(50)
QTest.mouseClick(card_of(ids[0]), Qt.MouseButton.LeftButton, pos=card_of(ids[0]).rect().center())
QTest.qWait(500)
check("light mode panel", panel.work_id == ids[0] and sw.isVisible(), panel.work_id)
sw_img = sw.grab().toImage()
lb0, lb1 = sw._buttons[0], sw._buttons[1]
c0 = pixel(lb0, sw_img)
c1 = pixel(lb1, sw_img)
check("light checked/unchecked colors differ", c0.name() != c1.name(), f"{c0.name()} vs {c1.name()}")
shot("season_05_light_s1.png")
sw.grab().save(str(SHOTS / "sw_light_s1.png"))
# 浅色下切到第二季并再确认
QTest.mouseClick(lb1, Qt.MouseButton.LeftButton, pos=lb1.rect().center())
QTest.qWait(500)
check("light switched to season2", panel.work_id == ids[1], panel.work_id)
shot("season_06_light_s2.png")
sw.grab().save(str(SHOTS / "sw_light_s2.png"))

# 互斥校验
check("mutual exclusive", sum(1 for b in sw._buttons if b.isChecked()) == 1)

print("ERRORS:", errors)
sys.exit(1 if errors else 0)
