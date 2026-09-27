#!/usr/bin/env python3
"""Process viewer — AVUI reference application (Python realization).

Table 16.14 row "Process viewer": a Table over a keyed TableModel with
multi-column sorting and filtering, selection/cursor stability across
sort/filter/replace, and cancellation of slow probes (probe timeout with
the kill sequence, plus explicit mid-flight provider cancellation).

Scenario families (declared for AVUI-DOC-013):
  AC-DATA  — keyed model replace/upsert stability (AC-07 shapes)
  AC-INPUT — keyboard cursor/selection interaction (AC-05 shapes)

The default `tour` scenario is fully deterministic on a VirtualClock:
empty -> loading -> populated -> sorted -> selected -> re-sorted
(selection keys and cursor identity unchanged) -> filtered ->
degraded snapshot (last-good retained) -> probe timeout (kill sequence,
error presentation) -> recovered -> cancelled mid-flight (explicit
stop, rows retained) -> too-small -> recovered.

Run (headless, deterministic):
    python3 examples/reference/process_viewer/python/process_viewer.py
Record a replayable fixture:
    python3 examples/reference/process_viewer/python/process_viewer.py --record tour.json
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.commands import CommandRegistry
from avui.core import Size
from avui.data import (
    BindingContext,
    BindingDeclaration,
    BindingEngine,
    ColumnMeta,
    MergePolicy,
    ModelRegistry,
    ProviderConfig,
    ProviderManager,
    RetryConfig,
    TableModel,
    TestProvider,
    TestStep,
    TestStepKind,
    TransformExecutor,
    TransformRegistry,
    TransformResult,
    WidgetBindingRegistry,
)
from avui.events import EventRouter
from avui.focus import FocusManager, ScopeConfig
from avui.layout import DockEdge, LayoutEngine, LayoutEngineConfig, Length
from avui.persistence.recording import ApplicationRecorder
from avui.render import FramePipeline, PipelineConfig
from avui.runtime import Application, VirtualClock
from avui.widget import (
    SemanticTree,
    WidgetConfig,
    WidgetTree,
    WidgetTreeConfig,
)
from avui.widgets import (
    Dock,
    Frame,
    Label,
    LabelAlign,
    StatusBar,
    Table,
    TableColumnSpec,
    TableFilterMode,
    TableSelectionMode,
    TableSortDescriptor,
    TableSortDirection,
)

APP_ID = "avui-reference-process-viewer"
FULL_SIZE = Size(96, 24)
TOO_SMALL = Size(10, 3)

NAMES = (
    "avui-runner",
    "python3",
    "avui-worker",
    "cmake",
    "nvim",
    "avui-daemon",
    "dbus-daemon",
    "systemd-journal",
)


def snapshot(tick: int) -> list[dict[str, Any]]:
    """The deterministic process table snapshot for probe tick `tick`."""

    rows: list[dict[str, Any]] = []
    for index, name in enumerate(NAMES):
        cpu = round(((index * 7 + tick * 3) % 47) * 1.5, 1)
        rows.append(
            {
                "pid": 1000 + index,
                "name": name,
                "cpu": cpu,
                "mem_mb": 40 + (index * 13 + tick) % 90,
                "state": "running" if (index + tick) % 5 else "sleeping",
            }
        )
    return rows


class InlineSortExecutor(TransformExecutor):
    """Runs each submitted sort synchronously on the caller thread.

    The default bounded executor completes sorts on a real worker thread,
    which is right for production surfaces but shifts which virtual-time
    step observes the finished order. Running the (small, bounded) sort
    inline keeps the scripted tour and its recording byte-deterministic;
    the off-writer path stays covered by the table engine's own tests.
    """

    def submit(self, task: Callable[[], None]) -> bool:
        if not callable(task):
            raise TypeError("sort task must be callable")
        task()
        return True


@dataclass(slots=True)
class Stage:
    """One observed point of the scripted tour."""

    name: str
    provider: str
    presentation: str
    rows: int
    visible: int
    filter: str
    sort: str
    selection: list[int]
    cursor: int | None
    screen: str = ""


class ProcessViewer:
    """Own the full composed runtime for one scripted run."""

    def __init__(
        self,
        *,
        size: Size = FULL_SIZE,
        record_path: Path | None = None,
    ) -> None:
        self.clock = VirtualClock()
        self.application = Application(APP_ID, self.clock)
        self.backend = HeadlessBackend(HeadlessConfig(size))
        self.backend.initialize()
        self.pipeline = FramePipeline(
            self.backend, self.clock, PipelineConfig(min_size=Size(20, 5))
        )
        self.providers = ProviderManager(self.application)
        self.models = ModelRegistry(self.application)
        self.widgets = WidgetBindingRegistry()
        self.transforms = TransformRegistry.with_builtins()
        self.engine = BindingEngine(
            self.application,
            BindingContext(
                providers=self.providers, models=self.models, widgets=self.widgets
            ),
            self.transforms,
        )
        from avui.runtime import EventEmitter

        self.emitter = EventEmitter(
            self.application.next_sequence, self.clock, f"{APP_ID}:driver"
        )
        self.commands = CommandRegistry(self.emitter)
        self.focus = FocusManager(self.emitter)
        self.router = EventRouter(self.emitter, self.commands)
        self.router.set_focus_manager(self.focus)
        self.recorder = (
            ApplicationRecorder(
                application_id=APP_ID,
                application_version="1",
                configuration={"scenario": "tour"},
            )
            if record_path is not None
            else None
        )
        self.record_path = record_path
        self._last_render_ms = 0
        if self.recorder is not None:
            self.pipeline.set_frame_observer(self._observe_frame)
        self.model, self.table, self.status = self._build()
        self.tree = WidgetTree(
            WidgetTreeConfig(
                self.application.queue,
                pipeline=self.pipeline,
                layout_engine=LayoutEngine(LayoutEngineConfig(min_size=None)),
                address_prefix=f"avui://app/{APP_ID}/view/main/widget/",
                scheduler=self.application.scheduler,
                command_registry=self.commands,
                focus_manager=self.focus,
                router=self.router,
                binding_engine=self.engine,
                provider_manager=self.providers,
            )
        )
        self._wire_providers()
        self.tree.mount_root(self.root)
        self.application.drain(4096)
        self.focus.push_scope(ScopeConfig("main", self.root), "viewer mount")

    # --- composition ---------------------------------------------------

    def _build(
        self,
    ) -> tuple[TableModel, Table, StatusBar]:
        columns = (
            ColumnMeta("pid", "int", "auto", True, True, "PID"),
            ColumnMeta("name", "string", "auto", True, True, "Process"),
            ColumnMeta("cpu", "float", "auto", True, True, "CPU %"),
            ColumnMeta("mem_mb", "int", "auto", True, True, "Mem MiB"),
            ColumnMeta("state", "string", "auto", True, True, "State"),
        )
        model = TableModel("processes", "pid", list(columns), buffer_capacity=64)
        self.models.add(model)

        table = Table(WidgetConfig("process-table"), model)
        table.set_columns(
            [
                TableColumnSpec("pid", "PID", "int"),
                TableColumnSpec("name", "Process", "string"),
                TableColumnSpec("cpu", "CPU %", "float"),
                TableColumnSpec("mem_mb", "Mem MiB", "int"),
                TableColumnSpec("state", "State", "string"),
            ]
        )
        table.set_selection_mode(TableSelectionMode.MULTI_ROW)
        table.set_filter_mode(TableFilterMode.SUBSTRING)
        table.set_sort_executor(InlineSortExecutor())
        frame = Frame(WidgetConfig("table-frame"))
        frame.set_title("Processes — s sort / f filter / space select / c cancel probe")
        frame.set_padding(1)
        frame.add_child(table)

        title = Label(WidgetConfig("title"))
        title.set_text(
            "AVUI process viewer — keyed table, stable selection, cancellable probes"
        )
        title.set_align(LabelAlign.CENTER)

        status = StatusBar(WidgetConfig("status"))
        status.set_fields(
            [
                {"id": "probe", "text": "probe …", "width": "auto"},
                {"id": "rows", "text": "rows 0", "width": "auto"},
                {"id": "selection", "text": "selected 0", "width": "auto"},
                {"id": "clock", "text": "t=0ms", "width": "flex", "align": "right"},
            ]
        )

        root = Dock(WidgetConfig("root"))
        root.set_edges([DockEdge.TOP, DockEdge.FILL, DockEdge.BOTTOM])
        root.set_extents([Length.cells(1), Length.fill(), Length.cells(1)])
        root.add_child(title)
        root.add_child(frame)
        root.add_child(status)
        self.root = root
        return model, table, status

    def _wire_providers(self) -> None:
        # The process probe: a scripted slow source. Full snapshots arrive
        # as upserts (keys stable); a degraded partial sample and a probe
        # timeout exercise the Table 7.20 error presentations; a long Wait
        # step stands in for the slow probe that the tour cancels mid-flight.
        probe = TestProvider(
            ProviderConfig(
                "probe",
                stale_after_ms=800,
                retry=RetryConfig(max_failures=2, base_ms=150),
            ),
            (
                TestStep(delay_ms=5, value={"rows": snapshot(0)}),
                TestStep(delay_ms=250, value={"rows": snapshot(1)}),
                TestStep(
                    delay_ms=200,
                    kind=TestStepKind.EMIT_DEGRADED,
                    value={"rows": snapshot(2)},
                    malformed=2,
                ),
                TestStep(
                    delay_ms=200,
                    kind=TestStepKind.TIMEOUT,
                    error="probe exceeded its deadline",
                ),
                TestStep(delay_ms=300, value={"rows": snapshot(3)}),
                TestStep(delay_ms=30_000),
            ),
        )
        self.providers.add(probe)

        def probe_rows(value: Any, _args: Mapping[str, Any]) -> TransformResult:
            if not isinstance(value, dict) or "rows" not in value:
                return TransformResult.failure(
                    "probe_rows expects a snapshot record with a rows array"
                )
            return TransformResult.success(value["rows"])

        self.transforms.add("probe_rows", probe_rows)
        self.engine.add(
            BindingDeclaration(
                "process-feed",
                "provider:probe",
                f"model:{self.model.id}",
                transform=("probe_rows",),
                merge=MergePolicy.UPSERT,
            )
        )

    # --- driving ---------------------------------------------------------

    def _observe_frame(self, frame: Any) -> None:
        recorder = self.recorder
        if recorder is None:
            return
        capabilities = self.backend.capabilities
        if capabilities is not None:
            recorder.capture_capabilities(frame.seq, capabilities)
        tick_ms = self.clock.now_ms
        if recorder.capture_frame(tick_ms, frame):
            recorder.capture_semantic(
                frame.seq, tick_ms, SemanticTree(self.tree).snapshot()
            )

    def render(self) -> bool:
        frame = self.pipeline.render_frame()
        if frame is not None and frame.commit_succeeded:
            self.tree.note_frame_committed()
            return True
        return False

    def _provider_state(self) -> str:
        provider = self.providers.lookup("probe")
        assert provider is not None
        return provider.state.value

    def _refresh_status(self) -> None:
        selection = self.table.row_selection
        self.status.set_field_text("probe", f"probe {self._provider_state().lower()}")
        self.status.set_field_text(
            "rows", f"rows {self.table.visible_row_count}/{self.model.row_count}"
        )
        self.status.set_field_text("selection", f"selected {len(selection)}")
        self.status.set_field_text("clock", f"t={self.clock.now_ms}ms")

    def advance(self, milliseconds: int) -> None:
        remaining = milliseconds
        while remaining > 0:
            step = min(remaining, 25)
            self.clock.advance_ms(step)
            self.application.drain(65536)
            remaining -= step
        if self.clock.now_ms - self._last_render_ms >= 40:
            self.render()
            self._last_render_ms = self.clock.now_ms

    def stage(self, name: str) -> Stage:
        self._refresh_status()
        self.pipeline.request_full_repair()
        frame = self.pipeline.render_frame_now()
        assert frame is not None and frame.commit_succeeded, (
            f"stage {name} did not commit a frame"
        )
        self.tree.note_frame_committed()
        self._last_render_ms = self.clock.now_ms
        cursor = self.table.cursor_identity
        sorting = "+".join(
            f"{item.column}:{'desc' if item.direction is TableSortDirection.DESC else 'asc'}"
            for item in self.table.sorting
        )
        return Stage(
            name=name,
            provider=self._provider_state(),
            presentation=self.table.presentation_state.value,
            rows=self.model.row_count,
            visible=self.table.visible_row_count,
            filter=self.table.filter,
            sort=sorting,
            selection=sorted(
                key for key in self.table.row_selection if isinstance(key, int)
            ),
            cursor=cursor if isinstance(cursor, int) else None,
            screen=self.backend.plain_text(),
        )

    # Sorting runs off the writer on a bounded executor and completes
    # through the runtime queue; settle it deterministically before the
    # next observation so every stage sees the finished order.
    def settle_sort(self) -> None:
        for _ in range(2000):
            self.application.drain(65536)
            if not self.table.sorting_active:
                return
            time.sleep(0.001)
        raise AssertionError("table sort did not settle")

    def key(self, value: str) -> None:
        event = self.emitter.emit("input.key.pressed", {"key": value, "repeat": False})
        self.router.dispatch_input(event)
        self.application.drain(4096)

    def run_tour(self) -> list[Stage]:
        stages: list[Stage] = []
        # Stage 1: no snapshot — the empty presentation.
        stages.append(self.stage("empty"))
        # Stage 2: probe starts; the table shows the loading state.
        self.providers.start("probe")
        stages.append(self.stage("loading"))
        # Stage 3: first snapshot arrives.
        self.advance(30)
        stages.append(self.stage("populated"))
        # Stage 4: multi-column sort — cpu desc, then pid asc.
        assert self.table.set_sort(
            [
                TableSortDescriptor("cpu", TableSortDirection.DESC),
                TableSortDescriptor("pid", TableSortDirection.ASC),
            ]
        )
        self.settle_sort()
        self.advance(5)
        stages.append(self.stage("sorted"))
        # Stage 5: keyboard selection of the top two rows (Home, space,
        # down, space). Toggle semantics keep the selection set exact.
        assert self.table.move_cursor_edge(True, False)
        self.key("Space")
        self.key("Down")
        self.key("Space")
        self.advance(5)
        stages.append(self.stage("selected"))
        # Stage 6: re-sort by pid asc — selection keys and the cursor's
        # process identity must survive the reorder (AVUI-DAT-031).
        assert self.table.set_sort([TableSortDescriptor("pid", TableSortDirection.ASC)])
        self.settle_sort()
        self.advance(5)
        stages.append(self.stage("re-sorted"))
        # Stage 7: substring filter narrows the visible rows.
        assert self.table.set_filter("avui")
        self.advance(5)
        stages.append(self.stage("filtered"))
        assert self.table.set_filter("")
        # Stage 8: a second full snapshot arrives (upsert; cpu values move).
        self.advance(230)
        stages.append(self.stage("updated"))
        # Stage 9: degraded snapshot (partial data, malformed lines counted).
        self.advance(175)
        stages.append(self.stage("degraded-sample"))
        # Stage 10: probe timeout — the kill sequence leaves the provider in
        # its error state with the last-good rows retained.
        self.advance(200)
        stages.append(self.stage("probe-timeout"))
        # Stage 11: the probe recovers with a fresh snapshot once the
        # retry backoff expires.
        self.advance(600)
        stages.append(self.stage("recovered"))
        # Stage 12: no further samples — the probe's stale window crosses
        # while its long wait step is pending; last-good rows are retained.
        self.advance(1000)
        stages.append(self.stage("stale"))
        # Stage 13: cancel the slow probe mid-flight (explicit stop while
        # its long wait step is pending); rows are retained untouched.
        self.providers.stop("probe", "operator cancelled the slow probe")
        self.application.drain(4096)
        stages.append(self.stage("cancelled"))
        # Stage 14: too-small viewport, then recovery.
        self.backend.resize(TOO_SMALL)
        self.application.drain(4096)
        stages.append(self.stage("too-small"))
        self.backend.resize(FULL_SIZE)
        self.application.drain(4096)
        self.advance(5)
        stages.append(self.stage("recovered-size"))
        return stages

    def shutdown(self) -> None:
        if self.recorder is not None and self.record_path is not None:
            self.recorder.finalize(self.record_path)
        self.providers.shutdown()
        self.engine.close()
        while self.focus.scope_depth:
            if not self.focus.pop_scope("viewer shutdown"):
                break
        self.tree.close()
        self.backend.shutdown()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--record", type=Path, help="write an avui.record/v1 fixture")
    parser.add_argument(
        "--format", choices=("text", "json"), default="text", help="output mode"
    )
    arguments = parser.parse_args(argv)

    viewer = ProcessViewer(record_path=arguments.record)
    try:
        stages = viewer.run_tour()
    finally:
        viewer.shutdown()

    if arguments.format == "json":
        print(
            json.dumps(
                {
                    "application": APP_ID,
                    "scenario": "tour",
                    "families": ["AC-DATA", "AC-INPUT"],
                    "stages": [
                        {
                            "name": stage.name,
                            "provider": stage.provider,
                            "presentation": stage.presentation,
                            "rows": stage.rows,
                            "visible": stage.visible,
                            "filter": stage.filter,
                            "sort": stage.sort,
                            "selection": stage.selection,
                            "cursor": stage.cursor,
                        }
                        for stage in stages
                    ],
                },
                indent=2,
            )
        )
    else:
        for stage in stages:
            print(
                f"--- stage: {stage.name} (provider={stage.provider} "
                f"presentation={stage.presentation} rows={stage.rows} "
                f"visible={stage.visible} selection={stage.selection} "
                f"cursor={stage.cursor})"
            )
            print(stage.screen)
        print(
            "tour complete: "
            + ", ".join(f"{stage.name}={stage.visible}" for stage in stages)
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
