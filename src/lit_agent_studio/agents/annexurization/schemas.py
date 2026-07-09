"""Typed schemas for Annexurization: the AnnexureSet artifact + working models."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from pydantic import BaseModel, Field

from ...artifacts.base import ArtifactModel
from ..normalizer.schemas import LanguageShare

# ── Detection working models (in-memory, not persisted as artifacts) ──────────


@dataclass
class BoundaryCandidate:
    """A single signal's vote that a document begins on `page` (1-based global)."""

    signal_kind: str  # "bookmark" | "cover" | "llm"
    page: int
    confidence: float
    title: Optional[str] = None


@dataclass
class Boundary:
    """A reconciled, accepted document boundary (one segment)."""

    seq: int  # 0-based order within the file
    start_page: int  # 1-based inclusive, global within NormalizedDocs
    end_page: int  # 1-based inclusive
    confidence: float
    title: Optional[str] = None
    is_phantom: bool = False  # forced page-1 fill, not a real detection


# ── Enrichment structured-output schema (what the enrich LLM must return) ─────


class ExtractedSummary(BaseModel):
    one_line: str = ""
    paragraph: str = ""


class FileCategory(BaseModel):
    category: Optional[str] = None
    sub_category: Optional[str] = None
    confidence: Optional[float] = None


class StandaloneItem(BaseModel):
    """Spec requirement: flag documents that carry legal weight on their own."""

    is_standalone_legal_item: bool = False
    kind: Optional[str] = None  # e.g. "bank_guarantee", "title_deed", "promissory_note"
    status: Optional[str] = None  # best-effort: "live"/"expired"/"registered"/...


class Signatory(BaseModel):
    name: Optional[str] = None
    designation: Optional[str] = None


class Extracted(BaseModel):
    """Per-segment labelling result. Every field optional so a partial LLM
    response still validates (the reference's resilience rule)."""

    short_descriptive_name: str = ""
    summary: ExtractedSummary = Field(default_factory=ExtractedSummary)
    file_category: Optional[FileCategory] = None
    standalone: StandaloneItem = Field(default_factory=StandaloneItem)
    issuing_authority: Optional[str] = None
    reference_number: Optional[str] = None
    date_of_issue_text: Optional[str] = None
    date_of_issue_normalized: Optional[str] = None
    subject: Optional[str] = None
    recipient: Optional[str] = None
    signatories: list[Signatory] = Field(default_factory=list)


# ── The persisted artifact ────────────────────────────────────────────────────


class Segment(BaseModel):
    """One labelled, classified document unit — a contiguous page range over the
    file's NormalizedDocs. Addressable; downstream citations point at it."""

    segment_id: str
    seq: int
    label: str  # "Document A" or the detected title

    start_page: int = Field(ge=1)  # global 1-based within NormalizedDocs
    end_page: int = Field(ge=1)
    detection_confidence: float = Field(ge=0.0, le=1.0)
    title: Optional[str] = None
    is_phantom: bool = False
    origin: str = "primary"  # origin of the start page

    # ── enrichment (populated in the enrich step; null until then) ──
    enrich_status: str = "pending"  # pending | done | failed
    short_name: Optional[str] = None
    category: Optional[str] = None
    sub_category: Optional[str] = None
    classification_confidence: Optional[float] = None
    summary_one_line: Optional[str] = None
    summary_paragraph: Optional[str] = None

    # spec: stand-alone legal items + status
    is_standalone_legal_item: bool = False
    standalone_kind: Optional[str] = None
    standalone_status: Optional[str] = None

    languages: list[LanguageShare] = Field(default_factory=list)
    enrichment: dict = Field(default_factory=dict)  # full Extracted JSON


class AnnexureSet(ArtifactModel):
    """Labelled, classified document units for ONE source file.

    Produced by Annexurization; consumed by Graph Builder, Timeline, Gap &
    Confidence, and the final draft (citations point back to segment labels).
    Stored per source file (like NormalizedDocs); downstream reads all current
    AnnexureSet rows in the case to get the full corpus.
    """

    artifact_type = "AnnexureSet"
    schema_version = "1"

    source_file_id: str
    original_filename: str
    taxonomy_profile: str = "general"

    segments: list[Segment]

    page_count: int = 0
    segment_count: int = 0
    standalone_count: int = 0
    warnings: list[str] = Field(default_factory=list)
