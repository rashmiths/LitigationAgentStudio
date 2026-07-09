"""Party Profile schemas — the LLM output + the persisted PartyProfiles artifact.

DOMAIN- AND JURISDICTION-NEUTRAL by design (spec rule #5): `entity_type`,
`special_status`, etc. are OPEN free-text, never a closed enum tied to one legal
system. Nothing here is specific to any matter, country, or party kind.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from ...artifacts.base import ArtifactModel

# who-can-bind verdict — the one small controlled vocabulary (genuinely universal)
CAN_BIND_YES = "yes"
CAN_BIND_NO = "no"
CAN_BIND_UNKNOWN = "unknown"


# ── LLM output (one party) ────────────────────────────────────────────────────
class FAuthority(BaseModel):
    signatory: str = ""  # who signed on the party's behalf, if the evidence shows it
    can_bind: str = CAN_BIND_UNKNOWN  # yes | no | unknown
    basis: str = ""  # evidence / reasoning for the verdict
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)


class FProfile(BaseModel):
    """What the LLM returns for ONE party. `entity_type` is OPEN free text (the model
    picks the term that fits — individual, company, partnership, trust, society,
    government body, statutory authority, …), never constrained to a fixed list."""

    entity_type: str = "unknown"
    entity_type_basis: str = ""
    registration_status: str = ""  # any registration/incorporation/identifier, verbatim
    special_status: str = ""  # any official status that changes applicable rules; else ""
    signatory_authority: FAuthority = Field(default_factory=FAuthority)
    gaps: list[str] = Field(default_factory=list)  # missing evidence to flag for review
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)


# ── Persisted profile (one canonical party) ───────────────────────────────────
class PartyProfile(BaseModel):
    party_node_id: str  # canonical GraphNode id
    name: str
    aliases: list[str] = Field(default_factory=list)
    entity_type: str = "unknown"
    entity_type_basis: str = ""
    registration_status: str = ""
    special_status: str = ""
    signatory: str = ""
    can_bind: str = CAN_BIND_UNKNOWN
    authority_basis: str = ""
    gaps: list[str] = Field(default_factory=list)
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    source_segment_ids: list[str] = Field(default_factory=list)


class PartyProfiles(ArtifactModel):
    """Case-level snapshot: one profile per canonical party. Downstream (Relevant-Law
    Finder, Gap & Confidence, law/argument stages) reads this."""

    artifact_type = "PartyProfiles"
    schema_version = "1"

    profiles: list[PartyProfile] = Field(default_factory=list)
    party_count: int = 0
    warnings: list[str] = Field(default_factory=list)
