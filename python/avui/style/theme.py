"""Versioned themes, validation, glyphs, and compilation."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from enum import Enum
import json
import math
from pathlib import Path
from typing import Any, TypeVar, cast

from avui.backend.capabilities import CapabilityProfile
from avui.errors import ArgumentError
from avui.render import Attr, Color, ColorKind, Style, xterm_256_rgb
from avui.render.display_list import color_from_json, color_to_json
from avui.render.style import _rgb_to_lab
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


MAX_THEME_PAYLOAD_BYTES = 16 * 1024 * 1024
MAX_THEME_ITEMS = 4096
MAX_THEME_TEXT_BYTES = 4096
MAX_THEME_GLYPH_BYTES = 64

_T = TypeVar("_T")
_E = TypeVar("_E", bound=Enum)


def _theme_argument(
    message: str,
    parameter: str,
    source: str,
    *,
    context: Mapping[str, object] | None = None,
) -> ArgumentError:
    return ArgumentError(
        message,
        parameter=parameter,
        source=source,
        context=context,
    )


def _theme_text(
    value: object,
    parameter: str,
    source: str,
    *,
    allow_empty: bool = True,
    maximum_bytes: int = MAX_THEME_TEXT_BYTES,
) -> str:
    if not isinstance(value, str) or (not allow_empty and not value):
        qualifier = "text" if allow_empty else "non-empty text"
        raise _theme_argument(
            f"theme {parameter} must be {qualifier}",
            parameter,
            source,
        )
    if "\x00" in value:
        raise _theme_argument(
            f"theme {parameter} must not contain NUL",
            parameter,
            source,
        )
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError as error:
        raise _theme_argument(
            f"theme {parameter} must contain valid Unicode text",
            parameter,
            source,
        ) from error
    if len(encoded) > maximum_bytes:
        raise _theme_argument(
            f"theme {parameter} exceeds its byte bound",
            parameter,
            source,
            context={"maximum_bytes": maximum_bytes},
        )
    return value


def _theme_sequence(
    value: object,
    expected: type[_T],
    parameter: str,
    source: str,
    description: str,
    *,
    allow_tuple: bool = False,
    maximum_items: int = MAX_THEME_ITEMS,
) -> list[_T] | tuple[_T, ...]:
    allowed = (list, tuple) if allow_tuple else (list,)
    if not isinstance(value, allowed):
        kind = "list or tuple" if allow_tuple else "list"
        raise _theme_argument(
            f"{description} must be a {kind}",
            parameter,
            source,
        )
    if len(value) > maximum_items:
        raise _theme_argument(
            f"{description} exceeds its item bound",
            parameter,
            source,
            context={"maximum_items": maximum_items},
        )
    for index, item in enumerate(value):
        if not isinstance(item, expected):
            raise _theme_argument(
                f"{description} contains an invalid value",
                f"{parameter}[{index}]",
                source,
            )
    return cast(list[_T] | tuple[_T, ...], value)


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
        source = "avui.style.GlyphSet"
        if not isinstance(self.kind, GlyphSetKind):
            raise _theme_argument(
                "glyph-set kind must be a GlyphSetKind",
                "kind",
                source,
            )
        for name in self.__dataclass_fields__:
            if name == "kind":
                continue
            _theme_text(
                getattr(self, name),
                name,
                source,
                allow_empty=False,
                maximum_bytes=MAX_THEME_GLYPH_BYTES,
            )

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
            raise _theme_argument(
                "glyph kind must be a GlyphSetKind",
                "kind",
                "avui.style.GlyphSet.of_kind",
            )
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
        source = "avui.style.StateIndicator"
        if not isinstance(self.attrs, Attr):
            raise _theme_argument(
                "indicator attrs must be an Attr set",
                "attrs",
                source,
            )
        if self.glyph is not None:
            _theme_text(
                self.glyph,
                "glyph",
                source,
                allow_empty=False,
                maximum_bytes=MAX_THEME_GLYPH_BYTES,
            )
        if self.border is not None and not isinstance(self.border, BorderWeight):
            raise _theme_argument(
                "indicator border must be a BorderWeight or None",
                "border",
                source,
            )


@dataclass(frozen=True, slots=True)
class ClassRule:
    class_name: str
    style: StylePatch = StylePatch()
    parts: tuple[tuple[str, StylePatch], ...] = ()

    def __post_init__(self) -> None:
        source = "avui.style.ClassRule"
        _theme_text(self.class_name, "class_name", source)
        if not isinstance(self.style, StylePatch):
            raise _theme_argument(
                "class rule style must be a StylePatch",
                "style",
                source,
            )
        if not isinstance(self.parts, tuple):
            raise _theme_argument(
                "class rule parts must be a tuple",
                "parts",
                source,
            )
        if len(self.parts) > MAX_THEME_ITEMS:
            raise _theme_argument(
                "class rule parts exceed the item bound",
                "parts",
                source,
                context={"maximum_items": MAX_THEME_ITEMS},
            )
        selected_parts: list[tuple[str, StylePatch]] = []
        for index, part in enumerate(self.parts):
            if not isinstance(part, tuple) or len(part) != 2:
                raise _theme_argument(
                    "class rule part must be a (name, StylePatch) pair",
                    f"parts[{index}]",
                    source,
                )
            name, patch = part
            _theme_text(name, f"parts[{index}].name", source)
            if not isinstance(patch, StylePatch):
                raise _theme_argument(
                    "class rule part style must be a StylePatch",
                    f"parts[{index}].style",
                    source,
                )
            selected_parts.append((name, patch))
        object.__setattr__(self, "parts", tuple(selected_parts))


@dataclass(frozen=True, slots=True)
class TagRule:
    selector: str
    style: StylePatch = StylePatch()

    def __post_init__(self) -> None:
        source = "avui.style.TagRule"
        _theme_text(self.selector, "selector", source)
        if not isinstance(self.style, StylePatch):
            raise _theme_argument(
                "tag rule style must be a StylePatch",
                "style",
                source,
            )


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


def _validated_token_table(
    value: object,
    parameter: str,
    source: str,
) -> TokenTable:
    if not isinstance(value, TokenTable):
        raise _theme_argument(
            "theme tokens must be a TokenTable",
            parameter,
            source,
        )
    if len(value) > MAX_THEME_ITEMS:
        raise _theme_argument(
            "theme tokens exceed the item bound",
            parameter,
            source,
            context={"maximum_items": MAX_THEME_ITEMS},
        )
    for name in value.names:
        if value.find(name) is None:
            raise _theme_argument(
                "theme token table contains a missing style",
                f"{parameter}.{name}",
                source,
            )
    return value


def _copy_token_table(value: TokenTable) -> TokenTable:
    copied = TokenTable()
    for name in value.names:
        style = value.find(name)
        if style is not None:
            copied.define(name, style)
    return copied


def _state_map(
    value: object,
    expected: type[_T],
    parameter: str,
    source: str,
) -> dict[StateOverlay, _T]:
    if not isinstance(value, dict):
        raise _theme_argument(
            f"theme {parameter} must be a dictionary",
            parameter,
            source,
        )
    keys = set(value)
    expected_keys = set(StateOverlay)
    if keys != expected_keys:
        raise _theme_argument(
            f"theme {parameter} must map every StateOverlay exactly once",
            parameter,
            source,
            context={
                "expected_items": len(expected_keys),
                "actual_items": len(keys),
            },
        )
    selected: dict[StateOverlay, _T] = {}
    for state in StateOverlay:
        item = value[state]
        if not isinstance(item, expected):
            raise _theme_argument(
                f"theme {parameter} contains an invalid value",
                f"{parameter}.{state.value}",
                source,
            )
        selected[state] = item
    return selected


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
        (
            tokens,
            class_rules,
            tag_rules,
            overlays,
            indicators,
            glyph_sets,
        ) = self._validate("avui.style.Theme")
        self.tokens = _copy_token_table(tokens)
        self.class_rules = list(class_rules)
        self.tag_rules = list(tag_rules)
        self.overlays = dict(overlays)
        self.indicators = dict(indicators)
        self.glyph_sets = list(glyph_sets)

    def _validate(
        self, source: str
    ) -> tuple[
        TokenTable,
        list[ClassRule] | tuple[ClassRule, ...],
        list[TagRule] | tuple[TagRule, ...],
        dict[StateOverlay, StylePatch],
        dict[StateOverlay, StateIndicator],
        list[GlyphSet] | tuple[GlyphSet, ...],
    ]:
        _theme_text(self.name, "name", source)
        _theme_text(self.version, "version", source)
        tokens = _validated_token_table(self.tokens, "tokens", source)
        if not isinstance(self.defaults, StylePatch):
            raise _theme_argument(
                "theme defaults must be a StylePatch",
                "defaults",
                source,
            )
        class_rules = _theme_sequence(
            self.class_rules,
            ClassRule,
            "class_rules",
            source,
            "theme class rules",
            allow_tuple=True,
        )
        tag_rules = _theme_sequence(
            self.tag_rules,
            TagRule,
            "tag_rules",
            source,
            "theme tag rules",
            allow_tuple=True,
        )
        if len(class_rules) + len(tag_rules) > MAX_THEME_ITEMS:
            raise _theme_argument(
                "theme rules exceed the combined item bound",
                "class_rules/tag_rules",
                source,
                context={"maximum_items": MAX_THEME_ITEMS},
            )
        total_parts = sum(len(rule.parts) for rule in class_rules)
        if total_parts > MAX_THEME_ITEMS:
            raise _theme_argument(
                "theme class parts exceed the combined item bound",
                "class_rules.parts",
                source,
                context={"maximum_items": MAX_THEME_ITEMS},
            )
        overlays = _state_map(
            self.overlays,
            StylePatch,
            "overlays",
            source,
        )
        indicators = _state_map(
            self.indicators,
            StateIndicator,
            "indicators",
            source,
        )
        glyph_sets = _theme_sequence(
            self.glyph_sets,
            GlyphSet,
            "glyph_sets",
            source,
            "theme glyph sets",
            allow_tuple=True,
        )
        if not isinstance(self.requested_glyph_set, GlyphSetKind):
            raise _theme_argument(
                "theme requested glyph set must be a GlyphSetKind",
                "requested_glyph_set",
                source,
            )
        return (
            tokens,
            class_rules,
            tag_rules,
            overlays,
            indicators,
            glyph_sets,
        )

    def to_json(self) -> dict[str, Any]:
        self._validate("avui.style.Theme.to_json")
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
        self._validate("avui.style.Theme.serialize")
        payload = json.dumps(
            self.to_json(),
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        if len(payload.encode("utf-8")) > MAX_THEME_PAYLOAD_BYTES:
            raise _theme_argument(
                "serialized theme exceeds the payload byte bound",
                "theme",
                "avui.style.Theme.serialize",
                context={"maximum_bytes": MAX_THEME_PAYLOAD_BYTES},
            )
        return payload

    @classmethod
    def from_json(cls, value: Any) -> Theme:
        source = "avui.style.Theme.from_json"
        root = _mapping(value, "theme", source)
        if root.get("schema") != cls.SCHEMA:
            raise _theme_argument(
                f"theme schema must be {cls.SCHEMA!r}",
                "schema",
                source,
                context={"expected": cls.SCHEMA},
            )
        theme = cls(
            name=_optional_string(root.get("name", ""), "name", source),
            version=_optional_string(root.get("version", ""), "version", source),
        )
        if "tokens" in root:
            tokens = TokenTable()
            for name, encoded in _mapping(root["tokens"], "tokens", source).items():
                path = f"tokens.{name}"
                if not tokens.define(name, _style_from_json(encoded, path, source)):
                    raise _theme_argument(
                        f"invalid theme token name {name!r}",
                        path,
                        source,
                    )
            theme.tokens = tokens
        if "defaults" in root:
            theme.defaults = _patch_from_json(root["defaults"], "defaults", source)
        if "classes" in root:
            class_rules: list[ClassRule] = []
            for index, encoded in enumerate(_array(root["classes"], "classes", source)):
                path = f"classes[{index}]"
                item = _mapping(encoded, path, source)
                parts_list: list[tuple[str, StylePatch]] = []
                for part_index, part_value in enumerate(
                    _array(item.get("parts", []), f"{path}.parts", source)
                ):
                    part_path = f"{path}.parts[{part_index}]"
                    part = _mapping(part_value, part_path, source)
                    parts_list.append(
                        (
                            _required_string(part, "part", part_path, source),
                            _patch_from_json(
                                _required(part, "style", part_path, source),
                                f"{part_path}.style",
                                source,
                            ),
                        )
                    )
                class_rules.append(
                    ClassRule(
                        _required_string(item, "class", path, source),
                        _patch_from_json(
                            item.get("style", {}), f"{path}.style", source
                        ),
                        tuple(parts_list),
                    )
                )
            theme.class_rules = class_rules
        if "rules" in root:
            tag_rules: list[TagRule] = []
            for index, encoded in enumerate(_array(root["rules"], "rules", source)):
                path = f"rules[{index}]"
                item = _mapping(encoded, path, source)
                tag_rules.append(
                    TagRule(
                        _required_string(item, "selector", path, source),
                        _patch_from_json(
                            item.get("style", {}), f"{path}.style", source
                        ),
                    )
                )
            theme.tag_rules = tag_rules
        if "overlays" in root:
            overlays = dict(theme.overlays)
            for name, encoded in _mapping(root["overlays"], "overlays", source).items():
                path = f"overlays.{name}"
                state = _enum(StateOverlay, name, path, source, "overlay state")
                overlays[state] = _patch_from_json(encoded, path, source)
            theme.overlays = overlays
        if "indicators" in root:
            indicators = dict(theme.indicators)
            for name, encoded in _mapping(
                root["indicators"], "indicators", source
            ).items():
                path = f"indicators.{name}"
                state = _enum(StateOverlay, name, path, source, "indicator state")
                indicators[state] = _indicator_from_json(encoded, path, source)
            theme.indicators = indicators
        if "glyphs" in root:
            glyphs = _mapping(root["glyphs"], "glyphs", source)
            if "requested" in glyphs:
                theme.requested_glyph_set = _enum(
                    GlyphSetKind,
                    glyphs["requested"],
                    "glyphs.requested",
                    source,
                    "glyph set",
                )
            if "sets" in glyphs:
                theme.glyph_sets = [
                    GlyphSet.of_kind(
                        _enum(
                            GlyphSetKind,
                            item,
                            f"glyphs.sets[{index}]",
                            source,
                            "glyph set",
                        )
                    )
                    for index, item in enumerate(
                        _array(glyphs["sets"], "glyphs.sets", source)
                    )
                ]
        theme._validate(source)
        return theme

    @classmethod
    def deserialize(cls, payload: str) -> Theme:
        source = "avui.style.Theme.deserialize"
        selected = _theme_text(
            payload,
            "payload",
            source,
            maximum_bytes=MAX_THEME_PAYLOAD_BYTES,
        )
        try:
            decoded = json.loads(
                selected,
                object_pairs_hook=_theme_json_object,
                parse_constant=_reject_json_constant,
            )
        except (json.JSONDecodeError, RecursionError) as error:
            raise _theme_argument(
                "invalid theme JSON",
                "payload",
                source,
            ) from error
        return cls.from_json(decoded)


def _compiled_rule_pairs(
    value: object,
    parameter: str,
    source: str,
) -> tuple[tuple[StyleSelector, Style], ...]:
    if not isinstance(value, (list, tuple)):
        raise _theme_argument(
            "compiled theme rules must be a list or tuple",
            parameter,
            source,
        )
    if len(value) > MAX_THEME_ITEMS:
        raise _theme_argument(
            "compiled theme rules exceed the item bound",
            parameter,
            source,
            context={"maximum_items": MAX_THEME_ITEMS},
        )
    selected: list[tuple[StyleSelector, Style]] = []
    for index, item in enumerate(value):
        if not isinstance(item, tuple) or len(item) != 2:
            raise _theme_argument(
                "compiled theme rule must be a (StyleSelector, Style) pair",
                f"{parameter}[{index}]",
                source,
            )
        selector, style = item
        if not isinstance(selector, StyleSelector):
            raise _theme_argument(
                "compiled theme rule selector must be a StyleSelector",
                f"{parameter}[{index}].selector",
                source,
            )
        if not isinstance(style, Style):
            raise _theme_argument(
                "compiled theme rule style must be a Style",
                f"{parameter}[{index}].style",
                source,
            )
        selected.append((selector, style))
    return tuple(selected)


@dataclass(frozen=True, slots=True)
class CompiledClassPartRule:
    selector: StyleSelector
    part: str
    style: Style

    def __post_init__(self) -> None:
        source = "avui.style.CompiledClassPartRule"
        if not isinstance(self.selector, StyleSelector):
            raise _theme_argument(
                "compiled class-part selector must be a StyleSelector",
                "selector",
                source,
            )
        _theme_text(self.part, "part", source, allow_empty=False)
        if not isinstance(self.style, Style):
            raise _theme_argument(
                "compiled class-part style must be a Style",
                "style",
                source,
            )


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
    # Semantic token definitions the theme compiled against (AVUI-STY-012):
    # markup consumers and future token-dependent surfaces read the active
    # theme's vocabulary through this table.
    tokens: TokenTable = field(default_factory=TokenTable)

    def __post_init__(self) -> None:
        source = "avui.style.CompiledTheme"
        _theme_text(self.name, "name", source, allow_empty=False)
        _theme_text(self.version, "version", source, allow_empty=False)
        if not isinstance(self.tokens, TokenTable):
            raise _theme_argument(
                "compiled theme tokens must be a TokenTable",
                "tokens",
                source,
            )
        if not isinstance(self.defaults, Style):
            raise _theme_argument(
                "compiled theme defaults must be a Style",
                "defaults",
                source,
            )
        class_rules = _compiled_rule_pairs(
            self.class_rules,
            "class_rules",
            source,
        )
        class_part_rules = _theme_sequence(
            self.class_part_rules,
            CompiledClassPartRule,
            "class_part_rules",
            source,
            "compiled class-part rules",
            allow_tuple=True,
        )
        tag_rules = _compiled_rule_pairs(
            self.tag_rules,
            "tag_rules",
            source,
        )
        if len(class_rules) + len(class_part_rules) + len(tag_rules) > MAX_THEME_ITEMS:
            raise _theme_argument(
                "compiled theme rules exceed the combined item bound",
                "class_rules/class_part_rules/tag_rules",
                source,
                context={"maximum_items": MAX_THEME_ITEMS},
            )
        overlays = _theme_sequence(
            self.overlays,
            Style,
            "overlays",
            source,
            "compiled theme overlays",
            allow_tuple=True,
            maximum_items=len(StateOverlay),
        )
        if len(overlays) != len(StateOverlay):
            raise _theme_argument(
                "compiled theme overlays must cover every StateOverlay",
                "overlays",
                source,
                context={"expected_items": len(StateOverlay)},
            )
        indicators = _theme_sequence(
            self.indicators,
            StateIndicator,
            "indicators",
            source,
            "compiled theme indicators",
            allow_tuple=True,
            maximum_items=len(StateOverlay),
        )
        if len(indicators) != len(StateOverlay):
            raise _theme_argument(
                "compiled theme indicators must cover every StateOverlay",
                "indicators",
                source,
                context={"expected_items": len(StateOverlay)},
            )
        glyph_sets = _theme_sequence(
            self.glyph_sets,
            GlyphSet,
            "glyph_sets",
            source,
            "compiled theme glyph sets",
            allow_tuple=True,
        )
        if not glyph_sets or not any(
            glyph.kind is GlyphSetKind.ASCII for glyph in glyph_sets
        ):
            raise _theme_argument(
                "compiled theme glyph sets must include ASCII",
                "glyph_sets",
                source,
            )
        if not isinstance(self.requested_glyph_set, GlyphSetKind):
            raise _theme_argument(
                "compiled theme requested glyph set must be a GlyphSetKind",
                "requested_glyph_set",
                source,
            )
        object.__setattr__(self, "class_rules", tuple(class_rules))
        object.__setattr__(self, "class_part_rules", tuple(class_part_rules))
        object.__setattr__(self, "tag_rules", tuple(tag_rules))
        object.__setattr__(self, "overlays", tuple(overlays))
        object.__setattr__(self, "indicators", tuple(indicators))
        object.__setattr__(self, "glyph_sets", tuple(glyph_sets))
        object.__setattr__(self, "tokens", _copy_token_table(self.tokens))


@dataclass(frozen=True, slots=True)
class ThemeCompileResult:
    theme: CompiledTheme | None
    diagnostics: tuple[Diagnostic, ...]

    def __post_init__(self) -> None:
        source = "avui.style.ThemeCompileResult"
        if self.theme is not None and not isinstance(self.theme, CompiledTheme):
            raise _theme_argument(
                "theme compile result theme must be a CompiledTheme or None",
                "theme",
                source,
            )
        diagnostics = _theme_sequence(
            self.diagnostics,
            Diagnostic,
            "diagnostics",
            source,
            "theme compile diagnostics",
            allow_tuple=True,
        )
        object.__setattr__(self, "diagnostics", tuple(diagnostics))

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
    source = "avui.style.compile_theme"
    if not isinstance(theme, Theme):
        raise _theme_argument(
            "compile_theme requires a Theme",
            "theme",
            source,
        )
    if types is not None and not isinstance(types, TypeRegistry):
        raise _theme_argument(
            "compile_theme types must be a TypeRegistry or None",
            "types",
            source,
        )
    (
        tokens,
        source_class_rules,
        source_tag_rules,
        overlays_by_state,
        indicators_by_state,
        source_glyph_sets,
    ) = theme._validate(source)
    theme = Theme(
        name=theme.name,
        version=theme.version,
        tokens=tokens,
        defaults=theme.defaults,
        class_rules=list(source_class_rules),
        tag_rules=list(source_tag_rules),
        overlays=overlays_by_state,
        indicators=indicators_by_state,
        glyph_sets=list(source_glyph_sets),
        requested_glyph_set=theme.requested_glyph_set,
    )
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
            tokens=_copy_token_table(tokens),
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
    source = "avui.style.select_glyph_set"
    selected_sets = _theme_sequence(
        sets,
        GlyphSet,
        "sets",
        source,
        "glyph set collection",
        allow_tuple=True,
    )
    if not selected_sets:
        raise _theme_argument(
            "glyph set collection must not be empty",
            "sets",
            source,
            context={"minimum_items": 1},
        )
    if not isinstance(requested, GlyphSetKind):
        raise _theme_argument(
            "requested glyph set must be a GlyphSetKind",
            "requested",
            source,
        )
    if not isinstance(capabilities, CapabilityProfile):
        raise _theme_argument(
            "capabilities must be a CapabilityProfile",
            "capabilities",
            source,
        )
    if type(force_ascii) is not bool:
        raise _theme_argument(
            "force_ascii must be a boolean",
            "force_ascii",
            source,
        )
    fallback = next(
        (glyph for glyph in selected_sets if glyph.kind is GlyphSetKind.ASCII),
        selected_sets[0],
    )
    if force_ascii or not capabilities.unicode.utf8 or requested is GlyphSetKind.ASCII:
        return fallback
    return next((glyph for glyph in selected_sets if glyph.kind is requested), fallback)


_ATTR_NAMES = (
    ("bold", Attr.BOLD),
    ("dim", Attr.DIM),
    ("italic", Attr.ITALIC),
    ("underline", Attr.UNDERLINE),
    ("reverse", Attr.REVERSE),
    ("blink", Attr.BLINK),
    ("strike", Attr.STRIKE),
    ("underline-double", Attr.UNDERLINE_DOUBLE),
    ("conceal", Attr.CONCEAL),
)


_THEME_JSON_SOURCE = "avui.style.Theme.from_json"


def _mapping(
    value: Any,
    name: str,
    source: str = _THEME_JSON_SOURCE,
) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _theme_argument(
            f"{name} must be an object",
            name,
            source,
        )
    if len(value) > MAX_THEME_ITEMS:
        raise _theme_argument(
            f"{name} exceeds the object-member bound",
            name,
            source,
            context={"maximum_items": MAX_THEME_ITEMS},
        )
    for key in value:
        _theme_text(key, f"{name}.key", source)
    return value


def _array(
    value: Any,
    name: str,
    source: str = _THEME_JSON_SOURCE,
    *,
    maximum_items: int = MAX_THEME_ITEMS,
) -> list[Any]:
    if not isinstance(value, list):
        raise _theme_argument(
            f"{name} must be an array",
            name,
            source,
        )
    if len(value) > maximum_items:
        raise _theme_argument(
            f"{name} exceeds the array bound",
            name,
            source,
            context={"maximum_items": maximum_items},
        )
    return value


def _optional_string(
    value: Any,
    name: str,
    source: str = _THEME_JSON_SOURCE,
) -> str:
    return _theme_text(value, name, source)


def _required_string(
    value: Mapping[str, Any],
    name: str,
    path: str,
    source: str = _THEME_JSON_SOURCE,
) -> str:
    parameter = f"{path}.{name}"
    if name not in value:
        raise _theme_argument(
            f"missing required theme field {name!r}",
            parameter,
            source,
        )
    return _optional_string(value[name], parameter, source)


def _required(
    value: Mapping[str, Any],
    name: str,
    path: str,
    source: str = _THEME_JSON_SOURCE,
) -> Any:
    parameter = f"{path}.{name}"
    if name not in value:
        raise _theme_argument(
            f"missing required theme field {name!r}",
            parameter,
            source,
        )
    return value[name]


def _enum(
    kind: type[_E],
    value: Any,
    name: str,
    source: str = _THEME_JSON_SOURCE,
    description: str | None = None,
) -> _E:
    selected = _theme_text(value, name, source)
    try:
        return kind(selected)
    except ValueError as error:
        label = description or name
        raise _theme_argument(
            f"unknown {label} {selected!r}",
            name,
            source,
        ) from error


def _attrs_to_json(attrs: Attr) -> list[str]:
    return [name for name, attribute in _ATTR_NAMES if attrs & attribute]


def _attrs_from_json(
    value: Any,
    path: str = "attrs",
    source: str = _THEME_JSON_SOURCE,
) -> Attr:
    attrs = Attr.NONE
    seen: set[str] = set()
    for index, value_name in enumerate(
        _array(value, path, source, maximum_items=len(_ATTR_NAMES))
    ):
        parameter = f"{path}[{index}]"
        name = _theme_text(value_name, parameter, source)
        if name in seen:
            raise _theme_argument(
                f"duplicate theme attribute {name!r}",
                parameter,
                source,
            )
        seen.add(name)
        try:
            attrs |= next(
                attribute for candidate, attribute in _ATTR_NAMES if candidate == name
            )
        except StopIteration as error:
            raise _theme_argument(
                f"unknown theme attribute {name!r}",
                parameter,
                source,
            ) from error
    return attrs


def _style_to_json(
    style: Style | None,
    path: str = "tokens",
    source: str = "avui.style.Theme.to_json",
) -> dict[str, Any]:
    if style is None:
        raise _theme_argument(
            "theme token style is missing",
            path,
            source,
        )
    output: dict[str, Any] = {}
    if style.fg is not None:
        output["fg"] = color_to_json(style.fg)
    if style.bg is not None:
        output["bg"] = color_to_json(style.bg)
    if style.attrs:
        output["attrs"] = _attrs_to_json(style.attrs)
    return output


def _style_from_json(
    value: Any,
    path: str = "style",
    source: str = _THEME_JSON_SOURCE,
) -> Style:
    encoded = _mapping(value, path, source)
    try:
        foreground = color_from_json(encoded["fg"]) if "fg" in encoded else None
    except (TypeError, ValueError) as error:
        raise _theme_argument(
            "invalid theme foreground color",
            f"{path}.fg",
            source,
        ) from error
    try:
        background = color_from_json(encoded["bg"]) if "bg" in encoded else None
    except (TypeError, ValueError) as error:
        raise _theme_argument(
            "invalid theme background color",
            f"{path}.bg",
            source,
        ) from error
    return Style(
        foreground,
        background,
        (
            _attrs_from_json(encoded["attrs"], f"{path}.attrs", source)
            if "attrs" in encoded
            else Attr.NONE
        ),
    )


def _color_ref_to_json(reference: ColorRef) -> Any:
    if reference.token is not None:
        return {"token": reference.token}
    if reference.color is not None:
        return color_to_json(reference.color)
    return None


def _color_ref_from_json(
    value: Any,
    path: str,
    source: str = _THEME_JSON_SOURCE,
) -> ColorRef:
    if isinstance(value, dict) and "token" in value:
        encoded = _mapping(value, path, source)
        name = normalize_token_name(
            _optional_string(encoded["token"], f"{path}.token", source)
        )
        if name is None:
            raise _theme_argument(
                "invalid token name in color reference",
                f"{path}.token",
                source,
            )
        return ColorRef(token=name)
    try:
        return ColorRef(color=color_from_json(value))
    except (TypeError, ValueError) as error:
        raise _theme_argument(
            "invalid theme color reference",
            path,
            source,
        ) from error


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


def _patch_from_json(
    value: Any,
    path: str = "style",
    source: str = _THEME_JSON_SOURCE,
) -> StylePatch:
    encoded = _mapping(value, path, source)
    token: str | None = None
    if "token" in encoded:
        token = normalize_token_name(
            _optional_string(encoded["token"], f"{path}.token", source)
        )
        if token is None:
            raise _theme_argument(
                "invalid style patch token name",
                f"{path}.token",
                source,
            )
    return StylePatch(
        token,
        (
            _color_ref_from_json(encoded["fg"], f"{path}.fg", source)
            if "fg" in encoded
            else None
        ),
        (
            _color_ref_from_json(encoded["bg"], f"{path}.bg", source)
            if "bg" in encoded
            else None
        ),
        (
            _attrs_from_json(encoded["attrs"], f"{path}.attrs", source)
            if "attrs" in encoded
            else Attr.NONE
        ),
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


def _indicator_from_json(
    value: Any,
    path: str = "indicator",
    source: str = _THEME_JSON_SOURCE,
) -> StateIndicator:
    encoded = _mapping(value, path, source)
    return StateIndicator(
        (
            _attrs_from_json(encoded["attrs"], f"{path}.attrs", source)
            if "attrs" in encoded
            else Attr.NONE
        ),
        (
            _optional_string(encoded["glyph"], f"{path}.glyph", source)
            if "glyph" in encoded
            else None
        ),
        _enum(
            BorderWeight,
            encoded["border"],
            f"{path}.border",
            source,
            "border weight",
        )
        if "border" in encoded
        else None,
    )


def _theme_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    source = "avui.style.Theme.deserialize"
    if len(pairs) > MAX_THEME_ITEMS:
        raise _theme_argument(
            "theme JSON object exceeds the member bound",
            "payload",
            source,
            context={"maximum_items": MAX_THEME_ITEMS},
        )
    output: dict[str, Any] = {}
    for key, value in pairs:
        _theme_text(key, "payload.object_key", source)
        if key in output:
            raise _theme_argument(
                "theme JSON contains a duplicate object key",
                "payload",
                source,
                context={"duplicate_key_bytes": len(key.encode("utf-8"))},
            )
        output[key] = value
    return output


def _reject_json_constant(value: str) -> None:
    raise _theme_argument(
        "theme JSON must not contain non-finite numbers",
        "payload",
        "avui.style.Theme.deserialize",
        context={"constant": value},
    )


# --- Bundled theme catalog (AVUI-STY-010; file 11 §F4) ---
# Ten curated `avui.theme/v1` documents shared byte-for-byte with the C++
# realization (resources/themes/ in both trees). Loading is a lazy,
# side-effect-free read; installing the result follows the STY-007 atomic
# contract through the existing set_theme/themes: machinery.

THEME_CATALOG_SCHEMA = "avui.themes/v1"

_BUILTIN_THEME_NAMES = (
    "avui-default",
    "avui-light",
    "avui-high-contrast",
    "solarized-dark",
    "solarized-light",
    "gruvbox-dark",
    "nord",
    "dracula",
    "monokai",
    "flexoki",
)

_BUILTIN_THEME_CACHE: dict[tuple[str, bool], CompiledTheme] = {}


def builtin_theme_names() -> tuple[str, ...]:
    """The bundled catalog names, in catalog order (AVUI-STY-010)."""

    return _BUILTIN_THEME_NAMES


def _builtin_theme_candidates(name: str) -> list[Path]:
    """Ordered catalog file candidates (package first, source tree fallback).

    The catalog ships inside the package (``avui/resources/themes/``) so an
    installed distribution needs no source checkout — the same candidate
    order the i18n catalog uses (AVUI-I18N-001).
    """

    package_root = Path(__file__).resolve().parents[1]
    return [
        package_root / "resources" / "themes" / f"{name}.json",
        package_root.parents[1] / "resources" / "themes" / f"{name}.json",
    ]


def load_builtin_theme(name: str, *, force_ascii: bool = False) -> CompiledTheme:
    """Load and compile one bundled catalog theme (AVUI-STY-010).

    Unknown names fail with a structured ``theme.unknown_builtin``
    ArgumentError; a corrupt catalog file surfaces the existing compile
    diagnostics. Results are cached per (name, force_ascii).
    """

    source = "avui.style.load_builtin_theme"
    if not isinstance(name, str) or not name:
        raise _theme_argument(
            "builtin theme name must be non-empty text",
            "name",
            source,
        )
    if type(force_ascii) is not bool:
        raise _theme_argument(
            "force_ascii must be a boolean",
            "force_ascii",
            source,
        )
    if name not in _BUILTIN_THEME_NAMES:
        raise _theme_argument(
            f"unknown builtin theme {name!r}",
            "name",
            source,
            context={"code": "theme.unknown_builtin", "name": name},
        )
    key = (name, force_ascii)
    cached = _BUILTIN_THEME_CACHE.get(key)
    if cached is not None:
        return cached
    selected = next(
        (path for path in _builtin_theme_candidates(name) if path.is_file()),
        None,
    )
    if selected is None:
        raise _theme_argument(
            f"builtin theme file for {name!r} is missing",
            "name",
            source,
            context={"code": "theme.catalog_missing", "name": name},
        )
    payload = _theme_text(
        selected.read_text(encoding="utf-8"),
        "payload",
        source,
        maximum_bytes=MAX_THEME_PAYLOAD_BYTES,
    )
    theme = Theme.deserialize(payload)
    if force_ascii:
        theme.requested_glyph_set = GlyphSetKind.ASCII
    compiled = compile_theme(theme)
    if compiled.theme is None:
        first = next(iter(compiled.diagnostics), None)
        raise _theme_argument(
            f"builtin theme {name!r} failed to compile",
            "name",
            source,
            context={
                "code": first.code if first is not None else "style.theme",
                "name": name,
            },
        )
    _BUILTIN_THEME_CACHE[key] = compiled.theme
    return compiled.theme


# --- Programmatic theme derivation (AVUI-STY-011; file 11 §F5) ---
# MIRRORS the user-observable contract of textual's ColorSystem.generate
# (seed → complete, installable theme) over AVUI's fixed token
# vocabulary; recorded differences: no ~120 CSS variables, the shade ladder
# walks Lab lightness (CIE76 truth, not HSL), and no string colors in or
# out. The derived document is all-ASCII (ASCII glyph set, attribute-only
# indicators), so both runtimes serialize it byte-identically.

# One ladder step = this fraction of the full Lab lightness range
# (textual's luminosity spread; §F5 provenance).
LUMINOSITY_SPREAD = 0.15

# Neutral roles carry this fraction of the seed's chroma at fixed lightness
# anchors, so surfaces read as faint tints of the accent instead of
# pure grays. Anchors are (dark, light) per role.
_NEUTRAL_CHROMA = 0.15
_NEUTRAL_LIGHTNESS = {
    True: {"surface": 12.0, "surface-alt": 19.0, "text": 93.0,
           "text-muted": 64.0},
    False: {"surface": 96.0, "surface-alt": 90.0, "text": 17.0,
           "text-muted": 45.0},
}

# Fixed state anchors (identical literals in the C++ twin).
_STATE_ANCHORS = {
    True: {"error": (215, 95, 95), "stale": (94, 104, 117),
           "disabled": (108, 108, 108)},
    False: {"error": (175, 40, 40), "stale": (110, 118, 129),
           "disabled": (152, 152, 152)},
}

_DERIVED_VERSION = "1.0.0"


def _lab_to_rgb(
    lightness: float, a: float, b: float
) -> tuple[int, int, int]:
    """Inverse of render's CIE76 Lab conversion (D65), channel-rounded."""

    fy = (lightness + 16.0) / 116.0
    fx = fy + a / 500.0
    fz = fy - b / 200.0

    def inverse(value: float) -> float:
        cube = value * value * value
        return cube if cube > 0.008856 else (value - 16.0 / 116.0) / 7.787

    x = inverse(fx) * 95.047
    y = inverse(fy) * 100.0
    z = inverse(fz) * 108.883
    linear_r = (x * 3.2406 + y * -1.5372 + z * -0.4986) / 100.0
    linear_g = (x * -0.9689 + y * 1.8758 + z * 0.0415) / 100.0
    linear_b = (x * 0.0557 + y * -0.2040 + z * 1.0570) / 100.0
    channels = []
    for value in (linear_r, linear_g, linear_b):
        scaled = (
            12.92 * value
            if value <= 0.0031308
            else 1.055 * value ** (1.0 / 2.4) - 0.055
        )
        channels.append(min(255, max(0, math.floor(scaled * 255.0 + 0.5))))
    return channels[0], channels[1], channels[2]


def _lab_shade(lab: tuple[float, float, float], lightness: float,
              chroma_scale: float = 1.0) -> tuple[int, int, int]:
    """One Lab-lightness shift of `lab` (chroma scaled by `chroma_scale`)."""

    _, a, b = lab
    target = min(100.0, max(0.0, lightness))
    return _lab_to_rgb(target, a * chroma_scale, b * chroma_scale)


def derive_theme(name: str, seed: Color, *, dark: bool = True) -> Theme:
    """Derive a complete theme from one seed color (AVUI-STY-011; §F5).

    Pure and deterministic: the same ``(name, seed, dark)`` always produces
    the same document, and ``serialize()`` is byte-stable. NAMED and
    INDEXED seeds resolve through the active 16-color profile table first;
    a DEFAULT seed fails with ``style.invalid_seed_color``.
    """

    source = "avui.style.derive_theme"
    _theme_text(name, "name", source, allow_empty=False)
    if not isinstance(seed, Color):
        raise _theme_argument(
            "derive_theme seed must be a Color", "seed", source,
        )
    if type(dark) is not bool:
        raise _theme_argument(
            "derive_theme dark must be a boolean", "dark", source,
        )
    if seed.kind is ColorKind.DEFAULT:
        raise _theme_argument(
            "seed color must not be DEFAULT",
            "seed",
            source,
            context={"code": "style.invalid_seed_color", "kind": "default"},
        )
    if seed.kind is ColorKind.NAMED or seed.kind is ColorKind.INDEXED:
        # The active 16-color profile table resolves the seed first (STY-014
        # will make the table selectable; today it is _SYSTEM_16).
        red, green, blue = xterm_256_rgb(seed.index)
    else:
        red, green, blue = seed.red, seed.green, seed.blue

    lab = _rgb_to_lab(red, green, blue)
    step = LUMINOSITY_SPREAD * 100.0
    tokens: dict[str, tuple[int, int, int]] = {}

    # The 7-shade accent ladder (§F5: lighten-3..1, seed, darken-1..3).
    tokens["accent"] = (red, green, blue)
    for rung in (1, 2, 3):
        tokens[f"accent.lighten-{rung}"] = _lab_shade(lab, lab[0] + rung * step)
        tokens[f"accent.darken-{rung}"] = _lab_shade(lab, lab[0] - rung * step)

    # Neutrals: fixed lightness anchors carrying a fraction of the chroma.
    for role, target in _NEUTRAL_LIGHTNESS[dark].items():
        tokens[role] = _lab_shade(lab, target, _NEUTRAL_CHROMA)

    # State roles: fixed anchors plus the seed-adjacent selection/cursor.
    tokens.update(_STATE_ANCHORS[dark])
    tokens["selection"] = tokens[
        "accent.lighten-1" if dark else "accent.darken-1"
    ]
    tokens["cursor"] = tokens["text"]

    table = TokenTable()
    for token_name, (channel_r, channel_g, channel_b) in tokens.items():
        if not table.define(
            token_name, Style(fg=Color.rgb(channel_r, channel_g, channel_b))
        ):
            raise _theme_argument(
                f"derived token {token_name!r} was rejected",
                "tokens",
                source,
                context={"code": "style.invalid_seed_color", "name": token_name},
            )
    return Theme(
        name=name,
        version=_DERIVED_VERSION,
        tokens=table,
        defaults=StylePatch(
            fg=ColorRef(token="text"),
            bg=ColorRef(token="surface"),
        ),
        requested_glyph_set=GlyphSetKind.ASCII,
    )
