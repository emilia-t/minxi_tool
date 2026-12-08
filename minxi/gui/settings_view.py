"""设置页：在线 AI 服务 + 文件位置（日志、配置文件）。

只要对方兼容 OpenAI 的 /chat/completions，DeepSeek、通义、本地
Ollama / vLLM 都能填在这里。地址末尾带不带 /v1 都行，代码会自己拼。
"""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..core import config as config_mod
from ..core import llm, logfile
from .console import ConsoleWidget
from .task import Task

PRESETS: tuple[tuple[str, str, str], ...] = (
    # (名称, 接口地址, 模型)
    ("DeepSeek", "https://api.deepseek.com/v1", "deepseek-chat"),
    ("通义千问", "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-plus"),
    ("本地 Ollama", "http://127.0.0.1:11434/v1", "qwen2.5:7b"),
)


def _section(title: str, parent: QWidget) -> QLabel:
    label = QLabel(title, parent)
    font = label.font()
    font.setBold(True)
    label.setFont(font)
    return label


def _hint(text: str, parent: QWidget) -> QLabel:
    label = QLabel(text, parent)
    label.setStyleSheet("color: palette(mid);")
    label.setWordWrap(True)
    return label


def _rule(parent: QWidget) -> QFrame:
    line = QFrame(parent)
    line.setFrameShape(QFrame.HLine)
    line.setFrameShadow(QFrame.Plain)
    line.setStyleSheet("color: palette(mid);")
    return line


class SettingsView(QWidget):
    def __init__(
        self,
        cfg: config_mod.Config,
        console: ConsoleWidget,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.cfg = cfg
        self.console = console
        self._tasks: list[Task] = []
        self._pending_restart = False

        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(14, 12, 14, 10)
        layout.setSpacing(10)

        title = QLabel("设置", body)
        font = title.font()
        font.setPointSizeF(font.pointSizeF() + 2.5)
        font.setBold(True)
        title.setFont(font)
        layout.addWidget(title)

        # ---------------------------------------------------------- AI 服务
        layout.addWidget(_section("在线 AI 服务", body))
        layout.addWidget(
            _hint(
                "用于「AI 匹配」：规则没能判断的字幕与视频对应关系，交给模型裁决。\n"
                "任何 OpenAI 兼容接口都可用；下面几个是常用预设，点一下就会填好地址与模型。",
                body,
            )
        )

        preset_row = QHBoxLayout()
        preset_row.setSpacing(6)
        preset_row.addWidget(QLabel("常用预设", body))
        for name, base_url, model in PRESETS:
            btn = QPushButton(name, body)
            btn.setToolTip(f"{base_url}\n{model}")
            btn.clicked.connect(lambda _checked=False, b=base_url, m=model: self._apply_preset(b, m))
            preset_row.addWidget(btn)
        preset_row.addStretch(1)
        layout.addLayout(preset_row)

        self.base_edit = QLineEdit(body)
        self.base_edit.setPlaceholderText("例如 https://api.deepseek.com/v1")
        self.base_edit.setText(cfg.llm_base_url)

        self.model_edit = QLineEdit(body)
        self.model_edit.setPlaceholderText("例如 deepseek-chat")
        self.model_edit.setText(cfg.llm_model)

        self.key_edit = QLineEdit(body)
        self.key_edit.setPlaceholderText("sk-...")
        self.key_edit.setText(cfg.llm_api_key)
        self.key_edit.setEchoMode(QLineEdit.Password)

        self.show_key = QCheckBox("显示", body)
        self.show_key.toggled.connect(self._toggle_key)

        key_row = QHBoxLayout()
        key_row.setSpacing(6)
        key_row.addWidget(self.key_edit, 1)
        key_row.addWidget(self.show_key)

        self.max_items = QSpinBox(body)
        self.max_items.setRange(5, 300)
        self.max_items.setMaximumWidth(90)
        self.max_items.setValue(max(5, min(300, cfg.llm_max_items)))
        self.max_items.setToolTip("单次最多把多少条待定项送给模型")

        max_row = QHBoxLayout()
        max_row.setSpacing(6)
        max_row.addWidget(self.max_items)
        max_row.addWidget(QLabel("条待定项", body))
        max_row.addStretch(1)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        grid.addWidget(QLabel("接口地址", body), 0, 0)
        grid.addWidget(self.base_edit, 0, 1, 1, 2)
        grid.addWidget(QLabel("模型名称", body), 1, 0)
        grid.addWidget(self.model_edit, 1, 1, 1, 2)
        grid.addWidget(QLabel("API Key", body), 2, 0)
        grid.addLayout(key_row, 2, 1, 1, 2)
        grid.addWidget(QLabel("单批上限", body), 3, 0)
        grid.addLayout(max_row, 3, 1, 1, 2)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)

        layout.addWidget(
            _hint(
                "优先级：环境变量 MINXI_LLM_API_KEY > 这里的输入框。"
                "填在框里的密钥以明文保存在本机配置文件，仅此一台机器使用。",
                body,
            )
        )

        # ---------------------------------------------------------- 文件位置
        layout.addWidget(_rule(body))
        layout.addWidget(_section("文件位置", body))

        self.log_edit = QLineEdit(body)
        self.log_edit.setPlaceholderText(str(logfile.default_log_dir()))
        self.log_edit.setText(cfg.log_dir)

        log_browse = QPushButton("浏览…", body)
        log_browse.clicked.connect(self._pick_log_dir)
        log_open = QPushButton("打开", body)
        log_open.setToolTip("在资源管理器中打开日志目录")
        log_open.clicked.connect(self._open_log_dir)

        log_row = QHBoxLayout()
        log_row.setSpacing(6)
        log_row.addWidget(self.log_edit, 1)
        log_row.addWidget(log_browse)
        log_row.addWidget(log_open)

        self.cfg_edit = QLineEdit(body)
        self.cfg_edit.setText(str(config_mod.config_path()))

        cfg_browse = QPushButton("更改…", body)
        cfg_browse.setToolTip("选择另一个位置存放 config.json")
        cfg_browse.clicked.connect(self._pick_config_path)
        cfg_open = QPushButton("打开", body)
        cfg_open.setToolTip("在资源管理器中定位当前配置文件")
        cfg_open.clicked.connect(self._open_config_dir)

        cfg_row = QHBoxLayout()
        cfg_row.setSpacing(6)
        cfg_row.addWidget(self.cfg_edit, 1)
        cfg_row.addWidget(cfg_browse)
        cfg_row.addWidget(cfg_open)

        pos_grid = QGridLayout()
        pos_grid.setHorizontalSpacing(10)
        pos_grid.setVerticalSpacing(8)
        pos_grid.addWidget(QLabel("日志目录", body), 0, 0)
        pos_grid.addLayout(log_row, 0, 1)
        pos_grid.addWidget(QLabel("配置文件", body), 1, 0)
        pos_grid.addLayout(cfg_row, 1, 1)
        pos_grid.setColumnStretch(1, 1)
        layout.addLayout(pos_grid)

        self.log_default_hint = _hint("", body)
        layout.addWidget(self.log_default_hint)
        layout.addWidget(
            _hint(
                "日志每天一个文件（minxi-20261209.log），保存后立即生效。"
                "配置文件改到别处需要重启软件才生效，旧文件不会被删除。",
                body,
            )
        )

        self.restart_hint = QLabel("", body)
        self.restart_hint.setWordWrap(True)
        self.restart_hint.setStyleSheet(
            "color: #b0761a; background: rgba(176,118,26,0.12);"
            " border: 1px solid rgba(176,118,26,0.35); border-radius: 4px;"
            " padding: 6px 8px;"
        )
        self.restart_hint.hide()
        layout.addWidget(self.restart_hint)

        # ---------------------------------------------------------- 动作
        self.save_btn = QPushButton("保存文件设置", body)
        self.save_btn.setDefault(True)
        self.save_btn.clicked.connect(self.save)

        self.test_btn = QPushButton("测试AI连接", body)
        self.test_btn.clicked.connect(self.test)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        actions.addWidget(self.save_btn)
        actions.addWidget(self.test_btn)
        actions.addStretch(1)
        layout.addLayout(actions)

        self.status = QLabel("", body)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        self.path_note = QLabel("", body)
        self.path_note.setStyleSheet("color: palette(mid);")
        self.path_note.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.path_note.setWordWrap(True)
        layout.addWidget(self.path_note)

        layout.addStretch(1)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(body)
        scroll.viewport().setAutoFillBackground(False)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)

        self.reload()

    # ------------------------------------------------------------------ 状态

    def reload(self) -> None:
        """从配置重新读一遍，避免设置页与别处改动的值不一致。"""
        self.base_edit.setText(self.cfg.llm_base_url)
        self.model_edit.setText(self.cfg.llm_model)
        self.key_edit.setText(self.cfg.llm_api_key)
        self.max_items.setValue(max(5, min(300, self.cfg.llm_max_items)))

        self.log_edit.setText(self.cfg.log_dir)
        self._refresh_path_note()

        if os.environ.get("MINXI_LLM_API_KEY", "").strip():
            self._set_status("检测到环境变量 MINXI_LLM_API_KEY，实际调用会优先用它。", "warn")
        else:
            self._set_status("", "")

        default_dir = logfile.default_log_dir()
        self.log_default_hint.setText(f"留空则写到默认位置：{default_dir}")

        source, note = config_mod.config_source()
        editable = source != "env"
        self.cfg_edit.setReadOnly(not editable)
        if note:
            self.cfg_edit.setToolTip(note)
            self.restart_hint.setText(note)
            self.restart_hint.show()
        elif not self._pending_restart:
            self.restart_hint.hide()

    def _refresh_path_note(self) -> None:
        source, _note = config_mod.config_source()
        label = {"env": "环境变量", "pointer": "指针文件", "default": "默认位置"}[source]
        self.path_note.setText(f"当前配置文件（{label}）：{config_mod.config_path()}")

    def _set_status(self, text: str, level: str) -> None:
        colors = {"ok": "#2e8c57", "warn": "#b0761a", "error": "#c44040", "": "palette(mid)"}
        color = colors.get(level, "palette(mid)")
        self.status.setStyleSheet(f"color: {color};")
        self.status.setText(text)

    def _toggle_key(self, show: bool) -> None:
        self.key_edit.setEchoMode(QLineEdit.Normal if show else QLineEdit.Password)

    def _apply_preset(self, base_url: str, model: str) -> None:
        self.base_edit.setText(base_url)
        self.model_edit.setText(model)
        self._set_status("已填入预设，别忘了保存。", "warn")

    # ------------------------------------------------------------------ 文件位置

    def _pick_log_dir(self) -> None:
        start = self.log_edit.text().strip() or str(logfile.log_dir())
        chosen = QFileDialog.getExistingDirectory(self, "选择日志输出目录", start)
        if chosen:
            self.log_edit.setText(Path(chosen).as_posix())

    def _pick_config_path(self) -> None:
        current = self.cfg_edit.text().strip() or str(config_mod.config_path())
        chosen, _filter = QFileDialog.getSaveFileName(
            self,
            "配置文件另存到",
            current,
            "配置文件 (*.json)",
        )
        if chosen:
            self.cfg_edit.setText(Path(chosen).as_posix())

    def _open_log_dir(self) -> None:
        directory = Path(self.log_edit.text().strip() or logfile.log_dir())
        self._open_in_explorer(directory)

    def _open_config_dir(self) -> None:
        self._open_in_explorer(Path(self.cfg_edit.text().strip() or config_mod.config_path()).parent)

    def _open_in_explorer(self, directory: Path) -> None:
        try:
            directory.mkdir(parents=True, exist_ok=True)
            os.startfile(str(directory))  # type: ignore[attr-defined]
        except (AttributeError, OSError) as exc:
            self._set_status(f"打开目录失败：{exc}", "error")

    def _resolve_log_dir(self) -> tuple[str, Path | None, str]:
        """返回 (要存进配置的值, 预演用的目录, 错误说明)。"""
        raw = self.log_edit.text().strip().strip('"')
        if not raw:
            return "", logfile.default_log_dir(), ""
        path = Path(os.path.expandvars(os.path.expanduser(raw)))
        if not path.is_absolute():
            return "", None, "日志目录要填绝对路径，例如 D:\\minxi\\logs。"
        try:
            path.mkdir(parents=True, exist_ok=True)
            probe = path / ".minxi_write_probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
        except OSError as exc:
            return "", None, f"日志目录不可写：{exc}"
        stored = "" if path == logfile.default_log_dir() else str(path)
        return stored, path, ""

    # ------------------------------------------------------------------ 动作

    def _collect(self) -> llm.LlmConfig | None:
        base_url = self.base_edit.text().strip()
        model = self.model_edit.text().strip()
        key = self.key_edit.text().strip()
        if not base_url.startswith(("http://", "https://")):
            self._set_status("接口地址要以 http:// 或 https:// 开头。", "error")
            return None
        if not model:
            self._set_status("模型名称不能为空。", "error")
            return None
        return llm.LlmConfig(
            base_url=base_url,
            model=model,
            api_key=llm.resolve_key(key),
            timeout=30,
            max_items=self.max_items.value(),
        )

    def save(self) -> None:
        llm_cfg = self._collect()
        if llm_cfg is None:
            return

        log_value, _log_dir, problem = self._resolve_log_dir()
        if problem:
            self._set_status(problem, "error")
            return

        target_raw = self.cfg_edit.text().strip()
        target, problem = config_mod.normalize_target(target_raw)
        if problem:
            self._set_status(problem, "error")
            return

        moving = target != config_mod.config_path()
        if moving:
            note = ""
            source, _ = config_mod.config_source()
            if source == "env":
                self._set_status(
                    f"当前路径由环境变量 {config_mod.ENV_CONFIG} 指定，界面无法修改。", "error"
                )
                return
            if config_mod.default_config_path().is_file() and source == "default":
                note = "\n\n注意：原配置文件会保留在原处，不会自动删除。"
            answer = QMessageBox.question(
                self,
                "更改配置文件位置",
                f"把配置文件保存到：\n{target}\n\n"
                f"原位置：{config_mod.config_path()}\n\n"
                f"更改后需要重启软件才会生效。{note}",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                return

        # 先更新内存里的值，再落盘——迁移时写出去的必须是完整配置
        self.cfg.llm_base_url = self.base_edit.text().strip()
        self.cfg.llm_model = self.model_edit.text().strip()
        self.cfg.llm_api_key = self.key_edit.text().strip()
        self.cfg.llm_max_items = self.max_items.value()
        self.cfg.log_dir = log_value

        if moving:
            ok, message, old_path = config_mod.relocate(target, self.cfg)
            if not ok:
                self._set_status(f"更改配置文件位置失败：{message}", "error")
                self.console.write(f"配置文件迁移失败：{message}", "error")
                return
            self._pending_restart = True
            kept = "（原文件已保留）" if old_path.exists() else ""
            self.restart_hint.setText(
                f"配置文件已改到 {target}，建议重启软件。旧位置：{old_path}{kept}"
            )
            self.restart_hint.show()
            self.console.write(f"配置文件已迁移到 {target}", "ok")
            QMessageBox.information(
                self,
                "需要重启",
                "配置文件位置已更改。\n\n"
                "本次会话已经切换到新位置，但为确保所有环节都从新文件读取，"
                "请关闭并重新打开 minxi_tool。\n\n"
                f"新位置：{target}\n"
                f"旧位置：{old_path}{kept}",
            )
        else:
            try:
                self.cfg.save()
            except OSError as exc:
                self._set_status(f"保存失败：{exc}", "error")
                self.console.write(f"设置保存失败：{exc}", "error")
                return

        # 日志目录即时换过去，不必重启
        logfile.set_dir(log_value)
        self._refresh_path_note()
        self.reload()

        tip = "现在可以回「字幕文件批量重命名」点 AI 匹配了。" if not moving else "重启后所有环节都从新配置读取。"
        self._set_status(f"已保存。{tip}", "ok")
        if not moving:
            self.console.write(
                f"设置已保存：在线 AI 服务，日志目录 {logfile.log_dir()}",
                "ok",
            )

    def test(self) -> None:
        cfg = self._collect()
        if cfg is None:
            return
        if not cfg.api_key:
            self._set_status("还没有填 API Key。", "error")
            return

        self.test_btn.setEnabled(False)
        self.save_btn.setEnabled(False)
        self._set_status(f"正在连接 {cfg.endpoint} …", "")

        task = Task(lambda: llm.test_connection(cfg))
        task.finished.connect(self._on_test_ok)
        task.failed.connect(self._on_test_fail)
        task.finished.connect(lambda _v, t=task: self._forget(t))
        task.failed.connect(lambda _m, t=task: self._forget(t))
        self._tasks.append(task)
        task.start()

    def _forget(self, task: Task) -> None:
        if task in self._tasks:
            self._tasks.remove(task)

    def _on_test_ok(self, detail: str) -> None:
        self.test_btn.setEnabled(True)
        self.save_btn.setEnabled(True)
        self._set_status(detail, "ok")
        self.console.write(f"AI 连接测试通过：{detail}", "ok")

    def _on_test_fail(self, message: str) -> None:
        self.test_btn.setEnabled(True)
        self.save_btn.setEnabled(True)
        self._set_status(f"连接失败：{message}", "error")
        self.console.write(f"AI 连接测试失败：{message}", "error")
