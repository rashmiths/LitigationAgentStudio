"""Text-cleaning tests — must normalize without mangling content."""

from __future__ import annotations

from lit_agent_studio.agents.normalizer.clean import clean_text, word_count


def test_dehyphenation_across_linebreak():
    assert "obligation" in clean_text("obliga-\ntion")


def test_collapses_horizontal_whitespace_only():
    assert clean_text("a    b\t\tc") == "a b c"


def test_collapses_excess_blank_lines():
    assert clean_text("a\n\n\n\n\nb") == "a\n\nb"


def test_strips_control_characters():
    assert clean_text("a\x00b\x07c") == "abc"


def test_normalizes_crlf():
    assert clean_text("a\r\nb") == "a\nb"


def test_empty():
    assert clean_text("") == ""


def test_word_count():
    assert word_count("one two three") == 3
