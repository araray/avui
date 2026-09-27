#!/usr/bin/env python3
"""System dashboard — AVUI reference application (Python realization).

Table 16.14 row "System dashboard": Stack/Dock layout, gauges (ProgressBar)
fed through live bindings, a rolling history list over a bounded keyed-list
model, provider scheduling on a virtual clock, and the complete Table 7.20
freshness presentation set.

Scenario families (declared for AVUI-DOC-013):
  AC-RENDER — deterministic headless frames (AC-02 fixture shape)
  AC-DATA   — provider lifecycle/freshness (AC-04) and keyed model ops (AC-07)
  AC-PERF   — bounded retention with visible overflow (AC-11 fixture shape)

The default `tour` scenario is fully deterministic: a VirtualClock scripts
loading -> good -> degraded -> error -> recovered -> stale on the CPU lane,
a memory lane with its own schedule, a flood step that overflows the
bounded history model (drops visible and counted), and a final too-small
resize round-trip. Run with --live for real /proc-backed SystemProvider
snapshots on the system clock.

Run (headless, deterministic):
    python3 examples/reference/system_dashboard/python/system_dashboard.py
Run (live system providers):
    python3 examples/reference/system_dashboard/python/system_dashboard.py --live
Record a replayable fixture:
    python3 examples/reference/system_dashboard/python/system_dashboard.py --record tour.json
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping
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
    KeyedListModel,
    MergePolicy,
    ModelRegistry,
    Provider,
    ProviderConfig,
    ProviderManager,
    RetryConfig,
    StaticProvider,
    SystemMetric,
    SystemProvider,
    SystemSpec,
    TestProvider,
    TestStep,
    TestStepKind,
    TimerProvider,
    TransformRegistry,
    TransformResult,
    WidgetBindingRegistry,
    make_property_adapter,
)
from avui.events import EventRouter
from avui.focus import FocusManager, ScopeConfig
from avui.layout import Axis, DockEdge, LayoutEngine, LayoutEngineConfig, Length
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
    ListSelectionMode,
    ListSortMode,
    ListView,
    ProgressBar,
    SplitPane,
    Stack,
    StatusBar,
)

APP_ID = "avui-reference-system-dashboard"
HISTORY_CAPACITY = 8
TOO_SMALL = Size(10, 3)
FULL_SIZE = Size(96, 24)


def gauge(identifier: str, title: str) -> tuple[ProgressBar, Frame]:
    """One telemetry gauge: a ProgressBar wrapped in a titled Frame."""

    bar = ProgressBar(WidgetConfig(identifier))
    bar.set_range(0.0, 100.0)
    bar.set_label(f"{title} use")
    frame = Frame(WidgetConfig(f"{identifier}-frame"))
    frame.set_title(title)
    frame.set_padding(1)
    frame.add_child(bar)
    return bar, frame


@dataclass(slots=True)
class Stage:
    """One observed point of the scripted tour."""

    name: str
    screen: str
    cpu_state: str
    memory_state: str
    history_size: int
    dropped: int


class Dashboard:
    """Own the full composed runtime for one scripted run."""

    def __init__(
        self,
        *,
        size: Size = FULL_SIZE,
        live: bool = False,
        record_path: Path | None = None,
    ) -> None:
        self.clock = VirtualClock()
        self.application = Application(APP_ID, self.clock)
        self.backend = HeadlessBackend(HeadlessConfig(size))
        self.backend.initialize()
        self.pipeline = FramePipeline(
            self.backend,
            self.clock,
            PipelineConfig(min_size=Size(20, 5)),
        )
        self.providers = ProviderManager(self.application)
        self.models = ModelRegistry(self.application)
        self.widgets = WidgetBindingRegistry()
        self.transforms = TransformRegistry.with_builtins()
        self.engine = BindingEngine(
            self.application,
            BindingContext(
                providers=self.providers,
                models=self.models,
                widgets=self.widgets,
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
                configuration={"scenario": "tour" if not live else "live"},
            )
            if record_path is not None
            else None
        )
        self.record_path = record_path
        self.frames: list[object] = []
        if self.recorder is not None:
            self.pipeline.set_frame_observer(self._observe_frame)
        self.root, self.cpu_bar, self.memory_bar, self.load_bar, self.history = (
            self._build_tree()
        )
        self._last_render_ms = 0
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
        self._wire_providers(live=live)
        self.tree.mount_root(self.root)
        self.application.drain(4096)
        self.focus.push_scope(ScopeConfig("main", self.root), "dashboard mount")

    # --- composition ---------------------------------------------------

    def _build_tree(
        self,
    ) -> tuple[
        Dock,
        ProgressBar,
        ProgressBar,
        ProgressBar,
        tuple[KeyedListModel, ListView],
    ]:
        cpu_bar, cpu_frame = gauge("cpu", "CPU")
        memory_bar, memory_frame = gauge("memory", "Memory")
        load_bar, load_frame = gauge("load", "Load average")
        for identifier, bar in (
            ("cpu", cpu_bar),
            ("memory", memory_bar),
            ("load", load_bar),
        ):
            self.widgets.register_widget(identifier, bar)
            value = bar.properties.find("value")
            assert value is not None
            self.widgets.expose(identifier, "value", make_property_adapter(value))

        gauges = Stack(WidgetConfig("gauges"), Axis.VERTICAL)
        gauges.set_gap(1)
        gauges.add_child(cpu_frame)
        gauges.add_child(memory_frame)
        gauges.add_child(load_frame)

        history_model = KeyedListModel(
            "history", "seq", buffer_capacity=HISTORY_CAPACITY
        )
        self.models.add(history_model)
        history = ListView(WidgetConfig("history-list"), history_model)
        history.set_selection_mode(ListSelectionMode.NONE)
        history.set_sort_mode(ListSortMode.NATURAL)
        history.set_show_count(True)
        history.set_empty_text("no samples yet")
        history_frame = Frame(WidgetConfig("history-frame"))
        history_frame.set_title("Sample history (bounded)")
        history_frame.set_footer(
            f"capacity {HISTORY_CAPACITY} — overflow drops are counted"
        )
        history_frame.set_padding(1)
        history_frame.add_child(history)

        workspace = SplitPane(WidgetConfig("workspace"), Axis.HORIZONTAL)
        workspace.set_weights([1, 1])
        workspace.set_minima([30, 34])
        workspace.add_child(gauges)
        workspace.add_child(history_frame)

        title = Label(WidgetConfig("title"))
        title.set_text("AVUI system dashboard — scheduled providers, live freshness")
        title.set_align(LabelAlign.CENTER)

        self.status = StatusBar(WidgetConfig("status"))
        self.status.set_fields(
            [
                {"id": "cpu", "text": "cpu …", "width": "auto"},
                {"id": "memory", "text": "memory …", "width": "auto"},
                {"id": "drops", "text": "drops 0", "width": "auto"},
                {"id": "clock", "text": "t=0ms", "width": "flex", "align": "right"},
            ]
        )

        root = Dock(WidgetConfig("root"))
        root.set_edges([DockEdge.TOP, DockEdge.FILL, DockEdge.BOTTOM])
        root.set_extents([Length.cells(1), Length.fill(), Length.cells(1)])
        root.add_child(title)
        root.add_child(workspace)
        root.add_child(self.status)
        return root, cpu_bar, memory_bar, load_bar, (history_model, history)

    def _wire_providers(self, *, live: bool) -> None:
        cpu: Provider
        memory: Provider
        load: Provider
        history: Provider
        if live:
            cpu = SystemProvider(
                ProviderConfig("cpu", interval_ms=200, stale_after_ms=1000),
                SystemSpec(SystemMetric.CPU),
            )
            memory = SystemProvider(
                ProviderConfig("memory", interval_ms=500, stale_after_ms=2000),
                SystemSpec(SystemMetric.MEMORY),
            )
            load = SystemProvider(
                ProviderConfig("load", interval_ms=1000, stale_after_ms=4000),
                SystemSpec(SystemMetric.LOADAVG),
            )
            history = TimerProvider(ProviderConfig("history", interval_ms=250))
        else:
            # CPU lane (Table 7.20 walk): good -> degraded (partial data,
            # last-good retained) -> error (retry backoff keeps DEGRADED,
            # last-good still retained) -> recovered. Steps fire at
            # t=5,165,315,465 ms of virtual time.
            cpu = TestProvider(
                ProviderConfig("cpu", stale_after_ms=1000),
                (
                    TestStep(delay_ms=5, value={"percent": 62.0}),
                    TestStep(
                        delay_ms=160,
                        kind=TestStepKind.EMIT_DEGRADED,
                        value={"percent": 41.0},
                        malformed=1,
                    ),
                    TestStep(
                        delay_ms=160,
                        kind=TestStepKind.EMIT_ERROR,
                        error="cpu sensor unavailable",
                    ),
                    TestStep(delay_ms=160, value={"percent": 55.5}),
                ),
            )
            # Memory lane: a good sample, then a hard failure whose retry
            # budget is one, so the provider itself reaches FAILED and the
            # gauge shows the distinct error presentation (last-good kept).
            memory = TestProvider(
                ProviderConfig(
                    "memory",
                    stale_after_ms=30000,
                    retry=RetryConfig(max_failures=1),
                ),
                (
                    TestStep(delay_ms=10, value={"percent": 71.0}),
                    TestStep(delay_ms=330, value={"percent": 73.5}),
                    TestStep(
                        delay_ms=170,
                        kind=TestStepKind.EMIT_ERROR,
                        error="meminfo read failed",
                    ),
                ),
            )
            load = StaticProvider(
                ProviderConfig("load"),
                {"percent": 12.5},
            )
            # A scheduled push provider: monotonic ticks on the virtual
            # clock. The bounded keyed-list model keeps the newest
            # HISTORY_CAPACITY samples and counts every drop, so sustained
            # scheduling makes retention and overflow visible (AC-PERF).
            history = TimerProvider(ProviderConfig("history", interval_ms=50))
        for provider in (cpu, memory, load):
            self.providers.add(provider)
        self.providers.add(history)

        for name in ("cpu", "load"):
            self.engine.add(
                BindingDeclaration(
                    f"{name}-gauge",
                    f"provider:{name}.percent",
                    f"widget:{name}.value",
                    type="number",
                    stale_after=0.8,
                )
            )
        # Memory keeps the default KEEP_LAST_GOOD error policy; the FAILED
        # provider state drives the error presentation through the Table
        # 7.20 freshness projection.
        self.engine.add(
            BindingDeclaration(
                "memory-gauge",
                "provider:memory.percent",
                "widget:memory.value",
                type="number",
                stale_after=2.5,
            )
        )

        # A registered runtime transform shapes each tick into the model's
        # record contract (registered transforms are the public path).
        def history_line(value: Any, _args: Mapping[str, Any]) -> TransformResult:
            if not isinstance(value, Mapping) or "tick" not in value:
                return TransformResult.failure(
                    "history_line expects a timer tick record"
                )
            return TransformResult.success(
                [
                    {
                        "seq": value["tick"],
                        "text": (
                            f"tick {value['tick']} @ {value.get('timestamp_ms')}ms"
                        ),
                    }
                ]
            )

        self.transforms.add("history_line", history_line)
        self.engine.add(
            BindingDeclaration(
                "history-feed",
                "provider:history",
                f"model:{self.history[0].id}",
                transform=("history_line",),
                merge=MergePolicy.UPSERT,
            )
        )

    # --- driving ---------------------------------------------------------

    def _observe_frame(self, frame: Any) -> None:
        recorder = self.recorder
        if recorder is None:
            return
        self.frames.append(frame)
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

    def _provider_state(self, identifier: str) -> str:
        provider = self.providers.lookup(identifier)
        assert provider is not None
        return provider.state.value

    def _refresh_status(self) -> None:
        self.status.set_field_text(
            "cpu", f"cpu {self.cpu_bar.presentation_state.value}"
        )
        self.status.set_field_text(
            "memory", f"mem {self.memory_bar.presentation_state.value}"
        )
        dropped = self.history[0].buffer.dropped
        self.status.set_field_text(
            "drops",
            f"history {len(self.history[0])}/{HISTORY_CAPACITY} drops {dropped}",
        )
        self.status.set_field_text("clock", f"t={self.clock.now_ms}ms")

    def advance(self, milliseconds: int) -> None:
        # The scheduler fires at most one periodic tick per queue drain, so
        # virtual time advances in tick-sized steps with a drain after each
        # — every scheduled event is observed, never coalesced away.
        remaining = milliseconds
        while remaining > 0:
            step = min(remaining, 50)
            self.clock.advance_ms(step)
            self.application.drain(65536)
            remaining -= step
        if self.clock.now_ms - self._last_render_ms >= 40:
            self.render()
            self._last_render_ms = self.clock.now_ms

    def stage(self, name: str) -> Stage:
        self._refresh_status()
        # Force a deterministic full-repair frame so every observed stage
        # commits exactly once, independent of the rate cap and of whether
        # the previous advance() already consumed the damage.
        self.pipeline.request_full_repair()
        frame = self.pipeline.render_frame_now()
        assert frame is not None and frame.commit_succeeded, (
            f"stage {name} did not commit a frame"
        )
        self.tree.note_frame_committed()
        self._last_render_ms = self.clock.now_ms
        return Stage(
            name=name,
            screen=self.backend.plain_text(),
            cpu_state=self.cpu_bar.presentation_state.value,
            memory_state=self.memory_bar.presentation_state.value,
            history_size=len(self.history[0]),
            dropped=self.history[0].buffer.dropped,
        )

    def key(self, value: str) -> None:
        event = self.emitter.emit("input.key.pressed", {"key": value, "repeat": False})
        self.router.dispatch_input(event)
        self.application.drain(4096)

    def run_tour(self) -> list[Stage]:
        stages: list[Stage] = []
        # Stage 1: nothing started — loading placeholders everywhere.
        stages.append(self.stage("loading"))
        # Stage 2: providers start; first samples arrive (cpu@5, mem@10).
        for identifier in ("cpu", "memory", "load", "history"):
            self.providers.start(identifier)
        self.advance(50)
        stages.append(self.stage("good"))
        # Stage 3: CPU turns degraded at t=165 (partial data, last-good kept).
        self.advance(160)
        stages.append(self.stage("degraded"))
        # Stage 4: CPU errors at t=325; retry keeps DEGRADED with last-good.
        self.advance(160)
        stages.append(self.stage("error-backoff"))
        # Stage 5: CPU recovers at t=485; memory fails hard at t=510 with
        # the MARK_TARGET_ERROR policy, and the bounded history overflows.
        self.advance(160)
        stages.append(self.stage("recovered"))
        self.advance(60)
        stages.append(self.stage("memory-error"))
        # Interaction: focus moves into the history list and scrolls it.
        self.key("Right")
        self.key("Down")
        self.advance(10)
        stages.append(self.stage("focused+scrolled"))
        # Stage 6: no further samples — binding stale windows cross.
        self.advance(900)
        stages.append(self.stage("stale"))
        # Stage 7: too-small viewport, then recovery.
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
            if not self.focus.pop_scope("dashboard shutdown"):
                break
        self.tree.close()
        self.backend.shutdown()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--size", default="96x24", help="viewport WxH")
    parser.add_argument("--live", action="store_true", help="real system providers")
    parser.add_argument("--record", type=Path, help="write an avui.record/v1 fixture")
    parser.add_argument(
        "--format", choices=("text", "json"), default="text", help="output mode"
    )
    arguments = parser.parse_args(argv)
    width_text, _, height_text = arguments.size.partition("x")
    size = Size(int(width_text), int(height_text))

    dashboard = Dashboard(size=size, live=arguments.live, record_path=arguments.record)
    try:
        if arguments.live:
            # One bounded real-time sweep of the live providers.
            for identifier in ("cpu", "memory", "load", "history"):
                dashboard.providers.start(identifier)
            import time

            for _ in range(10):
                time.sleep(0.2)
                dashboard.clock.advance_ms(200)
                dashboard.application.drain(4096)
                dashboard.render()
            dashboard._refresh_status()
            dashboard.render()
            stages = [
                Stage(
                    "live-sweep",
                    dashboard.backend.plain_text(),
                    dashboard.cpu_bar.presentation_state.value,
                    dashboard.memory_bar.presentation_state.value,
                    len(dashboard.history[0]),
                    dashboard.history[0].buffer.dropped,
                )
            ]
        else:
            stages = dashboard.run_tour()
    finally:
        dashboard.shutdown()

    if arguments.format == "json":
        print(
            json.dumps(
                {
                    "application": APP_ID,
                    "scenario": "live" if arguments.live else "tour",
                    "families": ["AC-RENDER", "AC-DATA", "AC-PERF"],
                    "stages": [
                        {
                            "name": stage.name,
                            "cpu": stage.cpu_state,
                            "memory": stage.memory_state,
                            "history": stage.history_size,
                            "dropped": stage.dropped,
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
                f"--- stage: {stage.name} (cpu={stage.cpu_state} memory={stage.memory_state})"
            )
            print(stage.screen)
        print(
            "tour complete: "
            + ", ".join(
                f"{stage.name}={stage.cpu_state}/{stage.memory_state}"
                for stage in stages
            )
        )
        print(
            f"history retained {stages[-1].history_size}/{HISTORY_CAPACITY} "
            f"dropped {stages[-1].dropped}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
