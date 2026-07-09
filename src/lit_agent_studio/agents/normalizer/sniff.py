"""Dependency-free file-type detection (magic bytes + extension).

Avoids a libmagic system dependency. Distinguishing a *digital* PDF from a
*scanned* one happens later (it needs the text layer); here we only get to the
container type.
"""

from __future__ import annotations

import os
import zipfile
from io import BytesIO

from .schemas import FileType

_EXT_MAP = {
    ".pdf": FileType.PDF_DIGITAL,  # refined to DIGITAL/SCANNED/MIXED by the PDF extractor
    ".png": FileType.IMAGE,
    ".jpg": FileType.IMAGE,
    ".jpeg": FileType.IMAGE,
    ".tif": FileType.IMAGE,
    ".tiff": FileType.IMAGE,
    ".bmp": FileType.IMAGE,
    ".gif": FileType.IMAGE,
    ".webp": FileType.IMAGE,
    ".eml": FileType.EMAIL,
    ".msg": FileType.EMAIL,
    ".docx": FileType.DOCX,
    ".xlsx": FileType.XLSX,
    ".pptx": FileType.PPTX,
    ".txt": FileType.TEXT,
    ".md": FileType.TEXT,
    ".text": FileType.TEXT,
    ".zip": FileType.ZIP,
}

# Legacy / unsupported types we explicitly recognize so we can tell the user
# "convert to PDF" instead of silently misclassifying (e.g. legacy OLE Office).
_UNSUPPORTED_EXTS = {".doc", ".xls", ".ppt", ".odt", ".ods", ".odp", ".rtf"}

_MIME_MAP = {
    FileType.PDF_DIGITAL: "application/pdf",
    FileType.PDF_SCANNED: "application/pdf",
    FileType.PDF_MIXED: "application/pdf",
    FileType.IMAGE: "image/*",
    FileType.EMAIL: "message/rfc822",
    FileType.DOCX: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    FileType.XLSX: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    FileType.PPTX: "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    FileType.TEXT: "text/plain",
    FileType.ZIP: "application/zip",
    FileType.UNKNOWN: "application/octet-stream",
}


def mime_for(file_type: FileType) -> str:
    return _MIME_MAP.get(file_type, "application/octet-stream")


def _ooxml_kind(data: bytes) -> FileType | None:
    """A docx/xlsx/pptx is a ZIP; peek inside to tell which."""
    try:
        with zipfile.ZipFile(BytesIO(data)) as zf:
            names = set(zf.namelist())
    except zipfile.BadZipFile:
        return None
    if any(n.startswith("word/") for n in names):
        return FileType.DOCX
    if any(n.startswith("xl/") for n in names):
        return FileType.XLSX
    if any(n.startswith("ppt/") for n in names):
        return FileType.PPTX
    return None


def detect_file_type(filename: str, data: bytes) -> FileType:
    """Best-effort container type from magic bytes, falling back to extension."""
    head = data[:16]
    ext = os.path.splitext(filename)[1].lower()

    # Unambiguous image/pdf magic numbers.
    if head.startswith(b"%PDF-"):
        return FileType.PDF_DIGITAL  # digital/scanned refined downstream
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return FileType.IMAGE
    if head.startswith(b"\xff\xd8\xff"):  # JPEG
        return FileType.IMAGE
    if head[:4] in (b"II*\x00", b"MM\x00*"):  # TIFF
        return FileType.IMAGE
    if head.startswith(b"GIF8"):
        return FileType.IMAGE
    if head[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return FileType.IMAGE
    if head[:2] == b"BM":  # BMP
        return FileType.IMAGE

    # OLE compound file: .msg AND legacy .doc/.xls/.ppt share this magic, so
    # disambiguate by extension. Only .msg is supported; legacy Office binaries
    # are NOT email — mark unsupported instead of misrouting them.
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return FileType.EMAIL if ext == ".msg" else FileType.UNKNOWN

    # ZIP container: OOXML office doc, a plain .zip archive, or other zip-based
    # formats (odt/ods/epub) we don't support.
    if head[:2] == b"PK":
        kind = _ooxml_kind(data)
        if kind is not None:
            return kind
        if ext == ".zip":
            return FileType.ZIP
        return FileType.UNKNOWN  # odt/ods/epub/etc. — unsupported

    # .eml is plain text with mail headers.
    if ext == ".eml" or _looks_like_eml(data):
        return FileType.EMAIL

    # Explicitly-known-unsupported extensions → UNKNOWN (surfaced as "convert to PDF").
    if ext in _UNSUPPORTED_EXTS:
        return FileType.UNKNOWN

    if ext in _EXT_MAP:
        return _EXT_MAP[ext]

    # Last resort: printable text?
    if _looks_like_text(data):
        return FileType.TEXT
    return FileType.UNKNOWN


def _looks_like_eml(data: bytes) -> bool:
    head = data[:2048].lower()
    return (
        b"\nfrom:" in head
        or head.startswith(b"from:")
        or b"\nsubject:" in head
        or b"\nmessage-id:" in head
    )


def _looks_like_text(data: bytes) -> bool:
    sample = data[:1024]
    if not sample:
        return False
    try:
        sample.decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False
