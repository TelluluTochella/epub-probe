from __future__ import annotations

import threading
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QObject, Qt, QThread, Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
)

from core.epubcheck_downloader import (
    EpubCheckRelease,
    download_and_install_epubcheck,
    fetch_official_releases,
)
from core.platform_utils import format_size


class _FetchReleasesThread(QThread):
    releases_loaded = Signal(list, bool, str)  # list[EpubCheckRelease], from_live_api, warning_msg

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)

    def run(self) -> None:
        releases, is_live, warn = fetch_official_releases(timeout_sec=15)
        self.releases_loaded.emit(releases, is_live, warn)


class _DownloadInstallThread(QThread):
    progress_updated = Signal(int, int, str)  # downloaded_bytes, total_bytes, phase_text
    install_succeeded = Signal(object, str)  # Path(installed_jar), tag_name
    install_failed = Signal(str, bool)  # error_msg, was_cancelled

    def __init__(
        self,
        release: EpubCheckRelease,
        install_dir: Path,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self._release = release
        self._install_dir = install_dir
        self._cancel_event = threading.Event()

    def request_cancel(self) -> None:
        self._cancel_event.set()

    def run(self) -> None:
        try:
            jar_path = download_and_install_epubcheck(
                release=self._release,
                install_dir=self._install_dir,
                on_progress=lambda dl, tot, msg: self.progress_updated.emit(dl, tot, msg),
                cancel_event=self._cancel_event,
            )
            self.install_succeeded.emit(jar_path, self._release.tag_name)
        except InterruptedError as exc:
            self.install_failed.emit(str(exc), True)
        except Exception as exc:
            self.install_failed.emit(str(exc), False)


class EpubCheckDownloadDialog(QDialog):
    """
    Dialog to fetch official W3C EpubCheck releases from GitHub, select a version (defaulting to Latest),
    and download + extract it automatically into `./tools/epubcheck/`.
    """

    def __init__(
        self,
        install_dir: Path,
        auto_triggered: bool = True,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._install_dir = install_dir
        self._auto_triggered = auto_triggered
        self._releases: list[EpubCheckRelease] = []
        self._fetch_thread: Optional[_FetchReleasesThread] = None
        self._dl_thread: Optional[_DownloadInstallThread] = None

        self.installed_jar_path: Optional[Path] = None
        self.open_settings_requested: bool = False

        self.setWindowTitle("下载官方 W3C EpubCheck 引擎")
        self.setMinimumWidth(540)
        self._build_ui()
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

        lbl_target = QLabel(str(self._install_dir), self)
        lbl_target.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lbl_target.setStyleSheet("color: #555555;")
        form.addRow("安装目录:", lbl_target)

        layout.addLayout(form)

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
        self.btn_download.clicked.connect(self._on_download_clicked)
        btn_row.addWidget(self.btn_download)

        self.btn_cancel = QPushButton("取消", self)
        self.btn_cancel.clicked.connect(self._on_cancel_clicked)
        btn_row.addWidget(self.btn_cancel)

        layout.addLayout(btn_row)

    def _is_downloading(self) -> bool:
        return self._dl_thread is not None and self._dl_thread.isRunning()

    def _start_fetch_releases(self) -> None:
        if self._is_downloading():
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

        self._fetch_thread = _FetchReleasesThread(self)
        self._fetch_thread.releases_loaded.connect(self._on_releases_loaded)
        self._fetch_thread.start()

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

        # Default selection: index 0 is guaranteed to be Latest stable release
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

    def _on_download_clicked(self) -> None:
        if self._is_downloading():
            return
        idx = self.combo_version.currentIndex()
        if idx < 0 or idx >= len(self._releases):
            return
        selected_rel = self._releases[idx]

        self.combo_version.setEnabled(False)
        self.btn_refresh.setEnabled(False)
        self.btn_download.setEnabled(False)
        self.btn_manual_settings.setEnabled(False)
        self.progress_bar.setVisible(True)
        self.progress_bar.setRange(0, 0)
        self.lbl_status.setStyleSheet("")
        self.lbl_status.setText(f"准备下载 {selected_rel.asset_name} ...")

        self._dl_thread = _DownloadInstallThread(
            release=selected_rel,
            install_dir=self._install_dir,
            parent=self,
        )
        self._dl_thread.progress_updated.connect(self._on_dl_progress)
        self._dl_thread.install_succeeded.connect(self._on_dl_succeeded)
        self._dl_thread.install_failed.connect(self._on_dl_failed)
        self._dl_thread.start()

    def _on_dl_progress(self, downloaded: int, total: int, phase_text: str) -> None:
        if total > 0:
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
        self.installed_jar_path = jar_path
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(100)
        self.lbl_status.setStyleSheet("color: #2E7D32; font-weight: bold;")
        self.lbl_status.setText(f"EpubCheck {tag_name} 下载并部署成功！")
        self.accept()

    def _on_dl_failed(self, err_msg: str, was_cancelled: bool) -> None:
        self.progress_bar.setVisible(False)
        self.combo_version.setEnabled(bool(self._releases))
        self.btn_refresh.setEnabled(True)
        self.btn_download.setEnabled(bool(self._releases))
        self.btn_manual_settings.setEnabled(True)

        if was_cancelled:
            self.lbl_status.setStyleSheet("color: #EF6C00;")
            self.lbl_status.setText("已取消下载。")
        else:
            self.lbl_status.setStyleSheet("color: #C62828;")
            self.lbl_status.setText(f"下载或解压失败: {err_msg}")
            QMessageBox.warning(
                self,
                "下载失败",
                f"从 GitHub 拉取 EpubCheck 失败:\n{err_msg}\n\n您可以重试、检查网络代理，或点击「手动指定本地已有路径」。",
            )

    def _on_manual_settings_clicked(self) -> None:
        if self._is_downloading():
            return
        self.open_settings_requested = True
        self.reject()

    def _on_cancel_clicked(self) -> None:
        if self._is_downloading() and self._dl_thread is not None:
            self._dl_thread.request_cancel()
            self.lbl_status.setText("正在取消下载...")
            self._dl_thread.wait(2000)
            return
        self.reject()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._is_downloading() and self._dl_thread is not None:
            self._dl_thread.request_cancel()
            self._dl_thread.wait(2000)
        if self._fetch_thread is not None and self._fetch_thread.isRunning():
            self._fetch_thread.wait(1000)
        event.accept()
