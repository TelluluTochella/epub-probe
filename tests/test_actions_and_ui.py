from __future__ import annotations

import csv
import json
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from core.actions import export_results_csv, export_results_json, quarantine_files
from core.checker import check_epub_builtin
from core.models import DirectoryEntry, DirectoryState, LayoutMode, ScanStatus
from core.scanner import collect_epub_files
from tests.make_fixtures import create_empty_epub, create_valid_epub
from ui.app_controller import AppController


def test_excluded_directory_skipping(tmp_path: Path) -> None:
    library = tmp_path / "library"
    keep_sub = library / "sci_fi"
    skip_sub = library / "archived_drafts"

    b1 = create_valid_epub(keep_sub / "keep.epub")
    _b2 = create_empty_epub(skip_sub / "skip_me.epub")

    entries = [
        DirectoryEntry(path=library, state=DirectoryState.NORMAL),
        DirectoryEntry(path=skip_sub, state=DirectoryState.EXCLUDED),
    ]
    collected = collect_epub_files(entries, recursive=True)
    assert collected == [b1.resolve()]


def test_quarantine_preserve_tree_and_collision_rename(tmp_path: Path) -> None:
    root_a = tmp_path / "root_a"
    sub_dir = root_a / "novels" / "2026"
    src_book = create_empty_epub(sub_dir / "broken.epub")

    quarantine_dir = tmp_path / "quarantine"
    # Pre-create colliding file at target relative path to verify safe auto-renaming
    pre_existing = quarantine_dir / "novels" / "2026" / "broken.epub"
    pre_existing.parent.mkdir(parents=True, exist_ok=True)
    pre_existing.write_bytes(b"PRE_EXISTING_DO_NOT_OVERWRITE")

    succeeded, failed = quarantine_files(
        files=[src_book],
        target_dir=quarantine_dir,
        preserve_tree=True,
        source_roots=[root_a],
    )
    assert not failed
    assert len(succeeded) == 1
    moved_src, final_dest = succeeded[0]
    assert not moved_src.exists()
    assert final_dest == quarantine_dir / "novels" / "2026" / "broken (1).epub"
    assert final_dest.exists()
    assert pre_existing.read_bytes() == b"PRE_EXISTING_DO_NOT_OVERWRITE"


def test_export_csv_bom_and_json(tmp_path: Path) -> None:
    b_ok = create_valid_epub(tmp_path / "ok.epub")
    b_bad = create_empty_epub(tmp_path / "bad.epub")
    results = [check_epub_builtin(b_ok), check_epub_builtin(b_bad)]

    csv_path = tmp_path / "report.csv"
    json_path = tmp_path / "report.json"

    export_results_csv(results, csv_path)
    export_results_json(results, json_path)

    raw_csv_bytes = csv_path.read_bytes()
    # Must start with UTF-8 BOM for Excel double-click compatibility
    assert raw_csv_bytes.startswith(b"\xef\xbb\xbf")

    with open(csv_path, "r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f))
    assert len(rows) == 3
    assert rows[0][0] == "状态"
    assert rows[1][2] == "三体：测试样本集"

    parsed_json = json.loads(json_path.read_text(encoding="utf-8"))
    assert len(parsed_json) == 2
    assert {item["status"] for item in parsed_json} == {"OK", "BROKEN"}


def test_single_and_dual_window_lossless_switch(tmp_path: Path, monkeypatch) -> None:
    app = QApplication.instance() or QApplication([])

    # Isolate QSettings into temporary INI file so host user settings are untouched
    ini_file = tmp_path / "test_settings.ini"
    monkeypatch.setattr(
        "ui.app_controller.get_qsettings",
        lambda: QSettings(str(ini_file), QSettings.Format.IniFormat),
    )

    sample_dir = tmp_path / "books"
    b1 = create_valid_epub(sample_dir / "good.epub")
    b2 = create_empty_epub(sample_dir / "corrupt.epub")

    controller = AppController(app_root=tmp_path, initial_paths=[sample_dir])
    try:
        # Starts in Single-Window mode by default
        assert controller.config.layout_mode == LayoutMode.SINGLE
        assert controller.single_window is not None and controller.single_window.isVisible()
        assert not controller.results_panel.btn_back_dirs.isVisible()

        # Populate scan results and mark broken item
        r1 = check_epub_builtin(b1)
        r2 = check_epub_builtin(b2)
        controller.result_model.append_batch([r1, r2])
        controller.result_model.mark_by_predicate(lambda r: r.status == ScanStatus.BROKEN)

        assert controller.result_model.rowCount() == 2
        assert len(controller.result_model.get_marked_results()) == 1

        # Switch dynamically to Classic dupeGuru Dual-Window mode
        controller.switch_layout_mode(LayoutMode.DUAL)
        app.processEvents()

        assert controller.config.layout_mode == LayoutMode.DUAL
        assert controller.dual_dir_window is not None and controller.dual_dir_window.isVisible()
        assert controller.dual_results_window is not None and controller.dual_results_window.isVisible()
        assert not controller.single_window.isVisible()
        assert not controller.results_panel.btn_back_dirs.isHidden()

        # Verify ZERO data loss across layout transition
        assert len(controller.dir_panel.get_entries()) == 1
        assert controller.result_model.rowCount() == 2
        assert len(controller.result_model.get_marked_results()) == 1

        # Verify QSettings persisted DUAL mode
        saved_settings = QSettings(str(ini_file), QSettings.Format.IniFormat)
        assert saved_settings.value("ui/layout_mode") == LayoutMode.DUAL.value

        # Switch back to Single-Window mode
        controller.switch_layout_mode(LayoutMode.SINGLE)
        app.processEvents()

        assert controller.single_window.isVisible()
        assert not controller.dual_dir_window.isVisible()
        assert not controller.dual_results_window.isVisible()
        assert controller.result_model.rowCount() == 2
        assert len(controller.result_model.get_marked_results()) == 1
    finally:
        if controller.single_window:
            controller.single_window.close()
        if controller.dual_dir_window:
            controller.dual_dir_window.close()
        if controller.dual_results_window:
            controller.dual_results_window.close()
        app.processEvents()
