"""离屏自检：动漫番剧搜索页增量显示（每 2 秒一批）与停止搜索按钮。"""

from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
from pathlib import Path

SCRATCH = Path(tempfile.mkdtemp(prefix="mx_anime_search_"))
os.environ["APPDATA"] = str(SCRATCH / "appdata")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.makedirs(os.environ["APPDATA"], exist_ok=True)
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from minxi.core import btsearch  # noqa: E402
from minxi.gui import theme  # noqa: E402
from minxi.gui.main_window import MainWindow  # noqa: E402

FIX = ROOT / "tests" / "fixtures"
OUT = Path(__file__).resolve().parent


def pump(ms: int) -> None:
    QTest.qWait(ms)


def wait_until(cond, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    app.processEvents()
    return bool(cond())


app = QApplication(sys.argv[:1])
theme.apply_theme(app, "dark")
win = MainWindow()
win.resize(1440, 900)
win.show()
pump(250)
win._on_tool("anime")
pump(250)
view = win.anime_view

events = {key: threading.Event() for key in btsearch.PROVIDER_KEYS}
real_job = btsearch.SearchJob


def fake_fetch(url: str, **kwargs):
    if "share.dmhy.org" in url:
        events["dmhy"].wait(8)
        return (FIX / "dmhy_rss.xml").read_bytes()
    if "mikanani.me" in url:
        events["mikan"].wait(8)
        return (FIX / "mikan_rss.xml").read_bytes()
    if "nyaa.si" in url:
        events["nyaa"].wait(8)
        return (FIX / "nyaa_rss.xml").read_bytes()
    if "acg.rip" in url:
        events["acgrip"].wait(8)
        return (FIX / "acgrip_rss.xml").read_bytes()
    raise btsearch.SearchError(f"unexpected url {url}")


class PatchedJob(real_job):
    def __init__(self, query: str, **kwargs) -> None:
        kwargs["fetch"] = fake_fetch
        super().__init__(query, **kwargs)


btsearch.SearchJob = PatchedJob

errors: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("PASS " if cond else "FAIL ") + name + (f" :: {detail}" if detail else ""))
    if not cond:
        errors.append(name)


# 初始：停止搜索按钮禁用
check("stop button disabled initially", not view.stop_btn.isEnabled())
check("stop button text", view.stop_btn.text() == "停止搜索", view.stop_btn.text())

# 开始搜索
view.keyword.setText("芙莉莲")
t0 = time.monotonic()
QTest.mouseClick(view.search_btn, Qt.MouseButton.LeftButton)
pump(100)
check("searching state", view._searching)
check("search disabled while searching", not view.search_btn.isEnabled())
check("stop enabled while searching", view.stop_btn.isEnabled())
check("results empty at start", view.results.rowCount() == 0)

# dmhy 0.2s 返回 3 条：未到 2 秒不显示
events["dmhy"].set()
check("received dmhy", wait_until(lambda: view._search_received == 3, 2.0))
pump(300)
check("not shown before 2s flush", view.results.rowCount() == 0, str(view.results.rowCount()))
shot_path = OUT / "anime_search_waiting.png"
win.grab().save(str(shot_path))

# 到 2 秒：第一批追加
check("first batch after 2s", wait_until(lambda: view.results.rowCount() == 3, 3.0), f"elapsed={time.monotonic()-t0:.2f}s")
elapsed_first = time.monotonic() - t0
check("first batch around 2s", 1.8 <= elapsed_first <= 3.0, f"{elapsed_first:.2f}s")

# mikan 返回 2 条：等下一个 2 秒刷新点（约 4s）
events["mikan"].set()
check("received mikan", wait_until(lambda: view._search_received == 5, 2.0))
pump(400)
check("second batch waits for next tick", view.results.rowCount() == 3, str(view.results.rowCount()))
check("second batch appended", wait_until(lambda: view.results.rowCount() == 5, 3.0), f"elapsed={time.monotonic()-t0:.2f}s")
elapsed_second = time.monotonic() - t0
check("second batch around 4s", 3.8 <= elapsed_second <= 5.2, f"{elapsed_second:.2f}s")
win.grab().save(str(OUT / "anime_search_partial.png"))

# 停止搜索：保留已显示 5 条，忽略之后返回的结果
QTest.mouseClick(view.stop_btn, Qt.MouseButton.LeftButton)
pump(120)
check("stopped state", not view._searching)
check("stop disabled after stop", not view.stop_btn.isEnabled())
check("search enabled after stop", view.search_btn.isEnabled())
check("rows kept after stop", view.results.rowCount() == 5, str(view.results.rowCount()))
check("stop status text", "已停止搜索" in view.result_status.text(), view.result_status.text())
events["nyaa"].set()
events["acgrip"].set()
pump(600)
check("late results ignored after stop", view.results.rowCount() == 5, str(view.results.rowCount()))
win.grab().save(str(OUT / "anime_search_stopped.png"))

# 停止后可以立刻重新搜索：先卡住来源验证重新进入搜索态，再放行
for event in events.values():
    event.clear()
view.keyword.setText("葬送的芙莉莲")
QTest.mouseClick(view.search_btn, Qt.MouseButton.LeftButton)
pump(80)
check("searching again after stop", view._searching)
check("stop enabled again", view.stop_btn.isEnabled())
check("new search cleared rows", view.results.rowCount() == 0, str(view.results.rowCount()))
for event in events.values():
    event.set()
check("new search finished", wait_until(lambda: not view._searching, 3.0))
pump(120)
check("all 9 results shown", view.results.rowCount() == 9, str(view.results.rowCount()))
check("stop disabled after finish", not view.stop_btn.isEnabled())
check("search enabled after finish", view.search_btn.isEnabled())
check("final summary text", "共 9 条" in view.result_status.text(), view.result_status.text())
win.grab().save(str(OUT / "anime_search_done.png"))

print("ERRORS:", errors)
win.close()
sys.exit(1 if errors else 0)
