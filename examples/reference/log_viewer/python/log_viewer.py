#!/usr/bin/env python3
"""Log viewer — AVUI reference application (Python realization).

Table 16.14 row "Log viewer": a bounded stream model fed by a scheduled
provider, a virtualized ListView with budget-bounded regex filtering, the
eviction marker under sustained flood, and safe export with redaction.

Scenario families (declared for AVUI-DOC-013):
  AC-DATA — stream model retention/overflow (AC-07/AC-11 fixture shapes)
  AC-SEC  — regex budgets (AVUI-DAT-021/022) and export redaction
            (AVUI-SER-014..018)

The default `tour` scenario is fully deterministic on a VirtualClock:
empty -> loading -> streaming -> regex filter -> budget-exceeded filter
(the bounded regex aborts a catastrophic pattern instead of hanging) ->
flood overflow with counted drops -> health provider degraded/error ->
scrolled off tail (eviction marker) -> too-small -> recovered -> export.
Run with --live to tail a real file through a FileProvider, --export to
write the current dataset, --record to capture an avui.record/v1 fixture.

Run (headless, deterministic):
    python3 examples/reference/log_viewer/python/log_viewer.py
Run (tail a real file):
    python3 examples/reference/log_viewer/python/log_viewer.py --live app.log
Export the bounded stream:
    python3 examples/reference/log_viewer/python/log_viewer.py --export out.csv
Record a replayable fixture:
    python3 examples/reference/log_viewer/python/log_viewer.py --record tour.json
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import threading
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
    StreamModel,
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
from avui.layout import DockEdge, LayoutEngine, LayoutEngineConfig, Length
from avui.persistence.export import (
    ExportDataset,
    ExportFormat,
    ExportOperationResult,
    ExportRequest,
    ExportScope,
    ExportService,
)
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
    ListFilterMode,
    ListView,
    StatusBar,
)

APP_ID = "avui-reference-log-viewer"
STREAM_CAPACITY = 24
FEED_INTERVAL_MS = 10
FULL_SIZE = Size(96, 24)
TOO_SMALL = Size(10, 3)

LEVELS = ("INFO", "INFO", "WARN", "ERROR", "DEBUG")
COMPONENTS = ("auth", "sync", "storage", "net", "worker")

# A catastrophic-but-supported pattern: bounded regex evaluation must abort
# with the run-level "pattern too slow" error rather than hang (AVUI-DAT-022).
HOSTILE_PATTERN = r"^(a+)+b"
HOSTILE_SUBJECT = "a" * 1200


@dataclass(slots=True)
class Stage:
    """One observed point of the scripted tour."""

    name: str
    visible: int
    retained: int
    dropped: int
    filter: str
    filter_error: str
    provider_state: str
    health_text: str
    screen: str = ""


def record_for(tick: int) -> dict[str, Any]:
    """The deterministic record emitted for timer tick `tick`."""

    level = LEVELS[tick % len(LEVELS)]
    component = COMPONENTS[tick % len(COMPONENTS)]
    record: dict[str, Any] = {
        "seq": tick,
        "level": level,
        "component": component,
        "text": f"{tick:04d} [{component}] {level} message #{tick}",
    }
    if tick % 7 == 3:
        # Secret-bearing lines prove export redaction (AVUI-SER-016).
        record["token"] = f"secret-{tick:04d}"
    if tick == 2:
        # One adversarial line: under a catastrophic filter pattern the
        # bounded engine aborts instead of hanging (AVUI-DAT-022).
        record["text"] = HOSTILE_SUBJECT
    return record


class LogViewer:
    """Own the full composed runtime for one scripted run."""

    def __init__(
        self,
        *,
        size: Size = FULL_SIZE,
        live_path: Path | None = None,
        record_path: Path | None = None,
        redact_keys: tuple[str, ...] = ("token",),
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
                configuration={"scenario": "live" if live_path else "tour"},
            )
            if record_path is not None
            else None
        )
        self.record_path = record_path
        self._last_render_ms = 0
        if self.recorder is not None:
            self.pipeline.set_frame_observer(self._observe_frame)
        self.stream, self.view_model = self._build_models()
        self.root, self.list_view, self.health_label = self._build_tree()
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
        self._wire_providers(live_path=live_path)
        self.tree.mount_root(self.root)
        self.application.drain(4096)
        self.focus.push_scope(ScopeConfig("main", self.root), "viewer mount")

    # --- composition ---------------------------------------------------

    def _build_models(self) -> tuple[StreamModel, KeyedListModel]:
        stream = StreamModel("events", "seq", capacity=STREAM_CAPACITY)
        view = KeyedListModel("view", "seq", buffer_capacity=STREAM_CAPACITY)
        self.models.add(stream)
        self.models.add(view)
        return stream, view

    def _build_tree(self) -> tuple[Dock, ListView, Label]:
        self.status = StatusBar(WidgetConfig("status"))
        self.status.set_fields(
            [
                {"id": "health", "text": "health …", "width": "auto"},
                {"id": "match", "text": "match 0", "width": "auto"},
                {"id": "drops", "text": "drops 0", "width": "auto"},
                {"id": "clock", "text": "t=0ms", "width": "flex", "align": "right"},
            ]
        )

        list_view = ListView(WidgetConfig("events-list"), self.view_model)
        list_view.set_filter_mode(ListFilterMode.REGEX)
        list_view.set_empty_text("no events captured yet")
        list_view.set_show_count(True)
        frame = Frame(WidgetConfig("events-frame"))
        frame.set_title("Event stream (bounded, regex filter /)")
        frame.set_footer(f"capacity {STREAM_CAPACITY} — dropped oldest are counted")
        frame.set_padding(1)
        frame.add_child(list_view)

        title = Label(WidgetConfig("title"))
        title.set_text("AVUI log viewer — stream model, budgeted regex, safe export")
        title.set_align(LabelAlign.CENTER)

        health = Label(WidgetConfig("health"))
        health.set_text("health: starting")

        root = Dock(WidgetConfig("root"))
        root.set_edges([DockEdge.TOP, DockEdge.TOP, DockEdge.FILL, DockEdge.BOTTOM])
        root.set_extents(
            [Length.cells(1), Length.cells(1), Length.fill(), Length.cells(1)]
        )
        root.add_child(title)
        root.add_child(health)
        root.add_child(frame)
        root.add_child(self.status)
        return root, list_view, health

    def _wire_providers(self, *, live_path: Path | None) -> None:
        feed: Provider
        if live_path is not None:
            from avui.data import FileMode, FileProvider, FileSpec

            feed = FileProvider(
                ProviderConfig("feed", interval_ms=100, stale_after_ms=1000),
                FileSpec(path=str(live_path), mode=FileMode.TAIL),
            )
        else:
            feed = TimerProvider(ProviderConfig("feed", interval_ms=FEED_INTERVAL_MS))
        # The health lane scripts the provider FSM (AC-04 shapes): good ->
        # degraded -> error (retry budget one) alongside the live feed.
        health = TestProvider(
            ProviderConfig(
                "health",
                stale_after_ms=600,
                retry=RetryConfig(max_failures=1),
            ),
            (
                TestStep(delay_ms=5, value={"state": "good"}),
                TestStep(
                    delay_ms=250,
                    kind=TestStepKind.EMIT_DEGRADED,
                    value={"state": "degraded"},
                    malformed=1,
                ),
                TestStep(
                    delay_ms=200,
                    kind=TestStepKind.EMIT_ERROR,
                    error="collector pipeline stalled",
                ),
                TestStep(delay_ms=200, value={"state": "recovered"}),
            ),
        )
        self.providers.add(feed)
        self.providers.add(health)

        self.widgets.register_widget("health", self.health_label)
        text = self.health_label.properties.find("text")
        assert text is not None
        self.widgets.expose("health", "text", make_property_adapter(text))
        self.engine.add(
            BindingDeclaration(
                "health-state",
                "provider:health.state",
                "widget:health.text",
                type="string",
                stale_after=0.5,
            )
        )

        def log_record(value: Any, _args: Mapping[str, Any]) -> TransformResult:
            if live_path is not None:
                # Tail mode already produces record batches.
                return TransformResult.success(value)
            if not isinstance(value, dict) or "tick" not in value:
                return TransformResult.failure("log_record expects a timer tick record")
            return TransformResult.success([record_for(int(value["tick"]))])

        self.transforms.add("log_record", log_record)
        self.engine.add(
            BindingDeclaration(
                "stream-feed",
                "provider:feed",
                f"model:{self.stream.id}",
                transform=("log_record",),
                merge=MergePolicy.APPEND,
            )
        )
        self.engine.add(
            BindingDeclaration(
                "view-feed",
                "provider:feed",
                f"model:{self.view_model.id}",
                transform=("log_record",),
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

    def _refresh_status(self) -> None:
        self.status.set_field_text(
            "match", f"match {self.list_view.visible_item_count}"
        )
        dropped = self.stream.buffer.dropped
        self.status.set_field_text(
            "drops",
            f"stream {len(self.stream)}/{STREAM_CAPACITY} drops {dropped}",
        )
        self.status.set_field_text("clock", f"t={self.clock.now_ms}ms")

    def advance(self, milliseconds: int) -> None:
        remaining = milliseconds
        while remaining > 0:
            step = min(remaining, FEED_INTERVAL_MS)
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
        provider = self.providers.lookup("health")
        assert provider is not None
        return Stage(
            name=name,
            visible=self.list_view.visible_item_count,
            retained=len(self.stream),
            dropped=self.stream.buffer.dropped,
            filter=self.list_view.filter,
            filter_error=self.list_view.filter_error,
            provider_state=provider.state.value,
            health_text=self.health_label.text,
            screen=self.backend.plain_text(),
        )

    def key(self, value: str) -> None:
        event = self.emitter.emit("input.key.pressed", {"key": value, "repeat": False})
        self.router.dispatch_input(event)
        self.application.drain(4096)

    def run_tour(self) -> tuple[list[Stage], dict[str, Any]]:
        stages: list[Stage] = []
        # Stage 1: nothing captured — the empty presentation.
        stages.append(self.stage("empty"))
        # Stage 2: providers start; the view shows the loading state.
        for identifier in ("feed", "health"):
            self.providers.start(identifier)
        stages.append(self.stage("loading"))
        # Stage 3: streaming; capacity not yet reached.
        self.advance(120)
        stages.append(self.stage("streaming"))
        # Stage 4: regex filter narrows the virtualized view.
        assert self.list_view.set_filter("ERROR|token")
        self.advance(60)
        stages.append(self.stage("filtered"))
        # Stage 5: a catastrophic pattern under the per-record budget —
        # the bounded engine aborts and the filter surfaces the error.
        assert self.list_view.set_filter(HOSTILE_PATTERN)
        self.advance(10)
        stages.append(self.stage("budget-exceeded"))
        assert self.list_view.clear_filter()
        # Stage 6: health provider degrades (partial data, last-good kept).
        self.advance(100)
        stages.append(self.stage("health-degraded"))
        # Stage 7: sustained flood overflows the bounded stream; the
        # oldest records are dropped and the drops are counted.
        self.advance(400)
        stages.append(self.stage("flood"))
        # Interaction: scroll off the tail so the eviction marker shows.
        self.key("PageUp")
        self.advance(20)
        stages.append(self.stage("scrolled-top"))
        # Stage 8: too-small viewport, then recovery.
        self.backend.resize(TOO_SMALL)
        self.application.drain(4096)
        stages.append(self.stage("too-small"))
        self.backend.resize(FULL_SIZE)
        self.application.drain(4096)
        self.advance(5)
        stages.append(self.stage("recovered"))
        export_summary = self.export()
        return stages, export_summary

    # --- export ----------------------------------------------------------

    def export(
        self,
        path: Path | None = None,
        fmt: ExportFormat = ExportFormat.CSV,
        scope: ExportScope = ExportScope.ALL,
    ) -> dict[str, Any]:
        """Snapshot the bounded stream through the safe export service."""

        cleanup = path is None
        if path is None:
            path = Path(tempfile.mkdtemp(prefix="avui-log-viewer-")) / "events.csv"
        records = (
            tuple(
                self.stream.buffer.at(index).record for index in range(len(self.stream))
            )
            if scope == ExportScope.ALL
            else tuple(
                self.view_model.at(index) for index in range(len(self.view_model))
            )
        )
        dataset = ExportDataset(
            records=records,
            columns=("seq", "level", "component", "text", "token"),
        )
        done = threading.Event()
        outcome: dict[str, Any] = {}

        def completed(result: ExportOperationResult) -> None:
            outcome["status"] = result.status
            if result.result is not None:
                summary: dict[str, Any] = dict(result.result.to_json())
                outcome["rows"] = summary.get("rowCount")
                redaction = summary.get("redaction", {})
                outcome["redacted"] = redaction.get("valuesRedacted")
                outcome["excluded"] = redaction.get("fieldsExcluded")
            done.set()

        service = ExportService()
        try:
            start = service.start(
                ExportRequest(format=fmt, destination=path, scope=scope, force=True),
                dataset,
                "log-viewer-export",
                completed,
            )
            assert start.terminal is None, "export refused to start"
            assert done.wait(timeout=10), "export did not complete"
        finally:
            service.close()
        if cleanup:
            path.unlink(missing_ok=True)
            path.parent.rmdir()
        return {
            "status": outcome.get("status"),
            "rows": outcome.get("rows"),
            "redacted": outcome.get("redacted"),
            "excluded": outcome.get("excluded"),
        }

    def run_live(self, seconds: float = 2.0) -> list[Stage]:
        import time

        for identifier in ("feed", "health"):
            self.providers.start(identifier)
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            time.sleep(0.2)
            self.clock.advance_ms(200)
            self.application.drain(4096)
            self.render()
        self._refresh_status()
        self.render()
        provider = self.providers.lookup("health")
        assert provider is not None
        return [
            Stage(
                "live-sweep",
                self.list_view.visible_item_count,
                len(self.stream),
                self.stream.buffer.dropped,
                self.list_view.filter,
                self.list_view.filter_error,
                provider.state.value,
                self.health_label.text,
                self.backend.plain_text(),
            )
        ]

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
    parser.add_argument("--live", type=Path, help="tail a real file")
    parser.add_argument("--filter", help="start with a regex filter")
    parser.add_argument("--export", type=Path, help="write the stream after the tour")
    parser.add_argument(
        "--export-format",
        choices=("csv", "tsv", "json", "jsonl", "markdown", "text"),
        default="csv",
    )
    parser.add_argument("--record", type=Path, help="write an avui.record/v1 fixture")
    parser.add_argument(
        "--format", choices=("text", "json"), default="text", help="output mode"
    )
    arguments = parser.parse_args(argv)

    viewer = LogViewer(live_path=arguments.live, record_path=arguments.record)
    try:
        if arguments.filter:
            viewer.list_view.set_filter(arguments.filter)
        if arguments.live is not None:
            stages = viewer.run_live()
            export_summary: dict[str, Any] = {}
        else:
            stages, export_summary = viewer.run_tour()
            if arguments.export is not None:
                summary = viewer.export(
                    path=arguments.export,
                    fmt=ExportFormat(arguments.export_format),
                    scope=ExportScope.ALL,
                )
                print(
                    f"exported {summary.get('rows')} rows to {arguments.export} "
                    f"({summary.get('redacted')} values redacted)",
                    file=sys.stderr,
                )
    finally:
        viewer.shutdown()

    if arguments.format == "json":
        print(
            json.dumps(
                {
                    "application": APP_ID,
                    "scenario": "live" if arguments.live else "tour",
                    "families": ["AC-DATA", "AC-SEC"],
                    "stages": [
                        {
                            "name": stage.name,
                            "visible": stage.visible,
                            "retained": stage.retained,
                            "dropped": stage.dropped,
                            "filter": stage.filter,
                            "filter_error": stage.filter_error,
                            "provider": stage.provider_state,
                            "health": stage.health_text,
                        }
                        for stage in stages
                    ],
                    "export": export_summary,
                },
                indent=2,
            )
        )
    else:
        for stage in stages:
            print(
                f"--- stage: {stage.name} "
                f"(visible={stage.visible} retained={stage.retained} "
                f"dropped={stage.dropped} provider={stage.provider_state})"
            )
            print(stage.screen)
            print(f"    filter={stage.filter!r} error={stage.filter_error!r}")
        print(
            "tour complete: "
            + ", ".join(f"{stage.name}={stage.visible}" for stage in stages)
        )
        print(f"export: {export_summary}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
