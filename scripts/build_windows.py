from __future__ import annotations

import os
import shutil
import stat
import struct
import subprocess
import sys
import time
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QGuiApplication,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)


def generate_app_ico(ico_path: Path) -> None:
    """Generate a crisp multi-resolution Windows .ico (book + checkmark) using QtGui."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    _app = QGuiApplication.instance() or QGuiApplication([])

    sizes = [16, 32, 48, 64, 256]
    png_blobs: list[tuple[int, bytes]] = []

    for sz in sizes:
        img = QImage(sz, sz, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(Qt.GlobalColor.transparent)

        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        pad = sz * 0.08
        rect = QRectF(pad, pad, sz - 2 * pad, sz - 2 * pad)
        radius = sz * 0.20

        # Rounded emerald-teal book tile background
        grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
        grad.setColorAt(0.0, QColor("#1E7E5A"))
        grad.setColorAt(1.0, QColor("#13523B"))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(grad)
        p.drawRoundedRect(rect, radius, radius)

        # Book spine accent on left
        spine_w = sz * 0.12
        spine_rect = QRectF(pad, pad, spine_w, sz - 2 * pad)
        p.setBrush(QColor(255, 255, 255, 42))
        p.drawRoundedRect(spine_rect, radius * 0.5, radius * 0.5)

        # Crisp white checkmark in center-right
        pen_w = max(1.6, sz * 0.105)
        pen = QPen(QColor("#FFFFFF"), pen_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)

        chk = QPainterPath()
        chk.moveTo(QPointF(sz * 0.31, sz * 0.53))
        chk.lineTo(QPointF(sz * 0.46, sz * 0.68))
        chk.lineTo(QPointF(sz * 0.73, sz * 0.35))
        p.drawPath(chk)
        p.end()

        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        img.save(buf, "PNG")
        png_blobs.append((sz, bytes(buf.data())))

    ico_path.parent.mkdir(parents=True, exist_ok=True)
    # Write standard Windows ICO container with PNG payloads
    header = struct.pack("<HHH", 0, 1, len(png_blobs))
    offset = 6 + 16 * len(png_blobs)
    entries = bytearray()
    payloads = bytearray()

    for sz, blob in png_blobs:
        w_byte = 0 if sz >= 256 else sz
        h_byte = 0 if sz >= 256 else sz
        entry = struct.pack(
            "<BBBBHHII",
            w_byte,
            h_byte,
            0,  # palette colors
            0,  # reserved
            1,  # color planes
            32,  # bits per pixel
            len(blob),
            offset,
        )
        entries.extend(entry)
        payloads.extend(blob)
        offset += len(blob)

    ico_path.write_bytes(header + bytes(entries) + bytes(payloads))


def _clean_directory_win_safe(target_dir: Path, trash_staging: Path) -> None:
    """
    Cleanly remove target_dir on Windows.
    Clears read-only flags, and if a running EpubProbe.exe holds a lock on specific DLL/EXE files,
    moves locked files aside to trash_staging (allowed by NTFS on open images) so fresh build succeeds cleanly.
    """
    # Best-effort clean any previous unlocked trash staging files first
    if trash_staging.exists():
        shutil.rmtree(trash_staging, ignore_errors=True)

    if not target_dir.exists():
        return

    def _on_rm_error(func, fpath, _exc_info):
        p = Path(fpath)
        try:
            os.chmod(fpath, stat.S_IWRITE)
            func(fpath)
            return
        except OSError:
            pass

        # If it is a locked file (e.g. currently loaded DLL/EXE), move it out of build/ on same volume
        if p.is_file():
            trash_staging.mkdir(parents=True, exist_ok=True)
            moved_target = trash_staging / f"{p.name}.{int(time.time() * 1000)}.old"
            try:
                os.replace(fpath, moved_target)
            except OSError:
                pass

    shutil.rmtree(target_dir, onexc=_on_rm_error)


def build() -> int:
    project_root = Path(__file__).resolve().parent.parent
    build_out_dir = project_root / "build"
    work_temp_dir = project_root / ".pyinstaller_work"
    locked_trash_dir = project_root / ".pyinstaller_old_locked"
    pyi_cache_dir = project_root.parent / "pyinstaller-cache"
    assets_dir = project_root / "assets"
    ico_file = assets_dir / "epubprobe.ico"

    print(f"[1/4] Generating multi-size application icon -> {ico_file}")
    generate_app_ico(ico_file)

    # Clean previous build artifacts safely even if previous exe is open
    _clean_directory_win_safe(build_out_dir, locked_trash_dir)
    if work_temp_dir.exists():
        shutil.rmtree(work_temp_dir, ignore_errors=True)
    build_out_dir.mkdir(parents=True, exist_ok=True)

    env = os.environ.copy()
    env["PYINSTALLER_CONFIG_DIR"] = str(pyi_cache_dir)

    excluded_modules = [
        "tkinter",
        "unittest",
        "pytest",
        "_pytest",
        "pygments",
        "PySide6.QtNetwork",
        "PySide6.QtQml",
        "PySide6.QtQuick",
        "PySide6.QtQuickWidgets",
        "PySide6.QtSql",
        "PySide6.QtOpenGL",
        "PySide6.QtOpenGLWidgets",
        "PySide6.QtDBus",
        "PySide6.QtTest",
        "PySide6.QtXml",
    ]

    pyinstaller_exe = Path(sys.executable).resolve().parent / "pyinstaller.exe"
    cmd = [
        str(pyinstaller_exe),
        "--noconfirm",
        "--clean",
        "--windowed",
        "--onedir",
        "--name",
        "EpubProbe",
        "--icon",
        str(ico_file),
        "--add-data",
        f"{ico_file};assets",
        "--distpath",
        str(build_out_dir),
        "--workpath",
        str(work_temp_dir),
        "--specpath",
        str(work_temp_dir),
    ]
    for mod in excluded_modules:
        cmd.extend(["--exclude-module", mod])

    cmd.append(str(project_root / "main.py"))

    print("[2/4] Running PyInstaller lightweight build...")
    proc = subprocess.run(cmd, cwd=str(project_root), env=env)
    if proc.returncode != 0:
        print("PyInstaller failed!", file=sys.stderr)
        return proc.returncode

    # Prepare optional external tools folder beside EpubProbe.exe
    app_bundle_dir = build_out_dir / "EpubProbe"
    ec_drop_dir = app_bundle_dir / "tools" / "epubcheck"
    ec_drop_dir.mkdir(parents=True, exist_ok=True)
    (ec_drop_dir / "README_EPUBCHECK.txt").write_text(
        "官方 W3C EpubCheck 引擎目录：\n"
        "1. 在 EpubProbe 中选择「严格规范检测 (W3C EpubCheck)」时，若此目录尚未安装，软件会自动从官方仓库拉取版本列表（默认 Latest）并下载解压至此目录。\n"
        "2. 您也可以随时在菜单「文件 -> 设置 -> 在线下载/切换版本...」中升级或切换历史版本，或手动将下载的 epubcheck.jar 及 lib/ 放入此目录。\n",
        encoding="utf-8",
    )

    print("[3/4] Cleaning temporary PyInstaller work files...")
    shutil.rmtree(work_temp_dir, ignore_errors=True)

    exe_path = app_bundle_dir / "EpubProbe.exe"
    print(f"[4/4] Build complete: {exe_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(build())
