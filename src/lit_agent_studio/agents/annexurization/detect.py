"""Windowed LLM boundary signal (Signal C) + assembly into candidates.

Pages are tiled into windows of `window` DECIDE pages, each preceded by up to
`context` read-only CONTEXT pages (so a document split across a window seam isn't
double-reported). Weak-OCR DECIDE pages attach the page image the Normalizer
already rendered (via `image_uri`) — no re-rendering.

The agent drives the per-window loop and checkpoints each window's votes; this
module provides the pure pieces (window layout, prompt text, vote→candidate).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional

from pydantic import BaseModel, Field

from ...config import Settings
from ..normalizer.schemas import PageText
from .prompts import load_prompt, render
from .schemas import BoundaryCandidate


# Structured output schema the detect LLM must return.
class _Start(BaseModel):
    page: int
    doc_type: str = ""
    annexure_id: str = ""
    confidence: float = 0.0


class DetectStarts(BaseModel):
    starts: list[_Start] = Field(default_factory=list)


@dataclass
class Window:
    index: int
    decide_pages: list[int]  # global 1-based page numbers to decide on
    context_pages: list[int]  # global 1-based read-only lead-in pages


def build_windows(page_numbers: list[int], window: int, context: int) -> list[Window]:
    """Tile sorted page numbers into DECIDE windows with CONTEXT lead-ins."""
    ordered = sorted(page_numbers)
    windows: list[Window] = []
    for i in range(0, len(ordered), window):
        decide = ordered[i : i + window]
        ctx = ordered[max(0, i - context) : i]
        windows.append(Window(index=len(windows), decide_pages=decide, context_pages=ctx))
    return windows


def is_weak(page: PageText, weak_conf: float, weak_minchars: int) -> bool:
    """A page whose OCR is shaky enough to warrant attaching its image."""
    if 0.0 < page.confidence < weak_conf:
        return True
    return len((page.text or "").strip()) < weak_minchars


def _page_block(page: PageText, decide: bool, chars_per_page: int) -> str:
    tag = "DECIDE" if decide else "CONTEXT"
    langs = ",".join(ls.language for ls in page.languages) or "?"
    body = (page.text or "").strip()[:chars_per_page]
    if not body:
        body = "[no text extracted — likely image/handwriting only]"
    header = (
        f"===== PAGE {page.page_number} [{tag}] "
        f"(ocr_conf={page.confidence:.2f}, lang={langs}) ====="
    )
    return f"{header}\n{body}"


def build_window_text(
    window: Window, pages_by_number: dict[int, PageText], chars_per_page: int
) -> str:
    """Assemble the per-window user message (CONTEXT pages then DECIDE pages)."""
    decide_set = set(window.decide_pages)
    lo = window.context_pages[0] if window.context_pages else window.decide_pages[0]
    hi = window.decide_pages[-1]
    lines = [
        f"WINDOW pages {lo}–{hi}. DECIDE pages: "
        f"{window.decide_pages[0]}–{window.decide_pages[-1]}. "
        "Report ONLY DECIDE pages that begin a new document.",
        "",
    ]
    for pn in window.context_pages + window.decide_pages:
        page = pages_by_number.get(pn)
        if page is None:
            continue
        lines.append(_page_block(page, decide=pn in decide_set, chars_per_page=chars_per_page))
        lines.append("")
    return "\n".join(lines)


def weak_decide_pages(
    window: Window,
    pages_by_number: dict[int, PageText],
    weak_conf: float,
    weak_minchars: int,
) -> list[int]:
    """DECIDE pages in this window whose OCR is weak (→ attach their images)."""
    weak: list[int] = []
    for pn in window.decide_pages:
        page = pages_by_number.get(pn)
        if page is not None and is_weak(page, weak_conf, weak_minchars):
            weak.append(pn)
    return weak


def votes_to_candidates(votes: list[dict]) -> list[BoundaryCandidate]:
    """Convert raw LLM start-votes (across all windows) into candidates.

    Dedup by page keeping the highest confidence; force page 1 with confidence 1.0.
    """
    best: dict[int, dict] = {}
    for v in votes:
        page = int(v.get("page", 0))
        if page < 1:
            continue
        conf = float(v.get("confidence", 0.0))
        if page not in best or conf > best[page]["confidence"]:
            best[page] = {"confidence": conf, "title": _vote_title(v)}

    best.setdefault(1, {"confidence": 1.0, "title": None})
    best[1]["confidence"] = max(best[1]["confidence"], 1.0)

    return [
        BoundaryCandidate(
            signal_kind="llm", page=page, confidence=info["confidence"], title=info["title"]
        )
        for page, info in sorted(best.items())
    ]


def _vote_title(vote: dict) -> Optional[str]:
    doc_type = (vote.get("doc_type") or "").strip()
    annex = (vote.get("annexure_id") or "").strip()
    if doc_type and annex:
        return f"{doc_type} {annex}".strip()
    return doc_type or annex or None


# Type of the callable the agent passes to fetch a page image (bytes) by page no.
ImageLoader = Callable[[int], Optional[bytes]]


@dataclass
class DetectWindowResult:
    votes: list[dict] = field(default_factory=list)


def detect_window(
    window: Window,
    pages_by_number: dict[int, PageText],
    gemini_tool,  # type: ignore[no-untyped-def]
    settings: Settings,
    image_loader: Optional[ImageLoader] = None,
    case_context: str = "",
) -> list[dict]:
    """Run the boundary LLM on one window; return votes for its DECIDE pages."""
    from ..tools.gemini import GeminiImage, GeminiRequest

    prompt = load_prompt("detect")
    user_text = render(
        prompt["user"],
        case_context=case_context,
        window_text=build_window_text(
            window, pages_by_number, settings.annex_detect_chars_per_page
        ),
    )

    images: list[GeminiImage] = []
    if image_loader is not None:
        for pn in weak_decide_pages(
            window, pages_by_number, settings.annex_weak_ocr_conf, settings.annex_weak_ocr_minchars
        ):
            data = image_loader(pn)
            if data:
                images.append(GeminiImage(data=data))

    result = gemini_tool.run(
        GeminiRequest(
            system=prompt["system"],
            user=user_text,
            model=settings.gemini_boundary_model,
            images=images,
            temperature=0.0,
            response_schema=DetectStarts,
        )
    )

    decide_set = set(window.decide_pages)
    votes = [v for v in result.data.get("starts", []) if int(v.get("page", 0)) in decide_set]
    return votes
