"""PDF outline/bookmark extraction (Annexurization Signal A, captured at normalize)."""

from __future__ import annotations

from io import BytesIO

from lit_agent_studio.agents.normalizer.extractors.pdf import extract_pdf_outline


def _pdf_with_outline() -> bytes:
    """A 5-page PDF with two top-level bookmarks (page 1 and page 3)."""
    from pypdf import PdfWriter

    writer = PdfWriter()
    for _ in range(5):
        writer.add_blank_page(width=200, height=200)
    writer.add_outline_item("Document A", 0)  # page 1 (0-based index)
    writer.add_outline_item("Document B", 2)  # page 3
    buf = BytesIO()
    writer.write(buf)
    return buf.getvalue()


def test_extracts_bookmarks_with_1based_pages():
    entries = extract_pdf_outline(_pdf_with_outline())
    by_title = {e.title: e for e in entries}
    assert "Document A" in by_title and "Document B" in by_title
    assert by_title["Document A"].source_page_in_origin == 1
    assert by_title["Document B"].source_page_in_origin == 3


def test_pdf_without_outline_returns_empty():
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    buf = BytesIO()
    writer.write(buf)
    assert extract_pdf_outline(buf.getvalue()) == []


def test_garbage_bytes_returns_empty():
    assert extract_pdf_outline(b"not a pdf") == []


def test_resolve_outline_maps_to_global_pages():
    """A bookmark's (origin, in-origin page) must resolve to the global page."""
    from lit_agent_studio.agents.normalizer.agent import _resolve_outline
    from lit_agent_studio.agents.normalizer.extractors.base import RawOutline
    from lit_agent_studio.agents.normalizer.schemas import ExtractionMethod, PageText

    # Simulate an email body (1 page) + a PDF attachment (2 pages). The
    # attachment's bookmark on its own page 2 must map to global page 3.
    pages = [
        PageText(page_number=1, text="body", char_start=0, char_end=4,
                 extraction_method=ExtractionMethod.PARSED, confidence=1.0,
                 origin="email_body", source_page_in_origin=1),
        PageText(page_number=2, text="att1", char_start=5, char_end=9,
                 extraction_method=ExtractionMethod.NATIVE_TEXT, confidence=1.0,
                 origin="attachment:deed.pdf", source_page_in_origin=1),
        PageText(page_number=3, text="att2", char_start=10, char_end=14,
                 extraction_method=ExtractionMethod.NATIVE_TEXT, confidence=1.0,
                 origin="attachment:deed.pdf", source_page_in_origin=2),
    ]
    raw = [RawOutline(title="Schedule", level=0, source_page_in_origin=2,
                      origin="attachment:deed.pdf")]
    warnings: list[str] = []
    resolved = _resolve_outline(raw, pages, warnings)
    assert len(resolved) == 1
    assert resolved[0].page_number == 3
    assert not warnings


def test_resolve_outline_drops_unresolvable_with_warning():
    from lit_agent_studio.agents.normalizer.agent import _resolve_outline
    from lit_agent_studio.agents.normalizer.extractors.base import RawOutline
    from lit_agent_studio.agents.normalizer.schemas import ExtractionMethod, PageText

    pages = [
        PageText(page_number=1, text="x", char_start=0, char_end=1,
                 extraction_method=ExtractionMethod.NATIVE_TEXT, confidence=1.0,
                 origin="primary", source_page_in_origin=1),
    ]
    raw = [RawOutline(title="Ghost", level=0, source_page_in_origin=99,
                      origin="primary")]
    warnings: list[str] = []
    assert _resolve_outline(raw, pages, warnings) == []
    assert warnings and "Ghost" in warnings[0]
