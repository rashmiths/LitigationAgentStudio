"""Language detection tests — script-aware, multilingual."""

from __future__ import annotations

from lit_agent_studio.agents.tools.language_detect import (
    LangDetectRequest,
    LanguageDetectTool,
)

tool = LanguageDetectTool()


def _detect(text: str):
    return tool.run(LangDetectRequest(text=text))


def test_english_latin():
    result = _detect("This is a plain English sentence about a contract.")
    assert result.dominant == "en"


def test_hindi_devanagari():
    result = _detect("यह एक अनुबंध के बारे में वाक्य है।")
    assert result.dominant == "hi"


def test_kannada_script():
    result = _detect("ಇದು ಒಂದು ಒಪ್ಪಂದದ ಬಗ್ಗೆ ವಾಕ್ಯ.")
    assert result.dominant == "kn"


def test_mixed_english_hindi_reports_both():
    result = _detect("This agreement अनुबंध covers both parties पक्षकार fully.")
    langs = {x.language for x in result.languages}
    assert "en" in langs and "hi" in langs


def test_empty_returns_nothing():
    assert _detect("").languages == []


def test_no_letters_returns_nothing():
    assert _detect("123 456 !!! ###").languages == []
