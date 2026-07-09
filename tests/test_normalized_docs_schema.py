"""NormalizedDocs schema + page-map offset tests, and artifact registration."""

from __future__ import annotations

from lit_agent_studio.agents.normalizer.schemas import (
    ExtractionMethod,
    FileType,
    LanguageShare,
    NormalizedDocs,
    PageText,
)
from lit_agent_studio.artifacts.base import resolve_artifact_model


def test_normalized_docs_registered():
    assert resolve_artifact_model("NormalizedDocs") is NormalizedDocs


def _page(n, text, start):
    end = start + len(text)
    return PageText(
        page_number=n,
        text=text,
        char_start=start,
        char_end=end,
        extraction_method=ExtractionMethod.NATIVE_TEXT,
        confidence=1.0,
    )


def test_page_offsets_index_into_full_text():
    sep = "\n\n\f\n\n"
    p1_text, p2_text = "page one text", "page two text"
    p1 = _page(1, p1_text, 0)
    p2 = _page(2, p2_text, len(p1_text) + len(sep))
    full = sep.join([p1_text, p2_text])

    doc = NormalizedDocs(
        source_file_id="00000000-0000-0000-0000-000000000000",
        original_filename="f.pdf",
        detected_file_type=FileType.PDF_DIGITAL,
        full_text=full,
        pages=[p1, p2],
        languages=[LanguageShare(language="en", share=1.0)],
        quality_score=1.0,
        page_count=2,
        char_count=len(full),
        word_count=6,
    )

    # Any page's span recovered from full_text equals that page's text.
    for page in doc.pages:
        assert doc.full_text[page.char_start : page.char_end] == page.text


def test_needs_review_flag_roundtrips():
    doc = NormalizedDocs(
        source_file_id="00000000-0000-0000-0000-000000000000",
        original_filename="f.pdf",
        detected_file_type=FileType.PDF_SCANNED,
        full_text="x",
        pages=[_page(1, "x", 0)],
        mean_text_confidence=0.4,
        weakest_page_confidence=0.4,
        low_confidence_page_ratio=1.0,
        low_confidence_pages=[1],
        needs_review=True,
        page_count=1,
    )
    restored = NormalizedDocs.model_validate(doc.model_dump(mode="json"))
    assert restored.needs_review is True
    assert restored.weakest_page_confidence == 0.4


def test_legacy_quality_score_alias_still_loads():
    payload = {
        "source_file_id": "00000000-0000-0000-0000-000000000000",
        "original_filename": "old.pdf",
        "detected_file_type": "pdf_digital",
        "full_text": "hi",
        "pages": [],
        "quality_score": 0.77,  # legacy key
        "page_count": 0,
    }
    doc = NormalizedDocs.model_validate(payload)
    assert doc.mean_text_confidence == 0.77
    assert doc.needs_review is False


def test_round_trips_through_json():
    doc = NormalizedDocs(
        source_file_id="00000000-0000-0000-0000-000000000000",
        original_filename="f.txt",
        detected_file_type=FileType.TEXT,
        full_text="hello",
        pages=[_page(1, "hello", 0)],
        quality_score=1.0,
        page_count=1,
        char_count=5,
        word_count=1,
    )
    restored = NormalizedDocs.model_validate(doc.model_dump(mode="json"))
    assert restored.full_text == "hello"
    assert restored.detected_file_type is FileType.TEXT
