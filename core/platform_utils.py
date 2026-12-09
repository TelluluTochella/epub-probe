from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def to_os_path(path: Path) -> str:
    """Convert Path to OS string with Windows extended-length prefix when needed."""
    raw = os.path.normpath(str(path))
    if sys.platform == "win32" and len(raw) >= 248 and not raw.startswith("\\\\?\\"):
        if raw.startswith("\\\\"):
            return "\\\\?\\UNC\\" + raw.lstrip("\\")
        return "\\\\?\\" + raw
    return raw


def format_size(num_bytes: int) -> str:
    """Format byte size into compact human-readable string."""
    if num_bytes < 1024:
        return f"{num_bytes} B"
    kb = num_bytes / 1024.0
    if kb < 1024.0:
        return f"{kb:.1f} KB"
    mb = kb / 1024.0
    if mb < 1024.0:
        return f"{mb:.2f} MB"
    gb = mb / 1024.0
    return f"{gb:.2f} GB"


def reveal_in_file_manager(file_path: Path) -> bool:
    """Cross-platform reveal and highlight file in native file manager."""
    target = file_path.resolve()
    try:
        if sys.platform == "win32":
            if target.exists():
                subprocess.Popen(["explorer", f"/select,{os.path.normpath(str(target))}"])
            elif target.parent.exists():
                subprocess.Popen(["explorer", os.path.normpath(str(target.parent))])
            else:
                return False
            return True
        if sys.platform == "darwin":
            if target.exists():
                subprocess.Popen(["open", "-R", str(target)])
            elif target.parent.exists():
                subprocess.Popen(["open", str(target.parent)])
            else:
                return False
            return True
        # Linux / FreeDesktop
        folder = target.parent if target.parent.exists() else target
        if folder.exists():
            subprocess.Popen(["xdg-open", str(folder)])
            return True
        return False
    except OSError:
        return False
