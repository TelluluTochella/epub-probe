from __future__ import annotations

import json
import os
import shutil
import ssl
import tempfile
import threading
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

GITHUB_RELEASES_API = "https://api.github.com/repos/w3c/epubcheck/releases?per_page=25"
USER_AGENT = "EpubProbe/1.2 (+https://github.com/w3c/epubcheck)"


@dataclass
class EpubCheckRelease:
    tag_name: str
    version: str
    download_url: str
    asset_name: str
    size_bytes: int = 0
    published_at: str = ""
    prerelease: bool = False
    is_latest: bool = False

    def display_label(self) -> str:
        size_str = f" ({self.size_bytes / (1024 * 1024):.1f} MB)" if self.size_bytes > 0 else ""
        date_str = f" [{self.published_at[:10]}]" if len(self.published_at) >= 10 else ""
        if self.is_latest:
            return f"Latest — {self.tag_name}（最新正式版，推荐）{size_str}{date_str}"
        pre_tag = " [预发布]" if self.prerelease else ""
        return f"{self.tag_name}{pre_tag}{size_str}{date_str}"


# Curated official W3C fallback releases in case GitHub API rate-limits unauthenticated IPs
FALLBACK_RELEASES: list[EpubCheckRelease] = [
    EpubCheckRelease(
        tag_name="v5.1.0",
        version="5.1.0",
        download_url="https://github.com/w3c/epubcheck/releases/download/v5.1.0/epubcheck-5.1.0.zip",
        asset_name="epubcheck-5.1.0.zip",
        is_latest=True,
    ),
    EpubCheckRelease(
        tag_name="v5.0.1",
        version="5.0.1",
        download_url="https://github.com/w3c/epubcheck/releases/download/v5.0.1/epubcheck-5.0.1.zip",
        asset_name="epubcheck-5.0.1.zip",
    ),
    EpubCheckRelease(
        tag_name="v5.0.0",
        version="5.0.0",
        download_url="https://github.com/w3c/epubcheck/releases/download/v5.0.0/epubcheck-5.0.0.zip",
        asset_name="epubcheck-5.0.0.zip",
    ),
    EpubCheckRelease(
        tag_name="v4.2.6",
        version="4.2.6",
        download_url="https://github.com/w3c/epubcheck/releases/download/v4.2.6/epubcheck-4.2.6.zip",
        asset_name="epubcheck-4.2.6.zip",
    ),
]


def parse_releases_payload(payload: list[dict]) -> list[EpubCheckRelease]:
    """Parse GitHub Releases JSON array into EpubCheckRelease objects, marking first stable as latest."""
    releases: list[EpubCheckRelease] = []
    marked_latest = False

    for item in payload:
        if not isinstance(item, dict):
            continue
        if item.get("draft"):
            continue

        tag = str(item.get("tag_name") or "").strip()
        if not tag:
            continue
        prerelease = bool(item.get("prerelease", False))
        published = str(item.get("published_at") or "").strip()
        assets = item.get("assets") or []

        zip_asset: Optional[dict] = None
        for asset in assets:
            if not isinstance(asset, dict):
                continue
            aname = str(asset.get("name") or "").strip()
            durl = str(asset.get("browser_download_url") or "").strip()
            if aname.lower().endswith(".zip") and "epubcheck" in aname.lower() and durl:
                # Prefer primary binary zip over src/doc zips if any
                if "src" not in aname.lower() and "doc" not in aname.lower():
                    zip_asset = asset
                    break
                if zip_asset is None:
                    zip_asset = asset

        if zip_asset is None:
            continue

        is_latest = False
        if not prerelease and not marked_latest:
            is_latest = True
            marked_latest = True

        ver = tag.lstrip("vV")
        releases.append(
            EpubCheckRelease(
                tag_name=tag,
                version=ver,
                download_url=str(zip_asset["browser_download_url"]).strip(),
                asset_name=str(zip_asset["name"]).strip(),
                size_bytes=int(zip_asset.get("size") or 0),
                published_at=published,
                prerelease=prerelease,
                is_latest=is_latest,
            )
        )

    # Ensure latest stable appears right at index 0
    releases.sort(key=lambda r: (0 if r.is_latest else 1))
    return releases


def fetch_official_releases(timeout_sec: int = 15) -> tuple[list[EpubCheckRelease], bool, str]:
    """
    Fetch available W3C EpubCheck releases from official GitHub repository.
    Returns (releases, from_live_api, warning_msg).
    Falls back gracefully to FALLBACK_RELEASES if API is rate-limited or unreachable.
    """
    req = urllib.request.Request(
        GITHUB_RELEASES_API,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": USER_AGENT,
        },
    )
    ctx = ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec, context=ctx) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            data = json.loads(raw)
            if isinstance(data, list):
                parsed = parse_releases_payload(data)
                if parsed:
                    return parsed, True, ""
        return list(FALLBACK_RELEASES), False, "官方版本列表为空，已加载内置官方版本清单"
    except Exception as exc:
        return (
            list(FALLBACK_RELEASES),
            False,
            f"获取实时版本列表受限（{exc}），已加载内置官方版本列表",
        )


def extract_epubcheck_zip(zip_path: Path, install_dir: Path) -> Path:
    """
    Validate and extract an official epubcheck-*.zip bundle into install_dir
    so that `install_dir/epubcheck.jar` and `install_dir/lib/*` are preserved intact.
    Returns the installed `epubcheck.jar` path.
    """
    if not zipfile.is_zipfile(zip_path):
        raise ValueError("下载的文件不是有效的 ZIP 压缩包")

    staging_parent = install_dir.parent
    staging_parent.mkdir(parents=True, exist_ok=True)
    staging_dir = Path(tempfile.mkdtemp(prefix="ec_stage_", dir=str(staging_parent)))

    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            # Guard against zip-slip path traversal
            for member in zf.infolist():
                target_p = (staging_dir / member.filename).resolve()
                if not target_p.is_relative_to(staging_dir.resolve()):
                    raise ValueError(f"压缩包包含不安全路径: {member.filename}")
            zf.extractall(staging_dir)

        # Locate epubcheck.jar inside extracted tree (typically staging_dir/epubcheck-5.1.0/epubcheck.jar)
        found_jar: Optional[Path] = None
        for cand in staging_dir.rglob("epubcheck.jar"):
            if cand.is_file():
                found_jar = cand
                break

        if found_jar is None:
            # Fallback: look for epubcheck-*.jar
            for cand in staging_dir.rglob("epubcheck*.jar"):
                if cand.is_file() and "lib" not in [p.lower() for p in cand.parts]:
                    found_jar = cand
                    break

        if found_jar is None:
            raise ValueError("在官方压缩包中未找到 epubcheck.jar")

        bundle_root = found_jar.parent

        # Replace existing install_dir atomically/cleanly
        if install_dir.exists():
            shutil.rmtree(install_dir)
        install_dir.mkdir(parents=True, exist_ok=True)

        for item in bundle_root.iterdir():
            dest_name = "epubcheck.jar" if item == found_jar else item.name
            shutil.move(str(item), str(install_dir / dest_name))

        final_jar = install_dir / "epubcheck.jar"
        if not final_jar.is_file():
            raise RuntimeError("部署后未找到 epubcheck.jar")
        return final_jar
    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)


def download_and_install_epubcheck(
    release: EpubCheckRelease,
    install_dir: Path,
    on_progress: Optional[Callable[[int, int, str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    timeout_sec: int = 30,
) -> Path:
    """
    Stream-download the selected official EpubCheck release ZIP and install it into `install_dir`.
    `on_progress(downloaded_bytes, total_bytes, phase_text)` is invoked periodically.
    Returns path to installed `epubcheck.jar`.
    """
    install_dir.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_zip_str = tempfile.mkstemp(
        prefix="epubcheck_dl_",
        suffix=".zip",
        dir=str(install_dir.parent),
    )
    os.close(fd)
    tmp_zip = Path(tmp_zip_str)

    try:
        if on_progress:
            on_progress(0, release.size_bytes, f"正在连接 GitHub 下载 {release.asset_name} ...")

        req = urllib.request.Request(
            release.download_url,
            headers={"User-Agent": USER_AGENT},
        )
        ctx = ssl.create_default_context()
        with urllib.request.urlopen(req, timeout=timeout_sec, context=ctx) as resp:
            header_len = resp.headers.get("Content-Length")
            total_bytes = int(header_len) if (header_len and header_len.isdigit()) else release.size_bytes

            downloaded = 0
            chunk_size = 64 * 1024
            with open(tmp_zip, "wb") as out_f:
                while True:
                    if cancel_event and cancel_event.is_set():
                        raise InterruptedError("用户已取消下载")
                    chunk = resp.read(chunk_size)
                    if not chunk:
                        break
                    out_f.write(chunk)
                    downloaded += len(chunk)
                    if on_progress:
                        on_progress(downloaded, total_bytes, f"正在下载 {release.asset_name} ...")

        if cancel_event and cancel_event.is_set():
            raise InterruptedError("用户已取消下载")

        if on_progress:
            on_progress(total_bytes, total_bytes, "下载完成，正在校验并解压安装...")

        installed_jar = extract_epubcheck_zip(tmp_zip, install_dir)

        # Save version stamp metadata for easy UI display
        (install_dir / "installed_version.json").write_text(
            json.dumps(
                {
                    "tag_name": release.tag_name,
                    "version": release.version,
                    "asset_name": release.asset_name,
                    "download_url": release.download_url,
                },
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return installed_jar
    finally:
        try:
            tmp_zip.unlink(missing_ok=True)
        except OSError:
            pass
