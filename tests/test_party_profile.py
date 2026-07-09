"""Party Profile: LLM boundary + domain-neutrality of the prompt (offline)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from lit_agent_studio.agents.party_profile import profile as profile_mod
from lit_agent_studio.agents.party_profile import schemas as S
from lit_agent_studio.agents.party_profile.prompts import load_prompt, render
from lit_agent_studio.agents.tools.base import ToolError
from lit_agent_studio.agents.tools.gemini import GeminiResult
from lit_agent_studio.artifacts.base import resolve_artifact_model
from lit_agent_studio.config import get_settings


@dataclass
class FakeGemini:
    data: dict
    raise_exc: Exception | None = None
    last_request: Any = None
    requests: list = field(default_factory=list)

    def run(self, request):  # noqa: ANN001
        self.last_request = request
        self.requests.append(request)
        if self.raise_exc is not None:
            raise self.raise_exc
        return GeminiResult(text="", data=self.data)


_PROFILE = {
    "entity_type": "company",
    "entity_type_basis": "described as a private limited company",
    "registration_status": "CIN U12345",
    "signatory_authority": {
        "signatory": "A. Director", "can_bind": "yes", "basis": "board resolution",
    },
    "gaps": ["no proof of the resolution attached"],
    "confidence": 0.8,
}


def test_party_profiles_registered():
    assert resolve_artifact_model("PartyProfiles") is S.PartyProfiles


# ── profile_party outcome ───────────────────────────────────────────────────────
def test_profile_party_parses():
    fake = FakeGemini(data=_PROFILE)
    res = profile_mod.profile_party(
        "Acme Ltd", "Acme", "- [obligation] pay", "doc text", "CASE", fake, get_settings()
    )
    assert res.status == "ok"
    assert res.profile.entity_type == "company"
    assert res.profile.signatory_authority.can_bind == "yes"


def test_profile_party_error_on_tool_error():
    fake = FakeGemini(data={}, raise_exc=ToolError("boom"))
    res = profile_mod.profile_party("X", "", "", "", "", fake, get_settings())
    assert res.status == "error" and res.profile is None


def test_profile_party_malformed():
    fake = FakeGemini(data={"gaps": "not-a-list"})
    res = profile_mod.profile_party("X", "", "", "", "", fake, get_settings())
    assert res.status == "malformed" and res.profile is None


def test_profile_party_injects_all_evidence_and_truncates():
    settings = get_settings()
    fake = FakeGemini(data={"entity_type": "individual"})
    long_doc = "z" * (settings.party_profile_max_chars + 4000)
    profile_mod.profile_party(
        "Mrs. C. Sulochana", "Smt. Sulochana", "- [event] signed deed",
        long_doc, "CASE CONTEXT — Parties: A vs B.", fake, settings,
    )
    user = fake.last_request.user
    assert "Mrs. C. Sulochana" in user
    assert "Smt. Sulochana" in user
    assert "signed deed" in user
    assert "CASE CONTEXT" in user
    assert user.count("z") == settings.party_profile_max_chars  # doc excerpts capped


# ── domain-neutrality guard (user: "not overfitted to this document") ────────────
def test_prompt_is_domain_neutral():
    system = load_prompt("profile")["system"].lower()
    # must explicitly frame itself as neutral
    assert "neutral" in system
    assert "jurisdiction" in system
    # must NOT hardcode anything specific to the test case / a single legal system
    for term in ["tahsildar", "rao", "chhattisgarh", "karnataka", "india", "raipur", "bangalore"]:
        assert term not in system, f"prompt leaks case-specific term: {term}"


def test_can_bind_guidance_is_signatory_specific():
    # the high-stakes field must be about the SIGNATORY's authority, defaulting to
    # unknown — not the party's inherent statutory power
    system = load_prompt("profile")["system"].lower()
    assert "signed" in system and "authority to bind" in system
    assert "not about whether the party itself holds legal or statutory power" in system
    assert 'default to can_bind = "unknown"' in system
    assert "statutory or official powers" in system  # explicit "don't infer from" rule


def test_prompt_tells_model_to_verify_apparent_type():
    system = load_prompt("profile")["system"].lower()
    assert "apparent type" in system and "verify it against the documents" in system


def test_entity_type_is_open_not_enum():
    # entity_type accepts any free string — not constrained to a fixed list
    p = S.FProfile(entity_type="cooperative society under some local statute")
    assert p.entity_type == "cooperative society under some local statute"


def test_prompt_render_substitutes():
    assert render("Party: {{ party_name }}", party_name="Acme") == "Party: Acme"
