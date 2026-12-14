"""Only standalone plain emphasis may become a real top-level heading."""

import pytest

from tooling.normalization.models import ErrorCode, ValidationOutcome
from tooling.normalization.validator import NormalizationValidator


def document(body):
    return (
        "---\ndocument_id: GUIDE-001\nversion: 1.0\nstatus: Draft\n"
        "last_revised: 2026-08-10\n---\n\n# Guide\n\n"
        f"{body}\n\nEnd of guide.\n"
    )


@pytest.mark.parametrize("before,after", [
    ("**Guide note**", "    ## Guide note"),
    ("    **Guide note**", "## Guide note"),
    ("    **Guide note**", "    ## Guide note"),
    ("**[Guide](guide.md)**", "## [Guide](guide.md)"),
    ("**\x60Guide\x60**", "## \x60Guide\x60"),
    ("**Guide *note***", "## Guide *note*"),
    ("- Guide\n\n  **Note**", "- Guide\n\n  ## Note"),
    ("<pre>\n\n**Note**\n\n</pre>", "<pre>\n\n## Note\n\n</pre>"),
], ids=["into-code", "from-code", "inside-code", "link", "inline-code",
        "nested-emphasis", "list-continuation", "raw-html"])
def test_protected_context_is_preserved(before, after):
    validator = NormalizationValidator()
    source = document(before)
    assert validator.validate(source, source).outcome == ValidationOutcome.COMPLIANT
    result = validator.validate(source, document(after))
    assert result.outcome == ValidationOutcome.QUARANTINE
    if before.startswith("<pre>"):
        assert result.error_code == ErrorCode.ERR_PROTECTED_CONTENT


@pytest.mark.parametrize("prefix", ["", "\n"])
def test_plain_conversion_uses_corresponding_line(prefix):
    result = NormalizationValidator().validate(
        document(prefix + "**Guide note**"), document("## Guide note")
    )
    assert result.outcome == ValidationOutcome.NORMALIZED
    assert result.error_code == ErrorCode.NONE


def test_plain_conversion_leaves_other_contexts_intact():
    protected = "- Guide\n\n  **Note**\n\n<pre>\n\n**Note**\n\n</pre>"
    result = NormalizationValidator().validate(
        document("**Guide note**\n\n" + protected),
        document("## Guide note\n\n" + protected),
    )
    assert result.outcome == ValidationOutcome.NORMALIZED
