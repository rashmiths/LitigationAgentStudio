"""FastAPI app exposing the pipeline steps for orchestrator-driven runs.

Endpoints map 1:1 onto agent steps so a Cloud Workflow can call them in order
and retry on 5xx. Client errors (bad ids) return 4xx (no retry); infra/LLM
failures bubble up as 5xx (orchestrator retries → a fresh container resumes via
the checkpoints, losing no work).
"""

from __future__ import annotations

import uuid
from typing import Optional

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from ..agents.annexurization import build_annexurizer
from ..agents.base import AgentContext
from ..agents.normalizer import build_normalizer
from ..artifacts.store import ArtifactStore
from ..ingest import register_gcs_object as _register_gcs_object
from ..intake import service as intake_service
from ..logging import get_logger
from ..storage import get_storage
from . import reads

log = get_logger("api")
app = FastAPI(title="Litigation Agent Studio", version="0.1.0")


def _ctx(case_id: str) -> AgentContext:
    return AgentContext(
        case_id=_uuid(case_id), storage=get_storage(), artifacts=ArtifactStore()
    )


def _uuid(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except (ValueError, AttributeError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=f"invalid uuid: {value!r}") from exc


# ── request models ────────────────────────────────────────────────────────────
class CreateCaseReq(BaseModel):
    name: str
    acting_for: Optional[str] = None  # "claimant" | "respondent"
    client_party: Optional[str] = None
    opposing_party: Optional[str] = None
    matter_type: Optional[str] = None  # construction_epc | money_recovery | ...
    forum: Optional[str] = None


class UpdateCaseReq(BaseModel):
    acting_for: Optional[str] = None
    client_party: Optional[str] = None
    opposing_party: Optional[str] = None
    matter_type: Optional[str] = None
    forum: Optional[str] = None


class RegisterReq(BaseModel):
    # The GCS object key (Eventarc gives bucket + name; pass `name` here).
    name: str
    bucket: Optional[str] = None


class NormalizeReq(BaseModel):
    case_id: str
    file_id: Optional[str] = None  # omit to normalize all pending files in the case


class FileStepReq(BaseModel):
    case_id: str
    file_id: str


# ── health ──────────────────────────────────────────────────────────────────
@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok"}


# ── reads (output retrieval) ──────────────────────────────────────────────────
@app.get("/cases")
def get_cases() -> dict:
    return {"cases": reads.list_cases()}


@app.get("/cases/{case_id}")
def get_case(case_id: str) -> dict:
    """Case + its intake profile."""
    case = reads.get_case(_uuid(case_id))
    if case is None:
        raise HTTPException(status_code=404, detail="case not found")
    return case


@app.get("/cases/{case_id}/files")
def get_case_files(case_id: str) -> dict:
    return {"files": reads.list_files(_uuid(case_id))}


@app.get("/cases/{case_id}/segments")
def get_case_segments(case_id: str) -> dict:
    """The annexurization output: every document unit detected in the case."""
    return {"segments": reads.list_segments(_uuid(case_id))}


@app.get("/segments/{segment_id}")
def get_segment(segment_id: str) -> dict:
    seg = reads.get_segment(_uuid(segment_id))
    if seg is None:
        raise HTTPException(status_code=404, detail="segment not found")
    return seg


@app.get("/files/{file_id}/normalized")
def get_normalized(file_id: str) -> dict:
    """Full NormalizedDocs (clean text + page map) for a file."""
    doc = reads.get_normalized(_uuid(file_id))
    if doc is None:
        raise HTTPException(status_code=404, detail="NormalizedDocs not found")
    return doc


@app.get("/files/{file_id}/annexure")
def get_annexure(file_id: str) -> dict:
    """Full AnnexureSet (segments + classifications) for a file."""
    annex = reads.get_annexure(_uuid(file_id))
    if annex is None:
        raise HTTPException(status_code=404, detail="AnnexureSet not found")
    return annex


# ── intake ────────────────────────────────────────────────────────────────────
@app.post("/cases")
def create_case(req: CreateCaseReq) -> dict:
    """Create a case from the intake form (seeds AlignmentSeed from the parties)."""
    try:
        case_id = intake_service.create_case(
            req.name,
            acting_for=req.acting_for,
            client_party=req.client_party,
            opposing_party=req.opposing_party,
            matter_type=req.matter_type,
            forum=req.forum,
        )
    except ValueError as exc:  # bad enum value
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"case_id": str(case_id)}


@app.patch("/cases/{case_id}")
def update_case(case_id: str, req: UpdateCaseReq) -> dict:
    """Edit intake fields ('change any of this later') and re-seed AlignmentSeed."""
    try:
        intake_service.update_intake(
            _uuid(case_id), **req.model_dump(exclude_none=True)
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"case_id": case_id, "updated": True}


@app.post("/files/register")
def register_file(req: RegisterReq) -> dict:
    """Register a SourceFile for an already-uploaded GCS object (Eventarc flow)."""
    try:
        result = _register_gcs_object(req.name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "case_id": str(result.case_id),
        "source_file_id": str(result.source_file_id),
        "storage_uri": result.storage_uri,
    }


# ── normalize ─────────────────────────────────────────────────────────────────
@app.post("/normalize")
def normalize(req: NormalizeReq) -> dict:
    ctx = _ctx(req.case_id)
    agent = build_normalizer(ctx)
    if req.file_id:
        stats = agent.normalize_file(ctx, _uuid(req.file_id))
        return {"file_id": req.file_id, "stats": stats}
    result = agent.run(ctx)
    return {"status": result.status, "stats": result.stats}


# ── annexurize (3 idempotent, separately-callable steps) ──────────────────────
@app.post("/annexurize/structural")
def annexurize_structural(req: FileStepReq) -> dict:
    ctx = _ctx(req.case_id)
    seg_ids = build_annexurizer(ctx).run_structural(ctx, _uuid(req.file_id))
    return {"file_id": req.file_id, "segment_ids": seg_ids, "count": len(seg_ids)}


@app.post("/annexurize/enrich")
def annexurize_enrich(req: FileStepReq) -> dict:
    ctx = _ctx(req.case_id)
    enriched = build_annexurizer(ctx).run_enrich(ctx, _uuid(req.file_id))
    return {"file_id": req.file_id, "enriched": enriched}


@app.post("/annexurize/complete")
def annexurize_complete(req: FileStepReq) -> dict:
    ctx = _ctx(req.case_id)
    artifact_id, file_stats = build_annexurizer(ctx).run_complete(ctx, _uuid(req.file_id))
    return {"file_id": req.file_id, "artifact_id": str(artifact_id), "stats": file_stats}


@app.post("/annexurize")
def annexurize_all(req: FileStepReq) -> dict:
    """Convenience: run all three annexurization steps for one file."""
    ctx = _ctx(req.case_id)
    agent = build_annexurizer(ctx)
    fid = _uuid(req.file_id)
    agent.run_structural(ctx, fid)
    agent.run_enrich(ctx, fid)
    artifact_id, file_stats = agent.run_complete(ctx, fid)
    return {"file_id": req.file_id, "artifact_id": str(artifact_id), "stats": file_stats}
