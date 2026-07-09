"""Centralised logging setup."""

from __future__ import annotations

import logging

from rich.logging import RichHandler

from .config import get_settings

_CONFIGURED = False


def configure_logging() -> None:
    """Configure root logging once, using Rich for readable console output."""
    global _CONFIGURED
    if _CONFIGURED:
        return
    settings = get_settings()
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(message)s",
        datefmt="[%X]",
        handlers=[RichHandler(rich_tracebacks=True, show_path=False)],
    )
    _CONFIGURED = True


def get_logger(name: str) -> logging.Logger:
    """Return a configured logger for the given module name."""
    configure_logging()
    return logging.getLogger(name)
