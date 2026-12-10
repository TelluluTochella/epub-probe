from __future__ import annotations

import io
import os
import threading
import time
import urllib.error
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QDialog

from core.epubcheck_downloader import (
    DownloadCancelToken,
    EpubCheckRelease,
    download_and_install_epubcheck,
    extract_epubcheck_zip,
    fetch_official_releases,
    parse_releases_payload,
)
from ui.epubcheck_download_dialog import EpubCheckDownloadDialog


def test_parse_releases_marks_first_stable_as_latest() -> None:
    sample_api_payload = [
        {
            "tag_name": "v5.2.0-beta1",
            "prerelease": True,
            "draft": False,
            "published_at": "2026-11-01T10:00:00Z",
            "assets": [
                {
                    "name": "epubcheck-5.2.0-beta1.zip",
                    "browser_download_url": "https://example.com/epubcheck-5.2.0-beta1.zip",
                    "size": 25_000_000,
                }
            ],
        },
        {
            "tag_name": "v5.1.0",
            "prerelease": False,
            "draft": False,
            "published_at": "2026-08-15T10:00:00Z",
            "assets": [
                {
                    "name": "epubcheck-5.1.0-src.zip",
                    "browser_download_url": "https://example.com/src.zip",
                    "size": 1000,
                },
                {
                    "name": "epubcheck-5.1.0.zip",
                    "browser_download_url": "https://example.com/epubcheck-5.1.0.zip",
                    "size": 24_500_000,
                },
            ],
        },
        {
            "tag_name": "v4.2.6",
            "prerelease": False,
            "draft": False,
            "published_at": "2021-09-01T10:00:00Z",
            "assets": [
                {
                    "name": "epubcheck-4.2.6.zip",
                    "browser_download_url": "https://example.com/epubcheck-4.2.6.zip",
                    "size": 18_000_000,
                }
            ],
        },
    ]

    parsed = parse_releases_payload(sample_api_payload)
    assert len(parsed) == 3
    # First item must be Latest stable (v5.1.0), NOT the beta prerelease, and NOT the -src zip!
    assert parsed[0].tag_name == "v5.1.0"
    assert parsed[0].is_latest is True
    assert parsed[0].asset_name == "epubcheck-5.1.0.zip"
    assert "Latest" in parsed[0].display_label()


def test_fetch_releases_fallback_on_network_error() -> None:
    with patch(
        "core.epubcheck_downloader.urllib.request.urlopen",
        side_effect=urllib.error.URLError("rate limit or offline"),
    ):
        releases, is_live, warn = fetch_official_releases(timeout_sec=2)
        assert not is_live
        assert warn
        assert len(releases) >= 3
        assert releases[0].is_latest is True


def test_download_and_extract_preserves_jar_and_lib(tmp_path: Path) -> None:
    # Build an in-memory official-shaped epubcheck-5.1.0.zip archive
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("epubcheck-5.1.0/epubcheck.jar", b"FAKE_EPUBCHECK_MAIN_JAR")
        zf.writestr("epubcheck-5.1.0/lib/saxon.jar", b"FAKE_SAXON_DEP_JAR")
        zf.writestr("epubcheck-5.1.0/LICENSE.md", "BSD-3-Clause")
    zip_bytes = zip_buf.getvalue()

    rel = EpubCheckRelease(
        tag_name="v5.1.0",
        version="5.1.0",
        download_url="https://github.com/w3c/epubcheck/releases/download/v5.1.0/epubcheck-5.1.0.zip",
        asset_name="epubcheck-5.1.0.zip",
        size_bytes=len(zip_bytes),
        is_latest=True,
    )

    class _FakeHTTPResponse(io.BytesIO):
        def __init__(self, data: bytes) -> None:
            super().__init__(data)
            self.headers = {"Content-Length": str(len(data))}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()

    progress_events: list[tuple[int, int]] = []
    install_dir = tmp_path / "tools" / "epubcheck"

    with patch(
        "core.epubcheck_downloader.urllib.request.urlopen",
        return_value=_FakeHTTPResponse(zip_bytes),
    ):
        installed_jar = download_and_install_epubcheck(
            release=rel,
            install_dir=install_dir,
            on_progress=lambda dl, tot, _msg: progress_events.append((dl, tot)),
        )

    assert installed_jar == install_dir / "epubcheck.jar"
    assert installed_jar.read_bytes() == b"FAKE_EPUBCHECK_MAIN_JAR"
    assert (install_dir / "lib" / "saxon.jar").read_bytes() == b"FAKE_SAXON_DEP_JAR"
    assert (install_dir / "installed_version.json").is_file()
    assert len(progress_events) >= 2


def test_zip_slip_protection(tmp_path: Path) -> None:
    evil_zip = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil_zip, "w") as zf:
        zf.writestr("../../outside.jar", b"MALICIOUS")

    with pytest.raises(ValueError, match="不安全路径"):
        extract_epubcheck_zip(evil_zip, tmp_path / "tools" / "epubcheck")


def test_download_dialog_defaults_to_latest(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])

    mock_releases = [
        EpubCheckRelease(
            tag_name="v5.1.0",
            version="5.1.0",
            download_url="https://example.com/5.1.0.zip",
            asset_name="epubcheck-5.1.0.zip",
            is_latest=True,
        ),
        EpubCheckRelease(
            tag_name="v4.2.6",
            version="4.2.6",
            download_url="https://example.com/4.2.6.zip",
            asset_name="epubcheck-4.2.6.zip",
            is_latest=False,
        ),
    ]

    with patch(
        "ui.epubcheck_download_dialog.fetch_official_releases",
        return_value=(mock_releases, True, ""),
    ):
        dlg = EpubCheckDownloadDialog(install_dir=tmp_path / "tools" / "epubcheck")
        if dlg._fetch_thread is not None:
            dlg._fetch_thread.wait(2000)
        app.processEvents()

        assert dlg.combo_version.count() == 2
        assert dlg.combo_version.currentIndex() == 0
        assert dlg.combo_version.currentData() == "v5.1.0"
        assert "Latest" in dlg.combo_version.currentText()
        assert dlg.btn_download.isEnabled()
        dlg.close()


def test_permission_denied_fails_instantly_without_hanging(tmp_path: Path) -> None:
    """
    Regression test for Windows Program Files NTFS ACL bug:
    Even when os.access(dir, os.W_OK) returns True, PermissionError on file creation
    must fail immediately (<50ms) instead of spinning 2.1 billion times in tempfile.mkstemp.
    """
    rel = EpubCheckRelease(
        tag_name="v5.4.0",
        version="5.4.0",
        download_url="https://example.com/epubcheck-5.4.0.zip",
        asset_name="epubcheck-5.4.0.zip",
        size_bytes=31_600_000,
        is_latest=True,
    )

    t0 = time.perf_counter()
    with patch("builtins.open", side_effect=PermissionError("WinError 5: Access denied")):
        with pytest.raises(PermissionError, match="无写入权限"):
            download_and_install_epubcheck(rel, tmp_path / "Program Files" / "tools" / "epubcheck")
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.2


def test_cancel_token_aborts_blocking_stream_immediately(tmp_path: Path) -> None:
    rel = EpubCheckRelease(
        tag_name="v5.4.0",
        version="5.4.0",
        download_url="https://example.com/epubcheck-5.4.0.zip",
        asset_name="epubcheck-5.4.0.zip",
        size_bytes=10_000_000,
        is_latest=True,
    )

    class _BlockingStream:
        def __init__(self) -> None:
            self.headers = {"Content-Length": "10000000"}
            self._closed = threading.Event()

        def read(self, _amt: int = 65536) -> bytes:
            # Block until close() is called by DownloadCancelToken
            self._closed.wait(timeout=5.0)
            raise OSError("Socket closed by cancel token")

        def close(self) -> None:
            self._closed.set()

    token = DownloadCancelToken()
    stream = _BlockingStream()

    def _trigger_cancel_soon() -> None:
        time.sleep(0.05)
        token.cancel()

    threading.Thread(target=_trigger_cancel_soon, daemon=True).start()

    t0 = time.perf_counter()
    with patch("core.epubcheck_downloader.urllib.request.urlopen", return_value=stream):
        with pytest.raises(InterruptedError, match="取消"):
            download_and_install_epubcheck(
                release=rel,
                install_dir=tmp_path / "tools" / "epubcheck",
                cancel_token=token,
            )
    assert (time.perf_counter() - t0) < 0.8


def test_dialog_cancel_closes_instantly_during_download(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    mock_releases = [
        EpubCheckRelease(
            tag_name="v5.4.0",
            version="5.4.0",
            download_url="https://example.com/5.4.0.zip",
            asset_name="epubcheck-5.4.0.zip",
            size_bytes=31_600_000,
            is_latest=True,
        )
    ]

    never_finish = threading.Event()

    def _slow_download(*args, **kwargs):
        cancel_token: DownloadCancelToken | None = kwargs.get("cancel_token")
        if cancel_token:
            cancel_token.register_closer(never_finish.set)
        never_finish.wait(timeout=5.0)
        raise InterruptedError("cancelled")

    with (
        patch("ui.epubcheck_download_dialog.fetch_official_releases", return_value=(mock_releases, True, "")),
        patch("ui.epubcheck_download_dialog.download_and_install_epubcheck", side_effect=_slow_download),
    ):
        dlg = EpubCheckDownloadDialog(install_dir=tmp_path / "tools" / "epubcheck")
        if dlg._fetch_thread is not None:
            dlg._fetch_thread.wait(2000)
        app.processEvents()
        dlg.show()

        # Start download
        dlg._on_primary_btn_clicked()
        assert dlg._downloading is True
        assert dlg.btn_download.text() == "停止下载"

        # Click Cancel -> must close dialog instantaneously (<100ms) instead of waiting 2s and returning!
        t0 = time.perf_counter()
        dlg._on_cancel_clicked()
        elapsed = time.perf_counter() - t0

        assert elapsed < 0.15
        assert dlg.result() == QDialog.DialogCode.Rejected
        assert not dlg.isVisible()
