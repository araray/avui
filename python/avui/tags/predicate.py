"""Shared bounded predicate compiler for tags, style, and events."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import Protocol, runtime_checkable
import unicodedata

from avui.errors import ArgumentError
from avui.runtime.event import Event

from .model import MAX_SEGMENT_LENGTH, Provenance, Tag, TagAssignment, TagError

MAX_QUERY_LENGTH = 512
MAX_QUERY_ATOMS = 64
MAX_OR_ALTERNATIVES = 16
MAX_QUERY_DEPTH = 8
PSEUDO_STATES = frozenset(
    {
        "focus",
        "focus-within",
        "disabled",
        "selected",
        "checked",
        "hover",
        "pressed",
        "loading",
        "unavailable",
        "error",
        "invalid",
    }
)
_TRIM_WHITESPACE = " \t\r\n\v\f"


@runtime_checkable
class TaggableNode(Protocol):
    """Structural widget-tree view consumed by predicates and indexes."""

    @property
    def identifier(self) -> str: ...

    @property
    def type_name(self) -> str: ...

    @property
    def tag_assignments(self) -> Sequence[TagAssignment]: ...

    def pseudo_state(self, name: str) -> bool: ...

    @property
    def parent(self) -> TaggableNode | None: ...

    @property
    def children(self) -> Sequence[TaggableNode]: ...


class TypeRegistry:
    def __init__(self) -> None:
        self._by_lower: dict[str, str] = {}

    def register_type(self, name: str) -> bool:
        if not isinstance(name, str):
            raise ArgumentError(
            "registered type name must be a string",
            parameter="name",
            source="avui.tags.predicate.TypeRegistry.register_type",
        )
        if (
            not name
            or not "A" <= name[0] <= "Z"
            or any(not _is_type_name_char(character) for character in name)
        ):
            return False
        self._by_lower[name.lower()] = name
        return True

    def lookup(self, name: str) -> str | None:
        if not isinstance(name, str):
            raise ArgumentError(
            "type lookup name must be a string",
            parameter="name",
            source="avui.tags.predicate.TypeRegistry.lookup",
        )
        return self._by_lower.get(name.lower())

    def __len__(self) -> int:
        return len(self._by_lower)


class AtomKind(str, Enum):
    TAG = "tag"
    PREFIX = "prefix"
    ID = "id"
    TYPE = "type"
    ANY = "any"
    STATE = "state"
    FROM = "from"


@dataclass(frozen=True, slots=True)
class Atom:
    kind: AtomKind = AtomKind.ANY
    value: str = ""
    authority: Provenance = Provenance.CODE
    type_known: bool = False


class ExprKind(str, Enum):
    ATOM = "atom"
    NOT = "not"
    AND = "and"
    OR = "or"


@dataclass(frozen=True, slots=True)
class Expr:
    kind: ExprKind = ExprKind.ATOM
    atom: Atom = field(default_factory=Atom)
    children: tuple[Expr, ...] = ()
    position: int = 0

    def __post_init__(self) -> None:
        if self.kind is ExprKind.ATOM and self.children:
            raise ArgumentError(
            "atom expression must not have children",
            parameter="children",
            source="avui.tags.predicate.Expr",
        )
        if self.kind is ExprKind.NOT and len(self.children) != 1:
            raise ArgumentError(
            "NOT expression requires exactly one child",
            parameter="children",
            source="avui.tags.predicate.Expr",
        )
        if self.kind in {ExprKind.AND, ExprKind.OR} and len(self.children) < 2:
            raise ArgumentError(
            "AND/OR expression requires at least two children",
            parameter="children",
            source="avui.tags.predicate.Expr",
        )


def describe(value: Atom | Expr) -> str:
    if isinstance(value, Atom):
        if value.kind is AtomKind.ANY:
            return "any:*"
        if value.kind is AtomKind.FROM:
            return f"from:{value.authority.value}"
        return f"{value.kind.value}:{value.value}"
    if not isinstance(value, Expr):
        raise ArgumentError(
            "describe requires an Atom or Expr",
            parameter="value",
            source="avui.tags.predicate.describe",
        )
    if value.kind is ExprKind.ATOM:
        return describe(value.atom)
    if value.kind is ExprKind.NOT:
        return f"not({describe(value.children[0])})"
    return (
        f"{value.kind.value}({','.join(describe(child) for child in value.children)})"
    )


class DiagnosticSeverity(str, Enum):
    ERROR = "error"
    WARNING = "warning"


@dataclass(frozen=True, slots=True)
class Diagnostic:
    severity: DiagnosticSeverity
    code: str
    text: str
    position: int | None
    message: str
    hint: str


def _eval_atom(atom: Atom, node: TaggableNode) -> bool:
    if atom.kind is AtomKind.TAG:
        return any(item.tag.text == atom.value for item in node.tag_assignments)
    if atom.kind is AtomKind.PREFIX:
        return any(item.tag.in_namespace(atom.value) for item in node.tag_assignments)
    if atom.kind is AtomKind.ID:
        return node.identifier == atom.value
    if atom.kind is AtomKind.TYPE:
        return atom.type_known and node.type_name == atom.value
    if atom.kind is AtomKind.ANY:
        return True
    if atom.kind is AtomKind.STATE:
        return node.pseudo_state(atom.value)
    return any(item.provenance is atom.authority for item in node.tag_assignments)


def _evaluate(expr: Expr, node: TaggableNode) -> bool:
    if expr.kind is ExprKind.ATOM:
        return _eval_atom(expr.atom, node)
    if expr.kind is ExprKind.NOT:
        return not _evaluate(expr.children[0], node)
    if expr.kind is ExprKind.AND:
        return all(_evaluate(child, node) for child in expr.children)
    return any(_evaluate(child, node) for child in expr.children)


def _collect_reasons(expr: Expr, node: TaggableNode, output: list[str]) -> None:
    if expr.kind is ExprKind.ATOM:
        if _eval_atom(expr.atom, node):
            output.append(describe(expr.atom))
        return
    if expr.kind is ExprKind.NOT:
        return
    if expr.kind is ExprKind.AND:
        for child in expr.children:
            _collect_reasons(child, node, output)
        return
    for child in expr.children:
        if _evaluate(child, node):
            _collect_reasons(child, node, output)


@dataclass(frozen=True, slots=True)
class Matcher:
    root: Expr
    normalized_text: str
    atom_count: int

    def matches(self, node: TaggableNode) -> bool:
        return _evaluate(self.root, node)

    def match_reasons(self, node: TaggableNode) -> tuple[str, ...]:
        if not self.matches(node):
            return ()
        found: list[str] = []
        _collect_reasons(self.root, node, found)
        unique = tuple(dict.fromkeys(found))
        return unique or (describe(self.root),)

    @property
    def observes_runtime_state(self) -> bool:
        def observes(expr: Expr) -> bool:
            if expr.kind is ExprKind.ATOM:
                return expr.atom.kind is AtomKind.STATE
            return any(observes(child) for child in expr.children)

        return observes(self.root)


@dataclass(frozen=True, slots=True)
class CompileResult:
    matcher: Matcher | None
    diagnostics: tuple[Diagnostic, ...]
    normalized_text: str

    @property
    def ok(self) -> bool:
        return self.matcher is not None


def _is_ident_char(character: str) -> bool:
    return (
        "a" <= character <= "z"
        or "A" <= character <= "Z"
        or "0" <= character <= "9"
        or character in "-_"
    )


def _is_atom_char(character: str) -> bool:
    return _is_ident_char(character) or character in ".:*"


def _is_type_name_char(character: str) -> bool:
    return (
        "a" <= character <= "z"
        or "A" <= character <= "Z"
        or "0" <= character <= "9"
        or character == "-"
    )


class _QueryCompiler:
    def __init__(self, original: str, text: str, types: TypeRegistry | None) -> None:
        self.original = original
        self.text = text
        self.types = types
        self.diagnostics: list[Diagnostic] = []
        self.position = 0
        self.depth = 0
        self.atoms = 0
        self.failed = False
        self._atoms_error = False

    def error(self, code: str, position: int, message: str, hint: str) -> None:
        self.failed = True
        self.diagnostics.append(
            Diagnostic(
                DiagnosticSeverity.ERROR,
                code,
                self.original,
                position,
                message,
                hint,
            )
        )

    def warn(
        self,
        code: str,
        position: int | None,
        message: str,
        hint: str,
    ) -> None:
        self.diagnostics.append(
            Diagnostic(
                DiagnosticSeverity.WARNING,
                code,
                self.original,
                position,
                message,
                hint,
            )
        )

    @property
    def at_end(self) -> bool:
        return self.position >= len(self.text)

    @property
    def peek(self) -> str:
        return "" if self.at_end else self.text[self.position]

    def skip_ws(self) -> None:
        while not self.at_end and self.text[self.position] in " \t":
            self.position += 1

    def atom_expr(self, atom: Atom, start: int) -> Expr:
        self.atoms += 1
        if self.atoms > MAX_QUERY_ATOMS and not self._atoms_error:
            self._atoms_error = True
            self.error(
                "tag.query.atoms",
                start,
                "query has more than 64 atoms",
                "simplify the query or split it into several queries",
            )
        return Expr(ExprKind.ATOM, atom, position=start)

    def parse_query(self) -> Expr:
        return self.parse_or()

    def parse_or(self) -> Expr:
        alternatives = [self.parse_and()]
        start = alternatives[0].position
        self.skip_ws()
        fanout_reported = False
        while self.peek == "|":
            bar = self.position
            self.position += 1
            if len(alternatives) >= MAX_OR_ALTERNATIVES and not fanout_reported:
                fanout_reported = True
                self.error(
                    "tag.query.or_fanout",
                    bar,
                    "more than 16 OR alternatives at one level",
                    "group alternatives or split the query",
                )
            self.skip_ws()
            alternatives.append(self.parse_and())
            self.skip_ws()
        if len(alternatives) == 1:
            return alternatives[0]
        return Expr(ExprKind.OR, children=tuple(alternatives), position=start)

    def parse_and(self) -> Expr:
        terms = [self.parse_unary()]
        start = terms[0].position
        self.skip_ws()
        while self.peek == ",":
            self.position += 1
            self.skip_ws()
            terms.append(self.parse_unary())
            self.skip_ws()
        if len(terms) == 1:
            return terms[0]
        return Expr(ExprKind.AND, children=tuple(terms), position=start)

    def parse_unary(self) -> Expr:
        self.skip_ws()
        if self.peek == "!":
            start = self.position
            self.position += 1
            return Expr(
                ExprKind.NOT,
                children=(self.parse_unary(),),
                position=start,
            )
        return self.parse_primary()

    def parse_primary(self) -> Expr:
        if self.peek != "(":
            return self.parse_atom()
        opening = self.position
        self.position += 1
        if self.depth >= MAX_QUERY_DEPTH:
            self.error(
                "tag.query.depth",
                opening,
                "parenthesis nesting is deeper than 8",
                "flatten the expression",
            )
        self.depth += 1
        self.skip_ws()
        expression = self.parse_query()
        self.skip_ws()
        if self.peek != ")":
            self.error(
                "tag.query.parse",
                self.position,
                "expected ')' to close the group",
                "every '(' must be closed",
            )
        else:
            self.position += 1
        self.depth -= 1
        return expression

    def scan_ident(self) -> str:
        start = self.position
        while not self.at_end and _is_ident_char(self.text[self.position]):
            self.position += 1
        return self.text[start : self.position]

    def parse_atom(self) -> Expr:
        start = self.position
        character = self.peek
        if character == "#":
            self.position += 1
            identifier = self.scan_ident()
            if not identifier:
                self.error(
                    "tag.query.parse",
                    start,
                    "expected a widget ID after '#'",
                    "write #id, for example #refresh",
                )
            return self.atom_expr(Atom(AtomKind.ID, identifier), start)
        if character == ":":
            self.position += 1
            state = self.scan_ident().lower()
            if not state:
                self.error(
                    "tag.query.parse",
                    start,
                    "expected a pseudo-state name after ':'",
                    "write :state, for example :disabled",
                )
            elif state not in PSEUDO_STATES:
                self.error(
                    "tag.query.unknown_state",
                    start,
                    f"unknown pseudo-state ':{state}'",
                    "use a pseudo-state from the closed set",
                )
            return self.atom_expr(Atom(AtomKind.STATE, state), start)
        if character == "*":
            self.position += 1
            if not self.at_end and _is_atom_char(self.peek):
                self.error(
                    "tag.query.parse",
                    start,
                    "'*' is valid only as a lone atom",
                    "write namespace prefixes as ns:*",
                )
            return self.atom_expr(Atom(), start)
        if self.text.startswith("from(", self.position):
            self.position += 5
            self.skip_ws()
            authority_position = self.position
            authority_text = self.scan_ident()
            self.skip_ws()
            if self.peek != ")":
                self.error(
                    "tag.query.parse",
                    self.position,
                    "expected ')' after from(...)",
                    "use config, code, theme, or plugin",
                )
            else:
                self.position += 1
            try:
                authority = Provenance(authority_text)
            except ValueError:
                authority = Provenance.CODE
                self.error(
                    "tag.query.bad_authority",
                    authority_position,
                    f"unknown provenance authority {authority_text!r}",
                    "the closed set is config, code, theme, plugin",
                )
            return self.atom_expr(
                Atom(AtomKind.FROM, authority=authority),
                start,
            )
        if (
            self.text.startswith("type:", self.position)
            and self.position + 5 < len(self.text)
            and "A" <= self.text[self.position + 5] <= "Z"
        ):
            self.position += 5
            name_start = self.position
            while not self.at_end and _is_type_name_char(self.peek):
                self.position += 1
            name = self.text[name_start : self.position]
            if self.peek in {".", ":"}:
                self.error(
                    "tag.query.parse",
                    self.position,
                    "explicit type selector admits no suffixes",
                    "use compact Type.tag or Type:state syntax",
                )
            return self.atom_expr(self.make_type_atom(name, start), start)

        run_start = self.position
        while not self.at_end and _is_atom_char(self.peek):
            self.position += 1
        run = self.text[run_start : self.position]
        if not run:
            shown = character or "end of query"
            self.error(
                "tag.query.parse",
                start,
                f"unexpected {shown!r}",
                "combine valid atoms with ! , | and parentheses",
            )
            return self.atom_expr(Atom(), start)
        if "A" <= run[0] <= "Z":
            return self.parse_compact_type(run, start)
        return self.parse_tag_or_prefix(run, start)

    def make_type_atom(self, name: str, start: int) -> Atom:
        registered = self.types.lookup(name) if self.types is not None else None
        if registered is not None:
            return Atom(AtomKind.TYPE, registered, type_known=True)
        self.warn(
            "tag.query.unknown_type",
            start,
            f"unknown widget type {name!r}",
            "the atom matches nothing until the type is registered and recompiled",
        )
        return Atom(AtomKind.TYPE, name)

    def parse_compact_type(self, run: str, start: int) -> Expr:
        index = 0
        while index < len(run) and _is_type_name_char(run[index]):
            index += 1
        terms = [self.atom_expr(self.make_type_atom(run[:index], start), start)]
        while index < len(run):
            delimiter = run[index]
            index += 1
            suffix_start = index
            while index < len(run) and _is_ident_char(run[index]):
                index += 1
            suffix = run[suffix_start:index]
            if not suffix:
                self.error(
                    "tag.query.parse",
                    start + suffix_start,
                    "compact selector has an empty suffix",
                    "use Type.tag or Type:state",
                )
                break
            if delimiter == ".":
                try:
                    tag = Tag.parse(suffix)
                except TagError as error:
                    self.error(
                        "tag.query.parse",
                        start + suffix_start,
                        str(error),
                        "compact tag suffixes are single dot-free segments",
                    )
                    break
                terms.append(
                    self.atom_expr(
                        Atom(AtomKind.TAG, tag.text),
                        start + suffix_start,
                    )
                )
            elif delimiter == ":":
                state = suffix.lower()
                if state not in PSEUDO_STATES:
                    self.error(
                        "tag.query.unknown_state",
                        start + suffix_start,
                        f"unknown pseudo-state ':{state}'",
                        "use a pseudo-state from the closed set",
                    )
                terms.append(
                    self.atom_expr(
                        Atom(AtomKind.STATE, state),
                        start + suffix_start,
                    )
                )
            else:
                self.error(
                    "tag.query.parse",
                    start + index - 1,
                    f"unexpected character {delimiter!r} in compact selector",
                    "compact suffixes are .tag or :state",
                )
                break
        if len(terms) == 1:
            return terms[0]
        return Expr(ExprKind.AND, children=tuple(terms), position=start)

    def parse_tag_or_prefix(self, run: str, start: int) -> Expr:
        if run.endswith(":*"):
            namespace = run[:-2].lower()
            if (
                not namespace
                or len(namespace) > MAX_SEGMENT_LENGTH
                or ":" in namespace
                or any(
                    not (_is_ident_char(character) or character == ".")
                    for character in namespace
                )
            ):
                self.error(
                    "tag.query.parse",
                    start,
                    f"invalid namespace prefix {run!r}",
                    "prefix queries look like agent:*",
                )
                return self.atom_expr(Atom(), start)
            return self.atom_expr(Atom(AtomKind.PREFIX, namespace), start)
        try:
            tag = Tag.parse(run)
        except TagError as error:
            self.error(
                "tag.query.parse",
                start,
                str(error),
                "use a valid tag, namespace prefix, or typed atom",
            )
            return self.atom_expr(Atom(), start)
        return self.atom_expr(Atom(AtomKind.TAG, tag.text), start)


def _provably_empty(expr: Expr) -> bool:
    if expr.kind is ExprKind.ATOM:
        return expr.atom.kind is AtomKind.TYPE and not expr.atom.type_known
    if expr.kind is ExprKind.NOT:
        child = expr.children[0]
        return child.kind is ExprKind.ATOM and child.atom.kind is AtomKind.ANY
    if expr.kind is ExprKind.OR:
        return all(_provably_empty(child) for child in expr.children)
    for child in expr.children:
        if _provably_empty(child):
            return True
    atoms = {child.atom for child in expr.children if child.kind is ExprKind.ATOM}
    return any(
        child.kind is ExprKind.NOT
        and child.children[0].kind is ExprKind.ATOM
        and child.children[0].atom in atoms
        for child in expr.children
    )


def compile_query(text: str, types: TypeRegistry | None = None) -> CompileResult:
    if not isinstance(text, str):
        raise ArgumentError(
            "query text must be a string",
            parameter="text",
            source="avui.tags.predicate.compile_query",
        )
    if types is not None and not isinstance(types, TypeRegistry):
        raise ArgumentError(
            "types must be a TypeRegistry or None",
            parameter="types",
            source="avui.tags.predicate.compile_query",
        )
    normalized = unicodedata.normalize("NFC", text.strip(_TRIM_WHITESPACE))
    compiler = _QueryCompiler(text, normalized, types)
    if not normalized:
        compiler.error(
            "tag.query.parse",
            0,
            "query is empty",
            "write a tag, #id, :state, type, or * query",
        )
        return CompileResult(None, tuple(compiler.diagnostics), "")
    newline_positions = [
        position
        for character in "\r\n"
        if (position := normalized.find(character)) >= 0
    ]
    if newline_positions:
        compiler.error(
            "tag.query.crlf",
            min(newline_positions),
            "query contains a line break",
            "use ',' or '|' to combine terms on one line",
        )
        return CompileResult(None, tuple(compiler.diagnostics), normalized)
    if len(normalized) > MAX_QUERY_LENGTH:
        compiler.error(
            "tag.query.length",
            MAX_QUERY_LENGTH,
            f"normalized query is {len(normalized)} characters; the bound is 512",
            "simplify or split the query",
        )
        return CompileResult(None, tuple(compiler.diagnostics), normalized)

    root = compiler.parse_query()
    compiler.skip_ws()
    if not compiler.at_end:
        compiler.error(
            "tag.query.parse",
            compiler.position,
            f"unexpected character {compiler.peek!r}",
            "combine atoms with ',' or '|'; '@' belongs to combined selectors",
        )
    if compiler.failed:
        return CompileResult(None, tuple(compiler.diagnostics), normalized)
    if _provably_empty(root):
        compiler.warn(
            "tag.query.empty_match",
            None,
            "query matches no widget by construction",
            "check contradictory terms such as !* or a,!a",
        )
    matcher = Matcher(root, normalized, compiler.atoms)
    return CompileResult(matcher, tuple(compiler.diagnostics), normalized)


class EventPatternKind(str, Enum):
    ANY = "any"
    EXACT = "exact"
    PREFIX_GLOB = "prefix_glob"


@dataclass(frozen=True, slots=True)
class EventPattern:
    kind: EventPatternKind = EventPatternKind.ANY
    value: str = ""

    def matches(self, event_type: str) -> bool:
        if self.kind is EventPatternKind.ANY:
            return True
        if self.kind is EventPatternKind.EXACT:
            return event_type == self.value
        return event_type.startswith(f"{self.value}.")


@dataclass(frozen=True, slots=True)
class CombinedSelector:
    event: EventPattern
    query: Matcher | None
    normalized_text: str

    def matches(self, event: Event, origin: TaggableNode | None) -> bool:
        if not isinstance(event, Event):
            raise ArgumentError(
            "combined selector requires an Event",
            parameter="event",
            source="avui.tags.predicate.CombinedSelector.matches",
        )
        if not self.event.matches(event.type):
            return False
        return self.query is None or (origin is not None and self.query.matches(origin))

    @property
    def widget_targeting_valid(self) -> bool:
        return self.event.kind is EventPatternKind.ANY


@dataclass(frozen=True, slots=True)
class CombinedResult:
    selector: CombinedSelector | None
    diagnostics: tuple[Diagnostic, ...]

    @property
    def ok(self) -> bool:
        return self.selector is not None


def _valid_dotted_name(text: str) -> bool:
    return bool(text) and all(
        segment and all(_is_ident_char(character) for character in segment)
        for segment in text.split(".")
    )


def _parse_event_pattern(
    pattern: str,
    original: str,
    diagnostics: list[Diagnostic],
) -> EventPattern | None:
    if pattern == "*":
        return EventPattern()
    glob = pattern.endswith(".*")
    value = pattern[:-2] if glob else pattern
    if not _valid_dotted_name(value):
        diagnostics.append(
            Diagnostic(
                DiagnosticSeverity.ERROR,
                "tag.query.event_pattern",
                original,
                0,
                f"invalid event pattern {pattern!r}",
                "use a dotted name, '*', or a trailing glob such as table.*",
            )
        )
        return None
    return EventPattern(
        EventPatternKind.PREFIX_GLOB if glob else EventPatternKind.EXACT,
        value,
    )


def compile_combined(
    text: str,
    types: TypeRegistry | None = None,
) -> CombinedResult:
    if not isinstance(text, str):
        raise ArgumentError(
            "combined selector text must be a string",
            parameter="text",
            source="avui.tags.predicate.compile_combined",
        )
    trimmed = unicodedata.normalize("NFC", text.strip(" \t"))
    diagnostics: list[Diagnostic] = []
    if not trimmed:
        diagnostics.append(
            Diagnostic(
                DiagnosticSeverity.ERROR,
                "tag.query.parse",
                text,
                0,
                "combined selector is empty",
                "write event-pattern or event-pattern@query",
            )
        )
        return CombinedResult(None, tuple(diagnostics))
    if len(trimmed) > MAX_QUERY_LENGTH:
        diagnostics.append(
            Diagnostic(
                DiagnosticSeverity.ERROR,
                "tag.query.length",
                text,
                MAX_QUERY_LENGTH,
                "combined selector exceeds the 512-character bound",
                "simplify the selector",
            )
        )
        return CombinedResult(None, tuple(diagnostics))
    pattern_text, separator, query_text = trimmed.partition("@")
    event = _parse_event_pattern(pattern_text, text, diagnostics)
    if event is None:
        return CombinedResult(None, tuple(diagnostics))
    query: Matcher | None = None
    if separator:
        result = compile_query(query_text, types)
        diagnostics.extend(result.diagnostics)
        if not result.ok:
            return CombinedResult(None, tuple(diagnostics))
        query = result.matcher
    return CombinedResult(
        CombinedSelector(event, query, trimmed),
        tuple(diagnostics),
    )


def compile_widget_targeting(
    text: str,
    types: TypeRegistry | None = None,
) -> CompileResult:
    if not isinstance(text, str):
        raise ArgumentError(
            "widget selector text must be a string",
            parameter="text",
            source="avui.tags.predicate.compile_widget_targeting",
        )
    if "@" not in text:
        return compile_query(text, types)
    event_text, query_text = text.split("@", 1)
    if event_text.strip(" \t") != "*":
        return CompileResult(
            None,
            (
                Diagnostic(
                    DiagnosticSeverity.ERROR,
                    "tag.query.widget_targeting",
                    text,
                    text.find("@"),
                    "event patterns cannot narrow widget membership",
                    "use '*' or omit the event-pattern part",
                ),
            ),
            text,
        )
    return compile_query(query_text, types)
