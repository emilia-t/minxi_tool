"""离屏验证：内置播放器页打开 MP4/MKV、自动挂载同名字幕、叠加渲染与切页暂停。"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

tmp = Path(tempfile.mkdtemp(prefix="minxi_player_"))
os.environ["APPDATA"] = str(tmp / "appdata")
os.environ["MINXI_CONFIG"] = str(tmp / "config.json")

from PySide6.QtCore import QEventLoop, Qt, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from minxi.core import player as player_mod  # noqa: E402
from minxi.gui import theme  # noqa: E402
from minxi.gui.main_window import MainWindow  # noqa: E402

MEDIA = ROOT / ".workbuddy" / "mockups" / "playercheck"
SHOTS = ROOT / ".workbuddy" / "mockups"


def pump(ms: int) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


app = QApplication.instance() or QApplication(sys.argv[:1])
theme.apply_theme(app, "dark")
win = MainWindow()
win.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
win.resize(1440, 900)
win.show()
pump(80)

win._on_tool("warehouse")
pump(60)
work = {
    "id": "tv:demo",
    "title": "demo",
    "category": "tv",
    "path": str(MEDIA),
    "resources": [
        {
            "kind": "video",
            "type": "episode",
            "rel": "demo.mkv",
            "name": "demo.mkv",
            "episode": 1,
            "season": None,
        }
    ],
}
win.warehouse_view._library = {"works": [work]}
win.warehouse_view._work_by_id = {"tv:demo": work}
win._play_warehouse_work("tv:demo")
pump(700)
view = win._players["player-1"]
assert win.stack.currentWidget() is view
print("PASS 1 仓库播放打开顶栏播放标签页 / 播放页")

# ---- 打开 MKV（同名 demo.ass） ----
assert view.open_video(MEDIA / "demo.mkv"), "打开 demo.mkv 失败"
pump(900)
assert view._video_path == (MEDIA / "demo.mkv").resolve()
assert view._track is not None and view._track.ok, "未自动挂载 demo.ass"
assert len(view._sub_paths) == 1, view._sub_paths
assert "已自动挂载：demo.ass" in view._sub_status_text, view._sub_status_text
assert "ASS" in view._sub_status_text
assert view.player.playbackState() == view.player.PlaybackState.PlayingState
assert view.player.position() > 100, view.player.position()
assert len(view._sub_paths) == 1 and view.subtitle_btn.isEnabled()
assert "当前字幕：demo.ass" in view.subtitle_btn.toolTip(), view.subtitle_btn.toolTip()
assert "320×180" in view.info_label.text(), view.info_label.text()
assert view.video.overlay._text, "播放中的字幕应已叠加显示"
print("PASS 2 MKV 播放并自动挂载同名 ASS 字幕：", view._sub_status_text, "|", view.video.overlay._text)

# 暂停到第一句，核对字幕文本和画面渲染
view.player.pause()
pump(80)
view._seek_to(700)
pump(180)
assert view.video.overlay._text == "测试字幕第一句", view.video.overlay._text
assert view.player.playbackState() == view.player.PlaybackState.PausedState
pump(80)
win.grab().save(str(SHOTS / "player_dark_ass.png"))
view.video.grab().save(str(SHOTS / "player_canvas_ass.png"))
print("PASS 3 暂停 / 跳转后字幕与画面叠加正确")

# 第二句（含换行）
view._seek_to(2000)
pump(180)
assert view.video.overlay._text == "测试字幕第二句\n换行示例", repr(view.video.overlay._text)
view.video.grab().save(str(SHOTS / "player_canvas_line2.png"))

# 关闭字幕
view.select_subtitle(0)
pump(100)
assert view._track is None and view.video.overlay._text == ""
assert "字幕已关闭" in view._sub_status_text
print("PASS 4 可关闭 / 切换字幕")

# 重新选回字幕
view.select_subtitle(1)
pump(120)
assert view._track is not None and view._track.ok
view._seek_to(700)
pump(120)
assert view.video.overlay._text == "测试字幕第一句"
print("PASS 5 重新选择字幕恢复显示")

# 切到别的工具页：播放页常驻后台继续运行，不暂停
view.player.play()
pump(150)
pos_before = view.player.position()
win._on_tool("rename")
pump(220)
assert view.player.playbackState() == view.player.PlaybackState.PlayingState
assert view.player.position() > pos_before
print("PASS 6 切到其他工具页仍继续播放（不暂停）")

# ---- 打开 MP4（同名 clip.srt） ----
win._activate_player("player-1")
pump(80)
assert view.open_video(MEDIA / "clip.mp4")
pump(600)
assert view._track is not None and view._track.kind == "srt", view._sub_status_text
assert [p.name for p in view._sub_paths] == ["clip.srt"]
assert "已自动挂载：clip.srt" in view._sub_status_text
view.player.pause()
pump(60)
view._seek_to(500)
pump(150)
assert view.video.overlay._text == "SRT 第一句", repr(view.video.overlay._text)
view.video.grab().save(str(SHOTS / "player_canvas_srt.png"))
print("PASS 7 MP4 播放并自动挂载同名 SRT 字幕")

# 播放 / 暂停按钮切换
view.play_pause()
pump(300)
assert view.player.playbackState() == view.player.PlaybackState.PlayingState
assert view._play_state == "playing" and "暂停" in view.play_btn.toolTip(), (view._play_state, view.play_btn.toolTip())
view.play_pause()
pump(100)
assert view._play_state == "paused" and "播放" in view.play_btn.toolTip()
view.stop()
pump(120)
assert view.player.position() == 0
print("PASS 8 播放 / 暂停 / 停止按钮")

# 无同名字幕的视频：不挂任何字幕
other = tmp / "solo.mp4"
other.write_bytes((MEDIA / "demo.mp4").read_bytes())
assert view.open_video(other)
pump(350)
assert view._track is None and not view._sub_paths
assert "未找到同名字幕" in view._sub_status_text, view._sub_status_text
print("PASS 9 无同名字幕时正常播放并提示")

# 不支持的格式 / 不存在的文件不抛异常
(tmp / "x.avi").write_bytes(b"x")
assert view.open_video(tmp / "x.avi") is False
assert "只支持 MP4 / MKV" in view._sub_status_text
assert view.open_video(tmp / "missing.mkv") is False
assert "文件不存在" in view._sub_status_text
print("PASS 10 不支持格式与缺失文件被温和拒绝")

# 白昼主题重绘
win.set_ui_mode("light")
pump(100)
view._seek_to(700)
pump(100)
win.grab().save(str(SHOTS / "player_light.png"))
win.set_ui_mode("dark")
pump(50)

# 关闭窗口释放播放器
win.close()
pump(80)
print("ALL PLAYER CHECKS PASSED")
