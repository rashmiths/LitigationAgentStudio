"""language_detect tool.

Hybrid detector: Unicode *script* ranges reliably separate Latin from the major
Indian scripts (Devanagari, Kannada, Tamil, ...). For Latin text we refine to a
specific language with `langdetect` when available, defaulting to English.

Returns shares per language so a page that mixes English and Hindi is recorded
as such rather than forced to a single label.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field

from .base import Tool

# Representative BCP-47 code per Unicode script block. Script→language isn't 1:1
# (Devanagari covers hi/mr/ne); these are hints, matching our OCR language hints.
_SCRIPT_TO_LANG = {
    "DEVANAGARI": "hi",
    "KANNADA": "kn",
    "TAMIL": "ta",
    "TELUGU": "te",
    "BENGALI": "bn",
    "GUJARATI": "gu",
    "GURMUKHI": "pa",
    "MALAYALAM": "ml",
    "ORIYA": "or",
    "ARABIC": "ur",  # Urdu in this corpus
    "LATIN": "en",  # refined below
}


@dataclass
class LangDetectRequest:
    text: str


@dataclass
class DetectedLang:
    language: str
    share: float


@dataclass
class LangDetectResult:
    languages: list[DetectedLang] = field(default_factory=list)

    @property
    def dominant(self) -> str:
        return self.languages[0].language if self.languages else "und"


def _script_of(ch: str) -> str | None:
    """Return the Unicode script name for a letter, or None for non-letters."""
    if not ch.isalpha():
        return None
    try:
        name = unicodedata.name(ch)
    except ValueError:
        return None
    # The script is the first word of the character name for these blocks.
    first = name.split(" ", 1)[0]
    return first if first in _SCRIPT_TO_LANG else None


class LanguageDetectTool(Tool[LangDetectRequest, LangDetectResult]):
    """Detect the language mix of a block of text."""

    name = "language_detect"

    def run(self, request: LangDetectRequest) -> LangDetectResult:
        text = request.text or ""
        counts: dict[str, int] = {}
        for ch in text:
            script = _script_of(ch)
            if script is None:
                continue
            counts[script] = counts.get(script, 0) + 1

        total = sum(counts.values())
        if total == 0:
            return LangDetectResult(languages=[])

        # Refine the Latin portion to a concrete language.
        latin_lang = self._refine_latin(text) if "LATIN" in counts else None

        shares: dict[str, float] = {}
        for script, n in counts.items():
            lang = latin_lang if script == "LATIN" and latin_lang else _SCRIPT_TO_LANG[script]
            shares[lang] = shares.get(lang, 0.0) + n / total

        ordered = sorted(shares.items(), key=lambda kv: kv[1], reverse=True)
        return LangDetectResult(
            languages=[DetectedLang(language=lang, share=round(s, 4)) for lang, s in ordered]
        )

    @staticmethod
    def _refine_latin(text: str) -> str:
        try:
            from langdetect import DetectorFactory, detect

            DetectorFactory.seed = 0
            code = detect(text)
            # langdetect returns e.g. "en", "fr"; keep it if Latin-scripted.
            return code if code else "en"
        except Exception:  # noqa: BLE001 - any failure → assume English
            return "en"
