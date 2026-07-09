"""Intake: AlignmentSeed derivation + validation (pure, offline)."""

from __future__ import annotations

import pytest

from lit_agent_studio.artifacts.base import resolve_artifact_model
from lit_agent_studio.intake.schemas import (
    ActingFor,
    AlignmentSeed,
    MatterType,
    PartyRole,
    RelationshipType,
    matter_label,
)
from lit_agent_studio.intake.service import _validate, build_alignment_seed


def test_alignment_seed_registered():
    assert resolve_artifact_model("AlignmentSeed") is AlignmentSeed


def test_build_alignment_seed_claimant():
    seed = build_alignment_seed("claimant", "Acme Pvt Ltd", "Globex Corp")
    assert seed is not None
    assert seed.represented_side is ActingFor.CLAIMANT
    by_role = {p.role: p for p in seed.parties}
    assert by_role[PartyRole.OUR_CLIENT].name == "Acme Pvt Ltd"
    assert by_role[PartyRole.OUR_CLIENT].side is ActingFor.CLAIMANT
    assert by_role[PartyRole.OPPOSING].name == "Globex Corp"
    assert by_role[PartyRole.OPPOSING].side is ActingFor.RESPONDENT  # flipped
    assert seed.relationships[0].type is RelationshipType.ADVERSE


def test_build_alignment_seed_respondent_flips_side():
    seed = build_alignment_seed("respondent", "Us", "Them")
    opposing = next(p for p in seed.parties if p.role is PartyRole.OPPOSING)
    assert opposing.side is ActingFor.CLAIMANT  # opposite of respondent


def test_build_alignment_seed_skips_when_incomplete():
    assert build_alignment_seed("claimant", "Acme", None) is None
    assert build_alignment_seed(None, "Acme", "Globex") is None


def test_validate_rejects_bad_enums():
    with pytest.raises(ValueError):
        _validate("plaintiff", None)  # not claimant/respondent
    with pytest.raises(ValueError):
        _validate(None, "tort")  # not a MatterType
    _validate("claimant", "property")  # valid → no raise


def test_matter_label():
    assert matter_label("construction_epc") == "Construction / EPC dispute"
    assert matter_label(None) is None


def test_matter_type_values():
    assert {m.value for m in MatterType} == {
        "construction_epc", "money_recovery", "property", "contract", "commercial",
    }
