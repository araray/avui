"""Deterministic AC-07 fixtures: keyed models, widgets, and a command tree.

All fixtures are pure: real ``TableModel``/``KeyedListModel``/``TreeModel``
instances bound to real ``Table``/``ListView``/``TreeView`` widgets, measured
and painted headlessly. The export fixture mounts a real ``WidgetTree`` with
a ``CommandRegistry`` and the worker-side ``ExportService`` so the scenario
drives the ordinary ``model.export`` command path, not a private helper.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from avui.commands import CommandRegistry
from avui.control import AuditLog
from avui.core import Point, Rect, Size
from avui.data import (
    ColumnMeta,
    KeyedListModel,
    MergePolicy,
    RedactionPolicy,
    TableModel,
    TreeModel,
)
from avui.events import EventRouter
from avui.focus import FocusManager, ScopeConfig
from avui.layout import Length
from avui.persistence import ExportService
from avui.render import Canvas, Painter
from avui.runtime import (
    EventEmitter,
    RuntimeQueue,
    Scheduler,
    VirtualClock,
)
from avui.widget import (
    ItemRendererRegistry,
    WidgetConfig,
    WidgetTree,
    WidgetTreeConfig,
)
from avui.widgets import ListSelectionMode, ListView, Table, TreeView
from avui.widgets.table import TableColumnSpec

TABLE_COLUMNS = (
    ColumnMeta("id", "string"),
    ColumnMeta("name", "string"),
    ColumnMeta("score", "int"),
    ColumnMeta("api_token", "string"),
)


def paint_rows(view: Any, width: int, height: int) -> list[str]:
    """Measure, arrange, and paint one widget; return its text rows."""

    view.measure(Size(width, height))
    view.arrange(Rect.from_xywh(0, 0, width, height))
    canvas = Canvas(Size(width, height))
    view.paint(Painter(canvas, canvas.bounds))
    return [
        "".join(canvas.cell(Point(x, y)).grapheme for x in range(width)).rstrip(" ")
        for y in range(height)
    ]


def table_fixture(
    identifier: str, rows: int, capacity: int = 10_000
) -> tuple[TableModel, Table]:
    model = TableModel(
        identifier, "id", TABLE_COLUMNS, buffer_capacity=capacity
    )
    model.apply_merge(
        [
            {
                "id": f"r{index:02d}",
                "name": f"row-{index:02d}",
                "score": index % 7,
                "api_token": f"secret-{index:02d}",
            }
            for index in range(rows)
        ],
        MergePolicy.REPLACE,
    )
    view = Table(WidgetConfig(f"{identifier}-view"), model)
    view.set_columns(
        (
            TableColumnSpec("id", width=Length.cells(4)),
            TableColumnSpec("name"),
        )
    )
    return model, view


def list_fixture(
    identifier: str, rows: int, capacity: int = 10_000
) -> tuple[KeyedListModel, ListView]:
    model = KeyedListModel(identifier, "id", buffer_capacity=capacity)
    model.replace_all(
        [
            {"id": f"k{index:02d}", "label": f"item-{index:02d}"}
            for index in range(rows)
        ]
    )
    view = ListView(WidgetConfig(f"{identifier}-view"), model)
    view.set_selection_mode(ListSelectionMode.MULTI)
    return model, view


def tree_fixture(identifier: str) -> tuple[TreeModel, TreeView]:
    model = TreeModel(identifier, "id")
    for root in (1, 2):
        model.add_node({"id": f"r{root}", "label": f"root-{root}"})
        for child in range(1, 4):
            model.add_node(
                {"id": f"c{root}{child}", "label": f"child-{root}{child}"},
                parent=f"r{root}",
            )
    view = TreeView(WidgetConfig(f"{identifier}-view"), model)
    return model, view


@dataclass(slots=True)
class CommandHarness:
    """A real widget tree with commands, export, and audit wired."""

    tree: WidgetTree
    queue: RuntimeQueue
    clock: VirtualClock
    commands: CommandRegistry
    focus: FocusManager
    events: list[Any]
    export_service: ExportService
    operator_audit: AuditLog

    def mount(self, view: Any, width: int, height: int) -> Any:
        self.tree.mount_root(view)
        view.measure(Size(width, height))
        view.arrange(Rect.from_xywh(0, 0, width, height))
        self.queue.drain()
        self.focus.push_scope(ScopeConfig("main", view))
        return view

    def drain(self) -> None:
        self.queue.drain()

    def close(self) -> None:
        self.export_service.close()


def command_harness(
    *, events: list[Any], diagnostics: list[str]
) -> CommandHarness:
    clock = VirtualClock()
    queue = RuntimeQueue()
    scheduler = Scheduler(clock, queue)
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    emitter = EventEmitter(next_sequence, clock, "ac07-export")
    commands = CommandRegistry(emitter)
    focus = FocusManager(emitter)
    router = EventRouter(emitter, commands)
    router.set_focus_manager(focus)
    export_service = ExportService(
        redaction=RedactionPolicy(extra_keys=("api_token",)),
    )
    operator_audit = AuditLog()
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            scheduler=scheduler,
            command_registry=commands,
            focus_manager=focus,
            router=router,
            item_renderer_registry=ItemRendererRegistry(),
            export_service=export_service,
            operator_audit=operator_audit,
            event_sink=events.append,
            diagnostic_sink=diagnostics.append,
        )
    )
    return CommandHarness(
        tree,
        queue,
        clock,
        commands,
        focus,
        events,
        export_service,
        operator_audit,
    )


__all__ = [
    "TABLE_COLUMNS",
    "CommandHarness",
    "command_harness",
    "list_fixture",
    "paint_rows",
    "table_fixture",
    "tree_fixture",
]
