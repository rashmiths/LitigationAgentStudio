"""Per-segment enrichment: structured metadata + summary + classification.

Labels one segment with gemini-2.5-flash. Long segments are sampled head+tail
(parties/refs/dates live at the head; signatures/dates at the tail). Weak-OCR
pages attach the Normalizer's stored page image. Classification is validated
against the active taxonomy and is non-fatal — a bad pair is dropped, the rest of
the metadata survives.
"""

from __future__ import annotations

from typing import Callable, Optional

from ...config import Settings
from ..normalizer.schemas import PageText
from .prompts import load_prompt, render
from .schemas import Extracted
from .taxonomy import TaxonomyProfile

ImageLoader = Callable[[int], Optional[bytes]]


def sample_pages(
    start_page: int, end_page: int, max_pages: int, tail_pages: int
) -> list[int]:
    """Head+tail page sampling for long segments (1-based, inclusive)."""
    all_pages = list(range(start_page, end_page + 1))
    if len(all_pages) <= max_pages:
        return all_pages
    head = all_pages[: max_pages - tail_pages]
    tail = all_pages[-tail_pages:]
    return head + tail


def build_document_text(
    page_numbers: list[int], pages_by_number: dict[int, PageText], sampled: bool
) -> str:
    """Assemble the segment's text as per-page blocks (full text per page)."""
    lines: list[str] = []
    if sampled:
        lines.append("[Only the first and last pages of a long document are shown.]\n")
    for pn in page_numbers:
        page = pages_by_number.get(pn)
        body = (page.text or "").strip() if page else ""
        if not body:
            body = "[no text extracted — likely image/handwriting only]"
        lines.append(f"===== PAGE {pn} =====\n{body}")
        lines.append("")
    return "\n".join(lines)


def enrich_segment(
    start_page: int,
    end_page: int,
    pages_by_number: dict[int, PageText],
    gemini_tool,  # type: ignore[no-untyped-def]
    settings: Settings,
    taxonomy: TaxonomyProfile,
    image_loader: Optional[ImageLoader] = None,
    case_context: str = "",
) -> Optional[Extracted]:
    """Label one segment. Returns Extracted, or None if the LLM call fails."""
    from ..tools.base import ToolError
    from ..tools.gemini import GeminiImage, GeminiRequest

    full = list(range(start_page, end_page + 1))
    sampled_pages = sample_pages(
        start_page, end_page, settings.annex_label_max_pages, settings.annex_label_tail_pages
    )
    is_sampled = len(sampled_pages) < len(full)

    prompt = load_prompt("enrich")
    user_text = render(
        prompt["user"],
        case_context=case_context,
        document_text=build_document_text(sampled_pages, pages_by_number, is_sampled),
    )
    system_text = render(prompt["system"], taxonomy=taxonomy.to_prompt_text())

    images: list[GeminiImage] = []
    if image_loader is not None:
        for pn in sampled_pages:
            page = pages_by_number.get(pn)
            if page is None:
                continue
            weak = 0.0 < page.confidence < settings.annex_weak_ocr_conf or len(
                (page.text or "").strip()
            ) < settings.annex_weak_ocr_minchars
            if weak:
                data = image_loader(pn)
                if data:
                    images.append(GeminiImage(data=data))

    try:
        result = gemini_tool.run(
            GeminiRequest(
                system=system_text,
                user=user_text,
                model=settings.gemini_enrich_model,
                images=images,
                temperature=0.0,
                max_output_tokens=4096,
                response_schema=Extracted,
            )
        )
    except ToolError:
        return None

    try:
        return Extracted.model_validate(result.data)
    except Exception:  # noqa: BLE001 - resilient: a malformed response is non-fatal
        return None


def validated_classification(
    extracted: Extracted, taxonomy: TaxonomyProfile
) -> tuple[Optional[str], Optional[str], Optional[float]]:
    """Return (category, sub_category, confidence) only if the pair is valid in
    the taxonomy; otherwise (None, None, None) — non-fatal drop."""
    fc = extracted.file_category
    if fc is None or not fc.category or not fc.sub_category:
        return (None, None, None)
    if not taxonomy.is_valid_pair(fc.category, fc.sub_category):
        return (None, None, None)
    return (fc.category, fc.sub_category, fc.confidence)
