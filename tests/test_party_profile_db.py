"""Party Profile against the real DB: canonical iteration + O6 evidence union +
resumable snapshot. Skips automatically when the DB is unreachable."""

from __future__ import annotations

from lit_agent_studio.agents.graph_builder import schemas as GS
from lit_agent_studio.agents.party_profile import profile as profile_mod
from lit_agent_studio.agents.party_profile import schemas as S
from lit_agent_studio.agents.party_profile.agent import PartyProfileAgent
from lit_agent_studio.db.models import GraphEdge, GraphNode
from lit_agent_studio.db.session import session_scope


def _mk_node(case_id, seg_id, file_id, node_type, label, merged_into=None):
    with session_scope() as s:
        n = GraphNode(
            case_id=case_id, node_type=node_type, label=label, attributes={},
            confidence=0.9, source_segment_id=seg_id, source_file_id=file_id,
            source_pages=[1], merged_into_id=merged_into,
        )
        s.add(n)
        s.flush()
        return n.id


def _profiles(case_env):
    with session_scope() as s:
        return case_env.ctx.artifacts.get_current(
            s, case_id=case_env.case_id, artifact_type="PartyProfiles",
            model_cls=S.PartyProfiles,
        )


def test_profile_run_canonical_only_with_aliases(case_env, monkeypatch):
    """One canonical party with a merged alias → exactly one profile, aliases attached,
    and a second run is a no-op (resumable)."""
    canon = _mk_node(case_env.case_id, case_env.seg_id, case_env.file_id, GS.NODE_PARTY, "Acme Ltd")
    _mk_node(case_env.case_id, case_env.seg_id, case_env.file_id, GS.NODE_PARTY, "Acme",
             merged_into=canon)

    monkeypatch.setattr(
        profile_mod, "profile_party",
        lambda *a, **k: profile_mod.ProfileResult(
            status="ok", profile=S.FProfile(entity_type="company", confidence=0.9)),
    )
    agent = PartyProfileAgent({"gemini": object()})
    r1 = agent.run(case_env.ctx)
    assert r1.stats["parties_total"] == 1  # only the canonical, not the alias
    assert r1.stats["parties_profiled"] == 1

    profs = _profiles(case_env)
    assert profs.party_count == 1
    p = profs.profiles[0]
    assert p.name == "Acme Ltd" and p.aliases == ["Acme"] and p.entity_type == "company"

    r2 = agent.run(case_env.ctx)  # already profiled → nothing pending
    assert r2.stats["parties_pending"] == 0


def test_positional_label_party_not_profiled(case_env, monkeypatch):
    """Defensive: a canonical node that is a bare positional label is never profiled
    (protects graphs extracted before the extraction-side filter existed)."""
    _mk_node(case_env.case_id, case_env.seg_id, case_env.file_id, GS.NODE_PARTY, "Real Corp")
    _mk_node(case_env.case_id, case_env.seg_id, case_env.file_id, GS.NODE_PARTY, "2nd Respondent")

    monkeypatch.setattr(
        profile_mod, "profile_party",
        lambda *a, **k: profile_mod.ProfileResult(
            status="ok", profile=S.FProfile(entity_type="company")),
    )
    agent = PartyProfileAgent({"gemini": object()})
    r = agent.run(case_env.ctx)
    assert r.stats["parties_total"] == 1  # only Real Corp; positional label excluded

    profs = _profiles(case_env)
    assert [p.name for p in profs.profiles] == ["Real Corp"]


def test_graph_context_unions_merged_members(case_env):
    """O6 handling: an obligation whose `involves` edge points at the pre-merge LOSER
    node is still gathered (batched read) when profiling the CANONICAL party."""
    canon = _mk_node(case_env.case_id, case_env.seg_id, case_env.file_id, GS.NODE_PARTY, "Acme Ltd")
    loser = _mk_node(case_env.case_id, case_env.seg_id, case_env.file_id, GS.NODE_PARTY, "Acme",
                     merged_into=canon)
    ob = _mk_node(case_env.case_id, case_env.seg_id, case_env.file_id, GS.NODE_OBLIGATION,
                  "pay Rs 10,00,000")
    with session_scope() as s:
        s.add(GraphEdge(
            case_id=case_env.case_id, edge_type=GS.EDGE_INVOLVES,
            source_node_id=ob, target_node_id=loser,  # edge points at the LOSER
            attributes={"role": "obligor"}, confidence=0.9,
        ))

    agent = PartyProfileAgent({"gemini": object()})
    involvement = agent._load_graph_evidence(case_env.ctx)
    party = {"member_ids": [str(canon), str(loser)], "segment_ids": [str(case_env.seg_id)],
             "kind": "company"}
    graph_context, key_segments = agent._party_evidence(party, involvement, case_env.ctx)
    assert "pay Rs 10,00,000" in graph_context
    assert "obligor" in graph_context
    assert "company" in graph_context  # apparent type from extraction
    assert str(case_env.seg_id) in key_segments  # the involved segment is a key document


def test_key_documents_are_ranked_by_involvement(case_env):
    """The party's KEY documents are the segments where it is most involved — so we
    re-read those, not every segment. Here seg A has 2 obligations, seg B has 0."""
    from lit_agent_studio.db.models import Segment
    # a second segment (B) the party merely appears in, with no obligations
    with session_scope() as s:
        segb = Segment(
            case_id=case_env.case_id, source_file_id=case_env.file_id, seq=1,
            label="Other", start_page=3, end_page=3, short_name="Letter",
        )
        s.add(segb)
        s.flush()
        segb_id = segb.id

    cid, sid, fid = case_env.case_id, case_env.seg_id, case_env.file_id
    party_node = _mk_node(cid, sid, fid, GS.NODE_PARTY, "Acme")
    # two obligations involving the party, both derived from seg A (case_env.seg_id)
    for label in ("obligation one", "obligation two"):
        ob = _mk_node(cid, sid, fid, GS.NODE_OBLIGATION, label)
        with session_scope() as s:
            s.add(GraphEdge(
                case_id=case_env.case_id, edge_type=GS.EDGE_INVOLVES,
                source_node_id=ob, target_node_id=party_node,
                attributes={"role": "obligor"}, confidence=0.9,
            ))

    agent = PartyProfileAgent({"gemini": object()})
    monkeypatch_settings = case_env.ctx.settings
    monkeypatch_settings.party_profile_max_segments = 1  # force top-1 selection
    involvement = agent._load_graph_evidence(case_env.ctx)
    party = {"member_ids": [str(party_node)],
             "segment_ids": [str(case_env.seg_id), str(segb_id)], "kind": ""}
    _, key_segments = agent._party_evidence(party, involvement, case_env.ctx)
    # seg A (2 obligations) outranks seg B (0) → it's the single key document
    assert key_segments == [str(case_env.seg_id)]
    assert str(segb_id) not in key_segments
