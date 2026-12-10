from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtCore import QThread, Qt, Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
)

from core.epubcheck_downloader import (
    DownloadCancelToken,
    EpubCheckRelease,
    download_and_install_epubcheck,
    fetch_official_releases,
    is_directory_writable,
)
from core.platform_utils import format_size

# Keep background threads alive until their OS socket call unwinds, preventing
# `QThread: Destroyed while thread is still running` without blocking the UI thread.
_ACTIVE_BG_THREADS: set[QThread] = set()


def _track_bg_thread(thread: QThread) -> None:
    _ACTIVE_BG_THREADS.add(thread)
    thread.finished.connect(lambda t=thread: _ACTIVE_BG_THREADS.discard(t))


class _FetchReleasesThread(QThread):
    releases_loaded = Signal(list, bool, str)

    def __init__(self) -> None:
        super().__init__(None)

    def run(self) -> None:
        releases, is_live, warn = fetch_official_releases(timeout_sec=12)
        self.releases_loaded.emit(releases, is_live, warn)


class _DownloadInstallThread(QThread):
    progress_updated = Signal(object, object, str)  # downloaded_bytes, total_bytes, phase_text
    install_succeeded = Signal(object, str)  # Path(installed_jar), tag_name
    install_failed = Signal(str, bool)  # error_msg, was_cancelled

    def __init__(self, release: EpubCheckRelease, install_dir: Path) -> None:
        super().__init__(None)
        self._release = release
        self._install_dir = install_dir
        self._cancel_token = DownloadCancelToken()

    def request_cancel(self) -> None:
        self._cancel_token.cancel()

    def run(self) -> None:
        try:
            jar_path = download_and_install_epubcheck(
                release=self._release,
                install_dir=self._install_dir,
                on_progress=lambda dl, tot, msg: self.progress_updated.emit(dl, tot, msg),
                cancel_token=self._cancel_token,
            )
            if self._cancel_token.is_cancelled():
                self.install_failed.emit("用户已取消下载", True)
                return
            self.install_succeeded.emit(jar_path, self._release.tag_name)
        except InterruptedError as exc:
            self.install_failed.emit(str(exc), True)
        except Exception as exc:
            if self._cancel_token.is_cancelled():
                self.install_failed.emit("用户已取消下载", True)
            else:
                self.install_failed.emit(str(exc), False)


class EpubCheckDownloadDialog(QDialog):
    """
    Dialog to fetch official W3C EpubCheck releases from GitHub, select a version (defaulting to Latest),
    choose a writable target directory, and download + extract automatically with instant cancellation.
    """

    def __init__(
        self,
        install_dir: Path,
        auto_triggered: bool = True,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._install_dir = install_dir
        self._dir_writable = True
        self._auto_triggered = auto_triggered
        self._releases: list[EpubCheckRelease] = []
        self._fetch_thread: Optional[_FetchReleasesThread] = None
        self._dl_thread: Optional[_DownloadInstallThread] = None
        self._downloading = False

        self.installed_jar_path: Optional[Path] = None
        self.open_settings_requested: bool = False

        self.setWindowTitle("下载官方 W3C EpubCheck 引擎")
        self.setMinimumWidth(560)
        self._build_ui()
        self._check_current_dir_permission()
        self._start_fetch_releases()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        if self._auto_triggered:
            intro_text = (
                "<b>当前尚未下载官方 W3C EpubCheck 校验库。</b><br>"
                "您可以直接从官方仓库（<code>github.com/w3c/epubcheck</code>）拉取并自动部署到本地，"
                "安装完成后将立即继续执行严格规范检测。"
            )
        else:
            intro_text = (
                "从官方仓库（<code>github.com/w3c/epubcheck</code>）在线拉取或切换 EpubCheck 版本，"
                "将自动解压部署 <code>epubcheck.jar</code> 及配套 <code>lib/</code> 依赖。"
            )

        lbl_intro = QLabel(intro_text, self)
        lbl_intro.setWordWrap(True)
        layout.addWidget(lbl_intro)

        form = QFormLayout()
        form.setSpacing(8)

        ver_row = QHBoxLayout()
        self.combo_version = QComboBox(self)
        self.combo_version.setEnabled(False)
        self.btn_refresh = QPushButton("刷新列表", self)
        self.btn_refresh.clicked.connect(self._start_fetch_releases)
        ver_row.addWidget(self.combo_version, 1)
        ver_row.addWidget(self.btn_refresh)
        form.addRow("选择版本:", ver_row)

        dir_row = QHBoxLayout()
        self.edit_install_dir = QLineEdit(str(self._install_dir), self)
        self.edit_install_dir.setReadOnly(True)
        self.btn_change_dir = QPushButton("更改目录...", self)
        self.btn_change_dir.setToolTip("若当前程序位于 Program Files 等受限目录，可更改到任意有写权限的普通文件夹")
        self.btn_change_dir.clicked.connect(self._on_change_dir_clicked)
        dir_row.addWidget(self.edit_install_dir, 1)
        dir_row.addWidget(self.btn_change_dir)
        form.addRow("安装目录:", dir_row)

        layout.addLayout(form)

        self.lbl_perm_warn = QLabel("", self)
        self.lbl_perm_warn.setWordWrap(True)
        self.lbl_perm_warn.setStyleSheet("color: #C62828; font-weight: bold;")
        self.lbl_perm_warn.setVisible(False)
        layout.addWidget(self.lbl_perm_warn)

        self.lbl_status = QLabel("正在获取官方 Release 版本列表...", self)
        self.lbl_status.setWordWrap(True)
        layout.addWidget(self.lbl_status)

        self.progress_bar = QProgressBar(self)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(False)
        layout.addWidget(self.progress_bar)

        layout.addSpacing(4)

        btn_row = QHBoxLayout()
        self.btn_manual_settings = QPushButton("手动指定本地已有路径...", self)
        self.btn_manual_settings.setVisible(self._auto_triggered)
        self.btn_manual_settings.clicked.connect(self._on_manual_settings_clicked)
        btn_row.addWidget(self.btn_manual_settings)

        btn_row.addStretch(1)

        self.btn_download = QPushButton("下载并安装", self)
        self.btn_download.setDefault(True)
        self.btn_download.setEnabled(False)
        font = self.btn_download.font()
        font.setBold(True)
        self.btn_download.setFont(font)
        self.btn_download.clicked.connect(self._on_primary_btn_clicked)
        btn_row.addWidget(self.btn_download)

        self.btn_cancel = QPushButton("取消", self)
        self.btn_cancel.clicked.connect(self._on_cancel_clicked)
        btn_row.addWidget(self.btn_cancel)

        layout.addLayout(btn_row)

    def _check_current_dir_permission(self) -> bool:
        self._dir_writable = is_directory_writable(self._install_dir)
        if not self._dir_writable:
            self.lbl_perm_warn.setText(
                f"提示：当前目录「{self._install_dir}」受系统权限保护（如 Program Files）无法直接写入，"
                "请点击右侧「更改目录...」选择一个普通文件夹，或以管理员身份运行软件。"
            )
            self.lbl_perm_warn.setVisible(True)
        else:
            self.lbl_perm_warn.setVisible(False)
        return self._dir_writable

    def _on_change_dir_clicked(self) -> None:
        if self._downloading:
            return
        chosen = QFileDialog.getExistingDirectory(
            self,
            "选择 EpubCheck 安装目录（建议选择普通可写文件夹）",
            str(self._install_dir.parent if self._install_dir.parent.exists() else Path.home()),
        )
        if not chosen:
            return
        chosen_path = Path(chosen)
        if chosen_path.name.lower() != "epubcheck":
            chosen_path = chosen_path / "epubcheck"
        self._install_dir = chosen_path
        self.edit_install_dir.setText(str(self._install_dir))
        self._check_current_dir_permission()

    # --- Release list fetching ---

    def _detach_fetch_thread(self) -> None:
        if self._fetch_thread is not None:
            try:
                self._fetch_thread.releases_loaded.disconnect(self._on_releases_loaded)
            except (RuntimeError, TypeError):
                pass
            self._fetch_thread = None

    def _start_fetch_releases(self) -> None:
        if self._downloading:
            return
        if self._fetch_thread is not None and self._fetch_thread.isRunning():
            return

        self.combo_version.clear()
        self.combo_version.addItem("正在从 GitHub 官方仓库获取版本列表...")
        self.combo_version.setEnabled(False)
        self.btn_refresh.setEnabled(False)
        self.btn_download.setEnabled(False)
        self.lbl_status.setStyleSheet("")
        self.lbl_status.setText("正在连接 api.github.com 获取 w3c/epubcheck 发布版本...")

        thread = _FetchReleasesThread()
        _track_bg_thread(thread)
        thread.releases_loaded.connect(self._on_releases_loaded)
        self._fetch_thread = thread
        thread.start()

    def _on_releases_loaded(
        self,
        releases: list[EpubCheckRelease],
        from_live_api: bool,
        warn_msg: str,
    ) -> None:
        self._releases = releases
        self.combo_version.clear()
        for rel in releases:
            self.combo_version.addItem(rel.display_label(), rel.tag_name)

        if releases:
            self.combo_version.setCurrentIndex(0)
            self.combo_version.setEnabled(True)
            self.btn_download.setEnabled(True)

        self.btn_refresh.setEnabled(True)

        if from_live_api:
            self.lbl_status.setStyleSheet("color: #2E7D32;")
            self.lbl_status.setText(f"已获取 {len(releases)} 个官方版本，默认已选中最新正式版（Latest）。")
        else:
            self.lbl_status.setStyleSheet("color: #EF6C00;")
            self.lbl_status.setText(warn_msg or "已加载内置官方版本清单（默认最新正式版）。")

    # --- Download & instant non-blocking cancellation ---

    def _set_downloading_ui_state(self, active: bool) -> None:
        self._downloading = active
        self.combo_version.setEnabled((not active) and bool(self._releases))
        self.btn_refresh.setEnabled(not active)
        self.btn_change_dir.setEnabled(not active)
        self.btn_manual_settings.setEnabled(not active)

        if active:
            self.btn_download.setText("停止下载")
            self.btn_download.setEnabled(True)
            self.progress_bar.setVisible(True)
        else:
            self.btn_download.setText("下载并安装")
            self.btn_download.setEnabled(bool(self._releases))
            self.progress_bar.setVisible(False)

    def _abort_active_download_nonblocking(self) -> None:
        """Disconnect signals and trigger socket cancellation immediately without freezing UI."""
        thread = self._dl_thread
        self._dl_thread = None
        if thread is not None:
            for sig, slot in (
                (thread.progress_updated, self._on_dl_progress),
                (thread.install_succeeded, self._on_dl_succeeded),
                (thread.install_failed, self._on_dl_failed),
            ):
                try:
                    sig.disconnect(slot)
                except (RuntimeError, TypeError):
                    pass
            thread.request_cancel()
        self._set_downloading_ui_state(False)

    def _on_primary_btn_clicked(self) -> None:
        # When downloading, this button acts as an instant "停止下载" toggle
        if self._downloading:
            self._abort_active_download_nonblocking()
            self.lbl_status.setStyleSheet("color: #EF6C00;")
            self.lbl_status.setText("已停止下载。您可以重新选择版本、更改目录或重试。")
            return

        idx = self.combo_version.currentIndex()
        if idx < 0 or idx >= len(self._releases):
            return

        if not self._check_current_dir_permission():
            ans = QMessageBox.warning(
                self,
                "安装目录无写入权限",
                f"当前安装目录受系统保护无法写入：\n{self._install_dir}\n\n"
                "是否现在选择一个有写入权限的普通文件夹？（软件会自动记住新路径）",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if ans == QMessageBox.StandardButton.Yes:
                self._on_change_dir_clicked()
            if not self._dir_writable:
                return

        selected_rel = self._releases[idx]
        self._set_downloading_ui_state(True)
        self.progress_bar.setRange(0, 0)
        self.lbl_status.setStyleSheet("")
        self.lbl_status.setText(f"正在连接 GitHub 下载 {selected_rel.asset_name} ...")

        thread = _DownloadInstallThread(
            release=selected_rel,
            install_dir=self._install_dir,
        )
        _track_bg_thread(thread)
        thread.progress_updated.connect(self._on_dl_progress)
        thread.install_succeeded.connect(self._on_dl_succeeded)
        thread.install_failed.connect(self._on_dl_failed)
        self._dl_thread = thread
        thread.start()

    def _on_dl_progress(self, downloaded: int, total: int, phase_text: str) -> None:
        if not self._downloading:
            return
        if total > 0 and downloaded > 0:
            pct = min(100, int(downloaded * 100 / total))
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(pct)
            self.lbl_status.setText(
                f"{phase_text}  ({format_size(downloaded)} / {format_size(total)}, {pct}%)"
            )
        else:
            self.progress_bar.setRange(0, 0)
            if downloaded > 0:
                self.lbl_status.setText(f"{phase_text}  (已下载 {format_size(downloaded)})")
            else:
                self.lbl_status.setText(phase_text)

    def _on_dl_succeeded(self, jar_path: Path, tag_name: str) -> None:
        self._dl_thread = None
        self._downloading = False
        self.installed_jar_path = jar_path
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(100)
        self.lbl_status.setStyleSheet("color: #2E7D32; font-weight: bold;")
        self.lbl_status.setText(f"EpubCheck {tag_name} 下载并部署成功！")
        self.accept()

    def _on_dl_failed(self, err_msg: str, was_cancelled: bool) -> None:
        self._dl_thread = None
        self._set_downloading_ui_state(False)

        if was_cancelled:
            self.lbl_status.setStyleSheet("color: #EF6C00;")
            self.lbl_status.setText("已取消下载。")
        else:
            self.lbl_status.setStyleSheet("color: #C62828;")
            self.lbl_status.setText(f"下载或解压失败: {err_msg}")
            QMessageBox.warning(
                self,
                "下载失败",
                f"从 GitHub 拉取 EpubCheck 失败:\n{err_msg}\n\n"
                "您可以检查网络代理后重试、更改安装目录，或点击「手动指定本地已有路径」。",
            )

    def _on_manual_settings_clicked(self) -> None:
        self._abort_active_download_nonblocking()
        self._detach_fetch_thread()
        self.open_settings_requested = True
        self.reject()

    def _on_cancel_clicked(self) -> None:
        # Always cancel immediately and close the dialog with zero UI wait!
        self._abort_active_download_nonblocking()
        self._detach_fetch_thread()
        self.reject()

    def reject(self) -> None:
        self._abort_active_download_nonblocking()
        self._detach_fetch_thread()
        super().reject()

    def closeEvent(self, event: QCloseEvent) -> None:
        self._abort_active_download_nonblocking()
        self._detach_fetch_thread()
        event.accept()
