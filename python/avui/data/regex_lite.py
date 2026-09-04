"""Deterministic budget-bounded regular expressions for the data plane.

The standard :mod:`re` engine cannot be interrupted once matching starts.
Provider output is untrusted, so AVUI uses a deliberately small regex surface
compiled to an explicit-stack VM whose work is capped for every record
(AVUI-DAT-021/022).  This is the Python realization of the C++ ``BudgetRegex``
engine, not a timeout wrapper around a potentially runaway host regex engine.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum, auto

from avui.errors import ArgumentError, ValidationError


DEFAULT_REGEX_BUDGET = 250_000
MAX_REGEX_REPEAT = 256
MAX_REGEX_PATTERN_CODEPOINTS = 4_096
_INFINITY = 2**32 - 1


class RegexCompileError(ValidationError):
    """A malformed or unsupported bounded-regex declaration."""

    def __init__(self, message: str, position: int) -> None:
        super().__init__(f"{message} at code-point offset {position}")
        self.message = message
        self.position = position


@dataclass(frozen=True, slots=True)
class RegexMatch:
    matched: bool = False
    budget_exceeded: bool = False
    start: int = 0
    end: int = 0
    matched_text: str = ""
    named: dict[str, str] = field(default_factory=dict)
    groups: tuple[tuple[int, int] | None, ...] = ()


class _NodeKind(Enum):
    EMPTY = auto()
    LITERAL = auto()
    ANY = auto()
    CLASS = auto()
    CONCAT = auto()
    ALT = auto()
    REP = auto()
    GROUP = auto()
    BOL = auto()
    EOL = auto()
    WORD_BOUNDARY = auto()


@dataclass(slots=True)
class _Node:
    kind: _NodeKind
    children: list[_Node] = field(default_factory=list)
    character: str = ""
    class_index: int = 0
    minimum: int = 0
    maximum: int = 0
    lazy: bool = False
    group: int = 0


@dataclass(frozen=True, slots=True)
class _ClassSet:
    ranges: tuple[tuple[int, int], ...]
    negated: bool = False

    def contains(self, character: str) -> bool:
        value = ord(character)
        low = 0
        high = len(self.ranges)
        found = False
        while low < high:
            middle = (low + high) // 2
            start, end = self.ranges[middle]
            if value < start:
                high = middle
            elif value > end:
                low = middle + 1
            else:
                found = True
                break
        return found != self.negated


def _clone(node: _Node) -> _Node:
    return _Node(
        node.kind,
        [_clone(child) for child in node.children],
        node.character,
        node.class_index,
        node.minimum,
        node.maximum,
        node.lazy,
        node.group,
    )


def _concat(left: _Node, right: _Node) -> _Node:
    return _Node(_NodeKind.CONCAT, [left, right])


def _repeat(minimum: int, maximum: int, lazy: bool, child: _Node) -> _Node:
    return _Node(
        _NodeKind.REP,
        [child],
        minimum=minimum,
        maximum=maximum,
        lazy=lazy,
    )


class _PatternParser:
    __slots__ = ("classes", "groups", "named", "pattern", "position")

    def __init__(self, pattern: str) -> None:
        self.pattern = pattern
        self.position = 0
        self.classes: list[_ClassSet] = []
        self.named: dict[str, int] = {}
        self.groups = 0

    @property
    def at_end(self) -> bool:
        return self.position >= len(self.pattern)

    def peek(self) -> str:
        return "" if self.at_end else self.pattern[self.position]

    def take(self) -> str:
        value = self.pattern[self.position]
        self.position += 1
        return value

    def eat(self, expected: str) -> bool:
        if self.peek() != expected:
            return False
        self.position += 1
        return True

    def fail(self, message: str, position: int | None = None) -> RegexCompileError:
        return RegexCompileError(
            message, self.position if position is None else position
        )

    def add_class(self, ranges: list[tuple[int, int]], *, negated: bool = False) -> int:
        index = len(self.classes)
        self.classes.append(_ClassSet(tuple(ranges), negated))
        return index

    def class_node(self, index: int) -> _Node:
        return _Node(_NodeKind.CLASS, class_index=index)

    @staticmethod
    def _class_ranges(character: str) -> list[tuple[int, int]]:
        if character == "d":
            return [(ord("0"), ord("9"))]
        if character == "w":
            return [
                (ord("0"), ord("9")),
                (ord("A"), ord("Z")),
                (ord("_"), ord("_")),
                (ord("a"), ord("z")),
            ]
        if character == "s":
            return [
                (ord("\t"), ord("\t")),
                (ord("\n"), ord("\n")),
                (0x0B, 0x0C),
                (ord("\r"), ord("\r")),
                (ord(" "), ord(" ")),
            ]
        return []

    def parse_escape(self, ranges: list[tuple[int, int]] | None = None) -> _Node:
        position = self.position
        if self.at_end:
            raise self.fail("trailing backslash", position)
        character = self.take()
        in_class = ranges is not None
        lower = character.lower()
        if character in {"d", "w", "s"}:
            selected = self._class_ranges(character)
            if ranges is not None:
                ranges.extend(selected)
                return _Node(_NodeKind.EMPTY)
            return self.class_node(self.add_class(selected))
        if character in {"D", "W", "S"}:
            if in_class:
                raise self.fail(
                    "negated class escapes not supported inside []", position
                )
            return self.class_node(
                self.add_class(self._class_ranges(lower), negated=True)
            )
        if character in {"n", "t", "r"}:
            literal = {"n": "\n", "t": "\t", "r": "\r"}[character]
            if ranges is not None:
                ranges.append((ord(literal), ord(literal)))
                return _Node(_NodeKind.EMPTY)
            return _Node(_NodeKind.LITERAL, character=literal)
        if character == "b" and not in_class:
            return _Node(_NodeKind.WORD_BOUNDARY)
        literal = "\b" if character == "b" and in_class else character
        if ranges is not None:
            ranges.append((ord(literal), ord(literal)))
            return _Node(_NodeKind.EMPTY)
        return _Node(_NodeKind.LITERAL, character=literal)

    def parse_class(self) -> _Node:
        position = self.position - 1
        negated = self.eat("^")
        ranges: list[tuple[int, int]] = []
        first = True
        while not self.at_end:
            if self.peek() == "]" and not first:
                self.take()
                ranges.sort()
                merged: list[tuple[int, int]] = []
                for start, end in ranges:
                    if merged and merged[-1][1] + 1 >= start:
                        merged[-1] = (merged[-1][0], max(merged[-1][1], end))
                    else:
                        merged.append((start, end))
                return self.class_node(self.add_class(merged, negated=negated))
            first = False
            if self.peek() == "\\":
                self.take()
                self.parse_escape(ranges)
                continue
            low = self.take()
            if (
                self.peek() == "-"
                and self.position + 1 < len(self.pattern)
                and self.pattern[self.position + 1] != "]"
            ):
                self.take()
                high = self.take()
                if ord(high) < ord(low):
                    raise self.fail("inverted class range")
                ranges.append((ord(low), ord(high)))
            else:
                ranges.append((ord(low), ord(low)))
        raise self.fail("unterminated character class", position)

    def parse_group(self) -> _Node:
        position = self.position - 1
        group = 0
        if self.eat("?"):
            if self.eat(":"):
                group = 0
            else:
                self.eat("P")
                if not self.eat("<"):
                    raise self.fail(
                        "unsupported group flags (use (?:...) or (?P<name>...))",
                        position,
                    )
                name_parts: list[str] = []
                while not self.at_end and self.peek() != ">":
                    character = self.take()
                    if ord(character) > 0x7F:
                        raise self.fail("non-ASCII group name", position)
                    name_parts.append(character)
                name = "".join(name_parts)
                if not self.eat(">") or not name:
                    raise self.fail("malformed named group", position)
                self.groups += 1
                group = self.groups
                if name in self.named:
                    raise self.fail(f"duplicate group name {name!r}", position)
                self.named[name] = group
        else:
            self.groups += 1
            group = self.groups
        inner = self.parse_alt()
        if not self.eat(")"):
            raise self.fail("unterminated group", position)
        if group == 0:
            return inner
        return _Node(_NodeKind.GROUP, [inner], group=group)

    def parse_atom(self) -> _Node:
        if self.at_end:
            return _Node(_NodeKind.EMPTY)
        character = self.peek()
        if character == "(":
            self.take()
            return self.parse_group()
        if character == "[":
            self.take()
            return self.parse_class()
        if character == ".":
            self.take()
            return _Node(_NodeKind.ANY)
        if character == "^":
            self.take()
            return _Node(_NodeKind.BOL)
        if character == "$":
            self.take()
            return _Node(_NodeKind.EOL)
        if character == "\\":
            self.take()
            return self.parse_escape()
        if character in {"*", "+", "?"}:
            raise self.fail("quantifier without an atom")
        self.take()
        return _Node(_NodeKind.LITERAL, character=character)

    @staticmethod
    def expand_repeat(atom: _Node, minimum: int, maximum: int, lazy: bool) -> _Node:
        if minimum == 0 and maximum == _INFINITY:
            return _repeat(0, _INFINITY, lazy, atom)
        if minimum == 0 and maximum == 1:
            return _repeat(0, 1, lazy, atom)
        children = [_clone(atom) for _ in range(minimum)]
        if maximum == _INFINITY:
            children.append(_repeat(0, _INFINITY, lazy, atom))
        else:
            tail: _Node | None = None
            for _ in range(maximum - minimum):
                piece = _clone(atom) if tail is None else _concat(_clone(atom), tail)
                tail = _repeat(0, 1, lazy, piece)
            if tail is not None:
                children.append(tail)
        if not children:
            return _Node(_NodeKind.EMPTY)
        if len(children) == 1:
            return children[0]
        return _Node(_NodeKind.CONCAT, children)

    def _repeat_number(self, position: int) -> tuple[int, bool]:
        value = 0
        present = False
        while "0" <= self.peek() <= "9" and not self.at_end:
            value = value * 10 + ord(self.take()) - ord("0")
            present = True
            if value > MAX_REGEX_REPEAT:
                raise self.fail(
                    "malformed {m,n} repeat (or repeat above the bounded maximum)",
                    position,
                )
        return value, present

    def parse_repeat(self) -> _Node:
        result = self.parse_atom()
        quantified = False
        while True:
            character = self.peek()
            if character == "*":
                self.take()
                minimum, maximum = 0, _INFINITY
            elif character == "+":
                self.take()
                minimum, maximum = 1, _INFINITY
            elif character == "?":
                self.take()
                minimum, maximum = 0, 1
            elif character == "{":
                position = self.position
                self.take()
                minimum, have_minimum = self._repeat_number(position)
                if not have_minimum:
                    raise self.fail("malformed {m,n} repeat", position)
                if self.eat(","):
                    if self.peek() == "}":
                        maximum = _INFINITY
                    else:
                        maximum, have_maximum = self._repeat_number(position)
                        if not have_maximum:
                            raise self.fail("malformed {m,n} repeat", position)
                else:
                    maximum = minimum
                if not self.eat("}"):
                    raise self.fail("malformed {m,n} repeat", position)
                if maximum != _INFINITY and maximum < minimum:
                    raise self.fail("inverted {m,n} repeat", position)
            else:
                break
            if quantified:
                raise self.fail("multiple quantifiers on one atom")
            lazy = self.eat("?")
            result = self.expand_repeat(result, minimum, maximum, lazy)
            quantified = True
        return result

    def parse_concat(self) -> _Node:
        children: list[_Node] = []
        while not self.at_end and self.peek() not in {"|", ")"}:
            children.append(self.parse_repeat())
        if not children:
            return _Node(_NodeKind.EMPTY)
        if len(children) == 1:
            return children[0]
        return _Node(_NodeKind.CONCAT, children)

    def parse_alt(self) -> _Node:
        branches = [self.parse_concat()]
        while self.eat("|"):
            branches.append(self.parse_concat())
        if len(branches) == 1:
            return branches[0]
        return _Node(_NodeKind.ALT, branches)


class _Op(Enum):
    CHAR = auto()
    ANY = auto()
    CLASS = auto()
    SAVE = auto()
    PROGRESS = auto()
    BOL = auto()
    EOL = auto()
    WORD_BOUNDARY = auto()
    JUMP = auto()
    SPLIT = auto()
    MATCH = auto()


@dataclass(slots=True)
class _Instruction:
    operation: _Op
    first: int = 0
    second: int = 0


class _Compiler:
    __slots__ = ("capture_slots", "guards", "program")

    def __init__(self, capture_slots: int) -> None:
        self.program: list[_Instruction] = []
        self.capture_slots = capture_slots
        self.guards = 0

    def emit(self, operation: _Op, first: int = 0, second: int = 0) -> int:
        self.program.append(_Instruction(operation, first, second))
        return len(self.program) - 1

    def emit_node(self, node: _Node) -> None:
        kind = node.kind
        if kind is _NodeKind.EMPTY:
            return
        if kind is _NodeKind.LITERAL:
            self.emit(_Op.CHAR, ord(node.character))
            return
        if kind is _NodeKind.ANY:
            self.emit(_Op.ANY)
            return
        if kind is _NodeKind.CLASS:
            self.emit(_Op.CLASS, node.class_index)
            return
        if kind is _NodeKind.BOL:
            self.emit(_Op.BOL)
            return
        if kind is _NodeKind.EOL:
            self.emit(_Op.EOL)
            return
        if kind is _NodeKind.WORD_BOUNDARY:
            self.emit(_Op.WORD_BOUNDARY)
            return
        if kind is _NodeKind.GROUP:
            self.emit(_Op.SAVE, node.group * 2)
            self.emit_node(node.children[0])
            self.emit(_Op.SAVE, node.group * 2 + 1)
            return
        if kind is _NodeKind.CONCAT:
            for child in node.children:
                self.emit_node(child)
            return
        if kind is _NodeKind.ALT:
            end_jumps: list[int] = []
            for index, child in enumerate(node.children):
                if index + 1 < len(node.children):
                    split = self.emit(_Op.SPLIT)
                    branch = len(self.program)
                    self.emit_node(child)
                    end_jumps.append(self.emit(_Op.JUMP))
                    self.program[split].first = branch
                    self.program[split].second = len(self.program)
                else:
                    self.emit_node(child)
            end = len(self.program)
            for jump in end_jumps:
                self.program[jump].first = end
            return
        if kind is not _NodeKind.REP:
            raise AssertionError(f"unknown regex node kind: {kind}")
        if node.maximum == 1:
            split = self.emit(_Op.SPLIT)
            body = len(self.program)
            self.emit_node(node.children[0])
            exit_program = len(self.program)
            self.program[split].first = exit_program if node.lazy else body
            self.program[split].second = body if node.lazy else exit_program
            return
        guard = self.capture_slots + self.guards
        self.guards += 1
        head = self.emit(_Op.SPLIT)
        body = len(self.program)
        self.emit(_Op.PROGRESS, guard)
        self.emit_node(node.children[0])
        self.emit(_Op.JUMP, head)
        exit_program = len(self.program)
        self.program[head].first = exit_program if node.lazy else body
        self.program[head].second = body if node.lazy else exit_program


@dataclass(frozen=True, slots=True)
class _Frame:
    program_counter: int
    subject_position: int
    journal_mark: int


def _is_word_character(character: str) -> bool:
    return character.isascii() and (character.isalnum() or character == "_")


class BudgetRegex:
    """A compiled regex with deterministic per-search VM-step accounting."""

    __slots__ = (
        "_classes",
        "_group_count",
        "_guard_count",
        "_multiline",
        "_named_slots",
        "_program",
        "pattern",
    )

    def __init__(self, pattern: str, *, multiline: bool = False) -> None:
        if not isinstance(pattern, str):
            raise ArgumentError(
                "bounded regex pattern must be a string",
                parameter="pattern",
                source="avui.data.BudgetRegex",
            )
        if type(multiline) is not bool:
            raise ArgumentError(
                "bounded regex multiline flag must be a boolean",
                parameter="multiline",
                source="avui.data.BudgetRegex",
            )
        if len(pattern) > MAX_REGEX_PATTERN_CODEPOINTS:
            raise RegexCompileError(
                f"pattern exceeds {MAX_REGEX_PATTERN_CODEPOINTS} code points",
                MAX_REGEX_PATTERN_CODEPOINTS,
            )
        parser = _PatternParser(pattern)
        try:
            root = parser.parse_alt()
        except RecursionError as error:
            raise RegexCompileError(
                "pattern nesting exceeds the bounded compiler depth",
                parser.position,
            ) from error
        if not parser.at_end:
            raise RegexCompileError("trailing ')' in pattern", parser.position)
        compiler = _Compiler(2 * (parser.groups + 1))
        try:
            compiler.emit(_Op.SAVE, 0)
            compiler.emit_node(root)
            compiler.emit(_Op.SAVE, 1)
            compiler.emit(_Op.MATCH)
        except RecursionError as error:
            raise RegexCompileError(
                "pattern nesting exceeds the bounded compiler depth",
                parser.position,
            ) from error
        self.pattern = pattern
        self._classes = tuple(parser.classes)
        self._named_slots = dict(parser.named)
        self._group_count = parser.groups
        self._multiline = multiline
        self._program = tuple(compiler.program)
        self._guard_count = compiler.guards

    def search(self, subject: str, budget: int = 0) -> RegexMatch:
        if not isinstance(subject, str):
            raise ArgumentError(
                "bounded regex subject must be a string",
                parameter="subject",
                source="avui.data.BudgetRegex.search",
            )
        if type(budget) is not int or budget < 0:
            raise ArgumentError(
                "bounded regex budget must be a non-negative integer",
                parameter="budget",
                source="avui.data.BudgetRegex.search",
            )
        step_limit = budget or DEFAULT_REGEX_BUDGET
        slot_count = 2 * (self._group_count + 1) + self._guard_count
        slots = [-1] * slot_count
        journal: list[tuple[int, int]] = []
        backtrack: list[_Frame] = []
        steps = 0

        for start in range(len(subject) + 1):
            slots[:] = [-1] * slot_count
            journal.clear()
            backtrack.clear()
            program_counter = 0
            subject_position = start
            while True:
                steps += 1
                if steps > step_limit:
                    return RegexMatch(budget_exceeded=True)
                instruction = self._program[program_counter]
                failed = False
                operation = instruction.operation
                if operation is _Op.CHAR:
                    if (
                        subject_position < len(subject)
                        and ord(subject[subject_position]) == instruction.first
                    ):
                        subject_position += 1
                        program_counter += 1
                    else:
                        failed = True
                elif operation is _Op.ANY:
                    if (
                        subject_position < len(subject)
                        and subject[subject_position] != "\n"
                    ):
                        subject_position += 1
                        program_counter += 1
                    else:
                        failed = True
                elif operation is _Op.CLASS:
                    if subject_position < len(subject) and self._classes[
                        instruction.first
                    ].contains(subject[subject_position]):
                        subject_position += 1
                        program_counter += 1
                    else:
                        failed = True
                elif operation is _Op.BOL:
                    if subject_position == 0 or (
                        self._multiline and subject[subject_position - 1] == "\n"
                    ):
                        program_counter += 1
                    else:
                        failed = True
                elif operation is _Op.EOL:
                    if subject_position == len(subject) or (
                        self._multiline
                        and subject_position < len(subject)
                        and subject[subject_position] == "\n"
                    ):
                        program_counter += 1
                    else:
                        failed = True
                elif operation is _Op.WORD_BOUNDARY:
                    left = subject_position > 0 and _is_word_character(
                        subject[subject_position - 1]
                    )
                    right = subject_position < len(subject) and _is_word_character(
                        subject[subject_position]
                    )
                    if left != right:
                        program_counter += 1
                    else:
                        failed = True
                elif operation in {_Op.SAVE, _Op.PROGRESS}:
                    slot = instruction.first
                    if operation is _Op.PROGRESS and slots[slot] == subject_position:
                        failed = True
                    else:
                        journal.append((slot, slots[slot]))
                        slots[slot] = subject_position
                        program_counter += 1
                elif operation is _Op.JUMP:
                    program_counter = instruction.first
                elif operation is _Op.SPLIT:
                    backtrack.append(
                        _Frame(
                            instruction.second,
                            subject_position,
                            len(journal),
                        )
                    )
                    program_counter = instruction.first
                elif operation is _Op.MATCH:
                    groups: list[tuple[int, int] | None] = []
                    for group in range(1, self._group_count + 1):
                        low = slots[2 * group]
                        high = slots[2 * group + 1]
                        groups.append((low, high) if low >= 0 and high >= low else None)
                    named: dict[str, str] = {}
                    for name, group in sorted(self._named_slots.items()):
                        low = slots[2 * group]
                        high = slots[2 * group + 1]
                        if low >= 0 and high >= low:
                            named[name] = subject[low:high]
                    return RegexMatch(
                        matched=True,
                        start=start,
                        end=subject_position,
                        matched_text=subject[start:subject_position],
                        named=named,
                        groups=tuple(groups),
                    )
                else:
                    raise AssertionError(
                        f"unknown bounded regex operation: {operation}"
                    )

                if failed:
                    if not backtrack:
                        break
                    frame = backtrack.pop()
                    program_counter = frame.program_counter
                    subject_position = frame.subject_position
                    while len(journal) > frame.journal_mark:
                        slot, previous = journal.pop()
                        slots[slot] = previous
        return RegexMatch()


__all__ = [
    "DEFAULT_REGEX_BUDGET",
    "MAX_REGEX_PATTERN_CODEPOINTS",
    "MAX_REGEX_REPEAT",
    "BudgetRegex",
    "RegexCompileError",
    "RegexMatch",
]
