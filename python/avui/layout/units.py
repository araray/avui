"""Bounded layout units and canonical parsing (AVUI-LAY-001)."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any

from avui._messages import Argument, translate
from avui.errors import ArgumentError, LayoutError

MAX_CELLS_VALUE = 1_000_000
MAX_PERCENT_VALUE = 10_000
MAX_FR_WEIGHT = 10_000


class UnitError(LayoutError):
    """A layout-unit grammar or value-range violation."""


class LengthKind(str, Enum):
    CELLS = "cells"
    PERCENT = "percent"
    FR = "fr"
    AUTO = "auto"
    FILL = "fill"
    MINMAX = "minmax"


class BoundUnit(str, Enum):
    CELLS = "cells"
    PERCENT = "percent"


def _checked(name: str, value: int, minimum: int, maximum: int) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise UnitError(
            translate(
                "layout.units.value_out_of_range",
                name=Argument.text(name),
                value=Argument.number(value),
                minimum=Argument.number(minimum),
                maximum=Argument.number(maximum),
            )
        )
    return value


@dataclass(frozen=True, slots=True)
class Bound:
    unit: BoundUnit = BoundUnit.CELLS
    value: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.unit, BoundUnit):
            raise ArgumentError(
                "layout bound unit must be a BoundUnit",
                parameter="unit",
                source="avui.layout.Bound",
            )
        limit = MAX_CELLS_VALUE if self.unit is BoundUnit.CELLS else MAX_PERCENT_VALUE
        _checked(f"{self.unit.value} bound", self.value, 0, limit)

    @classmethod
    def cells(cls, value: int) -> Bound:
        return cls(BoundUnit.CELLS, value)

    @classmethod
    def percent(cls, value: int) -> Bound:
        return cls(BoundUnit.PERCENT, value)

    def __str__(self) -> str:
        return f"{self.unit.value}({self.value})"


@dataclass(frozen=True, slots=True)
class Length:
    kind: LengthKind = LengthKind.CELLS
    value: int = 0
    inner_kind: LengthKind = LengthKind.AUTO
    inner_value: int = 0
    minimum: Bound = Bound()
    maximum: Bound = Bound()

    def __post_init__(self) -> None:
        if not isinstance(self.kind, LengthKind) or not isinstance(
            self.inner_kind, LengthKind
        ):
            raise ArgumentError(
                "layout length kinds must be LengthKind values",
                parameter="kind/inner_kind",
                source="avui.layout.Length",
            )
        if not isinstance(self.minimum, Bound) or not isinstance(self.maximum, Bound):
            raise ArgumentError(
                "minmax bounds must be Bound values",
                parameter="minimum/maximum",
                source="avui.layout.Length",
            )
        if self.kind is LengthKind.CELLS:
            _checked("cells", self.value, 0, MAX_CELLS_VALUE)
        elif self.kind is LengthKind.PERCENT:
            _checked("percent", self.value, 0, MAX_PERCENT_VALUE)
        elif self.kind is LengthKind.FR:
            _checked("fr weight", self.value, 1, MAX_FR_WEIGHT)
        elif self.kind in {LengthKind.AUTO, LengthKind.FILL}:
            if self.value != 0:
                raise UnitError(
                    translate(
                        "layout.units.no_numeric_value",
                        kind=Argument.text(self.kind.value),
                    )
                )
        elif self.kind is LengthKind.MINMAX:
            if self.inner_kind is LengthKind.MINMAX:
                raise UnitError(translate("layout.units.minmax_clamp"))
            _validate_inner(self.inner_kind, self.inner_value)
            if (
                self.minimum.unit is self.maximum.unit
                and self.minimum.value > self.maximum.value
            ):
                raise UnitError(translate("layout.units.minmax_order"))

    @classmethod
    def cells(cls, value: int) -> Length:
        return cls(LengthKind.CELLS, value)

    @classmethod
    def percent(cls, value: int) -> Length:
        return cls(LengthKind.PERCENT, value)

    @classmethod
    def fr(cls, weight: int) -> Length:
        return cls(LengthKind.FR, weight)

    @classmethod
    def auto(cls) -> Length:
        return cls(LengthKind.AUTO)

    @classmethod
    def fill(cls) -> Length:
        return cls(LengthKind.FILL)

    @classmethod
    def minmax(cls, inner: Length, minimum: Bound, maximum: Bound) -> Length:
        if not isinstance(inner, Length):
            raise ArgumentError(
                "minmax inner value must be a Length",
                parameter="inner",
                source="avui.layout.Length.minmax",
            )
        if inner.kind is LengthKind.MINMAX:
            raise UnitError(translate("layout.units.minmax_clamp"))
        return cls(
            LengthKind.MINMAX,
            inner_kind=inner.kind,
            inner_value=inner.value,
            minimum=minimum,
            maximum=maximum,
        )

    @property
    def effective_kind(self) -> LengthKind:
        return self.inner_kind if self.kind is LengthKind.MINMAX else self.kind

    @property
    def effective_value(self) -> int:
        return self.inner_value if self.kind is LengthKind.MINMAX else self.value

    def __str__(self) -> str:
        if self.kind is LengthKind.MINMAX:
            inner = _spell(self.inner_kind, self.inner_value)
            return f"minmax({inner}, {self.minimum}, {self.maximum})"
        return _spell(self.kind, self.value)


def _validate_inner(kind: LengthKind, value: int) -> None:
    if kind is LengthKind.CELLS:
        _checked("cells", value, 0, MAX_CELLS_VALUE)
    elif kind is LengthKind.PERCENT:
        _checked("percent", value, 0, MAX_PERCENT_VALUE)
    elif kind is LengthKind.FR:
        _checked("fr weight", value, 1, MAX_FR_WEIGHT)
    elif kind in {LengthKind.AUTO, LengthKind.FILL}:
        if value != 0:
            raise UnitError(
                translate(
                    "layout.units.no_numeric_value", kind=Argument.text(kind.value)
                )
            )
    else:
        raise UnitError(translate("layout.units.minmax_nest"))


def _spell(kind: LengthKind, value: int) -> str:
    if kind is LengthKind.FR and value == 1:
        return "*"
    if kind in {LengthKind.AUTO, LengthKind.FILL}:
        return kind.value
    return f"{kind.value}({value})"


class _Parser:
    def __init__(self, text: str) -> None:
        self.text = text
        self.position = 0

    def error(self, hint: str) -> UnitError:
        return UnitError(
            translate(
                "layout.units.invalid_length",
                text=Argument.text(self.text),
                position=Argument.number(self.position),
                reason=Argument.text(hint),
            )
        )

    def skip_space(self) -> None:
        while self.position < len(self.text) and self.text[self.position] in " \t":
            self.position += 1

    def consume(self, spelling: str) -> bool:
        if self.text.startswith(spelling, self.position):
            self.position += len(spelling)
            return True
        return False

    def integer(self) -> int:
        if self.position < len(self.text) and self.text[self.position] == "+":
            self.position += 1
        start = self.position
        while self.position < len(self.text) and "0" <= self.text[self.position] <= "9":
            self.position += 1
        if self.position == start:
            raise self.error(translate("layout.units.reason.expected_integer"))
        value = int(self.text[start : self.position])
        if value > 2_000_000_000:
            raise self.error(translate("layout.units.reason.integer_out_of_range"))
        return value

    def expect(self, character: str, context: str) -> None:
        self.skip_space()
        if self.position >= len(self.text) or self.text[self.position] != character:
            raise self.error(
                translate(
                    "layout.units.reason.expected_character",
                    character=Argument.text(repr(character)),
                    context=Argument.text(context),
                )
            )
        self.position += 1

    def bound(self) -> Bound:
        self.skip_space()
        if self.consume("cells("):
            value = self.integer()
            self.expect(")", "closing cells bound")
            return Bound.cells(value)
        if self.consume("percent("):
            value = self.integer()
            self.expect(")", "closing percent bound")
            return Bound.percent(value)
        raise self.error(translate("layout.units.reason.expected_bound"))

    def length(self, depth: int = 0) -> Length:
        self.skip_space()
        if self.consume("cells("):
            value = self.integer()
            self.expect(")", "closing cells()")
            return Length.cells(value)
        if self.consume("percent("):
            value = self.integer()
            self.expect(")", "closing percent()")
            return Length.percent(value)
        if self.consume("fr("):
            value = self.integer()
            self.expect(")", "closing fr()")
            return Length.fr(value)
        if self.consume("*"):
            if self.position < len(self.text) and (
                self.text[self.position].isdigit() or self.text[self.position] in "()"
            ):
                raise self.error(translate("layout.units.reason.star_shorthand"))
            return Length.fr(1)
        if self.consume("auto"):
            return Length.auto()
        if self.consume("fill"):
            return Length.fill()
        if self.consume("minmax("):
            if depth:
                raise self.error(translate("layout.units.minmax_nest"))
            inner = self.length(1)
            self.expect(",", "between minmax inner unit and minimum")
            minimum = self.bound()
            self.expect(",", "between minmax bounds")
            maximum = self.bound()
            self.expect(")", "closing minmax()")
            return Length.minmax(inner, minimum, maximum)
        raise self.error(translate("layout.units.reason.expected_unit"))


def parse_length(text: str) -> Length:
    if not isinstance(text, str):
        raise ArgumentError(
            "layout length spelling must be a string",
            parameter="text",
            source="avui.layout.parse_length",
        )
    parser = _Parser(text)
    parser.skip_space()
    if parser.position == len(text):
        raise UnitError(translate("layout.units.empty_spelling"))
    result = parser.length()
    parser.skip_space()
    if parser.position != len(text):
        raise parser.error(translate("layout.units.trailing_characters"))
    return result


def resolve_bound(bound: Bound, available: int) -> int:
    if not isinstance(bound, Bound) or type(available) is not int:
        raise ArgumentError(
            "resolve_bound requires a Bound and integer extent",
            parameter="bound/available",
            source="avui.layout.resolve_bound",
        )
    extent = max(available, 0)
    return bound.value if bound.unit is BoundUnit.CELLS else bound.value * extent // 100


def resolve_absolute(length: Length, available: int) -> int:
    if not isinstance(length, Length) or type(available) is not int:
        raise ArgumentError(
            "resolve_absolute requires a Length and integer extent",
            parameter="length/available",
            source="avui.layout.resolve_absolute",
        )
    kind = length.effective_kind
    if kind is LengthKind.CELLS:
        value = length.effective_value
    elif kind is LengthKind.PERCENT:
        value = length.effective_value * max(available, 0) // 100
    else:
        raise UnitError(
            translate(
                "layout.units.no_standalone_resolution",
                length=Argument.text(str(length)),
            )
        )
    if length.kind is LengthKind.MINMAX:
        minimum = resolve_bound(length.minimum, available)
        maximum = resolve_bound(length.maximum, available)
        value = min(max(value, minimum), maximum)
    return max(value, 0)


def length_to_json(length: Length) -> str:
    if not isinstance(length, Length):
        raise ArgumentError(
            "length_to_json requires a Length",
            parameter="length",
            source="avui.layout.length_to_json",
        )
    return str(length)


def length_from_json(value: Any) -> Length:
    if not isinstance(value, str):
        raise UnitError(translate("layout.units.json_spelling_required"))
    return parse_length(value)
