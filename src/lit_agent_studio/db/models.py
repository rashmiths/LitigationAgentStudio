"""ORM models for cases, source files, typed artifacts, and agent runs.

The schema is deliberately generic so all 24 agents in the pipeline reuse it:
agents read/write rows in `artifacts` keyed by an artifact *type* (e.g.
``NormalizedDocs``) and carry their structured payload in a JSONB column. The
typed Pydantic schemas live alongside each agent; the DB only stores validated
JSON plus enough columns to query and to support incremental re-runs.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""


def _uuid() -> uuid.UUID:
    return uuid.uuid4()


class Case(Base):
    """A single litigation matter; the top-level container for everything."""

    __tablename__ = "cases"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(512))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    profile: Mapped[Optional["CaseProfile"]] = relationship(
        back_populates="case", cascade="all, delete-orphan", uselist=False
    )
    source_files: Mapped[list["SourceFile"]] = relationship(
        back_populates="case", cascade="all, delete-orphan"
    )
    artifacts: Mapped[list["Artifact"]] = relationship(
        back_populates="case", cascade="all, delete-orphan"
    )
    agent_runs: Mapped[list["AgentRun"]] = relationship(
        back_populates="case", cascade="all, delete-orphan"
    )


class CaseProfile(Base):
    """The intake "tell us about the case" details (1:1 with a Case).

    Kept in its own table (separate from Case identity) so intake can evolve and
    be edited independently. The AlignmentSeed artifact is derived from it.
    """

    __tablename__ = "case_profiles"

    case_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("cases.id", ondelete="CASCADE"), primary_key=True
    )
    # Which side counsel acts for: "claimant" | "respondent".
    acting_for: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    client_party: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    opposing_party: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    # construction_epc | money_recovery | property | contract | commercial
    matter_type: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    forum: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    case: Mapped["Case"] = relationship(back_populates="profile")


class SourceFile(Base):
    """A raw uploaded file, stored in object storage and tracked here.

    `content_sha256` lets the Normalizer skip re-processing unchanged files on
    an incremental re-run, and lets us dedupe identical uploads.
    """

    __tablename__ = "source_files"
    __table_args__ = (
        Index("ix_source_files_case", "case_id"),
        Index("ix_source_files_sha", "content_sha256"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    case_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("cases.id", ondelete="CASCADE")
    )

    original_filename: Mapped[str] = mapped_column(String(1024))
    # Best-effort MIME type from upload; the Normalizer sniffs the real type.
    declared_mime_type: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    size_bytes: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    content_sha256: Mapped[str] = mapped_column(String(64))

    # Object-storage URI for the raw bytes (e.g. gs://bucket/cases/<case>/raw/<id>).
    storage_uri: Mapped[str] = mapped_column(String(2048))

    # Lifecycle: uploaded -> normalizing -> normalized | failed
    status: Mapped[str] = mapped_column(String(32), default="uploaded")

    uploaded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    case: Mapped["Case"] = relationship(back_populates="source_files")
    artifacts: Mapped[list["Artifact"]] = relationship(back_populates="source_file")


class Artifact(Base):
    """A typed data artifact produced by an agent (e.g. ``NormalizedDocs``).

    Generic across the whole pipeline. ``payload`` holds the agent's validated
    Pydantic model dumped to JSON. ``supersedes_id`` chains versions so an
    incremental re-run can replace an artifact while keeping history.
    """

    __tablename__ = "artifacts"
    __table_args__ = (
        Index("ix_artifacts_case_type", "case_id", "artifact_type"),
        Index("ix_artifacts_source_file", "source_file_id"),
        # DB-enforce "at most one CURRENT artifact per (case, type, file)" — turns
        # the ArtifactStore.save() convention into a hard guarantee (a race can't
        # create two is_current rows). Two partial indexes because NULL
        # source_file_id (case-level artifacts) needs its own rule (SQL NULLs are
        # distinct, so they wouldn't be caught by the file-scoped index).
        Index(
            "uq_artifact_current_per_file",
            "case_id", "artifact_type", "source_file_id",
            unique=True,
            postgresql_where=text("is_current AND source_file_id IS NOT NULL"),
        ),
        Index(
            "uq_artifact_current_case_level",
            "case_id", "artifact_type",
            unique=True,
            postgresql_where=text("is_current AND source_file_id IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    case_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("cases.id", ondelete="CASCADE")
    )

    # e.g. "NormalizedDocs", "DisputeGraph", "Timeline" ...
    artifact_type: Mapped[str] = mapped_column(String(128))
    schema_version: Mapped[str] = mapped_column(String(32), default="1")
    producer_agent: Mapped[str] = mapped_column(String(128))

    # Per-file artifacts (like NormalizedDocs) reference their source file.
    source_file_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("source_files.id", ondelete="CASCADE"), nullable=True
    )

    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)

    # A coarse, agent-defined quality/confidence score for quick filtering.
    quality_score: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    # Version chaining for incremental re-runs.
    version: Mapped[int] = mapped_column(default=1)
    supersedes_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True
    )
    is_current: Mapped[bool] = mapped_column(default=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    case: Mapped["Case"] = relationship(back_populates="artifacts")
    source_file: Mapped[Optional["SourceFile"]] = relationship(back_populates="artifacts")


class AgentRun(Base):
    """An execution record for one agent run — used for audit and re-run logic."""

    __tablename__ = "agent_runs"
    __table_args__ = (Index("ix_agent_runs_case_agent", "case_id", "agent_name"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    case_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("cases.id", ondelete="CASCADE")
    )

    agent_name: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(32), default="running")  # running|done|failed
    error: Mapped[Optional[str]] = mapped_column(String, nullable=True)

    # Free-form stats (files processed, pages OCR'd, retries, timings...).
    stats: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)

    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    finished_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    case: Mapped["Case"] = relationship(back_populates="agent_runs")


class Segment(Base):
    """One labelled, classified document unit produced by Annexurization.

    A segment is a contiguous page range over a file's NormalizedDocs — an
    addressable unit downstream agents and the final draft cite. Kept as rows
    (not just inside the AnnexureSet artifact) so enrichment is resumable: a
    re-run processes only segments with ``enrich_status = 'pending'``.
    """

    __tablename__ = "segments"
    __table_args__ = (
        Index("ix_segments_case", "case_id"),
        Index("ix_segments_file_seq", "source_file_id", "seq"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    case_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("cases.id", ondelete="CASCADE")
    )
    source_file_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("source_files.id", ondelete="CASCADE")
    )

    seq: Mapped[int] = mapped_column(Integer)  # 0-based order within the file
    label: Mapped[str] = mapped_column(String(512))

    start_page: Mapped[int] = mapped_column(Integer)  # global 1-based in NormalizedDocs
    end_page: Mapped[int] = mapped_column(Integer)
    detection_confidence: Mapped[float] = mapped_column(Float, default=0.0)
    title: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    is_phantom: Mapped[bool] = mapped_column(Boolean, default=False)
    origin: Mapped[str] = mapped_column(String(255), default="primary")

    # ── enrichment ──
    enrich_status: Mapped[str] = mapped_column(String(16), default="pending")
    short_name: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    category_key: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    sub_category_key: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    classification_confidence: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    is_standalone_legal_item: Mapped[bool] = mapped_column(Boolean, default=False)
    standalone_kind: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    standalone_status: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)

    languages: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    enrichment: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class GraphNode(Base):
    """A node in the case's DisputeGraph (party / obligation / event / document / …).

    Node types are an OPEN registry (design rule #5) — `node_type` is a free string.
    Nodes are extracted per segment in Phase 1 (duplicates across segments are
    expected; coreference/merge is Phase 2, via `merged_into_id`).
    """

    __tablename__ = "graph_nodes"
    __table_args__ = (
        Index("ix_graph_nodes_case_type", "case_id", "node_type"),
        Index("ix_graph_nodes_segment", "source_segment_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    case_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("cases.id", ondelete="CASCADE")
    )
    node_type: Mapped[str] = mapped_column(String(64))  # party|obligation|event|document|…
    label: Mapped[str] = mapped_column(Text)
    attributes: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    confidence: Mapped[float] = mapped_column(Float, default=1.0)

    # Provenance (design rule #1/#3): where this node came from.
    source_segment_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("segments.id", ondelete="CASCADE"), nullable=True
    )
    source_file_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("source_files.id", ondelete="CASCADE"), nullable=True
    )
    source_pages: Mapped[list[Any]] = mapped_column(JSONB, default=list)

    # Phase 2/3 (unused in Phase 1): coreference canonical + competing-version group.
    merged_into_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("graph_nodes.id", ondelete="SET NULL"), nullable=True
    )
    competing_group_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    alignment: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class GraphEdge(Base):
    """A typed, directed edge between two graph nodes (open `edge_type` registry).

    e.g. derived_from (node → document), involves (obligation → party, role in
    attributes), cause_effect, supports_claim, coreference (Phase 2).
    """

    __tablename__ = "graph_edges"
    __table_args__ = (
        Index("ix_graph_edges_case_type", "case_id", "edge_type"),
        Index("ix_graph_edges_source", "source_node_id"),
        Index("ix_graph_edges_target", "target_node_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    case_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("cases.id", ondelete="CASCADE")
    )
    edge_type: Mapped[str] = mapped_column(String(64))
    source_node_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("graph_nodes.id", ondelete="CASCADE")
    )
    target_node_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("graph_nodes.id", ondelete="CASCADE")
    )
    attributes: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    confidence: Mapped[float] = mapped_column(Float, default=1.0)
    source_segment_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("segments.id", ondelete="CASCADE"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Checkpoint(Base):
    """Resumable per-step progress for long agent runs (deep-merged JSON).

    Generic and reusable. Annexurization keys one per (agent, case, file) and
    records boundary-detection window progress + structural_done, so a 10K-page
    run retries from where it failed instead of re-doing finished work.
    """

    __tablename__ = "checkpoints"
    __table_args__ = (
        UniqueConstraint(
            "agent_name", "case_id", "source_file_id", name="uq_checkpoint_scope"
        ),
        Index("ix_checkpoints_case_agent", "case_id", "agent_name"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    case_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("cases.id", ondelete="CASCADE")
    )
    source_file_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("source_files.id", ondelete="CASCADE"), nullable=True
    )
    agent_name: Mapped[str] = mapped_column(String(128))

    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
