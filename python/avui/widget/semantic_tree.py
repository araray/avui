"""Serializable semantic/accessibility projection of a live widget tree."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from typing import Final, cast

from avui.core import Availability, Enablement, Focus, Visibility
from avui.core.persistence import JsonValue

from .tree import WidgetTree
from .widget import Widget

SEMANTIC_TREE_SCHEMA: Final = "avui.semantic/v1"

_VIRTUAL_COLLECTIONS: Final = (
    ("headers", "column-header"),
    ("rows", "row"),
    ("cells", "cell"),
    ("options", "option"),
    ("items", "treeitem"),
    ("children", "group"),
    ("blocks", "article"),
    ("notifications", "status"),
    ("fields", "status"),
)


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _number(value: object) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _scalar(value: object) -> str | int | float | bool | None:
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    return None


def _bool(record: Mapping[str, object], key: str, default: bool = False) -> bool:
    value = record.get(key)
    return value if isinstance(value, bool) else default


def _relation(record: Mapping[str, object], *keys: str) -> list[JsonValue]:
    for key in keys:
        value = record.get(key)
        if isinstance(value, str):
            return [value]
        if isinstance(value, list):
            return [entry for entry in value if isinstance(entry, str)]
    return []


def _interaction_has(inspection: Mapping[str, object], state: str) -> bool:
    interaction = inspection.get("interaction")
    return isinstance(interaction, Mapping) and any(
        value == state for value in interaction.values()
    )


def _nested_bool(inspection: Mapping[str, object], key: str) -> bool:
    for value in inspection.values():
        if isinstance(value, Mapping):
            selected = value.get(key)
            if isinstance(selected, bool):
                return selected
    return False


def _value_range(record: Mapping[str, object]) -> JsonValue:
    minimum = _number(record.get("min"))
    maximum = _number(record.get("max"))
    current = _number(record.get("current"))
    if current is None:
        current = _number(record.get("value"))
    if minimum is None and maximum is None and current is None:
        return None
    return {"min": minimum, "max": maximum, "current": current}


def _table_coordinates(record: Mapping[str, object]) -> dict[str, JsonValue]:
    return {
        "rowIndex": _number(record.get("row_index")),
        "columnIndex": _number(record.get("column_index")),
        "rowCount": _number(record.get("row_count")),
        "columnCount": _number(record.get("column_count")),
    }


def _name(record: Mapping[str, object]) -> str:
    for key in ("name", "label", "title", "text", "key"):
        selected = _text(record.get(key))
        if selected is not None:
            return selected
    return ""


def _virtual_node(
    record: Mapping[str, object],
    node_id: str,
    fallback_role: str,
    inherited_enabled: bool,
) -> dict[str, JsonValue]:
    role = _text(record.get("role")) or fallback_role
    description = _text(record.get("description"))
    if description is None:
        description = _text(record.get("error"))
    value = _scalar(record.get("value"))
    if value is None:
        value = _scalar(record.get("value_text"))
    children = _virtual_children(record, node_id, inherited_enabled)
    return {
        "id": node_id,
        "widgetAddress": None,
        "role": role,
        "name": _name(record),
        "description": description,
        "value": value,
        "valueRange": _value_range(record),
        "states": {
            "enabled": _bool(record, "enabled", inherited_enabled),
            "focused": _bool(record, "focused") or _bool(record, "cursor"),
            "selected": _bool(record, "selected"),
            "checked": _bool(record, "checked"),
            "expanded": _bool(record, "expanded"),
            "invalid": _bool(record, "invalid")
            or record.get("error") not in (None, "", False),
            "busy": _bool(record, "busy"),
            "modal": _bool(record, "modal"),
        },
        "relationships": {
            "labelledBy": _relation(
                record, "labelled_by", "labelled-by", "labelledBy"
            ),
            "describedBy": _relation(
                record, "described_by", "described-by", "describedBy"
            ),
        },
        "table": _table_coordinates(record),
        "children": children,
    }


def _virtual_children(
    record: Mapping[str, object], parent_id: str, inherited_enabled: bool
) -> list[JsonValue]:
    output: list[JsonValue] = []
    for collection, fallback_role in _VIRTUAL_COLLECTIONS:
        entries = record.get(collection)
        if not isinstance(entries, list):
            continue
        for index, entry in enumerate(entries):
            if not isinstance(entry, Mapping):
                continue
            output.append(
                _virtual_node(
                    cast(Mapping[str, object], entry),
                    f"{parent_id}/{collection}/{index}",
                    fallback_role,
                    inherited_enabled,
                )
            )
    return output


class SemanticTree:
    """Read-only projection tracking one live view's widget tree."""

    def __init__(self, tree: WidgetTree) -> None:
        if not isinstance(tree, WidgetTree):
            raise TypeError("semantic tree requires a WidgetTree")
        suffix = "/widget/"
        if not tree.address_prefix.endswith(suffix) or "/view/" not in tree.address_prefix:
            raise ValueError("semantic tree requires a canonical view widget scope")
        self._tree = tree
        self._view_address = tree.address_prefix[: -len(suffix)]
        app_address, encoded_view = self._view_address.rsplit("/view/", 1)
        self._address = f"{app_address}/semantree/{encoded_view}"

    @property
    def address(self) -> str:
        return self._address

    @property
    def view_address(self) -> str:
        return self._view_address

    def _widget_node(self, widget: Widget) -> dict[str, JsonValue]:
        inspection = cast(Mapping[str, object], widget.inspect())
        raw_accessibility = inspection.get("accessibility")
        accessibility: Mapping[str, object] = (
            cast(Mapping[str, object], raw_accessibility)
            if isinstance(raw_accessibility, Mapping)
            else {}
        )
        role = (
            _text(accessibility.get("role"))
            or _text(inspection.get("style_role"))
            or "generic"
        )
        name = _name(accessibility)
        if not name:
            name = _text(inspection.get("accessible_name")) or ""
        description = _text(accessibility.get("description"))
        value = _scalar(accessibility.get("value"))
        if value is None:
            value = _scalar(accessibility.get("value_text"))
        value_range = _value_range(accessibility)
        if role == "progressbar":
            progress = inspection.get("progress_bar")
            if isinstance(progress, Mapping):
                value = _scalar(progress.get("value"))
                value_range = _value_range(cast(Mapping[str, object], progress))

        enabled = _bool(
            accessibility,
            "enabled",
            widget.enablement is Enablement.ENABLED,
        )
        children = _virtual_children(accessibility, widget.address, enabled)
        children.extend(
            self._widget_node(child)
            for child in widget.children
            if child.visibility is Visibility.VISIBLE
        )
        node: dict[str, JsonValue] = {
            "id": widget.address,
            "widgetAddress": widget.address,
            "role": role,
            "name": name,
            "description": description,
            "value": value,
            "valueRange": value_range,
            "states": {
                "enabled": enabled,
                "focused": self._tree.focus_state(widget) is Focus.FOCUSED,
                "selected": _bool(accessibility, "selected")
                or _interaction_has(inspection, "selected"),
                "checked": _bool(accessibility, "checked")
                or _interaction_has(inspection, "checked"),
                "expanded": _bool(accessibility, "expanded")
                or _interaction_has(inspection, "expanded"),
                "invalid": _bool(accessibility, "invalid")
                or _interaction_has(inspection, "invalid")
                or widget.availability is Availability.ERROR,
                "busy": _bool(accessibility, "busy")
                or _nested_bool(inspection, "busy")
                or widget.availability is Availability.LOADING,
                "modal": _bool(accessibility, "modal"),
            },
            "relationships": {
                "labelledBy": _relation(
                    accessibility, "labelled_by", "labelled-by", "labelledBy"
                ),
                "describedBy": _relation(
                    accessibility,
                    "described_by",
                    "described-by",
                    "describedBy",
                ),
            },
            "table": _table_coordinates(accessibility),
            "children": children,
        }
        return node

    @staticmethod
    def _count_nodes(nodes: list[JsonValue]) -> int:
        total = 0
        stack = list(nodes)
        while stack:
            selected = stack.pop()
            if not isinstance(selected, dict):
                continue
            total += 1
            children = selected.get("children")
            if isinstance(children, list):
                stack.extend(children)
        return total

    def snapshot(self) -> dict[str, JsonValue]:
        roots: list[JsonValue] = [
            self._widget_node(root)
            for root in (*self._tree.base_roots, *self._tree.overlay_roots)
            if root.visibility is Visibility.VISIBLE
        ]
        return {
            "$schema": SEMANTIC_TREE_SCHEMA,
            "address": self._address,
            "viewAddress": self._view_address,
            "nodeCount": self._count_nodes(roots),
            "roots": roots,
        }

    def serialize(self) -> str:
        return json.dumps(
            self.snapshot(), ensure_ascii=False, separators=(",", ":"), sort_keys=True
        )


__all__ = ["SEMANTIC_TREE_SCHEMA", "SemanticTree"]
