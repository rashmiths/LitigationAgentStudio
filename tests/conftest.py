"""Shared fixtures. DB-integration fixtures hit the real (Cloud SQL) database and
skip automatically when it's unreachable, so the offline suite still runs anywhere.

Each `case_env` creates a throwaway Case (+ SourceFile + Segment for FK targets),
yields the ids + a ready AgentContext, and deletes everything on teardown.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import delete

from lit_agent_studio.agents.base import AgentContext
from lit_agent_studio.agents.tools.gemini import GeminiResult
from lit_agent_studio.artifacts.store import ArtifactStore
from lit_agent_studio.db.models import (
    AgentRun,
    Artifact,
    Case,
    CaseProfile,
    Checkpoint,
    GraphEdge,
    GraphNode,
    Segment,
    SourceFile,
)
from lit_agent_studio.db.session import session_scope
from lit_agent_studio.storage import get_storage


@dataclass
class FakeGemini:
    """Stub GeminiTool. Either a fixed `data`, or a queue of `responses` popped per
    call (for multi-pass flows), or `raise_exc` to simulate a tool failure."""

    data: dict | None = None
    responses: list = field(default_factory=list)
    raise_exc: Exception | None = None
    calls: list = field(default_factory=list)

    def run(self, request):  # noqa: ANN001
        self.calls.append(request)
        if self.raise_exc is not None:
            raise self.raise_exc
        if self.responses:
            return GeminiResult(text="", data=self.responses.pop(0))
        return GeminiResult(text="", data=self.data or {})


def _db_reachable() -> bool:
    try:
        with session_scope() as s:
            s.execute(delete(Case).where(Case.id == "00000000-0000-0000-0000-000000000000"))
        return True
    except Exception:  # noqa: BLE001 - any connection/auth failure → skip DB tests
        return False


# tables carrying a case_id, deleted child-first on teardown (robust regardless of
# DB ondelete rules)
_CASE_TABLES = (GraphEdge, GraphNode, Artifact, Checkpoint, AgentRun, Segment,
                CaseProfile, SourceFile)


@pytest.fixture
def case_env() -> Any:
    if not _db_reachable():
        pytest.skip("database not reachable (needs Cloud SQL auth) — skipping DB test")

    with session_scope() as s:
        case = Case(name="__pytest_graph__")
        s.add(case)
        s.flush()
        sf = SourceFile(
            case_id=case.id, original_filename="pytest.pdf",
            content_sha256="0" * 64, storage_uri="gs://pytest/none.pdf",
        )
        s.add(sf)
        s.flush()
        seg = Segment(
            case_id=case.id, source_file_id=sf.id, seq=0, label="Test Document",
            start_page=1, end_page=2, short_name="Sale Deed",
            category_key="property", sub_category_key="deed", summary="sale of a plot",
        )
        s.add(seg)
        s.flush()
        case_id, file_id, seg_id = case.id, sf.id, seg.id

    ctx = AgentContext(case_id=case_id, storage=get_storage(), artifacts=ArtifactStore())
    seg_dict = {
        "id": str(seg_id), "source_file_id": str(file_id),
        "start_page": 1, "end_page": 2, "label": "Sale Deed",
        "category": "property", "sub_category": "deed", "summary": "sale of a plot",
    }
    try:
        yield SimpleNamespace(
            case_id=case_id, file_id=file_id, seg_id=seg_id, ctx=ctx, seg=seg_dict,
        )
    finally:
        with session_scope() as s:
            for model in _CASE_TABLES:
                s.execute(delete(model).where(model.case_id == case_id))
            s.execute(delete(Case).where(Case.id == case_id))
