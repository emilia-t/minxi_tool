"""离屏验证：离开设置页时自动保存改动。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

tmp = Path(tempfile.mkdtemp(prefix="minxi_setting_auto_"))
os.environ["APPDATA"] = str(tmp / "appdata")
os.environ["MINXI_CONFIG"] = str(tmp / "config.json")
os.environ.pop("MINXI_LLM_API_KEY", None)

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from minxi.core import config as config_mod  # noqa: E402
from minxi.gui import theme  # noqa: E402
from minxi.gui.console import ConsoleWidget  # noqa: E402
from minxi.gui.main_window import MainWindow  # noqa: E402
from minxi.gui.settings_view import SettingsView  # noqa: E402


def pump(ms: int = 30) -> None:
    from PySide6.QtCore import QEventLoop, QTimer

    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


app = QApplication.instance() or QApplication(sys.argv[:1])
theme.apply_theme(app, "dark")

# ---------------- 1. SettingsView 独立验证 ----------------
cfg = config_mod.Config()
cfg.save()
cfg_path = config_mod.config_path()
console = ConsoleWidget()
view = SettingsView(cfg, console)
view.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
view.show()
pump()

assert not view.has_unsaved_changes(), "初始不应有改动"
mtime_before = cfg_path.stat().st_mtime_ns
assert view.autosave_on_leave() is False, "无改动不该保存"
assert cfg_path.stat().st_mtime_ns == mtime_before
print("PASS 1 无改动离开不写配置")

# 改动多个字段 → 离开自动保存
view.base_edit.setText("https://example.com/v1")
view.model_edit.setText("demo-model")
view.key_edit.setText("sk-test-123")
view.max_items.setValue(77)
view.bt_port.setValue(7001)
view.bt_max_peers.setValue(66)
view.bt_retries.setValue(4)
view.bt_retry_delay.setValue(9)
view.bt_notify.setChecked(False)
log_target = tmp / "logs"
view.log_edit.setText(str(log_target))
tv_target = tmp / "tv"
movie_target = tmp / "movie"
tv_target.mkdir()
movie_target.mkdir()
view.lib_tv_edit.setText(str(tv_target))
view.lib_movie_edit.setText(str(movie_target))
idx_target = tmp / "idx" / "library.json"
view.lib_index_edit.setText(str(idx_target))
assert view.has_unsaved_changes(), "修改后应检测到改动"
assert view.autosave_on_leave() is True, "离开应自动保存成功"

saved = json.loads(cfg_path.read_text(encoding="utf-8"))
assert saved["llm_base_url"] == "https://example.com/v1", saved["llm_base_url"]
assert saved["llm_model"] == "demo-model"
assert saved["llm_api_key"] == "sk-test-123"
assert saved["llm_max_items"] == 77
assert saved["bt_port"] == 7001
assert saved["bt_max_peers"] == 66
assert saved["bt_max_retries"] == 4
assert saved["bt_retry_delay"] == 9
assert saved["bt_notify"] is False
assert saved["log_dir"] == str(log_target)
assert saved["library_tv_root"] == str(tv_target)
assert saved["library_movie_root"] == str(movie_target)
assert saved["library_index_path"] == str(idx_target)
assert not view.has_unsaved_changes(), "保存后不应再算有改动"
assert view.autosave_on_leave() is False, "再次离开不该重复保存"
print("PASS 2 改动在离开时自动写入配置且覆盖全部字段")

# 改回原值 → 不算改动
view.model_edit.setText(saved["llm_model"])
assert not view.has_unsaved_changes(), "改回原值不应算改动"
print("PASS 3 改回原值不算改动")

# 校验失败：不写配置、不弹窗、控制台提示
bad_before = cfg_path.read_text(encoding="utf-8")
view.model_edit.setText("")
assert view.has_unsaved_changes()
assert view.autosave_on_leave() is False, "校验失败时不应保存"
assert cfg_path.read_text(encoding="utf-8") == bad_before
texts = [console.output.toPlainText()]
assert any("设置未自动保存" in t for t in texts), texts[-1][-200:]
print("PASS 4 校验失败不写配置并输出警告")

# 配置文件位置改动：不擅自迁移，其余字段照常保存
view.model_edit.setText("demo-model-2")
other_cfg = tmp / "other" / "config.json"
view.cfg_edit.setText(str(other_cfg))
assert view.has_unsaved_changes()
assert view.autosave_on_leave() is True
saved2 = json.loads(cfg_path.read_text(encoding="utf-8"))
assert saved2["llm_model"] == "demo-model-2"
assert config_mod.config_path() == cfg_path, config_mod.config_path()
assert not other_cfg.exists(), "自动保存不该迁移配置文件"
assert not config_mod.pointer_path().exists(), "自动保存不该写指针文件"
assert "配置文件位置改动未自动保存" in console.output.toPlainText()
print("PASS 5 配置位置改动不自动迁移，其余字段自动保存")

# ---------------- 2. MainWindow 切页触发 ----------------
main = MainWindow()
main.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
main.resize(1440, 900)
main.show()
pump(60)
main._on_tool("settings")
pump()
assert main.stack.currentWidget() is main.settings_view
main.settings_view.base_edit.setText("https://auto-save.example/v1")
main.settings_view.model_edit.setText("auto-model")
main._on_tool("rename")
pump()
assert main.stack.currentWidget() is main.rename_view
disk = json.loads(cfg_path.read_text(encoding="utf-8"))
assert disk["llm_base_url"] == "https://auto-save.example/v1", disk["llm_base_url"]
assert disk["llm_model"] == "auto-model"
assert any("设置已自动保存" in line for line in main.console.output.toPlainText().splitlines())
print("PASS 6 主窗口切换工具时自动保存并提示")

# 无改动切换不写盘
mtime2 = cfg_path.stat().st_mtime_ns
main._on_tool("settings")
pump()
main._on_tool("rename")
pump()
assert cfg_path.stat().st_mtime_ns == mtime2, "无改动切换不应重复写配置"
print("PASS 7 无改动切页不重复写盘")

# 停留在设置页直接关窗也会自动保存
main._on_tool("settings")
pump()
main.settings_view.key_edit.setText("sk-close-save")
main.close()
pump()
disk2 = json.loads(cfg_path.read_text(encoding="utf-8"))
assert disk2["llm_api_key"] == "sk-close-save", disk2["llm_api_key"]
print("PASS 8 设置页直接关窗自动保存")

print("ALL SETTINGS AUTOSAVE CHECKS PASSED")
