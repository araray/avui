"""Bounded style-selector surface over the shared predicate core."""

from __future__ import annotations

from dataclasses import dataclass, replace
import unicodedata

from avui._messages import Argument, translate
from avui.errors import ArgumentError
from avui.tags import (
    MAX_QUERY_DEPTH,
    MAX_QUERY_LENGTH,
    CompileResult,
    Diagnostic,
    DiagnosticSeverity,
    Matcher,
    TaggableNode,
    TypeRegistry,
    compile_query,
)

_TRIM_WHITESPACE = " \t\r\n\v\f"
_SURFACE_HINT = translate("style.selector.hint.surface")


def _is_ident_char(character: str) -> bool:
    return (
        "a" <= character <= "z"
        or "A" <= character <= "Z"
        or "0" <= character <= "9"
        or character in "-_"
    )


@dataclass(frozen=True, slots=True)
class StyleSelector:
    compounds: tuple[Matcher, ...]
    normalized_text: str

    def matches(self, node: TaggableNode) -> bool:
        if not self.compounds or not self.compounds[-1].matches(node):
            return False
        anchor = node
        for compound in reversed(self.compounds[:-1]):
            parent = anchor.parent
            while parent is not None and not compound.matches(parent):
                parent = parent.parent
            if parent is None:
                return False
            anchor = parent
        return True


@dataclass(frozen=True, slots=True)
class SelectorResult:
    selector: StyleSelector | None
    diagnostics: tuple[Diagnostic, ...]
    normalized_text: str

    @property
    def ok(self) -> bool:
        return self.selector is not None


def _parse_compound(
    text: str,
    begin: int,
    end: int,
) -> tuple[str | None, Diagnostic | None]:
    pieces: list[str] = []
    position = begin
    first = text[position]
    if "A" <= first <= "Z":
        start = position
        while position < end and _is_ident_char(text[position]):
            position += 1
        pieces.append(text[start:position])
    elif first not in ".#:":
        return None, Diagnostic(
            DiagnosticSeverity.ERROR,
            "style.selector.surface",
            text,
            position,
            translate("style.selector.bad_start", first=Argument.text(repr(first))),
            _SURFACE_HINT,
        )

    labels = {
        "#": translate("style.selector.label.id"),
        ".": translate("style.selector.label.class"),
        ":": translate("style.selector.label.pseudo_state"),
    }
    while position < end:
        delimiter = text[position]
        label = labels.get(delimiter)
        if label is None:
            return None, Diagnostic(
                DiagnosticSeverity.ERROR,
                "style.selector.surface",
                text,
                position,
                translate(
                    "style.selector.character_outside_surface",
                    delimiter=Argument.text(repr(delimiter)),
                ),
                _SURFACE_HINT,
            )
        position += 1
        start = position
        while position < end and _is_ident_char(text[position]):
            position += 1
        if position == start:
            return None, Diagnostic(
                DiagnosticSeverity.ERROR,
                "style.selector.parse",
                text,
                start,
                translate(
                    "style.selector.expected_after",
                    label=Argument.text(label),
                    delimiter=Argument.text(repr(delimiter)),
                ),
                _SURFACE_HINT,
            )
        piece = text[start:position]
        if delimiter in "#:":
            piece = delimiter + piece
        pieces.append(piece)
    if not pieces:
        return None, Diagnostic(
            DiagnosticSeverity.ERROR,
            "style.selector.parse",
            text,
            begin,
            translate("style.selector.empty_compound"),
            _SURFACE_HINT,
        )
    return ",".join(pieces), None


def compile_selector(
    text: str,
    types: TypeRegistry | None = None,
) -> SelectorResult:
    if not isinstance(text, str):
        raise ArgumentError(
            "style selector text must be a string",
            parameter="text",
            source="avui.style.compile_selector",
        )
    if types is not None and not isinstance(types, TypeRegistry):
        raise ArgumentError(
            "types must be a TypeRegistry or None",
            parameter="types",
            source="avui.style.compile_selector",
        )
    normalized_input = unicodedata.normalize("NFC", text.strip(_TRIM_WHITESPACE))
    diagnostics: list[Diagnostic] = []

    def surface_error(
        code: str, position: int, message: str, hint: str = _SURFACE_HINT
    ) -> None:
        diagnostics.append(
            Diagnostic(
                DiagnosticSeverity.ERROR,
                code,
                text,
                position,
                message,
                hint,
            )
        )

    if not normalized_input:
        surface_error("style.selector.parse", 0, translate("style.selector.empty"))
        return SelectorResult(None, tuple(diagnostics), "")
    newlines = [
        position
        for character in "\r\n"
        if (position := normalized_input.find(character)) >= 0
    ]
    if newlines:
        surface_error(
            "style.selector.crlf",
            min(newlines),
            translate("style.selector.crlf"),
        )
        return SelectorResult(None, tuple(diagnostics), normalized_input)
    if len(normalized_input) > MAX_QUERY_LENGTH:
        surface_error(
            "style.selector.length",
            MAX_QUERY_LENGTH,
            translate(
                "style.selector.too_long", limit=Argument.number(MAX_QUERY_LENGTH)
            ),
        )
        return SelectorResult(None, tuple(diagnostics), normalized_input)

    spans: list[tuple[int, int]] = []
    position = 0
    while position < len(normalized_input):
        while position < len(normalized_input) and normalized_input[position] in " \t":
            position += 1
        if position >= len(normalized_input):
            break
        start = position
        while (
            position < len(normalized_input) and normalized_input[position] not in " \t"
        ):
            position += 1
        spans.append((start, position))
    if len(spans) > MAX_QUERY_DEPTH:
        surface_error(
            "style.selector.depth",
            spans[MAX_QUERY_DEPTH][0],
            translate(
                "style.selector.too_deep", limit=Argument.number(MAX_QUERY_DEPTH)
            ),
            translate(
                "style.selector.hint.flatten", limit=Argument.number(MAX_QUERY_DEPTH)
            ),
        )

    compounds: list[Matcher] = []
    normalized_compounds: list[str] = []
    failed = bool(diagnostics)
    for begin, end in spans:
        core_text, parse_diagnostic = _parse_compound(normalized_input, begin, end)
        if parse_diagnostic is not None:
            diagnostics.append(replace(parse_diagnostic, text=text))
            failed = True
            continue
        assert core_text is not None
        result: CompileResult = compile_query(core_text, types)
        for diagnostic in result.diagnostics:
            rebased = replace(
                diagnostic,
                text=text,
                position=(
                    None if diagnostic.position is None else diagnostic.position + begin
                ),
            )
            diagnostics.append(rebased)
            if rebased.severity is DiagnosticSeverity.ERROR:
                failed = True
        if result.matcher is not None:
            compounds.append(result.matcher)
            normalized_compounds.append(result.normalized_text)

    normalized = " ".join(normalized_compounds)
    selector = (
        None if failed or not compounds else StyleSelector(tuple(compounds), normalized)
    )
    return SelectorResult(selector, tuple(diagnostics), normalized)
