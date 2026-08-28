"""Bounded parser for the closed declarative value-transform grammar."""

from __future__ import annotations

from dataclasses import dataclass

_FUNCTIONS = frozenset({"len", "abs", "min", "max", "round", "startswith", "match"})
_COMPARISONS = frozenset({"eq", "ne", "lt", "le", "gt", "ge"})


@dataclass(frozen=True, slots=True)
class TransformSyntaxResult:
    ok: bool
    message: str = ""
    position: int = 0


@dataclass(frozen=True, slots=True)
class _Token:
    kind: str
    text: str = ""
    position: int = 0
    integer: bool = False
    number: float = 0.0


class _SyntaxFault(Exception):
    def __init__(self, message: str, position: int) -> None:
        super().__init__(message)
        self.message = message
        self.position = position


class _Lexer:
    def __init__(self, source: str) -> None:
        self.source = source
        self.position = 0

    @staticmethod
    def _identifier_start(char: str) -> bool:
        return char.isascii() and (char.isalpha() or char == "_")

    @staticmethod
    def _identifier_char(char: str) -> bool:
        return char.isascii() and (char.isalnum() or char == "_")

    def next(self) -> _Token:
        source = self.source
        while self.position < len(source) and source[self.position].isspace():
            self.position += 1
        start = self.position
        if start >= len(source):
            return _Token("end", position=start)
        char = source[start]
        if char.isascii() and (
            char.isdigit()
            or (
                char == "-"
                and start + 1 < len(source)
                and source[start + 1].isascii()
                and source[start + 1].isdigit()
            )
        ):
            if char == "-":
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
                while (
                    self.position < len(source)
                    and source[self.position].isascii()
                    and source[self.position].isdigit()
                ):
                    self.position += 1
            if self.position < len(source) and source[self.position] in "eE":
                integer = False
                self.position += 1
                if self.position < len(source) and source[self.position] in "+-":
                    self.position += 1
                while (
                    self.position < len(source)
                    and source[self.position].isascii()
                    and source[self.position].isdigit()
                ):
                    self.position += 1
            text = source[start : self.position]
            try:
                number = float(text)
            except ValueError as error:
                raise _SyntaxFault(
                    f"transform grammar: malformed number '{text}'", start
                ) from error
            return _Token("number", text, start, integer, number)
        if char in "'\"":
            quote = char
            self.position += 1
            value: list[str] = []
            escapes = {"n": "\n", "t": "\t", "\\": "\\", "'": "'", '"': '"'}
            while self.position < len(source) and source[self.position] != quote:
                if source[self.position] == "\\" and self.position + 1 < len(source):
                    escaped = source[self.position + 1]
                    if escaped not in escapes:
                        raise _SyntaxFault(
                            f"transform grammar: unknown escape '\\{escaped}'",
                            self.position,
                        )
                    value.append(escapes[escaped])
                    self.position += 2
                else:
                    value.append(source[self.position])
                    self.position += 1
            if self.position >= len(source):
                raise _SyntaxFault("transform grammar: unterminated string", start)
            self.position += 1
            return _Token("string", "".join(value), start)
        if self._identifier_start(char):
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
        if char in simple:
            return _Token(simple[char], position=start)
        if char in "=!<>":
            if self.position < len(source) and source[self.position] == "=":
                self.position += 1
                return _Token(
                    {"=": "eq", "!": "ne", "<": "le", ">": "ge"}[char],
                    position=start,
                )
            if char == "<":
                return _Token("lt", position=start)
            if char == ">":
                return _Token("gt", position=start)
            if char == "=":
                raise _SyntaxFault(
                    "transform grammar: '=' is not an operator (did you mean '==')",
                    start,
                )
            raise _SyntaxFault(
                "transform grammar: '!' is not an operator (use 'not')", start
            )
        raise _SyntaxFault(f"transform grammar: unexpected character '{char}'", start)


class _Parser:
    def __init__(self, source: str, max_nodes: int) -> None:
        self.lexer = _Lexer(source)
        self.current = _Token("end")
        self.nodes = 0
        self.max_nodes = max_nodes

    def _advance(self) -> None:
        self.current = self.lexer.next()

    def _node(self) -> None:
        self.nodes += 1
        if self.nodes > self.max_nodes:
            raise _SyntaxFault(
                "transform grammar: expression exceeds the node ceiling "
                f"({self.max_nodes})",
                self.current.position,
            )

    def parse(self) -> None:
        self._advance()
        self._parse_or()
        if self.current.kind != "end":
            raise _SyntaxFault(
                "transform grammar: trailing input after the expression",
                self.current.position,
            )

    def _parse_or(self) -> None:
        self._parse_and()
        while self.current.kind == "identifier" and self.current.text == "or":
            self._advance()
            self._node()
            self._parse_and()

    def _parse_and(self) -> None:
        self._parse_not()
        while self.current.kind == "identifier" and self.current.text == "and":
            self._advance()
            self._node()
            self._parse_not()

    def _parse_not(self) -> None:
        if self.current.kind == "identifier" and self.current.text == "not":
            self._advance()
            self._node()
            self._parse_not()
            return
        self._parse_compare()

    def _parse_compare(self) -> None:
        self._parse_primary()
        if self.current.kind in _COMPARISONS:
            self._advance()
            self._node()
            self._parse_primary()

    def _parse_primary(self) -> None:
        if self.current.kind in {"number", "string"}:
            self._node()
            self._advance()
            return
        if self.current.kind == "left_paren":
            self._advance()
            self._parse_or()
            if self.current.kind != "right_paren":
                raise _SyntaxFault(
                    "transform grammar: expected ')'", self.current.position
                )
            self._advance()
            return
        if self.current.kind == "identifier":
            self._parse_identifier()
            return
        raise _SyntaxFault(
            "transform grammar: expected a value, path, or function call",
            self.current.position,
        )

    def _parse_identifier(self) -> None:
        name = self.current.text
        start = self.current.position
        if name.startswith("__"):
            raise _SyntaxFault(
                f"transform grammar: dunder name '{name}' is forbidden", start
            )
        if name in {"true", "false", "null"}:
            self._node()
            self._advance()
            return
        if name == "value":
            self._node()
            self._advance()
            while True:
                if self.current.kind == "dot":
                    self._advance()
                    if self.current.kind != "identifier":
                        raise _SyntaxFault(
                            "transform grammar: expected a field name after '.'",
                            self.current.position,
                        )
                    if self.current.text.startswith("__"):
                        raise _SyntaxFault(
                            "transform grammar: dunder path segment "
                            f"'{self.current.text}' is forbidden",
                            self.current.position,
                        )
                    self._advance()
                    continue
                if self.current.kind == "left_bracket":
                    self._advance()
                    if (
                        self.current.kind != "number"
                        or not self.current.integer
                        or self.current.number < 0
                    ):
                        raise _SyntaxFault(
                            "transform grammar: expected a non-negative integer index",
                            self.current.position,
                        )
                    self._advance()
                    if self.current.kind != "right_bracket":
                        raise _SyntaxFault(
                            "transform grammar: expected ']'", self.current.position
                        )
                    self._advance()
                    continue
                return
        if name not in _FUNCTIONS:
            raise _SyntaxFault(
                f"transform grammar: unknown name '{name}' (only 'value', "
                "literals, and the whitelisted functions are available)",
                start,
            )
        self._advance()
        if self.current.kind != "left_paren":
            raise _SyntaxFault(
                f"transform grammar: whitelisted function '{name}' must be called",
                self.current.position,
            )
        self._node()
        self._advance()
        if self.current.kind != "right_paren":
            while True:
                self._parse_or()
                if self.current.kind != "comma":
                    break
                self._advance()
        if self.current.kind != "right_paren":
            raise _SyntaxFault(
                f"transform grammar: expected ')' after the arguments of '{name}'",
                self.current.position,
            )
        self._advance()


def validate_transform_syntax(
    source: str, max_source_chars: int = 512, max_nodes: int = 64
) -> TransformSyntaxResult:
    """Recognize the safe grammar without evaluating the expression."""

    if not source:
        return TransformSyntaxResult(False, "transform grammar: empty expression")
    if len(source) > max_source_chars:
        return TransformSyntaxResult(
            False,
            "transform grammar: expression exceeds the source length bound "
            f"({max_source_chars})",
        )
    try:
        _Parser(source, max_nodes).parse()
    except _SyntaxFault as fault:
        return TransformSyntaxResult(False, fault.message, fault.position)
    return TransformSyntaxResult(True)
