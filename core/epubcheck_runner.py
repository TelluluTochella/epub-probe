from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from core.checker import check_epub_builtin
from core.models import CheckIssue, EpubCheckResult, ScanOptions, ScanStatus


@dataclass
class EpubCheckEnv:
    available: bool
    mode: str  # "jar" | "cli" | "missing"
    java_bin: str = ""
    jar_path: str = ""
    cli_bin: str = ""
    error_msg: str = ""


def _win_no_window_flag() -> int:
    return subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def _find_java_binary(custom_java: str = "", app_root: Optional[Path] = None) -> str:
    exe_name = "java.exe" if sys.platform == "win32" else "java"

    if custom_java.strip():
        cand = Path(custom_java.strip())
        if cand.is_file():
            return str(cand)
        if cand.is_dir():
            for sub in (cand / exe_name, cand / "bin" / exe_name):
                if sub.is_file():
                    return str(sub)
        which_custom = shutil.which(custom_java.strip())
        return which_custom or ""

    which_java = shutil.which("java")
    if which_java:
        return which_java

    java_home = os.environ.get("JAVA_HOME", "").strip()
    if java_home:
        jh_bin = Path(java_home) / "bin" / exe_name
        if jh_bin.is_file():
            return str(jh_bin)

    # Probe portable JDK/JRE folders near app_root and standard OS locations
    search_bases: list[Path] = []
    if app_root is not None:
        search_bases.extend([app_root, app_root.parent, app_root.parent.parent])
    if sys.platform == "win32":
        for env_key in ("ProgramFiles", "ProgramFiles(x86)"):
            pf = os.environ.get(env_key, "").strip()
            if pf:
                for vendor in ("Eclipse Adoptium", "Java", "Microsoft", "BellSoft", "Zulu"):
                    vdir = Path(pf) / vendor
                    if vdir.is_dir():
                        search_bases.extend(sorted(vdir.iterdir(), reverse=True))

    for base in search_bases:
        for rel in (
            Path("bin") / exe_name,
            Path("JDK") / "bin" / exe_name,
            Path("JRE") / "bin" / exe_name,
            Path("jre") / "bin" / exe_name,
        ):
            cand_bin = base / rel
            try:
                if cand_bin.is_file():
                    return str(cand_bin)
            except OSError:
                continue

    return ""


def _find_epubcheck_jar(custom_jar: str = "", app_root: Optional[Path] = None) -> str:
    if custom_jar.strip():
        cand = Path(custom_jar.strip())
        if cand.is_file():
            return str(cand)
        if cand.is_dir() and (cand / "epubcheck.jar").is_file():
            return str(cand / "epubcheck.jar")
        return ""

    roots = []
    if app_root is not None:
        roots.append(app_root)
    if getattr(sys, "frozen", False):
        roots.append(Path(sys.executable).resolve().parent)
    roots.append(Path(__file__).resolve().parent.parent)
    roots.append(Path.cwd())

    seen: set[Path] = set()
    for r in roots:
        try:
            rp = r.resolve()
        except OSError:
            continue
        if rp in seen:
            continue
        seen.add(rp)
        for rel in (
            Path("tools") / "epubcheck" / "epubcheck.jar",
            Path("epubcheck") / "epubcheck.jar",
            Path("epubcheck.jar"),
        ):
            candidate = rp / rel
            if candidate.is_file():
                return str(candidate)
    return ""


def resolve_epubcheck_env(
    custom_java: str = "",
    custom_jar: str = "",
    app_root: Optional[Path] = None,
) -> EpubCheckEnv:
    """Resolve Java + epubcheck.jar or standalone epubcheck CLI."""
    has_custom_jar = bool(custom_jar.strip())
    jar_path = _find_epubcheck_jar(custom_jar, app_root)

    if has_custom_jar and not jar_path:
        return EpubCheckEnv(
            available=False,
            mode="missing",
            error_msg=f"指定的 epubcheck.jar 不存在: {custom_jar}",
        )

    java_bin = _find_java_binary(custom_java, app_root=app_root)
    if custom_java.strip() and not java_bin:
        return EpubCheckEnv(
            available=False,
            mode="missing",
            error_msg=f"指定的 Java 可执行文件不存在: {custom_java}",
        )

    if jar_path:
        if not java_bin:
            return EpubCheckEnv(
                available=False,
                mode="missing",
                jar_path=jar_path,
                error_msg="已找到 epubcheck.jar，但未检测到 Java 运行环境（请在设置中指定 java 路径）",
            )
        return EpubCheckEnv(available=True, mode="jar", java_bin=java_bin, jar_path=jar_path)

    # Fallback: check global `epubcheck` CLI (e.g. Homebrew on macOS or Linux package)
    cli_bin = shutil.which("epubcheck") or ""
    if cli_bin:
        return EpubCheckEnv(available=True, mode="cli", cli_bin=cli_bin, java_bin=java_bin)

    if not java_bin:
        return EpubCheckEnv(
            available=False,
            mode="missing",
            error_msg="未检测到 Java 与 epubcheck.jar（请在「设置 -> EpubCheck」中配置路径，或将 epubcheck 放入 ./tools/epubcheck/）",
        )
    return EpubCheckEnv(
        available=False,
        mode="missing",
        java_bin=java_bin,
        error_msg="已检测到 Java，但未找到 epubcheck.jar（请在「设置 -> EpubCheck」中指定 jar 路径）",
    )


def probe_epubcheck_version(
    custom_java: str = "",
    custom_jar: str = "",
    app_root: Optional[Path] = None,
    timeout_sec: int = 15,
) -> tuple[bool, str]:
    """Run `--version` check and return (is_ok, human_readable_version_info)."""
    env = resolve_epubcheck_env(custom_java, custom_jar, app_root)
    if not env.available:
        return False, env.error_msg

    flags = _win_no_window_flag()
    java_ver_line = ""
    if env.java_bin:
        try:
            proc_j = subprocess.run(
                [env.java_bin, "-version"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_sec,
                creationflags=flags,
            )
            combined_j = (proc_j.stderr or proc_j.stdout or "").strip().splitlines()
            if combined_j:
                java_ver_line = combined_j[0].strip()
        except Exception as exc:
            return False, f"Java 执行失败: {exc}"

    cmd = (
        [env.java_bin, "-jar", env.jar_path, "--version"]
        if env.mode == "jar"
        else [env.cli_bin, "--version"]
    )
    try:
        proc_ec = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
            creationflags=flags,
        )
        out_lines = [
            ln.strip()
            for ln in ((proc_ec.stdout or "") + "\n" + (proc_ec.stderr or "")).splitlines()
            if ln.strip()
        ]
        ec_ver = out_lines[0] if out_lines else "未知版本"
        if proc_ec.returncode != 0 and not out_lines:
            return False, f"EpubCheck 返回异常退出码 ({proc_ec.returncode})"
        if java_ver_line:
            return True, f"环境就绪 | {ec_ver} | {java_ver_line}"
        return True, f"环境就绪 | {ec_ver}"
    except Exception as exc:
        return False, f"调用 EpubCheck 失败: {exc}"


def parse_epubcheck_json(
    data: dict,
    file_path: Path,
    file_size: int,
    error_as_broken: bool = False,
    pre_meta: tuple[str, str, str] = ("", "", ""),
    elapsed_ms: float = 0.0,
) -> EpubCheckResult:
    """Parse W3C EpubCheck JSON report dictionary into unified EpubCheckResult."""
    title, author, epub_version = pre_meta
    pub = data.get("publication") or {}
    if isinstance(pub, dict):
        if not title and pub.get("title"):
            title = str(pub["title"]).strip()
        if not author and pub.get("creator"):
            creators = pub["creator"]
            if isinstance(creators, list):
                author = ", ".join(str(c).strip() for c in creators if str(c).strip())
            else:
                author = str(creators).strip()
        if not epub_version and pub.get("ePubVersion"):
            epub_version = str(pub["ePubVersion"]).strip()

    messages = data.get("messages") or []
    issues: list[CheckIssue] = []
    fatal_count = 0
    error_count = 0
    warning_count = 0

    for msg_obj in messages:
        if not isinstance(msg_obj, dict):
            continue
        rule_id = str(msg_obj.get("ID") or "EPUBCHECK").strip()
        severity = str(msg_obj.get("severity") or "INFO").strip().upper()
        message_text = str(msg_obj.get("message") or "").strip()
        locations = msg_obj.get("locations") or []

        if severity == "FATAL":
            fatal_count += 1
        elif severity == "ERROR":
            error_count += 1
        elif severity == "WARNING":
            warning_count += 1
        elif severity in ("USAGE", "INFO", "SUPPRESSED"):
            pass

        internal_path = ""
        line_no: Optional[int] = None
        col_no: Optional[int] = None
        if isinstance(locations, list) and locations:
            first_loc = locations[0]
            if isinstance(first_loc, dict):
                raw_loc_path = str(first_loc.get("path") or "").strip()
                # EpubCheck sometimes prefixes the outer filename before '/' or '('
                internal_path = raw_loc_path
                raw_line = first_loc.get("line")
                raw_col = first_loc.get("column")
                if isinstance(raw_line, int) and raw_line > 0:
                    line_no = raw_line
                if isinstance(raw_col, int) and raw_col > 0:
                    col_no = raw_col
            if len(locations) > 1:
                message_text = f"{message_text} (共 {len(locations)} 处位置)"

        if severity in ("FATAL", "ERROR", "WARNING"):
            issues.append(
                CheckIssue(
                    code=rule_id,
                    severity=severity,
                    message=message_text,
                    internal_path=internal_path,
                    line=line_no,
                    column=col_no,
                )
            )

    # Sort issues by severity priority: FATAL -> ERROR -> WARNING
    sev_rank = {"FATAL": 0, "ERROR": 1, "WARNING": 2}
    issues.sort(key=lambda x: sev_rank.get(x.severity, 9))

    primary_code = issues[0].code if issues else "OK"

    if fatal_count > 0:
        status = ScanStatus.BROKEN
        summary = f"EpubCheck 致命错误 ({fatal_count} 致命, {error_count} 错误): [{primary_code}]"
    elif error_count > 0 and error_as_broken:
        status = ScanStatus.BROKEN
        summary = f"EpubCheck 规范错误 ({error_count} 错误, {warning_count} 警告): [{primary_code}]"
    elif error_count > 0 or warning_count > 0:
        status = ScanStatus.WARNING
        parts = []
        if error_count:
            parts.append(f"{error_count} 错误")
        if warning_count:
            parts.append(f"{warning_count} 警告")
        summary = f"EpubCheck 检出 {', '.join(parts)}: [{primary_code}]"
    else:
        status = ScanStatus.OK
        summary = "通过 W3C EpubCheck 严格规范校验"

    return EpubCheckResult(
        file_path=file_path,
        file_size=file_size,
        status=status,
        summary=summary,
        primary_code=primary_code,
        title=title,
        author=author,
        epub_version=epub_version,
        engine_used="EpubCheck",
        issues=issues,
        elapsed_ms=elapsed_ms,
    )


def check_epub_with_epubcheck(
    file_path: Path,
    options: ScanOptions,
    app_root: Optional[Path] = None,
) -> EpubCheckResult:
    """
    Run pre-flight L1/DRM check, then invoke official W3C EpubCheck and parse JSON output.
    """
    t0 = time.perf_counter()

    # Fast pre-flight check: empty file, IO error, or DRM protection
    pre_res = check_epub_builtin(file_path, deep=False)
    if pre_res.primary_code in ("ERR_IO_READ", "ERR_EMPTY_FILE", "ERR_ZIP_ENCRYPTED"):
        pre_res.engine_used = "EpubCheck (预检)"
        return pre_res
    if pre_res.status == ScanStatus.DRM:
        pre_res.engine_used = "EpubCheck (DRM预检)"
        return pre_res

    pre_meta = (pre_res.title, pre_res.author, pre_res.epub_version)
    file_size = pre_res.file_size

    env = resolve_epubcheck_env(options.java_path, options.epubcheck_jar_path, app_root)
    if not env.available:
        raise RuntimeError(env.error_msg)

    tmp_fd, tmp_json_str = tempfile.mkstemp(prefix="epubprobe_", suffix=".json")
    os.close(tmp_fd)
    tmp_json_path = Path(tmp_json_str)

    try:
        if env.mode == "jar":
            cmd = [
                env.java_bin,
                "-Dfile.encoding=UTF-8",
                "-jar",
                env.jar_path,
                str(file_path),
                "--json",
                str(tmp_json_path),
                "--quiet",
            ]
        else:
            cmd = [
                env.cli_bin,
                str(file_path),
                "--json",
                str(tmp_json_path),
                "--quiet",
            ]

        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=max(5, options.epubcheck_timeout_sec),
                creationflags=_win_no_window_flag(),
            )
        except subprocess.TimeoutExpired:
            elapsed = (time.perf_counter() - t0) * 1000.0
            return EpubCheckResult(
                file_path=file_path,
                file_size=file_size,
                status=ScanStatus.BROKEN,
                summary=f"EpubCheck 检测超时 (>{options.epubcheck_timeout_sec}s)",
                primary_code="ERR_EPUBCHECK_TIMEOUT",
                title=pre_meta[0],
                author=pre_meta[1],
                epub_version=pre_meta[2],
                engine_used="EpubCheck",
                issues=[
                    CheckIssue(
                        "ERR_EPUBCHECK_TIMEOUT",
                        "FATAL",
                        f"EpubCheck 执行超过 {options.epubcheck_timeout_sec} 秒未响应",
                    )
                ],
                elapsed_ms=elapsed,
            )

        if tmp_json_path.is_file() and tmp_json_path.stat().st_size > 0:
            raw_json = tmp_json_path.read_text(encoding="utf-8", errors="replace")
            data = json.loads(raw_json)
            elapsed = (time.perf_counter() - t0) * 1000.0
            return parse_epubcheck_json(
                data=data,
                file_path=file_path,
                file_size=file_size,
                error_as_broken=options.epubcheck_error_as_broken,
                pre_meta=pre_meta,
                elapsed_ms=elapsed,
            )

        # Fallback if EpubCheck crashed without producing JSON
        elapsed = (time.perf_counter() - t0) * 1000.0
        err_snippet = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()
        if pre_res.status == ScanStatus.BROKEN:
            pre_res.engine_used = "EpubCheck"
            pre_res.elapsed_ms = elapsed
            return pre_res

        return EpubCheckResult(
            file_path=file_path,
            file_size=file_size,
            status=ScanStatus.BROKEN,
            summary="EpubCheck 解析异常退出",
            primary_code="ERR_EPUBCHECK_EXEC",
            title=pre_meta[0],
            author=pre_meta[1],
            epub_version=pre_meta[2],
            engine_used="EpubCheck",
            issues=[
                CheckIssue(
                    "ERR_EPUBCHECK_EXEC",
                    "FATAL",
                    err_snippet[:500] or f"EpubCheck 退出码: {proc.returncode}",
                )
            ],
            elapsed_ms=elapsed,
        )
    finally:
        try:
            tmp_json_path.unlink(missing_ok=True)
        except OSError:
            pass
