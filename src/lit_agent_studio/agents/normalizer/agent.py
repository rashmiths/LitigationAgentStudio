"""Normalizer agent — precursor #1.

Loop (per the spec): per file → per page → extract & clean → retry low-confidence
pages → stop when all files done. Produces one ``NormalizedDocs`` artifact per
source file and marks the file ``normalized``.

Reuse: re-running the agent only touches files not yet normalized (status in
uploaded/failed), so newly added uploads are picked up incrementally.
"""

from __future__ import annotations

import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Optional

from pydantic import BaseModel
from sqlalchemy import select

from ...db.models import SourceFile
from ...db.session import session_scope
from ...storage import keys
from ..base import Agent, AgentContext, AgentResult
from ..tools.file_read import FileReadRequest, FileReadTool
from ..tools.language_detect import LangDetectRequest, LanguageDetectTool
from ..tools.ocr import OcrRequest, OcrResult, OcrTool
from . import textio
from .clean import clean_text, word_count
from .extractors import extract
from .extractors.base import RawOutline, RawPage
from .extractors.pdf import render_pdf_page
from .schemas import (
    ExtractionMethod,
    FileType,
    LanguageShare,
    NormalizedDocs,
    OutlineEntry,
    PageText,
)

_PAGE_SEPARATOR = "\n\n\f\n\n"  # form-feed separated, so page joins are findable
_MAX_ATTACHMENT_DEPTH = 3

# Outcome statuses (distinct from success, so unsupported/empty files don't
# masquerade as `normalized` — and they're held back from Annexurization, which
# only consumes `normalized`).
_STATUS_COUNTER = {
    "normalized": "files_done",
    "unsupported": "files_unsupported",
    "empty": "files_empty",
}


class _LlmBudget:
    """Thread-safe per-document cap on LLM-vision escalations (bounds cost)."""

    def __init__(self, limit: int) -> None:
        self._remaining = limit
        self._lock = threading.Lock()

    def take(self) -> bool:
        with self._lock:
            if self._remaining <= 0:
                return False
            self._remaining -= 1
            return True


class _VisionText(BaseModel):
    """Structured output for LLM-vision transcription."""

    text: str = ""


def _outcome_status(detected_file_type: FileType, page_count: int) -> str:
    """`unsupported` = a format we can't read (→ user should convert to PDF);
    `empty` = a known type that yielded no pages (corrupt/blank); else
    `normalized`."""
    if detected_file_type is FileType.UNKNOWN:
        return "unsupported"
    if page_count == 0:
        return "empty"
    return "normalized"


class NormalizerAgent(Agent):
    name = "normalizer"
    produces = ("NormalizedDocs",)

    def __init__(self, tools) -> None:  # type: ignore[no-untyped-def]
        super().__init__(tools)
        # Fail fast if wired without its required tools.
        for required in ("file_read", "ocr", "language_detect"):
            self.tool(required)

    # ── main loop ──────────────────────────────────────────────────────────────
    def _run(self, ctx: AgentContext) -> AgentResult:
        pending = self._pending_files(ctx.case_id)
        self.log.info("%d file(s) to normalize", len(pending))

        stats = {
            "files_total": len(pending),
            "files_done": 0,
            "files_failed": 0,
            "files_unsupported": 0,
            "files_empty": 0,
            "pages_total": 0,
            "pages_ocr": 0,
            "pages_retried": 0,
            "pages_llm_vision": 0,
            "pages_low_confidence": 0,
        }
        produced: list[uuid.UUID] = []

        for sf in pending:
            try:
                artifact_id, status = self._normalize_one(ctx, sf, stats)
                produced.append(artifact_id)
                self._set_status(sf["id"], status)
                stats[_STATUS_COUNTER[status]] += 1
            except Exception:  # noqa: BLE001 - isolate per-file failures
                stats["files_failed"] += 1
                self.log.exception("file %s failed", sf["original_filename"])
                self._set_status(sf["id"], "failed")
                # continue with the rest of the corpus

        return AgentResult(
            agent_name=self.name,
            status="done",
            produced_artifact_ids=produced,
            stats=stats,
        )

    # ── per-file entrypoint (for orchestrator / API; one file per call) ──────────
    def normalize_file(self, ctx: AgentContext, source_file_id: uuid.UUID) -> dict:
        """Normalize a single file. Resumable (skips already-OCR'd pages),
        idempotent, and **audited** (writes an AgentRun) so orchestrator-driven
        runs leave a trail just like the batch `run()`."""
        stats: dict = {
            "source_file_id": str(source_file_id),
            "pages_total": 0, "pages_ocr": 0, "pages_retried": 0,
            "pages_llm_vision": 0, "pages_low_confidence": 0,
        }
        try:
            with self.audited_run(ctx.case_id, stats):
                sf = self._load_source_file(source_file_id)
                _artifact_id, status = self._normalize_one(ctx, sf, stats)
                self._set_status(source_file_id, status)
                stats["status"] = status
        except Exception:
            self._set_status(source_file_id, "failed")
            raise
        return stats

    def _load_source_file(self, source_file_id: uuid.UUID) -> dict:
        with session_scope() as session:
            row = session.get(SourceFile, source_file_id)
            if row is None:
                raise RuntimeError(f"source file {source_file_id} not found")
            return {
                "id": str(row.id),
                "storage_uri": row.storage_uri,
                "original_filename": row.original_filename,
                "declared_mime_type": row.declared_mime_type,
            }

    # ── per-file ───────────────────────────────────────────────────────────────
    def _normalize_one(self, ctx: AgentContext, sf: dict, stats: dict) -> tuple[uuid.UUID, str]:
        file_read: FileReadTool = self.tool("file_read")  # type: ignore[assignment]
        data = file_read.run(FileReadRequest(uri=sf["storage_uri"])).data

        gathered, raw_outline, top_type, warnings = self._gather(
            ctx, data, sf["original_filename"], origin=None, depth=0
        )

        threshold = ctx.settings.ocr_confidence_threshold
        source_file_id = uuid.UUID(sf["id"])
        total = len(gathered)
        stats["pages_total"] += total

        # Phase 1: resolve pages concurrently — OCR is network-bound, so a thread
        # pool turns ~N serial Document AI calls into N/workers wall-clock time.
        # Resume: a page whose OCR sidecar already exists is done — load it
        # instead of re-rendering + re-OCRing (key for huge scanned bundles).
        try:
            done_keys = set(
                ctx.storage.list_keys(keys.page_ocr_prefix(ctx.case_id, source_file_id))
            )
        except Exception as exc:  # noqa: BLE001 - resume scan is best-effort
            self.log.warning("resume scan failed (%s); processing all pages", exc)
            done_keys = set()
        ocr_count = sum(1 for r in gathered if r.needs_ocr)
        workers = max(1, ctx.settings.ocr_workers)

        resolved: list = [None] * total
        todo: list[int] = []
        for idx, raw in enumerate(gathered):
            sidecar = keys.page_ocr_key(ctx.case_id, source_file_id, idx + 1)
            cached = None
            if raw.needs_ocr and sidecar in done_keys:
                cached = self._load_sidecar_safe(ctx, sidecar, idx + 1)
            if cached is not None:
                resolved[idx] = cached
            else:
                todo.append(idx)  # not done, or sidecar unreadable → (re-)OCR it

        llm_budget = _LlmBudget(ctx.settings.llm_ocr_max_pages)  # per-doc LLM cap

        already = total - len(todo)
        if ocr_count:
            self.log.info(
                "%s: %d/%d page(s) need work (%d already OCR'd), %d workers",
                sf["original_filename"], len(todo), total, already, workers,
            )
        with ThreadPoolExecutor(max_workers=workers) as pool:
            fut_to_idx = {
                pool.submit(
                    self._resolve_page, ctx, source_file_id, idx + 1, gathered[idx], llm_budget
                ): idx
                for idx in todo
            }
            done = already
            for fut in as_completed(fut_to_idx):
                idx = fut_to_idx[fut]
                res = fut.result()
                resolved[idx] = res
                # Persist the page result BEFORE it counts as done (so the
                # sidecar exists ⟹ page complete, the resume invariant).
                if gathered[idx].needs_ocr:
                    self._write_sidecar(ctx, source_file_id, idx + 1, res)
                done += 1
                if done % 10 == 0 or done == total:
                    self.log.info("  normalized %d/%d pages", done, total)

        # Fail loud on a SYSTEMIC OCR failure: if the file has OCR pages and every
        # single OCR *call* errored (after retries), that's almost certainly a
        # Document AI config/auth/quota problem — don't save a blank document.
        ocr_failures = sum(
            1 for raw, res in zip(gathered, resolved) if raw.needs_ocr and res[5]
        )
        if ocr_count and ocr_failures == ocr_count:
            raise RuntimeError(
                f"OCR failed on all {ocr_count} page(s) of {sf['original_filename']!r} "
                "— likely a Document AI config/auth/quota issue; not saving a blank doc"
            )

        # Phase 2: assemble IN ORDER (page-map offsets + full_text must be ordered).
        pages: list[PageText] = []
        full_parts: list[str] = []
        cursor = 0
        low_conf_pages: list[int] = []
        for page_no, (raw, res) in enumerate(zip(gathered, resolved), start=1):
            text, method, confidence, image_uri, langs, _ocr_failed = res
            text = clean_text(text)
            if raw.needs_ocr:
                stats["pages_ocr"] += 1
            if method == ExtractionMethod.OCR_RETRY:
                stats["pages_retried"] += 1
            if method == ExtractionMethod.LLM_VISION:
                stats["pages_llm_vision"] = stats.get("pages_llm_vision", 0) + 1

            char_start = cursor
            char_end = char_start + len(text)
            cursor = char_end + len(_PAGE_SEPARATOR)
            full_parts.append(text)

            needs_review = confidence < threshold
            if needs_review:
                low_conf_pages.append(page_no)
                stats["pages_low_confidence"] += 1

            pages.append(
                PageText(
                    page_number=page_no,
                    text=text,
                    char_start=char_start,
                    char_end=char_end,
                    extraction_method=method,
                    confidence=round(confidence, 4),
                    origin=raw.origin,
                    source_page_in_origin=raw.source_page_in_origin,
                    languages=langs,
                    word_count=word_count(text),
                    needs_review=needs_review,
                    image_uri=image_uri,
                    notes=list(raw.notes),
                )
            )

        full_text = _PAGE_SEPARATOR.join(full_parts)
        # Three reliability signals — bulk cleanliness, weakest link, and spread.
        mean_conf = _weighted_quality(pages)
        weakest_conf = round(min((p.confidence for p in pages), default=1.0), 4)
        low_conf_ratio = round(len(low_conf_pages) / len(pages), 4) if pages else 0.0
        languages = _aggregate_languages(pages)
        outline = _resolve_outline(raw_outline, pages, warnings)

        # Bulk text → GCS; the Postgres artifact keeps only the page map + metadata
        # (text stripped). hydrate() refills it on read. Keeps DB rows small at
        # 10K-page scale.
        text_uri = textio.write_full_text(ctx.storage, ctx.case_id, source_file_id, full_text)
        word_total = sum(p.word_count for p in pages)
        lean_pages = [p.model_copy(update={"text": ""}) for p in pages]

        doc = NormalizedDocs(
            source_file_id=sf["id"],
            original_filename=sf["original_filename"],
            detected_file_type=top_type,
            detected_mime_type=sf.get("declared_mime_type"),
            full_text="",
            text_blob_uri=text_uri,
            pages=lean_pages,
            outline=outline,
            languages=languages,
            mean_text_confidence=mean_conf,
            weakest_page_confidence=weakest_conf,
            low_confidence_page_ratio=low_conf_ratio,
            low_confidence_pages=low_conf_pages,
            needs_review=bool(low_conf_pages),  # any below-threshold page → flag (non-blocking)
            page_count=len(lean_pages),
            char_count=len(full_text),
            word_count=word_total,
            warnings=warnings,
        )

        status = _outcome_status(top_type, len(lean_pages))
        with session_scope() as session:
            row = ctx.artifacts.save(
                session,
                case_id=ctx.case_id,
                model=doc,
                producer_agent=self.name,
                source_file_id=source_file_id,
                quality_score=mean_conf,  # the generic Artifact.quality_score column
            )
            return row.id, status

    # ── recursive extraction (handles email attachments) ────────────────────────
    def _gather(
        self,
        ctx: AgentContext,
        data: bytes,
        filename: str,
        *,
        origin: Optional[str],
        depth: int,
    ) -> tuple[list[RawPage], list[RawOutline], FileType, list[str]]:
        out = extract(
            data,
            filename,
            render_dpi=ctx.settings.ocr_render_dpi,
            image_coverage_threshold=ctx.settings.ocr_image_coverage_threshold,
        )

        pages: list[RawPage] = []
        for raw in out.pages:
            if origin is not None and raw.origin == "primary":
                raw.origin = origin
            pages.append(raw)

        outline: list[RawOutline] = []
        for entry in out.outline:
            if origin is not None and entry.origin == "primary":
                entry.origin = origin
            outline.append(entry)

        warnings = [f"{filename}: {w}" for w in out.warnings] if origin else list(out.warnings)

        if depth < _MAX_ATTACHMENT_DEPTH:
            for att in out.attachments:
                sub_pages, sub_outline, _sub_type, sub_warnings = self._gather(
                    ctx,
                    att.data,
                    att.filename,
                    origin=f"attachment:{att.filename}",
                    depth=depth + 1,
                )
                pages.extend(sub_pages)
                outline.extend(sub_outline)
                warnings.extend(sub_warnings)
        elif out.attachments:
            warnings.append(f"{filename}: attachment nesting too deep, skipped")

        return pages, outline, out.file_type, warnings

    # ── per-page resolution (OCR + retry, or direct text) ───────────────────────
    def _resolve_page(
        self,
        ctx: AgentContext,
        source_file_id: uuid.UUID,
        page_no: int,
        raw: RawPage,
        llm_budget: Optional["_LlmBudget"] = None,
    ) -> tuple[str, ExtractionMethod, float, Optional[str], list[LanguageShare], bool]:
        """Resolve one page's text via the right tier — DIRECT (native/parsed),
        OCR (Document AI + retry), or LLM vision (Gemini) when OCR stays weak.

        Thread-safe and per-page resilient: a failed OCR page degrades to empty +
        needs_review rather than failing the whole file. The returned 6th element
        ``ocr_failed`` is True only when the OCR *call* errored (vs.
        succeeded-but-empty) — used to detect a systemic OCR failure.
        """
        if not raw.needs_ocr:
            langs = self._detect(raw.text or "")
            return (raw.text or "", raw.method, raw.confidence, None, langs, False)

        ocr: OcrTool = self.tool("ocr")  # type: ignore[assignment]
        threshold = ctx.settings.ocr_confidence_threshold
        try:
            image = self._first_image(ctx, raw)  # render on demand (lazy)
            first = ocr.run(OcrRequest(image_bytes=image, high_effort=False))
            best_text, best_conf, used_image = first.text, first.confidence, image
            method = ExtractionMethod.OCR

            # Tier 2b — retry low-confidence pages: re-render bigger + premium OCR.
            if first.confidence < threshold:
                retry_image = self._retry_image(ctx, raw)
                second = ocr.run(OcrRequest(image_bytes=retry_image, high_effort=True))
                if second.confidence >= best_conf:
                    best_text, best_conf, used_image = (
                        second.text, second.confidence, retry_image,
                    )
                    method = ExtractionMethod.OCR_RETRY

            # Tier 3 — LLM vision: OCR still weak (handwriting/stamps/garbled).
            # Gated by confidence + a per-document budget so cost stays bounded.
            if (
                llm_budget is not None
                and best_conf < ctx.settings.llm_ocr_conf_threshold
                and "gemini" in self._tools
                and llm_budget.take()
            ):
                vision_text = self._llm_vision(ctx, used_image)
                if vision_text.strip():
                    best_text = vision_text
                    best_conf = max(best_conf, 0.70)  # LLM has no numeric score
                    method = ExtractionMethod.LLM_VISION
                    self.log.info("page %d: escalated to LLM vision", page_no)

            image_uri = self._store_page_image(ctx, source_file_id, page_no, used_image)
            langs = self._detect(best_text, fallback=first)
            return (best_text, method, best_conf, image_uri, langs, False)
        except Exception as exc:  # noqa: BLE001 - isolate per-page OCR failure
            self.log.warning("page %d OCR failed: %s", page_no, exc)
            return ("", ExtractionMethod.EMPTY, 0.0, None, [], True)

    def _llm_vision(self, ctx: AgentContext, image_bytes: bytes) -> str:
        """Transcribe a page image with Gemini vision (last-resort OCR)."""
        from ..tools.gemini import GeminiImage, GeminiRequest

        gemini = self.tool("gemini")
        try:
            result = gemini.run(
                GeminiRequest(
                    system=(
                        "You are a precise OCR engine for legal documents. Transcribe "
                        "ALL text in the page image VERBATIM, preserving reading order "
                        "and line breaks; include handwriting and text in stamps. Do "
                        'not summarize or add commentary. Return JSON {"text": "..."}.'
                    ),
                    user="Transcribe every word of text visible in this page image.",
                    model=ctx.settings.gemini_vision_model,
                    images=[GeminiImage(data=image_bytes)],
                    temperature=0.0,
                    response_schema=_VisionText,
                )
            )
            return result.data.get("text", "") or ""
        except Exception as exc:  # noqa: BLE001 - escalation is best-effort
            self.log.warning("LLM vision failed: %s", exc)
            return ""

    def _first_image(self, ctx: AgentContext, raw: RawPage) -> bytes:
        """First-pass OCR image: use a pre-rendered one (standalone images), else
        render the PDF page on demand at the base DPI."""
        if raw.image_png is not None:
            return raw.image_png
        if raw.rerender_pdf is not None:
            pdf_bytes, idx = raw.rerender_pdf
            return render_pdf_page(pdf_bytes, idx, ctx.settings.ocr_render_dpi)
        return b""

    def _retry_image(self, ctx: AgentContext, raw: RawPage) -> bytes:
        if raw.rerender_pdf is not None:
            pdf_bytes, idx = raw.rerender_pdf
            try:
                return render_pdf_page(pdf_bytes, idx, ctx.settings.ocr_retry_render_dpi)
            except Exception:  # noqa: BLE001 - fall back to the original image
                pass
        return raw.image_png or b""

    # ── per-page OCR sidecars (resumability) ──────────────────────────────────
    def _write_sidecar(
        self,
        ctx: AgentContext,
        source_file_id: uuid.UUID,
        page_no: int,
        res: tuple,
    ) -> None:
        text, method, confidence, image_uri, langs, _ocr_failed = res
        payload = {
            "text": text,
            "method": method.value,
            "confidence": confidence,
            "image_uri": image_uri,
            "languages": [ls.model_dump() for ls in langs],
        }
        key = keys.page_ocr_key(ctx.case_id, source_file_id, page_no)
        ctx.storage.put_bytes(
            key, json.dumps(payload).encode("utf-8"), content_type="application/json"
        )

    def _load_sidecar_safe(
        self, ctx: AgentContext, key: str, page_no: int
    ) -> Optional[tuple]:
        """Load a page's cached result; return None (→ re-OCR) if the sidecar is
        missing/corrupt, so one bad sidecar can't permanently brick the file."""
        try:
            data = json.loads(ctx.storage.get_bytes(key))
            langs = [LanguageShare(**ls) for ls in data.get("languages", [])]
            return (
                data.get("text", ""),
                ExtractionMethod(data.get("method", "ocr")),
                float(data.get("confidence", 0.0)),
                data.get("image_uri"),
                langs,
                False,  # a successfully loaded sidecar is a success, not a failure
            )
        except Exception as exc:  # noqa: BLE001 - corrupt/unreadable → re-OCR
            self.log.warning("page %d: unreadable sidecar (%s); will re-OCR", page_no, exc)
            return None

    # ── helpers ──────────────────────────────────────────────────────────────
    def _detect(
        self, text: str, fallback: Optional[OcrResult] = None
    ) -> list[LanguageShare]:
        detector: LanguageDetectTool = self.tool("language_detect")  # type: ignore[assignment]
        result = detector.run(LangDetectRequest(text=text))
        if result.languages:
            return [LanguageShare(language=x.language, share=x.share) for x in result.languages]
        if fallback and fallback.detected_languages:
            n = len(fallback.detected_languages)
            return [
                LanguageShare(language=code, share=round(1 / n, 4))
                for code in fallback.detected_languages
            ]
        return []

    def _store_page_image(
        self,
        ctx: AgentContext,
        source_file_id: uuid.UUID,
        page_no: int,
        image: Optional[bytes],
    ) -> Optional[str]:
        if not image:
            return None
        key = keys.page_image_key(ctx.case_id, source_file_id, page_no)
        obj = ctx.storage.put_bytes(key, image, content_type="image/png")
        return obj.uri

    # ── db access ──────────────────────────────────────────────────────────────
    def _pending_files(self, case_id: uuid.UUID) -> list[dict]:
        """Files not yet normalized (supports incremental re-runs)."""
        with session_scope() as session:
            rows = session.scalars(
                select(SourceFile).where(
                    SourceFile.case_id == case_id,
                    SourceFile.status.in_(("uploaded", "failed")),
                )
            ).all()
            return [
                {
                    "id": str(r.id),
                    "storage_uri": r.storage_uri,
                    "original_filename": r.original_filename,
                    "declared_mime_type": r.declared_mime_type,
                }
                for r in rows
            ]

    def _set_status(self, source_file_id: str, status: str) -> None:
        with session_scope() as session:
            sf = session.get(SourceFile, uuid.UUID(source_file_id))
            if sf is not None:
                sf.status = status


# ── wiring ──────────────────────────────────────────────────────────────────
def build_normalizer(ctx: Optional[AgentContext] = None) -> NormalizerAgent:
    """Construct a Normalizer with its standard tool set.

    The Gemini tool (for LLM-vision escalation) is added only when a GCP project
    is configured; without it, the Normalizer simply skips Tier-3 escalation.
    """
    from ...config import get_settings
    from ...storage import get_storage
    from ..tools.gemini import GeminiTool

    settings = get_settings()
    storage = ctx.storage if ctx else get_storage()
    tools = {
        "file_read": FileReadTool(storage),
        "ocr": OcrTool(settings),
        "language_detect": LanguageDetectTool(),
    }
    if settings.gcp_project_id:
        try:
            tools["gemini"] = GeminiTool(settings)
        except Exception:  # noqa: BLE001 - escalation is optional
            pass
    return NormalizerAgent(tools)


def _weighted_quality(pages: list[PageText]) -> float:
    total_chars = sum(max(len(p.text), 1) for p in pages)
    if total_chars == 0:
        return 0.0
    weighted = sum(p.confidence * max(len(p.text), 1) for p in pages)
    return round(weighted / total_chars, 4)


def _aggregate_languages(pages: list[PageText]) -> list[LanguageShare]:
    totals: dict[str, float] = {}
    grand = 0.0
    for p in pages:
        weight = max(len(p.text), 1)
        for ls in p.languages:
            totals[ls.language] = totals.get(ls.language, 0.0) + ls.share * weight
            grand += ls.share * weight
    if grand == 0:
        return []
    ordered = sorted(totals.items(), key=lambda kv: kv[1], reverse=True)
    return [LanguageShare(language=lang, share=round(v / grand, 4)) for lang, v in ordered]


def _resolve_outline(
    raw_outline: list[RawOutline],
    pages: list[PageText],
    warnings: list[str],
) -> list[OutlineEntry]:
    """Map each bookmark's (origin, in-origin page) to a GLOBAL page number.

    A bookmark whose page can't be located (e.g. an attachment page that failed
    to extract) is dropped with a warning rather than guessed.
    """
    if not raw_outline:
        return []
    loc_map = {
        (p.origin, p.source_page_in_origin): p.page_number
        for p in pages
        if p.source_page_in_origin is not None
    }
    resolved: list[OutlineEntry] = []
    for entry in raw_outline:
        global_page = loc_map.get((entry.origin, entry.source_page_in_origin))
        if global_page is None:
            warnings.append(
                f"outline entry {entry.title!r} → unresolved page "
                f"({entry.origin} p{entry.source_page_in_origin})"
            )
            continue
        resolved.append(
            OutlineEntry(
                title=entry.title,
                level=entry.level,
                page_number=global_page,
                origin=entry.origin,
            )
        )
    resolved.sort(key=lambda e: e.page_number)
    return resolved
