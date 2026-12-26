import re
from bisect import bisect_left

import yaml

from .models import DocumentParse, ErrorCode
from .parser import split_lines


class DeltaClassifier:
    LEGACY_METADATA_MAP = {
        "Document ID": "document_id",
        "Version": "version",
        "Status": "status",
        "Last Revised": "last_revised",
    }

    TERMINAL_PUNCTUATION = (".", ",", ";", ":", "?", "!")

    def _visual_heading_content(self, line: str) -> str | None:
        # Other invisible characters are content, and must not vanish in a conversion.
        stripped = line.strip(" \t")
        patterns = (
            r"\*\*(.+?)\*\*",
            r"\*([^*]+)\*",
            r"_([^_]+)_",
        )

        for pattern in patterns:
            match = re.fullmatch(pattern, stripped)

            if match:
                return match.group(1)

        return None

    def classify(
        self,
        source: DocumentParse,
        candidate: DocumentParse,
        classification_log: list[str],
    ) -> ErrorCode:
        # No transformation.
        if source.raw_text == candidate.raw_text:
            classification_log.append(
                "DELTA|NONE|prepared_source_and_candidate_identical"
            )
            return ErrorCode.NONE

        metadata_result = self._verify_metadata(
            source,
            candidate,
            classification_log,
        )

        if metadata_result != ErrorCode.NONE:
            return metadata_result

        if source.protected_elements != candidate.protected_elements:
            classification_log.append(
                "PROTECTED_CONTENT|REJECTED|"
                "error=ERR_PROTECTED_CONTENT"
            )
            return ErrorCode.ERR_PROTECTED_CONTENT

        if source.protected_elements:
            classification_log.append(
                "PROTECTED_CONTENT|PRESERVED|"
                f"count={len(source.protected_elements)}"
            )

        for transformation in source.whitespace_transformations:
            classification_log.append(
                "BODY|AUTHORIZED|"
                f"class={transformation}"
            )

        return self._verify_body_transformations(
            source,
            candidate,
            classification_log,
        )

    def _verify_metadata(
        self,
        source: DocumentParse,
        candidate: DocumentParse,
        classification_log: list[str],
    ) -> ErrorCode:
        migrated_source = {}
        migrated_keys = []

        for key, value in source.frontmatter_data.items():
            if key in self.LEGACY_METADATA_MAP:
                normalized_key = self.LEGACY_METADATA_MAP[key]
                migrated_keys.append((key, normalized_key))
            else:
                normalized_key = key

            migrated_source[normalized_key] = value

        # Rewrite only parser-identified top-level key spans. Scalar spelling,
        # comments and nested values must survive byte-for-byte.
        expected = source.frontmatter_raw
        mapping = yaml.compose(expected, Loader=yaml.SafeLoader)
        for key, _ in reversed(mapping.value):
            if key.value in self.LEGACY_METADATA_MAP:
                expected = (expected[:key.start_mark.index]
                            + self.LEGACY_METADATA_MAP[key.value]
                            + expected[key.end_mark.index:])

        if (len(migrated_source) != len(source.frontmatter_data)
                or expected != candidate.frontmatter_raw
                or migrated_source != candidate.frontmatter_data):
            classification_log.append(
                "METADATA|REJECTED|error=ERR_PROTECTED_CONTENT"
            )
            return ErrorCode.ERR_PROTECTED_CONTENT

        for source_key, candidate_key in sorted(migrated_keys):
            classification_log.append(
                "METADATA|AUTHORIZED|"
                f"class=KEY_STANDARDIZATION;source={source_key};"
                f"candidate={candidate_key}"
            )

        return ErrorCode.NONE

    @staticmethod
    def _parented_outline(levels: dict[int, int]) -> dict[int, tuple[int, int | None]]:
        """Identify parents by comparison line, even when titles repeat."""
        stack = []
        outline = {}
        for line, level in levels.items():
            if level > len(stack) + 1 or (level == 1 and stack):
                return {}  # Missing ancestor or multiple roots.
            del stack[level - 1:]
            outline[line] = (level, stack[-1] if stack else None)
            stack.append(line)
        return outline

    @staticmethod
    def _conversion_plan(source: DocumentParse, outline: dict) -> dict[int, tuple[int, int]]:
        """Choose only unique insertions into the original top-level outline."""
        lines = list(outline)
        plan = {}
        for line in source.heading_conversion_text:
            pos = bisect_left(lines, line)
            if not pos:
                continue
            previous = lines[pos - 1]
            depth, parent = outline[previous]
            # No skipped depth, no second H1. A shallower insertion than
            # the next heading would become its parent, displacing the
            # original one. Other existing parents then follow by nesting.
            deepest = min(6, depth + 1)
            shallowest = outline[lines[pos]][0] if pos < len(lines) else 2
            if shallowest != deepest:
                continue  # Either no legal insertion or multiple choices.
            # At H6 only a sibling is possible. Otherwise this is a child.
            target_parent = previous if deepest > depth else parent
            if target_parent is not None:
                plan[line] = (deepest, target_parent)
        return plan

    def _verify_body_transformations(
        self,
        source: DocumentParse,
        candidate: DocumentParse,
        classification_log: list[str],
    ) -> ErrorCode:
        source_body = source.body_raw
        candidate_body = candidate.body_raw
        if source_body == candidate_body:
            classification_log.append("BODY|NONE|no_body_delta")
            return ErrorCode.NONE

        source_lines = split_lines(source_body)
        candidate_lines = split_lines(candidate_body)

        if len(source_lines) != len(candidate_lines):
            classification_log.append(
                "BODY|REJECTED|error=ERR_UNAUTHORIZED_DELTA;"
                f"source_lines={len(source_lines)};"
                f"candidate_lines={len(candidate_lines)}"
            )
            return ErrorCode.ERR_UNAUTHORIZED_DELTA

        expected = self._parented_outline(source.outline)
        plan = self._conversion_plan(source, expected)
        actual = self._parented_outline(candidate.outline)

        for index, (source_line, candidate_line) in enumerate(
            zip(source_lines, candidate_lines)
        ):
            if source_line == candidate_line:
                continue

            if self._is_running_prose_mutation(
                source_line,
                candidate_line,
            ):
                classification_log.append(
                    "BODY_LINE|REJECTED|"
                    f"line={index + 1};error=ERR_PROSE_MUTATION"
                )
                return ErrorCode.ERR_PROSE_MUTATION

            result = self._verify_heading_conversion(
                source_lines,
                candidate_lines,
                index,
                source_line,
                candidate_line,
            )

            # Text equality alone cannot establish the Markdown context.
            if result == ErrorCode.NONE:
                text = source.heading_conversion_text.get(index)
                if (
                    text is None
                    or candidate.heading_conversion_text.get(index) != text
                    or index not in plan
                    or actual.get(index) != plan[index]
                ):
                    result = ErrorCode.ERR_UNAUTHORIZED_DELTA
                else:
                    expected[index] = plan[index]

            if result != ErrorCode.NONE:
                classification_log.append(
                    "BODY_LINE|REJECTED|"
                    f"line={index + 1};error={result.value}"
                )
                return result

            classification_log.append(
                "BODY_LINE|AUTHORIZED|"
                f"line={index + 1};class=VISUAL_STYLING_REMOVAL"
            )
            classification_log.append(
                "BODY_LINE|AUTHORIZED|"
                f"line={index + 1};class=HEADING_SYNTAX_INJECTION"
            )

        if actual != expected:
            classification_log.append("BODY|REJECTED|error=ERR_UNAUTHORIZED_DELTA")
            return ErrorCode.ERR_UNAUTHORIZED_DELTA

        return ErrorCode.NONE

    def _is_running_prose_mutation(
        self,
        source_line: str,
        candidate_line: str,
    ) -> bool:
        source_text = source_line.strip()
        candidate_text = candidate_line.strip()

        if not source_text or not candidate_text:
            return False

        # Exclude the authorized visual-heading pathway.
        if self._visual_heading_content(source_text) is not None:
            return False

        if re.fullmatch(r"(#{1,6})[ \t]+(.+)", candidate_text):
            return False

        # Explicit heading syntax changes are structural, not prose.
        if source_text.startswith("#") or candidate_text.startswith("#"):
            return False

        return True
    def _verify_heading_conversion(
        self,
        source_lines: list[str],
        candidate_lines: list[str],
        index: int,
        source_line: str,
        candidate_line: str,
    ) -> ErrorCode:
        heading_match = re.fullmatch(
            r"(#{1,6})[ \t]+(.+)",
            candidate_line.strip(" \t"),
        )

        source_content = self._visual_heading_content(source_line)

        if source_content is None or not heading_match:
            return ErrorCode.ERR_UNAUTHORIZED_DELTA

        candidate_content = heading_match.group(2)

        # Underlying heading text must be identical.
        if source_content != candidate_content:
            return ErrorCode.ERR_PROSE_MUTATION

        # Running-prose punctuation is not eligible.
        if source_content.endswith(self.TERMINAL_PUNCTUATION):
            return ErrorCode.ERR_UNAUTHORIZED_DELTA

        # Source heading candidate must be surrounded by blank lines.
        previous_blank = (
            index > 0
            and source_lines[index - 1].strip() == ""
        )

        next_blank = (
            index + 1 < len(source_lines)
            and source_lines[index + 1].strip() == ""
        )

        if not previous_blank or not next_blank:
            return ErrorCode.ERR_UNAUTHORIZED_DELTA

        # Candidate conversion may change only the heading syntax.
        # Surrounding lines themselves must remain unchanged.
        if index > 0:
            if source_lines[index - 1] != candidate_lines[index - 1]:
                return ErrorCode.ERR_UNAUTHORIZED_DELTA

        if index + 1 < len(source_lines):
            if source_lines[index + 1] != candidate_lines[index + 1]:
                return ErrorCode.ERR_UNAUTHORIZED_DELTA

        return ErrorCode.NONE
