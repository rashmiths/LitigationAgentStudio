"""Per-segment fact-graph extraction (Gemini)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from ...config import Settings
from .prompts import load_prompt, render
from .schemas import GraphFragment


def merge_fragments(fragments: list[GraphFragment]) -> GraphFragment:
    """Combine the fragments of a windowed (large) segment into one. Event/cause refs
    are namespaced per window so identical local refs ("e1") across windows don't
    collide; party dedup happens later when nodes are built. No content is dropped."""
    if len(fragments) == 1:
        return fragments[0]
    parties, obligations, events, cause_links = [], [], [], []
    for i, f in enumerate(fragments):
        parties.extend(f.parties)
        obligations.extend(f.obligations)
        for ev in f.events:
            events.append(ev.model_copy(update={"ref": f"w{i}:{ev.ref}"}) if ev.ref else ev)
        for cl in f.cause_links:
            cause_links.append(cl.model_copy(
                update={"cause": f"w{i}:{cl.cause}", "effect": f"w{i}:{cl.effect}"}
            ))
    return GraphFragment(
        parties=parties, obligations=obligations, events=events, cause_links=cause_links
    )


@dataclass
class ExtractResult:
    """Outcome of one segment's extraction. `status` lets the caller tell a genuine
    empty result (`ok`) apart from a recoverable failure — so a transient LLM error
    is retried on a later run instead of silently dropping the segment's facts.

    * ``ok``        — got a valid fragment (possibly empty); done.
    * ``error``     — the Gemini call failed (after its own backoff retries).
    * ``malformed`` — got a response, but it didn't parse into a GraphFragment.
    """

    status: str
    fragment: Optional[GraphFragment] = None
    detail: str = ""


def extract_fragment(
    document_text: str,
    doc_context: str,
    case_context: str,
    gemini_tool,  # type: ignore[no-untyped-def]
    settings: Settings,
) -> ExtractResult:
    """Extract parties/obligations/events from one segment. Never raises — the
    outcome (ok/error/malformed) is returned so the agent can retry vs. accept."""
    from ..tools.base import ToolError
    from ..tools.gemini import GeminiRequest

    prompt = load_prompt("extract")
    text = (document_text or "")[: settings.graph_extract_max_chars]
    user = render(
        prompt["user"],
        case_context=case_context,
        doc_context=doc_context,
        document_text=text,
    )
    try:
        result = gemini_tool.run(
            GeminiRequest(
                system=prompt["system"],
                user=user,
                model=settings.graph_extract_model,
                temperature=0.0,
                max_output_tokens=24000,  # dense segments emit many parties/facts
                response_schema=GraphFragment,
            )
        )
    except ToolError as exc:
        return ExtractResult(status="error", detail=str(exc)[:300])
    try:
        return ExtractResult(status="ok", fragment=GraphFragment.model_validate(result.data))
    except Exception as exc:  # noqa: BLE001 - malformed response non-fatal, but recorded
        return ExtractResult(status="malformed", detail=str(exc)[:300])
