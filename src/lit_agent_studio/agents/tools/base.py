"""Tool contract.

A Tool is a single capability an agent can invoke (read a file, run OCR, detect
a language, later: web search, graph read/write). Tools are the *only* way an
agent affects the world.

The "agents cannot spawn sub-agents" rule is enforced **structurally, by
construction**: an Agent is handed a `tools` dict + an `AgentContext` and never an
agent factory, so within normal code it has no way to build or run another Agent.
This is a discipline guarantee (kept by that design + code review), NOT a runtime
sandbox — Python wouldn't physically stop a tool that went out of its way to
`import` an agent builder. So: tools must never construct or invoke an Agent.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Generic, TypeVar

In = TypeVar("In")
Out = TypeVar("Out")


class ToolError(Exception):
    """Raised when a tool fails in a way the agent loop should handle."""


class Tool(ABC, Generic[In, Out]):
    """Base class for a single-capability tool."""

    #: Stable name, used in logs / run stats.
    name: str = ""

    @abstractmethod
    def run(self, request: In) -> Out:
        """Execute the tool once and return its result."""
        raise NotImplementedError
