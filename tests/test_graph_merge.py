"""Phase 2 party merge: LLM cluster parsing + the PURE resolve/block logic (offline).

The resolver is the risk-critical piece — it must drop anything the LLM returns
that would cause a wrong or malformed merge, since a bad merge poisons every
downstream consumer. These tests hammer that validation.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from lit_agent_studio.agents.graph_builder import merge as m
from lit_agent_studio.agents.graph_builder.schemas import PartyCluster, PartyClustering
from lit_agent_studio.agents.tools.base import ToolError
from lit_agent_studio.agents.tools.gemini import GeminiResult
from lit_agent_studio.config import get_settings


@dataclass
class FakeGemini:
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


def _clustering(**kw) -> PartyClustering:
    return PartyClustering(clusters=[PartyCluster(**kw)])


# ── normalize / blocking ────────────────────────────────────────────────────────
def test_normalize_strips_noise_and_initials():
    assert m.normalize_name("M/s Indian Oil Corporation Ltd.") == "indian oil"
    assert m.normalize_name("Sri R. Sharma") == "sharma"
    assert m.normalize_name("ACME Pvt. Ltd.") == "acme"


def test_normalize_all_noise_falls_back():
    # if every token is noise, don't return empty (keep raw so it still blocks)
    assert m.normalize_name("Ltd") == "ltd"


def test_block_small_is_single_block():
    assert m.block_parties(["A", "B", "C"], max_batch=60) == [[0, 1, 2]]
    assert m.block_parties([], max_batch=60) == []


def test_block_respects_max_batch():
    names = [f"party{i}" for i in range(10)]
    blocks = m.block_parties(names, max_batch=4)
    assert all(len(b) <= 4 for b in blocks)
    # every index present exactly once
    flat = sorted(i for b in blocks for i in b)
    assert flat == list(range(10))


def test_block_groups_shared_first_token():
    names = ["Sharma Traders", "Sharma Sons", "Globex Corp", "Globex Inc"]
    blocks = m.block_parties(names, max_batch=2)
    keyed = {tuple(sorted(b)) for b in blocks}
    assert (0, 1) in keyed and (2, 3) in keyed  # Sharmas together, Globexes together


# ── generic/positional label guardrail ──────────────────────────────────────────
def test_generic_party_labels_detected():
    # bare positional/role references — must be flagged (never coreferenced)
    for label in [
        "1st Respondent", "2nd Respondent", "3rd Petitioner", "Petitioners",
        "the Respondent", "Respondent No. 2", "2nd petitioner", "Applicants",
        "Opposite Party No. 1", "Respondents", "Petitioner", "1st Party",
        "2nd Respondent and others",
    ]:
        assert m.is_generic_party_label(label) is True, label


def test_real_party_names_not_flagged():
    # actual names / specific office titles must NOT be flagged
    for label in [
        "M/s. Rao Constructions", "Sri S. Janardhana Rao",
        "The District Collector, Bangalore District",
        "The Special Tahsildar", "Executive Engineer, Water Resources Division, Raipur",
        "Government of Chhattisgarh", "Corporation Bank", "Registrar of Firms, Karnataka",
        "Mrs. C. Sulochana",
    ]:
        assert m.is_generic_party_label(label) is False, label


# ── resolve_merges: the happy path ──────────────────────────────────────────────
def test_resolve_basic_merge():
    cl = _clustering(members=[1, 2], canonical=2, canonical_name="Acme Pvt Ltd",
                     reason="abbrev", confidence=0.9)
    ops = m.resolve_merges(cl, {1: "id1", 2: "id2"}, 0.75)
    assert len(ops) == 1
    op = ops[0]
    assert op.canonical_id == "id2"
    assert op.loser_ids == ["id1"]
    assert op.canonical_name == "Acme Pvt Ltd"


# ── resolve_merges: defensive rejections (each must DROP the cluster) ────────────
def test_resolve_drops_low_confidence():
    cl = _clustering(members=[1, 2], canonical=1, confidence=0.5)
    assert m.resolve_merges(cl, {1: "a", 2: "b"}, 0.75) == []


def test_resolve_drops_singleton():
    cl = _clustering(members=[1], canonical=1, confidence=0.99)
    assert m.resolve_merges(cl, {1: "a"}, 0.75) == []


def test_resolve_drops_canonical_not_member():
    cl = _clustering(members=[1, 2], canonical=3, confidence=0.99)
    assert m.resolve_merges(cl, {1: "a", 2: "b", 3: "c"}, 0.75) == []


def test_resolve_drops_unknown_index():
    # LLM hallucinated an index not in the block
    cl = _clustering(members=[1, 9], canonical=1, confidence=0.99)
    assert m.resolve_merges(cl, {1: "a", 2: "b"}, 0.75) == []


def test_resolve_dedups_repeated_index():
    cl = _clustering(members=[1, 1, 2], canonical=1, confidence=0.9)
    ops = m.resolve_merges(cl, {1: "a", 2: "b"}, 0.75)
    assert len(ops) == 1
    assert sorted([ops[0].canonical_id, *ops[0].loser_ids]) == ["a", "b"]


def test_resolve_defers_overlapping_clusters():
    # two clusters both claim node index 2 → keep first, defer the second to next pass
    cl = PartyClustering(clusters=[
        PartyCluster(members=[1, 2], canonical=1, confidence=0.9),
        PartyCluster(members=[2, 3], canonical=3, confidence=0.9),
    ])
    ops = m.resolve_merges(cl, {1: "a", 2: "b", 3: "c"}, 0.75)
    assert len(ops) == 1
    assert ops[0].canonical_id == "a"


# ── cluster_parties (LLM boundary) ──────────────────────────────────────────────
def test_cluster_parties_parses():
    views = [{"id": "x", "label": "Acme", "kind": "company", "seen": "Deed"},
             {"id": "y", "label": "Acme Ltd", "kind": "company", "seen": "Letter"}]
    fake = FakeGemini(data={"clusters": [
        {"members": [1, 2], "canonical": 2, "canonical_name": "Acme Ltd",
         "reason": "same", "confidence": 0.9}
    ]})
    out = m.cluster_parties(views, "CASE CONTEXT — x.", fake, get_settings())
    assert len(out.clusters) == 1
    assert out.clusters[0].members == [1, 2]
    # prompt carries the numbered list + case context
    assert "[1] Acme" in fake.last_request.user
    assert "CASE CONTEXT" in fake.last_request.user


def test_cluster_parties_skips_when_under_two():
    fake = FakeGemini(data={"clusters": []})
    out = m.cluster_parties([{"id": "x", "label": "Solo"}], "", fake, get_settings())
    assert out.clusters == []
    assert fake.last_request is None  # no LLM call for <2 nodes


def test_cluster_parties_none_on_tool_error():
    fake = FakeGemini(data={}, raise_exc=ToolError("boom"))
    views = [{"id": "x", "label": "A"}, {"id": "y", "label": "B"}]
    assert m.cluster_parties(views, "", fake, get_settings()).clusters == []


def test_cluster_parties_none_on_malformed():
    fake = FakeGemini(data={"clusters": "not-a-list"})
    views = [{"id": "x", "label": "A"}, {"id": "y", "label": "B"}]
    assert m.cluster_parties(views, "", fake, get_settings()).clusters == []


# ── formatting ──────────────────────────────────────────────────────────────────
def test_format_party_list_is_1_indexed():
    views = [{"label": "Acme", "kind": "company", "seen": "Deed"},
             {"label": "Globex", "kind": None, "seen": ""}]
    text = m.format_party_list(views)
    assert text.startswith("[1] Acme (company) — seen in: Deed")
    assert "[2] Globex (?)" in text
