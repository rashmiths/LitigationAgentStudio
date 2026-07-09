"""Typed-artifact framework.

Agents communicate only through typed artifacts. Each artifact is a Pydantic
model that declares its `artifact_type`; the ArtifactStore persists it to
Postgres and handles versioning for incremental re-runs.
"""

from .base import ArtifactModel, register_artifact, resolve_artifact_model
from .store import ArtifactStore

__all__ = [
    "ArtifactModel",
    "ArtifactStore",
    "register_artifact",
    "resolve_artifact_model",
]
