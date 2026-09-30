"""Dev-inspector overlay widget (AVUI-OBS-011..014; AVUI-CTL-024).

An ordinary widget that renders the nine-view dev-inspector projection
([file 13, §14.4.2]) plus the session oversight view ([file 10, §11.8.1])
from an injected, non-owning :class:`avui.control.inspector.DevInspectorModel`.

The widget adds no new control-plane authority: its view/filter/selection
state are ordinary reactive properties settable through the closed
``property.set`` operation, and its full snapshot is served through the
ordinary ``get`` on its widget address via :meth:`Widget.inspect` — so the
in-app overlay, the semantic tree, and headless envelope reads all observe
the same data with no privileged introspection channel (AVUI-OBS-014,
AVUI-CTL-011). Painting reads only the bounded cached snapshot and is
explicitly refreshed (on mount, on property change, or via :meth:`refresh`),
so ordinary frame cost is constant and deterministic; cell hit-test
selection resolves through the same file-04 hit-testing the input path uses.
"""

from __future__ import annotations

from avui.core import Point, Size
from avui._messages import Argument, translate
from avui.errors import ArgumentError
from avui.render import Painter
from avui.widget import (
    InvalidationClass,
    Property,
    PropertyDeclaration,
    Widget,
    WidgetConfig,
    WidgetError,
)

from avui.control.inspector import (
    INSPECTOR_SCHEMA,
    DevInspectorModel,
    InspectorError,
    InspectorSnapshot,
)
from avui.tags import compile_query

from .text import display_width, ellipsize
from avui.layout import EllipsisPlacement

_SOURCE = "avui.widgets.dev_inspector"

VIEW_CHOICES = frozenset({"tree", "tags", "styles", "layout", "focus", "providers",
                          "bindings", "events", "invalidations", "oversight", "all"})
_MAX_PAINT_ROWS = 64
_MAX_ROW_CELLS = 256


def _check_view(value: str) -> str:
    if not isinstance(value, str) or value not in VIEW_CHOICES:
        raise WidgetError(
            translate(
                "widget.inspector.unknown_view",
                view=Argument.text(repr(value)),
                choices=Argument.text(str(sorted(VIEW_CHOICES))),
            )
        )
    return value


def _check_bounded(value: str, parameter: str) -> str:
    if not isinstance(value, str) or len(value) > 256 or "\x00" in value:
        raise WidgetError(
            translate(
                "widget.inspector.bounded_text",
                parameter=Argument.text(parameter),
            )
        )
    return value


def _check_query(value: str) -> str:
    _check_bounded(value, "filter")
    compiled = compile_query(value[1:] if value.startswith("@") else value)
    if not compiled.ok or compiled.matcher is None:
        detail = (
            compiled.diagnostics[0].message
            if compiled.diagnostics
            else translate("widget.inspector.query_unparsable")
        )
        raise WidgetError(
            translate("widget.inspector.invalid_query", detail=Argument.text(detail))
        )
    return value


class DevInspectorWidget(Widget):
    """The nine-view live developer inspector as an ordinary widget."""

    def __init__(
        self,
        config: WidgetConfig | None = None,
        *,
        id: str | None = None,
        model: DevInspectorModel | None = None,
    ) -> None:
        if config is not None and not isinstance(config, WidgetConfig):
            raise ArgumentError(
                "DevInspectorWidget config must be a WidgetConfig or None",
                parameter="config",
                source=_SOURCE,
            )
        if config is not None and id is not None:
            raise WidgetError(
                "dev-inspector.construction: config cannot be combined with id"
            )
        if model is not None and not isinstance(model, DevInspectorModel):
            raise ArgumentError(
                "dev-inspector model must be a DevInspectorModel or None",
                parameter="model",
                source=_SOURCE,
            )
        if config is None:
            super().__init__(id=id, type_name="DevInspector")
        else:
            super().__init__(config)
        self._model = model
        self._snapshot: InspectorSnapshot | None = None
        self._observer_ids: list[int] = []
        host = self.properties
        self._view = Property(
            host,
            "view",
            PropertyDeclaration(
                str,
                "all",
                normalize=_check_view,
                invalidation=InvalidationClass.PAINT,
                config_eligible=True,
            ),
        )
        self._filter = Property(
            host,
            "filter",
            PropertyDeclaration(
                str,
                "",
                normalize=_check_query,
                invalidation=InvalidationClass.PAINT,
                config_eligible=True,
            ),
        )
        self._selected = Property(
            host,
            "selected",
            PropertyDeclaration(
                str,
                "",
                normalize=lambda value: _check_bounded(value, "selected"),
                invalidation=InvalidationClass.PAINT,
                config_eligible=True,
            ),
        )
        def on_view_changed() -> None:
            self.refresh()

        for property in (self._view, self._filter, self._selected):
            self._observer_ids.append(property.add_erased_observer(on_view_changed))

    # --- model and view state ------------------------------------------------

    @property
    def model(self) -> DevInspectorModel | None:
        return self._model

    def set_model(self, model: DevInspectorModel | None) -> bool:
        if model is not None and not isinstance(model, DevInspectorModel):
            raise ArgumentError(
                "dev-inspector model must be a DevInspectorModel or None",
                parameter="model",
                source=_SOURCE,
            )
        if model is self._model:
            return False
        self._model = model
        self._snapshot = None
        if model is not None:
            self.refresh()
        else:
            self.mark_invalidated(InvalidationClass.PAINT)
        return True

    @property
    def view(self) -> str:
        return self._view.get()

    @property
    def filter(self) -> str:
        return self._filter.get()

    @property
    def selected(self) -> str:
        return self._selected.get()

    @property
    def snapshot(self) -> InspectorSnapshot | None:
        return self._snapshot

    def set_view(self, view: str) -> bool:
        return self._view.set(_check_view(view))

    def set_filter(self, query: str) -> bool:
        if not isinstance(query, str):
            raise WidgetError("dev-inspector.filter: query must be text")
        return self._filter.set(_check_query(query))

    def set_selected(self, identifier: str) -> bool:
        if not isinstance(identifier, str):
            raise WidgetError("dev-inspector.selected: identifier must be text")
        return self._selected.set(_check_bounded(identifier, "selected"))

    # --- projection ------------------------------------------------------------

    def refresh(self) -> bool:
        """Recompute the bounded snapshot from the model (writer-side)."""

        model = self._model
        if model is None:
            return False
        if self._view.get() == "oversight":
            self._snapshot = model.session_oversight()
            self.mark_invalidated(InvalidationClass.PAINT)
            return True
        selected = self._selected.get()
        if not selected and self.tree is not None and self.tree.base_roots:
            selected = self.tree.base_roots[0].identifier
        query = self._filter.get()
        try:
            self._snapshot = model.node_views(selected or "-", query)
        except InspectorError:
            if not query:
                raise
            # A rejected filter is surfaced by falling back to the unfiltered
            # view; the invalid query itself is visible in the filter property.
            self._snapshot = model.node_views(selected or "-", "")
        self.mark_invalidated(InvalidationClass.PAINT)
        return True

    def select_at(self, x: int, y: int) -> bool:
        """Select the widget that would receive events at the given cell."""

        model = self._model
        if model is None:
            return False
        selection = model.hit_test(Point(x, y))
        if not selection.hit or selection.widget_id is None:
            return False
        return self.set_selected(selection.widget_id)

    # --- lifecycle ---------------------------------------------------------------

    def on_mount(self) -> None:
        self.refresh()

    def on_dispose(self) -> None:
        self._snapshot = None
        self._model = None
        super().on_dispose()

    # --- layout and paint ----------------------------------------------------------

    def on_measure(self, context: object, available: Size) -> Size:
        rows = self._paint_rows()
        return Size(
            min(max(1, available.width), 80),
            min(max(1, min(len(rows) + 1, _MAX_PAINT_ROWS)), available.height),
        )

    def _paint_rows(self) -> list[str]:
        snapshot = self._snapshot
        if snapshot is None:
            return ["dev-inspector: no snapshot (waiting for refresh)"]
        view = self._view.get()
        header = (
            f"inspector view={view} filter={snapshot.query!r} "
            f"selected={snapshot.selected_id} "
            f"{'TRUNCATED ' if snapshot.truncated else ''}"
            f"tree={len(snapshot.tree)}"
        )
        rows = [header]
        budget = _MAX_PAINT_ROWS - len(rows)
        if view == "oversight":
            rows.append(
                f"sessions={len(snapshot.oversight_sessions)} "
                f"audit={len(snapshot.oversight_records)} "
                f"pending={snapshot.oversight_totals.get('pendingApprovals', 0)}"
            )
            rows.extend(
                _oversight_rows(snapshot, _MAX_PAINT_ROWS - len(rows))
            )
            return rows
        if view in {"tree", "all"}:
            rows.extend(_tree_rows(snapshot, budget))
        elif view == "tags":
            # The telemetry lane renders first so it stays visible under a
            # full tag view; the per-widget rows fill the remaining budget.
            rows.append(
                f"telemetry labels={len(snapshot.telemetry_labels)} "
                f"omitted={snapshot.telemetry_labels_omitted}"
            )
            for label in snapshot.telemetry_labels:
                if len(rows) >= _MAX_PAINT_ROWS:
                    break
                rows.append(label)
            rows.extend(
                _tag_rows(snapshot, max(0, _MAX_PAINT_ROWS - len(rows)))
            )
        elif view == "styles":
            rows.extend(_style_rows(snapshot, budget))
        elif view == "layout":
            rows.extend(_layout_rows(snapshot, budget))
        elif view == "focus":
            rows.extend(_focus_rows(snapshot, budget))
        elif view == "providers":
            rows.extend(_provider_rows(snapshot, budget))
        elif view == "bindings":
            rows.extend(_binding_rows(snapshot, budget))
        elif view == "events":
            rows.extend(_event_rows(snapshot, budget))
        elif view == "invalidations":
            rows.extend(_invalidation_rows(snapshot, budget))
        return rows

    def on_paint(self, painter: Painter) -> None:
        content = self.content_rect
        if content.size.width <= 0 or content.size.height <= 0:
            return
        style = self.resolved_style()
        rows = self._paint_rows()
        for offset, row in enumerate(rows[: content.size.height]):
            width = display_width(row)
            if width > content.size.width:
                row = ellipsize(row, content.size.width, EllipsisPlacement.END)
            elif width < content.size.width:
                row = row + " " * (content.size.width - width)
            painter.write_text(Point(content.origin.x, content.origin.y + offset), row, style)

    # --- inspection (the headless envelope surface) ----------------------------------

    def inspect(self) -> dict[str, object]:
        output = super().inspect()
        selected = self._selected.get()
        output["accessible_name"] = "developer inspector"
        output["inspector"] = {
            "snapshotSchema": INSPECTOR_SCHEMA,
            "view": self._view.get(),
            "filter": self._filter.get(),
            "selected": selected or None,
            "snapshot": (
                self._snapshot.to_json() if self._snapshot is not None else None
            ),
        }
        return output


def _oversight_rows(snapshot: InspectorSnapshot, budget: int) -> list[str]:
    rows: list[str] = []
    for entry in snapshot.oversight_sessions[:budget]:
        rows.append(
            f"{entry.identifier} {entry.state} grants={len(entry.grants)} "
            f"pending={entry.pending_approvals}"
        )
    return rows


def _tree_rows(snapshot: InspectorSnapshot, budget: int) -> list[str]:
    rows: list[str] = []
    for entry in snapshot.tree[:budget]:
        indent = "  " * min(entry.depth, 16)
        marker = " *" if entry.focused else ""
        rows.append(
            f"{indent}{entry.identifier} {entry.widget_type} "
            f"[{entry.lifecycle}]{marker}"
        )
    return rows


def _tag_rows(snapshot: InspectorSnapshot, budget: int) -> list[str]:
    rows: list[str] = []
    for entry in snapshot.tags[:budget]:
        tags = ",".join(item["tag"] for item in entry.tags)
        rows.append(f"{entry.identifier}: {tags or '-'}")
    return rows


def _style_rows(snapshot: InspectorSnapshot, budget: int) -> list[str]:
    rows: list[str] = []
    for entry in snapshot.styles[:budget]:
        rows.append(f"{entry.identifier} <- {entry.why.winner}")
    return rows


def _layout_rows(snapshot: InspectorSnapshot, budget: int) -> list[str]:
    rows: list[str] = []
    for entry in snapshot.layout[:budget]:
        detail = entry.why.explanation if entry.why is not None else "(no record)"
        rows.append(f"{entry.identifier}: {detail}")
    return rows


def _focus_rows(snapshot: InspectorSnapshot, budget: int) -> list[str]:
    if not snapshot.focus:
        return ["(no selected focusable node)"]
    rows: list[str] = []
    for entry in snapshot.focus[:budget]:
        rows.append(
            f"{entry.identifier} tab={entry.tab_index} "
            f"depth={entry.scope_depth}{' FOCUSED' if entry.focused else ''}"
        )
    return rows


def _provider_rows(snapshot: InspectorSnapshot, budget: int) -> list[str]:
    if not snapshot.providers:
        return ["(no providers attached)"]
    rows: list[str] = []
    for entry in snapshot.providers[:budget]:
        rows.append(
            f"{entry.identifier} {entry.status} samples={entry.samples} "
            f"failures={entry.failures}{' STALE' if entry.stale else ''}"
        )
    return rows


def _binding_rows(snapshot: InspectorSnapshot, budget: int) -> list[str]:
    if not snapshot.bindings:
        return ["(no bindings attached)"]
    rows: list[str] = []
    for entry in snapshot.bindings[:budget]:
        state = "on" if entry.enabled else "off"
        secret = " [REDACTED]" if entry.sensitive else ""
        rows.append(
            f"{entry.identifier} {state} errors={entry.errors}{secret}"
        )
    return rows


def _event_rows(snapshot: InspectorSnapshot, budget: int) -> list[str]:
    if not snapshot.events:
        return ["(no trace buffer wired)"]
    rows: list[str] = []
    for entry in snapshot.events[:budget]:
        rows.append(f"{entry.sequence} {entry.stage} {entry.trace_id}")
    return rows


def _invalidation_rows(snapshot: InspectorSnapshot, budget: int) -> list[str]:
    if not snapshot.invalidations:
        return ["(no invalidations recorded)"]
    rows: list[str] = []
    for entry in snapshot.invalidations[:budget]:
        rows.append(
            f"{entry.sequence} {entry.invalidation_class} "
            f"{entry.widget_id or '-'}"
        )
    return rows


__all__ = ["DevInspectorWidget", "VIEW_CHOICES"]
