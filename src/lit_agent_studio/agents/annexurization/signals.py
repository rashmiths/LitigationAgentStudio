"""Deterministic boundary signals: PDF outline (Signal A) + cover pages (B).

The third signal (windowed LLM vote) lives in detect.py because it needs the
Gemini tool. These two are pure functions over data the Normalizer already
produced (`NormalizedDocs.outline` and per-page text), so they cost nothing and
are fully testable offline.
"""

from __future__ import annotations

import re

from ..normalizer.schemas import NormalizedDocs, OutlineEntry, PageText
from .schemas import BoundaryCandidate

# A page opening with an exhibit/annexure marker is a strong cover cue.
_MARKER_RE = re.compile(
    r"\b(Annexure|Exhibit|Appendix|Annex)[\s\-:#]*([A-Z0-9IVXLCDM\-]+)?",
    re.IGNORECASE,
)
# A few common date shapes (numeric + month-name).
_DATE_RE = re.compile(
    r"\b(\d{1,2}[/-]\d{1,2}[/-]\d{2,4}"
    r"|\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{4})\b",
    re.IGNORECASE,
)

_COVER_THRESHOLD = 0.5


def bookmark_candidates(outline: list[OutlineEntry]) -> list[BoundaryCandidate]:
    """Signal A: every top-level PDF bookmark starts a document (conf 0.95)."""
    out: list[BoundaryCandidate] = []
    for entry in outline:
        if entry.level == 0:
            out.append(
                BoundaryCandidate(
                    signal_kind="bookmark",
                    page=entry.page_number,
                    confidence=0.95,
                    title=entry.title or None,
                )
            )
    return out


def _cover_score(text: str, prev_len: int) -> tuple[float, str | None]:
    """Score a page on how much it looks like a new document's cover/first page."""
    body = (text or "").strip()
    n = len(body)
    score = 0.0
    title: str | None = None

    if n < 200:
        score += 0.4
    elif n < 600:
        score += 0.2

    marker = _MARKER_RE.search(body)
    if marker:
        score += 0.4
        title = marker.group(0).strip()

    if _DATE_RE.search(body):
        score += 0.1

    # A dense page followed by a sparse one often marks a separator/cover.
    if prev_len > 1000 and n < 300:
        score += 0.2

    return min(score, 1.0), title


def cover_candidates(pages: list[PageText]) -> list[BoundaryCandidate]:
    """Signal B: per-page cover-feature scoring (threshold 0.5).

    Page 1 is always offered as a weak candidate (conf 0.6) so a bundle with no
    other cue still has a start.
    """
    out: list[BoundaryCandidate] = []
    prev_len = 0
    flagged_page_1 = False
    for page in pages:
        score, title = _cover_score(page.text, prev_len)
        if score >= _COVER_THRESHOLD:
            out.append(
                BoundaryCandidate(
                    signal_kind="cover",
                    page=page.page_number,
                    confidence=score,
                    title=title,
                )
            )
            if page.page_number == 1:
                flagged_page_1 = True
        prev_len = len((page.text or "").strip())

    if not flagged_page_1 and pages:
        out.append(
            BoundaryCandidate(signal_kind="cover", page=1, confidence=0.6, title=None)
        )
    return out


def origin_candidates(doc: NormalizedDocs) -> list[BoundaryCandidate]:
    """Forced boundaries (Q4 Option A): every change of `origin` starts a new
    document — an email body and each attachment are distinct units. Confidence
    1.0 because the Normalizer already established these as separate sources."""
    out: list[BoundaryCandidate] = []
    last_origin: str | None = None
    for page in doc.pages:
        if page.origin != last_origin:
            label = None if page.origin == "primary" else page.origin
            out.append(
                BoundaryCandidate(
                    signal_kind="bookmark",  # treated as a hard signal in reconcile
                    page=page.page_number,
                    confidence=1.0,
                    title=label,
                )
            )
            last_origin = page.origin
    return out
