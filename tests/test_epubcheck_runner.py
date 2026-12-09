from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import patch

from core.epubcheck_runner import (
    check_epub_with_epubcheck,
    parse_epubcheck_json,
    probe_epubcheck_version,
    resolve_epubcheck_env,
)
from core.models import EngineMode, ScanOptions, ScanStatus
from tests.make_fixtures import create_drm_adept_epub, create_valid_epub


def test_parse_epubcheck_json_severity_mapping(tmp_path: Path) -> None:
    dummy_path = tmp_path / "sample.epub"

    # Case 1: Clean report -> OK
    clean_json = {
        "publication": {
            "title": "Clean Book",
            "creator": ["Alice", "Bob"],
            "ePubVersion": "3.2",
        },
        "messages": [],
    }
    res_clean = parse_epubcheck_json(clean_json, dummy_path, 1024)
    assert res_clean.status == ScanStatus.OK
    assert res_clean.title == "Clean Book"
    assert res_clean.author == "Alice, Bob"
    assert res_clean.epub_version == "3.2"

    # Case 2: ERROR + WARNING -> WARNING by default, BROKEN when error_as_broken=True
    err_json = {
        "publication": {},
        "messages": [
            {
                "ID": "CSS-008",
                "severity": "WARNING",
                "message": "Minor CSS warning",
                "locations": [{"path": "OEBPS/style.css", "line": 10, "column": 5}],
            },
            {
                "ID": "RSC-005",
                "severity": "ERROR",
                "message": "Element attribute not allowed here",
                "locations": [{"path": "OEBPS/ch1.xhtml", "line": 42, "column": 18}],
            },
        ],
    }
    res_warn = parse_epubcheck_json(err_json, dummy_path, 2048, error_as_broken=False)
    assert res_warn.status == ScanStatus.WARNING
    assert res_warn.primary_code == "RSC-005"
    assert "(42:18)" in res_warn.full_report_text()

    res_strict = parse_epubcheck_json(err_json, dummy_path, 2048, error_as_broken=True)
    assert res_strict.status == ScanStatus.BROKEN
    assert res_strict.primary_code == "RSC-005"

    # Case 3: FATAL -> always BROKEN
    fatal_json = {
        "messages": [
            {
                "ID": "PKG-008",
                "severity": "FATAL",
                "message": "Unable to read file",
                "locations": [{"path": "META-INF/container.xml", "line": -1, "column": -1}],
            }
        ]
    }
    res_fatal = parse_epubcheck_json(fatal_json, dummy_path, 512, error_as_broken=False)
    assert res_fatal.status == ScanStatus.BROKEN
    assert res_fatal.primary_code == "PKG-008"


def test_epubcheck_missing_graceful_degradation(tmp_path: Path) -> None:
    env = resolve_epubcheck_env(
        custom_java=str(tmp_path / "nonexistent_java"),
        custom_jar=str(tmp_path / "nonexistent_epubcheck.jar"),
        app_root=tmp_path,
    )
    assert not env.available
    assert "不存在" in env.error_msg

    ok, msg = probe_epubcheck_version(
        custom_java=str(tmp_path / "nonexistent_java"),
        custom_jar=str(tmp_path / "nonexistent_epubcheck.jar"),
        app_root=tmp_path,
    )
    assert not ok
    assert msg


def test_epubcheck_preflight_drm_and_mock_execution(tmp_path: Path) -> None:
    # 1. DRM book short-circuits before spawning JVM
    drm_book = create_drm_adept_epub(tmp_path / "locked.epub")
    opts = ScanOptions(engine_mode=EngineMode.EPUBCHECK)
    res_drm = check_epub_with_epubcheck(drm_book, opts, app_root=tmp_path)
    assert res_drm.status == ScanStatus.DRM

    # 2. Mock subprocess execution writing JSON output file
    valid_book = create_valid_epub(tmp_path / "valid.epub")
    fake_java = tmp_path / "java_stub.exe"
    fake_jar = tmp_path / "epubcheck.jar"
    fake_java.write_bytes(b"stub")
    fake_jar.write_bytes(b"stub")

    opts_mock = ScanOptions(
        engine_mode=EngineMode.EPUBCHECK,
        java_path=str(fake_java),
        epubcheck_jar_path=str(fake_jar),
    )

    def _fake_subprocess_run(cmd, **kwargs):
        json_idx = cmd.index("--json") + 1
        out_json_file = Path(cmd[json_idx])
        out_json_file.write_text(
            json.dumps(
                {
                    "publication": {"ePubVersion": "3.0"},
                    "messages": [
                        {
                            "ID": "OPF-014",
                            "severity": "WARNING",
                            "message": "The property scripted should be declared",
                            "locations": [{"path": "OEBPS/Text/ch01.xhtml", "line": 7, "column": 3}],
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    with patch("core.epubcheck_runner.subprocess.run", side_effect=_fake_subprocess_run):
        res_ec = check_epub_with_epubcheck(valid_book, opts_mock, app_root=tmp_path)
        assert res_ec.status == ScanStatus.WARNING
        assert res_ec.primary_code == "OPF-014"
        assert res_ec.engine_used == "EpubCheck"
        assert res_ec.title == "三体：测试样本集"
