"""Intake enums + the AlignmentSeed artifact."""

from __future__ import annotations

import enum
from typing import Optional

from pydantic import BaseModel, Field

from ..artifacts.base import ArtifactModel


class ActingFor(str, enum.Enum):
    """Which side the lawyer (counsel) represents."""

    CLAIMANT = "claimant"
    RESPONDENT = "respondent"


class MatterType(str, enum.Enum):
    """Type of matter (from the intake form). Stored as case metadata; also fed
    as context into Annexurization's LLM prompts (does NOT change the taxonomy)."""

    CONSTRUCTION_EPC = "construction_epc"
    MONEY_RECOVERY = "money_recovery"
    PROPERTY = "property"
    CONTRACT = "contract"
    COMMERCIAL = "commercial"


_MATTER_LABELS = {
    MatterType.CONSTRUCTION_EPC: "Construction / EPC dispute",
    MatterType.MONEY_RECOVERY: "Money recovery",
    MatterType.PROPERTY: "Property dispute",
    MatterType.CONTRACT: "Contract dispute",
    MatterType.COMMERCIAL: "Commercial",
}


def matter_label(matter_type: Optional[str]) -> Optional[str]:
    """Human label for a matter type value (for prompts/UI)."""
    if not matter_type:
        return None
    try:
        return _MATTER_LABELS[MatterType(matter_type)]
    except ValueError:
        return matter_type


class RelationshipType(str, enum.Enum):
    ADVERSE = "adverse"  # opposing sides
    CO_PARTY = "co_party"  # same side, distinct party
    ALIGNED = "aligned"  # interests aligned (not necessarily co-party)
    NEUTRAL = "neutral"


class PartyRole(str, enum.Enum):
    OUR_CLIENT = "our_client"
    OPPOSING = "opposing"
    OTHER = "other"


class Party(BaseModel):
    """A person/company in the dispute (seeded from intake; enriched later)."""

    id: str  # stable local id, e.g. "p1"
    name: str
    role: PartyRole = PartyRole.OTHER
    side: Optional[ActingFor] = None  # which side this party is on, if known


class Relationship(BaseModel):
    """A typed relationship between two parties (the who-vs-whom edge)."""

    party_a: str  # Party.id
    party_b: str  # Party.id
    type: RelationshipType
    note: Optional[str] = None


class AlignmentSeed(ArtifactModel):
    """The initial who-vs-whom map (case-level), from the intake form.

    Consumed by Graph Builder to colour the dispute graph by alignment. It is a
    *seed* — Graph Builder/Counsel add parties + relationships as they surface.
    """

    artifact_type = "AlignmentSeed"
    schema_version = "1"

    represented_side: ActingFor  # the side our client is on (acting_for)
    parties: list[Party] = Field(default_factory=list)
    relationships: list[Relationship] = Field(default_factory=list)
    source: str = "intake_form"
