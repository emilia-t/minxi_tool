"""在线搜字幕对话框：搜 → 选 → 下载字幕并 AI 补齐。

对话框只负责「让用户挑一条」，真正的下载、解压、配对、改名都在
``core.subsearch.grab()`` 里。这样命令行和界面用的是同一套逻辑，
出问题也只有一处要改。

两类来源的动作不一样，所以按钮跟着选中行走：

* 伪射手给的是字幕文件包 → 「下载字幕并AI补齐」：解压后把每个字幕文件
  名与本地视频名交给 AI 理解对应关系（高置信 + 复核通过才写入），
  不靠集号规则硬配，宁可不补也不写错。
* 动漫花园给的是种子 → 「保存种子并交给 BT」：存下 .torrent 再交给系统
  关联的客户端（一般是比特彗星），顺便把种子里到底有几个 .ass 读出来。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core import config as config_mod
from ..core import llm
from ..core import subsearch
from . import theme
from .console import ConsoleWidget
from .task import Task
from .widgets import page_header, set_variant

COLUMNS = ("来源", "标题", "说明", "日期")
WIDTHS = (128, None, 250, 96)
ROW_HEIGHT = 30

# 标题里明确写了「外挂」的行用绿色标出来，扫一眼就知道该选哪条


class SubsearchDialog(QDialog):
    """字幕搜索对话框。``videos`` 是这次可能被补齐的视频集合。"""

    changed = Signal()

    def __init__(
        self,
        parent: QWidget,
        keyword: str,
        videos: list[Path],
        console: ConsoleWidget,
        cfg: config_mod.Config,
    ) -> None:
        super().__init__(parent)
        self.console = console
        self.cfg = cfg
        self.videos = list(videos)
        self._hits: list[subsearch.Hit] = []
        self._tasks: list[Task] = []
        self._busy = False
        self._closed = False
        # 上一次下载/补齐用到的结果，用来「换一套字幕」时不再重新搜索
        self._last_hit: subsearch.Hit | None = None
        self._placed: list[Path] = []

        self.setWindowTitle("在线搜字幕")
        self.resize(1000, 620)
        if not keyword and videos:
            # 作品名解析不出来时退回「从视频名/目录名里抠」，不然搜不了
            keyword = subsearch.query_for(videos[0])

        # --- 关键词行 ---
        self.keyword = QLineEdit(self)
        self.keyword.setText(keyword)
        self.keyword.setPlaceholderText("作品名，例如：异世界舅舅")
        self.keyword.setClearButtonEnabled(True)
        self.keyword.returnPressed.connect(self.search)

        self.search_btn = QPushButton("搜索", self)
        self.search_btn.setDefault(True)
        self.search_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.search_btn.clicked.connect(self.search)
        set_variant(self.search_btn, "primary")

        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(QLabel("关键词", self))
        top.addWidget(self.keyword, 1)
        top.addWidget(self.search_btn)

        # --- 来源 ---
        self.source_boxes: dict[str, QCheckBox] = {}
        chosen = set(cfg.subsearch_sources or subsearch.PROVIDER_KEYS)
        source_row = QHBoxLayout()
        source_row.setSpacing(10)
        source_row.addWidget(QLabel("来源", self))
        for spec in subsearch.PROVIDERS:
            box = QCheckBox(spec.label, self)
            box.setChecked(spec.key in chosen)
            box.setToolTip(f"{spec.note}\n{spec.home}")
            self.source_boxes[spec.key] = box
            source_row.addWidget(box)
        source_row.addStretch(1)

        self.overwrite = QCheckBox("覆盖已有字幕", self)
        self.overwrite.setChecked(cfg.subsearch_overwrite)
        self.overwrite.setToolTip("目标位置已有同名字幕时，默认跳过；勾上则用新下载的覆盖")
        source_row.addWidget(self.overwrite)

        self.scope = QLabel(
            f"补齐范围：本次共 {len(self.videos)} 个视频；AI 逐条判断字幕与视频是否同作品同季同集"
            "（多季 / 续作 / 剧场版并存时按作品身份区分），只有高置信且复核通过的才写入，拿不准的不补",
            self,
        )
        self.scope.setWordWrap(True)
        self.scope.setProperty("role", "hint")

        # --- 结果表 ---
        self.table = QTableWidget(0, len(COLUMNS), self)
        self.table.setObjectName("plan")
        self.table.setHorizontalHeaderLabels(list(COLUMNS))
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(False)
        self.table.setTextElideMode(Qt.ElideRight)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        self.table.itemDoubleClicked.connect(lambda *_: self.open_page())

        header = self.table.horizontalHeader()
        for index, width in enumerate(WIDTHS):
            if width is None:
                header.setSectionResizeMode(index, QHeaderView.Stretch)
            else:
                header.setSectionResizeMode(index, QHeaderView.Interactive)
                self.table.setColumnWidth(index, width)
        header.setHighlightSections(False)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        # --- 底部动作 ---
        self.grab_btn = QPushButton("下载字幕并AI补齐", self)
        self.grab_btn.setToolTip(
            "下载字幕包，解压后由 AI 理解每个字幕与本地视频的对应关系；"
            "两轮确认（高置信 + 复核通过）且本地校验一致才改名写入，宁可不补也不写错"
        )
        self.grab_btn.setEnabled(False)
        self.grab_btn.clicked.connect(self.grab_selected)

        self.torrent_btn = QPushButton("保存种子并交给 BT", self)
        self.torrent_btn.setToolTip("保存 .torrent 并用系统关联的 BT 客户端打开")
        self.torrent_btn.setEnabled(False)
        self.torrent_btn.clicked.connect(self.grab_selected)

        self.page_btn = QPushButton("打开网页", self)
        self.page_btn.setEnabled(False)
        self.page_btn.clicked.connect(self.open_page)

        # 一个包里好几套字幕（每个字幕组一套）时，用它换一套再补一遍
        self.set_box = QComboBox(self)
        self.set_box.setToolTip("压缩包里有几套字幕时，可以在这里换一套重新补齐")
        self.set_box.setVisible(False)
        self.set_box.setMinimumWidth(150)
        self.set_box.currentIndexChanged.connect(self._on_set_changed)

        close_btn = QPushButton("关闭", self)
        close_btn.clicked.connect(self.reject)

        self.status = QLabel("输入关键词后点「搜索」。伪射手给字幕文件，动漫花园给种子。", self)
        self.status.setWordWrap(True)
        self.status.setProperty("role", "hint")

        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        bottom.addWidget(self.status, 1)
        bottom.addWidget(self.set_box)
        bottom.addWidget(self.torrent_btn)
        bottom.addWidget(self.grab_btn)
        bottom.addWidget(self.page_btn)
        bottom.addWidget(close_btn)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(8)
        layout.addWidget(
            page_header(
                "在线搜字幕",
                "按作品名搜索字幕；伪射手给字幕文件，动漫花园给种子。",
                dialog=True,
            )
        )
        layout.addLayout(top)
        layout.addLayout(source_row)
        layout.addWidget(self.scope)
        layout.addWidget(self.table, 1)
        layout.addLayout(bottom)

    # ------------------------------------------------------------------ 搜索

    def _sources(self) -> tuple[str, ...]:
        return tuple(key for key, box in self.source_boxes.items() if box.isChecked())

    def search(self) -> None:
        if self._busy:
            return
        query = self.keyword.text().strip()
        if not query:
            self.status.setText("先填关键词")
            return
        sources = self._sources()
        if not sources:
            self.status.setText("至少勾一个来源")
            return

        self._remember()
        self._set_busy(True)
        self._hits = []
        self._last_hit = None
        self._placed = []
        self._reset_sets()
        self.table.setRowCount(0)
        self.status.setText("正在搜索…")
        self.console.write(
            f"搜索「{query}」：{'、'.join(subsearch.provider_of(k).label for k in sources)}",
            "cmd",
        )

        def work():
            return subsearch.search(query, sources=sources)

        self._start_task(work, self._on_searched)

    def _on_searched(self, reports: list[subsearch.Report]) -> None:
        self._set_busy(False)
        self._hits = []
        for report in reports:
            if report.error:
                self.console.write(f"{report.label}：{report.error}", "error")
                continue
            self.console.write(f"{report.label}：{len(report.hits)} 条", "info")
            self._hits.extend(report.hits)

        self._fill_table()

        if not self._hits:
            errors = [f"{report.label}：{report.error}" for report in reports if report.error]
            self.status.setText(
                "没有结果。" + ("（" + "；".join(errors) + "）" if errors else "换个关键词试试，优先中文名。")
            )
            return
        self.status.setText(
            f"共 {len(self._hits)} 条。选一条后：伪射手点「下载字幕并AI补齐」，动漫花园点「保存种子并交给 BT」。"
        )
        self.table.selectRow(0)

    def _fill_table(self) -> None:
        self.table.setRowCount(len(self._hits))
        for row, hit in enumerate(self._hits):
            spec = subsearch.provider_of(hit.provider)
            source = QTableWidgetItem(spec.label if spec else hit.provider)
            if hit.subtitle_hint:
                source.setForeground(theme.qc("ok"))
            self.table.setItem(row, 0, source)

            title = QTableWidgetItem(hit.title)
            title.setToolTip(f"{hit.title}\n{hit.page}")
            self.table.setItem(row, 1, title)

            detail = QTableWidgetItem(hit.detail_text)
            detail.setToolTip(hit.detail_text)
            self.table.setItem(row, 2, detail)

            self.table.setItem(row, 3, QTableWidgetItem(hit.date))
            self.table.setRowHeight(row, ROW_HEIGHT)
        self._update_buttons()

    # ------------------------------------------------------------------ 动作

    def refresh_theme(self) -> None:
        if self._hits:
            self._fill_table()

    def _selected_hit(self) -> subsearch.Hit | None:
        row = self.table.currentRow()
        if 0 <= row < len(self._hits):
            return self._hits[row]
        return None

    def _update_buttons(self) -> None:
        """按选中行的来源决定哪个按钮可用：两类结果的动作不一样。"""
        hit = self._selected_hit()
        show = hit is not None and not self._busy
        self.page_btn.setEnabled(show and bool(hit.page))
        self.grab_btn.setEnabled(show and hit.provider == subsearch.PROVIDER_ASSRT)
        self.torrent_btn.setEnabled(show and hit.provider == subsearch.PROVIDER_DMHY)

    def open_page(self) -> None:
        hit = self._selected_hit()
        if hit is None or not hit.page:
            self.status.setText("这条结果没有详情页")
            return
        QDesktopServices.openUrl(QUrl(hit.page))

    def _llm_config(self) -> llm.LlmConfig:
        return llm.LlmConfig(
            base_url=self.cfg.llm_base_url,
            model=self.cfg.llm_model,
            api_key=llm.resolve_key(self.cfg.llm_api_key),
            timeout=180,
            max_items=self.cfg.llm_max_items,
        )

    def _check_ai_ready(self) -> llm.LlmConfig | None:
        """AI 补齐必须已配置在线 AI 服务；缺配置时直接提示，不下载也不回退规则。"""
        ai_cfg = self._llm_config()
        if not ai_cfg.ready:
            message = "尚未配置 AI 服务：请先到「设置 → 在线 AI 服务」填写接口地址、模型与 API Key。"
            self.status.setText(message)
            self.console.write(f"AI 补齐失败：{message}", "warn")
            return None
        return ai_cfg

    def grab_selected(self) -> None:
        if self._busy:
            return
        hit = self._selected_hit()
        if hit is None:
            return
        cache = subsearch.cache_dir(config_mod.app_dir())
        overwrite = self.overwrite.isChecked()
        ai_cfg = None
        if hit.provider == subsearch.PROVIDER_ASSRT:
            ai_cfg = self._check_ai_ready()
            if ai_cfg is None:
                return

        if self._last_hit is not hit:
            # 换了另一条结果：上一套留下的文件不归这次管，别去删
            self._placed = []
        self._last_hit = hit
        self._reset_sets()

        self._remember()
        self._set_busy(True)
        if hit.provider == subsearch.PROVIDER_ASSRT:
            self.status.setText("正在下载并用 AI 逐条核对字幕与视频…（字幕包通常几 MB，AI 判断需几秒）")
        else:
            self.status.setText("正在下载…（动漫花园的种子很小）")
        self.console.write(f"下载：{hit.provider_label} · {hit.title}", "info")

        videos = self.videos
        work_title = self.keyword.text().strip()
        if hit.provider == subsearch.PROVIDER_DMHY:
            self.status.setText("正在保存种子…")

        def work():
            return subsearch.grab(
                hit,
                dest_dir=cache,
                videos=videos,
                overwrite=overwrite,
                ai_cfg=ai_cfg,
                work_title=work_title,
            )

        self._start_task(work, self._on_grabbed)

    def _on_grabbed(self, result: subsearch.GrabResult) -> None:
        self._set_busy(False)
        for line in result.describe().splitlines():
            self.console.write(line, "error" if result.error else ("ok" if result.ok else "warn"))

        if result.error:
            self.status.setText(f"失败：{result.error}")
            return

        if result.placed:
            self._cleanup_previous([target for _source, target in result.placed])
        self._fill_sets(result)

        if result.meta is not None:
            # 种子路线：交给系统关联的 BT 客户端，剩下的由用户在里面勾字幕文件
            self.console.write(result.meta.describe(), "info")
            if result.saved is not None:
                if subsearch.launch(result.saved):
                    self.console.write(f"已交给 BT 客户端：{result.saved}", "ok")
                    self.status.setText(
                        f"{result.meta.subtitle_summary()}。已在 BT 客户端里打开，"
                        "只勾字幕文件下载即可。"
                    )
                else:
                    self.console.write(f"打不开 BT 客户端，请手动打开 {result.saved}", "warn")
                    self.status.setText(f"种子已保存到 {result.saved}")
            return

        if result.placed:
            self.changed.emit()
            self.status.setText(f"AI 已确认并补齐 {len(result.placed)} 集，表格会重新检查一遍")
        elif result.files:
            self.status.setText(
                f"下载了 {len(result.files)} 个字幕，AI 没有高置信确认可补齐的集（全部未写入）"
            )
        else:
            self.status.setText(result.note or "没有可用的字幕")

    # -------------------------------------------------------------- 换一套字幕

    def _reset_sets(self) -> None:
        self.set_box.blockSignals(True)
        self.set_box.clear()
        self.set_box.setVisible(False)
        self.set_box.blockSignals(False)

    def _fill_sets(self, result: subsearch.GrabResult) -> None:
        """一个包里有好几套字幕时，把下拉框填上并可切换。"""
        self.set_box.blockSignals(True)
        self.set_box.clear()
        for subset in result.sets:
            self.set_box.addItem(subset.text(), subset.label)
        index = next(
            (i for i, subset in enumerate(result.sets) if subset.label == result.chosen),
            0,
        )
        if result.sets:
            self.set_box.setCurrentIndex(index)
        self.set_box.setVisible(len(result.sets) > 1)
        self.set_box.blockSignals(False)

    def _on_set_changed(self, index: int) -> None:
        if self._busy or index < 0:
            return
        label = self.set_box.itemData(index)
        if label:
            self._regrab(str(label))

    def _regrab(self, prefer: str) -> None:
        hit = self._last_hit
        if hit is None or self._busy:
            return
        ai_cfg = self._check_ai_ready()
        if ai_cfg is None:
            return
        cache = subsearch.cache_dir(config_mod.app_dir())
        videos = self.videos
        work_title = self.keyword.text().strip()
        self._set_busy(True)
        self.console.write(f"改用「{prefer}」这套字幕重新交给 AI 核对补齐", "cmd")
        self.status.setText(f"正在用「{prefer}」重新让 AI 核对…（压缩包已下载，不用再下）")

        def work():
            # 换套时强制覆盖：上一套写下的同名文件要换成这一套的内容
            return subsearch.grab(
                hit,
                dest_dir=cache,
                videos=videos,
                overwrite=True,
                prefer_set=prefer,
                ai_cfg=ai_cfg,
                work_title=work_title,
            )

        self._start_task(work, self._on_grabbed)

    def _cleanup_previous(self, keep: list[Path]) -> None:
        """换套之后清掉上一套写进视频目录的文件。

        只删「本对话框刚刚写下的」那些：从「简+繁」换到「只有简」时，旧的
        .tc 留着会让播放器同时挂两条字幕。别的一概不碰。
        """
        keep_set = {str(path).lower() for path in keep}
        stale = [path for path in self._placed if str(path).lower() not in keep_set]
        self._placed = list(keep)
        removed = 0
        for path in stale:
            try:
                if path.exists() and path.suffix.lower() in subsearch.EXTERNAL_EXTS:
                    path.unlink()
                    removed += 1
            except OSError as exc:
                self.console.write(f"没清掉旧字幕 {path.name}：{exc}", "warn")
        if removed:
            self.console.write(f"已清掉上一套留下的 {removed} 个字幕", "info")

    # ------------------------------------------------------------------ 杂项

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
        if self._closed:
            return
        self._set_busy(False)
        text = message
        for prefix in ("SearchError: ", "RuntimeError: ", "OSError: "):
            if text.startswith(prefix):
                text = text[len(prefix) :]
                break
        self.console.write(f"在线搜字幕失败：{text}", "error")
        self.status.setText(f"失败：{text}")

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        for widget in (
            self.search_btn, self.keyword, self.overwrite, self.set_box,
            *self.source_boxes.values(),
        ):
            widget.setEnabled(not busy)
        self._update_buttons()

    def _remember(self) -> None:
        self.cfg.subsearch_sources = list(self._sources())
        self.cfg.subsearch_overwrite = self.overwrite.isChecked()
        try:
            self.cfg.save()
        except OSError as exc:
            self.console.write(f"配置保存失败：{exc}", "warn")

    def closeEvent(self, event):  # noqa: N802 - Qt 命名
        self._closed = True
        self._remember()
        super().closeEvent(event)


def open_dialog(
    parent: QWidget,
    keyword: str,
    videos: list[Path],
    console: ConsoleWidget,
    cfg: config_mod.Config,
    on_changed=None,
) -> None:
    """打开对话框并在关闭后回收。界面只调这一个入口。

    ``on_changed`` 在字幕真正写进视频目录后回调——调用方据此重扫表格，
    而不必关心对话框内部是怎么下载的。
    """
    dialog = SubsearchDialog(parent, keyword, videos, console, cfg)
    if on_changed is not None:
        dialog.changed.connect(on_changed)
    dialog.setAttribute(Qt.WA_DeleteOnClose, False)
    dialog.exec()
    dialog.deleteLater()

