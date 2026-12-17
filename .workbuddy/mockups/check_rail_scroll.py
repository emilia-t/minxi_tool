"""独立导航轨：菜单按钮超出设置区上沿时显示滚动条，验证布局、滚轮、拖动、点击与展开。"""
from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QEventLoop, QPoint, QPointF, Qt, QTimer
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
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


app = QApplication(sys.argv)
theme.apply_theme(app, "dark")
rail = IconRail()
rail.show()
pump(100)
print("normal_min_h:", rail._normal_min_h(), "main:", len(rail._main), "bottom:", len(rail._bottom))


def visible_main_rects():
    return [(k, rail._main_rect(i)) for i, (k, _n) in enumerate(rail._main)]


# 1) 高度全扫描：布局不重叠、滚动条按需出现、滑块在轨道内
for h in list(range(240, 840, 10)):
    rail.resize(76, h)
    pump(12)
    assert rail.height() == h
    has_scroll = rail._has_scrollbar()
    should = rail._max_scroll() > 0.5
    assert has_scroll == should
    view_top = rail._viewport_top()
    view_bottom = rail._viewport_bottom()
    bottom_top = rail._bottom_top()
    assert view_bottom <= bottom_top - 8 + 0.01, (h, view_bottom, bottom_top)
    sw = rail.theme_switch.geometry()
    for i in range(len(rail._bottom)):
        r = rail._bottom_rect(i)
        assert r.bottom() <= sw.top(), (h, "bottom", i)
        assert r.top() >= bottom_top - 0.01
    if rail._toggle_visible():
        tg = rail.toggle.geometry()
        assert rail.toggle.isVisible()
        assert tg.bottom() <= view_top + 0.01, (h, tg.bottom(), view_top)
    else:
        assert not rail.toggle.isVisible()
    if has_scroll:
        thumb = rail._scrollbar_thumb()
        track = rail._scrollbar_track()
        assert thumb is not None and track is not None
        assert thumb.top() >= track.top() - 0.01 and thumb.bottom() <= track.bottom() + 0.01
        assert thumb.height() >= 25.9 and thumb.x() > 68.0, (h, thumb)
        # 收起态滑条不压住条目右沿（x=8+60=68）
        assert rail._main_rect(0).right() <= 68.01
    # 可见主条目中心命中正确，底部设置始终命中
    for i, (k, _n) in enumerate(rail._main):
        r = rail._main_rect(i)
        if r.top() >= view_top and r.bottom() <= view_bottom:
            assert rail._key_at(r.center()) == k, (h, k, rail._key_at(r.center()))
    assert rail._key_at(rail._bottom_rect(0).center()) == "settings"
print("layout sweep 240..830 ok")

# 2) 576px（175% 缩放对应高度）：应出现滚动条，默认不隐藏展开按钮
rail.resize(76, 576)
pump(80)
rail._scroll_to(0, animate=False)
print("576: toggle_vis=", rail._toggle_visible(), "scrollbar=", rail._has_scrollbar(),
      "content=", rail._content_h(), "view_h=", rail._viewport_h(), "max_scroll=", rail._max_scroll())
assert rail._toggle_visible() and rail._has_scrollbar()
assert abs(rail._max_scroll() - (492.0 - 394.0)) < 0.01
rail.select_key("settings")
pump(40)
img = rail.grab().toImage()
img.scaled(152, 1152, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation).save(
    str(OUT / "rail_scroll_576_top.png")
)

# 3) 滚轮向下：动画结束后滚到底，最后一项完整可见、设置仍固定
pos = QPointF(38, 250)
ev = QWheelEvent(pos, rail.mapToGlobal(pos.toPoint()), QPoint(0, 0), QPoint(0, -120),
                 Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                 Qt.ScrollPhase.NoScrollPhase, False)
app.sendEvent(rail, ev)
pump(260)
last = rail._main_rect(len(rail._main) - 1)
print("after wheel:", round(rail.scroll_value(), 1), "max", round(rail._max_scroll(), 1),
      "last rect:", tuple(round(v, 1) for v in last.getRect()))
assert 60.0 < rail.scroll_value() <= rail._max_scroll() + 0.01
# 再滚一格应到达底部并夹在最大滚动值
ev2 = QWheelEvent(pos, rail.mapToGlobal(pos.toPoint()), QPoint(0, 0), QPoint(0, -120),
                  Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                  Qt.ScrollPhase.NoScrollPhase, False)
app.sendEvent(rail, ev2)
pump(260)
print("after wheel2:", round(rail.scroll_value(), 1), "/", round(rail._max_scroll(), 1))
assert abs(rail.scroll_value() - rail._max_scroll()) <= 0.5
last = rail._main_rect(len(rail._main) - 1)
assert abs(last.bottom() - rail._viewport_bottom()) <= 1.0, (last.bottom(), rail._viewport_bottom())
assert rail._key_at(last.center()) == "warehouse"
assert rail._key_at(rail._bottom_rect(0).center()) == "settings"
img = rail.grab().toImage()
img.scaled(152, 1152, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation).save(
    str(OUT / "rail_scroll_576_bottom.png")
)

# 4) 拖动滑块：从顶部拖到底部，再点轨道回到上方
rail._scroll_to(0, animate=False)
pump(30)
thumb = rail._scrollbar_thumb()
QTest.mousePress(rail, Qt.MouseButton.LeftButton, pos=thumb.center().toPoint())
pump(20)
assert rail._dragging_scroll
track = rail._scrollbar_track()
QTest.mouseMove(rail, QPoint(int(thumb.center().x()), int(track.bottom() - 2)))
pump(40)
QTest.mouseRelease(rail, Qt.MouseButton.LeftButton, pos=QPoint(int(thumb.center().x()), int(track.bottom() - 2)))
pump(40)
print("after drag:", round(rail.scroll_value(), 1), "/", round(rail._max_scroll(), 1))
assert abs(rail.scroll_value() - rail._max_scroll()) <= 1.0
# 点击轨道上方 → 翻到上半段
QTest.mouseClick(rail, Qt.MouseButton.LeftButton, pos=QPoint(int(track.center().x()), int(track.top() + 4)))
pump(40)
print("after track click:", round(rail.scroll_value(), 1))
assert rail.scroll_value() < rail._max_scroll() * 0.6

# 5) 选中滚出视野的条目会自动滚回可见
rail._scroll_to(rail._max_scroll(), animate=False)
pump(20)
rail.select_key("rename")
pump(40)
r0 = rail._main_rect(0)
assert r0.top() >= rail._viewport_top() - 0.5 and r0.bottom() <= rail._viewport_bottom() + 0.5, r0.getRect()
print("ensure visible:", round(rail.scroll_value(), 1), r0.getRect())

# 6) 点击可见条目 / 设置始终命中正确
chosen = []
rail.chosen.connect(chosen.append)
first = rail._main_rect(0)
QTest.mouseClick(rail, Qt.MouseButton.LeftButton, pos=first.center().toPoint())
pump(40)
assert chosen == ["rename"], chosen
QTest.mouseClick(rail, Qt.MouseButton.LeftButton, pos=rail._bottom_rect(0).center().toPoint())
pump(40)
assert chosen[-1] == "settings"
print("clicks ok:", chosen)

# 7) 展开态：右侧为滚动条留位，条目右沿不压滑块
rail._scroll_to(0, animate=False)
rail.select_key("rename")
rail.set_expanded(True, animate=False)
pump(100)
print("expanded:", rail.width(), "expanded?", rail.is_expanded(), "item right:", rail._main_rect(0).right(),
      "thumb x:", rail._scrollbar_thumb().x())
assert rail.width() == 248 and rail._has_scrollbar()
assert rail._main_rect(0).right() <= rail._scrollbar_track().left() - 4
rail.set_expanded(False, animate=False)
pump(60)

# 8) 674px 及以上无滚动条；高度拉回 576 时滚动位置恢复为 0
rail.resize(76, 674)
pump(60)
assert not rail._has_scrollbar() and rail.scroll_value() == 0.0
img = rail.grab().toImage()
img.scaled(152, 1348, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation).save(
    str(OUT / "rail_scroll_674.png")
)
rail.resize(76, 576)
pump(60)
assert rail._has_scrollbar()

# 9) 白昼主题滚动条渲染
theme.apply_theme(app, "light")
rail.refresh_theme()
rail._scroll_to(rail._max_scroll(), animate=True)
pump(260)
img = rail.grab().toImage()
img.scaled(152, 1152, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation).save(
    str(OUT / "rail_scroll_576_light.png")
)
print("ALL OK")
