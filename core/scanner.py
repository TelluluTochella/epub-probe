from __future__ import annotations

import os
import threading
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from pathlib import Path
from typing import Callable, Optional

from core.checker import check_epub_builtin
from core.epubcheck_runner import check_epub_with_epubcheck
from core.models import (
    DirectoryEntry,
    DirectoryState,
    EngineMode,
    EpubCheckResult,
    ScanOptions,
)
from core.platform_utils import to_os_path


def _is_under_any(path: Path, excluded_roots: list[Path]) -> bool:
    for ex in excluded_roots:
        try:
            if path == ex or path.is_relative_to(ex):
                return True
        except ValueError:
            continue
    return False


def collect_epub_files(
    entries: list[DirectoryEntry],
    extra_files: Optional[list[Path]] = None,
    recursive: bool = True,
    cancel_event: Optional[threading.Event] = None,
) -> list[Path]:
    """
    Collect unique .epub files from NORMAL directories and direct dropped files,
    skipping any path inside EXCLUDED directories.
    """
    normal_dirs: list[Path] = []
    excluded_dirs: list[Path] = []

    for entry in entries:
        try:
            resolved = entry.path.resolve()
        except OSError:
            continue
        if entry.state == DirectoryState.EXCLUDED:
            excluded_dirs.append(resolved)
        elif resolved.is_file() and resolved.suffix.lower() == ".epub":
            if extra_files is None:
                extra_files = []
            extra_files = list(extra_files) + [resolved]
        elif resolved.is_dir():
            normal_dirs.append(resolved)

    collected: list[Path] = []
    seen_files: set[Path] = set()
    visited_dirs: set[Path] = set()

    if extra_files:
        for f in extra_files:
            if cancel_event and cancel_event.is_set():
                return collected
            try:
                rf = f.resolve()
            except OSError:
                continue
            if rf.is_file() and rf.suffix.lower() == ".epub":
                if not _is_under_any(rf, excluded_dirs) and rf not in seen_files:
                    seen_files.add(rf)
                    collected.append(rf)

    def _walk_dir(root_dir: Path) -> None:
        stack = [root_dir]
        while stack:
            if cancel_event and cancel_event.is_set():
                return
            current = stack.pop()
            if _is_under_any(current, excluded_dirs):
                continue
            try:
                real_curr = current.resolve()
            except OSError:
                continue
            if real_curr in visited_dirs:
                continue
            visited_dirs.add(real_curr)

            sub_dirs: list[Path] = []
            try:
                with os.scandir(to_os_path(current)) as it:
                    for dentry in it:
                        if cancel_event and cancel_event.is_set():
                            return
                        try:
                            if dentry.is_dir(follow_symlinks=False):
                                if recursive:
                                    p = current / dentry.name
                                    if not _is_under_any(p.resolve(), excluded_dirs):
                                        sub_dirs.append(p)
                            elif dentry.is_file(follow_symlinks=False):
                                if dentry.name.lower().endswith(".epub"):
                                    fp = (current / dentry.name).resolve()
                                    if not _is_under_any(fp, excluded_dirs) and fp not in seen_files:
                                        seen_files.add(fp)
                                        collected.append(fp)
                        except OSError:
                            continue
            except OSError:
                continue

            # Reverse sort so stack pops in alphabetical order
            sub_dirs.sort(key=lambda p: p.name.lower(), reverse=True)
            stack.extend(sub_dirs)

    for ndir in normal_dirs:
        if cancel_event and cancel_event.is_set():
            break
        _walk_dir(ndir)

    return collected


def compute_worker_count(options: ScanOptions) -> int:
    cpu = os.cpu_count() or 4
    if options.max_workers > 0:
        if options.engine_mode == EngineMode.EPUBCHECK:
            return max(1, min(options.max_workers, 16))
        return max(1, min(options.max_workers, 32))

    if options.engine_mode == EngineMode.EPUBCHECK:
        return max(1, min(4, cpu))
    return max(2, min(16, cpu * 2))


def check_single_file(
    file_path: Path,
    options: ScanOptions,
    app_root: Optional[Path] = None,
) -> EpubCheckResult:
    if options.engine_mode == EngineMode.FAST:
        return check_epub_builtin(file_path, deep=False)
    if options.engine_mode == EngineMode.DEEP:
        return check_epub_builtin(file_path, deep=True)
    return check_epub_with_epubcheck(file_path, options, app_root=app_root)


def scan_files(
    files: list[Path],
    options: ScanOptions,
    cancel_event: Optional[threading.Event] = None,
    on_batch: Optional[Callable[[list[EpubCheckResult], int, int], None]] = None,
    batch_size: int = 50,
    batch_interval_sec: float = 0.1,
    app_root: Optional[Path] = None,
) -> list[EpubCheckResult]:
    """
    Concurrently check a list of EPUB files with bounded in-flight queue,
    fast cancellation (<500ms), and throttled batch progress callbacks.
    """
    total = len(files)
    if total == 0:
        return []

    workers = compute_worker_count(options)
    max_in_flight = workers * 3
    all_results: list[EpubCheckResult] = []
    pending_batch: list[EpubCheckResult] = []
    completed = 0
    last_emit = time.perf_counter()

    file_iter = iter(files)
    in_flight: set[Future[EpubCheckResult]] = set()

    def _flush_batch(force: bool = False) -> None:
        nonlocal pending_batch, last_emit
        if not pending_batch:
            return
        now = time.perf_counter()
        if force or len(pending_batch) >= batch_size or (now - last_emit) >= batch_interval_sec:
            to_send = pending_batch
            pending_batch = []
            last_emit = now
            if on_batch is not None:
                on_batch(to_send, completed, total)

    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="epubprobe") as pool:
        # Fill initial window
        while len(in_flight) < max_in_flight:
            if cancel_event and cancel_event.is_set():
                break
            try:
                fp = next(file_iter)
            except StopIteration:
                break
            in_flight.add(pool.submit(check_single_file, fp, options, app_root))

        while in_flight:
            if cancel_event and cancel_event.is_set():
                for fut in in_flight:
                    fut.cancel()
                break

            done_set, in_flight = wait(in_flight, timeout=0.08, return_when=FIRST_COMPLETED)
            for fut in done_set:
                if cancel_event and cancel_event.is_set():
                    break
                res = fut.result()
                all_results.append(res)
                pending_batch.append(res)
                completed += 1

                # Refill sliding window
                if not (cancel_event and cancel_event.is_set()):
                    try:
                        next_fp = next(file_iter)
                        in_flight.add(pool.submit(check_single_file, next_fp, options, app_root))
                    except StopIteration:
                        pass

            _flush_batch(force=False)

        _flush_batch(force=True)

    return all_results
