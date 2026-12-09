from __future__ import annotations

import csv
import json
import os
import shutil
from pathlib import Path
from typing import Optional

from send2trash import send2trash

from core.models import EpubCheckResult
from core.platform_utils import to_os_path


def _unique_destination(dest: Path) -> Path:
    """Return a non-colliding destination path by appending ' (1)', ' (2)', etc."""
    if not dest.exists():
        return dest
    stem = dest.stem
    suffix = dest.suffix
    parent = dest.parent
    counter = 1
    while True:
        candidate = parent / f"{stem} ({counter}){suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


def _compute_relative_subpath(
    file_path: Path,
    source_roots: list[Path],
    common_base: Optional[Path],
) -> Path:
    resolved_file = file_path.resolve()
    # Try matching against configured scan directories (keep root folder name if multiple roots)
    best_root: Optional[Path] = None
    for root in source_roots:
        try:
            r_res = root.resolve()
            if resolved_file.is_relative_to(r_res):
                if best_root is None or len(str(r_res)) > len(str(best_root)):
                    best_root = r_res
        except (OSError, ValueError):
            continue

    if best_root is not None:
        rel = resolved_file.relative_to(best_root)
        if len(source_roots) > 1 and best_root.name:
            return Path(best_root.name) / rel
        return rel

    if common_base is not None:
        try:
            return resolved_file.relative_to(common_base)
        except ValueError:
            pass

    # Fallback across different drives on Windows: Drive_C/folder/book.epub
    drive = resolved_file.drive.rstrip(":\\/")
    parts = resolved_file.parts[1:] if resolved_file.anchor else resolved_file.parts
    if drive:
        return Path(f"Drive_{drive}", *parts)
    return Path(*parts) if parts else Path(resolved_file.name)


def move_files_to_trash(files: list[Path]) -> tuple[list[Path], list[tuple[Path, str]]]:
    """Safely send files to OS Recycle Bin / Trash."""
    succeeded: list[Path] = []
    failed: list[tuple[Path, str]] = []

    for fp in files:
        try:
            if not fp.exists():
                failed.append((fp, "文件已不存在"))
                continue
            send2trash(str(fp))
            succeeded.append(fp)
        except Exception as exc:
            failed.append((fp, str(exc)))

    return succeeded, failed


def quarantine_files(
    files: list[Path],
    target_dir: Path,
    preserve_tree: bool = True,
    source_roots: Optional[list[Path]] = None,
) -> tuple[list[tuple[Path, Path]], list[tuple[Path, str]]]:
    """
    Move files to quarantine target_dir.
    Optionally preserves relative directory hierarchy and auto-renames collisions.
    """
    succeeded: list[tuple[Path, Path]] = []
    failed: list[tuple[Path, str]] = []
    if not files:
        return succeeded, failed

    roots = [r.resolve() for r in (source_roots or []) if r.exists()]
    common_base: Optional[Path] = None
    if preserve_tree and not roots:
        try:
            resolved_parents = [str(f.resolve().parent) for f in files]
            common_str = os.path.commonpath(resolved_parents)
            if common_str:
                common_base = Path(common_str)
        except ValueError:
            # Files across different drives on Windows
            common_base = None

    target_root = target_dir.resolve()
    target_root.mkdir(parents=True, exist_ok=True)

    for fp in files:
        try:
            src_resolved = fp.resolve()
            if not src_resolved.exists():
                failed.append((fp, "源文件已不存在"))
                continue

            if preserve_tree:
                rel_sub = _compute_relative_subpath(src_resolved, roots, common_base)
                raw_dest = target_root / rel_sub
            else:
                raw_dest = target_root / src_resolved.name

            if src_resolved == raw_dest:
                failed.append((fp, "目标路径与源文件路径相同"))
                continue

            raw_dest.parent.mkdir(parents=True, exist_ok=True)
            final_dest = _unique_destination(raw_dest)

            shutil.move(to_os_path(src_resolved), to_os_path(final_dest))
            succeeded.append((fp, final_dest))
        except Exception as exc:
            failed.append((fp, str(exc)))

    return succeeded, failed


def export_results_csv(results: list[EpubCheckResult], out_path: Path) -> None:
    """Export results to UTF-8 with BOM CSV so Excel opens Chinese seamlessly."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(to_os_path(out_path), mode="w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "状态",
                "文件名",
                "书名",
                "作者",
                "EPUB版本",
                "大小(字节)",
                "主错误码",
                "原因摘要",
                "检测引擎",
                "耗时(ms)",
                "所在目录",
                "完整路径",
                "详细诊断信息",
            ]
        )
        for r in results:
            details = " | ".join(issue.format_detail() for issue in r.issues[:50])
            writer.writerow(
                [
                    r.status.label,
                    r.file_name,
                    r.title,
                    r.author,
                    r.epub_version,
                    r.file_size,
                    r.primary_code,
                    r.summary,
                    r.engine_used,
                    f"{r.elapsed_ms:.1f}",
                    r.parent_dir,
                    str(r.file_path),
                    details,
                ]
            )


def export_results_json(results: list[EpubCheckResult], out_path: Path) -> None:
    """Export structured results to UTF-8 JSON."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    payload = [
        {
            "status": r.status.value,
            "status_label": r.status.label,
            "file_name": r.file_name,
            "file_path": str(r.file_path),
            "file_size": r.file_size,
            "title": r.title,
            "author": r.author,
            "epub_version": r.epub_version,
            "primary_code": r.primary_code,
            "summary": r.summary,
            "engine_used": r.engine_used,
            "elapsed_ms": round(r.elapsed_ms, 2),
            "marked": r.marked,
            "issues": [
                {
                    "code": i.code,
                    "severity": i.severity,
                    "message": i.message,
                    "internal_path": i.internal_path,
                    "line": i.line,
                    "column": i.column,
                }
                for i in r.issues
            ],
        }
        for r in results
    ]
    with open(to_os_path(out_path), mode="w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
