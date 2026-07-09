"""Per-party profiling (Gemini)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from ...config import Settings
from .prompts import load_prompt, render
from .schemas import FProfile


@dataclass
class ProfileResult:
    """Outcome of profiling one party. `status` lets the agent retry a transient LLM
    error instead of dropping the party (same pattern as Graph Builder extraction):
    ``ok`` (valid profile) | ``error`` (LLM call failed) | ``malformed`` (unparseable)."""

    status: str
    profile: Optional[FProfile] = None
    detail: str = ""


def profile_party(
    party_name: str,
    aliases: str,
    graph_context: str,
    doc_text: str,
    case_context: str,
    gemini_tool,  # type: ignore[no-untyped-def]
    settings: Settings,
) -> ProfileResult:
    """Profile one party from its graph neighbourhood + document excerpts. Never
    raises — the outcome is returned so the agent can retry vs. accept."""
    from ..tools.base import ToolError
    from ..tools.gemini import GeminiRequest

    prompt = load_prompt("profile")
    user = render(
        prompt["user"],
        case_context=case_context,
        party_name=party_name,
        aliases=aliases or "(none)",
        graph_context=graph_context or "(nothing recorded)",
        doc_text=(doc_text or "")[: settings.party_profile_max_chars] or "(no excerpts)",
    )
    try:
        result = gemini_tool.run(
            GeminiRequest(
                system=prompt["system"],
                user=user,
                model=settings.party_profile_model,
                temperature=0.0,
                max_output_tokens=8192,
                response_schema=FProfile,
            )
        )
    except ToolError as exc:
        return ProfileResult(status="error", detail=str(exc)[:300])
    try:
        return ProfileResult(status="ok", profile=FProfile.model_validate(result.data))
    except Exception as exc:  # noqa: BLE001 - malformed response non-fatal, but recorded
        return ProfileResult(status="malformed", detail=str(exc)[:300])
