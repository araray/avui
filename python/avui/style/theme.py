"""Versioned themes, validation, glyphs, and compilation."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import Enum
import json
from typing import Any, Mapping

from avui.backend.capabilities import CapabilityProfile
from avui.render import Attr, Style
from avui.render.display_list import color_from_json, color_to_json
from avui.tags import DiagnosticSeverity as PredicateDiagnosticSeverity
from avui.tags import TypeRegistry

from .selector import StyleSelector, compile_selector
from .tokens import (
    ColorRef,
    Diagnostic,
    DiagnosticSeverity,
    StylePatch,
    TokenTable,
    normalize_token_name,
    resolve_patch,
)


class StateOverlay(str, Enum):
    DISABLED = "disabled"
    STALE = "stale"
    ERROR = "error"
    SELECTED = "selected"
    FOCUS = "focus"


class GlyphSetKind(str, Enum):
    ASCII = "ascii"
    LIGHT = "light"
    HEAVY = "heavy"
    DOUBLE = "double"
    ROUNDED = "rounded"
    DASHED = "dashed"


class BorderWeight(str, Enum):
    ASCII = "ascii"
    LIGHT = "light"
    HEAVY = "heavy"
    DOUBLE = "double"
    ROUNDED = "rounded"
    DASHED = "dashed"


@dataclass(frozen=True, slots=True)
class GlyphSet:
    kind: GlyphSetKind
    top_left: str
    top_right: str
    bottom_left: str
    bottom_right: str
    horizontal: str
    vertical: str
    error_mark: str
    stale_mark: str
    selected_mark: str
    disabled_mark: str
    unavailable_mark: str
    busy_mark: str
    progress_fill: str
    progress_track: str
    password_mask: str

    def __post_init__(self) -> None:
        if not isinstance(self.kind, GlyphSetKind):
            raise TypeError("glyph-set kind must be a GlyphSetKind")
        for name in self.__dataclass_fields__:
            if name == "kind":
                continue
            value = getattr(self, name)
            if not isinstance(value, str) or not value:
                raise ValueError(f"glyph-set field {name} must be non-empty")

    @property
    def requires_utf8(self) -> bool:
        return self.kind is not GlyphSetKind.ASCII

    @property
    def border_weight(self) -> BorderWeight:
        return BorderWeight(self.kind.value)

    @classmethod
    def ascii(cls) -> GlyphSet:
        return cls(
            GlyphSetKind.ASCII,
            "+",
            "+",
            "+",
            "+",
            "-",
            "|",
            "x",
            "o",
            "*",
            "!",
            "?",
            "*",
            "#",
            "-",
            "*",
        )

    @classmethod
    def light(cls) -> GlyphSet:
        return cls(
            GlyphSetKind.LIGHT,
            "┌",
            "┐",
            "└",
            "┘",
            "─",
            "│",
            "✕",
            "○",
            "●",
            "⊘",
            "∅",
            "◌",
            "█",
            "░",
            "•",
        )

    @classmethod
    def of_kind(cls, kind: GlyphSetKind) -> GlyphSet:
        if not isinstance(kind, GlyphSetKind):
            raise TypeError("glyph kind must be a GlyphSetKind")
        if kind is GlyphSetKind.ASCII:
            return cls.ascii()
        light = cls.light()
        if kind is GlyphSetKind.LIGHT:
            return light
        if kind is GlyphSetKind.HEAVY:
            return replace(
                light,
                kind=kind,
                top_left="┏",
                top_right="┓",
                bottom_left="┗",
                bottom_right="┛",
                horizontal="━",
                vertical="┃",
            )
        if kind is GlyphSetKind.DOUBLE:
            return replace(
                light,
                kind=kind,
                top_left="╔",
                top_right="╗",
                bottom_left="╚",
                bottom_right="╝",
                horizontal="═",
                vertical="║",
            )
        if kind is GlyphSetKind.ROUNDED:
            return replace(
                light,
                kind=kind,
                top_left="╭",
                top_right="╮",
                bottom_left="╰",
                bottom_right="╯",
            )
        return replace(light, kind=kind, horizontal="╌", vertical="╎")


@dataclass(frozen=True, slots=True)
class StateIndicator:
    attrs: Attr = Attr.NONE
    glyph: str | None = None
    border: BorderWeight | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.attrs, Attr):
            raise TypeError("indicator attrs must be an Attr set")
        if self.glyph is not None and (
            not isinstance(self.glyph, str) or not self.glyph
        ):
            raise ValueError("indicator glyph must be a non-empty string or None")
        if self.border is not None and not isinstance(self.border, BorderWeight):
            raise TypeError("indicator border must be a BorderWeight or None")


@dataclass(frozen=True, slots=True)
class ClassRule:
    class_name: str
    style: StylePatch = StylePatch()
    parts: tuple[tuple[str, StylePatch], ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.class_name, str):
            raise TypeError("class rule name must be a string")
        if not isinstance(self.style, StylePatch):
            raise TypeError("class rule style must be a StylePatch")
        if not isinstance(self.parts, tuple) or any(
            not isinstance(part, tuple)
            or len(part) != 2
            or not isinstance(part[0], str)
            or not isinstance(part[1], StylePatch)
            for part in self.parts
        ):
            raise TypeError("class rule parts must be (name, StylePatch) pairs")


@dataclass(frozen=True, slots=True)
class TagRule:
    selector: str
    style: StylePatch = StylePatch()

    def __post_init__(self) -> None:
        if not isinstance(self.selector, str):
            raise TypeError("tag rule selector must be a string")
        if not isinstance(self.style, StylePatch):
            raise TypeError("tag rule style must be a StylePatch")


def _default_overlays() -> dict[StateOverlay, StylePatch]:
    return {state: StylePatch() for state in StateOverlay}


def _default_indicators() -> dict[StateOverlay, StateIndicator]:
    return {
        StateOverlay.DISABLED: StateIndicator(attrs=Attr.DIM),
        StateOverlay.STALE: StateIndicator(attrs=Attr.DIM),
        StateOverlay.ERROR: StateIndicator(attrs=Attr.REVERSE),
        StateOverlay.SELECTED: StateIndicator(attrs=Attr.REVERSE),
        StateOverlay.FOCUS: StateIndicator(border=BorderWeight.HEAVY),
    }


@dataclass(slots=True)
class Theme:
    SCHEMA = "avui.theme/v1"

    name: str = ""
    version: str = ""
    tokens: TokenTable = field(default_factory=TokenTable)
    defaults: StylePatch = StylePatch()
    class_rules: list[ClassRule] = field(default_factory=list)
    tag_rules: list[TagRule] = field(default_factory=list)
    overlays: dict[StateOverlay, StylePatch] = field(default_factory=_default_overlays)
    indicators: dict[StateOverlay, StateIndicator] = field(
        default_factory=_default_indicators
    )
    glyph_sets: list[GlyphSet] = field(default_factory=lambda: [GlyphSet.ascii()])
    requested_glyph_set: GlyphSetKind = GlyphSetKind.LIGHT

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not isinstance(self.version, str):
            raise TypeError("theme name and version must be strings")
        if not isinstance(self.tokens, TokenTable):
            raise TypeError("theme tokens must be a TokenTable")
        if not isinstance(self.defaults, StylePatch):
            raise TypeError("theme defaults must be a StylePatch")
        if not isinstance(self.class_rules, list) or any(
            not isinstance(rule, ClassRule) for rule in self.class_rules
        ):
            raise TypeError("theme class_rules must contain ClassRule values")
        if not isinstance(self.tag_rules, list) or any(
            not isinstance(rule, TagRule) for rule in self.tag_rules
        ):
            raise TypeError("theme tag_rules must contain TagRule values")
        if set(self.overlays) != set(StateOverlay) or any(
            not isinstance(value, StylePatch) for value in self.overlays.values()
        ):
            raise TypeError("theme overlays must map every StateOverlay to StylePatch")
        if set(self.indicators) != set(StateOverlay) or any(
            not isinstance(value, StateIndicator) for value in self.indicators.values()
        ):
            raise TypeError(
                "theme indicators must map every StateOverlay to StateIndicator"
            )
        if not isinstance(self.glyph_sets, list) or any(
            not isinstance(glyph, GlyphSet) for glyph in self.glyph_sets
        ):
            raise TypeError("theme glyph_sets must contain GlyphSet values")
        if not isinstance(self.requested_glyph_set, GlyphSetKind):
            raise TypeError("theme requested glyph set must be a GlyphSetKind")

    def to_json(self) -> dict[str, Any]:
        return {
            "schema": self.SCHEMA,
            "name": self.name,
            "version": self.version,
            "tokens": {
                name: _style_to_json(self.tokens.find(name))
                for name in self.tokens.names
            },
            "defaults": _patch_to_json(self.defaults),
            "classes": [
                {
                    "class": rule.class_name,
                    "style": _patch_to_json(rule.style),
                    "parts": [
                        {"part": part, "style": _patch_to_json(patch)}
                        for part, patch in rule.parts
                    ],
                }
                for rule in self.class_rules
            ],
            "rules": [
                {"selector": rule.selector, "style": _patch_to_json(rule.style)}
                for rule in self.tag_rules
            ],
            "overlays": {
                state.value: _patch_to_json(self.overlays[state])
                for state in StateOverlay
            },
            "indicators": {
                state.value: _indicator_to_json(self.indicators[state])
                for state in StateOverlay
            },
            "glyphs": {
                "requested": self.requested_glyph_set.value,
                "sets": [glyph.kind.value for glyph in self.glyph_sets],
            },
        }

    def serialize(self) -> str:
        return json.dumps(self.to_json(), sort_keys=True, separators=(",", ":"))

    @classmethod
    def from_json(cls, value: Any) -> Theme:
        root = _mapping(value, "theme")
        if root.get("schema") != cls.SCHEMA:
            raise ValueError(f"theme schema must be {cls.SCHEMA!r}")
        theme = cls(
            name=_optional_string(root.get("name", ""), "name"),
            version=_optional_string(root.get("version", ""), "version"),
        )
        if "tokens" in root:
            for name, encoded in _mapping(root["tokens"], "tokens").items():
                if not isinstance(name, str) or not theme.tokens.define(
                    name, _style_from_json(encoded)
                ):
                    raise ValueError(f"invalid theme token name {name!r}")
        if "defaults" in root:
            theme.defaults = _patch_from_json(root["defaults"])
        if "classes" in root:
            theme.class_rules = []
            for encoded in _array(root["classes"], "classes"):
                item = _mapping(encoded, "class rule")
                parts_list: list[tuple[str, StylePatch]] = []
                for part_value in _array(item.get("parts", []), "parts"):
                    part = _mapping(part_value, "part")
                    parts_list.append(
                        (
                            _required_string(part, "part"),
                            _patch_from_json(_required(part, "style")),
                        )
                    )
                parts = tuple(parts_list)
                theme.class_rules.append(
                    ClassRule(
                        _required_string(item, "class"),
                        _patch_from_json(item.get("style", {})),
                        parts,
                    )
                )
        if "rules" in root:
            theme.tag_rules = []
            for encoded in _array(root["rules"], "rules"):
                item = _mapping(encoded, "tag rule")
                theme.tag_rules.append(
                    TagRule(
                        _required_string(item, "selector"),
                        _patch_from_json(item.get("style", {})),
                    )
                )
        if "overlays" in root:
            for name, encoded in _mapping(root["overlays"], "overlays").items():
                try:
                    state = StateOverlay(name)
                except ValueError as error:
                    raise ValueError(f"unknown overlay state {name!r}") from error
                theme.overlays[state] = _patch_from_json(encoded)
        if "indicators" in root:
            for name, encoded in _mapping(root["indicators"], "indicators").items():
                try:
                    state = StateOverlay(name)
                except ValueError as error:
                    raise ValueError(f"unknown indicator state {name!r}") from error
                theme.indicators[state] = _indicator_from_json(encoded)
        if "glyphs" in root:
            glyphs = _mapping(root["glyphs"], "glyphs")
            if "requested" in glyphs:
                theme.requested_glyph_set = _enum(
                    GlyphSetKind, glyphs["requested"], "glyphs.requested"
                )
            if "sets" in glyphs:
                theme.glyph_sets = [
                    GlyphSet.of_kind(_enum(GlyphSetKind, item, "glyph set"))
                    for item in _array(glyphs["sets"], "glyphs.sets")
                ]
        return theme

    @classmethod
    def deserialize(cls, payload: str) -> Theme:
        if not isinstance(payload, str):
            raise TypeError("theme payload must be a string")
        try:
            return cls.from_json(json.loads(payload))
        except json.JSONDecodeError as error:
            raise ValueError("invalid theme JSON") from error


@dataclass(frozen=True, slots=True)
class CompiledClassPartRule:
    selector: StyleSelector
    part: str
    style: Style


@dataclass(frozen=True, slots=True)
class CompiledTheme:
    name: str
    version: str
    defaults: Style
    class_rules: tuple[tuple[StyleSelector, Style], ...]
    class_part_rules: tuple[CompiledClassPartRule, ...]
    tag_rules: tuple[tuple[StyleSelector, Style], ...]
    overlays: tuple[Style, ...]
    indicators: tuple[StateIndicator, ...]
    glyph_sets: tuple[GlyphSet, ...]
    requested_glyph_set: GlyphSetKind


@dataclass(frozen=True, slots=True)
class ThemeCompileResult:
    theme: CompiledTheme | None
    diagnostics: tuple[Diagnostic, ...]

    @property
    def ok(self) -> bool:
        return self.theme is not None


def _valid_ident(text: str) -> bool:
    return bool(text) and all(
        "a" <= character <= "z"
        or "A" <= character <= "Z"
        or "0" <= character <= "9"
        or character in "-_"
        for character in text
    )


def compile_theme(
    theme: Theme,
    types: TypeRegistry | None = None,
) -> ThemeCompileResult:
    if not isinstance(theme, Theme):
        raise TypeError("compile_theme requires a Theme")
    theme.__post_init__()
    diagnostics: list[Diagnostic] = []

    def error(code: str, context: str, message: str, hint: str) -> None:
        diagnostics.append(
            Diagnostic(DiagnosticSeverity.ERROR, code, context, message, hint)
        )

    def compile_rule_selector(text: str, context: str) -> StyleSelector | None:
        result = compile_selector(text, types)
        for item in result.diagnostics:
            diagnostics.append(
                Diagnostic(
                    (
                        DiagnosticSeverity.ERROR
                        if item.severity is PredicateDiagnosticSeverity.ERROR
                        else DiagnosticSeverity.WARNING
                    ),
                    item.code,
                    context,
                    item.message,
                    item.hint,
                )
            )
        return result.selector

    if not theme.name:
        error(
            "style.theme.name",
            "theme.name",
            "theme has no name",
            "a reusable theme declares name and version",
        )
    if not theme.version:
        error(
            "style.theme.version",
            "theme.version",
            "theme has no version",
            "themes are versioned documents",
        )
    defaults = resolve_patch(
        theme.defaults, theme.tokens, diagnostics, "theme.defaults"
    )
    class_rules: list[tuple[StyleSelector, Style]] = []
    part_rules: list[CompiledClassPartRule] = []
    for rule in theme.class_rules:
        context = f"class rule .{rule.class_name}"
        if not _valid_ident(rule.class_name):
            error(
                "style.theme.class_name",
                context,
                f"invalid class name {rule.class_name!r}",
                "class names use [A-Za-z0-9-_]",
            )
            continue
        selector = compile_rule_selector(f".{rule.class_name}", context)
        style = resolve_patch(rule.style, theme.tokens, diagnostics, context)
        if selector is not None:
            class_rules.append((selector, style))
        for part, patch in rule.parts:
            part_context = f"{context}.{part}"
            if not _valid_ident(part):
                error(
                    "style.theme.part_name",
                    part_context,
                    f"invalid part name {part!r}",
                    "part names use [A-Za-z0-9-_]",
                )
                continue
            part_selector = compile_rule_selector(f".{rule.class_name}", part_context)
            part_style = resolve_patch(patch, theme.tokens, diagnostics, part_context)
            if part_selector is not None:
                part_rules.append(
                    CompiledClassPartRule(part_selector, part, part_style)
                )

    tag_rules: list[tuple[StyleSelector, Style]] = []
    for tag_rule in theme.tag_rules:
        context = f"rule {tag_rule.selector!r}"
        selector = compile_rule_selector(tag_rule.selector, context)
        style = resolve_patch(tag_rule.style, theme.tokens, diagnostics, context)
        if selector is not None:
            tag_rules.append((selector, style))
    overlays = tuple(
        resolve_patch(
            theme.overlays[state],
            theme.tokens,
            diagnostics,
            f"overlay.{state.value}",
        )
        for state in StateOverlay
    )
    indicators = tuple(theme.indicators[state] for state in StateOverlay)

    ascii_glyph = next(
        (glyph for glyph in theme.glyph_sets if glyph.kind is GlyphSetKind.ASCII),
        None,
    )
    for index, state in enumerate(StateOverlay):
        overlay = overlays[index]
        if (overlay.fg is not None or overlay.bg is not None) and not _has_indicator(
            state, overlay, indicators[index], ascii_glyph
        ):
            error(
                "style.theme.color_only_state",
                f"overlay.{state.value}",
                f"state {state.value!r} is distinguished by color only",
                "add an attribute, glyph, or border weight",
            )
    if ascii_glyph is None:
        error(
            "style.theme.no_ascii_glyphs",
            "glyphs",
            "theme has no ASCII glyph set",
            "the ASCII '+-|' glyph set must always be available",
        )
    failed = any(item.severity is DiagnosticSeverity.ERROR for item in diagnostics)
    compiled = None
    if not failed:
        compiled = CompiledTheme(
            theme.name,
            theme.version,
            defaults,
            tuple(class_rules),
            tuple(part_rules),
            tuple(tag_rules),
            overlays,
            indicators,
            tuple(theme.glyph_sets),
            theme.requested_glyph_set,
        )
    return ThemeCompileResult(compiled, tuple(diagnostics))


def _has_indicator(
    state: StateOverlay,
    overlay: Style,
    indicator: StateIndicator,
    ascii_glyph: GlyphSet | None,
) -> bool:
    if overlay.attrs or indicator.attrs or indicator.glyph or indicator.border:
        return True
    if ascii_glyph is None:
        return False
    if state is StateOverlay.ERROR:
        return bool(ascii_glyph.error_mark)
    if state is StateOverlay.STALE:
        return bool(ascii_glyph.stale_mark)
    if state is StateOverlay.SELECTED:
        return bool(ascii_glyph.selected_mark)
    return False


def select_glyph_set(
    sets: tuple[GlyphSet, ...] | list[GlyphSet],
    requested: GlyphSetKind,
    capabilities: CapabilityProfile,
    force_ascii: bool = False,
) -> GlyphSet:
    if not sets:
        raise ValueError("glyph set collection must not be empty")
    if not isinstance(requested, GlyphSetKind):
        raise TypeError("requested glyph set must be a GlyphSetKind")
    if not isinstance(capabilities, CapabilityProfile):
        raise TypeError("capabilities must be a CapabilityProfile")
    if type(force_ascii) is not bool:
        raise TypeError("force_ascii must be a boolean")
    fallback = next(
        (glyph for glyph in sets if glyph.kind is GlyphSetKind.ASCII), sets[0]
    )
    if force_ascii or not capabilities.unicode.utf8 or requested is GlyphSetKind.ASCII:
        return fallback
    return next((glyph for glyph in sets if glyph.kind is requested), fallback)


_ATTR_NAMES = (
    ("bold", Attr.BOLD),
    ("dim", Attr.DIM),
    ("italic", Attr.ITALIC),
    ("underline", Attr.UNDERLINE),
    ("reverse", Attr.REVERSE),
    ("blink", Attr.BLINK),
    ("strike", Attr.STRIKE),
)


def _mapping(value: Any, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{name} must be an object")
    return value


def _array(value: Any, name: str) -> list[Any]:
    if not isinstance(value, list):
        raise ValueError(f"{name} must be an array")
    return value


def _optional_string(value: Any, name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    return value


def _required_string(value: Mapping[str, Any], name: str) -> str:
    if name not in value:
        raise ValueError(f"missing required theme field {name!r}")
    return _optional_string(value[name], name)


def _required(value: Mapping[str, Any], name: str) -> Any:
    if name not in value:
        raise ValueError(f"missing required theme field {name!r}")
    return value[name]


def _enum(kind: type[Enum], value: Any, name: str) -> Any:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    try:
        return kind(value)
    except ValueError as error:
        raise ValueError(f"unknown {name} {value!r}") from error


def _attrs_to_json(attrs: Attr) -> list[str]:
    return [name for name, attribute in _ATTR_NAMES if attrs & attribute]


def _attrs_from_json(value: Any) -> Attr:
    attrs = Attr.NONE
    for name in _array(value, "attrs"):
        if not isinstance(name, str):
            raise ValueError("theme attribute names must be strings")
        try:
            attrs |= next(
                attribute for candidate, attribute in _ATTR_NAMES if candidate == name
            )
        except StopIteration as error:
            raise ValueError(f"unknown theme attribute {name!r}") from error
    return attrs


def _style_to_json(style: Style | None) -> dict[str, Any]:
    if style is None:
        raise ValueError("theme token style is missing")
    output: dict[str, Any] = {}
    if style.fg is not None:
        output["fg"] = color_to_json(style.fg)
    if style.bg is not None:
        output["bg"] = color_to_json(style.bg)
    if style.attrs:
        output["attrs"] = _attrs_to_json(style.attrs)
    return output


def _style_from_json(value: Any) -> Style:
    encoded = _mapping(value, "style")
    return Style(
        color_from_json(encoded["fg"]) if "fg" in encoded else None,
        color_from_json(encoded["bg"]) if "bg" in encoded else None,
        _attrs_from_json(encoded["attrs"]) if "attrs" in encoded else Attr.NONE,
    )


def _color_ref_to_json(reference: ColorRef) -> Any:
    if reference.token is not None:
        return {"token": reference.token}
    if reference.color is not None:
        return color_to_json(reference.color)
    return None


def _color_ref_from_json(value: Any) -> ColorRef:
    if isinstance(value, Mapping) and "token" in value:
        name = normalize_token_name(_optional_string(value["token"], "token"))
        if name is None:
            raise ValueError("invalid token name in color reference")
        return ColorRef(token=name)
    return ColorRef(color=color_from_json(value))


def _patch_to_json(patch: StylePatch) -> dict[str, Any]:
    output: dict[str, Any] = {}
    if patch.token is not None:
        output["token"] = patch.token
    if patch.fg is not None:
        output["fg"] = _color_ref_to_json(patch.fg)
    if patch.bg is not None:
        output["bg"] = _color_ref_to_json(patch.bg)
    if patch.attrs:
        output["attrs"] = _attrs_to_json(patch.attrs)
    return output


def _patch_from_json(value: Any) -> StylePatch:
    encoded = _mapping(value, "style patch")
    token: str | None = None
    if "token" in encoded:
        token = normalize_token_name(_optional_string(encoded["token"], "token"))
        if token is None:
            raise ValueError("invalid style patch token name")
    return StylePatch(
        token,
        _color_ref_from_json(encoded["fg"]) if "fg" in encoded else None,
        _color_ref_from_json(encoded["bg"]) if "bg" in encoded else None,
        _attrs_from_json(encoded["attrs"]) if "attrs" in encoded else Attr.NONE,
    )


def _indicator_to_json(indicator: StateIndicator) -> dict[str, Any]:
    output: dict[str, Any] = {}
    if indicator.attrs:
        output["attrs"] = _attrs_to_json(indicator.attrs)
    if indicator.glyph is not None:
        output["glyph"] = indicator.glyph
    if indicator.border is not None:
        output["border"] = indicator.border.value
    return output


def _indicator_from_json(value: Any) -> StateIndicator:
    encoded = _mapping(value, "indicator")
    return StateIndicator(
        _attrs_from_json(encoded["attrs"]) if "attrs" in encoded else Attr.NONE,
        _optional_string(encoded["glyph"], "glyph") if "glyph" in encoded else None,
        _enum(BorderWeight, encoded["border"], "border weight")
        if "border" in encoded
        else None,
    )
