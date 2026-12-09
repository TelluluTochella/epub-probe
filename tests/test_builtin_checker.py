from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path

from core.checker import check_epub_builtin
from core.models import EngineMode, ScanOptions, ScanStatus
from core.scanner import scan_files
from tests.make_fixtures import build_all_fixtures, create_valid_epub


def test_builtin_four_levels_accuracy(tmp_path: Path) -> None:
    fx = build_all_fixtures(tmp_path)

    # 1. Standard valid EPUB + metadata extraction
    res_ok = check_epub_builtin(fx["valid"], deep=True)
    assert res_ok.status == ScanStatus.OK
    assert res_ok.title == "三体：测试样本集"
    assert res_ok.author == "刘慈欣"
    assert res_ok.epub_version == "3.0"

    # 2. URL-encoded href targeting UTF-8 Chinese filename inside ZIP
    res_enc = check_epub_builtin(fx["url_encoded"], deep=True)
    assert res_enc.status == ScanStatus.OK

    # 3. Font obfuscation must NOT be misclassified as DRM
    res_font = check_epub_builtin(fx["font_obfuscated"], deep=True)
    assert res_font.status == ScanStatus.OK

    # 4. Content DRM (Adobe ADEPT & Readium LCP) -> DRM
    res_adept = check_epub_builtin(fx["drm_adept"], deep=False)
    assert res_adept.status == ScanStatus.DRM
    assert "DRM" in res_adept.primary_code

    res_lcp = check_epub_builtin(fx["drm_lcp"], deep=False)
    assert res_lcp.status == ScanStatus.DRM

    # 5. Empty 0-byte & fake non-zip -> BROKEN
    res_empty = check_epub_builtin(fx["empty"], deep=False)
    assert res_empty.status == ScanStatus.BROKEN
    assert res_empty.primary_code == "ERR_EMPTY_FILE"

    res_fake = check_epub_builtin(fx["fake_zip"], deep=False)
    assert res_fake.status == ScanStatus.BROKEN
    assert res_fake.primary_code == "ERR_BAD_ZIP"

    # 6. Missing container / missing OPF / malformed OPF -> BROKEN
    assert check_epub_builtin(fx["no_container"]).primary_code == "ERR_NO_CONTAINER"
    assert check_epub_builtin(fx["missing_opf"]).primary_code == "ERR_NO_OPF"
    assert check_epub_builtin(fx["malformed_opf"]).primary_code == "ERR_OPF_XML"

    # 7. Missing spine chapter -> BROKEN
    res_no_ch = check_epub_builtin(fx["missing_chapter"], deep=False)
    assert res_no_ch.status == ScanStatus.BROKEN
    assert res_no_ch.primary_code == "ERR_MISSING_CHAPTER"

    # 8. Missing non-critical image asset -> OK in fast mode, WARNING in deep mode
    res_asset_fast = check_epub_builtin(fx["missing_asset"], deep=False)
    assert res_asset_fast.status == ScanStatus.OK

    res_asset_deep = check_epub_builtin(fx["missing_asset"], deep=True)
    assert res_asset_deep.status == ScanStatus.WARNING
    assert res_asset_deep.primary_code == "WARN_MISSING_ASSET"

    # 9. Corrupted compressed data block CRC -> BROKEN in deep mode
    res_crc_deep = check_epub_builtin(fx["crc_corrupt"], deep=True)
    assert res_crc_deep.status == ScanStatus.BROKEN
    assert res_crc_deep.primary_code == "ERR_CRC_CORRUPT"


def test_readonly_hash_and_mtime_invariance(tmp_path: Path) -> None:
    fx = build_all_fixtures(tmp_path)
    fixed_past_ns = 1_700_000_000_000_000_000

    before_snapshot: dict[Path, tuple[str, int]] = {}
    for p in fx.values():
        os.utime(p, ns=(fixed_past_ns, fixed_past_ns))
        digest = hashlib.sha256(p.read_bytes()).hexdigest()
        mtime_ns = p.stat().st_mtime_ns
        before_snapshot[p] = (digest, mtime_ns)

    # Scan all files in both Fast and Deep modes
    files = list(fx.values())
    scan_files(files, ScanOptions(engine_mode=EngineMode.FAST))
    scan_files(files, ScanOptions(engine_mode=EngineMode.DEEP))

    for p, (expected_hash, expected_mtime_ns) in before_snapshot.items():
        after_hash = hashlib.sha256(p.read_bytes()).hexdigest()
        after_mtime_ns = p.stat().st_mtime_ns
        assert after_hash == expected_hash, f"File content mutated for {p}"
        assert after_mtime_ns == expected_mtime_ns, f"File mtime mutated for {p}"


def test_fast_scan_throughput(tmp_path: Path) -> None:
    books = [create_valid_epub(tmp_path / f"book_{i:04d}.epub") for i in range(200)]
    t0 = time.perf_counter()
    results = scan_files(books, ScanOptions(engine_mode=EngineMode.FAST))
    elapsed = time.perf_counter() - t0
    assert len(results) == 200
    assert all(r.status == ScanStatus.OK for r in results)
    # 200 books should easily finish well under 1.5s (extrapolates to <3s for 1,000 books on SSD)
    assert elapsed < 2.0
