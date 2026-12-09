from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.models import DirectoryEntry, DirectoryState, EngineMode


class DirectoryPanel(QWidget):
    """
    Reusable scan directory & options panel.
    Can be embedded in Single-Window mode (top section) or standalone Dual-Window mode (dupeGuru Directories window).
    """

    scan_requested = Signal()
    stop_requested = Signal()
    directories_changed = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._entries: list[DirectoryEntry] = []
        self._is_scanning = False
        self.setAcceptDrops(True)
        self._build_ui()

    def _build_ui(self) -> None:
        root_layout = QHBoxLayout(self)
        root_layout.setContentsMargins(6, 6, 6, 6)
        root_layout.setSpacing(8)

        # Left side: directory table + compact buttons
        left_layout = QVBoxLayout()
        left_layout.setSpacing(4)

        self.dir_table = QTableWidget(0, 2, self)
        self.dir_table.setHorizontalHeaderLabels(["扫描目录 / EPUB 文件（支持直接拖拽文件夹或文件至此）", "状态"])
        self.dir_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.dir_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.dir_table.setColumnWidth(1, 95)
        self.dir_table.verticalHeader().setVisible(False)
        self.dir_table.verticalHeader().setDefaultSectionSize(23)
        self.dir_table.setAlternatingRowColors(True)
        self.dir_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.dir_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.dir_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.dir_table.itemDoubleClicked.connect(self._on_item_double_clicked)
        left_layout.addWidget(self.dir_table, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(5)

        self.btn_add_dir = QPushButton("+ 添加文件夹...")
        self.btn_add_dir.clicked.connect(self._on_browse_folder)

        self.btn_add_files = QPushButton("+ 添加文件...")
        self.btn_add_files.clicked.connect(self._on_browse_files)

        self.btn_toggle_state = QPushButton("切换 正常/排除")
        self.btn_toggle_state.setToolTip("与 dupeGuru 一致：可将某个子目录标记为「排除」以在扫描时跳过")
        self.btn_toggle_state.clicked.connect(self._on_toggle_selected_state)

        self.btn_remove = QPushButton("- 移除选中")
        self.btn_remove.clicked.connect(self._on_remove_selected)

        self.btn_clear = QPushButton("清空列表")
        self.btn_clear.clicked.connect(self.clear_entries)

        for b in (
            self.btn_add_dir,
            self.btn_add_files,
            self.btn_toggle_state,
            self.btn_remove,
            self.btn_clear,
        ):
            btn_row.addWidget(b)
        btn_row.addStretch(1)
        left_layout.addLayout(btn_row)

        root_layout.addLayout(left_layout, 1)

        # Right side: scan mode, options & primary Scan/Stop button
        right_panel = QWidget(self)
        right_panel.setFixedWidth(255)
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(4, 0, 0, 0)
        right_layout.setSpacing(6)

        lbl_engine = QLabel("检测引擎模式:")
        right_layout.addWidget(lbl_engine)

        self.combo_engine = QComboBox(self)
        for mode in (EngineMode.FAST, EngineMode.DEEP, EngineMode.EPUBCHECK):
            self.combo_engine.addItem(mode.label, mode.value)
        right_layout.addWidget(self.combo_engine)

        self.chk_recursive = QCheckBox("包含所有子文件夹", self)
        self.chk_recursive.setChecked(True)
        right_layout.addWidget(self.chk_recursive)

        right_layout.addStretch(1)

        self.btn_scan = QPushButton("开始扫描 (Scan)", self)
        self.btn_scan.setMinimumHeight(34)
        font = self.btn_scan.font()
        font.setBold(True)
        self.btn_scan.setFont(font)
        self.btn_scan.clicked.connect(self._on_scan_btn_clicked)
        right_layout.addWidget(self.btn_scan)

        root_layout.addWidget(right_panel)

    def set_compact_mode(self, compact: bool) -> None:
        if compact:
            self.setMinimumHeight(115)
        else:
            self.setMinimumHeight(240)

    # --- Drag & Drop ---

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if not self._is_scanning and event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        if self._is_scanning:
            event.ignore()
            return
        paths: list[Path] = []
        for url in event.mimeData().urls():
            if url.isLocalFile():
                p = Path(url.toLocalFile())
                if p.is_dir() or (p.is_file() and p.suffix.lower() == ".epub"):
                    paths.append(p)
        if paths:
            self.add_paths(paths)
            event.acceptProposedAction()

    # --- Public Data API ---

    def get_entries(self) -> list[DirectoryEntry]:
        return list(self._entries)

    def get_normal_root_dirs(self) -> list[Path]:
        return [
            e.path
            for e in self._entries
            if e.state == DirectoryState.NORMAL and e.path.is_dir()
        ]

    def get_engine_mode(self) -> EngineMode:
        val = self.combo_engine.currentData()
        return EngineMode(val)

    def set_engine_mode(self, mode: EngineMode) -> None:
        idx = self.combo_engine.findData(mode.value)
        if idx >= 0:
            self.combo_engine.setCurrentIndex(idx)

    def is_recursive(self) -> bool:
        return self.chk_recursive.isChecked()

    def set_recursive(self, recursive: bool) -> None:
        self.chk_recursive.setChecked(recursive)

    def set_scanning(self, scanning: bool) -> None:
        self._is_scanning = scanning
        for w in (
            self.btn_add_dir,
            self.btn_add_files,
            self.btn_toggle_state,
            self.btn_remove,
            self.btn_clear,
            self.combo_engine,
            self.chk_recursive,
        ):
            w.setEnabled(not scanning)

        if scanning:
            self.btn_scan.setText("停止扫描 (Stop)")
            self.btn_scan.setStyleSheet("QPushButton { color: #B71C1C; }")
        else:
            self.btn_scan.setText("开始扫描 (Scan)")
            self.btn_scan.setStyleSheet("")

    def add_paths(self, paths: list[Path], default_state: DirectoryState = DirectoryState.NORMAL) -> int:
        existing_resolved = set()
        for e in self._entries:
            try:
                existing_resolved.add(e.path.resolve())
            except OSError:
                existing_resolved.add(e.path)

        added = 0
        for p in paths:
            try:
                rp = p.resolve()
            except OSError:
                continue
            if not rp.exists():
                continue
            if not (rp.is_dir() or (rp.is_file() and rp.suffix.lower() == ".epub")):
                continue
            if rp in existing_resolved:
                continue
            existing_resolved.add(rp)
            self._entries.append(DirectoryEntry(path=rp, state=default_state))
            added += 1

        if added > 0:
            self._refresh_table()
            self.directories_changed.emit()
        return added

    def clear_entries(self) -> None:
        if not self._entries:
            return
        self._entries.clear()
        self._refresh_table()
        self.directories_changed.emit()

    # --- Internal UI Callbacks ---

    def _refresh_table(self) -> None:
        self.dir_table.setRowCount(len(self._entries))
        for row, entry in enumerate(self._entries):
            path_item = QTableWidgetItem(str(entry.path))
            path_item.setToolTip(str(entry.path))

            state_item = QTableWidgetItem(entry.state.label)
            state_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if entry.state == DirectoryState.EXCLUDED:
                state_item.setForeground(QColor("#C62828"))
                path_item.setForeground(QColor("#888888"))
            else:
                state_item.setForeground(QColor("#2E7D32"))

            self.dir_table.setItem(row, 0, path_item)
            self.dir_table.setItem(row, 1, state_item)

    def _on_browse_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择包含 EPUB 的文件夹")
        if folder:
            self.add_paths([Path(folder)])

    def _on_browse_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "选择一个或多个 EPUB 文件",
            "",
            "EPUB 电子书 (*.epub);;所有文件 (*.*)",
        )
        if files:
            self.add_paths([Path(f) for f in files])

    def _selected_rows(self) -> list[int]:
        rows = sorted({idx.row() for idx in self.dir_table.selectionModel().selectedRows()})
        return [r for r in rows if 0 <= r < len(self._entries)]

    def _on_toggle_selected_state(self) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        for r in rows:
            curr = self._entries[r].state
            self._entries[r].state = (
                DirectoryState.EXCLUDED if curr == DirectoryState.NORMAL else DirectoryState.NORMAL
            )
        self._refresh_table()
        self.directories_changed.emit()

    def _on_item_double_clicked(self, item: QTableWidgetItem) -> None:
        if self._is_scanning:
            return
        row = item.row()
        if 0 <= row < len(self._entries):
            curr = self._entries[row].state
            self._entries[row].state = (
                DirectoryState.EXCLUDED if curr == DirectoryState.NORMAL else DirectoryState.NORMAL
            )
            self._refresh_table()
            self.directories_changed.emit()

    def _on_remove_selected(self) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        for r in reversed(rows):
            del self._entries[r]
        self._refresh_table()
        self.directories_changed.emit()

    def _on_scan_btn_clicked(self) -> None:
        if self._is_scanning:
            self.stop_requested.emit()
        else:
            self.scan_requested.emit()
