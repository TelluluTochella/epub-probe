from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtCore import QItemSelection, Qt, QUrl, Signal
from PySide6.QtGui import (
    QAction,
    QClipboard,
    QDesktopServices,
    QDragEnterEvent,
    QDropEvent,
    QGuiApplication,
    QKeyEvent,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from core.models import EpubCheckResult, ScanStatus
from core.platform_utils import reveal_in_file_manager
from ui.result_model import ResultFilterProxyModel, ResultTableModel


class _EpubTableView(QTableView):
    space_pressed = Signal()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Space:
            self.space_pressed.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class ResultsPanel(QWidget):
    """
    Reusable dupeGuru-style results table, filter/mark/action toolbar, and bottom inspector.
    Shared seamlessly between Single-Window and Classic Dual-Window layouts.
    """

    show_directories_requested = Signal()
    trash_marked_requested = Signal()
    quarantine_marked_requested = Signal()
    export_requested = Signal(str)  # "all" | "visible" | "marked"
    epubcheck_files_requested = Signal(list)  # list[Path]
    paths_dropped = Signal(list)  # list[Path]

    def __init__(self, model: ResultTableModel, parent=None) -> None:
        super().__init__(parent)
        self.source_model = model
        self.proxy_model = ResultFilterProxyModel(self)
        self.proxy_model.setSourceModel(self.source_model)
        self._is_busy = False
        self._last_elapsed_sec = 0.0

        self.setAcceptDrops(True)
        self._build_ui()
        self.source_model.counts_changed.connect(self.refresh_counts_and_buttons)
        self.refresh_counts_and_buttons()

    def _build_ui(self) -> None:
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(6, 4, 6, 4)
        root_layout.setSpacing(5)

        # --- Top toolbar: Filter pills + Mark menu + Actions menu + Search ---
        toolbar = QHBoxLayout()
        toolbar.setSpacing(4)

        self.btn_back_dirs = QPushButton("← 目录窗口", self)
        self.btn_back_dirs.setToolTip("打开/切回扫描目录配置窗口")
        self.btn_back_dirs.clicked.connect(self.show_directories_requested.emit)
        self.btn_back_dirs.setVisible(False)
        toolbar.addWidget(self.btn_back_dirs)

        self.filter_group = QButtonGroup(self)
        self.filter_group.setExclusive(True)

        self.filter_buttons: dict[str, QPushButton] = {}
        filter_defs = [
            ("ALL", "全部 (0)"),
            ("ABNORMAL", "仅异常 (0)"),
            ("BROKEN", "损坏 (0)"),
            ("DRM", "DRM (0)"),
            ("WARNING", "警告 (0)"),
            ("OK", "正常 (0)"),
        ]
        for cat_key, init_label in filter_defs:
            btn = QPushButton(init_label, self)
            btn.setCheckable(True)
            if cat_key == "ALL":
                btn.setChecked(True)
            btn.clicked.connect(lambda _checked=False, k=cat_key: self._on_filter_clicked(k))
            self.filter_group.addButton(btn)
            self.filter_buttons[cat_key] = btn
            toolbar.addWidget(btn)

        toolbar.addSpacing(8)

        # Quick mark button + Mark dropdown menu
        self.btn_quick_mark_broken = QPushButton("一键标记损坏", self)
        self.btn_quick_mark_broken.clicked.connect(self._mark_only_broken)
        toolbar.addWidget(self.btn_quick_mark_broken)

        self.btn_mark_menu = QPushButton("标记 (Mark)", self)
        mark_menu = QMenu(self.btn_mark_menu)
        mark_menu.addAction("标记所有「损坏」项", self._mark_only_broken)
        mark_menu.addAction("标记所有「损坏 + DRM」项", self._mark_broken_and_drm)
        mark_menu.addAction("标记所有「警告」项", self._mark_warnings)
        mark_menu.addSeparator()
        mark_menu.addAction("标记当前筛选列表全部项", self._mark_visible)
        mark_menu.addAction("反选当前筛选列表", self._invert_visible)
        mark_menu.addAction("全部取消标记", self._unmark_all)
        self.btn_mark_menu.setMenu(mark_menu)
        toolbar.addWidget(self.btn_mark_menu)

        # Actions dropdown menu
        self.btn_actions_menu = QPushButton("处置已标记 (0)", self)
        actions_menu = QMenu(self.btn_actions_menu)
        actions_menu.addAction("移至系统回收站 (推荐)...", self.trash_marked_requested.emit)
        actions_menu.addAction("移动到隔离文件夹 (Quarantine)...", self.quarantine_marked_requested.emit)
        actions_menu.addSeparator()
        actions_menu.addAction("对已标记项运行 EpubCheck 严格复核", self._request_epubcheck_on_marked)
        actions_menu.addSeparator()
        actions_menu.addAction("导出已标记项报告...", lambda: self.export_requested.emit("marked"))
        self.btn_actions_menu.setMenu(actions_menu)
        toolbar.addWidget(self.btn_actions_menu)

        # Standalone export button
        self.btn_export = QPushButton("导出报告", self)
        export_menu = QMenu(self.btn_export)
        export_menu.addAction("导出当前筛选视图 (CSV / JSON)...", lambda: self.export_requested.emit("visible"))
        export_menu.addAction("导出全部扫描结果 (CSV / JSON)...", lambda: self.export_requested.emit("all"))
        self.btn_export.setMenu(export_menu)
        toolbar.addWidget(self.btn_export)

        toolbar.addStretch(1)

        self.search_edit = QLineEdit(self)
        self.search_edit.setPlaceholderText("筛选文件名 / 书名 / 错误码 / 目录...")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setMinimumWidth(210)
        self.search_edit.setMaximumWidth(300)
        self.search_edit.textChanged.connect(self.proxy_model.set_search_query)
        toolbar.addWidget(self.search_edit)

        root_layout.addLayout(toolbar)

        # --- Middle Splitter: Dense Table + Bottom Inspector ---
        self.splitter = QSplitter(Qt.Orientation.Vertical, self)

        self.table = _EpubTableView(self)
        self.table.setModel(self.proxy_model)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(ResultTableModel.COL_STATUS, Qt.SortOrder.AscendingOrder)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(23)

        hdr = self.table.horizontalHeader()
        hdr.setStretchLastSection(True)
        hdr.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(ResultTableModel.COL_MARK, 44)
        self.table.setColumnWidth(ResultTableModel.COL_STATUS, 92)
        self.table.setColumnWidth(ResultTableModel.COL_FILENAME, 230)
        self.table.setColumnWidth(ResultTableModel.COL_TITLE, 175)
        self.table.setColumnWidth(ResultTableModel.COL_SIZE, 86)
        self.table.setColumnWidth(ResultTableModel.COL_SUMMARY, 290)
        self.table.setColumnWidth(ResultTableModel.COL_ENGINE, 96)

        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        self.table.doubleClicked.connect(self._on_row_double_clicked)
        self.table.space_pressed.connect(self._on_space_toggle_selected)
        self.table.selectionModel().selectionChanged.connect(self._on_selection_changed)

        self.splitter.addWidget(self.table)

        self.inspector = QPlainTextEdit(self)
        self.inspector.setReadOnly(True)
        self.inspector.setPlaceholderText("单击上方表格任意一行，在此查看完整文件路径、书籍元数据与详细错误码/内部损坏位置...")
        self.inspector.setMinimumHeight(58)
        self.inspector.setMaximumBlockCount(300)
        self.splitter.addWidget(self.inspector)
        self.splitter.setStretchFactor(0, 5)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([480, 95])

        root_layout.addWidget(self.splitter, 1)

        # --- Bottom Status & Progress Bar ---
        bottom_bar = QHBoxLayout()
        bottom_bar.setContentsMargins(2, 0, 2, 0)
        bottom_bar.setSpacing(10)

        self.lbl_status = QLabel("就绪 — 支持直接拖入文件夹或 .epub 文件开始检测", self)
        bottom_bar.addWidget(self.lbl_status, 1)

        self.lbl_speed = QLabel("", self)
        self.lbl_speed.setVisible(False)
        bottom_bar.addWidget(self.lbl_speed)

        self.progress_bar = QProgressBar(self)
        self.progress_bar.setFixedWidth(190)
        self.progress_bar.setFixedHeight(16)
        self.progress_bar.setVisible(False)
        bottom_bar.addWidget(self.progress_bar)

        root_layout.addLayout(bottom_bar)

    # --- Drag & Drop forwarding ---

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if not self._is_busy and event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        if self._is_busy:
            event.ignore()
            return
        paths: list[Path] = []
        for url in event.mimeData().urls():
            if url.isLocalFile():
                p = Path(url.toLocalFile())
                if p.is_dir() or (p.is_file() and p.suffix.lower() == ".epub"):
                    paths.append(p)
        if paths:
            self.paths_dropped.emit(paths)
            event.acceptProposedAction()

    # --- Public state methods ---

    def set_dual_window_mode(self, is_dual: bool) -> None:
        self.btn_back_dirs.setVisible(is_dual)

    def set_busy_progress(
        self,
        busy: bool,
        completed: int = 0,
        total: int = 0,
        speed_bps: float = 0.0,
        prefix_text: str = "正在扫描",
    ) -> None:
        self._is_busy = busy
        self.progress_bar.setVisible(busy)
        self.lbl_speed.setVisible(busy)

        if busy:
            if total > 0:
                self.progress_bar.setRange(0, total)
                self.progress_bar.setValue(completed)
                self.lbl_status.setText(f"{prefix_text}: {completed:,} / {total:,}")
            else:
                self.progress_bar.setRange(0, 0)
                self.lbl_status.setText(f"{prefix_text}: 正在收集 .epub 文件...")

            if speed_bps > 0:
                self.lbl_speed.setText(f"{speed_bps:,.1f} 本/秒")
            else:
                self.lbl_speed.setText("")
        else:
            self.refresh_counts_and_buttons()

        self._update_action_button_enabled()

    def set_last_elapsed(self, elapsed_sec: float) -> None:
        self._last_elapsed_sec = elapsed_sec
        self.refresh_counts_and_buttons()

    def switch_to_filter(self, category: str) -> None:
        key = category.upper()
        if key in self.filter_buttons:
            self.filter_buttons[key].setChecked(True)
            self.proxy_model.set_category_filter(key)

    def refresh_counts_and_buttons(self) -> None:
        c = self.source_model.get_counts()
        self.filter_buttons["ALL"].setText(f"全部 ({c['total']:,})")
        self.filter_buttons["ABNORMAL"].setText(f"仅异常 ({c['abnormal']:,})")
        self.filter_buttons["BROKEN"].setText(f"损坏 ({c['broken']:,})")
        self.filter_buttons["DRM"].setText(f"DRM ({c['drm']:,})")
        self.filter_buttons["WARNING"].setText(f"警告 ({c['warning']:,})")
        self.filter_buttons["OK"].setText(f"正常 ({c['ok']:,})")

        self.btn_actions_menu.setText(f"处置已标记 ({c['marked']:,})")
        self._update_action_button_enabled()

        if not self._is_busy:
            if c["total"] == 0:
                self.lbl_status.setText("就绪 — 支持拖入文件夹或 .epub 文件开始检测")
            else:
                time_part = f"（耗时 {self._last_elapsed_sec:.2f}s）" if self._last_elapsed_sec > 0 else ""
                self.lbl_status.setText(
                    f"共 {c['total']:,} 个文件{time_part}  |  "
                    f"正常 {c['ok']:,} · 警告 {c['warning']:,} · DRM {c['drm']:,} · 损坏 {c['broken']:,}  |  "
                    f"已标记 {c['marked']:,} 项"
                )

        # Refresh inspector if current selected item was updated
        self._refresh_current_inspector()

    def _update_action_button_enabled(self) -> None:
        c = self.source_model.get_counts()
        has_total = c["total"] > 0
        self.btn_quick_mark_broken.setEnabled((not self._is_busy) and c["broken"] > 0)
        self.btn_mark_menu.setEnabled((not self._is_busy) and has_total)
        self.btn_export.setEnabled((not self._is_busy) and has_total)
        self.btn_actions_menu.setEnabled((not self._is_busy) and c["marked"] > 0)

    # --- Internal UI handlers ---

    def _on_filter_clicked(self, category: str) -> None:
        self.proxy_model.set_category_filter(category)

    def _selected_source_rows(self) -> list[int]:
        sel_model = self.table.selectionModel()
        if sel_model is None:
            return []
        rows: list[int] = []
        for proxy_idx in sel_model.selectedRows():
            src_idx = self.proxy_model.mapToSource(proxy_idx)
            if src_idx.isValid():
                rows.append(src_idx.row())
        return rows

    def _selected_results(self) -> list[EpubCheckResult]:
        out: list[EpubCheckResult] = []
        for r in self._selected_source_rows():
            item = self.source_model.item_at(r)
            if item is not None:
                out.append(item)
        return out

    def _on_space_toggle_selected(self) -> None:
        if self._is_busy:
            return
        rows = self._selected_source_rows()
        if rows:
            self.source_model.toggle_rows_marked(rows)

    def _on_selection_changed(self, _selected: QItemSelection, _deselected: QItemSelection) -> None:
        self._refresh_current_inspector()

    def _refresh_current_inspector(self) -> None:
        items = self._selected_results()
        if not items:
            if self.source_model.rowCount() == 0:
                self.inspector.clear()
            return
        self.inspector.setPlainText(items[0].full_report_text())

    def _on_row_double_clicked(self, proxy_index) -> None:
        src_idx = self.proxy_model.mapToSource(proxy_index)
        if not src_idx.isValid():
            return
        # Avoid launching reader when double clicking checkbox column
        if src_idx.column() == ResultTableModel.COL_MARK:
            return
        item = self.source_model.item_at(src_idx.row())
        if item and item.file_path.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(item.file_path)))

    def _show_context_menu(self, pos) -> None:
        items = self._selected_results()
        if not items:
            return

        first = items[0]
        rows = self._selected_source_rows()
        menu = QMenu(self)

        act_open = QAction("用系统默认阅读器打开", self)
        act_open.triggered.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(first.file_path)))
        )
        menu.addAction(act_open)

        act_reveal = QAction("在文件管理器中定位显示", self)
        act_reveal.triggered.connect(lambda: reveal_in_file_manager(first.file_path))
        menu.addAction(act_reveal)

        menu.addSeparator()

        act_ec = QAction(f"对选中项运行 EpubCheck 深度校验 ({len(items)} 项)", self)
        act_ec.setEnabled(not self._is_busy)
        act_ec.triggered.connect(
            lambda: self.epubcheck_files_requested.emit([it.file_path for it in items])
        )
        menu.addAction(act_ec)

        menu.addSeparator()

        act_mark = QAction(f"标记选中行 ({len(rows)} 项)", self)
        act_mark.setEnabled(not self._is_busy)
        act_mark.triggered.connect(lambda: self.source_model.set_rows_marked(rows, True))
        menu.addAction(act_mark)

        act_unmark = QAction(f"取消标记选中行 ({len(rows)} 项)", self)
        act_unmark.setEnabled(not self._is_busy)
        act_unmark.triggered.connect(lambda: self.source_model.set_rows_marked(rows, False))
        menu.addAction(act_unmark)

        menu.addSeparator()

        act_copy_path = QAction("复制文件路径", self)
        act_copy_path.triggered.connect(
            lambda: self._copy_to_clipboard("\n".join(str(it.file_path) for it in items))
        )
        menu.addAction(act_copy_path)

        act_copy_err = QAction("复制详细诊断报告", self)
        act_copy_err.triggered.connect(
            lambda: self._copy_to_clipboard("\n\n".join(it.full_report_text() for it in items))
        )
        menu.addAction(act_copy_err)

        menu.exec(self.table.viewport().mapToGlobal(pos))

    @staticmethod
    def _copy_to_clipboard(text: str) -> None:
        cb: Optional[QClipboard] = QGuiApplication.clipboard()
        if cb is not None:
            cb.setText(text)

    # --- Mark helpers ---

    def _mark_only_broken(self) -> None:
        self.source_model.mark_by_predicate(lambda r: r.status == ScanStatus.BROKEN, clear_others=True)

    def _mark_broken_and_drm(self) -> None:
        self.source_model.mark_by_predicate(
            lambda r: r.status in (ScanStatus.BROKEN, ScanStatus.DRM),
            clear_others=True,
        )

    def _mark_warnings(self) -> None:
        self.source_model.mark_by_predicate(lambda r: r.status == ScanStatus.WARNING, clear_others=True)

    def _mark_visible(self) -> None:
        rows = self.proxy_model.visible_source_rows()
        self.source_model.set_rows_marked(rows, True)

    def _invert_visible(self) -> None:
        rows = self.proxy_model.visible_source_rows()
        self.source_model.invert_marks(rows)

    def _unmark_all(self) -> None:
        self.source_model.mark_by_predicate(lambda _r: False, clear_others=True)

    def _request_epubcheck_on_marked(self) -> None:
        marked = self.source_model.get_marked_results()
        if marked:
            self.epubcheck_files_requested.emit([r.file_path for r in marked])
