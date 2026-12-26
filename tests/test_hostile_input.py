"""Unusual line characters and metadata values are judged, never a crash."""
import pytest

from tooling.normalization.models import ErrorCode, ValidationOutcome as Outcome
from tooling.normalization.validator import NormalizationValidator

SEPARATORS = ["\u2028", "\u2029", "\x85", "\x0b", "\x0c", "\x1c"]


def document(body, extra=""):
    return (
        "---\ndocument_id: HOSTILE-001\nversion: 1.0\nstatus: Draft\n"
        f"last_revised: 2026-08-10\n{extra}---\n\n{body}\n"
    )


def outcome(source, candidate):
    return NormalizationValidator().validate(document(source), document(candidate)).outcome


@pytest.mark.parametrize("separator", SEPARATORS)
def test_separator_characters_do_not_shift_headings(separator):
    source = f"# T\n\none{separator}two\n\n\n## H\n\nx"
    assert outcome(source, source.replace("\n\n\n", "\n\n")) == Outcome.NORMALIZED


@pytest.mark.parametrize("separator", SEPARATORS)
def test_a_separator_cannot_become_a_line_break(separator):
    source = f"# T\n\npara{separator}## Injected{separator}more"
    assert outcome(source, source) == Outcome.COMPLIANT
    assert outcome(source, source.replace(separator, "\n")) == Outcome.QUARANTINE


@pytest.mark.parametrize("value", [
    "!!map ab", "!!map [q]", "!!set ab", "!!omap ab", "2026-13-45", "!!int abc", "!!float z",
    "!!bool z", "!!timestamp foo", '!!int ""', '!!float ""', '!!int "-"', r'"\UFFFFFFFF"', r'"\ud800"',
    ":".join(["1"] * 200) + ":1.5", "9" * 5000, "[" * 1500 + "]" * 1500,
], ids=lambda value: value[:16])
def test_malformed_metadata_values_are_quarantined(value):
    text = document("# T\n\nx", f"x: {value}\n")
    result = NormalizationValidator().validate(text, text)
    assert result.outcome == Outcome.QUARANTINE
    assert result.error_code == ErrorCode.ERR_FM_SYNTAX


@pytest.mark.parametrize("hidden", ["\x0c", "\xa0", "\u2028"])
def test_a_conversion_cannot_drop_or_add_an_invisible_character(hidden):
    source, candidate = "# T\n\n**New**\n\nx", "# T\n\n## New\n\nx"
    assert outcome(source, candidate) == Outcome.NORMALIZED
    assert outcome(source.replace("**New**", "**New**" + hidden), candidate) == Outcome.QUARANTINE
    assert outcome(source, candidate.replace("## New", "## New" + hidden)) == Outcome.QUARANTINE


def test_a_malformed_root_is_quarantined():
    text = "---\n!!map ab\n---\n\n# T\n"
    assert NormalizationValidator().validate(text, text).error_code == ErrorCode.ERR_FM_SYNTAX
