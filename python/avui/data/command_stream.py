"""Long-lived bounded command streams (AVUI-DAT-013/016/017/025/027)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor
from dataclasses import dataclass, replace
from enum import Enum
import os
import threading
import time
from typing import cast

from avui.errors import (
    ArgumentError,
    LifecycleError,
    ProviderError as StructuredProviderError,
)
from avui.runtime import BlockingWorkRejectedError, Lane, Message, PostResult
from avui.secrets import SecretError, SecretProvider, SecretResolutionLimits

from .buffers import (
    DEFAULT_RECORD_CAPACITY,
    MAX_RECORD_CAPACITY,
    BufferedRecord,
    EvictionPolicy,
    IngestResult,
    RecordBuffer,
)
from .command import (
    CommandErrorKind,
    CommandResolutionError,
    CommandSpec,
    ResolvedCommand,
    resolve_command,
)
from .execution import (
    MAX_EXEC_MS,
    ExecOutcome,
    ExecResult,
    ExecSpec,
    OutputChunkSink,
    OutputIdleSink,
    ProcessCancellation,
    SandboxHookError,
    SandboxHookRegistry,
    StderrLogSink,
    run_process,
    run_process_async,
)
from .models import JsonObject
from .parsers import ParserPipeline, sanitize_for_parsing
from .provider import (
    CoalesceMode,
    PollResult,
    Provider,
    ProviderConfig,
    ProviderError,
    ProviderMode,
    ProviderState,
)
from .redaction import ExplicitValueStreamRedactor, RedactionPolicy, Redactor
from .sample import SampleError, _copy_exact_json


STREAM_BATCH_RECORDS = 512
STREAM_BATCH_DELAY_MS = 50


def _stream_argument(
    message: str,
    parameter: str,
    source: str,
    *,
    address: str | None = None,
    context: Mapping[str, object] | None = None,
) -> ArgumentError:
    return ArgumentError(
        message,
        parameter=parameter,
        source=source,
        address=address,
        context=context,
    )


def _utf8_text(
    value: object,
    parameter: str,
    source: str,
    *,
    allow_empty: bool = True,
    allow_nul: bool = False,
    maximum_bytes: int | None = None,
    address: str | None = None,
) -> str:
    if not isinstance(value, str) or (not allow_empty and not value):
        qualifier = "text" if allow_empty else "non-empty text"
        raise _stream_argument(
            f"command stream {parameter} must be {qualifier}",
            parameter,
            source,
            address=address,
        )
    if not allow_nul and "\x00" in value:
        raise _stream_argument(
            f"command stream {parameter} must not contain NUL",
            parameter,
            source,
            address=address,
        )
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError as error:
        raise _stream_argument(
            f"command stream {parameter} must contain valid Unicode text",
            parameter,
            source,
            address=address,
        ) from error
    if maximum_bytes is not None and len(encoded) > maximum_bytes:
        raise _stream_argument(
            f"command stream {parameter} exceeds its byte bound",
            parameter,
            source,
            address=address,
            context={"maximum_bytes": maximum_bytes},
        )
    return value


def _copy_stream_record(
    value: object,
    parameter: str,
    source: str,
) -> JsonObject:
    try:
        selected = _copy_exact_json(value, f"$.{parameter}")
    except SampleError as error:
        raise _stream_argument(str(error), parameter, source) from error
    if not isinstance(selected, dict):
        raise _stream_argument(
            "stream records must be exact JSON objects",
            parameter,
            source,
        )
    return cast(JsonObject, selected)


def _steady_ms() -> int:
    return time.monotonic_ns() // 1_000_000


class StreamBatchReason(str, Enum):
    SIZE = "size"
    TIME = "time"
    FINAL = "final"


@dataclass(frozen=True, slots=True)
class StreamBatch:
    records: tuple[JsonObject, ...]
    malformed: int = 0
    skipped: int = 0
    short_rows: int = 0
    reason: StreamBatchReason = StreamBatchReason.FINAL

    def __post_init__(self) -> None:
        source = "avui.data.StreamBatch"
        if not isinstance(self.records, tuple) or not all(
            type(record) is dict for record in self.records
        ):
            raise _stream_argument(
                "stream batch records must be a tuple of objects",
                "records",
                source,
            )
        if len(self.records) > STREAM_BATCH_RECORDS:
            raise _stream_argument(
                "stream batch exceeds the 512-record bound",
                "records",
                source,
                context={"maximum_items": STREAM_BATCH_RECORDS},
            )
        object.__setattr__(
            self,
            "records",
            tuple(
                _copy_stream_record(record, f"records[{index}]", source)
                for index, record in enumerate(self.records)
            ),
        )
        for name in ("malformed", "skipped", "short_rows"):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise _stream_argument(
                    f"stream batch {name} must be non-negative",
                    name,
                    source,
                    context={"minimum": 0},
                )
        if not isinstance(self.reason, StreamBatchReason):
            raise _stream_argument(
                "stream batch reason must be typed",
                "reason",
                source,
            )


StreamBatchSink = Callable[[StreamBatch], None]
StreamNow = Callable[[], int]
StreamExecFn = Callable[
    [
        ExecSpec,
        ProcessCancellation,
        OutputChunkSink | None,
        StderrLogSink | None,
        OutputIdleSink | None,
    ],
    ExecResult,
]


@dataclass(frozen=True, slots=True)
class StreamBatchCounters:
    records: int = 0
    batches: int = 0
    size_flushes: int = 0
    time_flushes: int = 0
    final_flushes: int = 0

    def __post_init__(self) -> None:
        source = "avui.data.StreamBatchCounters"
        for name in (
            "records",
            "batches",
            "size_flushes",
            "time_flushes",
            "final_flushes",
        ):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise _stream_argument(
                    f"stream batch counter {name} must be non-negative",
                    name,
                    source,
                    context={"minimum": 0},
                )


class StreamBatcher:
    """Worker-side batches of at most 512 records or at most 50 ms."""

    __slots__ = (
        "_finished",
        "_malformed",
        "_records",
        "_short_rows",
        "_sink",
        "_skipped",
        "_started_ms",
        "_stats",
    )

    def __init__(self, sink: StreamBatchSink) -> None:
        if not callable(sink):
            raise _stream_argument(
                "stream batcher sink must be callable",
                "sink",
                "avui.data.StreamBatcher",
            )
        self._sink = sink
        self._records: list[JsonObject] = []
        self._malformed = 0
        self._skipped = 0
        self._short_rows = 0
        self._started_ms: int | None = None
        self._finished = False
        self._stats = StreamBatchCounters()

    @property
    def counters(self) -> StreamBatchCounters:
        return self._stats

    @property
    def pending(self) -> int:
        return len(self._records)

    def feed(
        self,
        records: Sequence[JsonObject],
        now_ms: int,
        *,
        malformed: int = 0,
        skipped: int = 0,
        short_rows: int = 0,
    ) -> None:
        self._require_active()
        selected_now = self._time(now_ms)
        if isinstance(records, (str, bytes)) or not isinstance(records, Sequence):
            raise _stream_argument(
                "stream batcher records must be a sequence",
                "records",
                "avui.data.StreamBatcher.feed",
            )
        selected_records = tuple(
            _copy_stream_record(
                record,
                f"records[{index}]",
                "avui.data.StreamBatcher.feed",
            )
            for index, record in enumerate(records)
        )
        for name, value in (
            ("malformed", malformed),
            ("skipped", skipped),
            ("short_rows", short_rows),
        ):
            if type(value) is not int or value < 0:
                raise _stream_argument(
                    f"stream batcher {name} must be non-negative",
                    name,
                    "avui.data.StreamBatcher.feed",
                    context={"minimum": 0},
                )
        self.tick(selected_now)
        if selected_records or malformed or skipped or short_rows:
            self._ensure_started(selected_now)
        self._malformed += malformed
        self._skipped += skipped
        self._short_rows += short_rows
        for record in selected_records:
            self._ensure_started(selected_now)
            self._records.append(record)
            self._stats = replace(self._stats, records=self._stats.records + 1)
            if len(self._records) == STREAM_BATCH_RECORDS:
                self._flush(StreamBatchReason.SIZE)
                self._started_ms = None

    def tick(self, now_ms: int) -> None:
        self._require_active()
        selected_now = self._time(now_ms)
        if (
            self._started_ms is not None
            and selected_now - self._started_ms >= STREAM_BATCH_DELAY_MS
        ):
            self._flush(StreamBatchReason.TIME)
            self._started_ms = None

    def finish(self, now_ms: int) -> StreamBatchCounters:
        self._require_active()
        selected_now = self._time(now_ms)
        self.tick(selected_now)
        if self._has_pending():
            self._flush(StreamBatchReason.FINAL)
        self._started_ms = None
        self._finished = True
        return self._stats

    def _has_pending(self) -> bool:
        return bool(
            self._records or self._malformed or self._skipped or self._short_rows
        )

    def _ensure_started(self, now_ms: int) -> None:
        if self._started_ms is None:
            self._started_ms = now_ms

    def _flush(self, reason: StreamBatchReason) -> None:
        if not self._has_pending():
            return
        batch = StreamBatch(
            tuple(self._records),
            self._malformed,
            self._skipped,
            self._short_rows,
            reason,
        )
        self._records.clear()
        self._malformed = 0
        self._skipped = 0
        self._short_rows = 0
        updates = {"batches": self._stats.batches + 1}
        if reason is StreamBatchReason.SIZE:
            updates["size_flushes"] = self._stats.size_flushes + 1
        elif reason is StreamBatchReason.TIME:
            updates["time_flushes"] = self._stats.time_flushes + 1
        else:
            updates["final_flushes"] = self._stats.final_flushes + 1
        self._stats = replace(self._stats, **updates)
        try:
            self._sink(batch)
        except Exception as error:
            raise StructuredProviderError(
                "command stream batch sink failed",
                code="io.command_stream_sink_failed",
                context={"records": len(batch.records), "reason": reason.value},
                source="avui.data.StreamBatcher._flush",
                remediation="Repair the batch sink before continuing the stream.",
            ) from error

    @staticmethod
    def _time(value: int) -> int:
        if type(value) is not int or value < 0:
            raise _stream_argument(
                "stream batch time must be non-negative monotonic ms",
                "now_ms",
                "avui.data.StreamBatcher",
                context={"minimum": 0},
            )
        return value

    def _require_active(self) -> None:
        if self._finished:
            raise LifecycleError(
                "cannot operate on a finished stream batcher",
                code="runtime.stream_batcher_closed",
                context={"operation": "ingest"},
                remediation="Create a new stream batcher for additional records.",
            )


@dataclass(frozen=True, slots=True)
class CommandStreamRunResult:
    poll: PollResult | None = None
    cancelled: bool = False
    outcome: ExecOutcome | None = None
    batching: StreamBatchCounters = StreamBatchCounters()

    def __post_init__(self) -> None:
        source = "avui.data.CommandStreamRunResult"
        if self.poll is not None and not isinstance(self.poll, PollResult):
            raise _stream_argument(
                "command stream result poll must be typed or None",
                "poll",
                source,
            )
        if type(self.cancelled) is not bool:
            raise _stream_argument(
                "command stream cancellation flag must be boolean",
                "cancelled",
                source,
            )
        if self.outcome is not None and not isinstance(self.outcome, ExecOutcome):
            raise _stream_argument(
                "command stream outcome must be typed or None",
                "outcome",
                source,
            )
        if not isinstance(self.batching, StreamBatchCounters):
            raise _stream_argument(
                "command stream batching counters must be typed",
                "batching",
                source,
            )

    @property
    def clean(self) -> bool:
        return self.poll is None and not self.cancelled


def _resolution_failure(error: CommandResolutionError) -> PollResult:
    metadata: dict[str, object] = {}
    if error.kind is CommandErrorKind.SECRET:
        metadata["secret_error"] = (
            SecretError.INTERNAL
            if error.secret_error is SecretError.NONE
            else error.secret_error
        ).value
    elif error.kind is CommandErrorKind.PARAMETER:
        metadata["param_error"] = True
    else:
        metadata["template_error"] = True
    return PollResult(ok=False, error=str(error), metadata=metadata)


def _stream_process(
    spec: ExecSpec,
    cancellation: ProcessCancellation,
    stdout: OutputChunkSink | None,
    stderr: StderrLogSink | None,
    idle: OutputIdleSink | None,
) -> ExecResult:
    return run_process(
        spec,
        cancellation,
        stdout,
        stderr,
        on_output_idle=idle,
        retain_stdout=False,
    )


def _execution_failure(
    result: ExecResult,
    execution: ExecSpec,
    spec: CommandSpec,
    redactor: Redactor,
    *,
    parse_error: str = "",
    malformed: int = 0,
) -> PollResult:
    metadata: dict[str, object] = {"outcome": result.outcome.value}
    if result.term_signal is not None:
        metadata["signal"] = result.term_signal
    if result.outcome is ExecOutcome.TRUNCATED:
        metadata["truncated"] = True
    if execution.shell:
        metadata["shell"] = True
        if execution.shell_quoted:
            metadata["shell_quoted"] = True
    if spec.sandbox_hook:
        metadata["sandbox_hook"] = spec.sandbox_hook
    if result.stderr_head:
        try:
            stderr = sanitize_for_parsing(
                result.stderr_head,
                encoding=spec.encoding,
                errors=spec.errors,
                tab_width=spec.tab_width,
            )
        except UnicodeDecodeError:
            stderr = sanitize_for_parsing(
                result.stderr_head,
                encoding=spec.encoding,
                errors="replace",
                tab_width=spec.tab_width,
            )
        metadata["stderr_head"] = redactor.redact_text(stderr)
    error = parse_error or result.error or f"exit {result.exit_code}"
    error = sanitize_for_parsing(error, tab_width=spec.tab_width)
    return PollResult(
        ok=False,
        error=redactor.redact_text(error),
        exit_code=(result.exit_code if result.outcome is ExecOutcome.EXITED else None),
        duration_ms=result.duration_ms,
        malformed=malformed,
        metadata=metadata,
    )


class _StreamConsumer:
    """Shared incremental parser/batcher for sync and asyncio process drivers."""

    def __init__(
        self,
        spec: CommandSpec,
        execution: ExecSpec,
        redaction: RedactionPolicy,
        batch_sink: StreamBatchSink,
        cancellation: ProcessCancellation,
        stderr_log: StderrLogSink | None,
        now_ms: StreamNow,
    ) -> None:
        self.spec = spec
        self.execution = execution
        self.redactor = Redactor(redaction)
        self.token = cancellation
        self.batch_sink = batch_sink
        self.stderr_log = stderr_log
        self.now_ms = now_ms
        self.stdout_redactor = ExplicitValueStreamRedactor(
            redaction, encoding=spec.encoding
        )
        self.stderr_redactor = (
            ExplicitValueStreamRedactor(redaction, encoding=spec.encoding)
            if stderr_log is not None
            else None
        )
        self.sink_failed = False
        self.batcher = StreamBatcher(self._emit)
        self.pipeline = ParserPipeline(
            spec.parser,
            encoding=spec.encoding,
            errors=spec.errors,
            tab_width=spec.tab_width,
            max_bytes=spec.max_parse_bytes,
        )
        self.counted_malformed = 0
        self.counted_skipped = 0
        self.counted_short_rows = 0
        self.streamed_bytes = 0
        self.forced_truncation = False
        self.parse_failed = False

    def _emit(self, batch: StreamBatch) -> None:
        if self.sink_failed:
            return
        try:
            self.batch_sink(batch)
        except BaseException:
            self.sink_failed = True
            self.token.request()

    def _selected_now(self) -> int:
        value = self.now_ms()
        if type(value) is not int or value < 0:
            raise _stream_argument(
                "command stream clock returned invalid monotonic ms",
                "now_ms.return",
                "avui.data.run_command_stream",
                context={"minimum": 0},
            )
        return value

    def _collect(self, records: Sequence[JsonObject] = ()) -> None:
        selected: list[JsonObject] = []
        for record in records:
            value = self.redactor.redact_explicit(record)
            if not isinstance(value, dict):
                raise AssertionError("record redaction changed object shape")
            selected.append(value)
        malformed = self.pipeline.parser.malformed - self.counted_malformed
        skipped = self.pipeline.parser.skipped - self.counted_skipped
        short_rows = self.pipeline.parser.short_rows - self.counted_short_rows
        self.counted_malformed = self.pipeline.parser.malformed
        self.counted_skipped = self.pipeline.parser.skipped
        self.counted_short_rows = self.pipeline.parser.short_rows
        self.batcher.feed(
            selected,
            self._selected_now(),
            malformed=malformed,
            skipped=skipped,
            short_rows=short_rows,
        )

    def stdout_chunk(self, chunk: bytes) -> None:
        if self.token.requested or self.parse_failed or self.forced_truncation:
            return
        room = max(0, self.execution.max_output - self.streamed_bytes)
        selected = chunk[:room]
        self.streamed_bytes += len(selected)
        if selected:
            self.pipeline.feed_bytes(self.stdout_redactor.push(selected))
            self._collect(self.pipeline.take_records())
        if len(chunk) > room:
            self.forced_truncation = True
            self.token.request()
        if self.pipeline.parser.run_error:
            self.parse_failed = True
            self.token.request()

    def output_idle(self) -> None:
        if not self.token.requested:
            self.batcher.tick(self._selected_now())

    def stderr_chunk(self, chunk: bytes) -> None:
        stderr_log = self.stderr_log
        stderr_redactor = self.stderr_redactor
        assert stderr_log is not None and stderr_redactor is not None
        selected = stderr_redactor.push(chunk)
        if selected:
            stderr_log(selected)

    def finish(self, raw_result: ExecResult) -> CommandStreamRunResult:
        stderr_log = self.stderr_log
        stderr_redactor = self.stderr_redactor
        if stderr_log is not None and stderr_redactor is not None:
            try:
                tail = stderr_redactor.finish()
                if tail:
                    stderr_log(tail)
            except BaseException:
                raw_result = ExecResult(
                    ExecOutcome.SPAWN_FAILED,
                    duration_ms=raw_result.duration_ms,
                    error="stderr log sink failed: internal",
                )
        if self.forced_truncation:
            raw_result = ExecResult(
                ExecOutcome.TRUNCATED,
                duration_ms=raw_result.duration_ms,
                error=(
                    f"output exceeded max_output ({self.execution.max_output} bytes)"
                ),
            )

        final_outcome = None
        try:
            if not self.pipeline.parser.run_error:
                self.pipeline.feed_bytes(self.stdout_redactor.finish())
                self._collect(self.pipeline.take_records())
            final_outcome = self.pipeline.finish()
            tail_records: list[JsonObject] = []
            for record in final_outcome.records:
                value = self.redactor.redact_explicit(record)
                if not isinstance(value, dict):
                    raise AssertionError("record redaction changed object shape")
                tail_records.append(value)
            self.batcher.feed(
                tail_records,
                self._selected_now(),
                malformed=final_outcome.malformed - self.counted_malformed,
                skipped=final_outcome.skipped - self.counted_skipped,
                short_rows=final_outcome.short_rows - self.counted_short_rows,
            )
            batching = self.batcher.finish(self._selected_now())
        except BaseException:
            self.sink_failed = True
            batching = self.batcher.counters

        if self.sink_failed:
            failure = PollResult.failure("command stream batch sink failed: internal")
            return CommandStreamRunResult(
                failure,
                outcome=ExecOutcome.SPAWN_FAILED,
                batching=batching,
            )
        parse_error = ""
        malformed_total = 0
        if final_outcome is not None:
            malformed_total = final_outcome.malformed
            if final_outcome.run_error:
                parse_error = final_outcome.error
        if self.parse_failed and not parse_error:
            parse_error = self.pipeline.parser.error or "command stream parser failed"
        if parse_error:
            failure = _execution_failure(
                raw_result,
                self.execution,
                self.spec,
                self.redactor,
                parse_error=parse_error,
                malformed=malformed_total,
            )
            return CommandStreamRunResult(
                failure,
                outcome=raw_result.outcome,
                batching=batching,
            )
        if self.token.requested and raw_result.outcome is not ExecOutcome.TRUNCATED:
            return CommandStreamRunResult(
                cancelled=True,
                outcome=ExecOutcome.CANCELLED,
                batching=batching,
            )
        if raw_result.ok(self.execution) and not raw_result.error:
            return CommandStreamRunResult(
                outcome=raw_result.outcome,
                batching=batching,
            )
        failure = _execution_failure(
            raw_result,
            self.execution,
            self.spec,
            self.redactor,
        )
        return CommandStreamRunResult(
            failure,
            outcome=raw_result.outcome,
            batching=batching,
        )


def _resolve_stream_command(
    spec: CommandSpec,
    params: Mapping[str, str] | None,
    timeout_ms: int,
    token: ProcessCancellation,
    secret_provider: SecretProvider | None,
    secret_limits: SecretResolutionLimits,
    sandbox_hooks: SandboxHookRegistry | None,
) -> ResolvedCommand | CommandStreamRunResult:
    try:
        resolved = resolve_command(
            spec,
            params,
            timeout_ms=timeout_ms,
            secret_provider=secret_provider,
            secret_limits=secret_limits,
        )
    except CommandResolutionError as error:
        return CommandStreamRunResult(poll=_resolution_failure(error))
    if token.requested:
        return CommandStreamRunResult(
            cancelled=True,
            outcome=ExecOutcome.CANCELLED,
        )
    execution = resolved.execution
    if spec.sandbox_hook:
        if sandbox_hooks is None:
            return CommandStreamRunResult(
                poll=PollResult(
                    ok=False,
                    error=f"spawn-failed (sandbox hook {spec.sandbox_hook!r}): "
                    "hook registry unavailable",
                    metadata={"sandbox_hook": spec.sandbox_hook},
                ),
                outcome=ExecOutcome.SPAWN_FAILED,
            )
        try:
            execution = sandbox_hooks.apply(spec.sandbox_hook, execution)
        except SandboxHookError:
            return CommandStreamRunResult(
                poll=PollResult(
                    ok=False,
                    error=f"spawn-failed (sandbox hook {spec.sandbox_hook!r}): "
                    "internal",
                    metadata={"sandbox_hook": spec.sandbox_hook},
                ),
                outcome=ExecOutcome.SPAWN_FAILED,
            )
    return ResolvedCommand(execution, resolved.redaction)


def _validate_run_arguments(
    spec: CommandSpec,
    batch_sink: StreamBatchSink,
    params: Mapping[str, str] | None,
    timeout_ms: int,
    cancellation: ProcessCancellation | None,
    secret_provider: SecretProvider | None,
    secret_limits: SecretResolutionLimits,
    sandbox_hooks: SandboxHookRegistry | None,
    stderr_log: StderrLogSink | None,
    execute: StreamExecFn | None,
    now_ms: StreamNow,
    source: str,
) -> tuple[dict[str, str] | None, ProcessCancellation]:
    if not isinstance(spec, CommandSpec):
        raise _stream_argument(
            "command stream requires a CommandSpec",
            "spec",
            source,
        )
    if not callable(batch_sink):
        raise _stream_argument(
            "command stream batch sink must be callable",
            "batch_sink",
            source,
        )
    selected_params: dict[str, str] | None = None
    if params is not None:
        if not isinstance(params, Mapping):
            raise _stream_argument(
                "command stream params must be a string mapping or None",
                "params",
                source,
            )
        selected_params = {}
        for name, value in params.items():
            selected_name = _utf8_text(
                name,
                "params.name",
                source,
                allow_empty=False,
                maximum_bytes=1024,
            )
            selected_value = _utf8_text(
                value,
                f"params[{selected_name}]",
                source,
                maximum_bytes=1 << 20,
            )
            selected_params[selected_name] = selected_value
    if type(timeout_ms) is not int or not 0 <= timeout_ms <= MAX_EXEC_MS:
        raise _stream_argument(
            "command stream timeout_ms is outside its bounded range",
            "timeout_ms",
            source,
            context={"minimum": 0, "maximum": MAX_EXEC_MS},
        )
    if cancellation is not None and not isinstance(cancellation, ProcessCancellation):
        raise _stream_argument(
            "command stream cancellation token has the wrong type",
            "cancellation",
            source,
        )
    if secret_provider is not None and not isinstance(secret_provider, SecretProvider):
        raise _stream_argument(
            "command stream secret provider has the wrong type",
            "secret_provider",
            source,
        )
    if not isinstance(secret_limits, SecretResolutionLimits):
        raise _stream_argument(
            "command stream secret limits have the wrong type",
            "secret_limits",
            source,
        )
    if sandbox_hooks is not None and not isinstance(sandbox_hooks, SandboxHookRegistry):
        raise _stream_argument(
            "command stream sandbox registry has the wrong type",
            "sandbox_hooks",
            source,
        )
    if stderr_log is not None and not callable(stderr_log):
        raise _stream_argument(
            "command stream stderr log sink must be callable",
            "stderr_log",
            source,
        )
    if execute is not None and not callable(execute):
        raise _stream_argument(
            "command stream execution seam must be callable",
            "execute",
            source,
        )
    if not callable(now_ms):
        raise _stream_argument(
            "command stream clock must be callable",
            "now_ms",
            source,
        )
    return selected_params, (
        ProcessCancellation() if cancellation is None else cancellation
    )


def run_command_stream(
    spec: CommandSpec,
    batch_sink: StreamBatchSink,
    params: Mapping[str, str] | None = None,
    *,
    timeout_ms: int = 30_000,
    cancellation: ProcessCancellation | None = None,
    secret_provider: SecretProvider | None = None,
    secret_limits: SecretResolutionLimits = SecretResolutionLimits(),
    sandbox_hooks: SandboxHookRegistry | None = None,
    stderr_log: StderrLogSink | None = None,
    execute: StreamExecFn | None = None,
    now_ms: StreamNow = _steady_ms,
) -> CommandStreamRunResult:
    """Resolve and incrementally parse one process stream on a worker."""

    selected_params, token = _validate_run_arguments(
        spec,
        batch_sink,
        params,
        timeout_ms,
        cancellation,
        secret_provider,
        secret_limits,
        sandbox_hooks,
        stderr_log,
        execute,
        now_ms,
        "avui.data.run_command_stream",
    )
    if token.requested:
        return CommandStreamRunResult(cancelled=True, outcome=ExecOutcome.CANCELLED)
    resolved = _resolve_stream_command(
        spec,
        selected_params,
        timeout_ms,
        token,
        secret_provider,
        secret_limits,
        sandbox_hooks,
    )
    if isinstance(resolved, CommandStreamRunResult):
        return resolved
    execution = resolved.execution
    try:
        consumer = _StreamConsumer(
            spec,
            execution,
            resolved.redaction,
            batch_sink,
            token,
            stderr_log,
            now_ms,
        )
    except ValueError:
        return CommandStreamRunResult(
            poll=PollResult.failure(
                "resolved values are not encodable under parser policy"
            )
        )

    selected_execute = execute or _stream_process
    try:
        raw_result = selected_execute(
            execution,
            token,
            consumer.stdout_chunk,
            consumer.stderr_chunk if stderr_log is not None else None,
            consumer.output_idle,
        )
    except BaseException:
        raw_result = ExecResult(
            ExecOutcome.SPAWN_FAILED,
            error="process execution callback failed: internal",
        )
    if not isinstance(raw_result, ExecResult):
        raw_result = ExecResult(
            ExecOutcome.SPAWN_FAILED,
            error="process execution callback returned an invalid result",
        )
    return consumer.finish(raw_result)


async def _run_command_stream_async(
    spec: CommandSpec,
    batch_sink: StreamBatchSink,
    params: Mapping[str, str] | None = None,
    *,
    timeout_ms: int = 30_000,
    cancellation: ProcessCancellation | None = None,
    secret_provider: SecretProvider | None = None,
    secret_limits: SecretResolutionLimits = SecretResolutionLimits(),
    sandbox_hooks: SandboxHookRegistry | None = None,
    stderr_log: StderrLogSink | None = None,
    now_ms: StreamNow = _steady_ms,
) -> CommandStreamRunResult:
    """Resolve, incrementally parse, and supervise one POSIX asyncio stream."""

    selected_params, token = _validate_run_arguments(
        spec,
        batch_sink,
        params,
        timeout_ms,
        cancellation,
        secret_provider,
        secret_limits,
        sandbox_hooks,
        stderr_log,
        None,
        now_ms,
        "avui.data.command_stream._run_command_stream_async",
    )
    if token.requested:
        return CommandStreamRunResult(
            cancelled=True,
            outcome=ExecOutcome.CANCELLED,
        )
    resolved = _resolve_stream_command(
        spec,
        selected_params,
        timeout_ms,
        token,
        secret_provider,
        secret_limits,
        sandbox_hooks,
    )
    if isinstance(resolved, CommandStreamRunResult):
        return resolved
    try:
        consumer = _StreamConsumer(
            spec,
            resolved.execution,
            resolved.redaction,
            batch_sink,
            token,
            stderr_log,
            now_ms,
        )
    except ValueError:
        return CommandStreamRunResult(
            poll=PollResult.failure(
                "resolved values are not encodable under parser policy"
            )
        )
    try:
        raw_result = await run_process_async(
            resolved.execution,
            token,
            consumer.stdout_chunk,
            consumer.stderr_chunk if stderr_log is not None else None,
            on_output_idle=consumer.output_idle,
            retain_stdout=False,
        )
    except asyncio.CancelledError:
        token.request()
        raise
    except BaseException:
        raw_result = ExecResult(
            ExecOutcome.SPAWN_FAILED,
            error="process execution callback failed: internal",
        )
    return consumer.finish(raw_result)


@dataclass(frozen=True, slots=True)
class CommandStreamTask:
    future: Future[CommandStreamRunResult]
    cancellation: ProcessCancellation

    def __post_init__(self) -> None:
        source = "avui.data.CommandStreamTask"
        if not isinstance(self.future, Future):
            raise _stream_argument(
                "command stream task future must be typed",
                "future",
                source,
            )
        if not isinstance(self.cancellation, ProcessCancellation):
            raise _stream_argument(
                "command stream task cancellation must be typed",
                "cancellation",
                source,
            )

    def cancel(self) -> None:
        self.cancellation.request()


@dataclass(frozen=True, slots=True)
class _AsyncCommandStreamTask:
    future: asyncio.Task[CommandStreamRunResult]
    cancellation: ProcessCancellation

    def cancel(self) -> None:
        self.cancellation.request()
        self.future.cancel()


class CommandStreamExecutor:
    """Bounded pool owning stream resolution, lookup, execution, and parsing."""

    __slots__ = (
        "_active",
        "_capacity",
        "_lock",
        "_pool",
        "_shutdown",
        "max_pending",
        "max_workers",
    )

    def __init__(
        self,
        max_workers: int | None = None,
        max_pending: int | None = None,
    ) -> None:
        source = "avui.data.CommandStreamExecutor"
        if max_workers is not None and (
            type(max_workers) is not int or max_workers <= 0
        ):
            raise _stream_argument(
                "command stream executor max_workers must be positive",
                "max_workers",
                source,
                context={"minimum": 1},
            )
        workers = (
            min(32, max(1, (os.cpu_count() or 1) * 2))
            if max_workers is None
            else max_workers
        )
        if max_pending is not None and (
            type(max_pending) is not int or max_pending < workers
        ):
            raise _stream_argument(
                "command stream executor max_pending must cover all workers",
                "max_pending",
                source,
                context={"minimum": workers},
            )
        pending = workers * 4 if max_pending is None else max_pending
        self.max_workers = workers
        self.max_pending = pending
        self._pool = ThreadPoolExecutor(
            max_workers=workers, thread_name_prefix="avui-command-stream"
        )
        self._capacity = threading.BoundedSemaphore(pending)
        self._lock = threading.RLock()
        self._active: dict[Future[CommandStreamRunResult], ProcessCancellation] = {}
        self._shutdown = False

    def submit(
        self,
        spec: CommandSpec,
        batch_sink: StreamBatchSink,
        params: Mapping[str, str] | None = None,
        *,
        timeout_ms: int = 30_000,
        cancellation: ProcessCancellation | None = None,
        secret_provider: SecretProvider | None = None,
        secret_limits: SecretResolutionLimits = SecretResolutionLimits(),
        sandbox_hooks: SandboxHookRegistry | None = None,
        stderr_log: StderrLogSink | None = None,
        execute: StreamExecFn | None = None,
        now_ms: StreamNow = _steady_ms,
    ) -> CommandStreamTask | None:
        selected_params, token = _validate_run_arguments(
            spec,
            batch_sink,
            params,
            timeout_ms,
            cancellation,
            secret_provider,
            secret_limits,
            sandbox_hooks,
            stderr_log,
            execute,
            now_ms,
            "avui.data.CommandStreamExecutor.submit",
        )
        if not self._capacity.acquire(blocking=False):
            return None
        with self._lock:
            if self._shutdown:
                self._capacity.release()
                return None
            try:
                future = self._pool.submit(
                    run_command_stream,
                    spec,
                    batch_sink,
                    selected_params,
                    timeout_ms=timeout_ms,
                    cancellation=token,
                    secret_provider=secret_provider,
                    secret_limits=secret_limits,
                    sandbox_hooks=sandbox_hooks,
                    stderr_log=stderr_log,
                    execute=execute,
                    now_ms=now_ms,
                )
            except RuntimeError:
                self._capacity.release()
                return None
            self._active[future] = token

        def completed(selected: Future[CommandStreamRunResult]) -> None:
            with self._lock:
                self._active.pop(selected, None)
            self._capacity.release()

        future.add_done_callback(completed)
        return CommandStreamTask(future, token)

    @property
    def active(self) -> int:
        with self._lock:
            return len(self._active)

    def shutdown(self, *, wait: bool = True, cancel: bool = True) -> None:
        if type(wait) is not bool or type(cancel) is not bool:
            parameter = "wait" if type(wait) is not bool else "cancel"
            raise _stream_argument(
                "command stream executor shutdown flags must be boolean",
                parameter,
                "avui.data.CommandStreamExecutor.shutdown",
            )
        with self._lock:
            if self._shutdown:
                return
            self._shutdown = True
            tokens = tuple(self._active.values())
        if cancel:
            for token in tokens:
                token.request()
        self._pool.shutdown(wait=wait, cancel_futures=True)


@dataclass(frozen=True, slots=True)
class CommandStreamCounters:
    batches: int = 0
    records: int = 0
    size_flushes: int = 0
    time_flushes: int = 0
    final_flushes: int = 0
    queue_rejected: int = 0
    rebinding_cancels: int = 0
    executor_rejected: int = 0
    timed_out: int = 0
    late_discarded: int = 0
    active: int = 0

    def __post_init__(self) -> None:
        source = "avui.data.CommandStreamCounters"
        for name in (
            "batches",
            "records",
            "size_flushes",
            "time_flushes",
            "final_flushes",
            "queue_rejected",
            "rebinding_cancels",
            "executor_rejected",
            "timed_out",
            "late_discarded",
            "active",
        ):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise _stream_argument(
                    f"command stream counter {name} must be non-negative",
                    name,
                    source,
                    context={"minimum": 0},
                )

    def to_json(self) -> dict[str, int]:
        return {
            "batches": self.batches,
            "records": self.records,
            "size_flushes": self.size_flushes,
            "time_flushes": self.time_flushes,
            "final_flushes": self.final_flushes,
            "queue_rejected": self.queue_rejected,
            "rebinding_cancels": self.rebinding_cancels,
            "executor_rejected": self.executor_rejected,
            "timed_out": self.timed_out,
            "late_discarded": self.late_discarded,
            "active": self.active,
        }


@dataclass(frozen=True, slots=True)
class StreamBufferSnapshot:
    capacity: int
    policy: EvictionPolicy
    records: tuple[BufferedRecord, ...]
    dropped: int
    ingested: int
    summarized: int

    def __post_init__(self) -> None:
        source = "avui.data.StreamBufferSnapshot"
        if (
            type(self.capacity) is not int
            or not 1 <= self.capacity <= MAX_RECORD_CAPACITY
        ):
            raise _stream_argument(
                "stream buffer capacity is outside its bounded range",
                "capacity",
                source,
                context={"minimum": 1, "maximum": MAX_RECORD_CAPACITY},
            )
        if not isinstance(self.policy, EvictionPolicy):
            raise _stream_argument(
                "stream buffer policy must be typed",
                "policy",
                source,
            )
        if not isinstance(self.records, tuple) or any(
            not isinstance(record, BufferedRecord) for record in self.records
        ):
            raise _stream_argument(
                "stream buffer records must be a typed tuple",
                "records",
                source,
            )
        if len(self.records) > self.capacity:
            raise _stream_argument(
                "stream buffer records exceed capacity",
                "records",
                source,
                context={"maximum_items": self.capacity},
            )
        for name in ("dropped", "ingested", "summarized"):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise _stream_argument(
                    f"stream buffer {name} must be non-negative",
                    name,
                    source,
                    context={"minimum": 0},
                )

    @property
    def size(self) -> int:
        return len(self.records)


@dataclass(frozen=True, slots=True)
class _RunState:
    task: CommandStreamTask | _AsyncCommandStreamTask
    generation: int
    timeout_timer: int | asyncio.TimerHandle


_DEFAULT_EXECUTOR_LOCK = threading.Lock()
_DEFAULT_EXECUTOR: CommandStreamExecutor | None = None


def default_command_stream_executor() -> CommandStreamExecutor:
    global _DEFAULT_EXECUTOR
    with _DEFAULT_EXECUTOR_LOCK:
        if _DEFAULT_EXECUTOR is None:
            _DEFAULT_EXECUTOR = CommandStreamExecutor()
        return _DEFAULT_EXECUTOR


class CommandStreamProvider(Provider):
    """Push/append provider for one lifecycle-owned long-running process."""

    def __init__(
        self,
        config: ProviderConfig,
        spec: CommandSpec,
        *,
        executor: CommandStreamExecutor | None = None,
        execute: StreamExecFn | None = None,
        buffer_capacity: int = DEFAULT_RECORD_CAPACITY,
        eviction: EvictionPolicy = EvictionPolicy.DROP_OLDEST,
        sandbox_hooks: SandboxHookRegistry | None = None,
        shell_warning: Callable[[str], None] | None = None,
        secret_provider: SecretProvider | None = None,
        secret_limits: SecretResolutionLimits = SecretResolutionLimits(),
        stderr_log: StderrLogSink | None = None,
        now_ms: StreamNow = _steady_ms,
    ) -> None:
        source = "avui.data.CommandStreamProvider"
        if not isinstance(config, ProviderConfig):
            raise _stream_argument(
                "command stream provider requires a ProviderConfig",
                "config",
                source,
            )
        if not isinstance(spec, CommandSpec):
            raise _stream_argument(
                "command stream provider requires a CommandSpec",
                "spec",
                source,
            )
        if executor is not None and not isinstance(executor, CommandStreamExecutor):
            raise _stream_argument(
                "command stream provider executor has the wrong type",
                "executor",
                source,
            )
        if execute is not None and not callable(execute):
            raise _stream_argument(
                "command stream execution seam must be callable",
                "execute",
                source,
            )
        if (
            type(buffer_capacity) is not int
            or not 1 <= buffer_capacity <= MAX_RECORD_CAPACITY
        ):
            raise _stream_argument(
                "command stream buffer capacity is outside its bounded range",
                "buffer_capacity",
                source,
                context={"minimum": 1, "maximum": MAX_RECORD_CAPACITY},
            )
        if not isinstance(eviction, EvictionPolicy):
            raise _stream_argument(
                "command stream eviction policy must be typed",
                "eviction",
                source,
            )
        if sandbox_hooks is not None and not isinstance(
            sandbox_hooks, SandboxHookRegistry
        ):
            raise _stream_argument(
                "command stream sandbox registry has the wrong type",
                "sandbox_hooks",
                source,
            )
        if shell_warning is not None and not callable(shell_warning):
            raise _stream_argument(
                "command stream shell warning sink must be callable",
                "shell_warning",
                source,
            )
        if secret_provider is not None and not isinstance(
            secret_provider, SecretProvider
        ):
            raise _stream_argument(
                "command stream secret service has the wrong type",
                "secret_provider",
                source,
            )
        if not isinstance(secret_limits, SecretResolutionLimits):
            raise _stream_argument(
                "command stream secret limits have the wrong type",
                "secret_limits",
                source,
            )
        if stderr_log is not None and not callable(stderr_log):
            raise _stream_argument(
                "command stream stderr log sink must be callable",
                "stderr_log",
                source,
            )
        if not callable(now_ms):
            raise _stream_argument(
                "command stream clock must be callable",
                "now_ms",
                source,
            )
        if spec.sandbox_hook and (
            sandbox_hooks is None or not sandbox_hooks.has(spec.sandbox_hook)
        ):
            raise ProviderError(
                ProviderState.CREATED,
                f"configure unregistered sandbox hook {spec.sandbox_hook!r}",
                config.id,
                source=source,
            )
        buffer = RecordBuffer(buffer_capacity, eviction)
        coalesce = config.coalesce
        if coalesce is CoalesceMode.LATEST_VALUE:
            coalesce = CoalesceMode.APPEND_CONCAT
        super().__init__(
            replace(
                config,
                mode=ProviderMode.PUSH,
                coalesce=coalesce,
                default_merge="append",
            )
        )
        self._spec = spec
        self._async_process = (
            executor is None
            and execute is None
            and sandbox_hooks is None
            and secret_provider is None
            and stderr_log is None
            and os.name == "posix"
        )
        self._executor = executor
        self._execute = execute
        self._sandbox_hooks = sandbox_hooks
        self._secret_provider = secret_provider
        self._secret_limits = secret_limits
        self._stderr_log = stderr_log
        self._now_ms = now_ms
        self._params: dict[str, str] = {}
        self._buffer = buffer
        self._condition = threading.Condition(threading.RLock())
        self._accepting_generation = 0
        self._generation = 0
        self._next_run_id = 1
        self._runs: dict[int, _RunState] = {}
        self._superseded_runs: set[int] = set()
        self._rebind_pending = False
        self._streaming = False
        self._flush_posted = False
        self._pending_malformed = 0
        self._pending_skipped = 0
        self._pending_short_rows = 0
        self._stream_counters = CommandStreamCounters()
        self._loop_poll_timer: asyncio.TimerHandle | None = None
        self._flush_key = f"command-stream-flush:{config.id}"
        self._completion_key = f"command-stream-complete:{config.id}"
        if spec.shell and shell_warning is not None:
            try:
                shell_warning(config.id)
            except Exception as error:
                raise StructuredProviderError(
                    "command stream shell warning callback failed",
                    code="io.command_stream_warning_failed",
                    context={"provider_id": config.id},
                    source=source,
                    remediation="Repair or remove the shell warning callback.",
                ) from error

    @property
    def command_spec(self) -> CommandSpec:
        return self._spec

    @property
    def params(self) -> Mapping[str, str]:
        with self._condition:
            return dict(self._params)

    @property
    def stream_counters(self) -> CommandStreamCounters:
        with self._condition:
            return self._stream_counters

    @property
    def alive_and_streaming(self) -> bool:
        with self._condition:
            return self._streaming

    @property
    def buffer(self) -> StreamBufferSnapshot:
        with self._condition:
            return StreamBufferSnapshot(
                self._buffer.capacity,
                self._buffer.policy,
                self._buffer.records,
                self._buffer.dropped,
                self._buffer.ingested,
                self._buffer.summarized,
            )

    def self_scheduled(self) -> bool:
        return True

    def set_param(self, name: str, value: str) -> None:
        source = "avui.data.CommandStreamProvider.set_param"
        selected_name = _utf8_text(
            name,
            "name",
            source,
            allow_empty=False,
            maximum_bytes=1024,
            address=self.address or None,
        )
        selected_value = _utf8_text(
            value,
            "value",
            source,
            maximum_bytes=1 << 20,
            address=self.address or None,
        )
        with self._condition:
            self._params[selected_name] = selected_value
        if self._context is None:
            return
        self._drain_records(self._generation)
        in_flight = tuple(
            (run_id, run)
            for run_id, run in self._runs.items()
            if not run.task.future.done()
        )
        if in_flight:
            self._bump("rebinding_cancels")
            for run_id, run in in_flight:
                self._superseded_runs.add(run_id)
                run.task.cancel()
        self._generation += 1
        with self._condition:
            self._accepting_generation = self._generation
            self._streaming = False
            self._condition.notify_all()
        if in_flight:
            self._rebind_pending = True
        else:
            self._schedule_spawn(0)

    def on_start(self) -> None:
        self._generation += 1
        self._rebind_pending = False
        with self._condition:
            self._accepting_generation = self._generation
            self._streaming = False
            self._condition.notify_all()
        self._schedule_spawn(0)

    def on_stop(self) -> None:
        # Rebinding can leave a cancelled older generation unwinding while a
        # stop arrives.  Cancel and forget every owned task, not only the
        # currently accepted generation; the executor retains each Future
        # until completion, while this provider must not retain stale runs.
        if self._loop_poll_timer is not None:
            self._cancel_loop_timer(self._loop_poll_timer)
            self._loop_poll_timer = None
        if self._poll_timer and self._context is not None:
            self.provider_scheduler.cancel(self._poll_timer)
            self._poll_timer = 0
        for run in tuple(self._runs.values()):
            run.task.cancel()
            self._cancel_run_timer(run.timeout_timer)
        discarded = len(self._runs)
        self._runs.clear()
        self._superseded_runs.clear()
        self._generation += 1
        self._rebind_pending = False
        with self._condition:
            self._accepting_generation = self._generation
            self._streaming = False
            self._flush_posted = False
            self._pending_malformed = 0
            self._pending_skipped = 0
            self._pending_short_rows = 0
            self._buffer.clear()
            self._stream_counters = replace(
                self._stream_counters,
                active=0,
                late_discarded=(self._stream_counters.late_discarded + discarded),
            )
            self._condition.notify_all()

    def _cancel_run_timer(self, timer: int | asyncio.TimerHandle) -> None:
        if isinstance(timer, asyncio.TimerHandle):
            self._cancel_loop_timer(timer)
        elif timer and self._context is not None:
            self.provider_scheduler.cancel(timer)

    def _cancel_loop_timer(self, timer: asyncio.TimerHandle) -> None:
        context = self._context
        if context is not None and context._cancel_timer is not None:
            context._cancel_timer(timer)
        else:
            timer.cancel()

    def _schedule_run_timer(
        self,
        delay_ms: int,
        callback: Callable[[], None],
    ) -> int | asyncio.TimerHandle:
        context = self._context
        if context is not None and context._call_later is not None:
            return context._call_later(delay_ms / 1000, callback)
        return self.provider_scheduler.call_later(
            delay_ms,
            callback,
            self.provider_scope,
        )

    def _schedule_spawn(self, delay_ms: int) -> None:
        if self._loop_poll_timer is not None:
            self._cancel_loop_timer(self._loop_poll_timer)
            self._loop_poll_timer = None
        if self._poll_timer and self._context is not None:
            self.provider_scheduler.cancel(self._poll_timer)
            self._poll_timer = 0
        generation = self._generation

        def due() -> None:
            self._poll_timer = 0
            self._loop_poll_timer = None
            if generation != self._generation:
                return
            if self.state is ProviderState.FAILED:
                self.note_probe_entered()
            if self.state in {
                ProviderState.READY,
                ProviderState.STALE,
                ProviderState.DEGRADED,
            }:
                self._spawn()

        context = self._context
        if context is not None and context._call_later is not None:
            self._loop_poll_timer = context._call_later(delay_ms / 1000, due)
        else:
            self._poll_timer = self.provider_scheduler.call_later(
                delay_ms, due, self.provider_scope
            )

    def _spawn(self) -> None:
        generation = self._generation
        token = ProcessCancellation()
        context = self._context
        loop_owned = (
            self._async_process
            and context is not None
            and context._spawn_task is not None
        )
        scope_worker = (
            not loop_owned
            and self._executor is None
            and context is not None
            and context._spawn_task is not None
            and context._run_blocking is not None
        )

        def accept(batch: StreamBatch) -> None:
            self._accept_batch(
                generation,
                token,
                batch,
                loop_owned=loop_owned,
            )

        task: CommandStreamTask | _AsyncCommandStreamTask | None
        if loop_owned:
            assert context is not None and context._spawn_task is not None
            future = cast(
                asyncio.Task[CommandStreamRunResult],
                context._spawn_task(
                    _run_command_stream_async(
                        self._spec,
                        accept,
                        dict(self._params),
                        timeout_ms=self.config.timeout_ms,
                        cancellation=token,
                        secret_provider=self._secret_provider,
                        secret_limits=self._secret_limits,
                        sandbox_hooks=self._sandbox_hooks,
                        stderr_log=self._stderr_log,
                        now_ms=self._now_ms,
                    ),
                    f"avui-provider-command-stream:{self.id}:{self._next_run_id}",
                ),
            )
            task = _AsyncCommandStreamTask(future, token)
        elif scope_worker:
            assert (
                context is not None
                and context._spawn_task is not None
                and context._run_blocking is not None
            )
            params = dict(self._params)

            def work() -> CommandStreamRunResult:
                return run_command_stream(
                    self._spec,
                    accept,
                    params,
                    timeout_ms=self.config.timeout_ms,
                    cancellation=token,
                    secret_provider=self._secret_provider,
                    secret_limits=self._secret_limits,
                    sandbox_hooks=self._sandbox_hooks,
                    stderr_log=self._stderr_log,
                    execute=self._execute,
                    now_ms=self._now_ms,
                )

            future = cast(
                asyncio.Task[CommandStreamRunResult],
                context._spawn_task(
                    context._run_blocking(work),
                    (
                        "avui-provider-command-stream-worker:"
                        f"{self.id}:{self._next_run_id}"
                    ),
                ),
            )
            task = _AsyncCommandStreamTask(future, token)
        else:
            executor = self._executor or default_command_stream_executor()
            task = executor.submit(
                self._spec,
                accept,
                dict(self._params),
                timeout_ms=self.config.timeout_ms,
                cancellation=token,
                secret_provider=self._secret_provider,
                secret_limits=self._secret_limits,
                sandbox_hooks=self._sandbox_hooks,
                stderr_log=self._stderr_log,
                execute=self._execute,
                now_ms=self._now_ms,
            )
        if task is None:
            self._bump("executor_rejected")
            self._deliver(
                PollResult.failure(
                    "executor submission queue full (AVUI-RUN-040 bounded skip)"
                )
            )
            self._schedule_restart()
            return
        run_id = self._next_run_id
        self._next_run_id += 1
        timeout_timer = self._schedule_run_timer(
            self.config.timeout_ms,
            lambda: self._on_run_timeout(run_id),
        )
        self._runs[run_id] = _RunState(task, generation, timeout_timer)
        with self._condition:
            if generation == self._accepting_generation:
                self._streaming = True
        self._update_active()

        def completed(_future: object) -> None:
            context = self._context
            if context is None:
                return
            result = context.queue.post(
                Message(
                    Lane.PROVIDER,
                    self._drain_completed_runs,
                    coalesce_key=self._completion_key,
                    replace_on_coalesce=True,
                )
            )
            if result is PostResult.REJECTED:
                self._bump("queue_rejected")

        task.future.add_done_callback(completed)

    def _accept_batch(
        self,
        generation: int,
        token: ProcessCancellation,
        batch: StreamBatch,
        *,
        loop_owned: bool = False,
    ) -> None:
        if loop_owned and self._buffer.policy is EvictionPolicy.BLOCK:
            self._accept_blocking_batch_on_loop(generation, token, batch)
            return
        with self._condition:
            if generation != self._accepting_generation or token.requested:
                return
            for record in batch.records:
                if self._buffer.policy is EvictionPolicy.BLOCK:
                    while (
                        self._buffer.size >= self._buffer.capacity
                        and generation == self._accepting_generation
                        and not token.requested
                    ):
                        self._post_flush_locked(generation)
                        self._condition.wait(timeout=0.005)
                    if generation != self._accepting_generation or token.requested:
                        return
                result = self._buffer.ingest(record)
                if result is IngestResult.WOULD_BLOCK:
                    raise AssertionError("block buffer admitted without capacity")
            self._note_batch_locked(batch)
            self._post_flush_locked(generation)

    def _accept_blocking_batch_on_loop(
        self,
        generation: int,
        token: ProcessCancellation,
        batch: StreamBatch,
    ) -> None:
        """Drain full BLOCK buffers inline without ever waiting on the loop."""

        offset = 0
        with self._condition:
            if generation != self._accepting_generation or token.requested:
                return
            self._note_batch_locked(batch)
        while offset < len(batch.records):
            with self._condition:
                if generation != self._accepting_generation or token.requested:
                    return
                room = self._buffer.capacity - self._buffer.size
                for record in batch.records[offset : offset + room]:
                    result = self._buffer.ingest(record)
                    if not result.accepted:
                        raise AssertionError("block buffer rejected available capacity")
                offset += room
                if offset >= len(batch.records):
                    self._post_flush_locked(generation)
                    return
            self._drain_records(generation)
        with self._condition:
            self._post_flush_locked(generation)

    def _note_batch_locked(self, batch: StreamBatch) -> None:
        self._pending_malformed += batch.malformed
        self._pending_skipped += batch.skipped
        self._pending_short_rows += batch.short_rows
        updates: dict[str, int] = {
            "batches": self._stream_counters.batches + 1,
            "records": self._stream_counters.records + len(batch.records),
        }
        if batch.reason is StreamBatchReason.SIZE:
            updates["size_flushes"] = self._stream_counters.size_flushes + 1
        elif batch.reason is StreamBatchReason.TIME:
            updates["time_flushes"] = self._stream_counters.time_flushes + 1
        else:
            updates["final_flushes"] = self._stream_counters.final_flushes + 1
        self._stream_counters = replace(self._stream_counters, **updates)

    def _post_flush_locked(self, generation: int) -> None:
        if self._flush_posted or self._context is None:
            return
        self._flush_posted = True
        result = self._context.queue.post(
            Message(
                Lane.PROVIDER,
                lambda: self._drain_records(generation),
                coalesce_key=self._flush_key,
                replace_on_coalesce=True,
            )
        )
        if result is PostResult.REJECTED:
            self._flush_posted = False
            self._stream_counters = replace(
                self._stream_counters,
                queue_rejected=self._stream_counters.queue_rejected + 1,
            )

    def _drain_records(self, generation: int) -> None:
        with self._condition:
            if generation != self._accepting_generation:
                return
            records = [item.record for item in self._buffer.records]
            self._buffer.consume_oldest(self._buffer.size)
            malformed = self._pending_malformed
            skipped = self._pending_skipped
            short_rows = self._pending_short_rows
            self._pending_malformed = 0
            self._pending_skipped = 0
            self._pending_short_rows = 0
            self._flush_posted = False
            dropped = self._buffer.dropped
            ingested = self._buffer.ingested
            batches = self._stream_counters.batches
            self._condition.notify_all()
        if self.state in {ProviderState.STOPPING, ProviderState.STOPPED}:
            return
        if not records and not malformed and not skipped and not short_rows:
            return
        metadata: dict[str, object] = {
            "records": len(records),
            "buffer_dropped": dropped,
            "buffer_ingested": ingested,
            "batches": batches,
        }
        if skipped:
            metadata["skipped"] = skipped
        if short_rows:
            metadata["short_rows"] = short_rows
        self._deliver(
            PollResult(
                value=records,
                replace=False,
                malformed=malformed,
                metadata=metadata,
            )
        )

    def _drain_completed_runs(self) -> None:
        ready = tuple(
            run_id
            for run_id, state in sorted(self._runs.items())
            if state.task.future.done()
        )
        completed = tuple(self._runs.pop(run_id) for run_id in ready)
        self._superseded_runs.difference_update(ready)
        self._update_active()
        for state in completed:
            self._cancel_run_timer(state.timeout_timer)
            try:
                result = state.task.future.result()
            except (CancelledError, asyncio.CancelledError):
                result = CommandStreamRunResult(
                    cancelled=True, outcome=ExecOutcome.CANCELLED
                )
            except BlockingWorkRejectedError:
                self._bump("executor_rejected")
                result = CommandStreamRunResult(
                    PollResult.failure(
                        "executor submission queue full (AVUI-RUN-040 bounded skip)"
                    ),
                    outcome=ExecOutcome.SPAWN_FAILED,
                )
            except BaseException:
                result = CommandStreamRunResult(
                    PollResult.failure("command stream worker failed: internal"),
                    outcome=ExecOutcome.SPAWN_FAILED,
                )
            self._on_stream_end(state.generation, result)
        if self._rebind_pending and not any(
            not state.task.future.done() for state in self._runs.values()
        ):
            self._rebind_pending = False
            if self.state in {
                ProviderState.READY,
                ProviderState.STALE,
                ProviderState.DEGRADED,
                ProviderState.FAILED,
            }:
                if self.state is ProviderState.FAILED:
                    self.note_probe_entered()
                self._spawn()

    def _on_run_timeout(self, run_id: int) -> None:
        run = self._runs.pop(run_id, None)
        if run is None:
            return
        superseded = (
            run_id in self._superseded_runs or run.generation != self._generation
        )
        self._superseded_runs.discard(run_id)
        run.task.cancel()
        self._bump("late_discarded")
        self._update_active()

        if superseded:
            if self._rebind_pending and not self._runs:
                self._rebind_pending = False
                if self.state in {
                    ProviderState.READY,
                    ProviderState.STALE,
                    ProviderState.DEGRADED,
                    ProviderState.FAILED,
                }:
                    if self.state is ProviderState.FAILED:
                        self.note_probe_entered()
                    self._spawn()
            return

        self._generation += 1
        with self._condition:
            self._accepting_generation = self._generation
            self._streaming = False
            self._flush_posted = False
            self._pending_malformed = 0
            self._pending_skipped = 0
            self._pending_short_rows = 0
            self._buffer.clear()
            self._condition.notify_all()
        self._bump("timed_out")
        failure = PollResult.failure(
            f"command stream timed out after {self.config.timeout_ms} ms"
        )
        failure.metadata["timeout"] = True
        failure.metadata["outcome"] = ExecOutcome.TIMEOUT.value
        self._deliver(failure)
        self._schedule_restart()

    def _on_stream_end(self, generation: int, result: CommandStreamRunResult) -> None:
        if generation != self._generation or self.state in {
            ProviderState.STOPPING,
            ProviderState.STOPPED,
        }:
            self._bump("late_discarded")
            return
        with self._condition:
            self._streaming = False
        if result.cancelled:
            self._bump("late_discarded")
            return
        if result.poll is None:
            if self.config.interval_ms is not None:
                self._schedule_spawn(self._jittered_interval_ms())
            return
        self._deliver(result.poll)
        self._schedule_restart()

    def _schedule_restart(self) -> None:
        delay = (
            self.config.retry.cap_ms
            if self.state is ProviderState.FAILED
            else self._backoff_delay_ms()
        )
        self._schedule_spawn(delay)

    def _current_runs(self) -> tuple[_RunState, ...]:
        return tuple(
            state
            for state in self._runs.values()
            if state.generation == self._generation
        )

    def _update_active(self) -> None:
        with self._condition:
            self._stream_counters = replace(
                self._stream_counters, active=len(self._current_runs())
            )

    def _bump(self, name: str) -> None:
        with self._condition:
            self._stream_counters = replace(
                self._stream_counters,
                **{name: getattr(self._stream_counters, name) + 1},
            )


__all__ = [
    "CommandStreamCounters",
    "CommandStreamExecutor",
    "CommandStreamProvider",
    "CommandStreamRunResult",
    "CommandStreamTask",
    "STREAM_BATCH_DELAY_MS",
    "STREAM_BATCH_RECORDS",
    "StreamBatch",
    "StreamBatchCounters",
    "StreamBatchReason",
    "StreamBatcher",
    "StreamBufferSnapshot",
    "StreamExecFn",
    "default_command_stream_executor",
    "run_command_stream",
]
