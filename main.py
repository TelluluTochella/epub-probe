from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from ui.app_controller import AppController


def get_application_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def main() -> int:
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv)
    app.setApplicationName("EpubProbe")
    app.setOrganizationName("EpubProbe")
    app.setQuitOnLastWindowClosed(True)

    app_root = get_application_root()
    icon_candidates = [
        app_root / "assets" / "epubprobe.ico",
        Path(__file__).resolve().parent / "assets" / "epubprobe.ico",
    ]
    for icon_path in icon_candidates:
        if icon_path.is_file():
            from PySide6.QtGui import QIcon

            app.setWindowIcon(QIcon(str(icon_path)))
            break

    cli_args = sys.argv[1:]
    self_test = "--self-test" in cli_args
    cli_paths = [Path(arg) for arg in cli_args if not arg.startswith("--") and Path(arg).exists()]

    # Keep strong reference to controller for application lifetime
    controller = AppController(app_root=app_root, initial_paths=cli_paths)

    if self_test:
        from PySide6.QtCore import QTimer
        from core.models import LayoutMode

        orig_mode = controller.config.layout_mode
        alt_mode = LayoutMode.DUAL if orig_mode == LayoutMode.SINGLE else LayoutMode.SINGLE

        def _verify_and_quit() -> None:
            import ssl
            import urllib.request
            import core.epubcheck_downloader as _dl

            assert ssl.OPENSSL_VERSION
            assert hasattr(urllib.request, "urlopen")
            assert len(_dl.FALLBACK_RELEASES) > 0
            controller.switch_layout_mode(alt_mode)
            app.processEvents()
            controller.switch_layout_mode(orig_mode)
            app.processEvents()
            app.quit()

        QTimer.singleShot(150, _verify_and_quit)

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
