"""Conservative text cleanup.

Deliberately light-touch: downstream agents trace spans back to pages, so we
must not rewrite content — only normalize encoding/whitespace and undo
line-break hyphenation that OCR and PDF extraction introduce.
"""

from __future__ import annotations

import re
import unicodedata

# Strip control characters except tab/newline.
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
# A word split across a line break by a hyphen: "obliga-\ntion" -> "obligation".
_DEHYPHENATE_RE = re.compile(r"(\w)-\n(\w)")
# Collapse runs of spaces/tabs (not newlines).
_HSPACE_RE = re.compile(r"[ \t]{2,}")
# Collapse 3+ blank lines down to a paragraph break.
_BLANKLINES_RE = re.compile(r"\n{3,}")


def clean_text(text: str) -> str:
    if not text:
        return ""
    # Normalize to canonical composed form (important for Indic scripts).
    text = unicodedata.normalize("NFC", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _CONTROL_RE.sub("", text)
    text = _DEHYPHENATE_RE.sub(r"\1\2", text)
    # Trim trailing spaces on each line.
    text = "\n".join(line.rstrip() for line in text.split("\n"))
    text = _HSPACE_RE.sub(" ", text)
    text = _BLANKLINES_RE.sub("\n\n", text)
    return text.strip()


def word_count(text: str) -> int:
    return len(text.split())
