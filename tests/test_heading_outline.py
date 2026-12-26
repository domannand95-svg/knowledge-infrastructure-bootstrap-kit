"""A candidate cannot select a level or make itself an existing heading's parent."""
import pytest

from tooling.normalization.models import ValidationOutcome as Outcome
from tooling.normalization.validator import NormalizationValidator


def document(body):
    return (
        "---\ndocument_id: OUTLINE-001\nversion: 1.0\nstatus: Draft\n"
        "last_revised: 2026-08-10\n---\n\n" + body + "\n\nEnd.\n"
    )


def conversion(body, level):
    return NormalizationValidator().validate(
        document(body), document(body.replace("**New**", "#" * level + " New"))
    ).outcome


def test_only_h2_under_title():
    body = "# Guide\n\n**New**\n\n## Later"
    assert conversion(body, 2) == Outcome.NORMALIZED
    assert conversion(body, 3) == Outcome.QUARANTINE


def test_existing_child_keeps_its_source_parent():
    body = "# Guide\n\n## Parent\n\n**New**\n\n### Child\n\n#### Detail"
    # Both proposals are sequential. Only H3 leaves Child under Parent.
    assert conversion(body, 3) == Outcome.NORMALIZED
    assert conversion(body, 2) == Outcome.QUARANTINE


def test_same_title_does_not_mean_same_parent():
    body = "# Guide\n\n## New\n\n**New**\n\n### Child"
    assert conversion(body, 2) == Outcome.QUARANTINE


@pytest.mark.parametrize("tail", ["", "\n\n## Sibling"])
@pytest.mark.parametrize("level", [2, 3])
def test_refuse_ambiguous_sibling_or_child(tail, level):
    body = "# Guide\n\n## Parent\n\n**New**" + tail
    assert conversion(body, level) == Outcome.QUARANTINE


def test_missing_root_cannot_be_supplied_by_candidate():
    assert conversion("**New**\n\n## Later", 1) == Outcome.QUARANTINE


def test_cannot_fill_missing_parent_in_skipped_source_outline():
    assert conversion("# Guide\n\n**New**\n\n### Orphan", 2) == Outcome.QUARANTINE


def test_each_conversion_uses_source_positions_after_blank_cleanup():
    source = "# Guide\n\n\n**First**\n\n## Parent\n\n\n**New**\n\n### Child"
    candidate = "# Guide\n\n## First\n\n## Parent\n\n### New\n\n### Child"
    validate = NormalizationValidator().validate
    assert validate(document(source), document(candidate)).outcome == Outcome.NORMALIZED
    changed = candidate.replace("### New", "## New")
    assert validate(document(source), document(changed)).outcome == Outcome.QUARANTINE


def test_candidate_cannot_use_an_earlier_conversion_as_parent():
    body = "# Guide\n\n**First**\n\n**Second**"
    candidate = "# Guide\n\n## First\n\n### Second"
    assert NormalizationValidator().validate(
        document(body), document(candidate)
    ).outcome == Outcome.QUARANTINE
