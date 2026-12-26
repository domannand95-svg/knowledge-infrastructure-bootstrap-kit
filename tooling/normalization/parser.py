import json
import re

import yaml
from markdown_it import MarkdownIt

from .models import (
    DocumentParse,
    HeadingNode,
    ProtectedElement,
    ErrorCode,
    ValidatorError,
)


def split_lines(text: str) -> list[str]:
    """Split into the lines that Markdown sees.

    str.splitlines() also splits at form feeds, U+2028 and similar characters. Markdown does
    not, so its line numbers and headings would no longer match.
    """
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    return lines


class UniqueLoader(yaml.SafeLoader):
    def compose_node(self, parent, index):
        # Alias events and anchored node events both carry an anchor name.
        if self.peek_event().anchor is not None:
            raise yaml.YAMLError("Metadata anchors and aliases are not allowed")
        return super().compose_node(parent, index)

    def construct_document(self, node):
        if isinstance(node, yaml.MappingNode):
            for key, value in node.value:
                if key.value in (
                    "document_id", "Document ID",
                    "version", "Version",
                    "last_revised", "Last Revised",
                    "status", "Status",
                ) and not isinstance(value, yaml.ScalarNode):
                    raise yaml.YAMLError("Required metadata must be a scalar")
        return super().construct_document(node)

    def construct_mapping(self, node, deep=False):
        if not isinstance(node, yaml.MappingNode):
            raise yaml.YAMLError("Expected a mapping")
        seen = set()
        for key, _ in node.value:
            if not isinstance(key, yaml.ScalarNode) or key.tag != "tag:yaml.org,2002:str":
                raise yaml.YAMLError("Expected a plain string key")
            if key.value in seen:
                raise yaml.YAMLError("Duplicate metadata key")
            seen.add(key.value)
        return super().construct_mapping(node, deep)


class DeterministicParser:
    URL_PATTERN = re.compile(r"https?://[^\s<>()\[\]{}]+")
    CITATION_PATTERN = re.compile(
        r"\[(?P<key>[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+)\]"
    )

    def __init__(self):
        self.md = MarkdownIt("commonmark").enable("table")
        self.required_keys = {
            "document_id",
            "version",
            "status",
            "last_revised",
        }

    def _prepare_source(self, text: str) -> str:
        if text.startswith("\ufeff"):
            text = text[1:]

        return text.replace("\r\n", "\n").replace("\r", "\n")

    def _prepare_candidate(self, text: str) -> str:
        if text.startswith("\ufeff"):
            raise ValidatorError(
                ErrorCode.ERR_FM_SYNTAX,
                "Candidate contains a UTF-8 BOM.",
            )

        if "\r\n" in text or "\r" in text:
            raise ValidatorError(
                ErrorCode.ERR_UNAUTHORIZED_DELTA,
                "Candidate must use LF line endings.",
            )

        return text

    def _validate_fenced_code_blocks(self, text: str) -> None:
        opening_character = None
        opening_length = 0

        for line in split_lines(text):
            if opening_character is None:
                opening_match = re.match(
                    r"^ {0,3}(`{3,}|~{3,})(.*)$",
                    line,
                )

                if opening_match:
                    fence = opening_match.group(1)
                    opening_character = fence[0]
                    opening_length = len(fence)

                continue

            closing_match = re.match(
                rf"^ {{0,3}}({re.escape(opening_character)}"
                rf"{{{opening_length},}})[ \t]*$",
                line,
            )

            if closing_match:
                opening_character = None
                opening_length = 0

        if opening_character is not None:
            raise ValidatorError(
                ErrorCode.ERR_PROTECTED_CONTENT,
                "Candidate contains an unclosed fenced code block.",
            )

    def _protected_line_numbers(self, tokens) -> set[int]:
        protected = set()

        for token in tokens:
            if token.type == "inline" and token.map and any(
                child.type == "hardbreak" for child in token.children or []
            ):
                # Only internal newlines can carry a space-delimited break.
                # The last line still permits end-of-paragraph cleanup.
                start = token.map[0]
                for offset, line in enumerate(token.content.split("\n")[:-1]):
                    if line.endswith("  "):
                        protected.add(start + offset)

            if token.type not in {
                "fence",
                "code_block",
                "table_open",
                "html_block",
            }:
                continue

            if token.map:
                start, end = token.map
                protected.update(range(start, end))

        return protected

    @staticmethod
    def _heading_conversion_text(tokens, is_candidate: bool) -> dict[int, str]:
        """Identify eligible blocks using the original Markdown node ranges."""
        eligible = {}
        block_type = "heading_open" if is_candidate else "paragraph_open"
        for block, inline in zip(tokens, tokens[1:]):
            if block.type != block_type or block.level != 0 or not block.map:
                continue
            start, end = block.map
            if end != start + 1 or inline.type != "inline" or inline.map != block.map:
                continue

            # markdown-it can leave empty text tokens around strong emphasis.
            children = [
                child for child in inline.children or []
                if child.type != "text" or child.content
            ]
            kinds = [child.type for child in children]
            if is_candidate:
                if kinds == ["text"]:
                    eligible[start] = children[0].content
            elif kinds in (
                ["strong_open", "text", "strong_close"],
                ["em_open", "text", "em_close"],
            ):
                eligible[start] = children[1].content
        return eligible

    def _normalize_source_whitespace(
        self,
        body_raw: str,
        tokens,
    ) -> tuple[str, list[str], dict[int, int]]:
        protected = self._protected_line_numbers(tokens)
        normalized_lines = []
        comparison_lines = {}
        previous_blank = False
        removed_trailing_whitespace = False
        collapsed_blank_lines = False

        for index, line in enumerate(split_lines(body_raw)):
            if index in protected:
                comparison_lines[index] = len(normalized_lines)
                normalized_lines.append(line)
                previous_blank = False
                continue

            normalized_line = line.rstrip(" \t")

            if normalized_line != line:
                removed_trailing_whitespace = True

            if normalized_line == "":
                if previous_blank:
                    collapsed_blank_lines = True
                    continue

                previous_blank = True
            else:
                previous_blank = False

            comparison_lines[index] = len(normalized_lines)
            normalized_lines.append(normalized_line)

        normalized_body = "\n".join(normalized_lines)

        if body_raw.endswith("\n"):
            normalized_body += "\n"

        transformations = []

        if removed_trailing_whitespace:
            transformations.append("TRAILING_WHITESPACE_REMOVAL")

        if collapsed_blank_lines:
            transformations.append("BLANK_LINE_COLLAPSE")

        return normalized_body, transformations, comparison_lines

    def _validate_candidate_whitespace(self, body_raw: str, tokens) -> None:
        protected = self._protected_line_numbers(tokens)
        previous_blank = False

        for index, line in enumerate(split_lines(body_raw)):
            if index in protected:
                previous_blank = False
                continue

            if line != line.rstrip(" \t"):
                raise ValidatorError(
                    ErrorCode.ERR_UNAUTHORIZED_DELTA,
                    "Candidate contains trailing whitespace.",
                )

            if line == "":
                if previous_blank:
                    raise ValidatorError(
                        ErrorCode.ERR_UNAUTHORIZED_DELTA,
                        "Candidate contains repeated blank lines.",
                    )

                previous_blank = True
            else:
                previous_blank = False

    def _extract_protected_elements(
        self,
        body_raw: str,
        tokens,
    ) -> list[ProtectedElement]:
        body_lines = split_lines(body_raw)
        records = []
        sequence = 0

        def add(element_type, content, line, column=0):
            nonlocal sequence
            records.append(
                (
                    line,
                    column,
                    sequence,
                    ProtectedElement(
                        element_type=element_type,
                        content=content,
                        original_offset=line,
                    ),
                )
            )
            sequence += 1

        for token in tokens:
            if token.type == "fence":
                add(
                    "CODE_BLOCK",
                    token.content,
                    token.map[0] if token.map else 0,
                )

            if token.type == "html_block" and token.map:
                start, end = token.map
                add("HTML_BLOCK", "\n".join(body_lines[start:end]), start)

            if token.type == "code_block" and token.map:
                start, end = token.map
                add("INDENTED_CODE", "\n".join(body_lines[start:end]), start)

            if token.type == "table_open" and token.map:
                start, end = token.map
                add("TABLE", "\n".join(body_lines[start:end]), start)

            if token.type == "inline" and token.children:
                line = token.map[0] if token.map else 0
                # Compare the original inline break sequence before accepting
                # normalized line equality. Trimming can also expose a backslash.
                breaks = [
                    child.type for child in token.children
                    if child.type in ("hardbreak", "softbreak")
                ]
                if "hardbreak" in breaks:
                    add("INLINE_BREAKS", ",".join(breaks), line)

                search_offset = 0

                for child in token.children:
                    if child.type != "code_inline":
                        continue

                    column = token.content.find(child.content, search_offset)

                    if column < 0:
                        column = search_offset

                    add("INLINE_CODE", child.content, line, column)
                    search_offset = column + len(child.content)

        for line_number, line in enumerate(body_lines):
            for match in self.URL_PATTERN.finditer(line):
                content = match.group(0).rstrip(".,;:!?\"'")

                if content:
                    add("URL", content, line_number, match.start())

            for match in self.CITATION_PATTERN.finditer(line):
                add(
                    "CITATION_KEY",
                    match.group("key"),
                    line_number,
                    match.start(),
                )

        records.sort(key=lambda record: record[:3])
        return [record[3] for record in records]

    def parse(self, text: str, is_candidate: bool) -> DocumentParse:
        if is_candidate:
            parsed_text = self._prepare_candidate(text)
            self._validate_fenced_code_blocks(parsed_text)
        else:
            parsed_text = self._prepare_source(text)

        fm_match = re.match(
            r"^---\n(.*?)\n---\n(.*)",
            parsed_text,
            re.DOTALL,
        )

        if not fm_match:
            raise ValidatorError(
                ErrorCode.ERR_FM_SYNTAX,
                "Missing or malformed frontmatter delimiters.",
            )

        fm_raw, body_raw = fm_match.groups()

        try:
            fm_data = yaml.load(fm_raw, Loader=UniqueLoader)
            # Results repeat metadata as UTF-8, which has no form for lone surrogates.
            json.dumps(fm_data, ensure_ascii=False, default=str).encode("utf-8")
        except (
            yaml.YAMLError,
            # PyYAML lets these escape for values such as 2026-13-45 or deep nesting.
            ValueError,
            TypeError,
            LookupError,
            ArithmeticError,
            AttributeError,
            RecursionError,
        ) as exc:
            raise ValidatorError(
                ErrorCode.ERR_FM_SYNTAX,
                "YAML parsing failed.",
            ) from exc

        if not isinstance(fm_data, dict):
            raise ValidatorError(
                ErrorCode.ERR_FM_SYNTAX,
                "Frontmatter YAML is not a mapping.",
            )

        if is_candidate:
            if not self.required_keys.issubset(fm_data.keys()):
                raise ValidatorError(
                    ErrorCode.ERR_FM_SYNTAX,
                    "Candidate missing required MD-001 snake_case keys.",
                )

            if not body_raw.startswith("\n# "):
                raise ValidatorError(
                    ErrorCode.ERR_H1_VIOLATION,
                    "Candidate requires exactly one blank line before H1.",
                )

        tokens = self.md.parse(body_raw)

        if is_candidate:
            self._validate_candidate_whitespace(body_raw, tokens)

        protected_elements = self._extract_protected_elements(
            body_raw,
            tokens,
        )
        eligible = self._heading_conversion_text(tokens, is_candidate)
        outline = {
            token.map[0]: int(token.tag[1])
            for token in tokens
            if token.type == "heading_open" and token.level == 0 and token.map
        }
        comparison_body = body_raw
        whitespace_transformations = []

        if not is_candidate:
            (
                comparison_body,
                whitespace_transformations,
                comparison_lines,
            ) = self._normalize_source_whitespace(body_raw, tokens)
            eligible = {comparison_lines[i]: text for i, text in eligible.items()}
            outline = {comparison_lines[i]: level for i, level in outline.items()}

        headings = []

        for index, token in enumerate(tokens):
            if token.type == "heading_open":
                level = int(token.tag[1])
                content = (
                    tokens[index + 1].content
                    if index + 1 < len(tokens)
                    else ""
                )

                headings.append(
                    HeadingNode(
                        level=level,
                        content=content,
                        line_number=token.map[0] if token.map else 0,
                    )
                )

        if is_candidate:
            h1_count = sum(
                1 for heading in headings if heading.level == 1
            )

            if h1_count != 1:
                raise ValidatorError(
                    ErrorCode.ERR_H1_VIOLATION,
                    "Candidate must contain exactly one H1 heading.",
                )

            for index in range(1, len(headings)):
                previous = headings[index - 1]
                current = headings[index]

                if current.level > previous.level + 1:
                    raise ValidatorError(
                        ErrorCode.ERR_HEADING_NEST,
                        "Skipped heading level detected in candidate.",
                    )

        return DocumentParse(
            raw_text=parsed_text,
            frontmatter_raw=fm_raw,
            frontmatter_data=fm_data,
            body_raw=comparison_body,
            headings=headings,
            protected_elements=protected_elements,
            whitespace_transformations=whitespace_transformations,
            heading_conversion_text=eligible,
            outline=outline,
        )
