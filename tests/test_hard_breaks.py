"""Check original CommonMark semantics independently of normalized line text."""
import pytest

from tooling.normalization.models import ValidationOutcome as Outcome
from tooling.normalization.parser import DeterministicParser
from tooling.normalization.validator import NormalizationValidator


def document(body):
    return (
        "---\ndocument_id: BREAK-001\nversion: 1.0\nstatus: Draft\n"
        "last_revised: 2026-08-10\n---\n\n# Guide\n\n" + body + "\n"
    )


def breaks(body):
    return [
        child.type
        for token in DeterministicParser().md.parse(body)
        for child in token.children or []
        if child.type in ("hardbreak", "softbreak")
    ]


@pytest.mark.parametrize("template", [
    "First{}\nSecond", "- First{}\n  Second", "> First{}\n> Second",
], ids=["paragraph", "list", "blockquote"])
def test_preserve_breaks_and_clean_inert_spaces(template):
    hard = template.format("  ")
    soft = template.format("")
    assert breaks(hard) == ["hardbreak"]
    assert breaks(soft) == ["softbreak"]
    validate = NormalizationValidator().validate
    assert validate(document(hard), document(hard)).outcome == Outcome.COMPLIANT
    for original in (hard, soft):
        messy = original + "   "
        assert breaks(messy) == breaks(original)
        assert validate(document(messy), document(original)).outcome == Outcome.NORMALIZED
    single = template.format(" ")
    assert breaks(single) == breaks(soft)
    assert validate(document(single), document(soft)).outcome == Outcome.NORMALIZED


@pytest.mark.parametrize("template", [
    "First{}\nSecond", "- First{}\n  Second", "> First{}\n> Second",
], ids=["paragraph", "list", "blockquote"])
@pytest.mark.parametrize("before,after", [("  ", ""), ("", "  "), ("\\ ", "\\")],
                         ids=["remove", "insert", "expose-backslash"])
def test_break_changes_are_refused(template, before, after):
    source, candidate = template.format(before), template.format(after)
    assert breaks(source) != breaks(candidate)
    result = NormalizationValidator().validate(document(source), document(candidate))
    assert result.outcome == Outcome.QUARANTINE


def test_breaks_cannot_move_within_paragraph():
    first = "First   \nSecond\nThird"
    second = "First\nSecond   \nThird"
    assert breaks(first) == ["hardbreak", "softbreak"]
    assert breaks(second) == ["softbreak", "hardbreak"]
    assert NormalizationValidator().validate(
        document(first), document(second)
    ).outcome == Outcome.QUARANTINE
