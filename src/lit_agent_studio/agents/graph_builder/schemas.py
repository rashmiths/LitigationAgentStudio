"""Graph schemas: open node/edge-type registry, the DisputeGraph artifact, and
the per-segment extraction fragment."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field

from ...artifacts.base import ArtifactModel

# ── Open registry (design rule #5) — these are the KNOWN types; node_type /
# edge_type are free strings, so extraction may introduce more. ────────────────
NODE_PARTY = "party"
NODE_OBLIGATION = "obligation"  # a right / duty / liability
NODE_EVENT = "event"
NODE_DOCUMENT = "document"  # the source segment as a node
NODE_CLAIM = "claim"

EDGE_DERIVED_FROM = "derived_from"  # node -> document it came from
EDGE_INVOLVES = "involves"  # obligation/event -> party (role in attributes)
EDGE_CAUSE_EFFECT = "cause_effect"  # event -> event
EDGE_SUPPORTS_CLAIM = "supports_claim"  # fact -> claim
EDGE_COREFERENCE = "coreference"  # node <-> node (Phase 2)


# ── Persisted-graph snapshot (the DisputeGraph artifact) ───────────────────────
class GraphNodeModel(BaseModel):
    id: str
    node_type: str
    label: str
    attributes: dict = Field(default_factory=dict)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    source_segment_id: Optional[str] = None
    source_file_id: Optional[str] = None
    source_pages: list[int] = Field(default_factory=list)
    # Phase 2: if set, this node was coreferenced INTO the given canonical node id
    # (kept, not deleted — merge is reversible). Consumers resolve to the canonical.
    merged_into_id: Optional[str] = None
    competing_group_id: Optional[str] = None


class GraphEdgeModel(BaseModel):
    id: str
    edge_type: str
    source: str  # source node id
    target: str  # target node id
    attributes: dict = Field(default_factory=dict)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)


class DisputeGraph(ArtifactModel):
    """Snapshot of the case graph (case-level artifact). The queryable source of
    truth lives in the graph_nodes/graph_edges tables; this is the typed hand-off
    downstream agents read."""

    artifact_type = "DisputeGraph"
    schema_version = "1"

    nodes: list[GraphNodeModel] = Field(default_factory=list)
    edges: list[GraphEdgeModel] = Field(default_factory=list)
    node_count: int = 0
    edge_count: int = 0
    segment_count: int = 0  # segments extracted so far
    warnings: list[str] = Field(default_factory=list)


# ── Extraction fragment (Gemini structured output, per segment) ────────────────
class FParty(BaseModel):
    name: str
    kind: str = "other"  # person | company | government | other
    note: str = ""


class FObligation(BaseModel):
    obligor: str = ""  # party name who owes / is bound
    obligee: str = ""  # party name entitled
    kind: str = "duty"  # right | duty | liability
    description: str = ""
    amount: str = ""  # verbatim if present
    confidence: float = Field(default=0.6, ge=0.0, le=1.0)


class FEvent(BaseModel):
    ref: str = ""  # local id, e.g. "e1" — used by cause_links
    description: str = ""
    date_text: str = ""  # as printed
    date_iso: str = ""  # YYYY-MM-DD if resolvable
    actors: list[str] = Field(default_factory=list)  # party names involved in the event
    confidence: float = Field(default=0.6, ge=0.0, le=1.0)


class FCause(BaseModel):
    cause: str  # FEvent.ref
    effect: str  # FEvent.ref


class GraphFragment(BaseModel):
    """What the LLM returns for ONE document segment."""

    parties: list[FParty] = Field(default_factory=list)
    obligations: list[FObligation] = Field(default_factory=list)
    events: list[FEvent] = Field(default_factory=list)
    cause_links: list[FCause] = Field(default_factory=list)


# ── Phase 2 merge (parties) — the LLM clusters party nodes by real-world identity.
# Nodes are referenced by SHORT LOCAL INDEX (1,2,3…), never by UUID — LLMs mangle
# UUIDs. Only groups the model is confident are the SAME party are returned; a node
# left out of every cluster stays standalone (high precision — see rule #3). ───────
class PartyCluster(BaseModel):
    """One group of party-node indices judged to be the same real-world party."""

    members: list[int] = Field(default_factory=list)  # ≥2 local indices
    canonical: int  # index (must be in members) with the most complete/correct name
    canonical_name: str = ""  # cleaned display name for the merged party
    reason: str = ""  # why these are the same (audit trail)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)


class PartyClustering(BaseModel):
    clusters: list[PartyCluster] = Field(default_factory=list)
