from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Optional

from PySide6.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    QSortFilterProxyModel,
    Qt,
    Signal,
)
from PySide6.QtGui import QColor, QFont

from core.models import EpubCheckResult, ScanStatus
from core.platform_utils import format_size


class ResultTableModel(QAbstractTableModel):
    counts_changed = Signal()

    SORT_ROLE = Qt.ItemDataRole.UserRole + 1
    OBJECT_ROLE = Qt.ItemDataRole.UserRole + 2

    COL_MARK = 0
    COL_STATUS = 1
    COL_FILENAME = 2
    COL_TITLE = 3
    COL_SIZE = 4
    COL_SUMMARY = 5
    COL_ENGINE = 6
    COL_DIR = 7

    HEADERS = [
        "标记",
        "状态",
        "文件名",
        "书名",
        "大小",
        "原因摘要 / 错误码",
        "检测引擎",
        "所在目录",
    ]

    STATUS_COLORS = {
        ScanStatus.BROKEN: QColor("#C62828"),
        ScanStatus.DRM: QColor("#6A1B9A"),
        ScanStatus.WARNING: QColor("#EF6C00"),
        ScanStatus.OK: QColor("#2E7D32"),
    }

    STATUS_PREFIX = {
        ScanStatus.BROKEN: "● ",
        ScanStatus.DRM: "◆ ",
        ScanStatus.WARNING: "▲ ",
        ScanStatus.OK: "● ",
    }

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._items: list[EpubCheckResult] = []
        self._path_index: dict[Path, int] = {}

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid():
            return 0
        return len(self._items)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid():
            return 0
        return len(self.HEADERS)

    def headerData(
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            if 0 <= section < len(self.HEADERS):
                return self.HEADERS[section]
        return None

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        base = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if index.column() == self.COL_MARK:
            return base | Qt.ItemFlag.ItemIsUserCheckable
        return base

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        row = index.row()
        if row < 0 or row >= len(self._items):
            return None

        item = self._items[row]
        col = index.column()

        if role == self.OBJECT_ROLE:
            return item

        if role == Qt.ItemDataRole.CheckStateRole and col == self.COL_MARK:
            return Qt.CheckState.Checked if item.marked else Qt.CheckState.Unchecked

        if role == Qt.ItemDataRole.DisplayRole:
            if col == self.COL_MARK:
                return ""
            if col == self.COL_STATUS:
                return f"{self.STATUS_PREFIX[item.status]}{item.status.label}"
            if col == self.COL_FILENAME:
                return item.file_name
            if col == self.COL_TITLE:
                return item.title
            if col == self.COL_SIZE:
                return format_size(item.file_size)
            if col == self.COL_SUMMARY:
                return item.summary
            if col == self.COL_ENGINE:
                return item.engine_used
            if col == self.COL_DIR:
                return item.parent_dir

        if role == Qt.ItemDataRole.ToolTipRole:
            if col in (self.COL_FILENAME, self.COL_DIR):
                return str(item.file_path)
            if col == self.COL_SUMMARY:
                return f"[{item.primary_code}] {item.summary}"

        if role == Qt.ItemDataRole.TextAlignmentRole:
            if col == self.COL_SIZE:
                return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            if col in (self.COL_MARK, self.COL_ENGINE):
                return int(Qt.AlignmentFlag.AlignCenter)
            return int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        if role == Qt.ItemDataRole.ForegroundRole:
            if col == self.COL_STATUS:
                return self.STATUS_COLORS.get(item.status)
            if item.status == ScanStatus.BROKEN and col == self.COL_SUMMARY:
                return self.STATUS_COLORS[ScanStatus.BROKEN]

        if role == Qt.ItemDataRole.FontRole:
            if item.marked or col == self.COL_STATUS:
                font = QFont()
                font.setBold(True)
                return font

        if role == self.SORT_ROLE:
            if col == self.COL_MARK:
                return (0 if item.marked else 1, item.file_name.lower())
            if col == self.COL_STATUS:
                return (item.status.severity_order, item.file_name.lower())
            if col == self.COL_FILENAME:
                return item.file_name.lower()
            if col == self.COL_TITLE:
                return item.title.lower()
            if col == self.COL_SIZE:
                return item.file_size
            if col == self.COL_SUMMARY:
                return item.summary.lower()
            if col == self.COL_ENGINE:
                return item.engine_used.lower()
            if col == self.COL_DIR:
                return item.parent_dir.lower()

        return None

    def setData(
        self,
        index: QModelIndex,
        value: Any,
        role: int = Qt.ItemDataRole.EditRole,
    ) -> bool:
        if not index.isValid():
            return False
        if index.column() == self.COL_MARK and role == Qt.ItemDataRole.CheckStateRole:
            row = index.row()
            if 0 <= row < len(self._items):
                checked = Qt.CheckState(value) == Qt.CheckState.Checked
                if self._items[row].marked != checked:
                    self._items[row].marked = checked
                    left = self.index(row, 0)
                    right = self.index(row, self.columnCount() - 1)
                    self.dataChanged.emit(left, right)
                    self.counts_changed.emit()
                return True
        return False

    # --- Batch & mutation methods ---

    def clear_all(self) -> None:
        self.beginResetModel()
        self._items.clear()
        self._path_index.clear()
        self.endResetModel()
        self.counts_changed.emit()

    def append_batch(self, batch: list[EpubCheckResult]) -> None:
        if not batch:
            return
        start = len(self._items)
        end = start + len(batch) - 1
        self.beginInsertRows(QModelIndex(), start, end)
        for idx_offset, item in enumerate(batch):
            self._items.append(item)
            self._path_index[item.file_path] = start + idx_offset
        self.endInsertRows()
        self.counts_changed.emit()

    def update_result_by_path(self, file_path: Path, new_res: EpubCheckResult) -> None:
        row = self._path_index.get(file_path)
        if row is None:
            # Try resolved match
            try:
                rp = file_path.resolve()
            except OSError:
                rp = file_path
            for idx, existing in enumerate(self._items):
                if existing.file_path == rp or existing.file_path == file_path:
                    row = idx
                    break
        if row is None or not (0 <= row < len(self._items)):
            return
        new_res.marked = self._items[row].marked
        self._items[row] = new_res
        self._path_index[new_res.file_path] = row
        left = self.index(row, 0)
        right = self.index(row, self.columnCount() - 1)
        self.dataChanged.emit(left, right)
        self.counts_changed.emit()

    def remove_by_paths(self, paths_to_remove: set[Path]) -> None:
        if not paths_to_remove or not self._items:
            return
        resolved_remove = set()
        for p in paths_to_remove:
            resolved_remove.add(p)
            try:
                resolved_remove.add(p.resolve())
            except OSError:
                pass

        survivors = [item for item in self._items if item.file_path not in resolved_remove]
        if len(survivors) == len(self._items):
            return

        self.beginResetModel()
        self._items = survivors
        self._path_index = {item.file_path: idx for idx, item in enumerate(self._items)}
        self.endResetModel()
        self.counts_changed.emit()

    def item_at(self, row: int) -> Optional[EpubCheckResult]:
        if 0 <= row < len(self._items):
            return self._items[row]
        return None

    def all_items(self) -> list[EpubCheckResult]:
        return list(self._items)

    def get_marked_results(self) -> list[EpubCheckResult]:
        return [item for item in self._items if item.marked]

    def mark_by_predicate(
        self,
        predicate: Callable[[EpubCheckResult], bool],
        clear_others: bool = True,
    ) -> int:
        if not self._items:
            return 0
        changed = False
        marked_total = 0
        for item in self._items:
            hit = predicate(item)
            new_state = True if hit else (False if clear_others else item.marked)
            if item.marked != new_state:
                item.marked = new_state
                changed = True
            if item.marked:
                marked_total += 1

        if changed:
            self.dataChanged.emit(
                self.index(0, 0),
                self.index(len(self._items) - 1, self.columnCount() - 1),
            )
            self.counts_changed.emit()
        return marked_total

    def set_rows_marked(self, rows: list[int], marked: bool) -> None:
        if not rows:
            return
        min_r = len(self._items)
        max_r = -1
        changed = False
        for r in rows:
            if 0 <= r < len(self._items) and self._items[r].marked != marked:
                self._items[r].marked = marked
                changed = True
                min_r = min(min_r, r)
                max_r = max(max_r, r)
        if changed and max_r >= min_r:
            self.dataChanged.emit(
                self.index(min_r, 0),
                self.index(max_r, self.columnCount() - 1),
            )
            self.counts_changed.emit()

    def toggle_rows_marked(self, rows: list[int]) -> None:
        valid_rows = [r for r in rows if 0 <= r < len(self._items)]
        if not valid_rows:
            return
        # Follow dupeGuru behavior: if any selected row is unmarked, mark all selected; else unmark all
        should_mark = any(not self._items[r].marked for r in valid_rows)
        self.set_rows_marked(valid_rows, should_mark)

    def invert_marks(self, rows: Optional[list[int]] = None) -> None:
        if not self._items:
            return
        target_rows = rows if rows is not None else list(range(len(self._items)))
        if not target_rows:
            return
        for r in target_rows:
            if 0 <= r < len(self._items):
                self._items[r].marked = not self._items[r].marked
        self.dataChanged.emit(
            self.index(0, 0),
            self.index(len(self._items) - 1, self.columnCount() - 1),
        )
        self.counts_changed.emit()

    def get_counts(self) -> dict[str, int]:
        counts = {
            "total": len(self._items),
            "abnormal": 0,
            "broken": 0,
            "drm": 0,
            "warning": 0,
            "ok": 0,
            "marked": 0,
        }
        for item in self._items:
            if item.marked:
                counts["marked"] += 1
            if item.status == ScanStatus.OK:
                counts["ok"] += 1
            else:
                counts["abnormal"] += 1
                if item.status == ScanStatus.BROKEN:
                    counts["broken"] += 1
                elif item.status == ScanStatus.DRM:
                    counts["drm"] += 1
                elif item.status == ScanStatus.WARNING:
                    counts["warning"] += 1
        return counts


class ResultFilterProxyModel(QSortFilterProxyModel):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._category = "ALL"  # ALL, ABNORMAL, BROKEN, DRM, WARNING, OK
        self._search_text = ""
        self.setSortRole(ResultTableModel.SORT_ROLE)
        self.setDynamicSortFilter(True)

    def set_category_filter(self, category: str) -> None:
        cat = category.upper()
        if self._category != cat:
            self._category = cat
            self.invalidateFilter()

    def set_search_query(self, query: str) -> None:
        q = query.strip().lower()
        if self._search_text != q:
            self._search_text = q
            self.invalidateFilter()

    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex) -> bool:
        src_model = self.sourceModel()
        if not isinstance(src_model, ResultTableModel):
            return True
        item = src_model.item_at(source_row)
        if item is None:
            return False

        # Category filter
        if self._category == "ABNORMAL":
            if item.status == ScanStatus.OK:
                return False
        elif self._category == "BROKEN":
            if item.status != ScanStatus.BROKEN:
                return False
        elif self._category == "DRM":
            if item.status != ScanStatus.DRM:
                return False
        elif self._category == "WARNING":
            if item.status != ScanStatus.WARNING:
                return False
        elif self._category == "OK":
            if item.status != ScanStatus.OK:
                return False

        # Search query filter
        if self._search_text:
            haystack = " ".join(
                (
                    item.file_name,
                    item.parent_dir,
                    item.title,
                    item.author,
                    item.summary,
                    item.primary_code,
                    item.engine_used,
                )
            ).lower()
            if self._search_text not in haystack:
                return False

        return True

    def visible_source_rows(self) -> list[int]:
        rows: list[int] = []
        for proxy_row in range(self.rowCount()):
            src_idx = self.mapToSource(self.index(proxy_row, 0))
            if src_idx.isValid():
                rows.append(src_idx.row())
        return rows

    def visible_results(self) -> list[EpubCheckResult]:
        src_model = self.sourceModel()
        if not isinstance(src_model, ResultTableModel):
            return []
        out: list[EpubCheckResult] = []
        for r in self.visible_source_rows():
            item = src_model.item_at(r)
            if item is not None:
                out.append(item)
        return out

    def lessThan(self, left: QModelIndex, right: QModelIndex) -> bool:
        l_val = self.sourceModel().data(left, ResultTableModel.SORT_ROLE)
        r_val = self.sourceModel().data(right, ResultTableModel.SORT_ROLE)
        if l_val is None and r_val is None:
            return False
        if l_val is None:
            return True
        if r_val is None:
            return False
        try:
            return l_val < r_val
        except TypeError:
            return str(l_val) < str(r_val)
