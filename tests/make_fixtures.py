from __future__ import annotations

import zipfile
from pathlib import Path

CONTAINER_XML = """<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf" media-type="application/epub+zip"/>
  </rootfiles>
</container>
"""

STANDARD_OPF = """<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" unique-identifier="BookId" version="3.0">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="BookId">urn:uuid:12345678-1234-1234-1234-1234567890ab</dc:identifier>
    <dc:title>三体：测试样本集</dc:title>
    <dc:creator>刘慈欣</dc:creator>
    <dc:language>zh-CN</dc:language>
  </metadata>
  <manifest>
    <item id="ch1" href="Text/ch01.xhtml" media-type="application/xhtml+xml"/>
    <item id="cover_img" href="Images/cover.jpg" media-type="image/jpeg"/>
  </manifest>
  <spine>
    <itemref idref="ch1"/>
  </spine>
</package>
"""

CHAPTER_XHTML = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml">
<head><title>第一章</title></head>
<body>
  <h1>第一章 科学边界</h1>
  <p>这是一段用于自动化测试的正文内容，足够长以便测试压缩数据块与 CRC 校验。</p>
</body>
</html>
"""

FONT_OBFUSCATION_XML = """<?xml version="1.0" encoding="UTF-8"?>
<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container"
            xmlns:enc="http://www.w3.org/2001/04/xmlenc#">
  <enc:EncryptedData>
    <enc:EncryptionMethod Algorithm="http://www.idpf.org/2008/embedding"/>
    <enc:CipherData>
      <enc:CipherReference URI="OEBPS/Fonts/SourceHanSerif.otf"/>
    </enc:CipherData>
  </enc:EncryptedData>
</encryption>
"""

ADEPT_DRM_XML = """<?xml version="1.0" encoding="UTF-8"?>
<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container"
            xmlns:enc="http://www.w3.org/2001/04/xmlenc#">
  <enc:EncryptedData>
    <enc:EncryptionMethod Algorithm="http://www.w3.org/2001/04/xmlenc#aes128-cbc"/>
    <enc:KeyInfo xmlns="http://www.w3.org/2000/09/xmldsig#">
      <resource xmlns="http://ns.adobe.com/adept">urn:uuid:9999</resource>
    </enc:KeyInfo>
    <enc:CipherData>
      <enc:CipherReference URI="OEBPS/Text/ch01.xhtml"/>
    </enc:CipherData>
  </enc:EncryptedData>
</encryption>
"""


def _write_mimetype_first(zf: zipfile.ZipFile) -> None:
    zinfo = zipfile.ZipInfo("mimetype")
    zinfo.compress_type = zipfile.ZIP_STORED
    zf.writestr(zinfo, b"application/epub+zip")


def create_valid_epub(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        _write_mimetype_first(zf)
        zf.writestr("META-INF/container.xml", CONTAINER_XML)
        zf.writestr("OEBPS/content.opf", STANDARD_OPF)
        zf.writestr("OEBPS/Text/ch01.xhtml", CHAPTER_XHTML)
        zf.writestr("OEBPS/Images/cover.jpg", b"\xff\xd8\xff\xe0FAKE_JPEG_DATA")
    return path


def create_url_encoded_epub(path: Path) -> Path:
    opf = STANDARD_OPF.replace("Text/ch01.xhtml", "Text/%E7%AC%AC1%E7%AB%A0.xhtml")
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        _write_mimetype_first(zf)
        zf.writestr("META-INF/container.xml", CONTAINER_XML)
        zf.writestr("OEBPS/content.opf", opf)
        zf.writestr("OEBPS/Text/第1章.xhtml", CHAPTER_XHTML)
        zf.writestr("OEBPS/Images/cover.jpg", b"\xff\xd8\xff\xe0FAKE_JPEG")
    return path


def create_font_obfuscated_epub(path: Path) -> Path:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        _write_mimetype_first(zf)
        zf.writestr("META-INF/container.xml", CONTAINER_XML)
        zf.writestr("META-INF/encryption.xml", FONT_OBFUSCATION_XML)
        zf.writestr("OEBPS/content.opf", STANDARD_OPF)
        zf.writestr("OEBPS/Text/ch01.xhtml", CHAPTER_XHTML)
        zf.writestr("OEBPS/Images/cover.jpg", b"\xff\xd8\xff\xe0FAKE_JPEG")
        zf.writestr("OEBPS/Fonts/SourceHanSerif.otf", b"OBFUSCATED_FONT_BYTES")
    return path


def create_drm_adept_epub(path: Path) -> Path:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        _write_mimetype_first(zf)
        zf.writestr("META-INF/container.xml", CONTAINER_XML)
        zf.writestr("META-INF/encryption.xml", ADEPT_DRM_XML)
        zf.writestr("OEBPS/content.opf", STANDARD_OPF)
        zf.writestr("OEBPS/Text/ch01.xhtml", b"\x89\xfe\x12\x99ENCRYPTED_CIPHERTEXT")
    return path


def create_drm_lcp_epub(path: Path) -> Path:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        _write_mimetype_first(zf)
        zf.writestr("META-INF/container.xml", CONTAINER_XML)
        zf.writestr("META-INF/license.lcpl", '{"id": "lcp-license-demo"}')
        zf.writestr("OEBPS/content.opf", STANDARD_OPF)
        zf.writestr("OEBPS/Text/ch01.xhtml", b"ENCRYPTED")
    return path


def create_empty_epub(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    return path


def create_fake_zip_epub(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("This is plain text disguised as an epub file.", encoding="utf-8")
    return path


def create_no_container_epub(path: Path) -> Path:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        _write_mimetype_first(zf)
        zf.writestr("OEBPS/content.opf", STANDARD_OPF)
    return path


def create_missing_opf_epub(path: Path) -> Path:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        _write_mimetype_first(zf)
        zf.writestr("META-INF/container.xml", CONTAINER_XML)
    return path


def create_malformed_opf_epub(path: Path) -> Path:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        _write_mimetype_first(zf)
        zf.writestr("META-INF/container.xml", CONTAINER_XML)
        zf.writestr("OEBPS/content.opf", "<package><metadata><unclosed></package>")
    return path


def create_missing_chapter_epub(path: Path) -> Path:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        _write_mimetype_first(zf)
        zf.writestr("META-INF/container.xml", CONTAINER_XML)
        zf.writestr("OEBPS/content.opf", STANDARD_OPF)
        # Deliberately omit OEBPS/Text/ch01.xhtml
        zf.writestr("OEBPS/Images/cover.jpg", b"\xff\xd8\xff\xe0JPEG")
    return path


def create_missing_asset_epub(path: Path) -> Path:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        _write_mimetype_first(zf)
        zf.writestr("META-INF/container.xml", CONTAINER_XML)
        zf.writestr("OEBPS/content.opf", STANDARD_OPF)
        zf.writestr("OEBPS/Text/ch01.xhtml", CHAPTER_XHTML)
        # Deliberately omit OEBPS/Images/cover.jpg
    return path


def create_crc_corrupted_epub(path: Path) -> Path:
    create_valid_epub(path)
    with zipfile.ZipFile(path, "r") as zf:
        ch_info = zf.getinfo("OEBPS/Text/ch01.xhtml")
        header_offset = ch_info.header_offset

    raw = bytearray(path.read_bytes())
    # Local file header is 30 bytes + filename len + extra len; flip a byte inside compressed payload
    fn_len = int.from_bytes(raw[header_offset + 26 : header_offset + 28], "little")
    extra_len = int.from_bytes(raw[header_offset + 28 : header_offset + 30], "little")
    payload_pos = header_offset + 30 + fn_len + extra_len + 2
    raw[payload_pos] ^= 0xFF
    path.write_bytes(bytes(raw))
    return path


def build_all_fixtures(base_dir: Path) -> dict[str, Path]:
    base_dir.mkdir(parents=True, exist_ok=True)
    return {
        "valid": create_valid_epub(base_dir / "01_valid.epub"),
        "url_encoded": create_url_encoded_epub(base_dir / "02_url_encoded.epub"),
        "font_obfuscated": create_font_obfuscated_epub(base_dir / "03_font_obfuscated.epub"),
        "drm_adept": create_drm_adept_epub(base_dir / "04_drm_adept.epub"),
        "drm_lcp": create_drm_lcp_epub(base_dir / "05_drm_lcp.epub"),
        "empty": create_empty_epub(base_dir / "06_empty.epub"),
        "fake_zip": create_fake_zip_epub(base_dir / "07_fake_zip.epub"),
        "no_container": create_no_container_epub(base_dir / "08_no_container.epub"),
        "missing_opf": create_missing_opf_epub(base_dir / "09_missing_opf.epub"),
        "malformed_opf": create_malformed_opf_epub(base_dir / "10_malformed_opf.epub"),
        "missing_chapter": create_missing_chapter_epub(base_dir / "11_missing_chapter.epub"),
        "missing_asset": create_missing_asset_epub(base_dir / "12_missing_asset.epub"),
        "crc_corrupt": create_crc_corrupted_epub(base_dir / "13_crc_corrupt.epub"),
    }
