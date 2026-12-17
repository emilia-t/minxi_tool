"""离屏自检：在线搜字幕对话框的「下载字幕并AI补齐」按钮与 AI 流程。"""

from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QEventLoop, Qt, QTimer
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

TMP = Path(tempfile.mkdtemp(prefix="minxi_subsearch_ai_"))
os.environ["MINXI_CONFIG"] = str(TMP / "config.json")
os.environ.pop("MINXI_LLM_API_KEY", None)

from minxi.core import config as config_mod  # noqa: E402
from minxi.core import subsearch  # noqa: E402
from minxi.gui import theme  # noqa: E402
from minxi.gui.console import ConsoleWidget  # noqa: E402
from minxi.gui.subsearch_dialog import SubsearchDialog  # noqa: E402

OUT = Path(__file__).resolve().parent


def pump(ms: int = 80) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def wait_idle(dialog: SubsearchDialog, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while dialog._busy and time.monotonic() < deadline:
        pump(30)


def main() -> None:
    app = QApplication.instance() or QApplication(sys.argv[:1])
    theme.apply_theme(app, "dark")
    videos = [TMP / "[Group] Show - 01 [1080p].mp4", TMP / "[Group] Show - 02 [1080p].mp4"]
    for video in videos:
        video.write_bytes(b"fake")

    cfg = config_mod.Config(llm_api_key="", llm_model="deepseek-chat")
    host = ConsoleWidget()
    host.resize(900, 140)
    dialog = SubsearchDialog(host, "某作品", videos, host, cfg)
    dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    dialog.resize(1000, 620)
    dialog.show()
    pump(120)

    hit = subsearch.Hit(
        provider=subsearch.PROVIDER_ASSRT,
        title="[Group][Show] 字幕包",
        download="https://assrt.net/download/1/pack.zip",
    )
    dialog._on_searched([subsearch.Report(provider=subsearch.PROVIDER_ASSRT, hits=[hit])])
    pump(80)

    # 1. 按钮文案与布局
    assert dialog.grab_btn.text() == "下载字幕并AI补齐", dialog.grab_btn.text()
    tooltip = dialog.grab_btn.toolTip()
    assert "AI" in tooltip and "宁可不补" in tooltip, tooltip
    assert dialog.grab_btn.isEnabled()
    assert "下载字幕并AI补齐" in dialog.status.text()
    assert "AI" in dialog.scope.text()
    metrics = dialog.grab_btn.fontMetrics()
    need = metrics.horizontalAdvance(dialog.grab_btn.text()) + 24
    assert dialog.grab_btn.width() >= need, (dialog.grab_btn.width(), need)
    # 底部可见按钮互不重叠、不越界
    buttons = [
        w for w in (dialog.torrent_btn, dialog.grab_btn, dialog.page_btn)
        if w.isVisible()
    ]
    for btn in buttons:
        top_left = btn.mapTo(dialog, btn.rect().topLeft())
        assert top_left.x() >= 0 and top_left.x() + btn.width() <= dialog.width(), (
            btn.text(), top_left.x(), btn.width(), dialog.width()
        )
    rects = [
        (w, w.mapTo(dialog, w.rect().topLeft()), w.width()) for w in buttons
    ]
    for i in range(len(rects)):
        for j in range(i + 1, len(rects)):
            _a, pa, wa = rects[i]
            _b, pb, wb = rects[j]
            overlaps = not (pa.x() + wa <= pb.x() or pb.x() + wb <= pa.x())
            assert not overlaps, (rects[i][0].text(), rects[j][0].text())

    # 2. 未配置 AI 服务：立即提示，不启动下载任务，也不回退规则
    dialog.grab_selected()
    pump(80)
    assert dialog._tasks == [], "未配置时不应启动任务"
    assert "尚未配置 AI 服务" in dialog.status.text(), dialog.status.text()
    log = dialog.console.output.toPlainText()
    assert "AI 补齐失败" in log and "尚未配置 AI 服务" in log, log

    # 3. 已配置：传给 core 的必须是 ai_cfg + 当前关键词，成功后刷新状态与信号
    cfg.llm_api_key = "test-key"
    changed = []
    dialog.changed.connect(lambda: changed.append(1))
    captured: dict = {}

    def fake_grab(h, **kwargs):
        captured["title"] = h.title
        captured.update(kwargs)
        return subsearch.GrabResult(
            saved=Path("pack.zip"),
            files=[Path("01.ass")],
            placed=[(Path("01.ass"), videos[0].with_name("[Group] Show - 01 [1080p].sc.ass"))],
            skipped=[(Path("sp.ass"), "AI 复核未通过：不同作品")],
            note="AI 高置信配对 1 条",
            ai=True,
        )

    with mock.patch.object(subsearch, "grab", side_effect=fake_grab):
        dialog.grab_selected()
        wait_idle(dialog)
    assert captured["title"] == "[Group][Show] 字幕包"
    assert captured["ai_cfg"].ready and captured["ai_cfg"].api_key == "test-key"
    assert captured["work_title"] == "某作品", captured["work_title"]
    assert captured["videos"] == videos
    assert "AI 已确认并补齐 1 集" in dialog.status.text(), dialog.status.text()
    assert len(changed) == 1
    log = dialog.console.output.toPlainText()
    assert "AI 高置信配对 1 条" in log
    assert "AI 复核未通过" in log
    assert dialog.grab_btn.isEnabled()

    # 4. AI 调用失败：状态与终端明确报错，不触发 changed
    changed.clear()

    def failing_grab(_h, **_kwargs):
        return subsearch.GrabResult(
            saved=Path("pack.zip"),
            ai=True,
            error="AI 配对失败：网络不可达",
            note="AI 配对失败：网络不可达",
        )

    with mock.patch.object(subsearch, "grab", side_effect=failing_grab):
        dialog.grab_selected()
        wait_idle(dialog)
    assert dialog.status.text().startswith("失败：AI 配对失败：网络不可达"), dialog.status.text()
    assert changed == []
    assert "AI 配对失败：网络不可达" in dialog.console.output.toPlainText()

    # 5. 换一套字幕：同样走 AI，并强制覆盖
    captured.clear()
    dialog._last_hit = hit
    with mock.patch.object(subsearch, "grab", side_effect=fake_grab):
        dialog._regrab("雪飘")
        wait_idle(dialog)
    assert captured["prefer_set"] == "雪飘"
    assert captured["overwrite"] is True
    assert captured["ai_cfg"].ready
    assert "AI" in dialog.console.output.toPlainText()

    dialog.grab().save(str(OUT / "subsearch_ai_dialog.png"))
    dialog.close()
    print("SUBMATCH GUI ALL OK")
    print("grab btn:", dialog.grab_btn.text(), "width:", dialog.grab_btn.width(), "need:", need)


if __name__ == "__main__":
    main()
