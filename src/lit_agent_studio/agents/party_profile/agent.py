"""Party Profile agent (precursor #5).

For each CANONICAL party in the merged DisputeGraph, build a profile — legal
capacity, registration/official status, signatory authority, special status — from
the party's graph neighbourhood + excerpts of the documents mentioning it. Resumable
per party (checkpointed); incremental (only un-profiled parties run). Produces a
PartyProfiles artifact.

This is where Phase-2 merge pays off: we iterate the ~N canonical entities, not the
raw per-document mentions. Because obligation/event edges still point at the pre-merge
loser nodes (Graph Builder O6), profiling unions a canonical with ALL its merged
member ids when gathering evidence.

Domain-neutral: no assumption about jurisdiction, matter type, or party kind.
"""

from __future__ import annotations

import uuid
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Optional

from sqlalchemy import select

from ...checkpoints import CheckpointStore
from ...db.models import GraphEdge, GraphNode, Segment
from ...db.session import session_scope
from ..base import Agent, AgentContext, AgentResult
from ..graph_builder import schemas as GS
from ..graph_builder.merge import is_generic_party_label
from ..normalizer import textio
from ..normalizer.schemas import NormalizedDocs
from . import profile as profile_mod
from . import schemas as S

_AGENT = "party_profile"


class PartyProfileAgent(Agent):
    name = _AGENT
    produces = ("PartyProfiles",)

    def __init__(self, tools) -> None:  # type: ignore[no-untyped-def]
        super().__init__(tools)
        self.tool("gemini")  # fail fast
        self._cp = CheckpointStore(_AGENT)

    def _run(self, ctx: AgentContext) -> AgentResult:
        parties = self._canonical_parties(ctx)
        with session_scope() as session:
            data = self._cp.read(session, case_id=ctx.case_id)
        profiled = data.get("profiled_parties", {})
        failed = data.get("failed_parties", {})
        max_attempts = ctx.settings.party_profile_max_attempts

        def attempts(pid: str) -> int:
            return failed.get(pid, {}).get("attempts", 0)

        pending = [
            p for p in parties
            if p["id"] not in profiled and attempts(p["id"]) < max_attempts
        ]
        stats = {
            "parties_total": len(parties),
            "parties_pending": len(pending),
            "parties_profiled": 0,
            "parties_failed": 0,
        }
        if not pending:
            self.log.info("no new parties; profiles up to date")
            artifact_id = self._save_snapshot(ctx, parties)
            return AgentResult(
                agent_name=self.name, status="done",
                produced_artifact_ids=[artifact_id] if artifact_id else [], stats=stats,
            )

        # One batched read of the graph (fixes the per-party N+1): all involves-edges +
        # the obligation/event nodes they reference, keyed by party member id.
        involvement = self._load_graph_evidence(ctx)
        # Per party: build graph_context (type + involvement) and pick its KEY documents
        # (top-ranked segments by involvement) — we re-read only those, not every mention.
        prepared = [(p, *self._party_evidence(p, involvement, ctx)) for p in pending]
        # Preload ONLY the selected key documents (not the whole corpus).
        key_segs = {s for _, _, segs in prepared for s in segs}
        seg_meta, docs = self._preload_docs(ctx, key_segs)

        case_context = self._case_context(ctx)
        gemini = self.tool("gemini")
        workers = max(1, min(ctx.settings.party_profile_workers, len(pending)))
        self.log.info("profiling %d/%d party(ies), %d workers", len(pending), len(parties), workers)

        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = {
                pool.submit(
                    self._profile_one, ctx, p, gc, segs, seg_meta, docs, case_context, gemini
                ): p
                for p, gc, segs in prepared
            }
            for fut in as_completed(futs):
                ok = fut.result()
                stats["parties_profiled" if ok else "parties_failed"] += 1

        artifact_id = self._save_snapshot(ctx, parties)
        return AgentResult(
            agent_name=self.name, status="done",
            produced_artifact_ids=[artifact_id] if artifact_id else [], stats=stats,
        )

    # ── per-party ────────────────────────────────────────────────────────────────
    def _profile_one(  # type: ignore[no-untyped-def]
        self, ctx, party, graph_context, key_segments, seg_meta, docs, case_context, gemini
    ) -> bool:
        doc_text = self._doc_text(key_segments, seg_meta, docs)
        res = profile_mod.profile_party(
            party["name"], ", ".join(party["aliases"]), graph_context, doc_text,
            case_context, gemini, ctx.settings,
        )
        if res.status != "ok" or res.profile is None:
            self._mark_failure(ctx, party["id"], res.status, res.detail)
            return False

        prof = S.PartyProfile(
            party_node_id=party["id"], name=party["name"], aliases=party["aliases"],
            # open field, but lower-cased so downstream can group by type reliably
            # (the LLM varies casing: "Government Office" vs "government office")
            entity_type=(res.profile.entity_type or "unknown").strip().lower(),
            entity_type_basis=res.profile.entity_type_basis,
            registration_status=res.profile.registration_status,
            special_status=res.profile.special_status,
            signatory=res.profile.signatory_authority.signatory,
            can_bind=res.profile.signatory_authority.can_bind,
            authority_basis=res.profile.signatory_authority.basis,
            gaps=res.profile.gaps,
            confidence=round(res.profile.confidence, 4),
            source_segment_ids=key_segments,  # the KEY documents actually read
        )
        patch = {"profiled_parties": {party["id"]: prof.model_dump(mode="json")}}
        if len(doc_text) > ctx.settings.party_profile_max_chars:
            # heavily-referenced party: only the head of its evidence was read
            patch["truncated_parties"] = {party["id"]: party["name"]}
        with session_scope() as session:
            self._cp.update(session, case_id=ctx.case_id, patch=patch)
        return True

    # ── evidence gathering ───────────────────────────────────────────────────────
    def _load_graph_evidence(self, ctx: AgentContext) -> dict:
        """ONE batched read: every obligation/event involving any party member, keyed by
        the party member id it involves (edges still point at pre-merge losers — O6).
        Returns {member_uuid: [{node_type, label, role, segment_id}, ...]}."""
        involvement: dict = defaultdict(list)
        with session_scope() as session:
            party_ids = session.scalars(
                select(GraphNode.id).where(
                    GraphNode.case_id == ctx.case_id, GraphNode.node_type == GS.NODE_PARTY
                )
            ).all()
            if not party_ids:
                return involvement
            edges = session.scalars(
                select(GraphEdge).where(
                    GraphEdge.case_id == ctx.case_id,
                    GraphEdge.edge_type == GS.EDGE_INVOLVES,
                    GraphEdge.target_node_id.in_(party_ids),
                )
            ).all()
            src_nodes = {
                n.id: n for n in session.scalars(
                    select(GraphNode).where(
                        GraphNode.id.in_({e.source_node_id for e in edges})
                    )
                ).all()
            }
            for e in edges:
                src = src_nodes.get(e.source_node_id)
                if src is None:
                    continue
                involvement[e.target_node_id].append({
                    "node_type": src.node_type, "label": src.label,
                    "role": (e.attributes or {}).get("role", ""),
                    "segment_id": str(src.source_segment_id) if src.source_segment_id else None,
                })
        return involvement

    def _party_evidence(self, party: dict, involvement: dict, ctx: AgentContext) -> tuple:
        """Build a party's graph_context (apparent type + involvement) and select its KEY
        documents — the segments where it is most involved (top-K by involvement count,
        plus its own mention segments) — so we re-read only those, not every mention."""
        entries = []
        for mid in party["member_ids"]:
            entries.extend(involvement.get(uuid.UUID(mid), []))

        lines = []
        if party.get("kind"):
            lines.append(f"- apparent type (from extraction): {party['kind']}")
        seen = set()
        for e in entries:
            key = (e["node_type"], e["label"], e["role"])
            if key in seen:
                continue
            seen.add(key)
            suffix = f" (role: {e['role']})" if e["role"] else ""
            lines.append(f"- [{e['node_type']}] {e['label']}{suffix}")
        graph_context = "\n".join(lines)

        score: Counter = Counter()
        for e in entries:
            if e["segment_id"]:
                score[e["segment_id"]] += 1
        for sid in party["segment_ids"]:  # the party's own mention segments count too
            score[sid] += 1
        top = score.most_common(ctx.settings.party_profile_max_segments)
        return graph_context, [sid for sid, _ in top]

    def _doc_text(self, segment_ids: list[str], seg_meta: dict, docs: dict) -> str:
        parts: list[str] = []
        for sid in segment_ids:
            meta = seg_meta.get(sid)
            if meta is None:
                continue
            fid, start, end = meta
            page_map = docs.get(fid)
            if not page_map:
                continue
            for pn in range(start, end + 1):
                entry = page_map.get(pn)
                if entry and entry[0].strip():
                    parts.append(entry[0])
        return "\n\n".join(parts)

    # ── snapshot ───────────────────────────────────────────────────────────────
    def _save_snapshot(self, ctx: AgentContext, parties: list[dict]) -> Optional[uuid.UUID]:
        with session_scope() as session:
            data = self._cp.read(session, case_id=ctx.case_id)
            profiled = data.get("profiled_parties", {})
            failed = data.get("failed_parties", {})
            max_attempts = ctx.settings.party_profile_max_attempts

            # Only include profiles for parties that are still valid canonical parties —
            # drops stale profiles (e.g. positional labels profiled before the filter).
            valid_ids = {p["id"] for p in parties}
            profiles = [
                S.PartyProfile.model_validate(p)
                for pid, p in profiled.items() if pid in valid_ids
            ]
            exhausted = [
                p for p in parties
                if p["id"] not in profiled
                and failed.get(p["id"], {}).get("attempts", 0) >= max_attempts
            ]
            truncated = [
                name for pid, name in data.get("truncated_parties", {}).items()
                if pid in valid_ids
            ]
            warnings = []
            if exhausted:
                names = ", ".join(p["name"] for p in exhausted[:20])
                warnings.append(
                    f"{len(exhausted)} party(ies) could not be profiled after "
                    f"{max_attempts} attempts — manual review needed: {names}"
                )
            if truncated:
                warnings.append(
                    f"{len(truncated)} heavily-referenced party(ies) had more evidence "
                    f"than the read cap — profile may miss later documents: "
                    f"{', '.join(truncated[:20])}"
                )
            model = S.PartyProfiles(
                profiles=profiles, party_count=len(profiles), warnings=warnings,
            )
            row = ctx.artifacts.save(
                session, case_id=ctx.case_id, model=model,
                producer_agent=self.name, source_file_id=None,
            )
            return row.id

    # ── helpers ────────────────────────────────────────────────────────────────
    def _mark_failure(self, ctx: AgentContext, pid: str, reason: str, detail: str) -> None:
        with session_scope() as session:
            data = self._cp.read(session, case_id=ctx.case_id)
            prior = data.get("failed_parties", {}).get(pid, {}).get("attempts", 0)
            self._cp.update(
                session, case_id=ctx.case_id,
                patch={"failed_parties": {pid: {
                    "attempts": prior + 1, "reason": reason, "detail": detail,
                }}},
            )

    def _case_context(self, ctx: AgentContext) -> str:
        from ...intake.service import case_context_string

        return case_context_string(ctx.case_id)

    def _canonical_parties(self, ctx: AgentContext) -> list[dict]:
        """Canonical party nodes, each with its merged aliases + all member ids +
        the segments where any member appears (the evidence set)."""
        with session_scope() as session:
            rows = session.scalars(
                select(GraphNode).where(
                    GraphNode.case_id == ctx.case_id, GraphNode.node_type == GS.NODE_PARTY
                )
            ).all()
            losers: dict[uuid.UUID, list] = defaultdict(list)
            canon = {}
            for n in rows:
                if n.merged_into_id is None:
                    canon[n.id] = n
                else:
                    losers[n.merged_into_id].append(n)
            out = []
            for cid, node in canon.items():
                # Never profile a bare positional/role label (defensive against graphs
                # extracted before the extraction-side filter existed).
                if is_generic_party_label(node.label):
                    continue
                members = [node] + losers.get(cid, [])
                seg_ids = []
                for m in members:
                    if m.source_segment_id and str(m.source_segment_id) not in seg_ids:
                        seg_ids.append(str(m.source_segment_id))
                attrs = node.attributes or {}
                name = attrs.get("canonical_name") or node.label
                out.append({
                    "id": str(node.id),
                    "name": name,
                    "kind": attrs.get("kind", ""),  # apparent type from extraction
                    "aliases": [m.label for m in losers.get(cid, [])],
                    "member_ids": [str(m.id) for m in members],
                    "segment_ids": seg_ids,
                })
            return out

    def _preload_docs(self, ctx: AgentContext, seg_ids: set[str]) -> tuple[dict, dict]:
        """Load segment metadata + hydrate each needed file's NormalizedDocs once, for
        the given (KEY) segments only. Returns ({seg_id: (file_id, start, end)},
        {file_id: {page: (text, conf)}})."""
        seg_meta: dict[str, tuple] = {}
        file_ids: set[str] = set()
        if seg_ids:
            with session_scope() as session:
                rows = session.execute(
                    select(
                        Segment.id, Segment.source_file_id, Segment.start_page, Segment.end_page
                    ).where(Segment.id.in_([uuid.UUID(s) for s in seg_ids]))
                ).all()
                for sid, fid, start, end in rows:
                    seg_meta[str(sid)] = (str(fid), start, end)
                    file_ids.add(str(fid))

        docs: dict[str, dict[int, tuple[str, float]]] = {}
        for fid in file_ids:
            with session_scope() as session:
                doc = ctx.artifacts.get_current(
                    session, case_id=ctx.case_id, artifact_type="NormalizedDocs",
                    source_file_id=uuid.UUID(fid), model_cls=NormalizedDocs,
                )
            if doc is None:
                continue
            textio.hydrate(doc, ctx.storage)
            docs[fid] = {p.page_number: (p.text, p.confidence) for p in doc.pages}
        return seg_meta, docs


def build_party_profile(ctx: Optional[AgentContext] = None) -> PartyProfileAgent:
    """Construct the Party Profile agent with its tool set (gemini)."""
    from ...config import get_settings
    from ..tools.gemini import GeminiTool

    return PartyProfileAgent({"gemini": GeminiTool(get_settings())})
