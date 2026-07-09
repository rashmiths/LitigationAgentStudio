"""Base class and registry for typed artifacts."""

from __future__ import annotations

from typing import ClassVar, Type, TypeVar

from pydantic import BaseModel, ConfigDict

T = TypeVar("T", bound="ArtifactModel")

_REGISTRY: dict[str, Type["ArtifactModel"]] = {}


class ArtifactModel(BaseModel):
    """Base for every typed artifact passed between agents.

    Subclasses set ``artifact_type`` (the name used in `CAPS` in the spec, e.g.
    ``NormalizedDocs``) and optionally bump ``schema_version`` when the shape
    changes. The model body holds the actual structured data.
    """

    model_config = ConfigDict(extra="forbid")

    # Class-level metadata (not serialized fields).
    artifact_type: ClassVar[str] = ""
    schema_version: ClassVar[str] = "1"

    def __init_subclass__(cls, **kwargs: object) -> None:
        super().__init_subclass__(**kwargs)
        # Auto-register concrete artifact types.
        if cls.artifact_type:
            register_artifact(cls)


def register_artifact(model: Type["ArtifactModel"]) -> Type["ArtifactModel"]:
    """Register an artifact model under its `artifact_type`."""
    key = model.artifact_type
    if not key:
        raise ValueError(f"{model.__name__} must set a non-empty artifact_type")
    existing = _REGISTRY.get(key)
    if existing is not None and existing is not model:
        raise ValueError(
            f"artifact_type {key!r} already registered to {existing.__name__}"
        )
    _REGISTRY[key] = model
    return model


def resolve_artifact_model(artifact_type: str) -> Type["ArtifactModel"]:
    """Return the model class registered for `artifact_type`."""
    try:
        return _REGISTRY[artifact_type]
    except KeyError as exc:
        raise KeyError(
            f"No artifact model registered for {artifact_type!r}. "
            "Is its module imported?"
        ) from exc
