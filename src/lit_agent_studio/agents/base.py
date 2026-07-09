"""Agent base class.

Encodes the studio's invariants for every agent block:

* **single fixed task** — one Agent subclass does one job and declares the
  artifact types it produces;
* **calls tools** — an agent's only capabilities are the Tools it is handed;
* **loops until done** — `_run` implements the agent's loop and returns when its
  task is complete;
* **cannot spawn sub-agents** — the agent is given tools and a context, never an
  agent factory; nothing in this base lets an agent construct or invoke another
  Agent;
* **typed artifacts in/out** — agents read inputs and write outputs only through
  the ArtifactStore.

`run` is a template method: it opens an AgentRun audit record, calls the
subclass `_run`, and records success/failure + stats.
"""

from __future__ import annotations

import uuid
from abc import ABC, abstractmethod
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterator, Optional

from ..artifacts.store import ArtifactStore
from ..config import Settings, get_settings
from ..db.models import AgentRun
from ..db.session import session_scope
from ..logging import get_logger
from ..storage.base import ObjectStorage
from .tools.base import Tool


@dataclass
class AgentContext:
    """Everything an agent needs to do its job, and nothing that lets it spawn
    another agent."""

    case_id: uuid.UUID
    storage: ObjectStorage
    artifacts: ArtifactStore
    settings: Settings = field(default_factory=get_settings)


@dataclass
class AgentResult:
    """Outcome of an agent run."""

    agent_name: str
    status: str  # "done" | "failed"
    produced_artifact_ids: list[uuid.UUID] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None


class Agent(ABC):
    """Base class for a single-purpose agent block."""

    #: Stable agent name (used in audit records and logs).
    name: str = ""
    #: Artifact types this agent may produce (CAPS names from the spec).
    produces: tuple[str, ...] = ()

    def __init__(self, tools: Optional[dict[str, Tool[Any, Any]]] = None) -> None:
        if not self.name:
            raise ValueError(f"{type(self).__name__} must set a class-level `name`")
        self._tools: dict[str, Tool[Any, Any]] = dict(tools or {})
        self.log = get_logger(f"agent.{self.name}")

    # ── tool access ──────────────────────────────────────────────────────────
    def tool(self, name: str) -> Tool[Any, Any]:
        """Return a tool by name, or raise if the agent wasn't given it."""
        try:
            return self._tools[name]
        except KeyError as exc:
            raise KeyError(
                f"Agent {self.name!r} has no tool {name!r}; "
                f"available: {sorted(self._tools)}"
            ) from exc

    # ── lifecycle ────────────────────────────────────────────────────────────
    def run(self, ctx: AgentContext) -> AgentResult:
        """Run the agent within an audited AgentRun record."""
        run_id = self._open_run(ctx.case_id)
        self.log.info("starting on case %s", ctx.case_id)
        try:
            result = self._run(ctx)
        except Exception as exc:  # noqa: BLE001 - record then re-raise
            self.log.exception("failed")
            self._close_run(run_id, status="failed", error=str(exc), stats={})
            raise
        self._close_run(run_id, status=result.status, error=result.error, stats=result.stats)
        self.log.info("done: %s", result.stats)
        return result

    @abstractmethod
    def _run(self, ctx: AgentContext) -> AgentResult:
        """Subclass loop. Read inputs, do the work, write artifacts, return."""
        raise NotImplementedError

    # ── audit helpers ────────────────────────────────────────────────────────
    @contextmanager
    def audited_run(self, case_id: uuid.UUID, stats: dict[str, Any]) -> Iterator[None]:
        """Wrap a unit of work (e.g. a per-file/HTTP step that doesn't go through
        ``run()``) in an AgentRun record, so orchestrator-driven runs are still
        audited. Records ``failed`` + the error on exception, else ``done``;
        the passed `stats` dict (mutated by the caller) is saved either way."""
        run_id = self._open_run(case_id)
        try:
            yield
        except Exception as exc:  # noqa: BLE001 - record then re-raise
            self._close_run(run_id, status="failed", error=str(exc), stats=stats)
            raise
        self._close_run(run_id, status="done", error=None, stats=stats)

    def _open_run(self, case_id: uuid.UUID) -> uuid.UUID:
        with session_scope() as session:
            run = AgentRun(case_id=case_id, agent_name=self.name, status="running")
            session.add(run)
            session.flush()
            return run.id

    def _close_run(
        self,
        run_id: uuid.UUID,
        *,
        status: str,
        error: Optional[str],
        stats: dict[str, Any],
    ) -> None:
        with session_scope() as session:
            run = session.get(AgentRun, run_id)
            if run is None:
                return
            run.status = status
            run.error = error
            run.stats = stats
            run.finished_at = datetime.now(timezone.utc)
