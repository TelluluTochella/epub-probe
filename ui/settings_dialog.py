from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QRadioButton,
    QSpinBox,
    QVBoxLayout,
)

from core.epubcheck_runner import probe_epubcheck_version
from core.models import EngineMode, LayoutMode


@dataclass
class AppConfig:
    layout_mode: LayoutMode = LayoutMode.SINGLE
    default_engine: EngineMode = EngineMode.FAST
    recursive: bool = True
    max_workers: int = 0  # 0 = auto
    java_path: str = ""
    epubcheck_jar_path: str = ""
    epubcheck_error_as_broken: bool = False
    last_quarantine_dir: str = ""


def get_qsettings() -> QSettings:
    return QSettings("EpubProbe", "EpubProbe")


def load_app_config(settings: QSettings | None = None) -> AppConfig:
    s = settings or get_qsettings()
    raw_layout = str(s.value("ui/layout_mode", LayoutMode.SINGLE.value))
    try:
        layout = LayoutMode(raw_layout)
    except ValueError:
        layout = LayoutMode.SINGLE

    raw_engine = str(s.value("scan/default_engine", EngineMode.FAST.value))
    try:
        engine = EngineMode(raw_engine)
    except ValueError:
        engine = EngineMode.FAST

    recursive = str(s.value("scan/recursive", "true")).lower() in ("true", "1", "yes")
    try:
        workers = int(s.value("scan/max_workers", 0))
    except (TypeError, ValueError):
        workers = 0

    err_broken = str(s.value("epubcheck/error_as_broken", "false")).lower() in ("true", "1", "yes")

    return AppConfig(
        layout_mode=layout,
        default_engine=engine,
        recursive=recursive,
        max_workers=max(0, min(workers, 32)),
        java_path=str(s.value("epubcheck/java_path", "") or ""),
        epubcheck_jar_path=str(s.value("epubcheck/jar_path", "") or ""),
        epubcheck_error_as_broken=err_broken,
        last_quarantine_dir=str(s.value("actions/last_quarantine_dir", "") or ""),
    )


def save_app_config(cfg: AppConfig, settings: QSettings | None = None) -> None:
    s = settings or get_qsettings()
    s.setValue("ui/layout_mode", cfg.layout_mode.value)
    s.setValue("scan/default_engine", cfg.default_engine.value)
    s.setValue("scan/recursive", cfg.recursive)
    s.setValue("scan/max_workers", cfg.max_workers)
    s.setValue("epubcheck/java_path", cfg.java_path)
    s.setValue("epubcheck/jar_path", cfg.epubcheck_jar_path)
    s.setValue("epubcheck/error_as_broken", cfg.epubcheck_error_as_broken)
    s.setValue("actions/last_quarantine_dir", cfg.last_quarantine_dir)
    s.sync()


class SettingsDialog(QDialog):
    def __init__(self, config: AppConfig, app_root: Path | None = None, parent=None) -> None:
        super().__init__(parent)
        self._config = config
        self._app_root = app_root
        self.setWindowTitle("设置 (Settings) - EpubProbe")
        self.setMinimumWidth(540)
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        # Group 1: UI Layout & Concurrency
        grp_ui = QGroupBox("界面形态与性能", self)
        form_ui = QFormLayout(grp_ui)

        layout_box = QVBoxLayout()
        self.radio_single = QRadioButton("单窗口整合模式（目录配置与结果表格上下同屏，紧凑高效）", self)
        self.radio_dual = QRadioButton("经典 dupeGuru 双窗口模式（独立「目录选择窗」+ 独立「结果列表窗」）", self)
        if self._config.layout_mode == LayoutMode.DUAL:
            self.radio_dual.setChecked(True)
        else:
            self.radio_single.setChecked(True)
        layout_box.addWidget(self.radio_single)
        layout_box.addWidget(self.radio_dual)
        form_ui.addRow("窗口布局模式:", layout_box)

        self.spin_workers = QSpinBox(self)
        self.spin_workers.setRange(0, 32)
        self.spin_workers.setSpecialValueText("自动（按 CPU 核心与引擎智能分配）")
        self.spin_workers.setValue(self._config.max_workers)
        form_ui.addRow("并发扫描线程数:", self.spin_workers)

        layout.addWidget(grp_ui)

        # Group 2: External W3C EpubCheck Engine
        grp_ec = QGroupBox("官方 W3C EpubCheck 外部引擎配置", self)
        form_ec = QFormLayout(grp_ec)

        java_row = QHBoxLayout()
        self.edit_java = QLineEdit(self._config.java_path, self)
        self.edit_java.setPlaceholderText("留空则自动查找系统 PATH 或 JAVA_HOME 中的 java")
        btn_java = QPushButton("浏览...", self)
        btn_java.clicked.connect(self._browse_java)
        java_row.addWidget(self.edit_java, 1)
        java_row.addWidget(btn_java)
        form_ec.addRow("Java 路径:", java_row)

        jar_row = QHBoxLayout()
        self.edit_jar = QLineEdit(self._config.epubcheck_jar_path, self)
        self.edit_jar.setPlaceholderText("留空则自动查找 ./tools/epubcheck/epubcheck.jar 或全局 epubcheck")
        btn_jar = QPushButton("浏览...", self)
        btn_jar.clicked.connect(self._browse_jar)
        btn_dl_jar = QPushButton("在线下载/切换版本...", self)
        btn_dl_jar.clicked.connect(self._open_online_downloader)
        jar_row.addWidget(self.edit_jar, 1)
        jar_row.addWidget(btn_jar)
        jar_row.addWidget(btn_dl_jar)
        form_ec.addRow("epubcheck.jar:", jar_row)

        self.chk_err_broken = QCheckBox(
            "严格判定：将 EpubCheck 报告的 ERROR 级别也归类为「损坏 (BROKEN)」",
            self,
        )
        self.chk_err_broken.setToolTip("默认关闭（仅 FATAL 归为损坏，ERROR/WARNING 归为警告，以便区分打不开与排版语法瑕疵）")
        self.chk_err_broken.setChecked(self._config.epubcheck_error_as_broken)
        form_ec.addRow("", self.chk_err_broken)

        probe_row = QHBoxLayout()
        self.btn_probe = QPushButton("测试环境可用性", self)
        self.btn_probe.clicked.connect(self._on_probe_clicked)
        self.lbl_probe_result = QLabel("点击左侧按钮验证 Java 与 EpubCheck 版本", self)
        self.lbl_probe_result.setWordWrap(True)
        probe_row.addWidget(self.btn_probe)
        probe_row.addWidget(self.lbl_probe_result, 1)
        form_ec.addRow("环境状态:", probe_row)

        layout.addWidget(grp_ec)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _browse_java(self) -> None:
        filt = "Java 可执行文件 (java.exe);;所有文件 (*.*)" if sys.platform == "win32" else "所有文件 (*)"
        path, _ = QFileDialog.getOpenFileName(self, "选择 java 可执行文件", self.edit_java.text(), filt)
        if path:
            self.edit_java.setText(path)

    def _browse_jar(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择 epubcheck.jar",
            self.edit_jar.text(),
            "JAR 包 (epubcheck*.jar *.jar);;所有文件 (*.*)",
        )
        if path:
            self.edit_jar.setText(path)

    def _open_online_downloader(self) -> None:
        from ui.epubcheck_download_dialog import EpubCheckDownloadDialog

        base_root = self._app_root or Path.cwd()
        default_dir = base_root / "tools" / "epubcheck"
        current_custom = self.edit_jar.text().strip()
        init_dir = Path(current_custom).parent if current_custom else default_dir

        dlg = EpubCheckDownloadDialog(
            install_dir=init_dir,
            auto_triggered=False,
            parent=self,
        )
        if dlg.exec() == EpubCheckDownloadDialog.DialogCode.Accepted and dlg.installed_jar_path:
            default_jar = (default_dir / "epubcheck.jar").resolve()
            installed_resolved = dlg.installed_jar_path.resolve()
            if installed_resolved == default_jar:
                self.edit_jar.setText("")
            else:
                self.edit_jar.setText(str(installed_resolved))
            self._on_probe_clicked()

    def _on_probe_clicked(self) -> None:
        self.lbl_probe_result.setText("正在检测...")
        self.lbl_probe_result.repaint()
        ok, msg = probe_epubcheck_version(
            custom_java=self.edit_java.text().strip(),
            custom_jar=self.edit_jar.text().strip(),
            app_root=self._app_root,
        )
        color = "#2E7D32" if ok else "#C62828"
        self.lbl_probe_result.setStyleSheet(f"color: {color}; font-weight: bold;")
        self.lbl_probe_result.setText(msg)

    def updated_config(self) -> AppConfig:
        return AppConfig(
            layout_mode=LayoutMode.DUAL if self.radio_dual.isChecked() else LayoutMode.SINGLE,
            default_engine=self._config.default_engine,
            recursive=self._config.recursive,
            max_workers=self.spin_workers.value(),
            java_path=self.edit_java.text().strip(),
            epubcheck_jar_path=self.edit_jar.text().strip(),
            epubcheck_error_as_broken=self.chk_err_broken.isChecked(),
            last_quarantine_dir=self._config.last_quarantine_dir,
        )


class QuarantineDialog(QDialog):
    def __init__(self, file_count: int, initial_dir: str = "", parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("批量移动到隔离文件夹 (Quarantine)")
        self.setMinimumWidth(480)
        self._file_count = file_count
        self._initial_dir = initial_dir
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        info = QLabel(
            f"即将把已标记的 <b>{self._file_count:,}</b> 个 EPUB 文件移动到指定隔离目录。\n"
            "若目标位置存在同名文件，将自动追加序号，绝不覆盖已有文件。",
            self,
        )
        info.setWordWrap(True)
        layout.addWidget(info)

        dir_row = QHBoxLayout()
        self.edit_dir = QLineEdit(self._initial_dir, self)
        self.edit_dir.setPlaceholderText("请选择用于存放隔离文件的目标文件夹...")
        btn_browse = QPushButton("选择文件夹...", self)
        btn_browse.clicked.connect(self._browse_dir)
        dir_row.addWidget(self.edit_dir, 1)
        dir_row.addWidget(btn_browse)
        layout.addLayout(dir_row)

        self.chk_preserve_tree = QCheckBox("保留原相对目录层级结构（推荐，便于日后核对或还原）", self)
        self.chk_preserve_tree.setChecked(True)
        layout.addWidget(self.chk_preserve_tree)

        self.lbl_warn = QLabel("", self)
        self.lbl_warn.setStyleSheet("color: #C62828;")
        layout.addWidget(self.lbl_warn)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("确认移动")
        buttons.accepted.connect(self._validate_and_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _browse_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择隔离文件夹", self.edit_dir.text())
        if folder:
            self.edit_dir.setText(folder)

    def _validate_and_accept(self) -> None:
        raw = self.edit_dir.text().strip()
        if not raw:
            self.lbl_warn.setText("请先选择目标隔离文件夹。")
            return
        self.accept()

    def target_directory(self) -> Path:
        return Path(self.edit_dir.text().strip())

    def preserve_tree(self) -> bool:
        return self.chk_preserve_tree.isChecked()
