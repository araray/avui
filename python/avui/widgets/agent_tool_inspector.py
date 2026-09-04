"""Bounded tool-call inspector and generic lifecycle stream bridge."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import Enum
import json
from typing import Any
import weakref

from avui.commands import (
    CommandContext,
    CommandRegistry,
    CommandResult,
    HandlerTier,
    valid_command_id,
)
from avui.core import Point, Rect, Size, Visibility
from avui.data import (
    ColumnMeta,
    EventStreamAdapter,
    EvictionPolicy,
    MergePolicy,
    RecordBuffer,
    RedactionPolicy,
    Redactor,
    StreamSequencerConfig,
    TableModel,
    is_gap_marker,
)
from avui.errors import ArgumentError
from avui.layout import LayoutContext
from avui.render import Painter
from avui.runtime import Scheduler
from avui.text import graphemes, sanitize
from avui.widget import DataWidget, InvalidationClass, PresentationState, WidgetConfig

from .table import Table, TableSelectionMode
from .text_buffer import TextBuffer, TextBufferConfig
from .text_view import TextView

DEFAULT_TOOL_CALL_CAPACITY = 1_000
DEFAULT_TOOL_PREVIEW_BYTES = 4_096
DEFAULT_TOOL_DETAIL_BYTES = 256 * 1024
DEFAULT_TOOL_TOTAL_BYTES = 16 * 1024 * 1024
_REDACTION_MASK = "***REDACTED***"


class ToolCallStatus(str, Enum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class AgentToolInspectorConfig:
    capacity: int = DEFAULT_TOOL_CALL_CAPACITY
    preview_bytes: int = DEFAULT_TOOL_PREVIEW_BYTES
    detail_bytes: int = DEFAULT_TOOL_DETAIL_BYTES
    max_total_bytes: int = DEFAULT_TOOL_TOTAL_BYTES

    def __post_init__(self) -> None:
        values = (
            ("capacity", self.capacity, 1, 100_000),
            ("preview_bytes", self.preview_bytes, 1, 64 * 1024),
            ("detail_bytes", self.detail_bytes, self.preview_bytes, 4 * 1024 * 1024),
            (
                "max_total_bytes",
                self.max_total_bytes,
                self.detail_bytes,
                256 * 1024 * 1024,
            ),
        )
        for name, value, minimum, maximum in values:
            if type(value) is not int or not minimum <= value <= maximum:
                raise ArgumentError(
                    f"agent-tool-inspector {name} must be in [{minimum}, {maximum}]",
                    parameter=name,
                    source="avui.widgets.AgentToolInspectorConfig",
                    context={"minimum": minimum, "maximum": maximum},
                )


@dataclass(frozen=True, slots=True)
class ToolCallRecord:
    call_id: str
    tool_name: str
    command_address: str
    arguments: object
    arguments_redacted: bool
    arguments_truncated: bool
    status: ToolCallStatus
    started_ms: int
    finished_ms: int | None = None
    stdout: str = ""
    stderr: str = ""
    result: object = None
    result_present: bool = False
    stdout_truncated: bool = False
    stderr_truncated: bool = False
    result_truncated: bool = False
    stdout_dropped_bytes: int = 0
    stderr_dropped_bytes: int = 0
    error_digest: str = ""
    trace_id: str = ""


def _first_bytes(value: str, maximum: int) -> tuple[str, bool]:
    if len(value.encode()) <= maximum:
        return value, False
    output: list[str] = []
    used = 0
    for cluster in graphemes(value):
        size = len(cluster.encode())
        if used + size > maximum:
            break
        output.append(cluster)
        used += size
    return "".join(output), True


def _has_redaction(value: object) -> bool:
    if isinstance(value, str):
        return _REDACTION_MASK in value or "[REDACTED]" in value
    if isinstance(value, list):
        return any(_has_redaction(item) for item in value)
    if isinstance(value, dict):
        return any(_has_redaction(item) for item in value.values())
    return False


def _canonical_address(value: str) -> str:
    if value.startswith("command:"):
        return value if valid_command_id(value[8:]) else ""
    return f"command:{value}" if valid_command_id(value) else ""


class AgentToolInspectorModel:
    """Redacts before storage and retains complete calls at bounded edges."""

    def __init__(
        self,
        config: AgentToolInspectorConfig | None = None,
        redaction: RedactionPolicy | None = None,
    ) -> None:
        self._config = config or AgentToolInspectorConfig()
        if not isinstance(self._config, AgentToolInspectorConfig):
            raise ArgumentError(
                "agent tool inspector config must be typed",
                parameter="config",
                source="avui.widgets.AgentToolInspectorModel.__init__",
            )
        self._redactor = Redactor(redaction)
        self._calls: deque[ToolCallRecord] = deque()
        self._retained_bytes = 0
        self._revision = 0
        self._dropped_calls = 0
        self._dropped_bytes = 0
        self._stream_dropped = 0
        self._stream_malformed = 0
        self._sequence_gaps = 0
        self._missing_sequences = 0
        self._late_dropped = 0
        self._observers: dict[int, Callable[[], None]] = {}
        self._next_observer = 1

    @property
    def config(self) -> AgentToolInspectorConfig:
        return self._config

    @property
    def calls(self) -> tuple[ToolCallRecord, ...]:
        return tuple(self._calls)

    @property
    def revision(self) -> int:
        return self._revision

    @property
    def retained_bytes(self) -> int:
        return self._retained_bytes

    @property
    def dropped_calls(self) -> int:
        return self._dropped_calls

    @property
    def dropped_bytes(self) -> int:
        return self._dropped_bytes

    @property
    def stream_dropped(self) -> int:
        return self._stream_dropped

    @property
    def stream_malformed(self) -> int:
        return self._stream_malformed

    @property
    def sequence_gaps(self) -> int:
        return self._sequence_gaps

    @property
    def missing_sequences(self) -> int:
        return self._missing_sequences

    @property
    def late_dropped(self) -> int:
        return self._late_dropped

    def call(self, call_id: str) -> ToolCallRecord | None:
        return next((item for item in self._calls if item.call_id == call_id), None)

    @staticmethod
    def _record_bytes(call: ToolCallRecord) -> int:
        payloads = (
            call.call_id,
            call.tool_name,
            call.command_address,
            json.dumps(call.arguments, ensure_ascii=False, separators=(",", ":")),
            call.stdout,
            call.stderr,
            json.dumps(call.result, ensure_ascii=False, separators=(",", ":"))
            if call.result_present
            else "",
            call.error_digest,
            call.trace_id,
        )
        return sum(len(value.encode()) for value in payloads)

    def _replace(self, call_id: str, selected: ToolCallRecord) -> bool:
        for index, current in enumerate(self._calls):
            if current.call_id == call_id:
                self._calls[index] = selected
                self._changed()
                return True
        return False

    def _changed(self) -> None:
        self._retained_bytes = sum(self._record_bytes(call) for call in self._calls)
        while len(self._calls) > 1 and (
            len(self._calls) > self._config.capacity
            or self._retained_bytes > self._config.max_total_bytes
        ):
            removed = self._calls.popleft()
            size = self._record_bytes(removed)
            self._retained_bytes -= size
            self._dropped_calls += 1
            self._dropped_bytes += size
        self._revision += 1
        for observer in tuple(self._observers.values()):
            observer()

    def _bounded_json(self, value: object) -> tuple[object, bool]:
        selected = self._redactor.redact(value)
        spelling = json.dumps(selected, ensure_ascii=False, separators=(",", ":"))
        bounded, truncated = _first_bytes(spelling, self._config.detail_bytes)
        return (bounded if truncated else selected), truncated

    def begin_call(
        self,
        call_id: str,
        tool_name: str,
        command_address: str,
        arguments: object,
        trace_id: str,
        monotonic_ms: int,
    ) -> bool:
        address = _canonical_address(command_address)
        if (
            not all(
                isinstance(value, str) and value
                for value in (call_id, tool_name, trace_id)
            )
            or not address
            or type(monotonic_ms) is not int
            or monotonic_ms < 0
            or self.call(call_id) is not None
        ):
            return False
        redacted_arguments = self._redactor.redact(arguments)
        safe_arguments, truncated = self._bounded_json(redacted_arguments)
        self._calls.append(
            ToolCallRecord(
                call_id,
                sanitize(tool_name),
                address,
                safe_arguments,
                _has_redaction(redacted_arguments),
                truncated,
                ToolCallStatus.RUNNING,
                monotonic_ms,
                trace_id=sanitize(trace_id),
            )
        )
        self._changed()
        return True

    def _append_output(self, call_id: str, value: str, stderr: bool) -> bool:
        selected = self.call(call_id)
        if selected is None or selected.status is not ToolCallStatus.RUNNING:
            return False
        safe = self._redactor.redact_text(sanitize(value))
        field = "stderr" if stderr else "stdout"
        truncated_field = f"{field}_truncated"
        dropped_field = f"{field}_dropped_bytes"
        if getattr(selected, truncated_field):
            updated = replace(
                selected,
                **{
                    dropped_field: getattr(selected, dropped_field) + len(safe.encode())
                },
            )
        else:
            combined = getattr(selected, field) + safe
            bounded, truncated = _first_bytes(combined, self._config.detail_bytes)
            updated = replace(
                selected,
                **{
                    field: bounded,
                    truncated_field: truncated,
                    dropped_field: getattr(selected, dropped_field)
                    + len(combined.encode())
                    - len(bounded.encode()),
                },
            )
        return self._replace(call_id, updated)

    def append_stdout(self, call_id: str, value: str) -> bool:
        return self._append_output(call_id, value, False)

    def append_stderr(self, call_id: str, value: str) -> bool:
        return self._append_output(call_id, value, True)

    def set_result(self, call_id: str, value: object) -> bool:
        selected = self.call(call_id)
        if selected is None or selected.status is not ToolCallStatus.RUNNING:
            return False
        result, truncated = self._bounded_json(value)
        return self._replace(
            call_id,
            replace(
                selected, result=result, result_present=True, result_truncated=truncated
            ),
        )

    def finish_call(
        self,
        call_id: str,
        status: ToolCallStatus,
        monotonic_ms: int,
        error_digest: str = "",
    ) -> bool:
        selected = self.call(call_id)
        if (
            selected is None
            or selected.status is not ToolCallStatus.RUNNING
            or status is ToolCallStatus.RUNNING
            or type(monotonic_ms) is not int
            or monotonic_ms < selected.started_ms
        ):
            return False
        return self._replace(
            call_id,
            replace(
                selected,
                status=status,
                finished_ms=monotonic_ms,
                error_digest=self._redactor.redact_text(sanitize(error_digest)),
            ),
        )

    @staticmethod
    def duration_ms(call: ToolCallRecord, now_ms: int) -> int:
        return max(
            0,
            (call.finished_ms if call.finished_ms is not None else now_ms)
            - call.started_ms,
        )

    def set_stream_counters(
        self, dropped: int, malformed: int, gaps: int, missing: int, late_dropped: int
    ) -> None:
        values = (dropped, malformed, gaps, missing, late_dropped)
        current = (
            self._stream_dropped,
            self._stream_malformed,
            self._sequence_gaps,
            self._missing_sequences,
            self._late_dropped,
        )
        if values == current:
            return
        (
            self._stream_dropped,
            self._stream_malformed,
            self._sequence_gaps,
            self._missing_sequences,
            self._late_dropped,
        ) = values
        self._changed()

    def clear(self) -> None:
        self._calls.clear()
        self._retained_bytes = 0
        self._changed()

    def add_observer(self, observer: Callable[[], None]) -> int:
        identifier = self._next_observer
        self._next_observer += 1
        self._observers[identifier] = observer
        return identifier

    def remove_observer(self, identifier: int) -> bool:
        return self._observers.pop(identifier, None) is not None

    def inspect(self) -> dict[str, object]:
        return {
            "revision": self._revision,
            "retained_bytes": self._retained_bytes,
            "dropped_calls": self._dropped_calls,
            "dropped_bytes": self._dropped_bytes,
            "stream_dropped": self._stream_dropped,
            "stream_malformed": self._stream_malformed,
            "sequence_gaps": self._sequence_gaps,
            "missing_sequences": self._missing_sequences,
            "late_dropped": self._late_dropped,
            "calls": [
                {
                    **{name: getattr(call, name) for name in call.__dataclass_fields__},
                    "status": call.status.value,
                }
                for call in self._calls
            ],
        }


class ToolActionService(ABC):
    """Host policy seam for capability/approval-aware cancellation and retry."""

    @abstractmethod
    def can_cancel(self, call: ToolCallRecord, context: CommandContext) -> bool: ...

    @abstractmethod
    def can_retry(self, call: ToolCallRecord, context: CommandContext) -> bool: ...

    @abstractmethod
    def cancel(
        self, call: ToolCallRecord, context: CommandContext
    ) -> CommandResult: ...

    @abstractmethod
    def retry(self, call: ToolCallRecord, context: CommandContext) -> CommandResult: ...


class AgentToolInspectorStream:
    def __init__(
        self,
        model: AgentToolInspectorModel,
        capacity: int = 10_000,
        sequencer: StreamSequencerConfig | None = None,
    ) -> None:
        if not isinstance(model, AgentToolInspectorModel):
            raise ArgumentError(
                "tool inspector stream requires its typed model",
                parameter="model",
                source="avui.widgets.AgentToolInspectorStream.__init__",
            )
        self.model = model
        self.adapter = EventStreamAdapter(
            RecordBuffer(capacity, EvictionPolicy.DROP_OLDEST),
            "sequence",
            sequencer,
        )

    def feed_event(self, event: object) -> None:
        self.adapter.feed_event(event)
        self._publish_counters()

    def _process(self, event: object) -> None:
        if is_gap_marker(event) or not isinstance(event, dict):
            return
        kind, call_id = event.get("kind"), event.get("call_id")
        if not isinstance(kind, str) or not isinstance(call_id, str):
            return
        if kind == "started":
            self.model.begin_call(
                call_id,
                event.get("tool_name", ""),
                event.get("command_address", ""),
                event.get("arguments", {}),
                event.get("trace_id", ""),
                event.get("monotonic_ms", -1),
            )
        elif kind == "stdout" and isinstance(event.get("text"), str):
            self.model.append_stdout(call_id, event["text"])
        elif kind == "stderr" and isinstance(event.get("text"), str):
            self.model.append_stderr(call_id, event["text"])
        elif kind == "result" and "result" in event:
            self.model.set_result(call_id, event["result"])
        elif kind in {"succeeded", "failed", "cancelled"}:
            self.model.finish_call(
                call_id,
                ToolCallStatus(kind),
                event.get("monotonic_ms", -1),
                event.get("error_digest", ""),
            )

    def drain(self, max_records: int = 1_000) -> int:
        count = 0
        while count < max_records and not self.adapter.buffer.empty:
            event = self.adapter.buffer.front.record
            self.adapter.buffer.consume_oldest(1)
            self._process(event)
            count += 1
        self._publish_counters()
        return count

    def finish(self) -> None:
        self.adapter.finish()
        while self.drain():
            pass

    def _publish_counters(self) -> None:
        sequencer = self.adapter.sequencer
        self.model.set_stream_counters(
            self.adapter.buffer.dropped,
            self.adapter.malformed,
            sequencer.gaps,
            sequencer.missing,
            sequencer.late_dropped,
        )


def _widget_config(
    config: WidgetConfig, suffix: str, type_name: str, style_role: str
) -> WidgetConfig:
    return WidgetConfig(
        f"{config.id}.{suffix}",
        type_name=type_name,
        style_role=style_role,
        tags=config.tags,
        focusable=False,
    )


def _display(value: object, present: bool, maximum: int) -> str:
    if not present:
        return "(empty)"
    selected = (
        value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    )
    if selected in {"", "{}", "null"}:
        return "(empty)"
    bounded, truncated = _first_bytes(selected, maximum)
    return bounded + ("…" if truncated else "")


class AgentToolInspector(DataWidget):
    def __init__(
        self,
        config: WidgetConfig,
        model: AgentToolInspectorModel | None = None,
        model_config: AgentToolInspectorConfig | None = None,
    ) -> None:
        selected_config = WidgetConfig(
            config.id,
            type_name="AgentToolInspector",
            style_role="agent-tool-inspector",
            tags=config.tags,
            focusable=True,
        )
        super().__init__(selected_config)
        self._owned_model = model is None
        self.model = model or AgentToolInspectorModel(model_config)
        columns = tuple(
            ColumnMeta(key, "string", "auto", header=header)
            for key, header in (
                ("call_id", "Call"),
                ("tool", "Tool"),
                ("command", "Command"),
                ("status", "Status"),
                ("duration", "Duration"),
                ("arguments", "Arguments"),
                ("stdout", "Stdout"),
                ("stderr", "Stderr"),
                ("result", "Result"),
                ("error", "Error"),
                ("trace", "Trace"),
            )
        )
        self._table_model = TableModel(
            f"{config.id}.table", "call_id", columns, self.model.config.capacity
        )
        self.table = Table(
            _widget_config(config, "calls", "Table", "agent-tool-inspector-table"),
            self._table_model,
        )
        self.table.set_selection_mode(TableSelectionMode.ROW)
        self.add_child(self.table)
        self._detail_buffer = TextBuffer(
            TextBufferConfig(
                max_lines=10_000, max_line_bytes=self.model.config.detail_bytes
            )
        )
        self.detail = TextView(
            _widget_config(config, "detail", "TextView", "agent-tool-inspector-detail"),
            self._detail_buffer,
        )
        self.detail.set_visibility(Visibility.HIDDEN)
        self.add_child(self.detail)
        self._detail_open = False
        self._observer = self.model.add_observer(self._rebuild_projection)
        self._scheduler: Scheduler | None = None
        self._duration_timer: int | None = None
        self._commands: CommandRegistry | None = None
        self._actions: ToolActionService | None = None
        self._handlers: list[int] = []
        self._rebuild_projection()

    @property
    def selected_call(self) -> ToolCallRecord | None:
        key = self.table.cursor_key
        return self.model.call(key) if isinstance(key, str) else None

    @property
    def detail_open(self) -> bool:
        return self._detail_open

    def set_detail_open(self, open_: bool) -> None:
        if type(open_) is not bool or open_ == self._detail_open:
            return
        self._detail_open = open_
        self.detail.set_visibility(Visibility.VISIBLE if open_ else Visibility.HIDDEN)
        self._rebuild_detail()
        self.mark_invalidated(InvalidationClass.MEASURE)

    def move_cursor(self, delta: int) -> bool:
        moved = self.table.move_cursor(0, delta)
        if moved:
            self._rebuild_detail()
        return moved

    def _rebuild_projection(self) -> None:
        now = self._scheduler.now_ms if self._scheduler is not None else 0
        rows = []
        for call in self.model.calls:
            rows.append(
                {
                    "call_id": call.call_id,
                    "tool": call.tool_name,
                    "command": call.command_address,
                    "status": call.status.value,
                    "duration": f"{self.model.duration_ms(call, now)} ms",
                    "arguments": _display(
                        call.arguments, True, self.model.config.preview_bytes
                    ),
                    "stdout": _display(
                        call.stdout, bool(call.stdout), self.model.config.preview_bytes
                    ),
                    "stderr": _display(
                        call.stderr, bool(call.stderr), self.model.config.preview_bytes
                    ),
                    "result": _display(
                        call.result,
                        call.result_present,
                        self.model.config.preview_bytes,
                    ),
                    "error": call.error_digest or "(empty)",
                    "trace": call.trace_id,
                }
            )
        counters = self.model.inspect()
        if any(
            counters[name]
            for name in (
                "stream_dropped",
                "stream_malformed",
                "sequence_gaps",
                "late_dropped",
            )
        ):
            rows.append(
                {
                    "call_id": "stream-loss",
                    "tool": "stream",
                    "command": "(empty)",
                    "status": "interrupted",
                    "duration": "(empty)",
                    "arguments": "(empty)",
                    "stdout": "(empty)",
                    "stderr": "(empty)",
                    "result": "(empty)",
                    "error": (
                        f"dropped={counters['stream_dropped']} "
                        f"malformed={counters['stream_malformed']} "
                        f"gaps={counters['sequence_gaps']} "
                        f"late={counters['late_dropped']}"
                    ),
                    "trace": "(empty)",
                }
            )
        self._table_model.apply_merge(rows, MergePolicy.REPLACE)
        if not rows:
            self.set_presentation_state(PresentationState.EMPTY, "No tool calls")
        elif self.presentation_state is PresentationState.EMPTY:
            self.set_presentation_state(PresentationState.NORMAL)
        self._rebuild_detail()

    def _rebuild_detail(self) -> None:
        if not self._detail_open:
            return
        call = self.selected_call
        if call is None:
            self.detail.set_text("No tool call selected")
            return
        now = self._scheduler.now_ms if self._scheduler is not None else call.started_ms
        self.detail.set_text(
            f"Tool: {call.tool_name}\nCall: {call.call_id}\nCommand: {call.command_address}\n"
            f"Status: {call.status.value}\nDuration: {self.model.duration_ms(call, now)} ms\n"
            f"Trace: {call.trace_id}\n\nArguments:\n{_display(call.arguments, True, self.model.config.detail_bytes)}\n\n"
            f"Stdout:\n{call.stdout or '(empty)'}\n\nStderr:\n{call.stderr or '(empty)'}\n\n"
            f"Result:\n{_display(call.result, call.result_present, self.model.config.detail_bytes)}\n\n"
            f"Error:\n{call.error_digest or '(empty)'}"
        )

    def on_measure(self, context: LayoutContext, available: Size) -> Size:
        return available

    def on_arrange(self, context: LayoutContext, content: Rect) -> None:
        detail_height = (
            max(1, content.size.height // 3)
            if self._detail_open and content.size.height > 3
            else 0
        )
        table_height = content.size.height - detail_height
        self.table.arrange(Rect(content.origin, Size(content.size.width, table_height)))
        if self._detail_open:
            self.detail.arrange(
                Rect(
                    Point(content.origin.x, content.origin.y + table_height),
                    Size(content.size.width, detail_height),
                )
            )

    def paint_content(self, painter: Painter) -> None:
        return None

    def paint_children(self, painter: Painter) -> None:
        if self.presentation_state is PresentationState.NORMAL:
            super().paint_children(painter)

    def _act(self, retry: bool, context: CommandContext) -> CommandResult:
        call = self.selected_call
        if call is None or self._actions is None:
            return CommandResult.failed(
                "agent-tool-inspector: selection or action service unavailable"
            )
        allowed = (
            self._actions.can_retry(call, context)
            if retry
            else self._actions.can_cancel(call, context)
        )
        if not allowed:
            return CommandResult.failed(
                "agent-tool-inspector: capability or approval unavailable"
            )
        return (
            self._actions.retry(call, context)
            if retry
            else self._actions.cancel(call, context)
        )

    def _register_commands(self) -> None:
        commands = self._commands
        if commands is None:
            return
        definitions = (
            ("tool.cancel", "Cancel selected tool call"),
            ("tool.retry", "Retry selected tool call"),
            ("tool.cursor.up", "Select previous tool call"),
            ("tool.cursor.down", "Select next tool call"),
            ("tool.detail.toggle", "Toggle tool-call detail"),
        )
        for identifier, title in definitions:
            if not commands.is_registered(identifier):
                commands.register_command(identifier, title)
        owner = weakref.ref(self)

        def add(
            identifier: str,
            handler: Callable[[AgentToolInspector, CommandContext], CommandResult],
            enabled: Callable[[AgentToolInspector, CommandContext], bool] | None = None,
        ) -> None:
            def run(context: CommandContext) -> CommandResult:
                selected = owner()
                return (
                    CommandResult.failed("tool inspector destroyed")
                    if selected is None
                    else handler(selected, context)
                )

            def can_run(context: CommandContext) -> bool:
                selected = owner()
                return selected is not None and (
                    enabled is None or enabled(selected, context)
                )

            self._handlers.append(
                commands.add_handler(
                    identifier, HandlerTier.WIDGET_LOCAL, self.identifier, can_run, run
                )
            )

        add(
            "tool.cancel",
            lambda selected, ctx: selected._act(False, ctx),
            lambda selected, ctx: (
                selected.selected_call is not None
                and selected.selected_call.status is ToolCallStatus.RUNNING
                and selected._actions is not None
                and selected._actions.can_cancel(selected.selected_call, ctx)
            ),
        )
        add(
            "tool.retry",
            lambda selected, ctx: selected._act(True, ctx),
            lambda selected, ctx: (
                selected.selected_call is not None
                and selected.selected_call.status is not ToolCallStatus.RUNNING
                and selected._actions is not None
                and selected._actions.can_retry(selected.selected_call, ctx)
            ),
        )
        add(
            "tool.cursor.up",
            lambda selected, _ctx: (
                CommandResult.completed()
                if selected.move_cursor(-1)
                else CommandResult.failed("no previous tool call")
            ),
        )
        add(
            "tool.cursor.down",
            lambda selected, _ctx: (
                CommandResult.completed()
                if selected.move_cursor(1)
                else CommandResult.failed("no next tool call")
            ),
        )
        add("tool.detail.toggle", lambda selected, _ctx: selected._toggle_detail())

    def _toggle_detail(self) -> CommandResult:
        self.set_detail_open(not self._detail_open)
        return CommandResult.completed({"open": self._detail_open})

    def on_mount(self) -> None:
        if self.tree is None:
            return
        self._scheduler = self.tree.scheduler
        self._commands = self.tree.command_registry
        self._actions = self.tree.tool_action_service
        self._register_commands()
        if self._scheduler is not None:
            owner = weakref.ref(self)

            def tick() -> None:
                selected = owner()
                if selected is not None and any(
                    call.status is ToolCallStatus.RUNNING
                    for call in selected.model.calls
                ):
                    selected._rebuild_projection()

            self._duration_timer = self._scheduler.call_every(250, tick)
        self._rebuild_projection()

    def on_unmount(self) -> None:
        scheduler, self._scheduler = self._scheduler, None
        duration_timer, self._duration_timer = self._duration_timer, None
        commands, self._commands = self._commands, None
        handlers = tuple(self._handlers)
        self._handlers.clear()
        self._actions = None
        errors: list[BaseException] = []
        if scheduler is not None and duration_timer is not None:
            try:
                scheduler.cancel(duration_timer)
            except BaseException as error:
                errors.append(error)
        if commands is not None:
            for handler in handlers:
                try:
                    commands.remove_handler(handler)
                except BaseException as error:
                    errors.append(error)
        try:
            super().on_unmount()
        except BaseException as error:
            errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("agent tool inspector unmount failed", errors)

    def on_dispose(self) -> None:
        observer, self._observer = self._observer, 0
        try:
            if observer:
                self.model.remove_observer(observer)
        finally:
            super().on_dispose()

    def inspect(self) -> dict[str, Any]:
        result = super().inspect()
        result.update(
            {
                "model": self.model.inspect(),
                "detail_open": self._detail_open,
                "selected_call": self.selected_call.call_id
                if self.selected_call
                else None,
                "actions_available": self._actions is not None,
                "accessibility": {
                    "role": "table",
                    "label": "Tool calls",
                    "row_count": len(self.model.calls),
                },
            }
        )
        return result


__all__ = [
    "AgentToolInspector",
    "AgentToolInspectorConfig",
    "AgentToolInspectorModel",
    "AgentToolInspectorStream",
    "ToolActionService",
    "ToolCallRecord",
    "ToolCallStatus",
]
