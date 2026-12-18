"""Bounded compiler/evaluator for declarative value transforms.

The grammar is deliberately smaller than Python: JSON literals, ``value``
paths, comparisons, boolean composition, and seven pure functions. There is
no host-language evaluation or ambient access (AVUI-DAT-035/036).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum, auto
import math
from typing import Any, Final

from avui.errors import ArgumentError, AvuiError, ValidationError
from avui.text.sanitize import sanitize

from .models import json_type_name
from .regex_lite import BudgetRegex, RegexCompileError
from .transforms import (
    _MAX_JSON_INTEGER,
    _MIN_JSON_INTEGER,
    _json_copy,
    TransformError,
    TransformResult,
)


TRANSFORM_FUNCTIONS: Final = frozenset(
    {"len", "abs", "min", "max", "round", "startswith", "match"}
)
_COMPARISONS = frozenset({"eq", "ne", "lt", "le", "gt", "ge"})


@dataclass(frozen=True, slots=True)
class TransformGrammarLimits:
    max_source_chars: int = 512
    max_nodes: int = 64
    max_eval_steps: int = 256
    match_regex_budget: int = 10_000

    def __post_init__(self) -> None:
        for name in (
            "max_source_chars",
            "max_nodes",
            "max_eval_steps",
            "match_regex_budget",
        ):
            value = getattr(self, name)
            if type(value) is not int or value <= 0:
                raise ArgumentError(
                    f"transform grammar {name} must be positive",
                    parameter=name,
                    source="avui.data.TransformGrammarLimits",
                )


class TransformCompileError(ValidationError):
    def __init__(self, message: str, position: int = 0) -> None:
        if not isinstance(message, str) or not message:
            raise ArgumentError(
                "transform compile error requires a message",
                parameter="message",
                source="avui.data.TransformCompileError",
            )
        if type(position) is not int or position < 0:
            raise ArgumentError(
                "transform compile error position must be non-negative",
                parameter="position",
                source="avui.data.TransformCompileError",
            )
        self.message = message
        self.position = position
        super().__init__(f"{message} at code-point offset {position}")


@dataclass(frozen=True, slots=True)
class _Token:
    kind: str
    text: str = ""
    position: int = 0
    integer: bool = False
    number: int | float = 0


class _Lexer:
    def __init__(self, source: str) -> None:
        self.source = source
        self.position = 0

    @staticmethod
    def _identifier_start(character: str) -> bool:
        return character.isascii() and (character.isalpha() or character == "_")

    @staticmethod
    def _identifier_char(character: str) -> bool:
        return character.isascii() and (character.isalnum() or character == "_")

    def next(self) -> _Token:
        source = self.source
        while self.position < len(source) and source[self.position].isspace():
            self.position += 1
        start = self.position
        if start >= len(source):
            return _Token("end", position=start)
        character = source[start]
        if character.isascii() and (
            character.isdigit()
            or (
                character == "-"
                and start + 1 < len(source)
                and source[start + 1].isascii()
                and source[start + 1].isdigit()
            )
        ):
            if character == "-":
                self.position += 1
            while (
                self.position < len(source)
                and source[self.position].isascii()
                and source[self.position].isdigit()
            ):
                self.position += 1
            integer = True
            if self.position < len(source) and source[self.position] == ".":
                integer = False
                self.position += 1
                fraction_start = self.position
                while (
                    self.position < len(source)
                    and source[self.position].isascii()
                    and source[self.position].isdigit()
                ):
                    self.position += 1
                if self.position == fraction_start:
                    raise TransformCompileError(
                        f"transform grammar: malformed number {source[start:self.position]!r}",
                        start,
                    )
            if self.position < len(source) and source[self.position] in "eE":
                integer = False
                self.position += 1
                if self.position < len(source) and source[self.position] in "+-":
                    self.position += 1
                exponent_start = self.position
                while (
                    self.position < len(source)
                    and source[self.position].isascii()
                    and source[self.position].isdigit()
                ):
                    self.position += 1
                if self.position == exponent_start:
                    raise TransformCompileError(
                        f"transform grammar: malformed number {source[start:self.position]!r}",
                        start,
                    )
            text = source[start : self.position]
            try:
                number: int | float = int(text) if integer else float(text)
            except ValueError as error:
                raise TransformCompileError(
                    f"transform grammar: malformed number {text!r}", start
                ) from error
            if type(number) is float and not math.isfinite(number):
                raise TransformCompileError(
                    f"transform grammar: malformed number {text!r}", start
                )
            if type(number) is int and not (
                _MIN_JSON_INTEGER <= number <= _MAX_JSON_INTEGER
            ):
                raise TransformCompileError(
                    "transform grammar: integer literal is outside the "
                    "int64/uint64 domain",
                    start,
                )
            if type(number) is float and number == 0.0:
                mantissa = text.lower().split("e", 1)[0]
                if any(character in "123456789" for character in mantissa):
                    raise TransformCompileError(
                        f"transform grammar: number {text!r} is out of range",
                        start,
                    )
            return _Token("number", text, start, integer, number)
        if character in "'\"":
            quote = character
            self.position += 1
            value: list[str] = []
            escapes = {"n": "\n", "t": "\t", "\\": "\\", "'": "'", '"': '"'}
            while self.position < len(source) and source[self.position] != quote:
                if source[self.position] == "\\" and self.position + 1 < len(source):
                    escaped = source[self.position + 1]
                    if escaped not in escapes:
                        raise TransformCompileError(
                            sanitize(
                                f"transform grammar: unknown escape '\\{escaped}'"
                            ),
                            self.position,
                        )
                    value.append(escapes[escaped])
                    self.position += 2
                else:
                    value.append(source[self.position])
                    self.position += 1
            if self.position >= len(source):
                raise TransformCompileError(
                    "transform grammar: unterminated string", start
                )
            self.position += 1
            return _Token("string", "".join(value), start)
        if self._identifier_start(character):
            self.position += 1
            while self.position < len(source) and self._identifier_char(
                source[self.position]
            ):
                self.position += 1
            return _Token("identifier", source[start : self.position], start)

        self.position += 1
        simple = {
            "(": "left_paren",
            ")": "right_paren",
            ",": "comma",
            ".": "dot",
            "[": "left_bracket",
            "]": "right_bracket",
        }
        if character in simple:
            return _Token(simple[character], position=start)
        if character in "=!<>":
            if self.position < len(source) and source[self.position] == "=":
                self.position += 1
                return _Token(
                    {"=": "eq", "!": "ne", "<": "le", ">": "ge"}[character],
                    position=start,
                )
            if character == "<":
                return _Token("lt", position=start)
            if character == ">":
                return _Token("gt", position=start)
            if character == "=":
                raise TransformCompileError(
                    "transform grammar: '=' is not an operator (did you mean '==')",
                    start,
                )
            raise TransformCompileError(
                "transform grammar: '!' is not an operator (use 'not')", start
            )
        raise TransformCompileError(
            f"transform grammar: unexpected character {character!r}", start
        )


class _NodeKind(Enum):
    LITERAL = auto()
    PATH = auto()
    COMPARE = auto()
    LOGICAL = auto()
    NOT = auto()
    CALL = auto()


@dataclass(slots=True)
class _Node:
    kind: _NodeKind
    value: Any = None
    path: tuple[str | int, ...] = ()
    operation: str = ""
    function: str = ""
    left: _Node | None = None
    right: _Node | None = None
    arguments: tuple[_Node, ...] = ()


class _Parser:
    def __init__(self, source: str, limits: TransformGrammarLimits) -> None:
        self._lexer = _Lexer(source)
        self._current = _Token("end")
        self._limits = limits
        self.node_count = 0

    def _advance(self) -> None:
        self._current = self._lexer.next()

    def _node(self, kind: _NodeKind) -> _Node:
        self.node_count += 1
        if self.node_count > self._limits.max_nodes:
            raise TransformCompileError(
                "transform grammar: expression exceeds the node ceiling "
                f"({self._limits.max_nodes})",
                self._current.position,
            )
        return _Node(kind)

    def parse(self) -> _Node:
        self._advance()
        root = self._parse_or()
        if self._current.kind != "end":
            raise TransformCompileError(
                "transform grammar: trailing input after the expression",
                self._current.position,
            )
        return root

    def _parse_or(self) -> _Node:
        left = self._parse_and()
        while self._current.kind == "identifier" and self._current.text == "or":
            self._advance()
            node = self._node(_NodeKind.LOGICAL)
            node.operation = "or"
            node.left = left
            node.right = self._parse_and()
            left = node
        return left

    def _parse_and(self) -> _Node:
        left = self._parse_not()
        while self._current.kind == "identifier" and self._current.text == "and":
            self._advance()
            node = self._node(_NodeKind.LOGICAL)
            node.operation = "and"
            node.left = left
            node.right = self._parse_not()
            left = node
        return left

    def _parse_not(self) -> _Node:
        if self._current.kind == "identifier" and self._current.text == "not":
            self._advance()
            node = self._node(_NodeKind.NOT)
            node.left = self._parse_not()
            return node
        return self._parse_compare()

    def _parse_compare(self) -> _Node:
        left = self._parse_primary()
        if self._current.kind not in _COMPARISONS:
            return left
        operation = {
            "eq": "==",
            "ne": "!=",
            "lt": "<",
            "le": "<=",
            "gt": ">",
            "ge": ">=",
        }[self._current.kind]
        self._advance()
        node = self._node(_NodeKind.COMPARE)
        node.operation = operation
        node.left = left
        node.right = self._parse_primary()
        return node

    def _parse_primary(self) -> _Node:
        if self._current.kind == "number":
            node = self._node(_NodeKind.LITERAL)
            node.value = self._current.number
            self._advance()
            return node
        if self._current.kind == "string":
            node = self._node(_NodeKind.LITERAL)
            node.value = self._current.text
            self._advance()
            return node
        if self._current.kind == "left_paren":
            self._advance()
            inner = self._parse_or()
            if self._current.kind != "right_paren":
                raise TransformCompileError(
                    "transform grammar: expected ')'", self._current.position
                )
            self._advance()
            return inner
        if self._current.kind == "identifier":
            return self._parse_identifier()
        raise TransformCompileError(
            "transform grammar: expected a value, path, or function call",
            self._current.position,
        )

    def _parse_identifier(self) -> _Node:
        name = self._current.text
        start = self._current.position
        if name.startswith("__"):
            raise TransformCompileError(
                f"transform grammar: dunder name {name!r} is forbidden", start
            )
        if name in {"true", "false", "null"}:
            node = self._node(_NodeKind.LITERAL)
            node.value = {"true": True, "false": False, "null": None}[name]
            self._advance()
            return node
        if name == "value":
            node = self._node(_NodeKind.PATH)
            self._advance()
            path: list[str | int] = []
            while True:
                if self._current.kind == "dot":
                    self._advance()
                    if self._current.kind != "identifier":
                        raise TransformCompileError(
                            "transform grammar: expected a field name after '.'",
                            self._current.position,
                        )
                    if self._current.text.startswith("__"):
                        raise TransformCompileError(
                            "transform grammar: dunder path segment "
                            f"{self._current.text!r} is forbidden",
                            self._current.position,
                        )
                    path.append(self._current.text)
                    self._advance()
                    continue
                if self._current.kind == "left_bracket":
                    self._advance()
                    if (
                        self._current.kind != "number"
                        or not self._current.integer
                        or type(self._current.number) is not int
                        or self._current.number < 0
                    ):
                        raise TransformCompileError(
                            "transform grammar: expected a non-negative integer index",
                            self._current.position,
                        )
                    path.append(self._current.number)
                    self._advance()
                    if self._current.kind != "right_bracket":
                        raise TransformCompileError(
                            "transform grammar: expected ']'",
                            self._current.position,
                        )
                    self._advance()
                    continue
                break
            node.path = tuple(path)
            return node
        if name not in TRANSFORM_FUNCTIONS:
            raise TransformCompileError(
                f"transform grammar: unknown name {name!r} (only 'value', "
                "literals, and the whitelisted functions are available)",
                start,
            )
        self._advance()
        if self._current.kind != "left_paren":
            raise TransformCompileError(
                f"transform grammar: whitelisted function {name!r} must be called",
                self._current.position,
            )
        node = self._node(_NodeKind.CALL)
        node.function = name
        self._advance()
        arguments: list[_Node] = []
        if self._current.kind != "right_paren":
            while True:
                arguments.append(self._parse_or())
                if self._current.kind != "comma":
                    break
                self._advance()
        if self._current.kind != "right_paren":
            raise TransformCompileError(
                f"transform grammar: expected ')' after the arguments of {name!r}",
                self._current.position,
            )
        self._advance()
        node.arguments = tuple(arguments)
        return node


def _json_equal(left: Any, right: Any) -> bool:
    if type(left) in {int, float} and type(right) in {int, float}:
        if type(left) is int and type(right) is int:
            return bool(left == right)
        return float(left) == float(right)
    if type(left) is not type(right):
        return False
    if isinstance(left, list):
        return len(left) == len(right) and all(
            _json_equal(a, b) for a, b in zip(left, right, strict=True)
        )
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(
            _json_equal(left[key], right[key]) for key in left
        )
    return bool(left == right)


def _truthy(value: Any) -> bool:
    return value if type(value) is bool else value is not None


def _number(value: Any) -> bool:
    if type(value) not in {int, float}:
        return False
    try:
        return math.isfinite(float(value))
    except OverflowError:
        return False


def _round_away(value: float) -> float:
    return float(math.floor(value + 0.5) if value >= 0 else math.ceil(value - 0.5))


@dataclass(slots=True)
class _Evaluator:
    limits: TransformGrammarLimits
    steps: int = 0
    error: str = ""

    def _budget(self) -> bool:
        self.steps += 1
        if self.steps <= self.limits.max_eval_steps:
            return True
        self.error = (
            "transform.budget: evaluation step budget "
            f"({self.limits.max_eval_steps}) exhausted"
        )
        return False

    def evaluate(self, node: _Node, input_value: Any) -> tuple[bool, Any]:
        if not self._budget():
            return False, None
        if node.kind is _NodeKind.LITERAL:
            return True, node.value
        if node.kind is _NodeKind.PATH:
            current = input_value
            for segment in node.path:
                if type(segment) is int:
                    if not isinstance(current, list) or segment >= len(current):
                        return True, None
                    current = current[segment]
                else:
                    if not isinstance(current, dict) or segment not in current:
                        return True, None
                    current = current[segment]
            return True, current
        if node.kind is _NodeKind.NOT:
            ok, value = self.evaluate(self._required(node.left), input_value)
            return (True, not _truthy(value)) if ok else (False, None)
        if node.kind is _NodeKind.LOGICAL:
            ok, left = self.evaluate(self._required(node.left), input_value)
            if not ok:
                return False, None
            if node.operation == "and":
                if not _truthy(left):
                    return True, False
                ok, right = self.evaluate(self._required(node.right), input_value)
                return (True, _truthy(right)) if ok else (False, None)
            if _truthy(left):
                return True, True
            ok, right = self.evaluate(self._required(node.right), input_value)
            return (True, _truthy(right)) if ok else (False, None)
        if node.kind is _NodeKind.COMPARE:
            ok, left = self.evaluate(self._required(node.left), input_value)
            if not ok:
                return False, None
            ok, right = self.evaluate(self._required(node.right), input_value)
            return self._compare(node.operation, left, right) if ok else (False, None)
        if node.kind is _NodeKind.CALL:
            return self._call(node, input_value)
        self.error = "transform.internal: unknown node kind"
        return False, None

    @staticmethod
    def _required(node: _Node | None) -> _Node:
        if node is None:
            raise AvuiError("compiled transform node is incomplete")
        return node

    def _compare(self, operation: str, left: Any, right: Any) -> tuple[bool, Any]:
        ordered = operation in {"<", "<=", ">", ">="}
        comparison: int
        if _number(left) and _number(right):
            a, b = (
                (left, right)
                if type(left) is int and type(right) is int
                else (float(left), float(right))
            )
            comparison = -1 if a < b else (1 if a > b else 0)
        elif isinstance(left, str) and isinstance(right, str):
            comparison = -1 if left < right else (1 if left > right else 0)
        elif type(left) is bool and type(right) is bool:
            if ordered:
                self.error = f"transform.type: cannot order booleans with {operation!r}"
                return False, None
            comparison = 0 if left is right else 1
        elif left is None or right is None:
            if ordered:
                self.error = f"transform.type: cannot order null with {operation!r}"
                return False, None
            comparison = 0 if left is None and right is None else 1
        else:
            if ordered:
                self.error = (
                    f"transform.type: cannot order {json_type_name(left)} "
                    f"with {operation!r}"
                )
                return False, None
            equal = _json_equal(left, right)
            return True, equal if operation == "==" else not equal
        outcomes = {
            "==": comparison == 0,
            "!=": comparison != 0,
            "<": comparison < 0,
            "<=": comparison <= 0,
            ">": comparison > 0,
            ">=": comparison >= 0,
        }
        return True, outcomes[operation]

    def _arity(self, node: _Node, minimum: int, maximum: int) -> bool:
        count = len(node.arguments)
        if minimum <= count <= maximum:
            return True
        expected = str(minimum) if minimum == maximum else f"{minimum}..{maximum}"
        self.error = (
            f"transform.arity: {node.function} expects {expected} "
            f"argument(s), got {count}"
        )
        return False

    def _call(self, node: _Node, input_value: Any) -> tuple[bool, Any]:
        values: list[Any] = []
        for argument in node.arguments:
            ok, value = self.evaluate(argument, input_value)
            if not ok:
                return False, None
            values.append(value)
        function = node.function
        if function == "len":
            if not self._arity(node, 1, 1):
                return False, None
            if isinstance(values[0], (str, list, dict)):
                return True, len(values[0])
            self.error = "transform.type: len expects a string, array, or object"
            return False, None
        if function == "abs":
            if not self._arity(node, 1, 1):
                return False, None
            if not _number(values[0]):
                self.error = "transform.type: abs expects a number"
                return False, None
            return True, abs(float(values[0]))
        if function in {"min", "max"}:
            if not self._arity(node, 1, len(node.arguments)):
                return False, None
            if any(not _number(value) for value in values):
                self.error = f"transform.type: {function} expects numbers"
                return False, None
            numbers = [float(value) for value in values]
            return True, min(numbers) if function == "min" else max(numbers)
        if function == "round":
            if not self._arity(node, 1, 2):
                return False, None
            if not _number(values[0]):
                self.error = "transform.type: round expects a number"
                return False, None
            digits = 0.0
            if len(values) == 2:
                if not _number(values[1]):
                    self.error = "transform.type: round digits must be a number"
                    return False, None
                digits = float(values[1])
            try:
                scale = 10.0**digits
                result = _round_away(float(values[0]) * scale) / scale
            except (OverflowError, ZeroDivisionError):
                self.error = "transform.value: round produced a non-finite number"
                return False, None
            if not math.isfinite(result):
                self.error = "transform.value: round produced a non-finite number"
                return False, None
            return True, result
        if function == "startswith":
            if not self._arity(node, 2, 2):
                return False, None
            if not all(isinstance(value, str) for value in values):
                self.error = "transform.type: startswith expects two strings"
                return False, None
            return True, values[0].startswith(values[1])
        if function == "match":
            if not self._arity(node, 2, 2):
                return False, None
            if not all(isinstance(value, str) for value in values):
                self.error = "transform.type: match expects subject and pattern strings"
                return False, None
            try:
                expression = BudgetRegex(values[1])
            except RegexCompileError as error:
                self.error = (
                    f"transform.match: pattern does not compile: {error.message}"
                )
                return False, None
            match = expression.search(values[0], self.limits.match_regex_budget)
            if match.budget_exceeded:
                self.error = "transform.budget: match pattern too slow"
                return False, None
            return True, match.matched
        self.error = (
            f"transform.internal: unimplemented whitelisted function {function!r}"
        )
        return False, None


@dataclass(frozen=True, slots=True)
class TransformExpression:
    source: str
    node_count: int
    _root: _Node = field(repr=False, compare=False)
    _limits: TransformGrammarLimits = field(repr=False, compare=False)

    def eval(
        self, value: Any, limits: TransformGrammarLimits | None = None
    ) -> TransformResult:
        selected = self._limits if limits is None else limits
        if not isinstance(selected, TransformGrammarLimits):
            return TransformResult.failure(
                "transform.internal: evaluation limits are not typed"
            )
        try:
            input_value = _json_copy(value)
        except TransformError as error:
            return TransformResult.failure(f"transform.value: {error}")
        evaluator = _Evaluator(selected)
        try:
            ok, result = evaluator.evaluate(self._root, input_value)
        except Exception as error:
            return TransformResult.failure(
                "transform.internal: expression evaluation raised "
                f"{type(error).__name__}: {error}"
            )
        if not ok:
            return TransformResult.failure(evaluator.error)
        try:
            output = _json_copy(result)
        except TransformError as error:
            return TransformResult.failure(f"transform.value: {error}")
        return TransformResult.success(output)


def compile_transform_expression(
    source: str, limits: TransformGrammarLimits = TransformGrammarLimits()
) -> TransformExpression:
    if not isinstance(source, str):
        raise ArgumentError(
            "transform expression source must be a string",
            parameter="source",
            source="avui.data.compile_transform_expression",
        )
    if not isinstance(limits, TransformGrammarLimits):
        raise ArgumentError(
            "transform expression limits must be typed",
            parameter="limits",
            source="avui.data.compile_transform_expression",
        )
    if not source:
        raise TransformCompileError("transform grammar: empty expression")
    if len(source) > limits.max_source_chars:
        raise TransformCompileError(
            "transform grammar: expression exceeds the source length bound "
            f"({limits.max_source_chars})"
        )
    parser = _Parser(source, limits)
    root = parser.parse()
    return TransformExpression(source, parser.node_count, root, limits)


def eval_transform_expression(
    source: str,
    value: Any,
    limits: TransformGrammarLimits = TransformGrammarLimits(),
) -> TransformResult:
    try:
        expression = compile_transform_expression(source, limits)
    except (TransformCompileError, TypeError) as error:
        return TransformResult.failure(
            error.message if isinstance(error, TransformCompileError) else str(error)
        )
    return expression.eval(value, limits)


__all__ = [
    "TRANSFORM_FUNCTIONS",
    "TransformCompileError",
    "TransformExpression",
    "TransformGrammarLimits",
    "compile_transform_expression",
    "eval_transform_expression",
]
