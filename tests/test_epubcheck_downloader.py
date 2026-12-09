from __future__ import annotations

import io
import os
import urllib.error
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from core.epubcheck_downloader import (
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
