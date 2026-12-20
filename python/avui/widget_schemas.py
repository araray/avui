"""Registered Draft 2020-12 schemas for the core widget catalog."""

from __future__ import annotations

from functools import lru_cache
from types import MappingProxyType
from typing import Any, Mapping


def _defaulted(rule: dict[str, Any], value: Any) -> dict[str, Any]:
    return {**rule, "default": value}


def _bindable(rule: dict[str, Any]) -> dict[str, Any]:
    return {**rule, "x-avui-binding": "read-write"}


def _writable(rule: dict[str, Any]) -> dict[str, Any]:
    return {**rule, "x-avui-binding": "write"}


def _string() -> dict[str, Any]:
    return {"type": "string"}


def _nonempty_string() -> dict[str, Any]:
    return {"type": "string", "minLength": 1}


def _boolean(initial: bool) -> dict[str, Any]:
    return _defaulted({"type": "boolean"}, initial)


def _integer(initial: int, minimum: int = 0) -> dict[str, Any]:
    return _defaulted({"type": "integer", "minimum": minimum}, initial)


def _number(initial: float) -> dict[str, Any]:
    return _defaulted({"type": "number"}, initial)


def _enum(choices: list[str], initial: str) -> dict[str, Any]:
    return _defaulted({"enum": choices}, initial)


def _string_array() -> dict[str, Any]:
    return {
        "type": "array",
        "items": _nonempty_string(),
        "uniqueItems": True,
    }


def _common_properties(name: str) -> dict[str, Any]:
    return {
        "type": {"const": name},
        "id": {
            "type": "string",
            "pattern": "^[A-Za-z][A-Za-z0-9._/-]{0,127}$",
        },
        "tags": _string_array(),
        "classes": _string_array(),
        "constraints": {"type": "object"},
        "style": {"type": "object"},
        "theme": _nonempty_string(),
    }


def _widget_schema(
    name: str, specific: dict[str, Any], container: bool = False
) -> dict[str, Any]:
    properties = _common_properties(name)
    if container:
        properties.update({"children": {"type": "array"}, "slots": {"type": "object"}})
        properties.update(_loading_overlay_properties())
    properties.update(specific)
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": f"avui.widget/{name}.config/v1",
        "title": f"AVUI {name} widget config",
        "type": "object",
        "properties": properties,
        "patternProperties": {"^x-[A-Za-z0-9][A-Za-z0-9._-]*$": True},
        "additionalProperties": False,
        "required": ["type", "id"],
    }


# OBS-022: every schema whose widget renders presentation states accepts the
# animated LOADING keys (the registry bounds names at runtime; the schema
# stays a plain string so custom registered spinners need no schema edit).
_DATA_SPINNER_SCHEMA_NAMES = (
    "agent-diff-view",
    "agent-graph",
    "agent-transcript",
    "agent-tool-inspector",
    "canvas",
    "command-palette",
    "list-view",
    "markdown-view",
    "menu",
    "progress-bar",
    "select",
    "status-bar",
    "table",
    "text-view",
    "tree-view",
)


def _animated_loading_properties() -> dict[str, Any]:
    return {
        "animated_loading": _bindable(_boolean(False)),
        "spinner": _bindable(_defaulted(_string(), "dots")),
    }


def _loading_overlay_properties() -> dict[str, Any]:
    """AVUI-WID-056: the declarative loading overlay, on every container."""
    return {
        "loading": _bindable(_boolean(False)),
        "spinner": _bindable(_defaulted(_string(), "dots")),
    }


def _length_array() -> dict[str, Any]:
    return {
        "type": "array",
        "items": {"type": ["integer", "string", "object"]},
    }


def _boolean_form_schema(name: str) -> dict[str, Any]:
    return _widget_schema(
        name,
        {
            "checked": _bindable(_boolean(False)),
            "label": _bindable(_defaulted(_string(), "")),
            "command": _bindable(_defaulted(_string(), "")),
            "invalid": _bindable(_boolean(False)),
            "disabled": _bindable(_boolean(False)),
        },
    )


def _radio_group_schema() -> dict[str, Any]:
    option = {
        "type": "object",
        "properties": {
            "value": {"type": "string", "minLength": 1, "maxLength": 128},
            "label": {"type": "string", "maxLength": 64 * 1024},
            "disabled": _boolean(False),
        },
        "additionalProperties": False,
        "required": ["value", "label"],
    }
    return _widget_schema(
        "radio-group",
        {
            "label": _bindable(_defaulted(_string(), "")),
            "options": _bindable(
                _defaulted(
                    {"type": "array", "items": option, "maxItems": 1024}, []
                )
            ),
            "value": _bindable(
                _defaulted({"type": "string", "maxLength": 128}, "")
            ),
            "command": _bindable(_defaulted(_string(), "")),
            "invalid": _bindable(_boolean(False)),
            "disabled": _bindable(_boolean(False)),
        },
    )


def _dialog_schema() -> dict[str, Any]:
    action = {
        "type": "object",
        "properties": {
            "label": {"type": "string", "maxLength": 4096},
            "command": _string(),
            "args": _defaulted({"type": "object"}, {}),
            "role": _enum(["ordinary", "default", "cancel"], "ordinary"),
            "variant": _enum(["default", "primary", "danger"], "default"),
        },
        "additionalProperties": False,
    }
    return _widget_schema(
        "dialog",
        {
            "title": _bindable(_defaulted(_string(), "")),
            "body": _bindable(
                _defaulted({"type": ["string", "object"]}, "")
            ),
            "actions": _bindable(
                _defaulted(
                    {"type": "array", "items": action, "maxItems": 32}, []
                )
            ),
            "modal": _bindable(_boolean(True)),
            "dismiss_policy": _bindable(_enum(["reject", "dismiss"], "reject")),
        },
    )


def _choice_surface_schema(
    name: str, *, filtering: bool, menu: bool
) -> dict[str, Any]:
    properties: dict[str, Any] = {
        "items": _nonempty_string(),
        "placeholder": _bindable(_defaulted(_string(), "")),
    }
    if filtering:
        properties["filter"] = _bindable(_defaulted(_string(), ""))
    if menu:
        scalar_key = {"type": ["string", "number", "boolean"]}
        properties["separators"] = _defaulted(
            {
                "type": "array",
                "items": scalar_key,
                "uniqueItems": True,
                "maxItems": 4096,
            },
            [],
        )
        properties["submenus"] = _defaulted(
            {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "parent": scalar_key,
                        "items": {
                            "type": "array",
                            "items": {"type": "object"},
                            "maxItems": 4096,
                        },
                    },
                    "additionalProperties": False,
                    "required": ["parent", "items"],
                },
                "maxItems": 4096,
            },
            [],
        )
    return _widget_schema(name, properties)


def _status_bar_schema() -> dict[str, Any]:
    field = {
        "type": "object",
        "properties": {
            "id": {"type": "string", "minLength": 1, "maxLength": 128},
            "text": _defaulted(
                {"type": "string", "maxLength": 4096}, ""
            ),
            "align": _enum(["left", "center", "right"], "left"),
            "width": _defaulted(
                {
                    "anyOf": [
                        {"enum": ["auto", "flex"]},
                        {"type": "integer", "minimum": 1, "maximum": 4096},
                    ]
                },
                "auto",
            ),
            "state": _enum(
                [
                    "normal",
                    "empty",
                    "loading",
                    "stale",
                    "degraded",
                    "error",
                    "unavailable",
                    "permission-denied",
                ],
                "normal",
            ),
            "detail": _defaulted(
                {"type": "string", "maxLength": 4096}, ""
            ),
        },
        "additionalProperties": False,
        "required": ["id"],
    }
    return _widget_schema(
        "status-bar",
        {
            "fields": _bindable(
                _defaulted(
                    {"type": "array", "items": field, "maxItems": 32}, []
                )
            )
        },
    )


def _notification_center_schema() -> dict[str, Any]:
    styles = {
        "info": "notification-info",
        "success": "notification-success",
        "warning": "notification-warning",
        "error": "notification-error",
        "critical": "notification-critical",
    }
    style_properties = {
        name: _defaulted(
            {
                "type": "string",
                "pattern": "^[a-z0-9][a-z0-9._:-]{0,127}$",
            },
            value,
        )
        for name, value in styles.items()
    }
    severities = ["info", "success", "warning", "error", "critical"]
    return _widget_schema(
        "notification-center",
        {
            "max_visible": _bindable(
                _defaulted(
                    {"type": "integer", "minimum": 1, "maximum": 32}, 3
                )
            ),
            "duration": _bindable(
                _defaulted(
                    {"type": "number", "minimum": 0, "maximum": 3600}, 5.0
                )
            ),
            "severity_styles": _bindable(
                _defaulted(
                    {
                        "type": "object",
                        "properties": style_properties,
                        "additionalProperties": False,
                    },
                    styles,
                )
            ),
            "position": _bindable(
                _enum(
                    ["top-left", "top-right", "bottom-left", "bottom-right"],
                    "top-right",
                )
            ),
            "muted_severities": _bindable(
                _defaulted(
                    {
                        "type": "array",
                        "items": {"enum": severities},
                        "uniqueItems": True,
                        "maxItems": 5,
                    },
                    [],
                )
            ),
        },
    )


def _canvas_schema() -> dict[str, Any]:
    schema = _widget_schema(
        "canvas",
        {
            "renderer": _bindable(
                {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 128,
                    "pattern": "^[a-z0-9]+(-[a-z0-9]+)*$",
                }
            ),
            "series": _bindable(
                _defaulted(
                    {"type": "array", "items": {"type": "number"}, "maxItems": 1024},
                    [],
                )
            ),
        },
    )
    schema["required"].append("renderer")
    return schema


def _flex_schema() -> dict[str, Any]:
    weight = {"type": "integer", "minimum": 0, "maximum": 10_000}
    item = {
        "type": "object",
        "properties": {
            "grow": _defaulted(weight, 0),
            "shrink": _defaulted(weight, 1),
            "align_self": _enum(
                ["auto", "stretch", "start", "center", "end"], "auto"
            ),
        },
        "additionalProperties": False,
    }
    return _widget_schema(
        "flex",
        {
            "axis": _writable(_enum(["horizontal", "vertical"], "horizontal")),
            "gap": _writable(_integer(0)),
            "justify": _writable(
                _enum(["start", "center", "end", "space-between"], "start")
            ),
            "align_items": _writable(
                _enum(["stretch", "start", "center", "end"], "stretch")
            ),
            "items": _writable(
                _defaulted(
                    {"type": "array", "items": item, "maxItems": 4096}, []
                )
            ),
        },
        True,
    )


def _frame_schema() -> dict[str, Any]:
    schema = _widget_schema(
        "frame",
        {
            "title": _bindable(
                _defaulted({"type": "string", "maxLength": 4096}, "")
            ),
            "footer": _bindable(
                _defaulted({"type": "string", "maxLength": 4096}, "")
            ),
            "padding": _bindable(
                _defaulted(
                    {"type": "integer", "minimum": 0, "maximum": 4096}, 0
                )
            ),
            "children": {"type": "array", "minItems": 1, "maxItems": 1},
            "slots": {"type": "object", "maxProperties": 0},
        },
        True,
    )
    schema["required"].append("children")
    return schema


def _tabs_schema() -> dict[str, Any]:
    schema = _widget_schema(
        "tabs",
        {
            "active_index": _bindable(
                _defaulted(
                    {"type": "integer", "minimum": 0, "maximum": 4095}, 0
                )
            ),
            "children": {"type": "array", "minItems": 1, "maxItems": 4096},
            "slots": {"type": "object", "maxProperties": 0},
        },
        True,
    )
    schema["required"].append("children")
    return schema


def _split_schema() -> dict[str, Any]:
    positive = {"type": "integer", "minimum": 1, "maximum": 1_000_000}
    schema = _widget_schema(
        "split",
        {
            "axis": _writable(_enum(["horizontal", "vertical"], "horizontal")),
            "weights": _writable(
                _defaulted(
                    {"type": "array", "items": positive, "maxItems": 4096}, []
                )
            ),
            "minima": _writable(
                _defaulted(
                    {"type": "array", "items": positive, "maxItems": 4096}, []
                )
            ),
            "children": {"type": "array", "minItems": 2, "maxItems": 4096},
            "slots": {"type": "object", "maxProperties": 0},
        },
        True,
    )
    schema["required"].append("children")
    return schema


def _grid_schema() -> dict[str, Any]:
    tracks = {**_length_array(), "maxItems": 4096}
    placement = {
        "type": "object",
        "properties": {
            "row": {"type": "integer", "minimum": 0, "maximum": 4095},
            "column": {"type": "integer", "minimum": 0, "maximum": 4095},
            "row_span": _defaulted(
                {"type": "integer", "minimum": 1, "maximum": 4096}, 1
            ),
            "column_span": _defaulted(
                {"type": "integer", "minimum": 1, "maximum": 4096}, 1
            ),
        },
        "additionalProperties": False,
        "required": ["row", "column"],
    }
    return _widget_schema(
        "grid",
        {
            "rows": _writable(_defaulted(tracks, [])),
            "columns": _writable(_defaulted(tracks, [])),
            "row_gap": _writable(_integer(0)),
            "column_gap": _writable(_integer(0)),
            "placements": _writable(
                _defaulted(
                    {"type": "array", "items": placement, "maxItems": 4096}, []
                )
            ),
        },
        True,
    )


@lru_cache(maxsize=1)
def builtin_widget_config_schemas() -> Mapping[str, Mapping[str, Any]]:
    """Return the schema documents attached to the typed registrations."""

    schemas: dict[str, dict[str, Any]] = {
        "agent-approval": _widget_schema("agent-approval", {}),
        "agent-composer": _widget_schema(
            "agent-composer",
            {
                "wrap": _bindable(_enum(["none", "char", "word"], "word")),
                "align": _bindable(_enum(["left", "center", "right"], "left")),
                "line_numbers": _bindable(_boolean(False)),
                "selectable": _bindable(_boolean(True)),
                "history_capacity": _bindable(
                    {**_integer(500, 1), "maximum": 10_000}
                ),
                "undo_capacity": _bindable(
                    {**_integer(100, 1), "maximum": 10_000}
                ),
                "undo_bytes": _bindable(
                    {**_integer(8 << 20, 1), "maximum": 64 << 20}
                ),
                "max_paste_bytes": _bindable(
                    {**_integer(256 << 10, 1), "maximum": (1 << 20) - 1}
                ),
                "completion_budget_ms": _bindable(
                    {**_integer(200, 1), "maximum": 5_000}
                ),
                "completion_candidates": _bindable(
                    {**_integer(200, 1), "maximum": 1_000}
                ),
                "completion_adapter": _bindable(
                    _defaulted({"type": "string", "maxLength": 128}, "")
                ),
                "highlight_transform": _bindable(
                    _defaulted({"type": "string", "maxLength": 128}, "")
                ),
                "persist_history": _bindable(_boolean(True)),
                "persist_draft": _bindable(_boolean(False)),
                "highlight": _defaulted({"type": "array"}, []),
            },
        ),
        "agent-transcript": _widget_schema(
            "agent-transcript",
            {
                "wrap": _bindable(_enum(["none", "char", "word"], "word")),
                "align": _bindable(_enum(["left", "center", "right"], "left")),
                "follow": _bindable(_boolean(True)),
                "line_numbers": _bindable(_boolean(False)),
                "parse_ansi": _bindable(_boolean(False)),
                "selectable": _bindable(_boolean(True)),
                "timestamp_mode": _bindable(
                    _enum(["absolute", "relative"], "absolute")
                ),
                "persist_content": _bindable(_boolean(False)),
                "highlight": _defaulted({"type": "array"}, []),
            },
        ),
        "agent-tool-inspector": _widget_schema("agent-tool-inspector", {}),
        "agent-diff-view": _widget_schema(
            "agent-diff-view",
            {"mode": _bindable(_enum(["inline", "side-by-side"], "inline"))},
        ),
        "agent-graph": _widget_schema("agent-graph", {}),
        "label": _widget_schema(
            "label",
            {
                "text": _bindable(_defaulted(_string(), "")),
                "align": _bindable(_enum(["left", "center", "right"], "left")),
                "ellipsis": _bindable(_enum(["end", "start", "middle", "none"], "end")),
                "max_length": _bindable(_integer(0)),
                "selectable": _bindable(_boolean(False)),
                "marquee": _bindable(_boolean(False)),
                "marquee_speed": _bindable(
                    _defaulted({"type": "number", "exclusiveMinimum": 0}, 5.0)
                ),
                "marquee_gap": _bindable(_integer(2)),
                "marquee_mode": _bindable(_enum(["loop", "bounce"], "loop")),
            },
        ),
        "button": _widget_schema(
            "button",
            {
                "text": _bindable(_defaulted(_string(), "")),
                "command": _bindable(_defaulted(_string(), "")),
                "command_args": _bindable(_defaulted({"type": "object"}, {})),
                "variant": _bindable(
                    _enum(["default", "primary", "danger"], "default")
                ),
                "confirm": _bindable(_defaulted(_string(), "")),
                "disabled": _bindable(_boolean(False)),
            },
        ),
        "canvas": _canvas_schema(),
        "checkbox": _boolean_form_schema("checkbox"),
        "command-palette": _choice_surface_schema(
            "command-palette", filtering=True, menu=False
        ),
        "dialog": _dialog_schema(),
        "flex": _flex_schema(),
        "frame": _frame_schema(),
        "grid": _grid_schema(),
        "split": _split_schema(),
        "tabs": _tabs_schema(),
        "text-input": _widget_schema(
            "text-input",
            {
                "value": _bindable(_defaulted(_string(), "")),
                "placeholder": _bindable(_defaulted(_string(), "")),
                "read_only": _bindable(_boolean(False)),
                "password": _bindable(_boolean(False)),
                "validate": _bindable(_defaulted(_string(), "")),
                "max_length": _bindable(_integer(0)),
                "mode": _bindable(
                    _enum(["controlled", "uncontrolled"], "uncontrolled")
                ),
            },
        ),
        "text-area": _widget_schema(
            "text-area",
            {
                "wrap": _bindable(_enum(["none", "char", "word"], "word")),
                "align": _bindable(_enum(["left", "center", "right"], "left")),
                "line_numbers": _bindable(_boolean(False)),
                "selectable": _bindable(_boolean(True)),
                "highlight": _defaulted({"type": "array"}, []),
                "buffer": {"type": ["string", "object"]},
            },
        ),
        "text-view": _widget_schema(
            "text-view",
            {
                "model": _nonempty_string(),
                "wrap": _bindable(_enum(["none", "char", "word"], "word")),
                "align": _bindable(_enum(["left", "center", "right"], "left")),
                "follow": _bindable(_boolean(False)),
                "line_numbers": _bindable(_boolean(False)),
                "parse_ansi": _bindable(_boolean(False)),
                "selectable": _bindable(_boolean(True)),
                "highlight": _defaulted({"type": "array"}, []),
                "buffer": {"type": ["string", "object"]},
            },
        ),
        "markdown-view": _widget_schema(
            "markdown-view",
            {
                "source": _nonempty_string(),
                "wrap": _bindable(_enum(["none", "char", "word"], "word")),
                "max_blocks": _bindable(
                    _defaulted(
                        {"type": "integer", "minimum": 16, "maximum": 4096}, 256
                    )
                ),
                "toc": _bindable(_boolean(False)),
                "anchors": _bindable(_boolean(True)),
                "follow": _bindable(_boolean(True)),
                "highlight_theme": _bindable(_defaulted(_string(), "")),
            },
        ),
        "progress-bar": _widget_schema(
            "progress-bar",
            {
                "model": _nonempty_string(),
                "min": _bindable(_number(0.0)),
                "max": _bindable(_number(100.0)),
                "value": _bindable(_number(0.0)),
                "clamp_policy": _bindable(_enum(["clamp", "error"], "clamp")),
                "indeterminate": _bindable(_boolean(False)),
                "label": _bindable(_defaulted(_string(), "")),
                "formatter": _bindable(_defaulted(_string(), "")),
                "detail_fields": _bindable(
                    _defaulted(
                        {"type": "array", "items": _nonempty_string(), "maxItems": 4},
                        [],
                    )
                ),
                "orientation": _bindable(_enum(["horizontal"], "horizontal")),
            },
        ),
        "radio-group": _radio_group_schema(),
        "list-view": _widget_schema(
            "list-view",
            {
                "model": _nonempty_string(),
                "items": _nonempty_string(),
                "row_key": _nonempty_string(),
                "selection": _bindable(_enum(["none", "single", "multi"], "single")),
                "sort": _bindable(_enum(["none", "asc", "desc", "natural"], "none")),
                "filter": _bindable(_defaulted(_string(), "")),
                "filter_mode": _bindable(
                    _enum(["regex", "substring", "fuzzy"], "substring")
                ),
                "filter_case": _bindable(
                    _enum(["smart", "sensitive", "insensitive"], "smart")
                ),
                "show_count": _bindable(_boolean(False)),
                "empty_text": _bindable(_defaulted(_string(), "(empty)")),
                "item_renderer": _bindable(_defaulted(_string(), "")),
            },
        ),
        "menu": _choice_surface_schema("menu", filtering=False, menu=True),
        "notification-center": _notification_center_schema(),
        "table": _widget_schema(
            "table",
            {
                "model": _nonempty_string(),
                "columns": _writable(_defaulted({"type": "array"}, [])),
                "header": _bindable(_boolean(True)),
                "grid": _bindable(_boolean(False)),
                "zebra": _bindable(_boolean(False)),
                "selection": _bindable(
                    _enum(["none", "row", "multi_row", "cell"], "row")
                ),
                "sort": _writable(_defaulted({"type": "array"}, [])),
                "filter": _bindable({"type": ["string", "object"]}),
                "filter_mode": _bindable(_enum(["substring", "regex"], "substring")),
                "pin_columns": _bindable(
                    _defaulted({"type": "integer", "minimum": 0, "maximum": 4096}, 0)
                ),
                "row_key": _nonempty_string(),
                "show_counts": _bindable(_boolean(False)),
                "renderers": _defaulted({"type": "object"}, {}),
                "conditional_styles": {"type": "array", "maxItems": 256},
                "row_renderer": _bindable(_defaulted(_string(), "")),
                "extra_cells": _bindable(_enum(["ignore", "surface"], "ignore")),
            },
        ),
        "stack": _widget_schema(
            "stack",
            {
                "axis": _writable(_enum(["vertical", "horizontal"], "vertical")),
                "gap": _writable(_integer(0)),
                "cross_fill": _writable(_boolean(True)),
                "tracks": _writable(_defaulted(_length_array(), [])),
            },
            True,
        ),
        "status-bar": _status_bar_schema(),
        "dock": _widget_schema(
            "dock",
            {
                "edges": _writable(
                    _defaulted(
                        {
                            "type": "array",
                            "items": {
                                "enum": ["top", "bottom", "left", "right", "fill"]
                            },
                        },
                        [],
                    )
                ),
                "extents": _writable(_defaulted(_length_array(), [])),
            },
            True,
        ),
        "overlay": _widget_schema(
            "overlay",
            {
                "placements": _writable(
                    _defaulted(
                        {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "x": {"type": "integer"},
                                    "y": {"type": "integer"},
                                    "width": {"type": "integer", "minimum": 0},
                                    "height": {"type": "integer", "minimum": 0},
                                },
                                "additionalProperties": False,
                                "required": ["x", "y", "width", "height"],
                            },
                        },
                        [],
                    )
                )
            },
            True,
        ),
        "scroll-view": _widget_schema(
            "scroll-view",
            {
                "scroll_x": _writable(_boolean(False)),
                "scroll_y": _writable(_boolean(True)),
                "offset_x": _writable(_integer(0)),
                "offset_y": _writable(_integer(0)),
            },
            True,
        ),
        "select": _choice_surface_schema("select", filtering=True, menu=False),
        "toggle": _boolean_form_schema("toggle"),
        "tree-view": _widget_schema(
            "tree-view",
            {
                "nodes": _nonempty_string(),
                "node_key": _nonempty_string(),
                "lazy": _bindable(_boolean(False)),
                "indent": _bindable(
                    _defaulted(
                        {"type": "integer", "minimum": 1, "maximum": 16}, 2
                    )
                ),
                "connectors": _bindable(
                    _enum(
                        [
                            "auto",
                            "ascii",
                            "light",
                            "heavy",
                            "double",
                            "rounded",
                            "dashed",
                        ],
                        "auto",
                    )
                ),
            },
        ),
    }
    for schema_name in _DATA_SPINNER_SCHEMA_NAMES:
        schemas[schema_name]["properties"].update(
            _animated_loading_properties()
        )
    return MappingProxyType(schemas)
