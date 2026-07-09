"""Graph Builder — precursor #4 (the keystone).

Reads the case's document segments (AnnexureSet) + AlignmentSeed and builds ONE
connected DisputeGraph: parties, rights/duties/liabilities, events, and the source
documents behind each, with confidence + cause/claim tags. The ground truth every
later stage reads.

Phase 1: per-segment LLM extraction → raw nodes/edges with source + confidence.
Phase 2 (parties only, so far): coreference the party nodes into canonical entities
(`PartyMergeAgent`) — high-precision, reversible via `merged_into_id`. Event/
obligation merge and Phase 3 alignment colouring are not built yet.
"""

from .agent import (
    GraphBuilderAgent,
    PartyMergeAgent,
    build_graph_builder,
    build_party_merge,
)
from .schemas import DisputeGraph, GraphEdgeModel, GraphNodeModel

__all__ = [
    "DisputeGraph",
    "GraphBuilderAgent",
    "GraphEdgeModel",
    "GraphNodeModel",
    "PartyMergeAgent",
    "build_graph_builder",
    "build_party_merge",
]
