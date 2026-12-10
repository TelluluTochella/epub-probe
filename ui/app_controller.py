from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QObject, Qt, QThread, Signal
from PySide6.QtGui import QAction, QActionGroup, QCloseEvent
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QMainWindow,
    QMessageBox,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from core.actions import (
    export_results_csv,
    export_results_json,
    move_files_to_trash,
    quarantine_files,
)
from core.epubcheck_runner import check_epub_with_epubcheck, resolve_epubcheck_env
from core.models import (
    DirectoryEntry,
    EngineMode,
    EpubCheckResult,
    LayoutMode,
    ScanOptions,
)
from core.scanner import collect_epub_files, compute_worker_count, scan_files
from ui.directory_panel import DirectoryPanel
from ui.epubcheck_download_dialog import EpubCheckDownloadDialog
from ui.result_model import ResultTableModel
from ui.results_panel import ResultsPanel
from ui.settings_dialog import (
    AppConfig,
    QuarantineDialog,
    SettingsDialog,
    get_qsettings,
    load_app_config,
    save_app_config,
)


class ScanWorkerThread(QThread):
    total_discovered = Signal(int)
    batch_ready = Signal(list, int, int, float)  # batch, completed, total, speed_bps
    scan_finished = Signal(int, float, bool)  # completed, elapsed_sec, was_cancelled
    scan_error = Signal(str)

    def __init__(
        self,
        entries: list[DirectoryEntry],
        options: ScanOptions,
        app_root: Optional[Path] = None,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self._entries = entries
        self._options = options
        self._app_root = app_root
        self._cancel_event = threading.Event()

    def request_cancel(self) -> None:
        self._cancel_event.set()

    def run(self) -> None:
        t0 = time.perf_counter()
        try:
            files = collect_epub_files(
                entries=self._entries,
                recursive=self._options.recursive,
                cancel_event=self._cancel_event,
            )
            if self._cancel_event.is_set():
                self.scan_finished.emit(0, time.perf_counter() - t0, True)
                return

            total = len(files)
            self.total_discovered.emit(total)
            if total == 0:
                self.scan_finished.emit(0, time.perf_counter() - t0, False)
                return

            t_scan_start = time.perf_counter()

            def _on_batch(batch: list[EpubCheckResult], done_count: int, total_count: int) -> None:
                dt = max(0.001, time.perf_counter() - t_scan_start)
                speed = done_count / dt
                self.batch_ready.emit(batch, done_count, total_count, speed)

            results = scan_files(
                files=files,
                options=self._options,
                cancel_event=self._cancel_event,
                on_batch=_on_batch,
                batch_size=50,
                batch_interval_sec=0.1,
                app_root=self._app_root,
            )
            elapsed = time.perf_counter() - t0
            self.scan_finished.emit(len(results), elapsed, self._cancel_event.is_set())
        except Exception as exc:
            self.scan_error.emit(str(exc))


class EpubCheckRecheckThread(QThread):
    item_updated = Signal(object, object, int, int, float)  # Path, EpubCheckResult, done, total, speed
    recheck_finished = Signal(int, float, bool)
    recheck_error = Signal(str)

    def __init__(
        self,
        files: list[Path],
        options: ScanOptions,
        app_root: Optional[Path] = None,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self._files = files
        self._options = ScanOptions(
            engine_mode=EngineMode.EPUBCHECK,
            recursive=options.recursive,
            max_workers=options.max_workers,
            java_path=options.java_path,
            epubcheck_jar_path=options.epubcheck_jar_path,
            epubcheck_error_as_broken=options.epubcheck_error_as_broken,
            epubcheck_timeout_sec=options.epubcheck_timeout_sec,
        )
        self._app_root = app_root
        self._cancel_event = threading.Event()

    def request_cancel(self) -> None:
        self._cancel_event.set()

    def run(self) -> None:
        from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

        t0 = time.perf_counter()
        total = len(self._files)
        if total == 0:
            self.recheck_finished.emit(0, 0.0, False)
            return

        workers = compute_worker_count(self._options)
        completed = 0
        try:
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="ec_recheck") as pool:
                fut_map = {}
                it = iter(self._files)
                max_in_flight = workers * 2

                while len(fut_map) < max_in_flight:
                    if self._cancel_event.is_set():
                        break
                    try:
                        fp = next(it)
                    except StopIteration:
                        break
                    fut = pool.submit(check_epub_with_epubcheck, fp, self._options, self._app_root)
                    fut_map[fut] = fp

                while fut_map:
                    if self._cancel_event.is_set():
                        for f in fut_map:
                            f.cancel()
                        break
                    done_set, _ = wait(set(fut_map.keys()), timeout=0.1, return_when=FIRST_COMPLETED)
                    for f in done_set:
                        fp = fut_map.pop(f)
                        if self._cancel_event.is_set():
                            break
                        res = f.result()
                        completed += 1
                        speed = completed / max(0.001, time.perf_counter() - t0)
                        self.item_updated.emit(fp, res, completed, total, speed)

                        if not self._cancel_event.is_set():
                            try:
                                nfp = next(it)
                                nfut = pool.submit(
                                    check_epub_with_epubcheck, nfp, self._options, self._app_root
                                )
                                fut_map[nfut] = nfp
                            except StopIteration:
                                pass

            self.recheck_finished.emit(completed, time.perf_counter() - t0, self._cancel_event.is_set())
        except Exception as exc:
            self.recheck_error.emit(str(exc))


class _ManagedWindow(QMainWindow):
    closing = Signal()

    def __init__(self, controller: "AppController", title: str) -> None:
        super().__init__()
        self._controller = controller
        self.setWindowTitle(title)

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._controller.is_busy():
            ans = QMessageBox.question(
                self,
                "扫描正在进行",
                "当前正在执行扫描或校验任务，确定要停止任务并关闭窗口吗？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self._controller.stop_active_jobs()

        self._controller.save_window_state()
        self.closing.emit()
        event.accept()


class AppController(QObject):
    """
    Coordinates core engines, shared UI panels, and dynamic layout switching between:
    - Single-Window Integrated Mode (DirectoryPanel + ResultsPanel in one splitter)
    - Classic dupeGuru Dual-Window Mode (Directories Window + Results Window)
    """

    def __init__(self, app_root: Path, initial_paths: Optional[list[Path]] = None) -> None:
        super().__init__()
        self.app_root = app_root
        self.settings = get_qsettings()
        self.config: AppConfig = load_app_config(self.settings)

        # Shared state & reusable panels (never destroyed on layout switch)
        self.result_model = ResultTableModel(self)
        self.dir_panel = DirectoryPanel()
        self.results_panel = ResultsPanel(self.result_model)

        self.dir_panel.set_engine_mode(self.config.default_engine)
        self.dir_panel.set_recursive(self.config.recursive)

        # Host window shells
        self.single_window: Optional[_ManagedWindow] = None
        self.single_splitter: Optional[QSplitter] = None
        self.dual_dir_window: Optional[_ManagedWindow] = None
        self.dual_results_window: Optional[_ManagedWindow] = None

        self._scan_worker: Optional[ScanWorkerThread] = None
        self._recheck_worker: Optional[EpubCheckRecheckThread] = None
        self._layout_actions: list[tuple[QAction, QAction]] = []

        self._wire_signals()

        if initial_paths:
            self.dir_panel.add_paths(initial_paths)

        self.apply_layout_mode(self.config.layout_mode, initial=True)

    def _wire_signals(self) -> None:
        self.dir_panel.scan_requested.connect(self.start_scan)
        self.dir_panel.stop_requested.connect(self.stop_active_jobs)
        self.results_panel.show_directories_requested.connect(self.bring_directories_window_to_front)
        self.results_panel.paths_dropped.connect(self._on_paths_dropped_on_results)
        self.results_panel.trash_marked_requested.connect(self.action_trash_marked)
        self.results_panel.quarantine_marked_requested.connect(self.action_quarantine_marked)
        self.results_panel.export_requested.connect(self.action_export_report)
        self.results_panel.epubcheck_files_requested.connect(self.start_epubcheck_recheck)

    def is_busy(self) -> bool:
        scan_running = self._scan_worker is not None and self._scan_worker.isRunning()
        recheck_running = self._recheck_worker is not None and self._recheck_worker.isRunning()
        return scan_running or recheck_running

    def active_parent_window(self) -> QWidget:
        active = QApplication.activeWindow()
        if active is not None:
            return active
        if self.config.layout_mode == LayoutMode.SINGLE and self.single_window:
            return self.single_window
        if self.dual_results_window and self.dual_results_window.isVisible():
            return self.dual_results_window
        if self.dual_dir_window:
            return self.dual_dir_window
        return self.results_panel

    # --- Menu Bar Construction ---

    def _populate_menubar(self, win: QMainWindow) -> None:
        mb = win.menuBar()
        mb.clear()

        # File Menu
        file_menu = mb.addMenu("文件(&F)")
        act_add_folder = file_menu.addAction("添加扫描文件夹(&D)...")
        act_add_folder.setShortcut("Ctrl+O")
        act_add_folder.triggered.connect(self.dir_panel._on_browse_folder)

        act_add_files = file_menu.addAction("添加 EPUB 文件(&E)...")
        act_add_files.triggered.connect(self.dir_panel._on_browse_files)

        file_menu.addSeparator()

        act_export_all = file_menu.addAction("导出全部检测报告(&R)...")
        act_export_all.setShortcut("Ctrl+S")
        act_export_all.triggered.connect(lambda: self.action_export_report("all"))

        file_menu.addSeparator()

        act_settings = file_menu.addAction("设置(&P)...")
        act_settings.setShortcut("Ctrl+,")
        act_settings.triggered.connect(self.open_settings_dialog)

        file_menu.addSeparator()

        act_quit = file_menu.addAction("退出(&X)")
        act_quit.setShortcut("Ctrl+Q")
        act_quit.triggered.connect(self.quit_application)

        # View / Layout Menu
        view_menu = mb.addMenu("视图(&V)")
        grp = QActionGroup(win)
        grp.setExclusive(True)

        act_single = QAction("单窗口整合模式", win)
        act_single.setCheckable(True)
        act_single.triggered.connect(lambda: self.switch_layout_mode(LayoutMode.SINGLE))

        act_dual = QAction("经典 dupeGuru 双窗口模式", win)
        act_dual.setCheckable(True)
        act_dual.triggered.connect(lambda: self.switch_layout_mode(LayoutMode.DUAL))

        grp.addAction(act_single)
        grp.addAction(act_dual)
        view_menu.addAction(act_single)
        view_menu.addAction(act_dual)
        self._layout_actions.append((act_single, act_dual))

        view_menu.addSeparator()
        act_show_dirs = view_menu.addAction("显示目录选择窗口")
        act_show_dirs.triggered.connect(self.bring_directories_window_to_front)

        act_show_res = view_menu.addAction("显示结果列表窗口")
        act_show_res.triggered.connect(self.bring_results_window_to_front)

        # Help Menu
        help_menu = mb.addMenu("帮助(&H)")
        act_about = help_menu.addAction("关于 EpubProbe 与四级检测标准(&A)")
        act_about.triggered.connect(self.show_about_dialog)

        self._sync_layout_menu_checks()

    def _sync_layout_menu_checks(self) -> None:
        is_dual = self.config.layout_mode == LayoutMode.DUAL
        for act_single, act_dual in self._layout_actions:
            act_single.setChecked(not is_dual)
            act_dual.setChecked(is_dual)

    # --- Dynamic Single / Dual Window Switching ---

    def switch_layout_mode(self, new_mode: LayoutMode) -> None:
        if new_mode == self.config.layout_mode:
            self._sync_layout_menu_checks()
            return
        self.save_window_state()
        self.config.layout_mode = new_mode
        save_app_config(self.config, self.settings)
        self.apply_layout_mode(new_mode, initial=False)

    def apply_layout_mode(self, mode: LayoutMode, initial: bool = False) -> None:
        # Detach shared panels cleanly from any existing container before re-parenting
        self.dir_panel.setParent(None)
        self.results_panel.setParent(None)

        if mode == LayoutMode.SINGLE:
            if self.dual_dir_window:
                self.dual_dir_window.hide()
            if self.dual_results_window:
                self.dual_results_window.hide()

            if self.single_window is None:
                self.single_window = _ManagedWindow(self, "EpubProbe — 轻量级 EPUB 可用性批量检测")
                self.single_window.resize(1120, 720)
                self._populate_menubar(self.single_window)

                central = QWidget(self.single_window)
                vbox = QVBoxLayout(central)
                vbox.setContentsMargins(2, 2, 2, 2)
                vbox.setSpacing(2)

                self.single_splitter = QSplitter(Qt.Orientation.Vertical, central)
                vbox.addWidget(self.single_splitter)
                self.single_window.setCentralWidget(central)

                geom = self.settings.value("geometry/single_window")
                if geom:
                    self.single_window.restoreGeometry(geom)

            assert self.single_splitter is not None
            self.dir_panel.set_compact_mode(True)
            self.results_panel.set_dual_window_mode(False)

            self.single_splitter.addWidget(self.dir_panel)
            self.single_splitter.addWidget(self.results_panel)
            self.single_splitter.setStretchFactor(0, 0)
            self.single_splitter.setStretchFactor(1, 1)
            self.single_splitter.setSizes([155, 545])

            self.dir_panel.show()
            self.results_panel.show()
            self.single_window.show()
            self.single_window.raise_()
            self.single_window.activateWindow()

        else:
            # Classic dupeGuru Dual-Window Mode
            if self.single_window:
                self.single_window.hide()

            if self.dual_dir_window is None:
                self.dual_dir_window = _ManagedWindow(self, "EpubProbe — 选择扫描目录 (Directories)")
                self.dual_dir_window.resize(760, 340)
                self._populate_menubar(self.dual_dir_window)
                geom_d = self.settings.value("geometry/dual_dir_window")
                if geom_d:
                    self.dual_dir_window.restoreGeometry(geom_d)

            if self.dual_results_window is None:
                self.dual_results_window = _ManagedWindow(self, "EpubProbe — 检测结果 (Results)")
                self.dual_results_window.resize(1100, 650)
                self._populate_menubar(self.dual_results_window)
                geom_r = self.settings.value("geometry/dual_results_window")
                if geom_r:
                    self.dual_results_window.restoreGeometry(geom_r)

            self.dir_panel.set_compact_mode(False)
            self.results_panel.set_dual_window_mode(True)

            self.dual_dir_window.setCentralWidget(self.dir_panel)
            self.dual_results_window.setCentralWidget(self.results_panel)

            self.dir_panel.show()
            self.results_panel.show()

            self.dual_dir_window.show()
            # If there are already results (or currently scanning), keep Results Window visible too
            if self.result_model.rowCount() > 0 or self.is_busy():
                self.dual_results_window.show()
                self.dual_results_window.raise_()
                self.dual_results_window.activateWindow()
            else:
                if not initial:
                    self.dual_results_window.hide()
                self.dual_dir_window.raise_()
                self.dual_dir_window.activateWindow()

        self._sync_layout_menu_checks()

    def bring_directories_window_to_front(self) -> None:
        if self.config.layout_mode == LayoutMode.SINGLE and self.single_window:
            self.single_window.showNormal()
            self.single_window.raise_()
            self.single_window.activateWindow()
            return
        if self.dual_dir_window:
            self.dual_dir_window.show()
            if self.dual_dir_window.isMinimized():
                self.dual_dir_window.showNormal()
            self.dual_dir_window.raise_()
            self.dual_dir_window.activateWindow()

    def bring_results_window_to_front(self) -> None:
        if self.config.layout_mode == LayoutMode.SINGLE and self.single_window:
            self.single_window.showNormal()
            self.single_window.raise_()
            self.single_window.activateWindow()
            return
        if self.dual_results_window:
            self.dual_results_window.show()
            if self.dual_results_window.isMinimized():
                self.dual_results_window.showNormal()
            self.dual_results_window.raise_()
            self.dual_results_window.activateWindow()

    def save_window_state(self) -> None:
        self.config.default_engine = self.dir_panel.get_engine_mode()
        self.config.recursive = self.dir_panel.is_recursive()
        save_app_config(self.config, self.settings)

        if self.single_window:
            self.settings.setValue("geometry/single_window", self.single_window.saveGeometry())
        if self.dual_dir_window:
            self.settings.setValue("geometry/dual_dir_window", self.dual_dir_window.saveGeometry())
        if self.dual_results_window:
            self.settings.setValue(
                "geometry/dual_results_window", self.dual_results_window.saveGeometry()
            )
        self.settings.sync()

    def quit_application(self) -> None:
        if self.is_busy():
            ans = QMessageBox.question(
                self.active_parent_window(),
                "确认退出",
                "检测任务仍在运行，确定要停止并退出程序吗？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
            self.stop_active_jobs()

        self.save_window_state()
        app = QApplication.instance()
        if app:
            app.quit()

    # --- Scanning & EpubCheck Recheck Orchestration ---

    def _build_scan_options(self, override_mode: Optional[EngineMode] = None) -> ScanOptions:
        return ScanOptions(
            engine_mode=override_mode or self.dir_panel.get_engine_mode(),
            recursive=self.dir_panel.is_recursive(),
            max_workers=self.config.max_workers,
            java_path=self.config.java_path,
            epubcheck_jar_path=self.config.epubcheck_jar_path,
            epubcheck_error_as_broken=self.config.epubcheck_error_as_broken,
        )

    def _ensure_epubcheck_ready_or_prompt(self) -> bool:
        env = resolve_epubcheck_env(
            custom_java=self.config.java_path,
            custom_jar=self.config.epubcheck_jar_path,
            app_root=self.app_root,
        )
        if env.available:
            return True

        # Case 1: Official EpubCheck library is missing -> pop up version selector & auto-downloader (default: Latest)
        if not env.jar_path and not env.cli_bin:
            default_dir = self.app_root / "tools" / "epubcheck"
            dl_dlg = EpubCheckDownloadDialog(
                install_dir=default_dir,
                auto_triggered=True,
                parent=self.active_parent_window(),
            )
            if dl_dlg.exec() == EpubCheckDownloadDialog.DialogCode.Accepted and dl_dlg.installed_jar_path:
                default_jar = (default_dir / "epubcheck.jar").resolve()
                installed_resolved = dl_dlg.installed_jar_path.resolve()
                if installed_resolved == default_jar:
                    self.config.epubcheck_jar_path = ""
                else:
                    self.config.epubcheck_jar_path = str(installed_resolved)
                save_app_config(self.config, self.settings)

                env = resolve_epubcheck_env(
                    custom_java=self.config.java_path,
                    custom_jar=self.config.epubcheck_jar_path,
                    app_root=self.app_root,
                )
                if env.available:
                    return True
                # Jar is now installed, only Java is missing -> fall through to Java prompt below
            elif dl_dlg.open_settings_requested:
                self.open_settings_dialog()
                env_after = resolve_epubcheck_env(
                    custom_java=self.config.java_path,
                    custom_jar=self.config.epubcheck_jar_path,
                    app_root=self.app_root,
                )
                return env_after.available
            else:
                return False

        # Case 2: EpubCheck jar exists, but Java runtime was not found
        box = QMessageBox(self.active_parent_window())
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("未检测到 Java 运行环境")
        box.setText(env.error_msg)
        box.setInformativeText("官方 EpubCheck 需要 Java (JRE/JDK 8+) 才能运行。您可以在「设置」中手动指定 java.exe 路径。")
        btn_cfg = box.addButton("打开设置...", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.exec()

        if box.clickedButton() == btn_cfg:
            self.open_settings_dialog()
            env_after = resolve_epubcheck_env(
                custom_java=self.config.java_path,
                custom_jar=self.config.epubcheck_jar_path,
                app_root=self.app_root,
            )
            return env_after.available
        return False

    def start_scan(self) -> None:
        if self.is_busy():
            return

        entries = self.dir_panel.get_entries()
        has_normal = any(e.state.value == "normal" for e in entries)
        if not entries or not has_normal:
            QMessageBox.information(
                self.active_parent_window(),
                "请先添加扫描目录",
                "请先点击「+ 添加文件夹...」或直接将包含 EPUB 的文件夹拖拽到窗口中。",
            )
            return

        options = self._build_scan_options()
        if options.engine_mode == EngineMode.EPUBCHECK:
            if not self._ensure_epubcheck_ready_or_prompt():
                return
            # Refresh options in case user just configured paths in Settings
            options = self._build_scan_options()

        self.save_window_state()
        self.result_model.clear_all()
        self.results_panel.set_last_elapsed(0.0)
        self.dir_panel.set_scanning(True)
        self.results_panel.set_busy_progress(True, 0, 0, 0.0, "正在扫描")

        # In Classic Dual-Window Mode, automatically open and bring forward the Results Window
        if self.config.layout_mode == LayoutMode.DUAL:
            self.bring_results_window_to_front()

        self._scan_worker = ScanWorkerThread(
            entries=entries,
            options=options,
            app_root=self.app_root,
            parent=self,
        )
        self._scan_worker.total_discovered.connect(self._on_scan_total_discovered)
        self._scan_worker.batch_ready.connect(self._on_scan_batch_ready)
        self._scan_worker.scan_finished.connect(self._on_scan_finished)
        self._scan_worker.scan_error.connect(self._on_worker_error)
        self._scan_worker.start()

    def start_epubcheck_recheck(self, file_paths: list[Path]) -> None:
        if self.is_busy() or not file_paths:
            return
        if not self._ensure_epubcheck_ready_or_prompt():
            return

        options = self._build_scan_options(override_mode=EngineMode.EPUBCHECK)
        self.dir_panel.set_scanning(True)
        self.results_panel.set_busy_progress(True, 0, len(file_paths), 0.0, "EpubCheck 复核中")

        self._recheck_worker = EpubCheckRecheckThread(
            files=file_paths,
            options=options,
            app_root=self.app_root,
            parent=self,
        )
        self._recheck_worker.item_updated.connect(self._on_recheck_item_updated)
        self._recheck_worker.recheck_finished.connect(self._on_recheck_finished)
        self._recheck_worker.recheck_error.connect(self._on_worker_error)
        self._recheck_worker.start()

    def stop_active_jobs(self) -> None:
        if self._scan_worker is not None and self._scan_worker.isRunning():
            self._scan_worker.request_cancel()
            self._scan_worker.wait(1500)
        if self._recheck_worker is not None and self._recheck_worker.isRunning():
            self._recheck_worker.request_cancel()
            self._recheck_worker.wait(1500)

    def _on_scan_total_discovered(self, total: int) -> None:
        self.results_panel.set_busy_progress(True, 0, total, 0.0, "正在扫描")

    def _on_scan_batch_ready(
        self,
        batch: list[EpubCheckResult],
        completed: int,
        total: int,
        speed_bps: float,
    ) -> None:
        self.result_model.append_batch(batch)
        self.results_panel.set_busy_progress(True, completed, total, speed_bps, "正在扫描")

    def _on_scan_finished(self, completed: int, elapsed_sec: float, cancelled: bool) -> None:
        self.dir_panel.set_scanning(False)
        self.results_panel.set_last_elapsed(elapsed_sec)
        self.results_panel.set_busy_progress(False)

        if completed == 0 and not cancelled:
            QMessageBox.information(
                self.active_parent_window(),
                "未找到 EPUB 文件",
                "在所选扫描目录中没有找到任何 .epub 电子书文件。",
            )

    def _on_recheck_item_updated(
        self,
        file_path: Path,
        new_result: EpubCheckResult,
        done: int,
        total: int,
        speed_bps: float,
    ) -> None:
        self.result_model.update_result_by_path(file_path, new_result)
        self.results_panel.set_busy_progress(True, done, total, speed_bps, "EpubCheck 复核中")

    def _on_recheck_finished(self, _completed: int, elapsed_sec: float, _cancelled: bool) -> None:
        self.dir_panel.set_scanning(False)
        self.results_panel.set_last_elapsed(elapsed_sec)
        self.results_panel.set_busy_progress(False)

    def _on_worker_error(self, err_msg: str) -> None:
        self.dir_panel.set_scanning(False)
        self.results_panel.set_busy_progress(False)
        QMessageBox.critical(self.active_parent_window(), "执行出错", f"任务发生异常:\n{err_msg}")

    def _on_paths_dropped_on_results(self, paths: list[Path]) -> None:
        added = self.dir_panel.add_paths(paths)
        if added > 0 and self.config.layout_mode == LayoutMode.DUAL:
            self.results_panel.lbl_status.setText(
                f"已将拖入的 {added} 个路径添加至扫描目录列表 — 可切回目录窗口点击「开始扫描」"
            )

    # --- Batch Actions (Trash, Quarantine, Export) ---

    def action_trash_marked(self) -> None:
        marked = self.result_model.get_marked_results()
        if not marked:
            return

        preview_lines = [f"• {r.file_name}  ({r.status.label})" for r in marked[:6]]
        if len(marked) > 6:
            preview_lines.append(f"... 等共 {len(marked):,} 个文件")
        preview_str = "\n".join(preview_lines)

        ans = QMessageBox.question(
            self.active_parent_window(),
            "确认移至回收站",
            f"确定要将已标记的 {len(marked):,} 个 EPUB 文件移至系统回收站吗？\n\n{preview_str}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return

        succeeded, failed = move_files_to_trash([r.file_path for r in marked])
        if succeeded:
            self.result_model.remove_by_paths(set(succeeded))

        if failed:
            err_preview = "\n".join(f"{p.name}: {msg}" for p, msg in failed[:8])
            QMessageBox.warning(
                self.active_parent_window(),
                "部分文件未能移至回收站",
                f"成功移入回收站 {len(succeeded):,} 个，失败 {len(failed):,} 个:\n\n{err_preview}",
            )
        else:
            QMessageBox.information(
                self.active_parent_window(),
                "操作完成",
                f"已成功将 {len(succeeded):,} 个文件移至系统回收站。",
            )

    def action_quarantine_marked(self) -> None:
        marked = self.result_model.get_marked_results()
        if not marked:
            return

        dlg = QuarantineDialog(
            file_count=len(marked),
            initial_dir=self.config.last_quarantine_dir,
            parent=self.active_parent_window(),
        )
        if dlg.exec() != QuarantineDialog.DialogCode.Accepted:
            return

        target_dir = dlg.target_directory()
        preserve = dlg.preserve_tree()
        self.config.last_quarantine_dir = str(target_dir)
        save_app_config(self.config, self.settings)

        succeeded, failed = quarantine_files(
            files=[r.file_path for r in marked],
            target_dir=target_dir,
            preserve_tree=preserve,
            source_roots=self.dir_panel.get_normal_root_dirs(),
        )

        if succeeded:
            moved_srcs = {src for src, _dest in succeeded}
            self.result_model.remove_by_paths(moved_srcs)

        if failed:
            err_preview = "\n".join(f"{p.name}: {msg}" for p, msg in failed[:8])
            QMessageBox.warning(
                self.active_parent_window(),
                "部分文件隔离移动失败",
                f"成功移动 {len(succeeded):,} 个，失败 {len(failed):,} 个:\n\n{err_preview}",
            )
        else:
            QMessageBox.information(
                self.active_parent_window(),
                "隔离移动完成",
                f"已成功将 {len(succeeded):,} 个文件移动到隔离目录:\n{target_dir}",
            )

    def action_export_report(self, scope: str = "all") -> None:
        if scope == "marked":
            items = self.result_model.get_marked_results()
            default_name = "epub_report_marked.csv"
        elif scope == "visible":
            items = self.results_panel.proxy_model.visible_results()
            default_name = "epub_report_filtered.csv"
        else:
            items = self.result_model.all_items()
            default_name = "epub_report_all.csv"

        if not items:
            QMessageBox.information(self.active_parent_window(), "无数据可导出", "当前范围内没有可导出的检测记录。")
            return

        out_str, selected_filter = QFileDialog.getSaveFileName(
            self.active_parent_window(),
            f"导出检测报告（共 {len(items):,} 条）",
            default_name,
            "CSV 表格 - Excel 兼容 (*.csv);;JSON 结构化数据 (*.json)",
        )
        if not out_str:
            return

        out_path = Path(out_str)
        is_json = out_path.suffix.lower() == ".json" or "JSON" in selected_filter
        if is_json and out_path.suffix.lower() != ".json":
            out_path = out_path.with_suffix(".json")
        elif not is_json and out_path.suffix.lower() != ".csv":
            out_path = out_path.with_suffix(".csv")

        try:
            if is_json:
                export_results_json(items, out_path)
            else:
                export_results_csv(items, out_path)
            QMessageBox.information(
                self.active_parent_window(),
                "导出成功",
                f"已成功导出 {len(items):,} 条记录至:\n{out_path}",
            )
        except Exception as exc:
            QMessageBox.critical(self.active_parent_window(), "导出失败", f"写入文件失败:\n{exc}")

    # --- Settings & About Dialogs ---

    def open_settings_dialog(self) -> None:
        dlg = SettingsDialog(self.config, app_root=self.app_root, parent=self.active_parent_window())
        if dlg.exec() == SettingsDialog.DialogCode.Accepted:
            new_cfg = dlg.updated_config()
            old_layout = self.config.layout_mode
            self.config = new_cfg
            save_app_config(self.config, self.settings)
            if new_cfg.layout_mode != old_layout:
                self.apply_layout_mode(new_cfg.layout_mode, initial=False)

    def show_about_dialog(self) -> None:
        QMessageBox.about(
            self.active_parent_window(),
            "关于 EpubProbe",
            "<b>EpubProbe v1.1.1</b> — 轻量级本地 EPUB 可用性批量检测工具<br><br>"
            "<b>交互风格：</b>参考 dupeGuru 高密度表格与「扫描 → 标记 → 安全处置」工作流，"
            "支持<b>单窗口整合模式</b>与<b>经典双窗口模式</b>实时无损切换。<br><br>"
            "<b>双核检测体系：</b>"
            "<ul>"
            "<li><b>快速检测：</b>内置 L1~L3（ZIP 容器、DRM/字体混淆区分、container.xml 与 OPF 正文骨架），毫秒级判定阅读器能否打开。</li>"
            "<li><b>深度检测：</b>内置 L1~L4（增加全包 CRC 数据块解压校验、章节乱码检测及图片/目录资源完整性校验）。</li>"
            "<li><b>严格规范 (EpubCheck)：</b>支持调用官方 W3C EpubCheck 引擎进行出版级合规检验，亦可在结果表右键按需单点复核。</li>"
            "</ul>"
            "全程本地只读扫描，零联网、零修改原文件。",
        )
