"""Immutable ``avui.caps/v1`` capability profiles (AVUI-BCK-006)."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import Enum
import json
from typing import Any, Mapping, TypeVar

from avui.core import Size
from avui.errors import CapabilityError


class CapabilityProfileError(CapabilityError):
    pass


class ColorLevel(str, Enum):
    MONO = "mono"
    COLORS_8 = "8"
    COLORS_16 = "16"
    COLORS_256 = "256"
    TRUECOLOR = "truecolor"


class MouseMode(str, Enum):
    NONE = "none"
    X10 = "x10"
    SGR_1006 = "sgr1006"
    BUTTON_EVENT_1002 = "button-event-1002"
    ANY_MOTION_1003 = "any-motion-1003"
    PIXEL_1016 = "pixel-1016"


class KeyboardProtocol(str, Enum):
    LEGACY = "legacy"
    KITTY = "kitty"


class ClipboardMode(str, Enum):
    NONE = "none"
    OSC52 = "osc52"


class AmbiguousWidth(str, Enum):
    NARROW = "narrow"
    WIDE = "wide"


@dataclass(frozen=True, slots=True)
class PixelSize:
    """Window pixel geometry affirmed only by a parsed ``t`` report."""

    width: int
    height: int

    def __post_init__(self) -> None:
        for name, value in (("width", self.width), ("height", self.height)):
            if type(value) is not int or value <= 0:
                raise ValueError(f"pixel {name} must be a positive integer")


@dataclass(frozen=True, slots=True)
class SizeCapabilities:
    """In-band resize (DEC 2048) and pixel-geometry evidence (AVUI-BCK-018)."""

    in_band_resize: bool = False
    pixel_size: PixelSize | None = None

    def __post_init__(self) -> None:
        if type(self.in_band_resize) is not bool:
            raise TypeError("in_band_resize must be a boolean")
        if self.pixel_size is not None and not isinstance(
            self.pixel_size,
            PixelSize,
        ):
            raise TypeError("pixel_size must be a PixelSize or None")


@dataclass(frozen=True, slots=True)
class BackendInfo:
    name: str = ""
    version: str = ""


@dataclass(frozen=True, slots=True)
class TerminalInfo:
    term: str = ""
    program: str = ""
    profile: str = ""
    cache_key: str = ""


@dataclass(frozen=True, slots=True)
class ColorCapabilities:
    level: ColorLevel = ColorLevel.COLORS_8
    no_color: bool = False
    default_colors: bool = True


@dataclass(frozen=True, slots=True)
class AttributeCapabilities:
    bold: bool = True
    dim: bool = True
    italic: bool = False
    underline: bool = True
    reverse: bool = True
    blink: bool = False
    strike: bool = False


@dataclass(frozen=True, slots=True)
class UnicodeCapabilities:
    utf8: bool = False
    emoji_wide: bool = False
    ambiguous_width: AmbiguousWidth = AmbiguousWidth.NARROW


@dataclass(frozen=True, slots=True)
class InputCapabilities:
    mouse: MouseMode = MouseMode.NONE
    focus_events: bool = False
    bracketed_paste: bool = False
    keyboard_protocol: KeyboardProtocol = KeyboardProtocol.LEGACY


@dataclass(frozen=True, slots=True)
class OutputCapabilities:
    cursor_control: bool = True
    cursor_shape: bool = False
    title: bool = False
    hyperlinks: bool = False
    clipboard: ClipboardMode = ClipboardMode.NONE
    synchronized_output: bool = False


@dataclass(frozen=True, slots=True)
class DiscoveryInfo:
    sources: tuple[str, ...] = ()
    probes: tuple[str, ...] = ()
    probe_timeout_ms: int = 100

    def __post_init__(self) -> None:
        if self.probe_timeout_ms <= 0:
            raise ValueError("probe timeout must be positive")


EnumType = TypeVar("EnumType", bound=Enum)


def _mapping(value: Any, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise CapabilityProfileError(f"{name} must be an object")
    return value


def _string(value: Any, name: str) -> str:
    if not isinstance(value, str):
        raise CapabilityProfileError(f"{name} must be a string")
    return value


def _integer(value: Any, name: str) -> int:
    if type(value) is not int:
        raise CapabilityProfileError(f"{name} must be an integer")
    return value


def _boolean(value: Any, name: str) -> bool:
    if type(value) is not bool:
        raise CapabilityProfileError(f"{name} must be a boolean")
    return value


def _enum(kind: type[EnumType], value: Any, name: str) -> EnumType:
    spelling = _string(value, name)
    try:
        return kind(spelling)
    except ValueError as error:
        raise CapabilityProfileError(f"unknown {name} {spelling!r}") from error


def _strings(value: Any, name: str) -> tuple[str, ...]:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise CapabilityProfileError(f"{name} must be an array of strings")
    return tuple(value)


def _size_capabilities(value: Any) -> SizeCapabilities:
    """Optional for pre-BCK-018 documents; absent means unaffirmed."""

    root = _mapping(value, "size_capabilities")
    pixel = root.get("pixel_size")
    if pixel is None:
        pixel_size = None
    else:
        pixel = _mapping(pixel, "size_capabilities.pixel_size")
        pixel_size = PixelSize(
            _integer(pixel.get("width"), "size_capabilities.pixel_size.width"),
            _integer(pixel.get("height"), "size_capabilities.pixel_size.height"),
        )
    return SizeCapabilities(
        in_band_resize=_boolean(
            root.get("in_band_resize"),
            "size_capabilities.in_band_resize",
        ),
        pixel_size=pixel_size,
    )


@dataclass(frozen=True, slots=True)
class CapabilityProfile:
    SCHEMA = "avui.caps/v1"
    PROBE_TIMEOUT_MS = 100

    backend: BackendInfo = BackendInfo()
    terminal: TerminalInfo = TerminalInfo()
    size: Size = Size(80, 24)
    size_capabilities: SizeCapabilities = SizeCapabilities()
    color: ColorCapabilities = ColorCapabilities()
    attributes: AttributeCapabilities = AttributeCapabilities()
    unicode: UnicodeCapabilities = UnicodeCapabilities()
    input: InputCapabilities = InputCapabilities()
    output: OutputCapabilities = OutputCapabilities()
    discovery: DiscoveryInfo = DiscoveryInfo()

    def to_json(self) -> dict[str, Any]:
        return {
            "$schema": self.SCHEMA,
            "backend": asdict(self.backend),
            "terminal": asdict(self.terminal),
            "size": {"width": self.size.width, "height": self.size.height},
            "size_capabilities": {
                "in_band_resize": self.size_capabilities.in_band_resize,
                "pixel_size": (
                    None
                    if self.size_capabilities.pixel_size is None
                    else {
                        "width": self.size_capabilities.pixel_size.width,
                        "height": self.size_capabilities.pixel_size.height,
                    }
                ),
            },
            "color": {
                "level": self.color.level.value,
                "no_color": self.color.no_color,
                "default_colors": self.color.default_colors,
            },
            "attributes": asdict(self.attributes),
            "unicode": {
                "utf8": self.unicode.utf8,
                "emoji_wide": self.unicode.emoji_wide,
                "ambiguous_width": self.unicode.ambiguous_width.value,
            },
            "input": {
                "mouse": self.input.mouse.value,
                "focus_events": self.input.focus_events,
                "bracketed_paste": self.input.bracketed_paste,
                "keyboard_protocol": self.input.keyboard_protocol.value,
            },
            "output": {
                "cursor_control": self.output.cursor_control,
                "cursor_shape": self.output.cursor_shape,
                "title": self.output.title,
                "hyperlinks": self.output.hyperlinks,
                "clipboard": self.output.clipboard.value,
                "synchronized_output": self.output.synchronized_output,
            },
            "discovery": {
                "sources": list(self.discovery.sources),
                "probes": list(self.discovery.probes),
                "probe_timeout_ms": self.discovery.probe_timeout_ms,
            },
        }

    def serialize(self) -> str:
        return json.dumps(self.to_json(), sort_keys=True, separators=(",", ":"))

    @classmethod
    def from_json(cls, value: Any) -> CapabilityProfile:
        root = _mapping(value, "profile")
        if root.get("$schema") != cls.SCHEMA:
            raise CapabilityProfileError(f"schema must be '{cls.SCHEMA}'")
        backend = _mapping(root.get("backend"), "backend")
        terminal = _mapping(root.get("terminal"), "terminal")
        size = _mapping(root.get("size"), "size")
        size_capabilities_value = root.get("size_capabilities")
        color = _mapping(root.get("color"), "color")
        attributes = _mapping(root.get("attributes"), "attributes")
        unicode_caps = _mapping(root.get("unicode"), "unicode")
        input_caps = _mapping(root.get("input"), "input")
        output = _mapping(root.get("output"), "output")
        discovery = _mapping(root.get("discovery"), "discovery")
        try:
            return cls(
                backend=BackendInfo(
                    _string(backend.get("name"), "backend.name"),
                    _string(backend.get("version"), "backend.version"),
                ),
                terminal=TerminalInfo(
                    _string(terminal.get("term"), "terminal.term"),
                    _string(terminal.get("program"), "terminal.program"),
                    _string(terminal.get("profile"), "terminal.profile"),
                    _string(terminal.get("cache_key"), "terminal.cache_key"),
                ),
                size=Size(
                    _integer(size.get("width"), "size.width"),
                    _integer(size.get("height"), "size.height"),
                ),
                size_capabilities=(
                    SizeCapabilities()
                    if size_capabilities_value is None
                    else _size_capabilities(size_capabilities_value)
                ),
                color=ColorCapabilities(
                    _enum(ColorLevel, color.get("level"), "color.level"),
                    _boolean(color.get("no_color"), "color.no_color"),
                    _boolean(
                        color.get("default_colors"), "color.default_colors"
                    ),
                ),
                attributes=AttributeCapabilities(
                    *(
                        _boolean(attributes.get(name), f"attributes.{name}")
                        for name in (
                            "bold",
                            "dim",
                            "italic",
                            "underline",
                            "reverse",
                            "blink",
                            "strike",
                        )
                    )
                ),
                unicode=UnicodeCapabilities(
                    _boolean(unicode_caps.get("utf8"), "unicode.utf8"),
                    _boolean(
                        unicode_caps.get("emoji_wide"), "unicode.emoji_wide"
                    ),
                    _enum(
                        AmbiguousWidth,
                        unicode_caps.get("ambiguous_width"),
                        "unicode.ambiguous_width",
                    ),
                ),
                input=InputCapabilities(
                    _enum(MouseMode, input_caps.get("mouse"), "input.mouse"),
                    _boolean(
                        input_caps.get("focus_events"), "input.focus_events"
                    ),
                    _boolean(
                        input_caps.get("bracketed_paste"),
                        "input.bracketed_paste",
                    ),
                    _enum(
                        KeyboardProtocol,
                        input_caps.get("keyboard_protocol"),
                        "input.keyboard_protocol",
                    ),
                ),
                output=OutputCapabilities(
                    _boolean(
                        output.get("cursor_control"), "output.cursor_control"
                    ),
                    _boolean(output.get("cursor_shape"), "output.cursor_shape"),
                    _boolean(output.get("title"), "output.title"),
                    _boolean(output.get("hyperlinks"), "output.hyperlinks"),
                    _enum(
                        ClipboardMode,
                        output.get("clipboard"),
                        "output.clipboard",
                    ),
                    _boolean(
                        output.get("synchronized_output"),
                        "output.synchronized_output",
                    ),
                ),
                discovery=DiscoveryInfo(
                    _strings(discovery.get("sources"), "discovery.sources"),
                    _strings(discovery.get("probes"), "discovery.probes"),
                    _integer(
                        discovery.get("probe_timeout_ms"),
                        "discovery.probe_timeout_ms",
                    ),
                ),
            )
        except ValueError as error:
            if isinstance(error, CapabilityProfileError):
                raise
            raise CapabilityProfileError(str(error)) from error

    @classmethod
    def deserialize(cls, source: str) -> CapabilityProfile:
        try:
            value = json.loads(source)
        except json.JSONDecodeError as error:
            raise CapabilityProfileError(str(error)) from error
        return cls.from_json(value)
