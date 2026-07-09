"""Graph Builder Phase 1: per-segment extraction + fragment parsing (offline)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from lit_agent_studio.agents.graph_builder import extract as extract_mod
from lit_agent_studio.agents.graph_builder import schemas as S
from lit_agent_studio.agents.graph_builder.agent import GraphBuilderAgent
from lit_agent_studio.agents.graph_builder.prompts import load_prompt, render
from lit_agent_studio.agents.tools.base import ToolError
from lit_agent_studio.agents.tools.gemini import GeminiResult
from lit_agent_studio.artifacts.base import resolve_artifact_model
from lit_agent_studio.config import get_settings


@dataclass
class FakeGemini:
    """Stub GeminiTool: returns canned data (or raises) and records requests."""

    data: dict
    raise_exc: Exception | None = None
    last_request: Any = None
    requests: list = field(default_factory=list)

    def run(self, request):  # noqa: ANN001
        self.last_request = request
        self.requests.append(request)
        if self.raise_exc is not None:
            raise self.raise_exc
        return GeminiResult(text="", data=self.data)


_FRAGMENT = {
    "parties": [
        {"name": "Acme Pvt Ltd", "kind": "company"},
        {"name": "Globex Corp", "kind": "company"},
    ],
    "obligations": [
        {
            "obligor": "Acme Pvt Ltd", "obligee": "Globex Corp", "kind": "duty",
            "description": "Pay for works", "amount": "Rs 10,00,000", "confidence": 0.8,
        }
    ],
    "events": [
        {"ref": "e1", "description": "Contract signed", "date_iso": "2020-01-01",
         "confidence": 0.9},
        {"ref": "e2", "description": "Default", "date_iso": "2020-06-01", "confidence": 0.7},
    ],
    "cause_links": [{"cause": "e1", "effect": "e2"}],
}


# ── artifact registry ───────────────────────────────────────────────────────────
def test_dispute_graph_registered():
    assert resolve_artifact_model("DisputeGraph") is S.DisputeGraph


# ── extract_fragment ────────────────────────────────────────────────────────────
def test_extract_fragment_parses():
    fake = FakeGemini(data=_FRAGMENT)
    res = extract_mod.extract_fragment("body text", "doc ctx", "case ctx", fake, get_settings())
    assert res.status == "ok"
    frag = res.fragment
    assert {p.name for p in frag.parties} == {"Acme Pvt Ltd", "Globex Corp"}
    assert frag.obligations[0].amount == "Rs 10,00,000"
    assert [e.ref for e in frag.events] == ["e1", "e2"]
    assert frag.cause_links[0].cause == "e1"


def test_extract_fragment_injects_context_and_truncates():
    settings = get_settings()
    fake = FakeGemini(data={"parties": []})
    long_text = "z" * (settings.graph_extract_max_chars + 5000)
    extract_mod.extract_fragment(
        long_text, "Sale Deed (property/deed)", "CASE CONTEXT — Parties: A vs B.", fake, settings
    )
    user = fake.last_request.user
    assert "CASE CONTEXT" in user
    assert "Sale Deed" in user
    # truncated to the cap (context strings add a little, but body is bounded)
    assert user.count("z") == settings.graph_extract_max_chars


def test_extract_fragment_error_on_tool_error():
    # a ToolError (transient, after Gemini's own retries) → status "error", retryable
    fake = FakeGemini(data={}, raise_exc=ToolError("boom"))
    res = extract_mod.extract_fragment("t", "d", "c", fake, get_settings())
    assert res.status == "error"
    assert res.fragment is None


def test_extract_fragment_malformed_status():
    # events must be a list; a string is malformed → status "malformed", not dropped as ok
    fake = FakeGemini(data={"events": "not-a-list"})
    res = extract_mod.extract_fragment("t", "d", "c", fake, get_settings())
    assert res.status == "malformed"
    assert res.fragment is None


# ── static helpers ──────────────────────────────────────────────────────────────
def test_segment_text_concat_and_mean_confidence():
    page_map = {1: ("alpha", 0.9), 2: ("beta", 0.7), 3: ("gamma", 0.8)}
    text, conf = GraphBuilderAgent._segment_text(page_map, 1, 3)
    assert text == "alpha\n\nbeta\n\ngamma"
    assert conf == 0.8  # mean of 0.9/0.7/0.8


def test_segment_text_skips_missing_pages():
    page_map = {1: ("only", 0.5)}
    text, conf = GraphBuilderAgent._segment_text(page_map, 1, 4)
    assert text == "only"
    assert conf == 0.5


def test_segment_windows_page_aligned_with_overlap():
    # 4 pages of ~100 chars; cap 250 → windows break on page boundaries, 1-page overlap
    pm = {1: ("A" * 100, 1.0), 2: ("B" * 100, 1.0), 3: ("C" * 100, 1.0), 4: ("D" * 100, 1.0)}
    windows = GraphBuilderAgent._segment_windows(pm, 1, 4, cap=250, overlap_pages=1)
    assert len(windows) > 1
    # every page's text appears in at least one window (nothing dropped)
    joined = " ".join(windows)
    for ch in ("A" * 100, "B" * 100, "C" * 100, "D" * 100):
        assert ch in joined
    # overlap: consecutive windows share a page
    assert any(w1.endswith(w2[: w2.find("\n\n")]) or w2.startswith(w1.split("\n\n")[-1])
               for w1, w2 in zip(windows, windows[1:]))


def test_segment_windows_small_is_single_window():
    pm = {1: ("short", 1.0), 2: ("text", 1.0)}
    assert GraphBuilderAgent._segment_windows(pm, 1, 2, cap=10000) == ["short\n\ntext"]


def test_merge_fragments_namespaces_refs_and_concats():
    f1 = S.GraphFragment(
        parties=[S.FParty(name="A")],
        events=[S.FEvent(ref="e1", description="signed")],
        cause_links=[S.FCause(cause="e1", effect="e1")],
    )
    f2 = S.GraphFragment(
        parties=[S.FParty(name="B")],
        events=[S.FEvent(ref="e1", description="breached")],  # same local ref as f1
    )
    merged = extract_mod.merge_fragments([f1, f2])
    assert {p.name for p in merged.parties} == {"A", "B"}
    # refs namespaced per window so they don't collide
    assert {e.ref for e in merged.events} == {"w0:e1", "w1:e1"}
    assert merged.cause_links[0].cause == "w0:e1"


def test_merge_fragments_single_is_identity():
    f = S.GraphFragment(parties=[S.FParty(name="Solo")])
    assert extract_mod.merge_fragments([f]) is f


def test_segment_text_empty_is_zero_confidence():
    # a segment with no readable pages is the LEAST trustworthy, not the most
    text, conf = GraphBuilderAgent._segment_text({}, 1, 2)
    assert text == ""
    assert conf == 0.0


def test_doc_context_formats():
    seg = {"label": "Sale Deed", "category": "property", "sub_category": "deed",
           "summary": "transfer of Survey 45"}
    ctx = GraphBuilderAgent._doc_context(seg)
    assert "Sale Deed" in ctx and "property/deed" in ctx and "Survey 45" in ctx


def test_doc_context_minimal():
    seg = {"label": None, "category": None, "sub_category": None, "summary": None}
    assert GraphBuilderAgent._doc_context(seg) == "Document"


# ── prompt ──────────────────────────────────────────────────────────────────────
def test_extract_prompt_renders():
    assert render("Hi {{ x }}", x="there") == "Hi there"
    prompt = load_prompt("extract")
    assert "system" in prompt and "user" in prompt


# ── open registry ───────────────────────────────────────────────────────────────
def test_node_edge_type_constants():
    assert S.NODE_PARTY == "party"
    assert S.EDGE_DERIVED_FROM == "derived_from"
    assert S.EDGE_CAUSE_EFFECT == "cause_effect"


def test_dispute_graph_snapshot_shape():
    graph = S.DisputeGraph(
        nodes=[S.GraphNodeModel(id="n1", node_type="party", label="Acme")],
        edges=[S.GraphEdgeModel(id="e1", edge_type="derived_from", source="n1", target="n2")],
        node_count=1, edge_count=1, segment_count=1,
    )
    assert graph.artifact_type == "DisputeGraph"
    dumped = graph.model_dump(mode="json")
    assert dumped["nodes"][0]["label"] == "Acme"


def test_node_confidence_bounded():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        S.GraphNodeModel(id="x", node_type="party", label="y", confidence=2.0)
