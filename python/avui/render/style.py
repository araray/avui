"""Frozen backend-neutral render styles (AVUI-STY-001)."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, IntFlag


class ColorKind(str, Enum):
    DEFAULT = "default"
    NAMED = "named"
    INDEXED = "indexed"
    RGB = "rgb"


@dataclass(frozen=True, slots=True)
class Color:
    kind: ColorKind = ColorKind.DEFAULT
    index: int = 0
    red: int = 0
    green: int = 0
    blue: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.kind, ColorKind):
            raise ValueError("color kind must be a ColorKind")
        if any(
            type(value) is not int
            for value in (self.index, self.red, self.green, self.blue)
        ):
            raise ValueError("color indexes and channels must be integers")
        if not 0 <= self.index <= 255:
            raise ValueError("color index must be in range 0..255")
        for name, value in (
            ("red", self.red),
            ("green", self.green),
            ("blue", self.blue),
        ):
            if not 0 <= value <= 255:
                raise ValueError(f"{name} color channel must be in range 0..255")
        if self.kind is ColorKind.NAMED and self.index > 15:
            raise ValueError("named color index must be in range 0..15")

    @classmethod
    def default(cls) -> Color:
        return cls()

    @classmethod
    def named(cls, index: int) -> Color:
        return cls(ColorKind.NAMED, index=index)

    @classmethod
    def indexed(cls, index: int) -> Color:
        return cls(ColorKind.INDEXED, index=index)

    @classmethod
    def rgb(cls, red: int, green: int, blue: int) -> Color:
        return cls(ColorKind.RGB, red=red, green=green, blue=blue)


class Attr(IntFlag):
    NONE = 0
    BOLD = 1 << 0
    DIM = 1 << 1
    ITALIC = 1 << 2
    UNDERLINE = 1 << 3
    REVERSE = 1 << 4
    BLINK = 1 << 5
    STRIKE = 1 << 6


@dataclass(frozen=True, slots=True)
class Style:
    """Resolved frame style; ``None`` colors mean terminal default/inherit."""

    fg: Color | None = None
    bg: Color | None = None
    attrs: Attr = Attr.NONE

    def __post_init__(self) -> None:
        if self.fg is not None and not isinstance(self.fg, Color):
            raise TypeError("style foreground must be a Color or None")
        if self.bg is not None and not isinstance(self.bg, Color):
            raise TypeError("style background must be a Color or None")
        if not isinstance(self.attrs, Attr):
            raise TypeError("style attrs must be an Attr set")

    def merge(self, overlay: Style) -> Style:
        """Apply the field-wise AVUI style merge."""

        return Style(
            fg=overlay.fg if overlay.fg is not None else self.fg,
            bg=overlay.bg if overlay.bg is not None else self.bg,
            attrs=self.attrs | overlay.attrs,
        )
