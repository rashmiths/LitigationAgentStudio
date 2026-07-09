"""Wave-1 deterministic Annexurization: taxonomy, reconcile, signals."""

from __future__ import annotations

from lit_agent_studio.agents.annexurization.reconcile import reconcile
from lit_agent_studio.agents.annexurization.schemas import BoundaryCandidate
from lit_agent_studio.agents.annexurization.signals import (
    bookmark_candidates,
    cover_candidates,
    origin_candidates,
)
from lit_agent_studio.agents.annexurization.taxonomy import get_taxonomy
from lit_agent_studio.agents.normalizer.schemas import (
    ExtractionMethod,
    FileType,
    NormalizedDocs,
    OutlineEntry,
    PageText,
)


# ── taxonomy ──────────────────────────────────────────────────────────────────
def test_taxonomy_default_is_general_and_neutral():
    tax = get_taxonomy()
    assert tax.name == "general"
    # domain-neutral: has core legal categories, NOT construction-specific ones
    cats = tax.category_keys()
    assert "pleadings" in cats and "contracts_and_instruments" in cats
    assert "certification_and_progress" not in cats  # construction-only


def test_taxonomy_pair_validation():
    tax = get_taxonomy()
    assert tax.is_valid_pair("pleadings", "affidavit")
    assert not tax.is_valid_pair("pleadings", "invoice")  # invoice is financial
    assert tax.sub_to_category("invoice") == "financial_records"


def test_taxonomy_prompt_text_lists_keys():
    text = get_taxonomy().to_prompt_text()
    assert "pleadings" in text and "affidavit" in text


# ── reconcile: lossless partition ─────────────────────────────────────────────
def test_reconcile_builds_lossless_partition():
    cands = [
        BoundaryCandidate("llm", page=1, confidence=1.0),
        BoundaryCandidate("llm", page=4, confidence=0.9),
        BoundaryCandidate("cover", page=4, confidence=0.6),  # same page → cluster
    ]
    bounds = reconcile(cands, page_count=6)
    assert [(b.start_page, b.end_page) for b in bounds] == [(1, 3), (4, 6)]
    # full cover, no gaps/overlaps asserted internally


def test_reconcile_forces_page_1_when_missing():
    cands = [BoundaryCandidate("llm", page=3, confidence=0.9)]
    bounds = reconcile(cands, page_count=5)
    assert bounds[0].start_page == 1
    assert bounds[0].is_phantom is True
    assert [(b.start_page, b.end_page) for b in bounds] == [(1, 2), (3, 5)]


def test_reconcile_drops_below_confidence_floor():
    # A weak cover-only vote (0.5 * weight 0.5 → 0.5 mean) is below floor 0.6.
    cands = [
        BoundaryCandidate("llm", page=1, confidence=1.0),
        BoundaryCandidate("cover", page=3, confidence=0.5),
    ]
    bounds = reconcile(cands, page_count=4)
    assert [(b.start_page, b.end_page) for b in bounds] == [(1, 4)]


def test_reconcile_single_doc():
    bounds = reconcile([BoundaryCandidate("llm", 1, 1.0)], page_count=10)
    assert len(bounds) == 1 and bounds[0].end_page == 10


# ── signals ───────────────────────────────────────────────────────────────────
def test_bookmark_candidates_top_level_only():
    outline = [
        OutlineEntry(title="Doc A", level=0, page_number=1),
        OutlineEntry(title="Sub", level=1, page_number=2),
        OutlineEntry(title="Doc B", level=0, page_number=5),
    ]
    cands = bookmark_candidates(outline)
    assert {c.page for c in cands} == {1, 5}
    assert all(c.confidence == 0.95 for c in cands)


def test_cover_candidates_flag_sparse_exhibit_page():
    pages = [
        _page(1, "x" * 1500),  # dense body
        _page(2, "ANNEXURE - C"),  # sparse + marker → strong cover
    ]
    cands = cover_candidates(pages)
    pages_flagged = {c.page for c in cands}
    assert 2 in pages_flagged


def test_origin_candidates_force_boundary_per_origin():
    doc = _doc(
        [
            _page(1, "email body", origin="email_body"),
            _page(2, "attach p1", origin="attachment:deed.pdf"),
            _page(3, "attach p2", origin="attachment:deed.pdf"),
        ]
    )
    cands = origin_candidates(doc)
    assert {c.page for c in cands} == {1, 2}  # boundary at each origin change
    assert all(c.confidence == 1.0 for c in cands)


# ── helpers ───────────────────────────────────────────────────────────────────
def _page(n, text, origin="primary"):
    return PageText(
        page_number=n,
        text=text,
        char_start=0,
        char_end=len(text),
        extraction_method=ExtractionMethod.NATIVE_TEXT,
        confidence=1.0,
        origin=origin,
        source_page_in_origin=n,
    )


def _doc(pages):
    return NormalizedDocs(
        source_file_id="00000000-0000-0000-0000-000000000000",
        original_filename="f.pdf",
        detected_file_type=FileType.PDF_DIGITAL,
        full_text="",
        pages=pages,
        quality_score=1.0,
        page_count=len(pages),
    )
