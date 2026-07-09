"""Annexurization agent — precursor #3 (3 idempotent, checkpointed steps).

Per file, reusing the Normalizer's NormalizedDocs (no re-OCR, no re-render):

  1. structural  — combine signals (outline + cover + origin + windowed LLM) →
                   reconcile to a lossless partition → create Segment rows.
                   Each detection window is checkpointed, so a 10K-page run
                   resumes from the last finished window.
  2. enrich      — label each pending Segment (metadata + summary + taxonomy
                   classification + stand-alone flag). Resumable: only segments
                   with enrich_status='pending' are processed.
  3. complete    — assemble the per-file AnnexureSet artifact; mark file done.

`_run` drives all three across every normalized-but-not-annexurized file, but each
step is independently callable and idempotent (a future serverless/TS worker can
drive them like the reference orchestrator).
"""

from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Optional

from sqlalchemy import delete, select

from ...checkpoints import CheckpointStore
from ...db.models import Segment as SegmentRow
from ...db.models import SourceFile
from ...db.session import session_scope
from ...storage.base import ObjectStorage
from ..base import Agent, AgentContext, AgentResult
from ..normalizer.schemas import LanguageShare, NormalizedDocs, PageText
from . import detect as detect_mod
from . import enrich as enrich_mod
from . import signals
from .reconcile import reconcile
from .schemas import AnnexureSet, Boundary
from .schemas import Segment as SegmentModel
from .taxonomy import get_taxonomy

_AGENT = "annexurization"


class AnnexurizationAgent(Agent):
    name = _AGENT
    produces = ("AnnexureSet",)

    def __init__(self, tools) -> None:  # type: ignore[no-untyped-def]
        super().__init__(tools)
        self.tool("gemini")  # fail fast if not wired
        self._cp = CheckpointStore(_AGENT)

    # ── orchestration ────────────────────────────────────────────────────────
    def _run(self, ctx: AgentContext) -> AgentResult:
        pending = self._pending_files(ctx.case_id)
        self.log.info("%d file(s) to annexurize", len(pending))
        stats = {
            "files_total": len(pending),
            "files_done": 0,
            "files_failed": 0,
            "segments_total": 0,
            "segments_enriched": 0,
            "standalone_items": 0,
            "files_cancelled": 0,
        }
        produced: list[uuid.UUID] = []

        for sf in pending:
            sfid = uuid.UUID(sf["id"])
            # Cancellation (spec §2/§6): if the upload was deleted mid-flight,
            # no-op and sweep any orphan segments instead of processing.
            if self._is_cancelled(ctx, sfid):
                self._cleanup_cancelled(ctx, sfid)
                stats["files_cancelled"] += 1
                continue
            try:
                self.run_structural(ctx, sfid)
                self.run_enrich(ctx, sfid)
                artifact_id, file_stats = self.run_complete(ctx, sfid)
                produced.append(artifact_id)
                stats["files_done"] += 1
                stats["segments_total"] += file_stats["segments"]
                stats["segments_enriched"] += file_stats["enriched"]
                stats["standalone_items"] += file_stats["standalone"]
                self._set_status(sfid, "annexurized")
            except Exception:  # noqa: BLE001 - isolate per-file failures
                stats["files_failed"] += 1
                self.log.exception("file %s failed", sf["original_filename"])
                self._set_status(sfid, "annexurize_failed")

        return AgentResult(
            agent_name=self.name, status="done", produced_artifact_ids=produced, stats=stats
        )

    # ── step 1: structural (detect + split) ──────────────────────────────────
    def run_structural(self, ctx: AgentContext, source_file_id: uuid.UUID) -> list[str]:
        with session_scope() as session:
            data = self._cp.read(session, case_id=ctx.case_id, source_file_id=source_file_id)
        if data.get("cancelled"):
            return list(data.get("segment_ids", []))
        if data.get("structural_done"):
            return list(data.get("segment_ids", []))

        doc = self._load_normalized(ctx, source_file_id)
        if doc is None:
            raise RuntimeError(f"no NormalizedDocs for file {source_file_id}")

        pages_by_number = {p.page_number: p for p in doc.pages}
        page_numbers = sorted(pages_by_number)
        page_count = len(page_numbers)

        # Deterministic signals (free — read from the artifact).
        candidates = []
        candidates.extend(signals.origin_candidates(doc))
        candidates.extend(signals.bookmark_candidates(doc.outline))
        candidates.extend(signals.cover_candidates(doc.pages))

        # LLM signal — windowed, checkpointed per window (resumable).
        candidates.extend(
            self._llm_candidates(ctx, source_file_id, doc, pages_by_number, page_numbers)
        )

        boundaries = reconcile(candidates, page_count)
        segment_ids = self._create_segments(ctx, source_file_id, doc, boundaries, pages_by_number)
        return segment_ids

    def _llm_candidates(
        self,
        ctx: AgentContext,
        source_file_id: uuid.UUID,
        doc: NormalizedDocs,
        pages_by_number: dict[int, PageText],
        page_numbers: list[int],
    ) -> list:
        if not page_numbers:
            return []
        gemini = self.tool("gemini")
        image_loader = self._image_loader(ctx.storage, pages_by_number)
        case_context = self._case_context(ctx)
        windows = detect_mod.build_windows(
            page_numbers, ctx.settings.annex_detect_window, ctx.settings.annex_detect_context
        )

        with session_scope() as session:
            data = self._cp.read(session, case_id=ctx.case_id, source_file_id=source_file_id)
        done = dict(data.get("detect_windows", {}))

        all_votes: list[dict] = []
        todo = []
        for window in windows:
            key = str(window.index)
            if key in done:
                all_votes.extend(done[key])  # resume: already-voted windows are free
            else:
                todo.append(window)

        if todo:
            # Concurrent windows on Gemini Pro (reference: 8). Each window's votes
            # are checkpointed as it completes, so a retry resumes mid-file.
            workers = max(1, min(ctx.settings.annex_detect_workers, len(todo)))
            self.log.info(
                "file %s: %d/%d detection window(s), %d workers",
                source_file_id, len(todo), len(windows), workers,
            )
            with ThreadPoolExecutor(max_workers=workers) as pool:
                fut_to_win = {
                    pool.submit(
                        detect_mod.detect_window,
                        w, pages_by_number, gemini, ctx.settings, image_loader, case_context,
                    ): w
                    for w in todo
                }
                completed = 0
                for fut in as_completed(fut_to_win):
                    window = fut_to_win[fut]
                    votes = fut.result()
                    with session_scope() as session:
                        self._cp.update(
                            session,
                            case_id=ctx.case_id,
                            source_file_id=source_file_id,
                            patch={"detect_windows": {str(window.index): votes}},
                        )
                    all_votes.extend(votes)
                    completed += 1
                    self.log.info("  detection window %d/%d done", completed, len(todo))

        return detect_mod.votes_to_candidates(all_votes)

    def _create_segments(
        self,
        ctx: AgentContext,
        source_file_id: uuid.UUID,
        doc: NormalizedDocs,
        boundaries: list[Boundary],
        pages_by_number: dict[int, PageText],
    ) -> list[str]:
        with session_scope() as session:
            # Idempotent: we only get here if structural_done is unset, so clear
            # any partial segments and rebuild.
            session.execute(delete(SegmentRow).where(SegmentRow.source_file_id == source_file_id))

            segment_ids: list[str] = []
            for b in boundaries:
                start_origin = pages_by_number.get(b.start_page)
                origin = start_origin.origin if start_origin else "primary"
                label = b.title or f"Document {_seq_label(b.seq)}"
                row = SegmentRow(
                    case_id=ctx.case_id,
                    source_file_id=source_file_id,
                    seq=b.seq,
                    label=label,
                    start_page=b.start_page,
                    end_page=b.end_page,
                    detection_confidence=b.confidence,
                    title=b.title,
                    is_phantom=b.is_phantom,
                    origin=origin,
                    enrich_status="pending",
                )
                session.add(row)
                session.flush()
                segment_ids.append(str(row.id))

            self._cp.update(
                session,
                case_id=ctx.case_id,
                source_file_id=source_file_id,
                patch={"structural_done": True, "segment_ids": segment_ids, "status": "running"},
            )
            return segment_ids

    # ── step 2: enrich ───────────────────────────────────────────────────────
    def run_enrich(self, ctx: AgentContext, source_file_id: uuid.UUID) -> int:
        if self._is_cancelled(ctx, source_file_id):
            return 0
        doc = self._load_normalized(ctx, source_file_id)
        if doc is None:
            raise RuntimeError(f"no NormalizedDocs for file {source_file_id}")
        pages_by_number = {p.page_number: p for p in doc.pages}
        gemini = self.tool("gemini")
        image_loader = self._image_loader(ctx.storage, pages_by_number)
        taxonomy = get_taxonomy(ctx.settings.annex_taxonomy_profile)
        case_context = self._case_context(ctx)

        pending = self._pending_segments(source_file_id)
        if not pending:
            return 0

        # Concurrent enrichment on Gemini Flash (reference: 12). Each segment is
        # an independent row, committed on completion — so a re-run only touches
        # segments still 'pending'.
        workers = max(1, min(ctx.settings.annex_enrich_concurrency, len(pending)))
        self.log.info(
            "file %s: enriching %d segment(s), %d workers",
            source_file_id, len(pending), workers,
        )

        def _enrich_one(seg: dict) -> bool:
            extracted = enrich_mod.enrich_segment(
                seg["start_page"], seg["end_page"], pages_by_number, gemini,
                ctx.settings, taxonomy, image_loader, case_context,
            )
            langs = _segment_languages(seg["start_page"], seg["end_page"], pages_by_number)
            self._apply_enrichment(seg["id"], extracted, taxonomy, langs)
            return extracted is not None

        enriched = 0
        completed = 0
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = [pool.submit(_enrich_one, seg) for seg in pending]
            for fut in as_completed(futs):
                if fut.result():
                    enriched += 1
                completed += 1
                if completed % 20 == 0 or completed == len(pending):
                    self.log.info("  enriched %d/%d segments", completed, len(pending))
        return enriched

    def _apply_enrichment(self, segment_id, extracted, taxonomy, langs) -> None:  # type: ignore[no-untyped-def]
        with session_scope() as session:
            row = session.get(SegmentRow, uuid.UUID(segment_id))
            if row is None:
                return
            row.languages = [ls.model_dump() for ls in langs]
            if extracted is None:
                row.enrich_status = "failed"
                return
            cat, sub, conf = enrich_mod.validated_classification(extracted, taxonomy)
            fc = extracted.file_category
            if fc is not None and fc.category and cat is None:
                # Non-fatal: drop an invalid (category, sub_category) pair, keep
                # the rest of the metadata (spec §5.2).
                self.log.warning(
                    "segment %s: dropped invalid classification %s/%s",
                    segment_id, fc.category, fc.sub_category,
                )
            row.category_key = cat
            row.sub_category_key = sub
            row.classification_confidence = conf
            row.short_name = extracted.short_descriptive_name or None
            row.summary = extracted.summary.paragraph or extracted.summary.one_line or None
            st = extracted.standalone
            row.is_standalone_legal_item = bool(st.is_standalone_legal_item)
            row.standalone_kind = st.kind
            row.standalone_status = st.status
            row.enrichment = extracted.model_dump()
            if extracted.short_descriptive_name:
                row.label = extracted.short_descriptive_name
            row.enrich_status = "done"

    # ── step 3: complete ─────────────────────────────────────────────────────
    def run_complete(self, ctx: AgentContext, source_file_id: uuid.UUID) -> tuple[uuid.UUID, dict]:
        doc = self._load_normalized(ctx, source_file_id)
        rows = self._all_segments(source_file_id)

        segments: list[SegmentModel] = []
        standalone = 0
        enriched = 0
        for r in rows:
            if r["enrich_status"] == "done":
                enriched += 1
            if r["is_standalone_legal_item"]:
                standalone += 1
            segments.append(
                SegmentModel(
                    segment_id=r["id"],
                    seq=r["seq"],
                    label=r["label"],
                    start_page=r["start_page"],
                    end_page=r["end_page"],
                    detection_confidence=r["detection_confidence"],
                    title=r["title"],
                    is_phantom=r["is_phantom"],
                    origin=r["origin"],
                    enrich_status=r["enrich_status"],
                    short_name=r["short_name"],
                    category=r["category_key"],
                    sub_category=r["sub_category_key"],
                    classification_confidence=r["classification_confidence"],
                    summary_paragraph=r["summary"],
                    is_standalone_legal_item=r["is_standalone_legal_item"],
                    standalone_kind=r["standalone_kind"],
                    standalone_status=r["standalone_status"],
                    languages=[LanguageShare(**ls) for ls in (r["languages"] or [])],
                    enrichment=r["enrichment"] or {},
                )
            )

        annex = AnnexureSet(
            source_file_id=str(source_file_id),
            original_filename=doc.original_filename if doc else "",
            taxonomy_profile=ctx.settings.annex_taxonomy_profile,
            segments=segments,
            page_count=doc.page_count if doc else 0,
            segment_count=len(segments),
            standalone_count=standalone,
        )

        with session_scope() as session:
            row = ctx.artifacts.save(
                session,
                case_id=ctx.case_id,
                model=annex,
                producer_agent=self.name,
                source_file_id=source_file_id,
            )
            self._cp.update(
                session,
                case_id=ctx.case_id,
                source_file_id=source_file_id,
                patch={"status": "completed"},
            )
            artifact_id = row.id

        return artifact_id, {
            "segments": len(segments),
            "enriched": enriched,
            "standalone": standalone,
        }

    # ── helpers ──────────────────────────────────────────────────────────────
    def _case_context(self, ctx: AgentContext) -> str:
        """One-line CASE CONTEXT (matter type + parties + forum) for the prompts."""
        from ...intake.service import case_context_string

        return case_context_string(ctx.case_id)

    @staticmethod
    def _image_loader(storage: ObjectStorage, pages_by_number: dict[int, PageText]):
        def load(page_no: int) -> Optional[bytes]:
            page = pages_by_number.get(page_no)
            if page is None or not page.image_uri:
                return None
            try:
                return storage.get_bytes(storage.key_from_uri(page.image_uri))
            except Exception:  # noqa: BLE001
                return None

        return load

    def _load_normalized(
        self, ctx: AgentContext, source_file_id: uuid.UUID
    ) -> Optional[NormalizedDocs]:
        from ..normalizer import textio

        with session_scope() as session:
            doc = ctx.artifacts.get_current(
                session,
                case_id=ctx.case_id,
                artifact_type="NormalizedDocs",
                source_file_id=source_file_id,
                model_cls=NormalizedDocs,
            )
        if doc is not None:
            # Bulk text lives in GCS; refill it from the blob before use.
            textio.hydrate(doc, ctx.storage)
        return doc

    def _pending_files(self, case_id: uuid.UUID) -> list[dict]:
        with session_scope() as session:
            rows = session.scalars(
                select(SourceFile).where(
                    SourceFile.case_id == case_id, SourceFile.status == "normalized"
                )
            ).all()
            return [{"id": str(r.id), "original_filename": r.original_filename} for r in rows]

    def _pending_segments(self, source_file_id: uuid.UUID) -> list[dict]:
        with session_scope() as session:
            rows = session.scalars(
                select(SegmentRow)
                .where(
                    SegmentRow.source_file_id == source_file_id,
                    SegmentRow.enrich_status == "pending",
                )
                .order_by(SegmentRow.seq)
            ).all()
            return [
                {"id": str(r.id), "start_page": r.start_page, "end_page": r.end_page}
                for r in rows
            ]

    def _all_segments(self, source_file_id: uuid.UUID) -> list[dict]:
        with session_scope() as session:
            rows = session.scalars(
                select(SegmentRow)
                .where(SegmentRow.source_file_id == source_file_id)
                .order_by(SegmentRow.seq)
            ).all()
            return [
                {
                    "id": str(r.id),
                    "seq": r.seq,
                    "label": r.label,
                    "start_page": r.start_page,
                    "end_page": r.end_page,
                    "detection_confidence": r.detection_confidence,
                    "title": r.title,
                    "is_phantom": r.is_phantom,
                    "origin": r.origin,
                    "enrich_status": r.enrich_status,
                    "short_name": r.short_name,
                    "category_key": r.category_key,
                    "sub_category_key": r.sub_category_key,
                    "classification_confidence": r.classification_confidence,
                    "summary": r.summary,
                    "is_standalone_legal_item": r.is_standalone_legal_item,
                    "standalone_kind": r.standalone_kind,
                    "standalone_status": r.standalone_status,
                    "languages": r.languages,
                    "enrichment": r.enrichment,
                }
                for r in rows
            ]

    def _set_status(self, source_file_id: uuid.UUID, status: str) -> None:
        with session_scope() as session:
            sf = session.get(SourceFile, source_file_id)
            if sf is not None:
                sf.status = status

    # ── cancellation (spec §2/§6) ────────────────────────────────────────────
    def _is_cancelled(self, ctx: AgentContext, source_file_id: uuid.UUID) -> bool:
        with session_scope() as session:
            data = self._cp.read(session, case_id=ctx.case_id, source_file_id=source_file_id)
        return bool(data.get("cancelled"))

    def _cleanup_cancelled(self, ctx: AgentContext, source_file_id: uuid.UUID) -> None:
        """Upload was deleted mid-flight: sweep orphan segments, mark cancelled,
        do NOT emit an AnnexureSet or mark the file annexurized."""
        with session_scope() as session:
            session.execute(
                delete(SegmentRow).where(SegmentRow.source_file_id == source_file_id)
            )
            self._cp.update(
                session,
                case_id=ctx.case_id,
                source_file_id=source_file_id,
                patch={"status": "cancelled"},
            )
        self.log.info("file %s cancelled — orphan segments swept", source_file_id)


def mark_cancelled(case_id: uuid.UUID, source_file_id: uuid.UUID) -> None:
    """Flag a file's annexurization as cancelled (call when an upload is deleted).

    The 3 steps read this flag and no-op; the orchestrator sweeps orphan segments.
    """
    with session_scope() as session:
        CheckpointStore(_AGENT).update(
            session, case_id=case_id, source_file_id=source_file_id,
            patch={"cancelled": True},
        )


# ── module helpers ────────────────────────────────────────────────────────────
def _seq_label(seq: int) -> str:
    """0 -> A, 1 -> B, ... 26 -> AA (spreadsheet-style)."""
    label = ""
    n = seq
    while True:
        label = chr(ord("A") + n % 26) + label
        n = n // 26 - 1
        if n < 0:
            break
    return label


def _segment_languages(
    start_page: int, end_page: int, pages_by_number: dict[int, PageText]
) -> list[LanguageShare]:
    totals: dict[str, float] = {}
    grand = 0.0
    for pn in range(start_page, end_page + 1):
        page = pages_by_number.get(pn)
        if page is None:
            continue
        weight = max(len(page.text), 1)
        for ls in page.languages:
            totals[ls.language] = totals.get(ls.language, 0.0) + ls.share * weight
            grand += ls.share * weight
    if grand == 0:
        return []
    ordered = sorted(totals.items(), key=lambda kv: kv[1], reverse=True)
    return [LanguageShare(language=lang, share=round(v / grand, 4)) for lang, v in ordered]


def build_annexurizer(ctx: Optional[AgentContext] = None) -> AnnexurizationAgent:
    """Construct the Annexurization agent with its tool set (gemini)."""
    from ...config import get_settings
    from ..tools.gemini import GeminiTool

    return AnnexurizationAgent({"gemini": GeminiTool(get_settings())})
