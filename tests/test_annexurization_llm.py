"""Wave-2 Annexurization logic with a fake Gemini tool (no cloud, no DB)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from lit_agent_studio.agents.annexurization import detect as detect_mod
from lit_agent_studio.agents.annexurization import enrich as enrich_mod
from lit_agent_studio.agents.annexurization.agent import _segment_languages, _seq_label
from lit_agent_studio.agents.annexurization.prompts import load_prompt, render
from lit_agent_studio.agents.annexurization.taxonomy import get_taxonomy
from lit_agent_studio.agents.normalizer.schemas import (
    ExtractionMethod,
    LanguageShare,
    PageText,
)
from lit_agent_studio.agents.tools.gemini import GeminiResult
from lit_agent_studio.config import get_settings


@dataclass
class FakeGemini:
    """Stub GeminiTool: returns canned data and records the last request."""

    data: dict
    last_request: Any = None
    requests: list = field(default_factory=list)

    def run(self, request):  # noqa: ANN001
        self.last_request = request
        self.requests.append(request)
        return GeminiResult(text="", data=self.data)


def _page(n, text, conf=1.0, image_uri=None):
    return PageText(
        page_number=n, text=text, char_start=0, char_end=len(text),
        extraction_method=ExtractionMethod.OCR, confidence=conf,
        languages=[LanguageShare(language="en", share=1.0)], image_uri=image_uri,
    )


# ── window layout ─────────────────────────────────────────────────────────────
def test_build_windows_tiles_with_context():
    windows = detect_mod.build_windows(list(range(1, 11)), window=4, context=2)
    assert [w.decide_pages for w in windows] == [[1, 2, 3, 4], [5, 6, 7, 8], [9, 10]]
    assert windows[0].context_pages == []  # nothing before page 1
    assert windows[1].context_pages == [3, 4]  # 2 pages of lead-in


def test_is_weak():
    assert detect_mod.is_weak(_page(1, "x" * 5, conf=0.9), 0.5, 40) is True  # too short
    assert detect_mod.is_weak(_page(1, "x" * 100, conf=0.3), 0.5, 40) is True  # low conf
    assert detect_mod.is_weak(_page(1, "x" * 100, conf=0.9), 0.5, 40) is False


# ── votes → candidates ────────────────────────────────────────────────────────
def test_votes_to_candidates_dedup_and_force_page1():
    votes = [
        {"page": 5, "doc_type": "Affidavit", "annexure_id": "", "confidence": 0.7},
        {"page": 5, "doc_type": "Affidavit", "annexure_id": "A", "confidence": 0.9},
        {"page": 8, "doc_type": "Letter", "confidence": 0.8},
    ]
    cands = detect_mod.votes_to_candidates(votes)
    by_page = {c.page: c for c in cands}
    assert 1 in by_page and by_page[1].confidence == 1.0  # forced
    assert by_page[5].confidence == 0.9  # highest kept
    assert by_page[5].title == "Affidavit A"


# ── detect_window: filtering + image escalation ───────────────────────────────
def test_detect_window_filters_to_decide_and_escalates_weak():
    pages = {
        3: _page(3, "ctx", conf=0.9),
        4: _page(4, "good page text here", conf=0.95),
        5: _page(5, "x", conf=0.2, image_uri="gs://b/p5.png"),  # weak → escalate
    }
    window = detect_mod.Window(index=1, decide_pages=[4, 5], context_pages=[3])
    fake = FakeGemini(data={"starts": [
        {"page": 3, "confidence": 0.9},   # CONTEXT page — must be dropped
        {"page": 4, "confidence": 0.8},   # valid DECIDE
        {"page": 99, "confidence": 0.9},  # out of range — dropped
    ]})
    loaded = {}

    def loader(pn):
        loaded[pn] = True
        return b"PNGDATA" if pn == 5 else None

    votes = detect_mod.detect_window(window, pages, fake, get_settings(), loader)
    assert [v["page"] for v in votes] == [4]  # only the in-range DECIDE vote
    assert len(fake.last_request.images) == 1  # the weak page 5 image attached
    assert loaded.get(5) is True


# ── enrichment ────────────────────────────────────────────────────────────────
def test_sample_pages_head_and_tail():
    # 20-page segment, max 15 (12 head + 3 tail)
    pages = enrich_mod.sample_pages(1, 20, max_pages=15, tail_pages=3)
    assert pages == list(range(1, 13)) + [18, 19, 20]


def test_sample_pages_short_segment_untouched():
    assert enrich_mod.sample_pages(1, 5, 15, 3) == [1, 2, 3, 4, 5]


def test_enrich_segment_parses_and_flags_standalone():
    pages = {1: _page(1, "Bank Guarantee No. 5 valid till 2020")}
    fake = FakeGemini(data={
        "short_descriptive_name": "Bank Guarantee No. 5",
        "summary": {"one_line": "A guarantee.", "paragraph": "Bank guarantee no 5."},
        "file_category": {
            "category": "contracts_and_instruments",
            "sub_category": "guarantee",
            "confidence": 0.9,
        },
        "standalone": {
            "is_standalone_legal_item": True,
            "kind": "bank_guarantee",
            "status": "expired",
        },
    })
    extracted = enrich_mod.enrich_segment(1, 1, pages, fake, get_settings(), get_taxonomy())
    assert extracted is not None
    assert extracted.standalone.is_standalone_legal_item is True
    assert extracted.standalone.kind == "bank_guarantee"
    cat, sub, conf = enrich_mod.validated_classification(extracted, get_taxonomy())
    assert (cat, sub) == ("contracts_and_instruments", "guarantee")


def test_validated_classification_drops_invalid_pair():
    from lit_agent_studio.agents.annexurization.schemas import Extracted, FileCategory

    bad = Extracted(file_category=FileCategory(category="pleadings", sub_category="invoice"))
    assert enrich_mod.validated_classification(bad, get_taxonomy()) == (None, None, None)


# ── small helpers ─────────────────────────────────────────────────────────────
def test_seq_label_spreadsheet_style():
    assert _seq_label(0) == "A"
    assert _seq_label(25) == "Z"
    assert _seq_label(26) == "AA"


def test_segment_languages_weighted():
    pages = {
        1: PageText(page_number=1, text="x" * 100, char_start=0, char_end=100,
                    extraction_method=ExtractionMethod.OCR, confidence=1.0,
                    languages=[LanguageShare(language="en", share=1.0)]),
        2: PageText(page_number=2, text="y" * 100, char_start=0, char_end=100,
                    extraction_method=ExtractionMethod.OCR, confidence=1.0,
                    languages=[LanguageShare(language="hi", share=1.0)]),
    }
    langs = _segment_languages(1, 2, pages)
    shares = {ls.language: ls.share for ls in langs}
    assert round(shares["en"], 1) == 0.5 and round(shares["hi"], 1) == 0.5


def test_prompt_render_substitutes():
    assert render("Hello {{ name }}", name="World") == "Hello World"
    assert "DECIDE" in load_prompt("detect")["system"]


def test_detect_window_injects_case_context():
    pages = {1: _page(1, "some page", conf=0.95)}
    window = detect_mod.Window(index=0, decide_pages=[1], context_pages=[])
    fake = FakeGemini(data={"starts": []})
    detect_mod.detect_window(
        window, pages, fake, get_settings(), None,
        "CASE CONTEXT — Matter type: Property dispute.",
    )
    assert "CASE CONTEXT" in fake.last_request.user
    assert "Property dispute" in fake.last_request.user


def test_enrich_segment_injects_case_context():
    pages = {1: _page(1, "Sale deed for Survey No. 45")}
    fake = FakeGemini(data={"short_descriptive_name": "x"})
    enrich_mod.enrich_segment(
        1, 1, pages, fake, get_settings(), get_taxonomy(), None,
        "CASE CONTEXT — Parties: Acme vs Globex.",
    )
    assert "CASE CONTEXT" in fake.last_request.user
    assert "Acme vs Globex" in fake.last_request.user
