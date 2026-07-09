"""Read queries backing the GET endpoints — output retrieval for the UI/clients.

Plain functions returning JSON-able dicts, kept separate from the app so they're
easy to test and reuse.
"""

from __future__ import annotations

import uuid
from typing import Any, Optional

from sqlalchemy import select

from ..db.models import Artifact, Case, CaseProfile, Segment, SourceFile
from ..db.session import session_scope


def list_cases() -> list[dict]:
    with session_scope() as s:
        rows = s.scalars(select(Case).order_by(Case.created_at.desc())).all()
        return [
            {"case_id": str(c.id), "name": c.name, "created_at": c.created_at.isoformat()}
            for c in rows
        ]


def get_case(case_id: uuid.UUID) -> Optional[dict]:
    """A case with its intake profile (None if the case doesn't exist)."""
    with session_scope() as s:
        c = s.get(Case, case_id)
        if c is None:
            return None
        p = s.get(CaseProfile, case_id)
        profile = None
        if p is not None:
            profile = {
                "acting_for": p.acting_for,
                "client_party": p.client_party,
                "opposing_party": p.opposing_party,
                "matter_type": p.matter_type,
                "forum": p.forum,
            }
        return {
            "case_id": str(c.id),
            "name": c.name,
            "created_at": c.created_at.isoformat(),
            "profile": profile,
        }


def list_files(case_id: uuid.UUID) -> list[dict]:
    with session_scope() as s:
        rows = s.scalars(
            select(SourceFile).where(SourceFile.case_id == case_id)
        ).all()
        return [
            {
                "file_id": str(r.id),
                "filename": r.original_filename,
                "status": r.status,
                "size_bytes": r.size_bytes,
                "sha256": r.content_sha256,
            }
            for r in rows
        ]


def list_segments(case_id: uuid.UUID) -> list[dict]:
    with session_scope() as s:
        rows = s.scalars(
            select(Segment)
            .where(Segment.case_id == case_id)
            .order_by(Segment.source_file_id, Segment.seq)
        ).all()
        return [
            {
                "segment_id": str(r.id),
                "source_file_id": str(r.source_file_id),
                "seq": r.seq,
                "label": r.label,
                "short_name": r.short_name,
                "start_page": r.start_page,
                "end_page": r.end_page,
                "category": r.category_key,
                "sub_category": r.sub_category_key,
                "detection_confidence": r.detection_confidence,
                "is_standalone_legal_item": r.is_standalone_legal_item,
                "standalone_kind": r.standalone_kind,
                "standalone_status": r.standalone_status,
                "summary": r.summary,
                "enrich_status": r.enrich_status,
            }
            for r in rows
        ]


def get_segment(segment_id: uuid.UUID) -> Optional[dict]:
    with session_scope() as s:
        r = s.get(Segment, segment_id)
        if r is None:
            return None
        return {
            "segment_id": str(r.id),
            "case_id": str(r.case_id),
            "source_file_id": str(r.source_file_id),
            "seq": r.seq,
            "label": r.label,
            "short_name": r.short_name,
            "start_page": r.start_page,
            "end_page": r.end_page,
            "category": r.category_key,
            "sub_category": r.sub_category_key,
            "detection_confidence": r.detection_confidence,
            "is_standalone_legal_item": r.is_standalone_legal_item,
            "standalone_kind": r.standalone_kind,
            "standalone_status": r.standalone_status,
            "summary": r.summary,
            "languages": r.languages,
            "enrichment": r.enrichment,
            "enrich_status": r.enrich_status,
        }


def _current_artifact(
    case_id: Optional[uuid.UUID], source_file_id: uuid.UUID, artifact_type: str
) -> Optional[dict[str, Any]]:
    with session_scope() as s:
        stmt = select(Artifact).where(
            Artifact.source_file_id == source_file_id,
            Artifact.artifact_type == artifact_type,
            Artifact.is_current.is_(True),
        )
        row = s.scalars(stmt).one_or_none()
        return row.payload if row is not None else None


def get_normalized(file_id: uuid.UUID) -> Optional[dict]:
    """Full NormalizedDocs payload (text + page map) for a file.

    Hydrates the bulk text from GCS (it isn't stored in the Postgres row)."""
    from ..agents.normalizer.schemas import NormalizedDocs
    from ..agents.normalizer.textio import hydrate
    from ..storage import get_storage

    payload = _current_artifact(None, file_id, "NormalizedDocs")
    if payload is None:
        return None
    doc = NormalizedDocs.model_validate(payload)
    hydrate(doc, get_storage())
    return doc.model_dump(mode="json")


def get_annexure(file_id: uuid.UUID) -> Optional[dict]:
    """Full AnnexureSet payload (segments + classifications) for a file."""
    return _current_artifact(None, file_id, "AnnexureSet")
