from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Optional


class ScanStatus(str, Enum):
    OK = "OK"
    WARNING = "WARNING"
    DRM = "DRM"
    BROKEN = "BROKEN"

    @property
    def label(self) -> str:
        labels = {
            ScanStatus.OK: "正常",
            ScanStatus.WARNING: "警告",
            ScanStatus.DRM: "DRM 锁定",
            ScanStatus.BROKEN: "损坏",
        }
        return labels[self]

    @property
    def severity_order(self) -> int:
        orders = {
            ScanStatus.BROKEN: 0,
            ScanStatus.DRM: 1,
            ScanStatus.WARNING: 2,
            ScanStatus.OK: 3,
        }
        return orders[self]


class EngineMode(str, Enum):
    FAST = "fast"
    DEEP = "deep"
    EPUBCHECK = "epubcheck"

    @property
    def label(self) -> str:
        labels = {
            EngineMode.FAST: "快速检测（毫秒级结构校验）",
            EngineMode.DEEP: "深度检测（含 CRC 与资源校验）",
            EngineMode.EPUBCHECK: "严格规范检测（W3C EpubCheck）",
        }
        return labels[self]


class LayoutMode(str, Enum):
    SINGLE = "single"
    DUAL = "dual"

    @property
    def label(self) -> str:
        labels = {
            LayoutMode.SINGLE: "单窗口整合模式",
            LayoutMode.DUAL: "经典 dupeGuru 双窗口模式",
        }
        return labels[self]


class DirectoryState(str, Enum):
    NORMAL = "normal"
    EXCLUDED = "excluded"

    @property
    def label(self) -> str:
        return "正常扫描" if self == DirectoryState.NORMAL else "排除"


@dataclass
class DirectoryEntry:
    path: Path
    state: DirectoryState = DirectoryState.NORMAL


@dataclass
class CheckIssue:
    code: str
    severity: str  # FATAL, ERROR, WARNING, DRM, INFO
    message: str
    internal_path: str = ""
    line: Optional[int] = None
    column: Optional[int] = None

    def format_detail(self) -> str:
        loc_parts = []
        if self.internal_path:
            loc_parts.append(self.internal_path)
        if self.line is not None and self.line > 0:
            if self.column is not None and self.column > 0:
                loc_parts.append(f"({self.line}:{self.column})")
            else:
                loc_parts.append(f"(行 {self.line})")
        loc_str = f" {' '.join(loc_parts)} -" if loc_parts else ""
        return f"[{self.severity}] [{self.code}]{loc_str} {self.message}"


@dataclass
class EpubCheckResult:
    file_path: Path
    file_size: int
    status: ScanStatus
    summary: str
    primary_code: str = "OK"
    title: str = ""
    author: str = ""
    epub_version: str = ""
    engine_used: str = "内置快速"
    issues: list[CheckIssue] = field(default_factory=list)
    marked: bool = False
    elapsed_ms: float = 0.0

    @property
    def file_name(self) -> str:
        return self.file_path.name

    @property
    def parent_dir(self) -> str:
        return str(self.file_path.parent)

    def full_report_text(self) -> str:
        meta_bits = [f"文件: {self.file_path}"]
        if self.title:
            meta_bits.append(f"书名: {self.title}")
        if self.author:
            meta_bits.append(f"作者: {self.author}")
        if self.epub_version:
            meta_bits.append(f"EPUB版本: {self.epub_version}")
        meta_bits.append(f"状态: {self.status.label} ({self.engine_used}, {self.elapsed_ms:.1f}ms)")
        header = "  |  ".join(meta_bits)

        if not self.issues:
            return f"{header}\n摘要: {self.summary}"

        issue_lines = [issue.format_detail() for issue in self.issues[:100]]
        if len(self.issues) > 100:
            issue_lines.append(f"... 其余 {len(self.issues) - 100} 条诊断信息已省略")
        return f"{header}\n" + "\n".join(issue_lines)


@dataclass
class ScanOptions:
    engine_mode: EngineMode = EngineMode.FAST
    recursive: bool = True
    max_workers: int = 0  # 0 = auto
    java_path: str = ""
    epubcheck_jar_path: str = ""
    epubcheck_error_as_broken: bool = False
    epubcheck_timeout_sec: int = 60
