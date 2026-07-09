"""Create/update a case from intake, and derive the AlignmentSeed."""

from __future__ import annotations

import uuid
from typing import Optional

from sqlalchemy.orm import Session

from ..artifacts.store import ArtifactStore
from ..db.models import Case, CaseProfile
from ..db.session import session_scope
from .schemas import (
    ActingFor,
    AlignmentSeed,
    MatterType,
    Party,
    PartyRole,
    Relationship,
    RelationshipType,
    matter_label,
)

_PRODUCER = "intake"
_INTAKE_FIELDS = ("acting_for", "client_party", "opposing_party", "matter_type", "forum")


def _validate(acting_for: Optional[str], matter_type: Optional[str]) -> None:
    if acting_for is not None:
        ActingFor(acting_for)  # raises ValueError on bad value
    if matter_type is not None:
        MatterType(matter_type)


def create_case(
    name: str,
    *,
    acting_for: Optional[str] = None,
    client_party: Optional[str] = None,
    opposing_party: Optional[str] = None,
    matter_type: Optional[str] = None,
    forum: Optional[str] = None,
) -> uuid.UUID:
    """Create a case + (if any intake given) its profile, and seed AlignmentSeed."""
    _validate(acting_for, matter_type)
    with session_scope() as session:
        case = Case(name=name)
        session.add(case)
        session.flush()

        intake = (acting_for, client_party, opposing_party, matter_type, forum)
        if any(v is not None for v in intake):
            session.add(
                CaseProfile(
                    case_id=case.id,
                    acting_for=acting_for,
                    client_party=client_party,
                    opposing_party=opposing_party,
                    matter_type=matter_type,
                    forum=forum,
                )
            )
            _seed_alignment(session, case.id, acting_for, client_party, opposing_party)
        return case.id


def update_intake(case_id: uuid.UUID, **fields: Optional[str]) -> None:
    """Patch intake fields (only those provided) and re-seed AlignmentSeed."""
    unknown = set(fields) - set(_INTAKE_FIELDS)
    if unknown:
        raise ValueError(f"unknown intake field(s): {sorted(unknown)}")
    _validate(fields.get("acting_for"), fields.get("matter_type"))

    with session_scope() as session:
        profile = session.get(CaseProfile, case_id)
        if profile is None:
            if session.get(Case, case_id) is None:
                raise ValueError(f"case {case_id} not found")
            profile = CaseProfile(case_id=case_id)
            session.add(profile)
        for key, value in fields.items():
            if value is not None:
                setattr(profile, key, value)
        session.flush()
        _seed_alignment(
            session, case_id, profile.acting_for, profile.client_party, profile.opposing_party
        )


def case_context_string(case_id: uuid.UUID) -> str:
    """One-line "CASE CONTEXT" (matter type + parties + forum) from the intake
    profile, for feeding LLM prompts (Annexurization, Graph Builder). Empty if no
    profile."""
    with session_scope() as session:
        p = session.get(CaseProfile, case_id)
        if p is None:
            return ""
        matter = matter_label(p.matter_type)
        acting, client, opposing, forum = (
            p.acting_for, p.client_party, p.opposing_party, p.forum,
        )
    parts: list[str] = []
    if matter:
        parts.append(f"Matter type: {matter}.")
    if acting:
        s = f"Acting for: {acting}"
        if client or opposing:
            s += f" (our client: {client or '?'}; opposing party: {opposing or '?'})"
        parts.append(s + ".")
    elif client or opposing:
        parts.append(f"Parties: {client or '?'} vs {opposing or '?'}.")
    if forum:
        parts.append(f"Forum: {forum}.")
    return ("CASE CONTEXT — " + " ".join(parts)) if parts else ""


def build_alignment_seed(
    acting_for: Optional[str],
    client_party: Optional[str],
    opposing_party: Optional[str],
) -> Optional[AlignmentSeed]:
    """The minimal who-vs-whom (client ⟷ opposing = adverse) from intake — pure.

    Needs the side (acting_for) + both party names; otherwise we can't state a
    direction, so returns None (the profile is still saved without a seed)."""
    if not (acting_for and client_party and opposing_party):
        return None
    side = ActingFor(acting_for)
    opposing_side = ActingFor.RESPONDENT if side is ActingFor.CLAIMANT else ActingFor.CLAIMANT
    return AlignmentSeed(
        represented_side=side,
        parties=[
            Party(id="p1", name=client_party, role=PartyRole.OUR_CLIENT, side=side),
            Party(id="p2", name=opposing_party, role=PartyRole.OPPOSING, side=opposing_side),
        ],
        relationships=[
            Relationship(
                party_a="p1", party_b="p2", type=RelationshipType.ADVERSE,
                note="from intake form",
            )
        ],
    )


def _seed_alignment(
    session: Session,
    case_id: uuid.UUID,
    acting_for: Optional[str],
    client_party: Optional[str],
    opposing_party: Optional[str],
) -> None:
    seed = build_alignment_seed(acting_for, client_party, opposing_party)
    if seed is None:
        return
    ArtifactStore().save(
        session, case_id=case_id, model=seed, producer_agent=_PRODUCER, source_file_id=None
    )
