"""Headless Python layout explanations for declarative applications."""

from __future__ import annotations

from collections.abc import Mapping
import json
from pathlib import Path
from typing import Any

from avui.core import Size
from avui.errors import LayoutError
from avui.layout import LayoutContext, LayoutEngine, LayoutRecord, LayoutRecorder
from avui.style import compile_selector
from avui.tags import TypeRegistry
from avui.widget import Widget

from .construction import ConstructionPlan
from .model_runtime import instantiate_model_graph
from .widget_runtime import RuntimeWidgetForest, instantiate_widget_forest


class LayoutExplanationError(LayoutError):
    """Base error for a valid plan that cannot produce an explanation."""


class LayoutSelectorError(LayoutExplanationError):
    """The requested selector is syntactically or semantically invalid."""


class LayoutContentError(LayoutExplanationError):
    """The requested explanation has no matching layout content."""


def _preorder(root: Widget) -> tuple[Widget, ...]:
    result: list[Widget] = []
    pending = [root]
    while pending:
        current = pending.pop()
        result.append(current)
        pending.extend(reversed(current.children))
    return tuple(result)


def _sources(plan: ConstructionPlan) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    widgets = plan.value.get("widgets")
    if not isinstance(widgets, list):
        return result
    for widget in widgets:
        if not isinstance(widget, dict):
            continue
        identifier = widget.get("id")
        source = widget.get("source")
        if isinstance(identifier, str) and isinstance(source, dict):
            result[identifier] = source
    return result


def _select_widgets(
    selector: str | None, forest: RuntimeWidgetForest
) -> frozenset[str]:
    if selector is None:
        return frozenset()
    types = TypeRegistry()
    widgets = [widget for view in forest.views for root in view.roots for widget in _preorder(root)]
    for widget in widgets:
        if not types.register_type(widget.type_name):
            raise LayoutExplanationError(
                f"widget type {widget.type_name!r} cannot enter the selector registry"
            )
    compiled = compile_selector(selector, types)
    if not compiled.ok or compiled.selector is None:
        detail = (
            compiled.diagnostics[0].message
            if compiled.diagnostics
            else "invalid selector"
        )
        raise LayoutSelectorError(f"invalid --widget selector: {detail}")
    selected = frozenset(
        widget.identifier for widget in widgets if compiled.selector.matches(widget)
    )
    if not selected:
        raise LayoutContentError("widget selector matched no widgets")
    return selected


def _derivation(
    widget: Widget,
    records: Mapping[str, LayoutRecord],
    sources: Mapping[str, dict[str, Any]],
    selected: frozenset[str],
    filter_active: bool,
    selected_ancestor: bool = False,
) -> dict[str, Any] | None:
    matched = not filter_active or widget.identifier in selected
    include_descendants = selected_ancestor or matched
    children: list[dict[str, Any]] = []
    for child in widget.children:
        derivation = _derivation(
            child,
            records,
            sources,
            selected,
            filter_active,
            include_descendants,
        )
        if derivation is not None:
            children.append(derivation)
    record = records.get(widget.identifier)
    if record is None or (
        filter_active and not matched and not selected_ancestor and not children
    ):
        return None
    raw = record.to_json()
    return {
        "id": widget.identifier,
        "type": widget.type_name,
        "selected": filter_active and widget.identifier in selected,
        "requested": {
            "arranged_by": raw["arranged_by"],
            "unit": raw["requested_unit"],
            "constraint": raw["constraint"],
        },
        "measured": raw["measured"],
        "arranged": raw["arranged"],
        "overflow": {
            "decision": raw["overflow"],
            "content": raw["content"],
            "clipped": raw["clipped"],
            "too_small": raw["too_small"],
        },
        "source": sources.get(widget.identifier),
        "children": children,
    }


def build_layout_explanation(
    plan: ConstructionPlan,
    config: Path | str,
    selector: str | None = None,
    viewport: Size = Size(80, 24),
    *,
    view_id: str | None = None,
) -> dict[str, Any]:
    """Lay out one named view without runtime I/O, defaulting to the first."""

    if not isinstance(plan, ConstructionPlan):
        raise TypeError("layout explanation requires a ConstructionPlan")
    if not isinstance(config, (Path, str)):
        raise TypeError("layout explanation config must be a path or string")
    if selector is not None and not isinstance(selector, str):
        raise TypeError("layout explanation selector must be a string or None")
    if not isinstance(viewport, Size):
        raise TypeError("layout explanation viewport must be a Size")
    application = plan.value.get("application")
    if not isinstance(application, dict) or not isinstance(application.get("id"), str):
        raise LayoutExplanationError("construction plan has no application id")
    graph = instantiate_model_graph(plan, application["id"])
    forest = instantiate_widget_forest(plan, models=graph.registry)
    if not forest.views:
        raise LayoutContentError("layout explanation has no planned views")
    if view_id == "":
        raise LayoutSelectorError("--view requires a non-empty view id")
    view = next((v for v in forest.views if view_id is None or v.id == view_id), None)
    if view is None:
        raise LayoutContentError(f"selected view {view_id!r} does not exist")
    if not view.roots:
        raise LayoutContentError("layout explanation contains no laid-out widgets")
    selected = _select_widgets(selector, forest)
    recorder = LayoutRecorder()
    records: dict[str, LayoutRecord] = {}
    passes = 0
    settled = True
    for root in view.roots:
        result = LayoutEngine().run(
            LayoutContext(epoch=0, recorder=recorder), root.layout_node(), viewport
        )
        passes = max(passes, result.passes)
        settled = settled and result.settled and not result.oscillated
        records.update((record.node_id, record) for record in recorder.records)
    roots: list[dict[str, Any]] = []
    sources = _sources(plan)
    for root in view.roots:
        derivation = _derivation(
            root, records, sources, selected, selector is not None
        )
        if derivation is not None:
            roots.append(derivation)
    if not roots:
        raise LayoutContentError("layout explanation contains no laid-out widgets")
    return {
        "schema": "avui.layout-explanation/v1",
        "config": str(config),
        "view": view.id,
        "viewport": {"width": viewport.width, "height": viewport.height},
        "epoch": 0,
        "pass": passes,
        "settled": settled,
        "selector": selector,
        "roots": roots,
    }


def _write_layout_rows(node: Mapping[str, Any], depth: int, output: list[str]) -> None:
    def compact(value: Any) -> str:
        return json.dumps(
            value, ensure_ascii=False, separators=(",", ":"), sort_keys=True
        )

    output.append(
        f"{'  ' * depth}{node['id']} ({node['type']}) | "
        f"{compact(node['requested'])} | {compact(node['measured'])} | "
        f"{compact(node['arranged'])} | {compact(node['overflow'])} | "
        f"{compact(node['source'])}"
    )
    children = node.get("children")
    if isinstance(children, list):
        for child in children:
            if isinstance(child, dict):
                _write_layout_rows(child, depth + 1, output)


def layout_explanation_text(report: Mapping[str, Any]) -> str:
    """Serialize a layout explanation in the stable human-readable format."""

    viewport = report["viewport"]
    if not isinstance(viewport, dict):
        raise TypeError("layout explanation viewport must be an object")
    lines = [
        f"layout: {report['config']}",
        f"view: {report['view']}  viewport: {viewport['width']}x{viewport['height']}  "
        f"epoch: {report['epoch']}  pass: {report['pass']}  settled: "
        f"{'yes' if report['settled'] else 'no'}",
        "widget | requested | measured | arranged | overflow | source",
    ]
    roots = report.get("roots")
    if isinstance(roots, list):
        for root in roots:
            if isinstance(root, dict):
                _write_layout_rows(root, 0, lines)
    return "\n".join(lines) + "\n"


__all__ = [
    "LayoutContentError",
    "LayoutExplanationError",
    "LayoutSelectorError",
    "build_layout_explanation",
    "layout_explanation_text",
]
