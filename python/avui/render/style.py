"""Frozen backend-neutral render styles (AVUI-STY-001)."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, IntFlag
import math
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from avui.backend.capabilities import ColorLevel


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
    UNDERLINE_DOUBLE = 1 << 7
    CONCEAL = 1 << 8


@dataclass(frozen=True, slots=True)
class Hyperlink:
    """One OSC 8 hyperlink attribute (AVUI-REN-002, Schema 5.2).

    ``uri`` is the target the terminal opens around a hyperlink-marked
    run; ``id`` is the optional stable identity parameter terminals use
    to deduplicate consecutive opens. The URI itself travels per cell
    (``Cell.link``); the id rides the run style.
    """

    uri: str
    id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.uri, str) or not self.uri:
            raise TypeError("hyperlink uri must be a non-empty string")
        if self.id is not None and not isinstance(self.id, str):
            raise TypeError("hyperlink id must be a string or None")


@dataclass(frozen=True, slots=True)
class Style:
    """Resolved frame style; ``None`` colors mean terminal default/inherit."""

    fg: Color | None = None
    bg: Color | None = None
    attrs: Attr = Attr.NONE
    link: Hyperlink | None = None

    def __post_init__(self) -> None:
        if self.fg is not None and not isinstance(self.fg, Color):
            raise TypeError("style foreground must be a Color or None")
        if self.bg is not None and not isinstance(self.bg, Color):
            raise TypeError("style background must be a Color or None")
        if not isinstance(self.attrs, Attr):
            raise TypeError("style attrs must be an Attr set")
        if self.link is not None and not isinstance(self.link, Hyperlink):
            raise TypeError("style link must be a Hyperlink or None")

    def merge(self, overlay: Style) -> Style:
        """Apply the field-wise AVUI style merge."""

        return Style(
            fg=overlay.fg if overlay.fg is not None else self.fg,
            bg=overlay.bg if overlay.bg is not None else self.bg,
            attrs=self.attrs | overlay.attrs,
            link=overlay.link if overlay.link is not None else self.link,
        )


_SYSTEM_16 = (
    (0, 0, 0),
    (205, 0, 0),
    (0, 205, 0),
    (205, 205, 0),
    (0, 0, 238),
    (205, 0, 205),
    (0, 205, 205),
    (229, 229, 229),
    (127, 127, 127),
    (255, 0, 0),
    (0, 255, 0),
    (255, 255, 0),
    (92, 92, 255),
    (255, 0, 255),
    (0, 255, 255),
    (255, 255, 255),
)
_CUBE_LEVELS = (0, 95, 135, 175, 215, 255)


def xterm_256_rgb(index: int) -> tuple[int, int, int]:
    if type(index) is not int or not 0 <= index <= 255:
        raise ValueError("xterm palette index must be in range 0..255")
    if index < 16:
        return _SYSTEM_16[index]
    if index < 232:
        offset = index - 16
        return (
            _CUBE_LEVELS[offset // 36],
            _CUBE_LEVELS[(offset // 6) % 6],
            _CUBE_LEVELS[offset % 6],
        )
    value = 8 + 10 * (index - 232)
    return value, value, value


def _rgb_to_lab(red: int, green: int, blue: int) -> tuple[float, float, float]:
    def linear(channel: int) -> float:
        value = channel / 255.0
        return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4

    r, g, b = linear(red), linear(green), linear(blue)
    x = (r * 0.4124 + g * 0.3576 + b * 0.1805) * 100.0
    y = (r * 0.2126 + g * 0.7152 + b * 0.0722) * 100.0
    z = (r * 0.0193 + g * 0.1192 + b * 0.9505) * 100.0

    def transform(value: float) -> float:
        return (
            math.pow(value, 1.0 / 3.0)
            if value > 0.008856
            else 7.787 * value + 16.0 / 116.0
        )

    fx = transform(x / 95.047)
    fy = transform(y / 100.0)
    fz = transform(z / 108.883)
    return 116.0 * fy - 16.0, 500.0 * (fx - fy), 200.0 * (fy - fz)


def _cie76_squared(
    first: tuple[float, float, float],
    second: tuple[float, float, float],
) -> float:
    return sum((left - right) ** 2 for left, right in zip(first, second, strict=True))


def _nearest_system(red: int, green: int, blue: int, count: int) -> int:
    target = _rgb_to_lab(red, green, blue)
    return min(
        range(count),
        key=lambda index: _cie76_squared(target, _rgb_to_lab(*_SYSTEM_16[index])),
    )


def nearest_xterm_256(red: int, green: int, blue: int) -> int:
    Color.rgb(red, green, blue)  # shared channel validation
    target = _rgb_to_lab(red, green, blue)
    return min(
        range(16, 256),
        key=lambda index: _cie76_squared(target, _rgb_to_lab(*xterm_256_rgb(index))),
    )


def nearest_system_16(red: int, green: int, blue: int) -> int:
    Color.rgb(red, green, blue)
    return _nearest_system(red, green, blue, 16)


def _color_level_spelling(level: ColorLevel) -> str:
    spelling = getattr(level, "value", None)
    if not isinstance(spelling, str) or spelling not in {
        "mono",
        "8",
        "16",
        "256",
        "truecolor",
    }:
        raise TypeError("level must be a backend ColorLevel")
    return spelling


def degrade_color(color: Color, level: ColorLevel) -> Color:
    """Degrade one color along the fixed AVUI capability ladder."""

    if not isinstance(color, Color):
        raise TypeError("degrade_color requires a Color")
    spelling = _color_level_spelling(level)
    if spelling == "truecolor":
        return color
    if spelling == "256":
        return (
            Color.indexed(nearest_xterm_256(color.red, color.green, color.blue))
            if color.kind is ColorKind.RGB
            else color
        )
    if spelling in {"16", "8"}:
        count = 16 if spelling == "16" else 8
        if color.kind is ColorKind.DEFAULT:
            return color
        if color.kind is ColorKind.NAMED:
            return Color.named(color.index if color.index < count else color.index - 8)
        if color.kind is ColorKind.INDEXED:
            if color.index < count:
                return Color.named(color.index)
            red, green, blue = xterm_256_rgb(color.index)
        else:
            red, green, blue = color.red, color.green, color.blue
        return Color.named(_nearest_system(red, green, blue, count))
    if spelling == "mono":
        return Color.default()
    raise AssertionError("unreachable color capability level")


def degrade_style(style: Style, level: ColorLevel) -> Style:
    if not isinstance(style, Style):
        raise TypeError("degrade_style requires a Style")
    spelling = _color_level_spelling(level)
    if spelling == "mono":
        # Colors drop; attributes and the hyperlink attribute survive
        # (AVUI-STY-004: the ladder degrades colors, never structure).
        return Style(attrs=style.attrs, link=style.link)
    fg = degrade_color(style.fg, level) if style.fg is not None else None
    bg = degrade_color(style.bg, level) if style.bg is not None else None
    # Keep selection backgrounds when a palette collapses distinct colors.
    # Intentional solid fills and terminal defaults must stay untouched.
    if (
        fg is not None
        and fg == bg
        and style.fg != style.bg
        and spelling != "truecolor"
        and fg.kind is not ColorKind.DEFAULT
    ):
        lightness = _rgb_to_lab(*xterm_256_rgb(fg.index))[0]
        white = 7 if spelling == "8" else 15
        fg = Color.named(0 if lightness >= 50 else white)
    return Style(fg=fg, bg=bg, attrs=style.attrs, link=style.link)


def degrade_attrs(attrs: Attr, *, double_underline_supported: bool) -> Attr:
    """Degrade an attribute set against underline capability (AVUI-STY-008).

    Terminals without SGR 21 render ``UNDERLINE_DOUBLE`` as plain
    ``UNDERLINE`` (bit swap). ``CONCEAL`` never degrades: masking the
    glyphs is a widget/render-side discipline, so the attribute survives
    every capability level.
    """

    if not isinstance(attrs, Attr):
        raise TypeError("degrade_attrs requires an Attr set")
    if type(double_underline_supported) is not bool:
        raise TypeError("double_underline_supported must be a bool")
    if double_underline_supported or not attrs & Attr.UNDERLINE_DOUBLE:
        return attrs
    return (attrs & ~Attr.UNDERLINE_DOUBLE) | Attr.UNDERLINE
