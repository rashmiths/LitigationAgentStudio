"""Load + render the Annexurization prompt templates (YAML)."""

from __future__ import annotations

import pathlib
from functools import lru_cache
from typing import Any

import yaml

_PROMPTS_DIR = pathlib.Path(__file__).parent / "prompts"


@lru_cache(maxsize=8)
def load_prompt(name: str) -> dict[str, Any]:
    """Load a prompt YAML (expects `system` + `user` keys)."""
    path = _PROMPTS_DIR / f"{name}.yaml"
    with open(path, encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if "system" not in data or "user" not in data:
        raise ValueError(f"prompt {name!r} must define `system` and `user`")
    return data


def render(template: str, **variables: str) -> str:
    """Minimal ``{{ var }}`` substitution (no Jinja dependency)."""
    out = template
    for key, value in variables.items():
        out = out.replace("{{ " + key + " }}", value).replace(
            "{{" + key + "}}", value
        )
    return out
