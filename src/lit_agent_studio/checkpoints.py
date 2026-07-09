"""Resumable checkpoints — a deep-merged JSON blob per (agent, case, file).

Generic foundation reused by any long-running agent. The single invariant that
makes resume correct: *persist a blob/row before recording its index in the
checkpoint*, so "checkpointed ⟹ output exists." Annexurization uses this to skip
already-OCR'd... (we reuse NormalizedDocs, so) already-voted boundary windows on
a retry.
"""

from __future__ import annotations

import uuid
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from .db.models import Checkpoint


def _deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge `patch` into `base`. Dicts merge; everything else
    (lists, scalars) is replaced. Returns a new dict."""
    out = dict(base)
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


class CheckpointStore:
    """Read / deep-merge-update checkpoints against the `checkpoints` table."""

    def __init__(self, agent_name: str) -> None:
        self._agent = agent_name

    def read(
        self,
        session: Session,
        *,
        case_id: uuid.UUID,
        source_file_id: Optional[uuid.UUID] = None,
    ) -> dict[str, Any]:
        row = self._row(session, case_id=case_id, source_file_id=source_file_id)
        return dict(row.data) if row is not None else {}

    def update(
        self,
        session: Session,
        *,
        case_id: uuid.UUID,
        patch: dict[str, Any],
        source_file_id: Optional[uuid.UUID] = None,
    ) -> dict[str, Any]:
        """Deep-merge `patch` into the stored data, creating the row if needed."""
        row = self._row(
            session, case_id=case_id, source_file_id=source_file_id, for_update=True
        )
        if row is None:
            row = Checkpoint(
                case_id=case_id,
                source_file_id=source_file_id,
                agent_name=self._agent,
                data=dict(patch),
            )
            session.add(row)
            session.flush()
            return dict(row.data)
        merged = _deep_merge(row.data or {}, patch)
        row.data = merged
        # Reassign so SQLAlchemy detects the JSONB change.
        session.add(row)
        session.flush()
        return dict(merged)

    def _row(
        self,
        session: Session,
        *,
        case_id: uuid.UUID,
        source_file_id: Optional[uuid.UUID],
        for_update: bool = False,
    ) -> Optional[Checkpoint]:
        stmt = select(Checkpoint).where(
            Checkpoint.agent_name == self._agent,
            Checkpoint.case_id == case_id,
        )
        if source_file_id is None:
            stmt = stmt.where(Checkpoint.source_file_id.is_(None))
        else:
            stmt = stmt.where(Checkpoint.source_file_id == source_file_id)
        if for_update:
            stmt = stmt.with_for_update()
        return session.scalars(stmt).one_or_none()
