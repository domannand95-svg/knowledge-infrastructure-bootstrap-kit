"""Canonical frontmatter checks for Bootstrap #1."""

import pytest

from tooling.normalization.models import ErrorCode, ValidationOutcome, ValidatorError
from tooling.normalization.parser import DeterministicParser
from tooling.normalization.validator import NormalizationValidator


METADATA = """document_id: GUIDE-001
version: 1.0
status: Draft
last_revised: 2026-08-10"""


def validate(source, candidate):
    def document(metadata):
        return f"---\n{metadata}\n---\n\n# Guide\n\nOrdinary notes.\n"

    return NormalizationValidator().validate(document(source), document(candidate))


@pytest.mark.parametrize("replacement", [
    "status: Final\nstatus: Draft",
    "status: Draft\nstatus: Final",
    "status: Draft\nstatus: Draft",
    "<<: {status: Draft}",
    "<<: {status: Final}\nstatus: Draft",
])
def test_unique_direct_status(replacement):
    candidate = METADATA.replace("status: Draft", replacement)
    assert validate(METADATA, candidate).error_code == ErrorCode.ERR_FM_SYNTAX


def test_duplicate_nested_key():
    result = validate(
        METADATA + "\nnotes: {label: Guide}",
        METADATA + "\nnotes: {label: Guide, label: Guide}",
    )
    assert result.error_code == ErrorCode.ERR_FM_SYNTAX


@pytest.mark.parametrize("replacement", [
    "Status: Final\nstatus: Draft",
    "status: Draft\nStatus: Final",
])
def test_legacy_collision(replacement):
    source = METADATA.replace("status: Draft", replacement)
    assert validate(source, METADATA).outcome == ValidationOutcome.QUARANTINE


@pytest.mark.parametrize("before,after", [
    ("1.0", "1.00"),
    ("1.00000000000000001", "1.00000000000000002"),
])
def test_scalar_spelling(before, after):
    result = validate(METADATA.replace("1.0", before), METADATA.replace("1.0", after))
    assert result.outcome == ValidationOutcome.QUARANTINE


@pytest.mark.parametrize("value", [
    "&label Draft",
    "&label Draft\nnote: *label",
    "[Draft]",
    "{label: Draft}",
    "Draft\nnotes: {label: &text Guide}",
])
def test_unchanged_metadata_must_still_be_valid(value):
    metadata = METADATA.replace("status: Draft", "status: " + value)
    result = validate(metadata, metadata)
    assert result.outcome == ValidationOutcome.QUARANTINE
    assert result.error_code == ErrorCode.ERR_FM_SYNTAX


@pytest.mark.parametrize("value", ["Draft", '"Draft & revised *label"'])
def test_one_to_one_rename_preserves_scalar(value):
    candidate = METADATA.replace("Draft", value)
    source = candidate.replace("status:", "Status:")
    assert validate(source, candidate).outcome == ValidationOutcome.NORMALIZED


REQUIRED_FIELDS = [
    ("document_id", "Document ID", "GUIDE-001"),
    ("version", "Version", "1.0"),
    ("last_revised", "Last Revised", "2026-08-10"),
    ("status", "Status", "Draft"),
]


@pytest.mark.parametrize("canonical,legacy,original", REQUIRED_FIELDS)
@pytest.mark.parametrize("use_legacy", [False, True], ids=["canonical", "legacy"])
@pytest.mark.parametrize("value", ["[item]", "{label: item}"], ids=["sequence", "mapping"])
def test_required_fields_reject_collections_even_unchanged(
    canonical, legacy, original, use_legacy, value
):
    key = legacy if use_legacy else canonical
    metadata = METADATA.replace(f"{canonical}: {original}", f"{key}: {value}")
    # Check the source independently of the candidate's canonical key requirement.
    text = f"---\n{metadata}\n---\n\n# Guide\n\nOrdinary notes.\n"
    with pytest.raises(ValidatorError) as error:
        DeterministicParser().parse(text, is_candidate=False)
    assert error.value.code == ErrorCode.ERR_FM_SYNTAX
    result = validate(metadata, metadata)
    assert result.outcome == ValidationOutcome.QUARANTINE
    assert result.error_code == ErrorCode.ERR_FM_SYNTAX


@pytest.mark.parametrize("canonical,legacy,original", REQUIRED_FIELDS)
def test_required_scalar_survives_legacy_rename(canonical, legacy, original):
    candidate = METADATA.replace("version: 1.0", "version: 1.00000000000000001")
    source = candidate.replace(f"{canonical}:", f"{legacy}:")
    assert validate(candidate, candidate).outcome == ValidationOutcome.COMPLIANT
    assert validate(source, candidate).outcome == ValidationOutcome.NORMALIZED
