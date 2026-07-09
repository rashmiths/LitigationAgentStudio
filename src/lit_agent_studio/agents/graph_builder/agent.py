"""Graph Builder agent — Phase 1 (per-segment extraction into the graph).

Case-level: reads every document segment in the case, extracts a fact fragment
(parties / obligations / events) per segment via Gemini, and writes nodes + edges
into graph_nodes/graph_edges tagged with source + confidence. Resumable per
segment (checkpointed); incremental (only un-extracted segments run). Produces a
DisputeGraph snapshot artifact.

NOT in Phase 1: cross-segment coreference/merge (Phase 2), alignment colouring +
competing-versions + convergence loop (Phase 3). Duplicate nodes across segments
are expected.
"""

from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Optional

from sqlalchemy import select

from ...checkpoints import CheckpointStore
from ...db.models import GraphEdge, GraphNode, Segment
from ...db.session import session_scope
from ..base import Agent, AgentContext, AgentResult
from ..normalizer import textio
from ..normalizer.schemas import NormalizedDocs
from . import extract as extract_mod
from . import merge as merge_mod
from . import schemas as S
from .snapshot import save_snapshot

_AGENT = "graph_builder"
_MERGE_AGENT = "graph_merge"


class GraphBuilderAgent(Agent):
    name = _AGENT
    produces = ("DisputeGraph",)

    def __init__(self, tools) -> None:  # type: ignore[no-untyped-def]
        super().__init__(tools)
        self.tool("gemini")  # fail fast
        self._cp = CheckpointStore(_AGENT)

    def _run(self, ctx: AgentContext) -> AgentResult:
        segments = self._segments(ctx.case_id)
        with session_scope() as session:
            data = self._cp.read(session, case_id=ctx.case_id)
        extracted = set(data.get("extracted_segments", {}))
        failed = data.get("failed_segments", {})
        unreadable = set(data.get("unreadable_segments", {}))
        max_attempts = ctx.settings.graph_extract_max_attempts

        def attempts(seg_id: str) -> int:
            return failed.get(seg_id, {}).get("attempts", 0)

        def terminal(seg_id: str) -> bool:
            # already done, flagged unreadable, or exhausted retries → not pending
            return seg_id in extracted or seg_id in unreadable

        # A segment is pending if it hasn't reached a terminal state AND hasn't
        # exhausted its retries. Exhausted + unreadable are surfaced (snapshot warnings).
        pending = [
            s for s in segments
            if not terminal(s["id"]) and attempts(s["id"]) < max_attempts
        ]
        exhausted = [
            s for s in segments
            if not terminal(s["id"]) and attempts(s["id"]) >= max_attempts
        ]

        stats = {
            "segments_total": len(segments),
            "segments_pending": len(pending),
            "segments_extracted": 0,
            "segments_failed": 0,
            "segments_unreadable": 0,
            "segments_exhausted": len(exhausted),
            "nodes_added": 0,
            "edges_added": 0,
        }
        if not pending:
            if exhausted:
                self.log.warning(
                    "%d segment(s) exhausted %d retries and are MISSING from the graph "
                    "— surfaced for manual review", len(exhausted), max_attempts,
                )
            else:
                self.log.info("no new segments; graph is up to date")
            return AgentResult(agent_name=self.name, status="done", stats=stats)

        docs = self._preload_docs(ctx, {s["source_file_id"] for s in pending})
        case_context = self._case_context(ctx)
        gemini = self.tool("gemini")
        workers = max(1, min(ctx.settings.graph_extract_workers, len(pending)))
        self.log.info(
            "extracting %d/%d segment(s), %d workers", len(pending), len(segments), workers
        )

        completed = 0
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = {
                pool.submit(self._extract_one, ctx, seg, docs, case_context, gemini): seg
                for seg in pending
            }
            _status_stat = {
                "ok": "segments_extracted", "unreadable": "segments_unreadable",
            }
            for fut in as_completed(futs):
                n_nodes, n_edges, status = fut.result()
                stats["nodes_added"] += n_nodes
                stats["edges_added"] += n_edges
                stats[_status_stat.get(status, "segments_failed")] += 1
                completed += 1
                if completed % 20 == 0 or completed == len(pending):
                    self.log.info("  processed %d/%d segments", completed, len(pending))

        artifact_id = save_snapshot(ctx, self.name)
        return AgentResult(
            agent_name=self.name, status="done",
            produced_artifact_ids=[artifact_id] if artifact_id else [],
            stats=stats,
        )

    # ── per-segment ────────────────────────────────────────────────────────────
    def _extract_one(self, ctx, seg, docs, case_context, gemini) -> tuple[int, int, str]:  # type: ignore[no-untyped-def]
        cached = docs.get(seg["source_file_id"])
        if cached is None:
            # NormalizedDocs missing (file not normalized yet) — recoverable, retry later
            self._mark_failure(ctx, seg["id"], "missing_normalized_docs", "")
            return (0, 0, "error")
        text, seg_conf = self._segment_text(cached, seg["start_page"], seg["end_page"])
        if not text.strip():
            # No extractable text (blank/failed OCR). Retrying won't conjure text, so
            # this is terminal: flag it for the lawyer, don't call Gemini, don't extract.
            self._flag_unreadable(ctx, seg["id"])
            return (0, 0, "unreadable")
        doc_context = self._doc_context(seg)

        # A segment larger than one model window is processed IN PARTS (page-aligned,
        # 1-page overlap) and the fragments merged — nothing is dropped.
        cap = ctx.settings.graph_extract_max_chars
        windows = (
            [text] if len(text) <= cap
            else self._segment_windows(cached, seg["start_page"], seg["end_page"], cap)
        )
        if len(windows) > 1:
            self.log.info(
                "segment %s is large (%d chars) → %d windows", seg["id"], len(text), len(windows)
            )
        fragments = []
        n_win = len(windows)
        for wi, wtext in enumerate(windows):
            ctxt = doc_context if n_win == 1 else f"{doc_context} [part {wi + 1}/{n_win}]"
            res = extract_mod.extract_fragment(wtext, ctxt, case_context, gemini, ctx.settings)
            if res.status != "ok" or res.fragment is None:
                # Any window failing → retry the WHOLE segment (the resumable unit); a
                # transient LLM error is never allowed to drop part of a document.
                self._mark_failure(ctx, seg["id"], res.status, res.detail)
                return (0, 0, res.status)
            fragments.append(res.fragment)
        merged = extract_mod.merge_fragments(fragments)

        # O2: the node/edge insert AND the checkpoint mark commit in ONE transaction —
        # a crash between them can no longer leave rows committed but unrecorded (which
        # would re-extract and duplicate the segment on the next run).
        with session_scope() as session:
            n_nodes, n_edges = self._insert_fragment(session, ctx, seg, merged, seg_conf)
            self._cp.update(
                session, case_id=ctx.case_id,
                patch={"extracted_segments": {seg["id"]: True}},
            )
        return (n_nodes, n_edges, "ok")

    def _insert_fragment(  # type: ignore[no-untyped-def]
        self, session, ctx, seg, fragment: S.GraphFragment, seg_conf: float
    ) -> tuple[int, int]:
        """Convert an extracted fragment into graph rows (no cross-segment merge).
        Adds to the CALLER's session so it commits atomically with the checkpoint."""
        sfid = uuid.UUID(seg["source_file_id"])
        segid = uuid.UUID(seg["id"])
        pages = list(range(seg["start_page"], seg["end_page"] + 1))
        nodes: list[GraphNode] = []
        edges: list[GraphEdge] = []

        def node(node_type: str, label: str, attributes: dict, confidence: float) -> GraphNode:
            # Assign the id eagerly: edges below reference node.id at build time, but
            # the column default only fires at flush — so without this, edge FKs are
            # NULL. (Insert order is still handled by the flush before edges are added.)
            n = GraphNode(
                id=uuid.uuid4(), case_id=ctx.case_id, node_type=node_type,
                label=label[:2000], attributes=attributes, confidence=round(confidence, 4),
                source_segment_id=segid, source_file_id=sfid, source_pages=pages,
            )
            nodes.append(n)
            return n

        def edge(
            edge_type: str, src: GraphNode, dst: GraphNode, attributes: dict, confidence: float
        ) -> None:
            edges.append(GraphEdge(
                case_id=ctx.case_id, edge_type=edge_type,
                source_node_id=src.id, target_node_id=dst.id,
                attributes=attributes, confidence=round(confidence, 4),
                source_segment_id=segid,
            ))

        # Document node (in-graph provenance anchor for this segment).
        doc_node = node(
            S.NODE_DOCUMENT, seg["label"] or "Document",
            {"category": seg.get("category"), "sub_category": seg.get("sub_category")},
            seg_conf,
        )

        # Parties (dedup by name within this fragment; case-wide merge is Phase 2).
        party_nodes: dict[str, GraphNode] = {}

        def party(name: str, kind: str = "other", note: str = "") -> Optional[GraphNode]:
            key = (name or "").strip().lower()
            if not key:
                return None
            # Don't create a party node for a bare positional/role label ("2nd
            # Respondent") — deterministic, so it holds even when the LLM ignores the
            # extraction prompt. Same guardrail used to exclude these from merge.
            if merge_mod.is_generic_party_label(name):
                return None
            if key not in party_nodes:
                party_nodes[key] = node(
                    S.NODE_PARTY, name.strip(), {"kind": kind, "note": note}, seg_conf
                )
            return party_nodes[key]

        for fp in fragment.parties:
            party(fp.name, fp.kind, fp.note)

        for ob in fragment.obligations:
            label = ob.description or f"{ob.kind}: {ob.obligor}→{ob.obligee}"
            on = node(
                S.NODE_OBLIGATION, label,
                {
                    "kind": ob.kind, "amount": ob.amount,
                    "obligor": ob.obligor, "obligee": ob.obligee,
                },
                seg_conf * ob.confidence,
            )
            edge(S.EDGE_DERIVED_FROM, on, doc_node, {}, seg_conf)
            obligor = party(ob.obligor) if ob.obligor else None
            obligee = party(ob.obligee) if ob.obligee else None
            if obligor:
                edge(S.EDGE_INVOLVES, on, obligor, {"role": "obligor"}, seg_conf * ob.confidence)
            if obligee:
                edge(S.EDGE_INVOLVES, on, obligee, {"role": "obligee"}, seg_conf * ob.confidence)

        event_nodes: dict[str, GraphNode] = {}
        for ev in fragment.events:
            en = node(
                S.NODE_EVENT, ev.description or "event",
                {"date_text": ev.date_text, "date_iso": ev.date_iso},
                seg_conf * ev.confidence,
            )
            edge(S.EDGE_DERIVED_FROM, en, doc_node, {}, seg_conf)
            # link the event to the parties involved (so "what did party X do" is answerable)
            for actor_name in ev.actors:
                actor = party(actor_name) if actor_name else None
                if actor:
                    edge(
                        S.EDGE_INVOLVES, en, actor,
                        {"role": "participant"}, seg_conf * ev.confidence,
                    )
            if ev.ref:
                event_nodes[ev.ref] = en

        for party_node in party_nodes.values():
            edge(S.EDGE_DERIVED_FROM, party_node, doc_node, {}, seg_conf)

        # cause→effect edges (node ids are assigned eagerly, so no flush needed first)
        for cl in fragment.cause_links:
            src = event_nodes.get(cl.cause)
            dst = event_nodes.get(cl.effect)
            if src is not None and dst is not None:
                edges.append(GraphEdge(
                    case_id=ctx.case_id, edge_type=S.EDGE_CAUSE_EFFECT,
                    source_node_id=src.id, target_node_id=dst.id,
                    attributes={}, confidence=round(seg_conf, 4), source_segment_id=segid,
                ))

        for n in nodes:
            session.add(n)
        session.flush()  # insert nodes first so edge FK targets exist (same transaction)
        for e in edges:
            session.add(e)
        session.flush()  # surface any DB error inside the caller's transaction
        return (len(nodes), len(edges))

    # ── helpers ────────────────────────────────────────────────────────────────
    def _flag_unreadable(self, ctx: AgentContext, segment_id: str) -> None:
        """Terminal flag for a segment with no extractable text — surfaced to the
        lawyer (snapshot warning) and never retried (re-running won't add text)."""
        with session_scope() as session:
            self._cp.update(
                session, case_id=ctx.case_id,
                patch={"unreadable_segments": {segment_id: True}},
            )

    @staticmethod
    def _segment_windows(
        page_map: dict, start: int, end: int, cap: int, overlap_pages: int = 1
    ) -> list[str]:
        """Split a large segment into page-aligned windows each <= `cap` chars, with a
        1-page overlap so a fact spanning a page boundary lands whole in one window.
        Page-aligned (not mid-text) so windows never cut through a sentence."""
        pages = [
            (pn, page_map[pn][0])
            for pn in range(start, end + 1)
            if pn in page_map and page_map[pn][0].strip()
        ]
        windows: list[str] = []
        cur: list[tuple[int, str]] = []
        cur_len = 0
        for pn, txt in pages:
            if cur and cur_len + len(txt) > cap:
                windows.append("\n\n".join(t for _, t in cur))
                cur = cur[-overlap_pages:] if overlap_pages else []
                cur_len = sum(len(t) for _, t in cur)
            cur.append((pn, txt))
            cur_len += len(txt)
        if cur:
            windows.append("\n\n".join(t for _, t in cur))
        return windows

    def _mark_failure(self, ctx: AgentContext, segment_id: str, reason: str, detail: str) -> None:
        """Record a failed attempt (attempt count + reason) so the segment is retried
        on the next run and, once retries are exhausted, surfaced to the lawyer. Never
        marks the segment extracted — its facts are not silently dropped."""
        with session_scope() as session:
            data = self._cp.read(session, case_id=ctx.case_id)
            prior = data.get("failed_segments", {}).get(segment_id, {}).get("attempts", 0)
            self._cp.update(
                session, case_id=ctx.case_id,
                patch={"failed_segments": {segment_id: {
                    "attempts": prior + 1, "reason": reason, "detail": detail,
                }}},
            )

    def _case_context(self, ctx: AgentContext) -> str:
        from ...intake.service import case_context_string

        return case_context_string(ctx.case_id)

    def _segments(self, case_id: uuid.UUID) -> list[dict]:
        with session_scope() as session:
            rows = session.scalars(
                select(Segment).where(Segment.case_id == case_id).order_by(
                    Segment.source_file_id, Segment.seq
                )
            ).all()
            return [
                {
                    "id": str(r.id),
                    "source_file_id": str(r.source_file_id),
                    "start_page": r.start_page,
                    "end_page": r.end_page,
                    "label": r.short_name or r.label,
                    "category": r.category_key,
                    "sub_category": r.sub_category_key,
                    "summary": r.summary,
                }
                for r in rows
            ]

    def _preload_docs(self, ctx: AgentContext, file_ids: set[str]) -> dict:
        """Load + hydrate each file's NormalizedDocs once: {file_id: {page: (text, conf)}}."""
        out: dict[str, dict[int, tuple[str, float]]] = {}
        for fid in file_ids:
            with session_scope() as session:
                doc = ctx.artifacts.get_current(
                    session, case_id=ctx.case_id, artifact_type="NormalizedDocs",
                    source_file_id=uuid.UUID(fid), model_cls=NormalizedDocs,
                )
            if doc is None:
                continue
            textio.hydrate(doc, ctx.storage)
            out[fid] = {p.page_number: (p.text, p.confidence) for p in doc.pages}
        return out

    @staticmethod
    def _segment_text(page_map: dict, start: int, end: int) -> tuple[str, float]:
        parts, confs = [], []
        for pn in range(start, end + 1):
            entry = page_map.get(pn)
            if entry is None:
                continue
            parts.append(entry[0])
            confs.append(entry[1])
        # No pages found → confidence 0.0, NOT 1.0: a segment we couldn't read is the
        # least trustworthy, not the most (the caller flags empty text for review).
        seg_conf = round(sum(confs) / len(confs), 4) if confs else 0.0
        return ("\n\n".join(parts), seg_conf)

    @staticmethod
    def _doc_context(seg: dict) -> str:
        bits = [seg["label"] or "Document"]
        if seg.get("category"):
            bits.append(f"({seg['category']}/{seg.get('sub_category') or '-'})")
        if seg.get("summary"):
            bits.append(f"— {seg['summary']}")
        return " ".join(bits)


def build_graph_builder(ctx: Optional[AgentContext] = None) -> GraphBuilderAgent:
    """Construct the Graph Builder with its tool set (gemini)."""
    from ...config import get_settings
    from ..tools.gemini import GeminiTool

    return GraphBuilderAgent({"gemini": GeminiTool(get_settings())})


class PartyMergeAgent(Agent):
    """Phase 2 (parties): coreference the party nodes into canonical entities.

    Convergence loop — cluster the currently-unmerged party nodes, apply confident
    merges, repeat until a pass yields nothing new (catches transitive merges). Not
    checkpointed: the "unmerged party nodes" query is naturally incremental, so a
    re-run simply reconsiders survivors + any newly-extracted parties. High-precision
    by construction (a node not confidently grouped stays standalone).

    Only PARTIES for now — events/obligations are gated on whether this visibly helps
    Party Profile downstream.
    """

    name = _MERGE_AGENT
    produces = ("DisputeGraph",)
    _MAX_PASSES = 5

    def __init__(self, tools) -> None:  # type: ignore[no-untyped-def]
        super().__init__(tools)
        self.tool("gemini")  # fail fast

    def _run(self, ctx: AgentContext) -> AgentResult:
        gemini = self.tool("gemini")
        case_context = self._case_context(ctx)
        max_batch = ctx.settings.graph_merge_max_batch
        min_conf = ctx.settings.graph_merge_min_confidence

        stats = {"active_parties": 0, "passes": 0, "nodes_merged": 0, "coref_edges": 0}
        for pass_no in range(1, self._MAX_PASSES + 1):
            views = self._active_party_views(ctx)
            if pass_no == 1:
                stats["active_parties"] = len(views)
            if len(views) < 2:
                break
            stats["passes"] = pass_no

            merged_this_pass = 0
            for block in merge_mod.block_parties([v["label"] for v in views], max_batch):
                block_views = [views[i] for i in block]
                idx_to_id = {i + 1: v["id"] for i, v in enumerate(block_views)}
                clustering = merge_mod.cluster_parties(
                    block_views, case_context, gemini, ctx.settings
                )
                ops = merge_mod.resolve_merges(clustering, idx_to_id, min_conf)
                if not ops:
                    continue
                with session_scope() as session:
                    n_merged, n_edges = merge_mod.apply_merges(session, ctx.case_id, ops)
                stats["nodes_merged"] += n_merged
                stats["coref_edges"] += n_edges
                merged_this_pass += n_merged

            self.log.info("pass %d: merged %d party node(s)", pass_no, merged_this_pass)
            if merged_this_pass == 0:
                break

        artifact_id = save_snapshot(ctx, self.name)
        return AgentResult(
            agent_name=self.name, status="done",
            produced_artifact_ids=[artifact_id] if artifact_id else [],
            stats=stats,
        )

    def _case_context(self, ctx: AgentContext) -> str:
        from ...intake.service import case_context_string

        return case_context_string(ctx.case_id)

    def _active_party_views(self, ctx: AgentContext) -> list[dict]:
        """Unmerged party nodes as prompt views, each tagged with the document it
        was seen in (for disambiguation)."""
        with session_scope() as session:
            seg_label = {
                sid: (short or label)
                for sid, short, label in session.execute(
                    select(Segment.id, Segment.short_name, Segment.label).where(
                        Segment.case_id == ctx.case_id
                    )
                ).all()
            }
            rows = session.scalars(
                select(GraphNode).where(
                    GraphNode.case_id == ctx.case_id,
                    GraphNode.node_type == S.NODE_PARTY,
                    GraphNode.merged_into_id.is_(None),
                ).order_by(GraphNode.created_at)
            ).all()
            views = []
            for n in rows:
                # Bare positional/role labels ("1st Respondent", "Petitioners") are not
                # identities — exclude them so they're never coreferenced (stay standalone).
                if merge_mod.is_generic_party_label(n.label):
                    continue
                views.append(merge_mod.party_view(n, seg_label.get(n.source_segment_id)))
            return views


def build_party_merge(ctx: Optional[AgentContext] = None) -> PartyMergeAgent:
    """Construct the Phase 2 party-merge agent with its tool set (gemini)."""
    from ...config import get_settings
    from ..tools.gemini import GeminiTool

    return PartyMergeAgent({"gemini": GeminiTool(get_settings())})
