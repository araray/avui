"""Layered terminal capability discovery shared by native backends."""

from __future__ import annotations

import warnings
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path

from avui.core import Size

from .capabilities import (
    AmbiguousWidth,
    BackendInfo,
    CapabilityProfile,
    ClipboardMode,
    ColorCapabilities,
    ColorLevel,
    DiscoveryInfo,
    InputCapabilities,
    KeyboardProtocol,
    MouseMode,
    PixelSize,
    SizeCapabilities,
    TerminalInfo,
    UnicodeCapabilities,
)


_PROBE_NAMES = (
    "da1",
    "xtversion",
    "width",
    "kitty-keyboard",
    "modes",
)
_MAX_TERMINAL_PROGRAM_BYTES = 256

# The reserved color-level channel (AVUI-BCK-021); the spellings mirror
# the application `--colors` vocabulary exactly.
AVUI_COLORS = "AVUI_COLORS"
_AVUI_COLORS_ECHO_BYTES = 32


class AvuiColorsWarning(UserWarning):
    """One bounded diagnostic for an invalid AVUI_COLORS spelling."""


_COLOR_LEVEL_SPELLINGS = {
    spelling.value: spelling
    for spelling in (
        ColorLevel.MONO,
        ColorLevel.COLORS_8,
        ColorLevel.COLORS_16,
        ColorLevel.COLORS_256,
        ColorLevel.TRUECOLOR,
    )
}


def parse_avui_colors(value: str) -> ColorLevel | None:
    """Map one AVUI_COLORS spelling to its level; None when unrecognized."""

    if not isinstance(value, str):
        raise TypeError("AVUI_COLORS value must be a string")
    return _COLOR_LEVEL_SPELLINGS.get(value)


def _bounded_avui_colors_echo(value: str) -> str:
    encoded = value.encode("utf-8", "ignore")[:_AVUI_COLORS_ECHO_BYTES]
    return encoded.decode("utf-8", "ignore")


def _optional_bool(value: bool | None, name: str) -> None:
    if value is not None and type(value) is not bool:
        raise TypeError(f"{name} must be a boolean or None")


@dataclass(frozen=True, slots=True)
class TerminfoHints:
    """Typed terminfo observations; no curses values escape this record."""

    available: bool = False
    colors: int | None = None
    truecolor: bool | None = None
    cursor_control: bool | None = None
    cursor_shape: bool | None = None
    bold: bool | None = None
    dim: bool | None = None
    italic: bool | None = None
    underline: bool | None = None
    reverse: bool | None = None
    blink: bool | None = None
    strike: bool | None = None
    title: bool | None = None
    mouse: bool | None = None
    mouse_mode: MouseMode | None = None
    focus_events: bool | None = None
    bracketed_paste: bool | None = None
    keyboard_protocol: KeyboardProtocol | None = None
    hyperlinks: bool | None = None
    synchronized_output: bool | None = None
    utf8: bool | None = None
    emoji_wide: bool | None = None

    def __post_init__(self) -> None:
        if type(self.available) is not bool:
            raise TypeError("available must be a boolean")
        if self.colors is not None and type(self.colors) is not int:
            raise TypeError("colors must be an integer or None")
        for name in (
            "truecolor",
            "cursor_control",
            "cursor_shape",
            "bold",
            "dim",
            "italic",
            "underline",
            "reverse",
            "blink",
            "strike",
            "title",
            "mouse",
            "focus_events",
            "bracketed_paste",
            "hyperlinks",
            "synchronized_output",
            "utf8",
            "emoji_wide",
        ):
            _optional_bool(getattr(self, name), name)
        if self.mouse_mode is not None and not isinstance(
            self.mouse_mode, MouseMode
        ):
            raise TypeError("mouse_mode must be a MouseMode or None")
        if self.keyboard_protocol is not None and not isinstance(
            self.keyboard_protocol, KeyboardProtocol
        ):
            raise TypeError(
                "keyboard_protocol must be a KeyboardProtocol or None"
            )


@dataclass(frozen=True, slots=True)
class ActiveProbeResults:
    """Completed, bounded active-probe evidence or a cached equivalent."""

    enabled: bool = False
    cached: bool = False
    completed: tuple[str, ...] = ()
    cursor_control: bool | None = None
    emoji_wide: bool | None = None
    ambiguous_width: AmbiguousWidth | None = None
    keyboard_protocol: KeyboardProtocol | None = None
    synchronized_output: bool | None = None
    hyperlinks: bool | None = None
    clipboard: bool | None = None
    terminal_program: str | None = None
    in_band_resize: bool | None = None
    pixel_size: PixelSize | None = None

    def __post_init__(self) -> None:
        if type(self.enabled) is not bool or type(self.cached) is not bool:
            raise TypeError("probe enabled/cached flags must be booleans")
        if not isinstance(self.completed, tuple) or any(
            not isinstance(name, str) for name in self.completed
        ):
            raise TypeError("completed probes must be a tuple of strings")
        indexes = []
        for name in self.completed:
            if name not in _PROBE_NAMES:
                raise ValueError(f"unknown completed probe {name!r}")
            indexes.append(_PROBE_NAMES.index(name))
        if indexes != sorted(set(indexes)):
            raise ValueError("completed probes must be unique and ordered")
        for name in (
            "cursor_control",
            "emoji_wide",
            "synchronized_output",
            "hyperlinks",
            "clipboard",
            "in_band_resize",
        ):
            _optional_bool(getattr(self, name), name)
        if self.pixel_size is not None and not isinstance(
            self.pixel_size,
            PixelSize,
        ):
            raise TypeError("pixel_size must be a PixelSize or None")
        if self.ambiguous_width is not None and not isinstance(
            self.ambiguous_width, AmbiguousWidth
        ):
            raise TypeError("ambiguous_width must be an AmbiguousWidth or None")
        if self.keyboard_protocol is not None and not isinstance(
            self.keyboard_protocol, KeyboardProtocol
        ):
            raise TypeError(
                "keyboard_protocol must be a KeyboardProtocol or None"
            )
        if self.terminal_program is not None:
            if not isinstance(self.terminal_program, str):
                raise TypeError("terminal_program must be a string or None")
            encoded = self.terminal_program.encode("utf-8")
            if (
                not encoded
                or len(encoded) > _MAX_TERMINAL_PROGRAM_BYTES
                or any(byte < 0x20 or byte > 0x7E for byte in encoded)
            ):
                raise ValueError("terminal_program must be bounded printable ASCII")


@dataclass(frozen=True, slots=True)
class DiscoveryOptions:
    """Bounded discovery policy supplied to a concrete terminal transport."""

    color_level_override: ColorLevel | None = None
    probe_results: ActiveProbeResults = ActiveProbeResults()
    enable_active_probes: bool = False
    enable_probe_cache: bool = True
    probe_cache_path: Path | None = None
    probe_timeout_ms: int = CapabilityProfile.PROBE_TIMEOUT_MS

    def __post_init__(self) -> None:
        if self.color_level_override is not None and not isinstance(
            self.color_level_override, ColorLevel
        ):
            raise TypeError("color_level_override must be a ColorLevel or None")
        if not isinstance(self.probe_results, ActiveProbeResults):
            raise TypeError("probe_results must be ActiveProbeResults")
        if type(self.enable_active_probes) is not bool:
            raise TypeError("enable_active_probes must be a boolean")
        if type(self.enable_probe_cache) is not bool:
            raise TypeError("enable_probe_cache must be a boolean")
        if self.probe_cache_path is not None and not isinstance(
            self.probe_cache_path, Path
        ):
            raise TypeError("probe_cache_path must be a pathlib.Path or None")
        if type(self.probe_timeout_ms) is not int or self.probe_timeout_ms <= 0:
            raise ValueError("probe_timeout_ms must be a positive integer")
        if self.probe_timeout_ms > CapabilityProfile.PROBE_TIMEOUT_MS:
            raise ValueError(
                "probe_timeout_ms must not exceed "
                f"{CapabilityProfile.PROBE_TIMEOUT_MS}"
            )


def _locale_is_utf8(value: str) -> bool:
    folded = value.lower().replace("-", "")
    return "utf8" in folded


def _color_level_from_count(colors: int) -> ColorLevel:
    if colors <= 0:
        return ColorLevel.MONO
    if colors <= 8:
        return ColorLevel.COLORS_8
    if colors <= 16:
        return ColorLevel.COLORS_16
    if colors <= 256:
        return ColorLevel.COLORS_256
    return ColorLevel.TRUECOLOR


def apply_bundled_profile(
    profile: CapabilityProfile,
    term: str,
) -> tuple[CapabilityProfile, str | None]:
    """Apply the conservative bundled terminal profile database."""

    if not isinstance(profile, CapabilityProfile):
        raise TypeError("profile must be a CapabilityProfile")
    if not isinstance(term, str):
        raise TypeError("term must be a string")
    if not term:
        return profile, None
    if term == "dumb":
        return (
            replace(
                profile,
                color=replace(profile.color, level=ColorLevel.MONO),
                output=replace(
                    profile.output,
                    cursor_control=False,
                    title=False,
                ),
            ),
            "dumb",
        )

    known = False
    color = profile.color
    attributes = profile.attributes
    input_caps = profile.input
    output = profile.output
    size_caps = profile.size_capabilities
    if term.startswith(("xterm-256color", "screen-256color", "tmux-256color")):
        known = True
        color = replace(color, level=ColorLevel.COLORS_256)
        attributes = replace(attributes, italic=True, strike=True)
        output = replace(output, cursor_shape=True, title=True)
        input_caps = replace(
            input_caps,
            mouse=MouseMode.SGR_1006,
            focus_events=True,
            bracketed_paste=True,
        )
    elif term.startswith(("xterm", "rxvt")):
        known = True
        color = replace(color, level=ColorLevel.COLORS_8)
        output = replace(output, title=True)
        input_caps = replace(
            input_caps,
            mouse=MouseMode.X10,
            bracketed_paste=True,
        )
    elif term == "linux":
        known = True
        color = replace(color, level=ColorLevel.COLORS_8)
        output = replace(output, cursor_shape=False)
    elif term.startswith(("vt100", "vt220")):
        known = True
        color = replace(color, level=ColorLevel.MONO)
        output = replace(output, cursor_shape=False)
    if not known:
        return profile, None
    if term.startswith(("screen", "tmux")):
        output = replace(
            output,
            synchronized_output=False,
            clipboard=ClipboardMode.NONE,
        )
        # Multiplexer terminals swallow in-band resize reports (BCK-018); the
        # profile stamp keeps the ?2048 enable off regardless of probe
        # evidence arriving through the pane.
        size_caps = replace(size_caps, in_band_resize=False, pixel_size=None)
    return (
        replace(
            profile,
            color=color,
            attributes=attributes,
            input=input_caps,
            output=output,
            size_capabilities=size_caps,
        ),
        term,
    )


def discover_profile(
    *,
    environment: Mapping[str, str],
    terminfo: TerminfoHints,
    probes: ActiveProbeResults,
    size: Size,
    backend_name: str,
    backend_version: str,
    platform_source: str = "terminfo",
    terminal_cache_key: str = "",
    options: DiscoveryOptions = DiscoveryOptions(),
) -> CapabilityProfile:
    """Merge capability evidence in the normative deterministic order."""

    if not isinstance(environment, Mapping) or any(
        not isinstance(key, str) or not isinstance(value, str)
        for key, value in environment.items()
    ):
        raise TypeError("environment must map strings to strings")
    if not isinstance(terminfo, TerminfoHints):
        raise TypeError("terminfo must be TerminfoHints")
    if not isinstance(probes, ActiveProbeResults):
        raise TypeError("probes must be ActiveProbeResults")
    if not isinstance(size, Size):
        raise TypeError("size must be a Size")
    if not all(
        isinstance(value, str) and value
        for value in (backend_name, backend_version, platform_source)
    ):
        raise ValueError("backend identity and platform source must be non-empty")
    if not isinstance(terminal_cache_key, str):
        raise TypeError("terminal_cache_key must be a string")
    if not isinstance(options, DiscoveryOptions):
        raise TypeError("options must be DiscoveryOptions")

    term = environment.get("TERM", "")
    profile = CapabilityProfile(
        backend=BackendInfo(backend_name, backend_version),
        terminal=TerminalInfo(
            term=term,
            cache_key=term or terminal_cache_key,
        ),
        size=size,
        discovery=DiscoveryInfo(probe_timeout_ms=options.probe_timeout_ms),
    )
    profile, applied_name = apply_bundled_profile(profile, term)
    if applied_name is not None:
        profile = replace(
            profile,
            terminal=replace(profile.terminal, profile=applied_name),
        )

    if terminfo.available:
        color = profile.color
        attributes = profile.attributes
        unicode_caps = profile.unicode
        input_caps = profile.input
        output = profile.output
        if terminfo.colors is not None:
            color = replace(color, level=_color_level_from_count(terminfo.colors))
        if terminfo.truecolor is True:
            color = replace(color, level=ColorLevel.TRUECOLOR)
        attribute_values = {
            name: value
            for name, value in (
                ("bold", terminfo.bold),
                ("dim", terminfo.dim),
                ("italic", terminfo.italic),
                ("underline", terminfo.underline),
                ("reverse", terminfo.reverse),
                ("blink", terminfo.blink),
                ("strike", terminfo.strike),
            )
            if value is not None
        }
        if attribute_values:
            attributes = replace(attributes, **attribute_values)
        if terminfo.cursor_control is not None:
            output = replace(output, cursor_control=terminfo.cursor_control)
        if terminfo.cursor_shape is not None:
            output = replace(output, cursor_shape=terminfo.cursor_shape)
        if terminfo.title is not None:
            output = replace(output, title=terminfo.title)
        if terminfo.hyperlinks is not None:
            output = replace(output, hyperlinks=terminfo.hyperlinks)
        if terminfo.synchronized_output is not None:
            output = replace(
                output,
                synchronized_output=terminfo.synchronized_output,
            )
        if terminfo.mouse_mode is not None:
            input_caps = replace(input_caps, mouse=terminfo.mouse_mode)
        elif terminfo.mouse is False:
            input_caps = replace(input_caps, mouse=MouseMode.NONE)
        elif terminfo.mouse is True and input_caps.mouse is MouseMode.NONE:
            input_caps = replace(input_caps, mouse=MouseMode.X10)
        if terminfo.focus_events is not None:
            input_caps = replace(
                input_caps,
                focus_events=terminfo.focus_events,
            )
        if terminfo.bracketed_paste is not None:
            input_caps = replace(
                input_caps,
                bracketed_paste=terminfo.bracketed_paste,
            )
        if terminfo.keyboard_protocol is not None:
            input_caps = replace(
                input_caps,
                keyboard_protocol=terminfo.keyboard_protocol,
            )
        if terminfo.utf8 is not None:
            unicode_caps = replace(unicode_caps, utf8=terminfo.utf8)
        if terminfo.emoji_wide is not None:
            unicode_caps = replace(
                unicode_caps,
                emoji_wide=terminfo.emoji_wide,
            )
        profile = replace(
            profile,
            color=color,
            attributes=attributes,
            unicode=unicode_caps,
            input=input_caps,
            output=output,
        )

    environment_contributed = False
    colorterm = environment.get("COLORTERM")
    if colorterm in ("truecolor", "24bit"):
        profile = replace(
            profile,
            color=replace(profile.color, level=ColorLevel.TRUECOLOR),
        )
        environment_contributed = True
    if "TERM_PROGRAM" in environment:
        profile = replace(
            profile,
            terminal=replace(
                profile.terminal,
                program=environment["TERM_PROGRAM"],
            ),
        )
        environment_contributed = True
    locale_name = environment.get("LC_ALL") or environment.get("LANG")
    if locale_name is not None:
        utf8 = _locale_is_utf8(locale_name)
        profile = replace(
            profile,
            unicode=UnicodeCapabilities(
                utf8=utf8,
                emoji_wide=utf8,
                ambiguous_width=profile.unicode.ambiguous_width,
            ),
        )
        environment_contributed = True
    forced_color = environment.get("CLICOLOR_FORCE") not in (None, "", "0")
    color_before_no_color = profile.color
    if "NO_COLOR" in environment:
        profile = replace(
            profile,
            color=replace(
                profile.color,
                level=ColorLevel.MONO,
                no_color=True,
            ),
        )
        environment_contributed = True
    if forced_color:
        # CLICOLOR_FORCE forces color past NO_COLOR (AVUI-STY-004); the
        # level stays what the terminal signals derived above, elevated to
        # the base ANSI set when those signals were themselves monochrome.
        forced_level = color_before_no_color.level
        if forced_level is ColorLevel.MONO:
            forced_level = ColorLevel.COLORS_16
        profile = replace(
            profile,
            color=replace(
                profile.color,
                level=forced_level,
                no_color=False,
            ),
        )
        environment_contributed = True

    if probes.enabled or probes.cached:
        output = profile.output
        unicode_caps = profile.unicode
        input_caps = profile.input
        size_caps = profile.size_capabilities
        if probes.cursor_control is not None:
            output = replace(output, cursor_control=probes.cursor_control)
        if probes.emoji_wide is not None:
            unicode_caps = replace(unicode_caps, emoji_wide=probes.emoji_wide)
        if probes.ambiguous_width is not None:
            unicode_caps = replace(
                unicode_caps,
                ambiguous_width=probes.ambiguous_width,
            )
        if probes.keyboard_protocol is not None:
            input_caps = replace(
                input_caps,
                keyboard_protocol=probes.keyboard_protocol,
            )
        if probes.synchronized_output is not None:
            output = replace(
                output,
                synchronized_output=probes.synchronized_output,
            )
        if probes.hyperlinks is not None:
            output = replace(output, hyperlinks=probes.hyperlinks)
        if probes.clipboard is not None and not term.startswith(
            ("screen", "tmux")
        ):
            # BCK-020: OSC52 clipboard is probe-affirmed only, and the
            # multiplexer stamp stays authoritative (the BCK-018 rule);
            # the config gate in AnsiVtBackend.initialize keeps it off
            # unless the application opts in.
            output = replace(
                output,
                clipboard=(
                    ClipboardMode.OSC52
                    if probes.clipboard
                    else ClipboardMode.NONE
                ),
            )
        if term.startswith(("screen", "tmux")):
            # The multiplexer stamp is authoritative: a pane can forward
            # replies the outer terminal generated without ever delivering
            # an in-band report (BCK-018).
            size_caps = replace(size_caps, in_band_resize=False, pixel_size=None)
        else:
            if probes.in_band_resize is not None:
                size_caps = replace(
                    size_caps,
                    in_band_resize=probes.in_band_resize,
                )
            if probes.pixel_size is not None:
                size_caps = replace(size_caps, pixel_size=probes.pixel_size)
        terminal = profile.terminal
        if probes.terminal_program is not None:
            terminal = replace(terminal, program=probes.terminal_program)
        profile = replace(
            profile,
            terminal=terminal,
            unicode=unicode_caps,
            input=input_caps,
            output=output,
            size_capabilities=size_caps,
            discovery=replace(profile.discovery, probes=probes.completed),
        )

    if term == "dumb":
        profile = replace(
            profile,
            color=replace(profile.color, level=ColorLevel.MONO),
            input=InputCapabilities(),
            size_capabilities=SizeCapabilities(),
            output=replace(
                profile.output,
                cursor_control=False,
                cursor_shape=False,
                title=False,
                synchronized_output=False,
            ),
        )

    sources: list[str] = []
    if terminfo.available:
        sources.append(platform_source)
    if environment_contributed:
        sources.append("env")
    if applied_name is not None:
        sources.append("profile-db")
    if probes.cached:
        sources.append("probe-cache")
    elif probes.enabled:
        sources.append("active-probe")
    # AVUI_COLORS feeds the color_level_override slot (AVUI-BCK-021) when
    # the programmatic slot is free. NO_COLOR outranks it — an explicit
    # disable beats an explicit enable — and an invalid spelling falls back
    # to the discovered level with one bounded diagnostic, so discovery
    # never fails.
    override_level = options.color_level_override
    if override_level is None and AVUI_COLORS in environment:
        parsed_env_level = parse_avui_colors(environment[AVUI_COLORS])
        if parsed_env_level is None:
            warnings.warn(
                "AVUI_COLORS="
                f"{_bounded_avui_colors_echo(environment[AVUI_COLORS])!r} "
                "is not one of mono|8|16|256|truecolor; "
                "using the discovered color level",
                AvuiColorsWarning,
                stacklevel=2,
            )
        elif profile.color.no_color:
            pass
        else:
            override_level = parsed_env_level
    if override_level is not None:
        # Explicit override wins over every discovered layer (Table 5.1);
        # the override source records that the level was coerced.
        profile = replace(
            profile,
            color=ColorCapabilities(
                override_level,
                False,
                profile.color.default_colors,
            ),
        )
        sources.append("override")
    return replace(
        profile,
        discovery=replace(profile.discovery, sources=tuple(sources)),
    )


__all__ = [
    "ActiveProbeResults",
    "DiscoveryOptions",
    "TerminfoHints",
    "apply_bundled_profile",
    "discover_profile",
]
