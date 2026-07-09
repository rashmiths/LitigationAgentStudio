"""File-type sniffing tests (magic bytes + OOXML peek + extension)."""

from __future__ import annotations

import zipfile
from io import BytesIO

from lit_agent_studio.agents.normalizer.schemas import FileType
from lit_agent_studio.agents.normalizer.sniff import detect_file_type


def test_detects_pdf_by_magic():
    assert detect_file_type("x.pdf", b"%PDF-1.7\n...") is FileType.PDF_DIGITAL


def test_detects_png_by_magic():
    assert detect_file_type("scan.bin", b"\x89PNG\r\n\x1a\n") is FileType.IMAGE


def test_detects_jpeg_by_magic():
    assert detect_file_type("scan", b"\xff\xd8\xff\xe0") is FileType.IMAGE


def test_detects_docx_by_zip_contents():
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("[Content_Types].xml", "<xml/>")
        zf.writestr("word/document.xml", "<doc/>")
    assert detect_file_type("brief.docx", buf.getvalue()) is FileType.DOCX


def test_detects_xlsx_by_zip_contents():
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("xl/workbook.xml", "<wb/>")
    assert detect_file_type("data.xlsx", buf.getvalue()) is FileType.XLSX


def test_detects_eml_by_headers():
    raw = b"From: a@b.com\nTo: c@d.com\nSubject: hi\n\nbody"
    assert detect_file_type("mail", raw) is FileType.EMAIL


def test_detects_msg_by_ole_magic_with_msg_ext():
    assert detect_file_type("mail.msg", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1rest") is FileType.EMAIL


def test_legacy_ole_doc_is_unsupported_not_email():
    # The OLE bug: legacy .doc shares .msg's magic — must NOT be classified EMAIL.
    ole = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1rest"
    assert detect_file_type("brief.doc", ole) is FileType.UNKNOWN
    assert detect_file_type("ledger.xls", ole) is FileType.UNKNOWN


def test_unsupported_extensions_map_to_unknown():
    for name in ("a.odt", "b.ods", "c.rtf", "d.doc"):
        assert detect_file_type(name, b"\x00\x01\x02\x03") is FileType.UNKNOWN


def test_detects_zip_archive():
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("a/contract.pdf", b"%PDF-1.7 ...")
    assert detect_file_type("bundle.zip", buf.getvalue()) is FileType.ZIP


def test_zip_based_non_ooxml_without_zip_ext_is_unknown():
    # e.g. an .odt (zip-based, not OOXML, not .zip) → unsupported, not misread.
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("content.xml", "<office/>")
    assert detect_file_type("doc.odt", buf.getvalue()) is FileType.UNKNOWN


def test_unknown_binary():
    assert detect_file_type("blob", b"\x00\x01\x02\x03\xff\xfe") is FileType.UNKNOWN
