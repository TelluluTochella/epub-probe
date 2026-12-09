from __future__ import annotations

import posixpath
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile
import zlib
from pathlib import Path
from typing import Optional

from core.models import CheckIssue, EpubCheckResult, ScanStatus

MAX_XML_BYTES = 15 * 1024 * 1024  # 15 MB safety guard for metadata XML files

FONT_OBFUSCATION_ALGORITHMS = {
    "http://www.idpf.org/2008/embedding",
    "http://ns.adobe.com/pdf/enc#rc",
}

FONT_EXTENSIONS = {".ttf", ".otf", ".woff", ".woff2", ".ttc", ".eot"}

CONTENT_EXTENSIONS = {
    ".xhtml",
    ".html",
    ".htm",
    ".xml",
    ".opf",
    ".ncx",
    ".svg",
}


def _local_name(tag: str) -> str:
    if "}" in tag:
        return tag.split("}", 1)[1]
    return tag


def _normalize_zip_path(base_dir: str, href: str) -> list[str]:
    """Return candidate normalized POSIX paths inside a ZIP archive for an OPF href."""
    clean_href = href.split("#", 1)[0].split("?", 1)[0].strip()
    if not clean_href:
        return []

    candidates: list[str] = []
    for variant in (clean_href, urllib.parse.unquote(clean_href)):
        variant_posix = variant.replace("\\", "/")
        if base_dir and not variant_posix.startswith("/"):
            joined = posixpath.normpath(posixpath.join(base_dir, variant_posix))
        else:
            joined = posixpath.normpath(variant_posix.lstrip("/"))
        if joined == ".":
            continue
        if joined not in candidates:
            candidates.append(joined)
    return candidates


def _is_external_uri(href: str) -> bool:
    lower = href.strip().lower()
    return lower.startswith(("http://", "https://", "mailto:", "data:", "tel:"))


def _resolve_in_zip(
    candidates: list[str],
    info_map: dict[str, zipfile.ZipInfo],
    lower_map: dict[str, str],
) -> Optional[str]:
    for cand in candidates:
        if cand in info_map:
            return cand
    for cand in candidates:
        matched = lower_map.get(cand.lower())
        if matched is not None:
            return matched
    return None


def _read_xml_safe(zf: zipfile.ZipFile, member_name: str) -> ET.Element:
    info = zf.getinfo(member_name)
    if info.file_size > MAX_XML_BYTES:
        raise ValueError(f"XML 文件体积异常过大 ({info.file_size} bytes)")
    raw = zf.read(member_name)
    # Strip UTF-8 BOM or leading whitespace that occasionally breaks strict XML parsers
    raw_stripped = raw.lstrip(b"\xef\xbb\xbf \t\r\n")
    return ET.fromstring(raw_stripped)


def _detect_drm(
    zf: zipfile.ZipFile,
    info_map: dict[str, zipfile.ZipInfo],
    lower_map: dict[str, str],
) -> Optional[tuple[str, str]]:
    """
    Inspect META-INF/encryption.xml, rights.xml, license.lcpl for content DRM.
    Excludes standard IDPF / Adobe font obfuscation on font assets.
    Returns (code, human_message) if DRM is found, else None.
    """
    lcpl_member = _resolve_in_zip(["META-INF/license.lcpl"], info_map, lower_map)
    if lcpl_member:
        return ("DRM_LCP", "受 Readium LCP DRM 加密保护")

    enc_member = _resolve_in_zip(["META-INF/encryption.xml"], info_map, lower_map)
    rights_member = _resolve_in_zip(["META-INF/rights.xml"], info_map, lower_map)

    if enc_member:
        try:
            root = _read_xml_safe(zf, enc_member)
        except Exception:
            # Malformed encryption.xml without readable content
            if rights_member:
                return ("DRM_PROTECTED", "检测到 DRM 授权文件且加密清单不可读")
            return None

        raw_text_lower = zf.read(enc_member)[:65536].decode("utf-8", errors="ignore").lower()
        has_adept = "ns.adobe.com/adept" in raw_text_lower
        has_fairplay = "itunes" in raw_text_lower or "fairplay" in raw_text_lower
        has_lcp = "readium" in raw_text_lower or "lcpl" in raw_text_lower

        for elem in root.iter():
            if _local_name(elem.tag) != "EncryptedData":
                continue

            algo = ""
            cipher_uri = ""
            for child in elem.iter():
                lname = _local_name(child.tag)
                if lname == "EncryptionMethod":
                    algo = (child.attrib.get("Algorithm") or "").strip().lower()
                elif lname == "CipherReference":
                    cipher_uri = urllib.parse.unquote(child.attrib.get("URI") or "").strip()

            uri_ext = posixpath.splitext(cipher_uri.lower())[1]

            # Allow font obfuscation algorithms (or font files solely obfuscated)
            if algo in FONT_OBFUSCATION_ALGORITHMS:
                continue
            if uri_ext in FONT_EXTENSIONS and not (has_adept or has_fairplay or has_lcp):
                continue

            # Content file or non-font encryption detected -> DRM
            if has_adept:
                return ("DRM_ADEPT", "受 Adobe ADEPT DRM 加密保护")
            if has_fairplay:
                return ("DRM_FAIRPLAY", "受 Apple FairPlay DRM 加密保护")
            if has_lcp:
                return ("DRM_LCP", "受 Readium LCP DRM 加密保护")
            target_hint = f" ({cipher_uri})" if cipher_uri else ""
            return ("DRM_PROTECTED", f"受 DRM 内容加密保护{target_hint}")

    if rights_member:
        try:
            rights_bytes = zf.read(rights_member)[:32768].decode("utf-8", errors="ignore").lower()
            if any(k in rights_bytes for k in ("adept", "encryptedkey", "fairplay", "rights", "license")):
                return ("DRM_PROTECTED", "包含 DRM 版权加密锁定信息 (rights.xml)")
        except Exception:
            pass

    return None


def _can_decode_chapter(raw_bytes: bytes) -> bool:
    if not raw_bytes:
        return False
    # Check for heavy binary/NUL corruption (ignore valid UTF-16 BOM files)
    if not raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
        nul_count = raw_bytes.count(b"\x00")
        if nul_count > max(4, len(raw_bytes) // 50):
            return False

    # Look for XML encoding hint if present
    head_ascii = raw_bytes[:256].decode("ascii", errors="ignore")
    enc_match = re.search(r'encoding=["\']([A-Za-z0-9._-]+)["\']', head_ascii, re.IGNORECASE)
    encodings_to_try = []
    if enc_match:
        encodings_to_try.append(enc_match.group(1))
    encodings_to_try.extend(["utf-8", "utf-8-sig", "utf-16", "gb18030", "cp1252"])

    decoded_text: Optional[str] = None
    for enc in encodings_to_try:
        try:
            decoded_text = raw_bytes.decode(enc)
            break
        except (LookupError, UnicodeDecodeError):
            continue

    if decoded_text is None:
        return False

    # Basic sanity check: an HTML/XHTML/SVG spine document must contain angle-bracket markup
    stripped = decoded_text.strip()
    if not stripped or ("<" not in stripped or ">" not in stripped):
        return False
    return True


def check_epub_builtin(file_path: Path, deep: bool = False) -> EpubCheckResult:
    """
    Run built-in 4-level EPUB openability check.
    deep=False -> L1 + L2 + L3 (Fast structural check)
    deep=True  -> L1 + L2 + L3 + L4 (Includes ZIP CRC, chapter decode, asset & mimetype check)
    """
    t0 = time.perf_counter()
    engine_label = "内置深度" if deep else "内置快速"
    issues: list[CheckIssue] = []

    def _finish(
        status: ScanStatus,
        summary: str,
        primary_code: str,
        title: str = "",
        author: str = "",
        epub_version: str = "",
    ) -> EpubCheckResult:
        elapsed = (time.perf_counter() - t0) * 1000.0
        return EpubCheckResult(
            file_path=file_path,
            file_size=file_size,
            status=status,
            summary=summary,
            primary_code=primary_code,
            title=title,
            author=author,
            epub_version=epub_version,
            engine_used=engine_label,
            issues=issues,
            elapsed_ms=elapsed,
        )

    # --- L1: File existence & size ---
    file_size = 0
    try:
        st = file_path.stat()
        file_size = st.st_size
    except OSError as exc:
        issues.append(CheckIssue("ERR_IO_READ", "FATAL", f"无法读取文件属性: {exc}"))
        return _finish(ScanStatus.BROKEN, "文件不存在或无读取权限", "ERR_IO_READ")

    if file_size == 0:
        issues.append(CheckIssue("ERR_EMPTY_FILE", "FATAL", "文件大小为 0 字节"))
        return _finish(ScanStatus.BROKEN, "空文件 (0 字节)", "ERR_EMPTY_FILE")

    # --- L1: ZIP archive integrity & encryption check ---
    try:
        zf_ctx = zipfile.ZipFile(file_path, mode="r")
    except (zipfile.BadZipFile, OSError, EOFError, zlib.error) as exc:
        issues.append(CheckIssue("ERR_BAD_ZIP", "FATAL", f"无效或损坏的 ZIP 容器: {exc}"))
        return _finish(ScanStatus.BROKEN, "ZIP 容器损坏或非有效的 EPUB 文件", "ERR_BAD_ZIP")

    with zf_ctx as zf:
        try:
            infolist = zf.infolist()
        except Exception as exc:
            issues.append(CheckIssue("ERR_BAD_ZIP", "FATAL", f"无法读取 ZIP 目录结构: {exc}"))
            return _finish(ScanStatus.BROKEN, "ZIP 目录表损坏", "ERR_BAD_ZIP")

        if not infolist:
            issues.append(CheckIssue("ERR_EMPTY_ZIP", "FATAL", "ZIP 归档内部没有任何文件"))
            return _finish(ScanStatus.BROKEN, "空的 ZIP 归档", "ERR_EMPTY_ZIP")

        info_map: dict[str, zipfile.ZipInfo] = {}
        lower_map: dict[str, str] = {}
        for info in infolist:
            norm_name = info.filename.replace("\\", "/")
            info_map[norm_name] = info
            lower_map.setdefault(norm_name.lower(), norm_name)
            if info.flag_bits & 0x1:
                issues.append(
                    CheckIssue(
                        "ERR_ZIP_ENCRYPTED",
                        "FATAL",
                        "ZIP 条目设置了传统密码加密",
                        internal_path=norm_name,
                    )
                )
                return _finish(ScanStatus.BROKEN, "ZIP 压缩包设有密码锁定", "ERR_ZIP_ENCRYPTED")

        # --- L2: DRM detection ---
        drm_hit = _detect_drm(zf, info_map, lower_map)
        if drm_hit is not None:
            drm_code, drm_msg = drm_hit
            issues.append(CheckIssue(drm_code, "DRM", drm_msg, internal_path="META-INF/encryption.xml"))
            # Try best-effort metadata extraction if OPF itself is not encrypted
            title, author, version = _try_extract_basic_meta(zf, info_map, lower_map)
            return _finish(ScanStatus.DRM, drm_msg, drm_code, title=title, author=author, epub_version=version)

        # --- L2: META-INF/container.xml ---
        container_member = _resolve_in_zip(["META-INF/container.xml"], info_map, lower_map)
        if not container_member:
            issues.append(
                CheckIssue(
                    "ERR_NO_CONTAINER",
                    "FATAL",
                    "缺少 EPUB 必需的 META-INF/container.xml 文件",
                    internal_path="META-INF/container.xml",
                )
            )
            return _finish(ScanStatus.BROKEN, "缺少入口 META-INF/container.xml", "ERR_NO_CONTAINER")

        try:
            container_root = _read_xml_safe(zf, container_member)
        except Exception as exc:
            issues.append(
                CheckIssue(
                    "ERR_CONTAINER_XML",
                    "FATAL",
                    f"container.xml 解析失败: {exc}",
                    internal_path=container_member,
                )
            )
            return _finish(ScanStatus.BROKEN, "container.xml XML 语法损坏", "ERR_CONTAINER_XML")

        opf_raw_path = ""
        for elem in container_root.iter():
            if _local_name(elem.tag) == "rootfile":
                fp = (elem.attrib.get("full-path") or "").strip()
                if fp:
                    opf_raw_path = fp
                    break

        if not opf_raw_path:
            issues.append(
                CheckIssue(
                    "ERR_NO_ROOTFILE",
                    "FATAL",
                    "container.xml 中未找到有效的 rootfile full-path 属性",
                    internal_path=container_member,
                )
            )
            return _finish(ScanStatus.BROKEN, "container.xml 未声明 OPF 路径", "ERR_NO_ROOTFILE")

        # --- L3: OPF package document, manifest & spine ---
        opf_candidates = _normalize_zip_path("", opf_raw_path)
        opf_member = _resolve_in_zip(opf_candidates, info_map, lower_map)
        if not opf_member:
            issues.append(
                CheckIssue(
                    "ERR_NO_OPF",
                    "FATAL",
                    f"找不到 container.xml 指向的 OPF 包文档: {opf_raw_path}",
                    internal_path=opf_raw_path,
                )
            )
            return _finish(ScanStatus.BROKEN, f"缺少 OPF 包文档: {opf_raw_path}", "ERR_NO_OPF")

        try:
            opf_root = _read_xml_safe(zf, opf_member)
        except Exception as exc:
            issues.append(
                CheckIssue(
                    "ERR_OPF_XML",
                    "FATAL",
                    f"OPF 包文档 XML 解析失败: {exc}",
                    internal_path=opf_member,
                )
            )
            return _finish(ScanStatus.BROKEN, f"OPF 包文档语法损坏 ({posixpath.basename(opf_member)})", "ERR_OPF_XML")

        epub_version = (opf_root.attrib.get("version") or "").strip()
        title, author = _extract_meta_from_opf_root(opf_root)
        opf_dir = posixpath.dirname(opf_member)

        # Parse manifest & spine
        manifest: dict[str, tuple[str, str]] = {}  # id -> (href, media_type)
        spine_idrefs: list[tuple[str, bool]] = []  # (idref, is_linear)
        spine_toc_id = ""

        for child in opf_root:
            cname = _local_name(child.tag)
            if cname == "manifest":
                for item in child:
                    if _local_name(item.tag) == "item":
                        item_id = (item.attrib.get("id") or "").strip()
                        href = (item.attrib.get("href") or "").strip()
                        mtype = (item.attrib.get("media-type") or "").strip()
                        if item_id and href:
                            manifest[item_id] = (href, mtype)
            elif cname == "spine":
                spine_toc_id = (child.attrib.get("toc") or "").strip()
                for itemref in child:
                    if _local_name(itemref.tag) == "itemref":
                        idref = (itemref.attrib.get("idref") or "").strip()
                        linear_attr = (itemref.attrib.get("linear") or "yes").strip().lower()
                        if idref:
                            spine_idrefs.append((idref, linear_attr != "no"))

        if not manifest:
            issues.append(CheckIssue("ERR_EMPTY_MANIFEST", "FATAL", "OPF manifest 资源清单为空", internal_path=opf_member))
            return _finish(ScanStatus.BROKEN, "OPF 资源清单 (manifest) 为空", "ERR_EMPTY_MANIFEST", title, author, epub_version)

        if not spine_idrefs:
            issues.append(CheckIssue("ERR_EMPTY_SPINE", "FATAL", "OPF spine 阅读顺序列表为空", internal_path=opf_member))
            return _finish(ScanStatus.BROKEN, "阅读顺序清单 (spine) 为空", "ERR_EMPTY_SPINE", title, author, epub_version)

        linear_refs = [idref for idref, is_lin in spine_idrefs if is_lin]
        active_spine_refs = linear_refs if linear_refs else [idref for idref, _ in spine_idrefs]

        spine_members: list[str] = []
        missing_chapters: list[str] = []

        for idref in active_spine_refs:
            if idref not in manifest:
                missing_chapters.append(f"idref={idref}")
                issues.append(
                    CheckIssue(
                        "ERR_SPINE_ID_MISSING",
                        "FATAL",
                        f"spine 引用的条目 ID '{idref}' 未在 manifest 中定义",
                        internal_path=opf_member,
                    )
                )
                continue

            href, _ = manifest[idref]
            if _is_external_uri(href):
                continue

            cands = _normalize_zip_path(opf_dir, href)
            resolved = _resolve_in_zip(cands, info_map, lower_map)
            if not resolved:
                disp = cands[0] if cands else href
                missing_chapters.append(disp)
                issues.append(
                    CheckIssue(
                        "ERR_MISSING_CHAPTER",
                        "FATAL",
                        f"缺少正文章节文件: {disp}",
                        internal_path=disp,
                    )
                )
            else:
                zinfo = info_map[resolved]
                if zinfo.file_size == 0:
                    missing_chapters.append(resolved)
                    issues.append(
                        CheckIssue(
                            "ERR_EMPTY_CHAPTER",
                            "FATAL",
                            f"正文章节文件为 0 字节: {resolved}",
                            internal_path=resolved,
                        )
                    )
                else:
                    if resolved not in spine_members:
                        spine_members.append(resolved)

        if missing_chapters:
            first_missing = posixpath.basename(missing_chapters[0])
            extra = f" 等 {len(missing_chapters)} 处" if len(missing_chapters) > 1 else ""
            return _finish(
                ScanStatus.BROKEN,
                f"缺少或空白正文章节: {first_missing}{extra}",
                "ERR_MISSING_CHAPTER",
                title,
                author,
                epub_version,
            )

        if not spine_members:
            issues.append(CheckIssue("ERR_EMPTY_SPINE", "FATAL", "没有可渲染的本地正文章节", internal_path=opf_member))
            return _finish(ScanStatus.BROKEN, "没有可渲染的正文章节", "ERR_EMPTY_SPINE", title, author, epub_version)

        # If fast mode, L1-L3 all passed!
        if not deep:
            return _finish(ScanStatus.OK, "结构完整，可正常打开", "OK", title, author, epub_version)

        # --- L4: Deep verification mode ---
        # 4.1 Full ZIP CRC check
        try:
            bad_crc_file = zf.testzip()
        except (zipfile.BadZipFile, zlib.error, EOFError, OSError) as exc:
            issues.append(CheckIssue("ERR_CRC_CORRUPT", "FATAL", f"ZIP 压缩数据流解压失败: {exc}"))
            return _finish(ScanStatus.BROKEN, "ZIP 压缩数据流损坏 (解压失败)", "ERR_CRC_CORRUPT", title, author, epub_version)

        if bad_crc_file is not None:
            issues.append(
                CheckIssue(
                    "ERR_CRC_CORRUPT",
                    "FATAL",
                    f"ZIP 数据块 CRC 校验失败: {bad_crc_file}",
                    internal_path=bad_crc_file,
                )
            )
            return _finish(
                ScanStatus.BROKEN,
                f"数据块 CRC 损坏: {posixpath.basename(bad_crc_file)}",
                "ERR_CRC_CORRUPT",
                title,
                author,
                epub_version,
            )

        # 4.2 Spine chapter content decoding sanity check
        corrupt_chapters: list[str] = []
        for ch_member in spine_members:
            try:
                raw_ch = zf.read(ch_member)
                if not _can_decode_chapter(raw_ch):
                    corrupt_chapters.append(ch_member)
                    issues.append(
                        CheckIssue(
                            "ERR_HTML_DECODE",
                            "FATAL",
                            f"正文章节内容损坏或乱码无法解析: {ch_member}",
                            internal_path=ch_member,
                        )
                    )
            except Exception as exc:
                corrupt_chapters.append(ch_member)
                issues.append(
                    CheckIssue(
                        "ERR_HTML_DECODE",
                        "FATAL",
                        f"读取正文章节失败: {exc}",
                        internal_path=ch_member,
                    )
                )

        if corrupt_chapters:
            first_bad = posixpath.basename(corrupt_chapters[0])
            extra = f" 等 {len(corrupt_chapters)} 章" if len(corrupt_chapters) > 1 else ""
            return _finish(
                ScanStatus.BROKEN,
                f"章节内容无法解码或损坏: {first_bad}{extra}",
                "ERR_HTML_DECODE",
                title,
                author,
                epub_version,
            )

        # 4.3 Mimetype header convention check (Non-fatal -> WARNING)
        _check_mimetype_conventions(zf, infolist, info_map, issues)

        # 4.4 Non-spine manifest asset integrity check (Non-fatal -> WARNING)
        spine_set = set(spine_members)
        missing_assets: list[str] = []

        if spine_toc_id and spine_toc_id not in manifest:
            issues.append(
                CheckIssue(
                    "WARN_MISSING_TOC",
                    "WARNING",
                    f"spine 声明的目录 toc='{spine_toc_id}' 未在 manifest 中找到",
                    internal_path=opf_member,
                )
            )

        for item_id, (href, _mtype) in manifest.items():
            if _is_external_uri(href):
                continue
            cands = _normalize_zip_path(opf_dir, href)
            if not cands:
                continue
            resolved = _resolve_in_zip(cands, info_map, lower_map)
            if resolved in spine_set:
                continue
            if resolved is None:
                disp = cands[0]
                missing_assets.append(disp)
                issues.append(
                    CheckIssue(
                        "WARN_MISSING_ASSET",
                        "WARNING",
                        f"缺少清单声明的资源文件 (id={item_id}): {disp}",
                        internal_path=disp,
                    )
                )

        if issues:
            primary_warn = issues[0].code
            if missing_assets:
                first_asset = posixpath.basename(missing_assets[0])
                extra = f" 等 {len(missing_assets)} 个资源" if len(missing_assets) > 1 else ""
                warn_summary = f"可读但缺少资源: {first_asset}{extra}"
            else:
                warn_summary = issues[0].message
            return _finish(ScanStatus.WARNING, warn_summary, primary_warn, title, author, epub_version)

        return _finish(ScanStatus.OK, "深度校验通过（CRC 与全资源完整）", "OK", title, author, epub_version)


def _check_mimetype_conventions(
    zf: zipfile.ZipFile,
    infolist: list[zipfile.ZipInfo],
    info_map: dict[str, zipfile.ZipInfo],
    issues: list[CheckIssue],
) -> None:
    if "mimetype" not in info_map:
        issues.append(
            CheckIssue("WARN_MIMETYPE", "WARNING", "缺少根目录 mimetype 声明文件", internal_path="mimetype")
        )
        return

    first_info = infolist[0]
    if first_info.filename != "mimetype":
        issues.append(
            CheckIssue(
                "WARN_MIMETYPE",
                "WARNING",
                "mimetype 不是 ZIP 归档中的第一个文件（违反 OCF 打包规范）",
                internal_path="mimetype",
            )
        )
    elif first_info.compress_type != zipfile.ZIP_STORED:
        issues.append(
            CheckIssue(
                "WARN_MIMETYPE",
                "WARNING",
                "mimetype 文件被压缩（规范要求必须以无压缩 STORED 方式存储）",
                internal_path="mimetype",
            )
        )

    try:
        mt_content = zf.read("mimetype").decode("ascii", errors="ignore").strip()
        if mt_content != "application/epub+zip":
            issues.append(
                CheckIssue(
                    "WARN_MIMETYPE",
                    "WARNING",
                    f"mimetype 内容不规范: '{mt_content}'",
                    internal_path="mimetype",
                )
            )
    except Exception:
        pass


def _extract_meta_from_opf_root(opf_root: ET.Element) -> tuple[str, str]:
    title = ""
    author = ""
    for child in opf_root:
        if _local_name(child.tag) == "metadata":
            for meta_elem in child.iter():
                mname = _local_name(meta_elem.tag).lower()
                text = (meta_elem.text or "").strip()
                if not text:
                    continue
                if mname == "title" and not title:
                    title = text
                elif mname == "creator" and not author:
                    author = text
    return title, author


def _try_extract_basic_meta(
    zf: zipfile.ZipFile,
    info_map: dict[str, zipfile.ZipInfo],
    lower_map: dict[str, str],
) -> tuple[str, str, str]:
    try:
        c_member = _resolve_in_zip(["META-INF/container.xml"], info_map, lower_map)
        if not c_member:
            return "", "", ""
        c_root = _read_xml_safe(zf, c_member)
        opf_raw = ""
        for elem in c_root.iter():
            if _local_name(elem.tag) == "rootfile":
                opf_raw = (elem.attrib.get("full-path") or "").strip()
                if opf_raw:
                    break
        if not opf_raw:
            return "", "", ""
        opf_member = _resolve_in_zip(_normalize_zip_path("", opf_raw), info_map, lower_map)
        if not opf_member:
            return "", "", ""
        opf_root = _read_xml_safe(zf, opf_member)
        version = (opf_root.attrib.get("version") or "").strip()
        title, author = _extract_meta_from_opf_root(opf_root)
        return title, author, version
    except Exception:
        return "", "", ""
