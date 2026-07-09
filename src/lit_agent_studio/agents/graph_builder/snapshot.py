"""Serialize the live graph_nodes/graph_edges tables into a DisputeGraph artifact.

The tables are the queryable source of truth; the snapshot is the typed hand-off
downstream agents read. Shared by the extractor (Phase 1) and the merge agent
(Phase 2) so both produce an identical, up-to-date snapshot shape.
"""

from __future__ import annotations

import uuid
from typing import Optional

from sqlalchemy import select

from ...checkpoints import CheckpointStore
from ...db.models import GraphEdge, GraphNode, Segment
from ...db.session import session_scope
from . import schemas as S

_AGENT = "graph_builder"


def _extraction_state(session, ctx):  # type: ignore[no-untyped-def]
    """Return (segment_count, warnings) from the extractor checkpoint. Segments that
    exhausted their retries are missing from the graph → surfaced as a warning the
    lawyer / Gap & Confidence acts on."""
    data = CheckpointStore(_AGENT).read(session, case_id=ctx.case_id)
    extracted = set(data.get("extracted_segments", {}))
    failed = data.get("failed_segments", {})
    unreadable = [x for x in data.get("unreadable_segments", {}) if x not in extracted]
    max_attempts = ctx.settings.graph_extract_max_attempts

    exhausted = [
        sid for sid, info in failed.items()
        if sid not in extracted and info.get("attempts", 0) >= max_attempts
    ]

    def _labels(ids: list[str]) -> str:
        labels = dict(
            session.execute(
                select(Segment.id, Segment.short_name).where(
                    Segment.id.in_([uuid.UUID(x) for x in ids])
                )
            ).all()
        )
        return ", ".join(str(labels.get(uuid.UUID(x)) or x) for x in ids[:20])

    warnings: list[str] = []
    if exhausted:
        warnings.append(
            f"{len(exhausted)} document segment(s) could not be extracted after "
            f"{max_attempts} attempts and are MISSING from the graph — manual review "
            f"needed: {_labels(exhausted)}"
        )
    if unreadable:
        warnings.append(
            f"{len(unreadable)} document segment(s) had NO extractable text "
            f"(blank/failed OCR) and are MISSING from the graph — manual review "
            f"needed: {_labels(unreadable)}"
        )
    return len(extracted), warnings


def save_snapshot(ctx, producer_agent: str) -> Optional[uuid.UUID]:  # type: ignore[no-untyped-def]
    """Read the whole case graph and save a fresh DisputeGraph artifact version."""
    with session_scope() as session:
        node_rows = session.scalars(
            select(GraphNode).where(GraphNode.case_id == ctx.case_id)
        ).all()
        edge_rows = session.scalars(
            select(GraphEdge).where(GraphEdge.case_id == ctx.case_id)
        ).all()
        segment_count, warnings = _extraction_state(session, ctx)
        graph = S.DisputeGraph(
            nodes=[
                S.GraphNodeModel(
                    id=str(n.id), node_type=n.node_type, label=n.label,
                    attributes=n.attributes or {}, confidence=n.confidence,
                    source_segment_id=str(n.source_segment_id) if n.source_segment_id else None,
                    source_file_id=str(n.source_file_id) if n.source_file_id else None,
                    source_pages=n.source_pages or [],
                    merged_into_id=str(n.merged_into_id) if n.merged_into_id else None,
                    competing_group_id=str(n.competing_group_id) if n.competing_group_id else None,
                )
                for n in node_rows
            ],
            edges=[
                S.GraphEdgeModel(
                    id=str(e.id), edge_type=e.edge_type,
                    source=str(e.source_node_id), target=str(e.target_node_id),
                    attributes=e.attributes or {}, confidence=e.confidence,
                )
                for e in edge_rows
            ],
            node_count=len(node_rows),
            edge_count=len(edge_rows),
            segment_count=segment_count,
            warnings=warnings,
        )
        row = ctx.artifacts.save(
            session, case_id=ctx.case_id, model=graph,
            producer_agent=producer_agent, source_file_id=None,
        )
        return row.id
