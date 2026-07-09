"""DB-integration tests for Graph Builder Phase 1 (extraction projection) and
Phase 2 (party merge), run against the real database via the `case_env` fixture.

These cover the paths the offline suite can't: fragment→rows projection, JSONB
defaults, flush-then-edges, party dedup, cause-link resolution, and the merge
apply/convergence logic (including merge-chain flattening).
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from lit_agent_studio.agents.graph_builder import schemas as S
from lit_agent_studio.agents.graph_builder.agent import GraphBuilderAgent, PartyMergeAgent
from lit_agent_studio.agents.graph_builder.merge import MergeOp, apply_merges
from lit_agent_studio.db.models import GraphEdge, GraphNode
from lit_agent_studio.db.session import session_scope


def _nodes(case_id):
    with session_scope() as s:
        return s.scalars(select(GraphNode).where(GraphNode.case_id == case_id)).all()


def _edges(case_id):
    with session_scope() as s:
        return s.scalars(select(GraphEdge).where(GraphEdge.case_id == case_id)).all()


def _mk_party(case_id, seg_id, file_id, label, kind="company"):
    with session_scope() as s:
        n = GraphNode(
            case_id=case_id, node_type=S.NODE_PARTY, label=label,
            attributes={"kind": kind}, confidence=0.9,
            source_segment_id=seg_id, source_file_id=file_id, source_pages=[1],
        )
        s.add(n)
        s.flush()
        return n.id


# ══ Phase 1 — fragment → rows projection ═══════════════════════════════════════
def test_insert_fragment_projection(case_env):
    frag = S.GraphFragment(
        parties=[
            S.FParty(name="Acme Ltd", kind="company"),
            S.FParty(name="Acme Ltd", kind="company"),  # dup → deduped within fragment
        ],
        obligations=[S.FObligation(
            obligor="Acme Ltd", obligee="Globex", kind="duty",
            description="pay for works", amount="Rs 5,00,000", confidence=0.8,
        )],
        events=[
            S.FEvent(ref="e1", description="contract signed", confidence=0.9),
            S.FEvent(ref="e2", description="breach", confidence=0.5),
        ],
        cause_links=[S.FCause(cause="e1", effect="e2")],
    )
    agent = GraphBuilderAgent({"gemini": object()})
    with session_scope() as s:
        n_nodes, n_edges = agent._insert_fragment(s, case_env.ctx, case_env.seg, frag, 0.9)

    nodes = _nodes(case_env.case_id)
    by_type: dict[str, list] = {}
    for n in nodes:
        by_type.setdefault(n.node_type, []).append(n)

    # 1 document + 2 parties (Acme deduped, Globex from obligee) + 1 obligation + 2 events
    assert len(by_type[S.NODE_DOCUMENT]) == 1
    assert len(by_type[S.NODE_PARTY]) == 2
    assert len(by_type[S.NODE_OBLIGATION]) == 1
    assert len(by_type[S.NODE_EVENT]) == 2
    assert n_nodes == 6

    # confidence propagation: seg_conf × extraction confidence
    obligation = by_type[S.NODE_OBLIGATION][0]
    assert obligation.confidence == round(0.9 * 0.8, 4)
    breach = next(n for n in by_type[S.NODE_EVENT] if n.label == "breach")
    assert breach.confidence == round(0.9 * 0.5, 4)

    # JSONB defaults populated (never NULL) — the path offline tests never exercised
    assert obligation.attributes.get("amount") == "Rs 5,00,000"
    assert obligation.alignment == {}

    edges = _edges(case_env.case_id)
    etypes = [e.edge_type for e in edges]
    assert etypes.count(S.EDGE_DERIVED_FROM) == 5  # obligation + 2 events + 2 parties → doc
    assert etypes.count(S.EDGE_INVOLVES) == 2       # obligation → obligor, obligee
    assert etypes.count(S.EDGE_CAUSE_EFFECT) == 1   # e1 → e2
    assert n_edges == 8

    roles = {e.attributes.get("role") for e in edges if e.edge_type == S.EDGE_INVOLVES}
    assert roles == {"obligor", "obligee"}


def test_positional_label_party_not_created(case_env):
    """Extraction-side guardrail: a bare positional label is never turned into a
    party node (deterministic — holds even if the LLM emits it)."""
    frag = S.GraphFragment(parties=[
        S.FParty(name="Real Corp", kind="company"),
        S.FParty(name="2nd Respondent"),
        S.FParty(name="Petitioners"),
    ])
    agent = GraphBuilderAgent({"gemini": object()})
    with session_scope() as s:
        agent._insert_fragment(s, case_env.ctx, case_env.seg, frag, 1.0)

    parties = [n.label for n in _nodes(case_env.case_id) if n.node_type == S.NODE_PARTY]
    assert parties == ["Real Corp"]  # positional labels dropped


def test_event_actors_get_involves_edges(case_env):
    """O4: an event links to the parties involved, reusing the fragment's party node."""
    frag = S.GraphFragment(
        parties=[S.FParty(name="Acme Ltd", kind="company")],
        events=[S.FEvent(
            ref="e1", description="Acme terminated the contract",
            actors=["Acme Ltd"], confidence=1.0,
        )],
    )
    agent = GraphBuilderAgent({"gemini": object()})
    with session_scope() as s:
        agent._insert_fragment(s, case_env.ctx, case_env.seg, frag, 1.0)

    involves = [e for e in _edges(case_env.case_id) if e.edge_type == S.EDGE_INVOLVES]
    assert len(involves) == 1
    assert involves[0].attributes.get("role") == "participant"
    # actor reused the existing Acme party node (dedup within fragment) — not a 2nd node
    parties = [n for n in _nodes(case_env.case_id) if n.node_type == S.NODE_PARTY]
    assert len(parties) == 1


def test_run_extracts_then_resumes(case_env, monkeypatch):
    """Full _run: extract → checkpoint → snapshot, and a second run is a no-op."""
    from lit_agent_studio.agents.graph_builder import extract as extract_mod

    frag = S.GraphFragment(parties=[S.FParty(name="Solo Corp", kind="company")])
    monkeypatch.setattr(
        extract_mod, "extract_fragment",
        lambda *a, **k: extract_mod.ExtractResult(status="ok", fragment=frag),
    )

    agent = GraphBuilderAgent({"gemini": object()})
    monkeypatch.setattr(agent, "_segments", lambda cid: [case_env.seg])
    monkeypatch.setattr(
        agent, "_preload_docs",
        lambda ctx, ids: {case_env.seg["source_file_id"]: {1: ("text", 0.9), 2: ("t2", 0.8)}},
    )

    r1 = agent.run(case_env.ctx)
    assert r1.stats["segments_extracted"] == 1
    assert r1.produced_artifact_ids  # snapshot saved
    assert any(n.label == "Solo Corp" for n in _nodes(case_env.case_id))

    before = len(_nodes(case_env.case_id))
    r2 = agent.run(case_env.ctx)  # segment already checkpointed → nothing pending
    assert r2.stats["segments_pending"] == 0
    assert len(_nodes(case_env.case_id)) == before  # no duplicate insert on resume


def test_large_segment_is_windowed_not_dropped(case_env, monkeypatch):
    """A segment bigger than one window is processed IN PARTS and merged — every part
    is read (nothing dropped), and the fragments combine into the graph."""
    from lit_agent_studio.agents.graph_builder import extract as extract_mod

    monkeypatch.setattr(case_env.ctx.settings, "graph_extract_max_chars", 150)
    calls = {"n": 0}

    def fake_extract(text, *a, **k):
        calls["n"] += 1
        return extract_mod.ExtractResult(
            status="ok", fragment=S.GraphFragment(parties=[S.FParty(name=f"Party{calls['n']}")]))

    monkeypatch.setattr(extract_mod, "extract_fragment", fake_extract)
    agent = GraphBuilderAgent({"gemini": object()})
    monkeypatch.setattr(agent, "_segments", lambda cid: [case_env.seg])
    # two ~100-char pages → 200 chars > cap 150 → windowed
    monkeypatch.setattr(
        agent, "_preload_docs",
        lambda ctx, ids: {
            case_env.seg["source_file_id"]: {1: ("A" * 100, 1.0), 2: ("B" * 100, 1.0)}
        },
    )
    r = agent.run(case_env.ctx)
    assert r.stats["segments_extracted"] == 1
    assert calls["n"] >= 2  # multiple windows → multiple extraction calls
    labels = {n.label for n in _nodes(case_env.case_id) if n.node_type == S.NODE_PARTY}
    assert {"Party1", "Party2"} <= labels  # facts from BOTH windows landed in the graph


def test_transient_failure_is_retried_then_surfaced(case_env, monkeypatch):
    """O1: a failing segment is NOT marked done — it's retried across runs, then
    surfaced as a snapshot warning once retries are exhausted (never silently lost)."""
    from lit_agent_studio.agents.graph_builder import extract as extract_mod

    monkeypatch.setattr(
        extract_mod, "extract_fragment",
        lambda *a, **k: extract_mod.ExtractResult(status="error", detail="429 quota"),
    )
    monkeypatch.setattr(case_env.ctx.settings, "graph_extract_max_attempts", 2)

    agent = GraphBuilderAgent({"gemini": object()})
    monkeypatch.setattr(agent, "_segments", lambda cid: [case_env.seg])
    monkeypatch.setattr(
        agent, "_preload_docs",
        lambda ctx, ids: {case_env.seg["source_file_id"]: {1: ("t", 0.9)}},
    )

    r1 = agent.run(case_env.ctx)              # attempt 1 → fail, still pending
    assert r1.stats["segments_failed"] == 1
    assert not any(n.label for n in _nodes(case_env.case_id))  # nothing inserted

    r2 = agent.run(case_env.ctx)              # attempt 2 → fail, now exhausted
    assert r2.stats["segments_failed"] == 1

    r3 = agent.run(case_env.ctx)              # exhausted → not retried
    assert r3.stats["segments_pending"] == 0
    assert r3.stats["segments_exhausted"] == 1

    # the failure is surfaced on the DisputeGraph for the lawyer, not dropped
    from lit_agent_studio.agents.graph_builder.schemas import DisputeGraph
    with session_scope() as s:
        graph = case_env.ctx.artifacts.get_current(
            s, case_id=case_env.case_id, artifact_type="DisputeGraph", model_cls=DisputeGraph,
        )
    assert graph is not None
    assert any("manual review" in w for w in graph.warnings)


def test_recovers_after_transient_failure(case_env, monkeypatch):
    """A segment that fails once then succeeds is extracted normally (no leftover)."""
    from lit_agent_studio.agents.graph_builder import extract as extract_mod

    calls = {"n": 0}

    def flaky(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            return extract_mod.ExtractResult(status="error", detail="boom")
        return extract_mod.ExtractResult(
            status="ok", fragment=S.GraphFragment(parties=[S.FParty(name="Recovered Co")]),
        )

    monkeypatch.setattr(extract_mod, "extract_fragment", flaky)
    agent = GraphBuilderAgent({"gemini": object()})
    monkeypatch.setattr(agent, "_segments", lambda cid: [case_env.seg])
    monkeypatch.setattr(
        agent, "_preload_docs",
        lambda ctx, ids: {case_env.seg["source_file_id"]: {1: ("t", 0.9)}},
    )

    agent.run(case_env.ctx)                    # fails
    r2 = agent.run(case_env.ctx)               # retries → succeeds
    assert r2.stats["segments_extracted"] == 1
    assert any(n.label == "Recovered Co" for n in _nodes(case_env.case_id))


def test_unreadable_segment_is_flagged_not_extracted(case_env, monkeypatch):
    """O5: a segment with no extractable text is flagged for the lawyer (terminal,
    not retried), never inserted, and never sent to Gemini."""
    from lit_agent_studio.agents.graph_builder import extract as extract_mod

    called = {"n": 0}

    def spy(*a, **k):
        called["n"] += 1
        return extract_mod.ExtractResult(status="ok", fragment=S.GraphFragment())

    monkeypatch.setattr(extract_mod, "extract_fragment", spy)
    agent = GraphBuilderAgent({"gemini": object()})
    monkeypatch.setattr(agent, "_segments", lambda cid: [case_env.seg])
    # pages present but blank text → unreadable
    monkeypatch.setattr(
        agent, "_preload_docs",
        lambda ctx, ids: {case_env.seg["source_file_id"]: {1: ("   ", 0.2), 2: ("", 0.1)}},
    )

    r1 = agent.run(case_env.ctx)
    assert r1.stats["segments_unreadable"] == 1
    assert r1.stats["segments_extracted"] == 0
    assert called["n"] == 0                     # Gemini never called on empty text
    assert _nodes(case_env.case_id) == []       # nothing inserted

    r2 = agent.run(case_env.ctx)                # terminal → not retried
    assert r2.stats["segments_pending"] == 0

    from lit_agent_studio.agents.graph_builder.schemas import DisputeGraph
    with session_scope() as s:
        graph = case_env.ctx.artifacts.get_current(
            s, case_id=case_env.case_id, artifact_type="DisputeGraph", model_cls=DisputeGraph,
        )
    assert any("no extractable text" in w.lower() for w in graph.warnings)


def test_insert_and_checkpoint_are_atomic(case_env, monkeypatch):
    """O2: if the checkpoint write fails after the rows are added, the whole
    transaction rolls back — no orphan nodes, segment stays pending (no dup on rerun)."""
    from lit_agent_studio.agents.graph_builder import extract as extract_mod

    frag = S.GraphFragment(parties=[S.FParty(name="Ghost Co")])
    monkeypatch.setattr(
        extract_mod, "extract_fragment",
        lambda *a, **k: extract_mod.ExtractResult(status="ok", fragment=frag),
    )
    agent = GraphBuilderAgent({"gemini": object()})
    monkeypatch.setattr(agent, "_segments", lambda cid: [case_env.seg])
    monkeypatch.setattr(
        agent, "_preload_docs",
        lambda ctx, ids: {case_env.seg["source_file_id"]: {1: ("t", 0.9)}},
    )

    # crash exactly between the row insert and the checkpoint mark (same transaction)
    def boom(*a, **k):
        raise RuntimeError("crash between insert and checkpoint")

    monkeypatch.setattr(agent._cp, "update", boom)
    with pytest.raises(RuntimeError):
        agent.run(case_env.ctx)

    # rolled back: no nodes committed, and the segment was never marked extracted
    assert _nodes(case_env.case_id) == []
    from lit_agent_studio.checkpoints import CheckpointStore
    with session_scope() as s:
        data = CheckpointStore("graph_builder").read(s, case_id=case_env.case_id)
    assert case_env.seg["id"] not in data.get("extracted_segments", {})


# ══ Phase 2 — party merge apply / convergence ══════════════════════════════════
def test_apply_merges_sets_pointer_and_coref_edge(case_env):
    a = _mk_party(case_env.case_id, case_env.seg_id, case_env.file_id, "Acme")
    b = _mk_party(case_env.case_id, case_env.seg_id, case_env.file_id, "Acme Ltd")

    op = MergeOp(canonical_id=str(a), loser_ids=[str(b)],
                 canonical_name="Acme Ltd", reason="abbrev", confidence=0.9)
    with session_scope() as s:
        n_merged, n_edges = apply_merges(s, case_env.case_id, op and [op])
    assert (n_merged, n_edges) == (1, 1)

    with session_scope() as s:
        canonical = s.get(GraphNode, a)
        loser = s.get(GraphNode, b)
        assert canonical.merged_into_id is None
        assert loser.merged_into_id == a
        assert canonical.attributes.get("canonical_name") == "Acme Ltd"
    coref = [e for e in _edges(case_env.case_id) if e.edge_type == S.EDGE_COREFERENCE]
    assert len(coref) == 1
    assert coref[0].source_node_id == b and coref[0].target_node_id == a


def test_merge_agent_converges_and_flattens_chain(case_env):
    """Two passes: B→A (pass 1), then A→C (pass 2). B must end up pointing at the
    TRUE canonical C, not the intermediate A (merge-chain flattening)."""
    a = _mk_party(case_env.case_id, case_env.seg_id, case_env.file_id, "Bharat A")
    b = _mk_party(case_env.case_id, case_env.seg_id, case_env.file_id, "Bharat B")
    c = _mk_party(case_env.case_id, case_env.seg_id, case_env.file_id, "Bharat C")

    # pass 1 active order [A,B,C]: merge idx1(A)+idx2(B), canonical A
    # pass 2 active order [A,C]:   merge idx1(A)+idx2(C), canonical C
    from tests.conftest import FakeGemini

    fake = FakeGemini(responses=[
        {"clusters": [{"members": [1, 2], "canonical": 1, "canonical_name": "Bharat",
                       "reason": "same", "confidence": 0.95}]},
        {"clusters": [{"members": [1, 2], "canonical": 2, "canonical_name": "Bharat",
                       "reason": "same", "confidence": 0.95}]},
    ])
    agent = PartyMergeAgent({"gemini": fake})
    result = agent.run(case_env.ctx)

    assert result.stats["nodes_merged"] == 2
    with session_scope() as s:
        na, nb, nc = s.get(GraphNode, a), s.get(GraphNode, b), s.get(GraphNode, c)
    assert nc.merged_into_id is None          # C is the surviving canonical
    assert na.merged_into_id == c             # A folded into C
    assert nb.merged_into_id == c             # B flattened to C (NOT left pointing at A)


def test_generic_label_party_excluded_from_merge(case_env):
    """Guardrail: a bare positional label ("1st Respondent") is never coreferenced —
    it's filtered out before clustering, so it stays standalone even if the two real
    duplicates around it get merged."""
    a = _mk_party(case_env.case_id, case_env.seg_id, case_env.file_id, "Acme")
    b = _mk_party(case_env.case_id, case_env.seg_id, case_env.file_id, "Acme Ltd")
    g = _mk_party(case_env.case_id, case_env.seg_id, case_env.file_id, "1st Respondent")
    from tests.conftest import FakeGemini

    # only the 2 real names reach the LLM (indices 1,2); the generic label is excluded
    fake = FakeGemini(data={"clusters": [
        {"members": [1, 2], "canonical": 1, "confidence": 0.95}]})
    PartyMergeAgent({"gemini": fake}).run(case_env.ctx)

    with session_scope() as s:
        assert s.get(GraphNode, b).merged_into_id == a   # real dup merged
        assert s.get(GraphNode, g).merged_into_id is None  # positional label untouched


def test_merge_idempotent_and_precision(case_env):
    a = _mk_party(case_env.case_id, case_env.seg_id, case_env.file_id, "Zeta One")
    b = _mk_party(case_env.case_id, case_env.seg_id, case_env.file_id, "Zeta Two")
    from tests.conftest import FakeGemini

    # low confidence → below threshold → NO merge (precision over recall)
    low = PartyMergeAgent({"gemini": FakeGemini(data={"clusters": [
        {"members": [1, 2], "canonical": 1, "confidence": 0.4}]})})
    low.run(case_env.ctx)
    with session_scope() as s:
        assert s.get(GraphNode, a).merged_into_id is None
        assert s.get(GraphNode, b).merged_into_id is None

    # confident merge, then a re-run finds nothing new to merge (idempotent)
    hi_data = {"clusters": [{"members": [1, 2], "canonical": 1, "confidence": 0.95}]}
    PartyMergeAgent({"gemini": FakeGemini(data=hi_data)}).run(case_env.ctx)
    merged_after_first = sum(1 for n in _nodes(case_env.case_id) if n.merged_into_id)
    assert merged_after_first == 1

    rerun = PartyMergeAgent({"gemini": FakeGemini(data={"clusters": []})}).run(case_env.ctx)
    assert rerun.stats["nodes_merged"] == 0
