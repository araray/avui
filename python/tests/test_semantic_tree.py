"""Semantic tree projection contract (AVUI-A11Y-003/005).

Modal overlays project the modal state onto the tree (AVUI-A11Y-005)."""

from __future__ import annotations

import json
from typing import Any

from avui.core import Availability, Enablement
from avui.runtime import RuntimeQueue
from avui.widget import (
    SEMANTIC_TREE_SCHEMA,
    SemanticTree,
    Widget,
    WidgetConfig,
    WidgetTree,
    WidgetTreeConfig,
)
from avui.widgets import Button, Label


class SemanticProbe(Widget):
    def __init__(
        self,
        identifier: str,
        accessibility: dict[str, object],
        **extras: object,
    ) -> None:
        super().__init__(WidgetConfig(identifier, style_role="probe"))
        self._accessibility = accessibility
        self._extras = extras

    def inspect(self) -> dict[str, Any]:
        output = super().inspect()
        output["accessibility"] = self._accessibility
        output.update(self._extras)
        return output


def test_semantic_tree_normalizes_widgets_virtual_content_and_modal_roots() -> None:
    queue = RuntimeQueue()
    tree = WidgetTree(WidgetTreeConfig(queue))

    root = SemanticProbe(
        "grid",
        {
            "role": "grid",
            "name": "Jobs",
            "description": "Active jobs",
            "row_count": 1,
            "column_count": 1,
            "labelled_by": ["avui://app/avui/view/main/widget/title"],
            "headers": [
                {"role": "column-header", "label": "State", "column_index": 1}
            ],
            "rows": [
                {
                    "role": "row",
                    "label": "Job one",
                    "row_index": 1,
                    "selected": True,
                    "cells": [
                        {
                            "role": "cell",
                            "label": "running",
                            "row_index": 1,
                            "column_index": 1,
                            "cursor": True,
                        }
                    ],
                }
            ],
        },
    )
    title = Label(WidgetConfig("title"))
    title.set_text("Résumé")
    action = Button(WidgetConfig("stop"))
    action.set_text("Stop")
    action.set_enablement(Enablement.DISABLED)
    root.add_child(title)
    root.add_child(action)
    tree.mount_root(root)

    overlay = SemanticProbe(
        "confirm",
        {"role": "dialog", "name": "Confirm stop", "modal": True},
    )
    tree.mount_overlay_root(overlay)

    semantic = SemanticTree(tree)
    snapshot = semantic.snapshot()
    assert snapshot["$schema"] == SEMANTIC_TREE_SCHEMA
    assert snapshot["address"] == "avui://app/avui/semantree/main"
    assert snapshot["viewAddress"] == "avui://app/avui/view/main"
    assert snapshot["nodeCount"] == 7

    roots = snapshot["roots"]
    assert isinstance(roots, list)
    grid = roots[0]
    assert isinstance(grid, dict)
    assert grid["role"] == "grid"
    assert grid["relationships"] == {
        "labelledBy": ["avui://app/avui/view/main/widget/title"],
        "describedBy": [],
    }
    assert grid["table"] == {
        "rowIndex": None,
        "columnIndex": None,
        "rowCount": 1,
        "columnCount": 1,
    }

    children = grid["children"]
    assert isinstance(children, list)
    header, row, label, button = children
    assert header["role"] == "column-header"
    assert header["table"]["columnIndex"] == 1
    assert row["states"]["selected"] is True
    assert row["children"][0]["states"]["focused"] is True
    assert row["children"][0]["table"] == {
        "rowIndex": 1,
        "columnIndex": 1,
        "rowCount": None,
        "columnCount": None,
    }
    assert label["role"] == "label"
    assert label["name"] == "Résumé"
    assert button["role"] == "button"
    assert button["states"]["enabled"] is False

    dialog = roots[1]
    assert dialog["widgetAddress"] == "avui://app/avui/overlay/confirm/widget/confirm"
    assert dialog["states"]["modal"] is True
    assert json.loads(semantic.serialize()) == snapshot


def test_semantic_tree_projects_progress_value_range_and_busy_state() -> None:
    queue = RuntimeQueue()
    tree = WidgetTree(WidgetTreeConfig(queue))
    progress = SemanticProbe(
        "work",
        {"role": "progressbar", "value_text": "40 percent"},
        progress_bar={"min": 0, "max": 10, "value": 4},
    )
    progress.set_availability(Availability.LOADING)
    tree.mount_root(progress)

    root = SemanticTree(tree).snapshot()["roots"][0]
    assert root["value"] == 4
    assert root["valueRange"] == {"min": 0, "max": 10, "current": 4}
    assert root["states"]["busy"] is True
