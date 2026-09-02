"""Budget-bounded regular-language search used by collection filters.

Python's stdlib ``re`` engine cannot be interrupted, so hostile expressions
cannot safely run on the UI writer.  This private matcher parses the regular
subset used by AVUI's C++ ``BudgetRegex`` and evaluates it with memoized
position sets plus an explicit per-subject step budget.  It intentionally has
no backreferences, lookaround, or executable extensions.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from avui.errors import ValidationError


DEFAULT_REGEX_BUDGET = 250_000
MAX_REGEX_REPEAT = 256
MAX_REGEX_NESTING = 128


class RegexCompileError(ValidationError):
    def __init__(self, message: str, position: int) -> None:
        super().__init__(message)
        self.message = message
        self.position = position


@dataclass(frozen=True, slots=True)
class RegexMatch:
    matched: bool = False
    budget_exceeded: bool = False
    start: int = 0
    end: int = 0


class _Kind(str, Enum):
    EMPTY = "empty"
    LITERAL = "literal"
    ANY = "any"
    CLASS = "class"
    CONCAT = "concat"
    ALT = "alt"
    REPEAT = "repeat"
    BOL = "bol"
    EOL = "eol"
    WORD_BOUNDARY = "word-boundary"


@dataclass(frozen=True, slots=True)
class _CharSet:
    ranges: tuple[tuple[int, int], ...]
    negated: bool = False

    def contains(self, value: str) -> bool:
        point = ord(value)
        found = any(low <= point <= high for low, high in self.ranges)
        return found != self.negated


@dataclass(frozen=True, slots=True)
class _Node:
    identifier: int
    kind: _Kind
    children: tuple["_Node", ...] = ()
    literal: str = ""
    character_set: _CharSet | None = None
    minimum: int = 0
    maximum: int | None = 0


_DIGIT_RANGES = ((ord("0"), ord("9")),)
_WORD_RANGES = (
    (ord("0"), ord("9")),
    (ord("A"), ord("Z")),
    (ord("_"), ord("_")),
    (ord("a"), ord("z")),
)
_SPACE_RANGES = (
    (ord(" "), ord(" ")),
    (ord("\t"), ord("\t")),
    (ord("\n"), ord("\n")),
    (ord("\r"), ord("\r")),
    (0x0B, 0x0C),
)


def _merge_ranges(
    ranges: list[tuple[int, int]],
) -> tuple[tuple[int, int], ...]:
    output: list[tuple[int, int]] = []
    for low, high in sorted(ranges):
        if output and low <= output[-1][1] + 1:
            output[-1] = (output[-1][0], max(output[-1][1], high))
        else:
            output.append((low, high))
    return tuple(output)


class _Parser:
    def __init__(self, pattern: str) -> None:
        self.pattern = pattern
        self.position = 0
        self._next_identifier = 1
        self._depth = 0
        self._group_names: set[str] = set()

    def _node(self, kind: _Kind, **values: object) -> _Node:
        identifier = self._next_identifier
        self._next_identifier += 1
        return _Node(identifier, kind, **values)  # type: ignore[arg-type]

    @property
    def _ended(self) -> bool:
        return self.position >= len(self.pattern)

    def _peek(self) -> str:
        return "" if self._ended else self.pattern[self.position]

    def _take(self) -> str:
        if self._ended:
            raise RegexCompileError("unexpected end of pattern", self.position)
        value = self.pattern[self.position]
        self.position += 1
        return value

    def _eat(self, value: str) -> bool:
        if self._peek() != value:
            return False
        self.position += 1
        return True

    def parse(self) -> _Node:
        output = self._parse_alternation()
        if not self._ended:
            if self._peek() == ")":
                raise RegexCompileError("unmatched closing parenthesis", self.position)
            raise RegexCompileError("unexpected pattern token", self.position)
        return output

    def _parse_alternation(self) -> _Node:
        choices = [self._parse_concatenation()]
        while self._eat("|"):
            choices.append(self._parse_concatenation())
        if len(choices) == 1:
            return choices[0]
        return self._node(_Kind.ALT, children=tuple(choices))

    def _parse_concatenation(self) -> _Node:
        parts: list[_Node] = []
        while not self._ended and self._peek() not in {"|", ")"}:
            parts.append(self._parse_repeat())
        if not parts:
            return self._node(_Kind.EMPTY)
        if len(parts) == 1:
            return parts[0]
        return self._node(_Kind.CONCAT, children=tuple(parts))

    def _parse_repeat(self) -> _Node:
        atom = self._parse_atom()
        token = self._peek()
        minimum: int
        maximum: int | None
        if token == "*":
            self._take()
            minimum, maximum = 0, None
        elif token == "+":
            self._take()
            minimum, maximum = 1, None
        elif token == "?":
            self._take()
            minimum, maximum = 0, 1
        elif token == "{":
            minimum, maximum = self._parse_counted_repeat()
        else:
            return atom
        self._eat("?")  # lazy spelling is accepted; boolean search is order-free.
        if self._peek() in {"*", "+", "?", "{"}:
            raise RegexCompileError("multiple quantifiers on one atom", self.position)
        return self._node(
            _Kind.REPEAT,
            children=(atom,),
            minimum=minimum,
            maximum=maximum,
        )

    def _parse_counted_repeat(self) -> tuple[int, int | None]:
        start = self.position
        self._take()  # {
        minimum = self._parse_repeat_number(start)
        if self._eat(","):
            maximum = (
                None if self._peek() == "}" else self._parse_repeat_number(start)
            )
        else:
            maximum = minimum
        if not self._eat("}"):
            raise RegexCompileError("malformed {m,n} repeat", start)
        if maximum is not None and maximum < minimum:
            raise RegexCompileError("inverted {m,n} repeat", start)
        return (minimum, maximum)

    def _parse_repeat_number(self, start: int) -> int:
        number_start = self.position
        while self._peek().isascii() and self._peek().isdigit():
            self.position += 1
        if self.position == number_start:
            raise RegexCompileError("malformed {m,n} repeat", start)
        value = int(self.pattern[number_start : self.position])
        if value > MAX_REGEX_REPEAT:
            raise RegexCompileError("repeat exceeds bounded maximum", start)
        return value

    def _parse_atom(self) -> _Node:
        start = self.position
        value = self._take()
        if value == "(":
            return self._parse_group(start)
        if value == "[":
            return self._parse_class(start)
        if value == ".":
            return self._node(_Kind.ANY)
        if value == "^":
            return self._node(_Kind.BOL)
        if value == "$":
            return self._node(_Kind.EOL)
        if value == "\\":
            return self._parse_escape(start, in_class=False)[0]
        if value in {"*", "+", "?"}:
            raise RegexCompileError("quantifier without an atom", start)
        return self._node(_Kind.LITERAL, literal=value)

    def _parse_group(self, start: int) -> _Node:
        self._depth += 1
        if self._depth > MAX_REGEX_NESTING:
            raise RegexCompileError("group nesting exceeds bounded maximum", start)
        if self._eat("?"):
            if not self._eat(":"):
                self._eat("P")
                if not self._eat("<"):
                    raise RegexCompileError(
                        "unsupported group flags", start
                    )
                name_start = self.position
                while not self._ended and self._peek() != ">":
                    self.position += 1
                name = self.pattern[name_start : self.position]
                if (
                    not self._eat(">")
                    or not name
                    or not name.isascii()
                    or name in self._group_names
                ):
                    raise RegexCompileError("malformed or duplicate group name", start)
                self._group_names.add(name)
        inner = self._parse_alternation()
        if not self._eat(")"):
            raise RegexCompileError("unterminated group", start)
        self._depth -= 1
        return inner

    def _parse_escape(
        self, start: int, *, in_class: bool
    ) -> tuple[_Node, list[tuple[int, int]]]:
        if self._ended:
            raise RegexCompileError("trailing backslash", start)
        escaped = self._take()
        positive = {
            "d": _DIGIT_RANGES,
            "w": _WORD_RANGES,
            "s": _SPACE_RANGES,
        }
        if escaped in positive:
            ranges = list(positive[escaped])
            return (
                self._node(
                    _Kind.CLASS,
                    character_set=_CharSet(_merge_ranges(ranges)),
                ),
                ranges,
            )
        if escaped in {"D", "W", "S"}:
            if in_class:
                raise RegexCompileError(
                    "negated class escapes are unsupported inside []", start
                )
            ranges = list(positive[escaped.lower()])
            return (
                self._node(
                    _Kind.CLASS,
                    character_set=_CharSet(_merge_ranges(ranges), True),
                ),
                ranges,
            )
        translated = {"n": "\n", "t": "\t", "r": "\r"}.get(
            escaped, escaped
        )
        if escaped == "b" and not in_class:
            return (self._node(_Kind.WORD_BOUNDARY), [])
        if escaped == "b" and in_class:
            translated = "\x08"
        point = ord(translated)
        ranges = [(point, point)]
        return (self._node(_Kind.LITERAL, literal=translated), ranges)

    def _parse_class_item(self, start: int) -> list[tuple[int, int]]:
        if self._peek() == "\\":
            self._take()
            return self._parse_escape(start, in_class=True)[1]
        value = self._take()
        point = ord(value)
        return [(point, point)]

    def _parse_class(self, start: int) -> _Node:
        negated = self._eat("^")
        ranges: list[tuple[int, int]] = []
        first = True
        while not self._ended:
            if self._peek() == "]" and not first:
                self._take()
                return self._node(
                    _Kind.CLASS,
                    character_set=_CharSet(_merge_ranges(ranges), negated),
                )
            first = False
            item_start = self.position
            low = self._parse_class_item(item_start)
            if self._peek() == "-" and self.position + 1 < len(self.pattern) and self.pattern[self.position + 1] != "]":
                self._take()
                high = self._parse_class_item(self.position)
                if (
                    len(low) != 1
                    or len(high) != 1
                    or low[0][0] != low[0][1]
                    or high[0][0] != high[0][1]
                ):
                    raise RegexCompileError(
                        "class escapes cannot be range endpoints", item_start
                    )
                if high[0][0] < low[0][0]:
                    raise RegexCompileError("inverted character-class range", start)
                ranges.append((low[0][0], high[0][0]))
            else:
                ranges.extend(low)
        raise RegexCompileError("unterminated character class", start)


class _BudgetExceeded(RuntimeError):
    """Internal control flow for an exhausted deterministic work budget."""


def _word(value: str) -> bool:
    return value.isascii() and (value.isalnum() or value == "_")


class BoundedRegex:
    """Compiled bounded matcher with unanchored search semantics."""

    def __init__(self, pattern: str) -> None:
        if not isinstance(pattern, str):
            raise TypeError("bounded regex pattern must be a string")
        self.pattern = pattern
        self._root = _Parser(pattern).parse()

    def search(self, subject: str, budget: int = DEFAULT_REGEX_BUDGET) -> RegexMatch:
        if not isinstance(subject, str):
            raise TypeError("bounded regex subject must be a string")
        if type(budget) is not int or budget < 0:
            raise ValueError("bounded regex budget must be non-negative")
        available = DEFAULT_REGEX_BUDGET if budget == 0 else budget
        steps = 0
        cache: dict[tuple[int, int], frozenset[int]] = {}

        def match(node: _Node, position: int) -> frozenset[int]:
            nonlocal steps
            steps += 1
            if steps > available:
                raise _BudgetExceeded
            key = (node.identifier, position)
            cached = cache.get(key)
            if cached is not None:
                return cached
            if node.kind is _Kind.EMPTY:
                output = frozenset({position})
            elif node.kind is _Kind.LITERAL:
                output = frozenset(
                    {position + 1}
                    if position < len(subject) and subject[position] == node.literal
                    else ()
                )
            elif node.kind is _Kind.ANY:
                output = frozenset(
                    {position + 1}
                    if position < len(subject) and subject[position] != "\n"
                    else ()
                )
            elif node.kind is _Kind.CLASS:
                character_set = node.character_set
                assert character_set is not None
                output = frozenset(
                    {position + 1}
                    if position < len(subject)
                    and character_set.contains(subject[position])
                    else ()
                )
            elif node.kind is _Kind.BOL:
                output = frozenset({position}) if position == 0 else frozenset()
            elif node.kind is _Kind.EOL:
                output = (
                    frozenset({position})
                    if position == len(subject)
                    else frozenset()
                )
            elif node.kind is _Kind.WORD_BOUNDARY:
                left = position > 0 and _word(subject[position - 1])
                right = position < len(subject) and _word(subject[position])
                output = frozenset({position}) if left != right else frozenset()
            elif node.kind is _Kind.ALT:
                positions: set[int] = set()
                for child in node.children:
                    positions.update(match(child, position))
                output = frozenset(positions)
            elif node.kind is _Kind.CONCAT:
                positions = {position}
                for child in node.children:
                    following: set[int] = set()
                    for current in positions:
                        following.update(match(child, current))
                    positions = following
                    if not positions:
                        break
                output = frozenset(positions)
            else:
                child = node.children[0]
                positions = {position}
                for _iteration in range(node.minimum):
                    following = set()
                    for current in positions:
                        following.update(match(child, current))
                    positions = following
                    if not positions:
                        break
                accepted = set(positions)
                if positions:
                    if node.maximum is None:
                        frontier = set(positions)
                        seen = set(positions)
                        while frontier:
                            following = set()
                            for current in frontier:
                                following.update(match(child, current))
                            frontier = following - seen
                            seen.update(frontier)
                        accepted = seen
                    else:
                        for _iteration in range(
                            node.minimum, node.maximum
                        ):
                            following = set()
                            for current in positions:
                                following.update(match(child, current))
                            positions = following
                            if not positions:
                                break
                            accepted.update(positions)
                output = frozenset(accepted)
            cache[key] = output
            return output

        try:
            for start in range(len(subject) + 1):
                ends = match(self._root, start)
                if ends:
                    return RegexMatch(True, False, start, max(ends))
        except _BudgetExceeded:
            return RegexMatch(False, True)
        return RegexMatch()
