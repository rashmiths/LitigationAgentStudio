"""Postgres-backed store for typed artifacts, with version chaining."""

from __future__ import annotations

import uuid
from typing import Optional, Type, TypeVar

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db.models import Artifact
from .base import ArtifactModel, resolve_artifact_model

M = TypeVar("M", bound=ArtifactModel)


class ArtifactStore:
    """Reads and writes typed artifacts against the `artifacts` table.

    Versioning rule: there is at most one *current* artifact per
    (case_id, artifact_type, source_file_id). Saving a new one marks the prior
    current row as superseded (``is_current = False``) and links back to it via
    ``supersedes_id`` — so re-runs replace cleanly while keeping history.
    """

    def save(
        self,
        session: Session,
        *,
        case_id: uuid.UUID,
        model: ArtifactModel,
        producer_agent: str,
        source_file_id: Optional[uuid.UUID] = None,
        quality_score: Optional[float] = None,
    ) -> Artifact:
        prior = self._current_row(
            session,
            case_id=case_id,
            artifact_type=model.artifact_type,
            source_file_id=source_file_id,
        )

        version = 1
        supersedes_id = None
        if prior is not None:
            prior.is_current = False
            version = prior.version + 1
            supersedes_id = prior.id

        row = Artifact(
            case_id=case_id,
            artifact_type=model.artifact_type,
            schema_version=model.schema_version,
            producer_agent=producer_agent,
            source_file_id=source_file_id,
            payload=model.model_dump(mode="json"),
            quality_score=quality_score,
            version=version,
            supersedes_id=supersedes_id,
            is_current=True,
        )
        session.add(row)
        session.flush()
        return row

    def get_current(
        self,
        session: Session,
        *,
        case_id: uuid.UUID,
        artifact_type: str,
        source_file_id: Optional[uuid.UUID] = None,
        model_cls: Optional[Type[M]] = None,
    ) -> Optional[M]:
        row = self._current_row(
            session,
            case_id=case_id,
            artifact_type=artifact_type,
            source_file_id=source_file_id,
        )
        if row is None:
            return None
        cls = model_cls or resolve_artifact_model(artifact_type)
        return cls.model_validate(row.payload)  # type: ignore[return-value]

    def list_current(
        self,
        session: Session,
        *,
        case_id: uuid.UUID,
        artifact_type: str,
        model_cls: Optional[Type[M]] = None,
    ) -> list[M]:
        rows = session.scalars(
            select(Artifact).where(
                Artifact.case_id == case_id,
                Artifact.artifact_type == artifact_type,
                Artifact.is_current.is_(True),
            )
        ).all()
        cls = model_cls or resolve_artifact_model(artifact_type)
        return [cls.model_validate(r.payload) for r in rows]  # type: ignore[misc]

    def _current_row(
        self,
        session: Session,
        *,
        case_id: uuid.UUID,
        artifact_type: str,
        source_file_id: Optional[uuid.UUID],
    ) -> Optional[Artifact]:
        stmt = select(Artifact).where(
            Artifact.case_id == case_id,
            Artifact.artifact_type == artifact_type,
            Artifact.is_current.is_(True),
        )
        if source_file_id is None:
            stmt = stmt.where(Artifact.source_file_id.is_(None))
        else:
            stmt = stmt.where(Artifact.source_file_id == source_file_id)
        return session.scalars(stmt).one_or_none()
