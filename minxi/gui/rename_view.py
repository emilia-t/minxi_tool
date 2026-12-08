"""字幕预配工作台：两个目录 → 扫描 → AI 匹配 → 执行改名。

流程固定为四步，按钮顺序就是操作顺序：
  1. 选字幕目录（只收 .ass）
  2. 选视频目录（只收 .mkv）
  3. 扫描全部：两侧目录各扫一遍，并先做确定性规则预配
  4. AI 匹配：只把规则没配上的待定项交给在线大模型

扫描之所以顺手把规则配对跑完，是因为规则是免费的、结果可复现；
界面上先看到「绝大多数已经对上了」，剩下的才值得花钱问模型。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..cli.main import run as run_command
from ..core import config as config_mod
from ..core import execute, llm, pipeline
from .console import ConsoleWidget
from .task import Task

COLOR_RULE = QColor(46, 140, 87)
COLOR_AI = QColor(48, 104, 180)
COLOR_PENDING = QColor(176, 118, 26)
COLOR_APPLIED = QColor(96, 96, 96)


class RenameView(QWidget):
    settings_requested = Signal()

    SUB_EXTS: tuple[str, ...] = (".ass",)
    VIDEO_EXTS: tuple[str, ...] = (".mkv",)

    def __init__(
        self,
        console: ConsoleWidget,
        cfg: config_mod.Config,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.console = console
        self.cfg = cfg
        self._run: pipeline.MatchRun | None = None
        self._tasks: list[Task] = []
        self._busy = False
        self._applied = False

        # --- 两个目录 ---
        self.sub_edit = QLineEdit(self)
        self.sub_edit.setPlaceholderText("字幕所在目录（只扫描 .ass）")
        self.sub_edit.setText(cfg.match_sub_dir)
        self.sub_edit.setClearButtonEnabled(True)

        video_edit = QLineEdit(self)
        video_edit.setPlaceholderText("视频所在目录（只扫描 .mkv）")
        video_edit.setText(cfg.match_video_dir)
        video_edit.setClearButtonEnabled(True)
        self.video_edit = video_edit

        sub_browse = QPushButton("浏览…", self)
        sub_browse.clicked.connect(lambda: self._browse(self.sub_edit, "选择字幕目录"))
        video_browse = QPushButton("浏览…", self)
        video_browse.clicked.connect(lambda: self._browse(self.video_edit, "选择视频目录"))

        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6)
        grid.addWidget(QLabel("字幕目录", self), 0, 0)
        grid.addWidget(self.sub_edit, 0, 1)
        grid.addWidget(sub_browse, 0, 2)
        grid.addWidget(QLabel("视频目录", self), 1, 0)
        grid.addWidget(self.video_edit, 1, 1)
        grid.addWidget(video_browse, 1, 2)
        grid.setColumnStretch(1, 1)

        # --- 动作条 ---
        self.recursive = QCheckBox("含子目录", self)
        self.recursive.setChecked(cfg.match_recursive)

        self.scan_btn = QPushButton("扫描全部", self)
        self.scan_btn.setDefault(True)
        self.scan_btn.clicked.connect(self.scan_all)

        self.ai_btn = QPushButton("AI 匹配", self)
        self.ai_btn.setToolTip("把规则没配上的待定项交给在线大模型判断")
        self.ai_btn.clicked.connect(self.ai_match)

        self.apply_btn = QPushButton("执行改名", self)
        self.apply_btn.setEnabled(False)
        self.apply_btn.clicked.connect(self.apply_now)

        self.undo_btn = QPushButton("撤销上次", self)
        self.undo_btn.clicked.connect(self.undo_last)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        bar.addWidget(self.recursive)
        bar.addSpacing(6)
        bar.addWidget(self.scan_btn)
        bar.addWidget(self.ai_btn)
        bar.addStretch(1)
        bar.addWidget(self.apply_btn)
        bar.addWidget(self.undo_btn)

        hint = QLabel(
            "字幕目录只收 .ass，视频目录只收 .mkv。扫描会先做免费规则预配；"
            "余下的待定项再交给在线 AI 判断。",
            self,
        )
        hint.setStyleSheet("color: palette(mid);")
        hint.setWordWrap(True)

        # --- 预览表 ---
        self.table = QTableWidget(0, 4, self)
        self.table.setObjectName("plan")
        self.table.setHorizontalHeaderLabels(["来源", "字幕文件", "目标文件名", "依据"])
        self.table.setFrameShape(QFrame.NoFrame)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(24)

        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Fixed)
        self.table.setColumnWidth(0, 64)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        header.setSectionResizeMode(2, QHeaderView.Stretch)
        header.setSectionResizeMode(3, QHeaderView.Interactive)
        self.table.setColumnWidth(3, 170)
        header.setHighlightSections(False)

        self.summary = QLabel("尚未扫描", self)
        self.summary.setStyleSheet("color: palette(mid);")
        self.summary.setWordWrap(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 10)
        layout.setSpacing(8)
        layout.addLayout(grid)
        layout.addLayout(bar)
        layout.addWidget(hint)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.summary)

    # ------------------------------------------------------------------ 目录

    def _browse(self, edit: QLineEdit, title: str) -> None:
        current = edit.text().strip()
        if current and Path(current).is_dir():
            start = current
        elif Path.home().is_dir():
            start = str(Path.home())
        else:
            start = ""
        chosen = QFileDialog.getExistingDirectory(self, title, start)
        if chosen:
            edit.setText(chosen)

    # ------------------------------------------------------------------ 命令

    def _scan_argv(self, path: str, ext: str) -> list[str]:
        argv = ["rename", "scan", path]
        if self.recursive.isChecked():
            argv.append("-r")
        argv += ["--ext", ext]
        return argv

    def _match_argv(self, *, ai: bool, apply: bool = False) -> list[str]:
        argv = [
            "rename",
            "match",
            self.sub_edit.text().strip(),
            "--video-dir",
            self.video_edit.text().strip(),
        ]
        if self.recursive.isChecked():
            argv.append("-r")
        argv += ["--ext", "ass", "--video-ext", "mkv"]
        if ai:
            argv.append("--llm")
        if apply:
            argv += ["--apply", "--yes"]
        return argv

    def _llm_config(self) -> llm.LlmConfig:
        return llm.LlmConfig(
            base_url=self.cfg.llm_base_url,
            model=self.cfg.llm_model,
            api_key=llm.resolve_key(self.cfg.llm_api_key),
            max_items=self.cfg.llm_max_items,
        )

    # ------------------------------------------------------------------ 任务

    def _start_task(self, fn, on_done) -> None:
        task = Task(fn)
        task.finished.connect(on_done)
        task.failed.connect(self._on_failed)
        task.finished.connect(lambda _value, t=task: self._forget(t))
        task.failed.connect(lambda _msg, t=task: self._forget(t))
        self._tasks.append(task)
        task.start()

    def _forget(self, task: Task) -> None:
        if task in self._tasks:
            self._tasks.remove(task)

    def _on_failed(self, message: str) -> None:
        self._set_busy(False)
        self.console.write(f"操作失败：{message}", "error")
        self.summary.setText("操作失败，详情见下方终端")

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.scan_btn.setEnabled(not busy)
        self.ai_btn.setEnabled(not busy)
        self.recursive.setEnabled(not busy)
        self.undo_btn.setEnabled(not busy)
        self.apply_btn.setEnabled(not busy and self._can_apply())

    def _can_apply(self) -> bool:
        run = self._run
        return bool(
            run
            and run.result.pairs
            and not run.result.conflicts
            and not self._applied
        )

    # ------------------------------------------------------------------ 扫描

    def scan_all(self) -> None:
        if self._busy:
            return
        sub = self.sub_edit.text().strip()
        video = self.video_edit.text().strip()
        if not sub or not video:
            self.console.write("请先分别选择字幕目录和视频目录。", "error")
            self.summary.setText("还没选全两个目录")
            return

        self.console.echo(self._scan_argv(sub, "ass"))
        self.console.echo(self._scan_argv(video, "mkv"))
        self._applied = False
        self._run = None
        self._set_busy(True)
        self.summary.setText("正在扫描两个目录…")

        def work() -> pipeline.MatchRun:
            run = pipeline.scan_inputs(
                sub,
                video,
                recursive=self.recursive.isChecked(),
                sub_exts=self.SUB_EXTS,
                video_exts=self.VIDEO_EXTS,
            )
            if run.sub_missing or run.video_missing:
                return run
            return pipeline.pair(run, policy="auto")

        self._start_task(work, self._on_scanned)

    def _on_scanned(self, run: pipeline.MatchRun) -> None:
        self._set_busy(False)
        self._run = run

        if run.sub_missing:
            self.console.write(f"字幕目录不存在：{run.sub_root}", "error")
            self.summary.setText("字幕目录不存在")
            return
        if run.video_missing:
            self.console.write(f"视频目录不存在：{run.video_root}", "error")
            self.summary.setText("视频目录不存在")
            return

        self._fill_table()
        self.console.write(
            f"扫描完成：字幕 {len(run.subs)} 个（.ass）· 视频 {len(run.videos)} 个（.mkv）",
            "ok",
        )
        if not run.subs:
            self.console.write("字幕目录里没有 .ass 文件。", "error")
            hint = self._subdir_hint(run.sub_root, ".ass")
            if hint:
                self.console.write(hint, "warn")
            self.summary.setText("字幕目录里没有 .ass 文件")
            return
        if not run.videos:
            self.console.write("视频目录里没有 .mkv 文件。", "error")
            hint = self._subdir_hint(run.video_root, ".mkv")
            if hint:
                self.console.write(hint, "warn")
            self.summary.setText("视频目录里没有 .mkv 文件")
            return

        self.console.write(
            f"规则预配 {run.paired} 条，待定 {run.pending} 条", "ok" if run.paired else "warn"
        )
        if run.pending:
            self.console.write("待定项可以点「AI 匹配」交给在线大模型判断。", "info")
        for conflict in run.result.conflicts:
            self.console.write(f"冲突：{conflict}", "error")

        self._remember_dirs()
        self._refresh_summary()
        self._set_busy(False)

    # ------------------------------------------------------------------ AI

    def ai_match(self) -> None:
        if self._busy:
            return
        run = self._run
        if run is None:
            self.console.write("先点「扫描全部」，确认两侧文件都在。", "warn")
            return
        if not run.pending:
            self.console.write("规则已经全部配上，无需调用模型（也就不用花钱）。", "ok")
            self.summary.setText(f"{run.summary()} · 无需 AI")
            return

        cfg = self._llm_config()
        if not cfg.ready:
            answer = QMessageBox.question(
                self,
                "需要先配置在线 AI 服务",
                "「AI 匹配」要调用在线大模型判断字幕与视频的对应关系，"
                "现在还没有配置接口地址或 API Key。\n\n要现在去「设置」里填写吗？",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.Yes,
            )
            if answer == QMessageBox.Yes:
                self.settings_requested.emit()
            return

        self.console.echo(self._match_argv(ai=True))
        self._set_busy(True)
        self.summary.setText(f"正在请求 {cfg.model} 判断 {run.pending} 条待定项…")

        def work() -> pipeline.MatchRun:
            return pipeline.pair(run, policy="auto", llm_cfg=cfg)

        self._start_task(work, self._on_paired)

    def _on_paired(self, run: pipeline.MatchRun) -> None:
        self._set_busy(False)
        self._run = run
        self._fill_table()
        self._refresh_summary()

        if run.llm_status == "失败":
            self.console.write(f"AI 匹配失败：{run.llm_detail}", "error")
            self.console.write("规则结果已保留，待定项仍可人工核对。", "warn")
            return
        if run.llm_status == "未配置":
            self.console.write("未配置 API Key，AI 匹配未执行。", "error")
            return
        if run.llm_status == "无需调用":
            self.console.write("规则已经全部配上，这次没有消耗模型调用。", "ok")
            return
        if run.llm_status == "无候选":
            self.console.write("没有剩余视频可供模型选择，待定项需要人工处理。", "warn")
            return

        self.console.write(
            f"AI 匹配完成（{'命中缓存' if run.llm_status == '缓存' else '在线调用'}）："
            f"补配 {run.llm_added} 条，仍待定 {run.pending} 条",
            "ok" if run.llm_added else "warn",
        )

    # ------------------------------------------------------------------ 执行

    def apply_now(self) -> None:
        if self._busy or self._run is None:
            return
        run = self._run
        if not run.result.pairs:
            self.console.write("还没有可执行的配对结果。", "warn")
            return
        if run.result.conflicts:
            self.console.write("存在冲突，先处理后再执行。", "error")
            return

        pairs = [(p.sub.path, p.target) for p in run.result.pairs]

        mode = self._ask_apply_mode(len(pairs))
        if mode is None:
            return

        problems = execute.precheck(pairs, mode)
        if problems:
            for problem in problems[:10]:
                self.console.write(problem, "error")
            QMessageBox.warning(
                self,
                "执行前检查未通过",
                "发现以下问题，未执行任何改名：\n\n" + "\n".join(problems[:10]),
            )
            return

        label = execute.MODE_LABELS.get(mode, mode)
        self.console.write(
            f"$ # 执行界面中确认的计划（{len(pairs)} 项，{label}模式）", "cmd"
        )
        result = execute.apply(pairs, self.console.write, mode)
        if result.state != "已完成":
            self.console.write(f"执行未完成：{result.state}", "error")
            self.summary.setText(f"执行未完成：{result.state}")
            return

        self._applied = True
        tail = "原字幕已保留" if mode == execute.MODE_COPY else "原字幕已从字幕目录移走"
        self.console.write(
            f"完成 {result.done} 个文件（{label}，{tail}），"
            f"日志 {result.journal_id}；撤销：minxi rename undo",
            "ok",
        )
        self._fill_table()
        self._refresh_summary()
        self._set_busy(False)

    def _ask_apply_mode(self, count: int) -> str | None:
        """执行前问清楚：原字幕文件要删掉（移动）还是留着（复制）。

        这是个不可逆的选择点，而且两边后果差别很大：移动之后字幕目录是空的，
        复制则会在两个目录各留一份。所以不设默认回车键，必须明确点一个。
        """
        run = self._run
        box = QMessageBox(self)
        box.setWindowTitle("确认改名")
        box.setIcon(QMessageBox.Question)
        box.setText(f"将把 {count} 个字幕文件改成与视频同名。")
        detail = (
            f"字幕目录：{run.sub_root}\n"
            f"视频目录：{run.video_root}\n\n"
            "是否需要删除原有字幕文件？"
        )
        if run.pending:
            detail += f"\n（另有 {run.pending} 条待定项，这次不会被改动）"
        box.setInformativeText(detail)

        move_btn = box.addButton("删除原字幕（移动）", QMessageBox.DestructiveRole)
        copy_btn = box.addButton("保留原字幕（复制）", QMessageBox.AcceptRole)
        cancel_btn = box.addButton("取消", QMessageBox.RejectRole)
        move_btn.setToolTip("字幕移到视频目录，字幕目录将不再保留这些文件")
        copy_btn.setToolTip("字幕复制到视频目录，字幕目录仍保留一份")
        box.setDefaultButton(cancel_btn)
        box.exec()

        clicked = box.clickedButton()
        if clicked is move_btn:
            return execute.MODE_MOVE
        if clicked is copy_btn:
            return execute.MODE_COPY
        return None

    def undo_last(self) -> None:
        if self._busy:
            return
        self.console.echo(["rename", "undo"])
        try:
            code = run_command(["rename", "undo"], self.console.write)
        except SystemExit:
            return
        if code == 0:
            self._run = None
            self._applied = False
            self.table.setRowCount(0)
            self.summary.setText("已撤销上一次改名，请重新扫描确认现状")
        self._set_busy(False)

    # ------------------------------------------------------------------ 呈现

    def _fill_table(self) -> None:
        run = self._run
        self.table.setRowCount(0)
        if run is None:
            return

        for pair in run.result.pairs:
            if self._applied:
                status, color = "已改名", COLOR_APPLIED
            elif pair.by_llm:
                status, color = "AI", COLOR_AI
            else:
                status, color = "规则", COLOR_RULE
            self._add_row(status, color, pair.sub.path, pair.target, pair.reason)

        for path, reason in run.result.unmatched:
            self._add_row("待定", COLOR_PENDING, path, None, reason)

    def _add_row(
        self,
        status: str,
        color: QColor,
        sub: Path,
        target: Path | None,
        reason: str,
    ) -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)

        status_item = QTableWidgetItem(status)
        status_item.setForeground(color)
        status_item.setToolTip(reason)

        sub_item = QTableWidgetItem(sub.name)
        sub_item.setToolTip(str(sub))

        target_item = QTableWidgetItem(target.name if target else "—")
        if target:
            target_item.setToolTip(str(target))
        else:
            target_item.setForeground(self.palette().color(QPalette.Mid))

        reason_item = QTableWidgetItem(reason)
        reason_item.setToolTip(reason)

        for column, item in enumerate((status_item, sub_item, target_item, reason_item)):
            self.table.setItem(row, column, item)

    def _subdir_hint(self, root: Path, ext: str) -> str:
        """子目录里有目标文件却没扫到时，给一句能直接照做的提示。"""
        if self.recursive.isChecked():
            return ""
        evidence = pipeline.subdir_evidence(root, ext)
        if not evidence:
            return ""
        return f"提示：{evidence}，勾选「含子目录」后重新扫描。"

    def _refresh_summary(self) -> None:
        run = self._run
        if run is None:
            self.summary.setText("尚未扫描")
            return
        text = run.summary()
        if run.llm_status in {"在线", "缓存"}:
            text += f" · AI {run.llm_status}"
        self.summary.setText(text)

    def _remember_dirs(self) -> None:
        self.cfg.match_sub_dir = self.sub_edit.text().strip()
        self.cfg.match_video_dir = self.video_edit.text().strip()
        self.cfg.match_recursive = self.recursive.isChecked()
        try:
            self.cfg.save()
        except OSError as exc:
            self.console.write(f"配置保存失败：{exc}", "warn")

    def is_busy(self) -> bool:
        return self._busy
