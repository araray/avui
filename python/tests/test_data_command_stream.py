"""Command-stream batching, backpressure, lifecycle, and safety conformance."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterator
import sys
import threading
import time

import pytest

from avui import ArgumentError, ProviderError as StructuredProviderError
from avui.data import (
    CoalesceMode,
    CommandSpec,
    CommandProvider,
    CommandStreamExecutor,
    CommandStreamProvider,
    EvictionPolicy,
    ExecOutcome,
    ExecResult,
    ExecSpec,
    ParserSpec,
    ProcessCancellation,
    ProviderConfig,
    ProviderError,
    ProviderFactoryServices,
    ProviderManager,
    ProviderRegistry,
    ProviderState,
    RetryConfig,
    Sample,
    STREAM_BATCH_DELAY_MS,
    STREAM_BATCH_RECORDS,
    SandboxHookRegistry,
    StderrDisposition,
    StreamBatch,
    StreamBatchReason,
    StreamBatcher,
    run_command_stream,
    register_native_providers,
)
from avui.data.execution import OutputChunkSink, OutputIdleSink, StderrLogSink
from avui.data.redaction import REDACTION_MASK
from avui.runtime import Application, Lane, Message, VirtualClock, lane_capacity
from avui.secrets import (
    SecretError,
    SecretProbeResult,
    SecretProvider,
    SecretResult,
)


StreamExecute = Callable[
    [
        ExecSpec,
        ProcessCancellation,
        OutputChunkSink | None,
        StderrLogSink | None,
        OutputIdleSink | None,
    ],
    ExecResult,
]


class MapSecrets(SecretProvider):
    def __init__(self) -> None:
        self.values: dict[tuple[str, str], SecretResult] = {}
        self.calls: Counter[tuple[str, str]] = Counter()

    def resolve(self, provider: str, path: str) -> SecretResult:
        key = (provider, path)
        self.calls[key] += 1
        return self.values.get(key, SecretResult.failure(SecretError.NOT_FOUND))

    def configured_providers(self) -> tuple[str, ...]:
        return tuple(sorted({provider for provider, _path in self.values}))

    def probe(self, provider: str) -> SecretProbeResult:
        return SecretProbeResult.reachable_result()


@pytest.fixture
def executor_factory() -> Iterator[Callable[[int, int | None], CommandStreamExecutor]]:
    executors: list[CommandStreamExecutor] = []

    def create(workers: int = 2, pending: int | None = None) -> CommandStreamExecutor:
        executor = CommandStreamExecutor(workers, pending)
        executors.append(executor)
        return executor

    yield create
    for executor in executors:
        executor.shutdown(cancel=True)


def _exited(code: int = 0, *, error: str = "", stderr: bytes = b"") -> ExecResult:
    return ExecResult(
        ExecOutcome.EXITED,
        exit_code=code,
        stderr_head=stderr,
        duration_ms=3,
        error=error,
    )


def _wait_until(
    application: Application,
    predicate: Callable[[], bool],
    timeout: float = 4.0,
) -> None:
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        application.drain(4096)
        time.sleep(0.002)
    application.drain(4096)
    assert predicate()


def _fixture(
    provider: CommandStreamProvider,
) -> tuple[VirtualClock, Application, ProviderManager, list[Sample]]:
    clock = VirtualClock()
    application = Application("streams", clock)
    manager = ProviderManager(application)
    samples: list[Sample] = []
    manager.add(provider)
    manager.subscribe(provider.id, samples.append)
    manager.start(provider.id)
    return clock, application, manager, samples


def test_stream_batcher_enforces_size_time_and_final_bounds() -> None:
    batches: list[StreamBatch] = []
    batcher = StreamBatcher(batches.append)
    batcher.feed([{"n": value} for value in range(STREAM_BATCH_RECORDS + 2)], 100)
    assert len(batches) == 1
    assert batches[0].reason is StreamBatchReason.SIZE
    assert len(batches[0].records) == STREAM_BATCH_RECORDS
    batcher.tick(100 + STREAM_BATCH_DELAY_MS - 1)
    assert len(batches) == 1
    batcher.tick(100 + STREAM_BATCH_DELAY_MS)
    assert len(batches) == 2
    assert batches[1].reason is StreamBatchReason.TIME
    assert len(batches[1].records) == 2
    batcher.feed([{"tail": True}], 200, malformed=2, skipped=3, short_rows=4)
    counters = batcher.finish(200)
    assert batches[-1].reason is StreamBatchReason.FINAL
    assert batches[-1].malformed == 2
    assert batches[-1].skipped == 3
    assert batches[-1].short_rows == 4
    assert counters.records == STREAM_BATCH_RECORDS + 3
    assert counters.batches == 3
    assert counters.size_flushes == counters.time_flushes == counters.final_flushes == 1


def test_stream_executor_rejects_explicit_zero_limits() -> None:
    with pytest.raises(ValueError, match="max_workers"):
        CommandStreamExecutor(max_workers=0)
    with pytest.raises(ValueError, match="max_pending"):
        CommandStreamExecutor(max_workers=1, max_pending=0)


def test_stream_plain_data_is_exact_copied_and_batch_feed_is_atomic() -> None:
    original = {"nested": [1]}
    batch = StreamBatch((original,))
    original["nested"].append(2)  # type: ignore[union-attr]
    assert batch.records == ({"nested": [1]},)

    batches: list[StreamBatch] = []
    batcher = StreamBatcher(batches.append)
    batcher.feed([{"kept": True}], 0)
    with pytest.raises(ArgumentError) as invalid_record:
        batcher.feed([{"invalid": object()}], 1)  # type: ignore[list-item]
    assert invalid_record.value.context == {
        "parameter": "records[0]",
        "source": "avui.data.StreamBatcher.feed",
    }
    assert batcher.pending == 1
    assert batcher.counters.records == 1
    assert batches == []


def test_stream_arguments_fail_before_executor_capacity_or_provider_mutation() -> None:
    spec = CommandSpec(("echo",))
    with pytest.raises(ArgumentError) as cancellation_failure:
        run_command_stream(
            spec,
            lambda _batch: None,
            cancellation=False,  # type: ignore[arg-type]
        )
    assert cancellation_failure.value.context == {
        "parameter": "cancellation",
        "source": "avui.data.run_command_stream",
    }

    executor = CommandStreamExecutor(1, 1)
    try:
        with pytest.raises(ArgumentError) as submission_failure:
            executor.submit(object(), lambda _batch: None)  # type: ignore[arg-type]
        assert submission_failure.value.context == {
            "parameter": "spec",
            "source": "avui.data.CommandStreamExecutor.submit",
        }
        task = executor.submit(
            spec,
            lambda _batch: None,
            execute=lambda *_args: _exited(),
        )
        assert task is not None and task.future.result(timeout=2).clean
    finally:
        executor.shutdown()

    provider = CommandStreamProvider(ProviderConfig("typed-params"), spec)
    provider.set_param("kept", "value")
    with pytest.raises(ArgumentError) as param_failure:
        provider.set_param("bad", "\ud800")
    assert param_failure.value.context == {
        "parameter": "value",
        "source": "avui.data.CommandStreamProvider.set_param",
    }
    assert provider.params == {"kept": "value"}
    for index in range(255):
        provider.set_param(f"p{index}", "x")
    with pytest.raises(ArgumentError) as capacity_failure:
        provider.set_param("overflow", "x")
    assert capacity_failure.value.context == {
        "maximum_items": 256,
        "parameter": "name",
        "source": "avui.data.CommandStreamProvider.set_param",
    }
    assert len(provider.params) == 256


def test_stream_callback_contract_failures_are_structured_or_contained() -> None:
    def fail_sink(_batch: StreamBatch) -> None:
        raise OSError("sink failed")

    batcher = StreamBatcher(fail_sink)
    batcher.feed([{"value": 1}], 0)
    with pytest.raises(StructuredProviderError) as sink_failure:
        batcher.finish(0)
    assert sink_failure.value.code == "io.command_stream_sink_failed"
    assert sink_failure.value.context == {
        "reason": StreamBatchReason.FINAL.value,
        "records": 1,
        "source": "avui.data.StreamBatcher._flush",
    }

    def fail_warning(_provider_id: str) -> None:
        raise OSError("warning sink failed")

    with pytest.raises(StructuredProviderError) as warning_failure:
        CommandStreamProvider(
            ProviderConfig("shell-warning"),
            CommandSpec(shell=True, shell_command="echo safe"),
            shell_warning=fail_warning,
        )
    assert warning_failure.value.code == "io.command_stream_warning_failed"
    assert warning_failure.value.context == {
        "provider_id": "shell-warning",
        "source": "avui.data.CommandStreamProvider",
    }


def test_low_level_stream_resolves_and_redacts_across_every_chunk_boundary() -> None:
    secrets = MapSecrets()
    secrets.values[("vault", "token")] = SecretResult.success("s3cr3t-token")
    seen: list[ExecSpec] = []
    logged: list[bytes] = []

    def execute(
        spec: ExecSpec,
        _token: ProcessCancellation,
        stdout: OutputChunkSink | None,
        stderr: StderrLogSink | None,
        _idle: OutputIdleSink | None,
    ) -> ExecResult:
        seen.append(spec)
        assert stdout is not None and stderr is not None
        stdout(b'{"value":"s3')
        stdout(b'cr3t-token"}\n')
        stderr(b"token=s3")
        stderr(b"cr3t-token")
        return _exited()

    batches: list[StreamBatch] = []
    result = run_command_stream(
        CommandSpec(
            ("/fake", "${secret:vault/token}"),
            parser=ParserSpec("jsonl"),
            stderr_mode=StderrDisposition.LOG,
        ),
        batches.append,
        secret_provider=secrets,
        stderr_log=logged.append,
        execute=execute,
    )
    assert result.clean
    assert seen[0].argv[-1] == "s3cr3t-token"
    assert batches[0].records == ({"value": REDACTION_MASK},)
    recorded = repr((batches, logged))
    assert "s3cr3t-token" not in recorded
    assert REDACTION_MASK in b"".join(logged).decode()
    assert secrets.calls[("vault", "token")] == 1


def test_missing_stream_secret_and_strict_parse_failure_never_escape() -> None:
    executed = False

    def execute(
        _spec: ExecSpec,
        _token: ProcessCancellation,
        _stdout: OutputChunkSink | None,
        _stderr: StderrLogSink | None,
        _idle: OutputIdleSink | None,
    ) -> ExecResult:
        nonlocal executed
        executed = True
        return _exited()

    missing = run_command_stream(
        CommandSpec(("/fake", "${secret:vault/token}")),
        lambda _batch: None,
        execute=execute,
    )
    assert missing.poll is not None and not missing.poll.ok
    assert missing.poll.metadata["secret_error"] == "provider-unavailable"
    assert not executed

    def malformed(
        _spec: ExecSpec,
        _token: ProcessCancellation,
        stdout: OutputChunkSink | None,
        _stderr: StderrLogSink | None,
        _idle: OutputIdleSink | None,
    ) -> ExecResult:
        assert stdout is not None
        stdout(b"bad\n")
        return _exited()

    strict = run_command_stream(
        CommandSpec(("/fake",), parser=ParserSpec("jsonl", {"strict": True})),
        lambda _batch: None,
        execute=malformed,
    )
    assert strict.poll is not None and not strict.poll.ok
    assert strict.poll.error == "jsonl: malformed line under strict mode"
    assert strict.poll.malformed == 1


def test_stream_output_limit_is_cumulative_typed_and_cancels_source() -> None:
    cancellation_seen = False

    def flood(
        _spec: ExecSpec,
        token: ProcessCancellation,
        stdout: OutputChunkSink | None,
        _stderr: StderrLogSink | None,
        _idle: OutputIdleSink | None,
    ) -> ExecResult:
        nonlocal cancellation_seen
        assert stdout is not None
        stdout(b"1234")
        stdout(b"5678")
        cancellation_seen = token.requested
        return _exited()

    result = run_command_stream(
        CommandSpec(
            ("/fake",),
            max_output=6,
            parser=ParserSpec("lines"),
        ),
        lambda _batch: None,
        execute=flood,
    )
    assert result.poll is not None and not result.poll.ok
    assert result.poll.metadata["outcome"] == "truncated"
    assert result.poll.metadata["truncated"] is True
    assert result.poll.error == "output exceeded max_output (6 bytes)"
    assert result.outcome is ExecOutcome.TRUNCATED
    assert cancellation_seen


def test_configuration_is_inert_append_only_and_validates_hooks(
    executor_factory: Callable[[int, int | None], CommandStreamExecutor],
) -> None:
    warned: list[str] = []
    provider = CommandStreamProvider(
        ProviderConfig("shell"),
        CommandSpec.from_shell("printf hi"),
        executor=executor_factory(1, 1),
        shell_warning=warned.append,
        buffer_capacity=7,
        eviction=EvictionPolicy.DROP_NEWEST,
    )
    assert warned == ["shell"]
    assert provider.state is ProviderState.CREATED
    assert provider.config.default_merge == "append"
    assert provider.config.coalesce is CoalesceMode.APPEND_CONCAT
    assert provider.buffer.capacity == 7
    assert provider.buffer.policy is EvictionPolicy.DROP_NEWEST

    exact = CommandStreamProvider(
        ProviderConfig("exact", coalesce=CoalesceMode.NONE),
        CommandSpec(("/fake",)),
        executor=executor_factory(1, 1),
    )
    assert exact.config.coalesce is CoalesceMode.NONE

    with pytest.raises(ProviderError, match="sandbox"):
        CommandStreamProvider(
            ProviderConfig("sandbox"),
            CommandSpec(("/fake",), sandbox_hook="bwrap"),
            executor=executor_factory(1, 1),
            sandbox_hooks=SandboxHookRegistry(),
        )


def test_native_registry_constructs_full_command_declarations_and_stream_buffer(
    executor_factory: Callable[[int, int | None], CommandStreamExecutor],
) -> None:
    registry = ProviderRegistry()
    assert register_native_providers(registry).ok
    warned: list[str] = []
    services = ProviderFactoryServices(
        shell_warning=warned.append,
        command_stream_executor=executor_factory(1, 1),
    )
    command = registry.create(
        "command",
        ProviderConfig("registered-command"),
        {
            "cmd": "printf 'a b'",
            "cwd": "/tmp",
            "env": {"A": "1"},
            "env_clear": True,
            "max_output": 1024,
            "stderr": "merge",
            "ok_exit_codes": [0, 2],
            "kill_grace_ms": 500,
            "encoding": "utf-8",
            "errors": "strict",
            "overlap": "parallel",
            "max_parallel": 2,
            "parser": {"kind": "csv", "header": True, "keep_raw": False},
        },
        services,
    )
    assert isinstance(command, CommandProvider)
    assert command.command_spec.argv == ("printf", "a b")
    assert command.command_spec.env == {"A": "1"}
    assert command.command_spec.ok_exit_codes == (0, 2)
    assert command.command_spec.parser.kind == "csv"
    assert command.command_spec.parser.options["header"] is True
    assert command.command_spec.parser.keep_raw is False
    assert command.config.overlap.value == "parallel"

    stream = registry.create(
        "command-stream",
        ProviderConfig("registered-stream"),
        {
            "shell": True,
            "command": "printf stream",
            "buffer": {"capacity": 64, "eviction": "summarize"},
        },
        services,
    )
    assert isinstance(stream, CommandStreamProvider)
    assert stream.command_spec.shell
    assert stream.buffer.capacity == 64
    assert stream.buffer.policy is EvictionPolicy.SUMMARIZE
    assert warned == ["registered-stream"]

    with pytest.raises(ProviderError, match="exactly one"):
        registry.create(
            "command",
            ProviderConfig("invalid"),
            {"argv": ["/bin/true"], "cmd": "true"},
            services,
        )


def test_real_process_flushes_at_fifty_ms_before_clean_exit(
    executor_factory: Callable[[int, int | None], CommandStreamExecutor],
) -> None:
    provider = CommandStreamProvider(
        ProviderConfig("real", timeout_ms=5_000),
        CommandSpec(
            (
                sys.executable,
                "-c",
                "import time;print('{\"n\":1}',flush=True);"
                "time.sleep(.25);print('{\"n\":2}',flush=True)",
            ),
            parser=ParserSpec("jsonl"),
        ),
        executor=executor_factory(1, 1),
    )
    _clock, application, _manager, samples = _fixture(provider)
    _wait_until(application, lambda: bool(samples))
    assert provider.alive_and_streaming
    first = samples[0]
    assert first.value == [{"n": 1}]
    _wait_until(
        application,
        lambda: sum(len(sample.value) for sample in samples) == 2,
    )
    assert provider.stream_counters.time_flushes >= 1


def test_firehose_is_bounded_and_drop_accounting_is_exact(
    executor_factory: Callable[[int, int | None], CommandStreamExecutor],
) -> None:
    count = 1_200

    def execute(
        _spec: ExecSpec,
        _token: ProcessCancellation,
        stdout: OutputChunkSink | None,
        _stderr: StderrLogSink | None,
        _idle: OutputIdleSink | None,
    ) -> ExecResult:
        assert stdout is not None
        stdout(b"".join(f'{{"n":{value}}}\n'.encode() for value in range(count)))
        return _exited()

    provider = CommandStreamProvider(
        ProviderConfig("flood"),
        CommandSpec(("/fake",), parser=ParserSpec("jsonl")),
        executor=executor_factory(1, 1),
        execute=execute,
        buffer_capacity=100,
        eviction=EvictionPolicy.DROP_OLDEST,
    )
    _clock, application, _manager, samples = _fixture(provider)
    _wait_until(
        application,
        lambda: provider.stream_counters.records == count,
    )
    records = [record for sample in samples for record in sample.value]
    values = [record["n"] for record in records]
    assert values == sorted(values)
    assert values[-1] == count - 1
    assert len(values) + provider.buffer.dropped == count
    assert samples[-1].metadata["buffer_dropped"] == provider.buffer.dropped
    assert provider.buffer.ingested == count
    assert provider.stream_counters.records == count
    assert provider.stream_counters.size_flushes == 2

    snapshot = provider.buffer
    if snapshot.records:
        record = snapshot.records[0].record
        assert isinstance(record, dict)
        record["n"] = -1
        assert provider.buffer.records[0].record["n"] != -1


def test_block_policy_pauses_worker_until_every_record_is_drained(
    executor_factory: Callable[[int, int | None], CommandStreamExecutor],
) -> None:
    def execute(
        _spec: ExecSpec,
        _token: ProcessCancellation,
        stdout: OutputChunkSink | None,
        _stderr: StderrLogSink | None,
        _idle: OutputIdleSink | None,
    ) -> ExecResult:
        assert stdout is not None
        stdout(b"".join(f"line-{value}\n".encode() for value in range(20)))
        return _exited()

    provider = CommandStreamProvider(
        ProviderConfig("blocked"),
        CommandSpec(("/fake",), parser=ParserSpec("lines")),
        executor=executor_factory(1, 1),
        execute=execute,
        buffer_capacity=8,
        eviction=EvictionPolicy.BLOCK,
    )
    _clock, application, _manager, samples = _fixture(provider)
    _wait_until(
        application,
        lambda: sum(len(sample.value) for sample in samples) == 20,
    )
    records = [record for sample in samples for record in sample.value]
    assert [record["line"] for record in records] == [
        f"line-{value}" for value in range(20)
    ]
    assert provider.buffer.dropped == 0


def test_stop_wakes_a_worker_blocked_by_source_backpressure(
    executor_factory: Callable[[int, int | None], CommandStreamExecutor],
) -> None:
    entered = threading.Event()

    def execute(
        _spec: ExecSpec,
        token: ProcessCancellation,
        stdout: OutputChunkSink | None,
        _stderr: StderrLogSink | None,
        _idle: OutputIdleSink | None,
    ) -> ExecResult:
        assert stdout is not None
        entered.set()
        stdout(b"".join(f"blocked-{value}\n".encode() for value in range(512)))
        return ExecResult(
            ExecOutcome.CANCELLED if token.requested else ExecOutcome.EXITED,
            exit_code=None if token.requested else 0,
        )

    executor = executor_factory(1, 1)
    provider = CommandStreamProvider(
        ProviderConfig("stop-blocked"),
        CommandSpec(("/fake",), parser=ParserSpec("lines")),
        executor=executor,
        execute=execute,
        buffer_capacity=1,
        eviction=EvictionPolicy.BLOCK,
    )
    _clock, application, manager, _samples = _fixture(provider)
    application.drain(4096)
    assert entered.wait(2)
    deadline = time.monotonic() + 2
    while provider.buffer.size != 1 and time.monotonic() < deadline:
        time.sleep(0.002)
    assert provider.buffer.size == 1 and executor.active == 1
    manager.stop("stop-blocked")
    deadline = time.monotonic() + 2
    while executor.active and time.monotonic() < deadline:
        time.sleep(0.002)
    assert executor.active == 0
    assert provider.state is ProviderState.STOPPED


def test_failure_restarts_under_virtual_time_and_executor_rejection_is_typed(
    executor_factory: Callable[[int, int | None], CommandStreamExecutor],
) -> None:
    attempts = 0

    def execute(
        _spec: ExecSpec,
        _token: ProcessCancellation,
        _stdout: OutputChunkSink | None,
        _stderr: StderrLogSink | None,
        _idle: OutputIdleSink | None,
    ) -> ExecResult:
        nonlocal attempts
        attempts += 1
        return _exited(2, error="stream ended")

    provider = CommandStreamProvider(
        ProviderConfig(
            "retry",
            jitter=0.0,
            retry=RetryConfig(base_ms=100, cap_ms=100),
        ),
        CommandSpec(("/fake",)),
        executor=executor_factory(1, 1),
        execute=execute,
    )
    clock, application, _manager, samples = _fixture(provider)
    _wait_until(application, lambda: bool(samples))
    assert attempts == 1 and provider.state is ProviderState.DEGRADED
    clock.advance(99)
    application.drain(4096)
    assert attempts == 1
    clock.advance(1)
    _wait_until(application, lambda: attempts == 2)

    occupied_executor = executor_factory(1, 1)
    started = threading.Event()
    release = threading.Event()

    def occupied(
        _spec: ExecSpec,
        token: ProcessCancellation,
        _stdout: OutputChunkSink | None,
        _stderr: StderrLogSink | None,
        _idle: OutputIdleSink | None,
    ) -> ExecResult:
        started.set()
        while not token.requested and not release.wait(0.005):
            pass
        return ExecResult(ExecOutcome.CANCELLED)

    task = occupied_executor.submit(
        CommandSpec(("/fake",)), lambda _batch: None, execute=occupied
    )
    assert task is not None and started.wait(2)
    rejected = CommandStreamProvider(
        ProviderConfig("rejected", jitter=0.0),
        CommandSpec(("/fake",)),
        executor=occupied_executor,
    )
    _clock, rejected_app, _manager, rejected_samples = _fixture(rejected)
    _wait_until(rejected_app, lambda: bool(rejected_samples))
    assert rejected.stream_counters.executor_rejected == 1
    assert "queue full" in rejected_samples[0].metadata["error"]
    release.set()


def test_rebinding_cancels_old_stream_and_publishes_only_new_parameter(
    executor_factory: Callable[[int, int | None], CommandStreamExecutor],
) -> None:
    lock = threading.Lock()
    seen: list[str] = []
    first_started = threading.Event()

    def execute(
        spec: ExecSpec,
        token: ProcessCancellation,
        stdout: OutputChunkSink | None,
        _stderr: StderrLogSink | None,
        _idle: OutputIdleSink | None,
    ) -> ExecResult:
        value = spec.argv[-1]
        with lock:
            seen.append(value)
        assert stdout is not None
        if value == "old":
            first_started.set()
            while not token.requested:
                time.sleep(0.002)
            stdout(b"old-must-not-publish\n")
            return ExecResult(ExecOutcome.CANCELLED)
        stdout((value + "\n").encode())
        return _exited()

    provider = CommandStreamProvider(
        ProviderConfig("rebind", interval_ms=60_000, jitter=0.0),
        CommandSpec(("/fake", "{params.q}"), parser=ParserSpec("lines")),
        executor=executor_factory(1, 1),
        execute=execute,
    )
    provider.set_param("q", "old")
    _clock, application, _manager, samples = _fixture(provider)
    _wait_until(application, first_started.is_set)
    provider.set_param("q", "new")
    _wait_until(application, lambda: bool(samples))
    records = [record for sample in samples for record in sample.value]
    assert records == [{"line": "new"}]
    assert seen[:2] == ["old", "new"]
    assert provider.stream_counters.rebinding_cancels == 1


def test_stream_deadline_isolates_late_worker_from_restart(
    executor_factory: Callable[[int, int | None], CommandStreamExecutor],
) -> None:
    attempts = 0
    lock = threading.Lock()
    first_cancelled = threading.Event()
    release_first = threading.Event()
    first_finished = threading.Event()
    second_started = threading.Event()
    release_second = threading.Event()

    def execute(
        _spec: ExecSpec,
        token: ProcessCancellation,
        stdout: OutputChunkSink | None,
        _stderr: StderrLogSink | None,
        _idle: OutputIdleSink | None,
    ) -> ExecResult:
        nonlocal attempts
        with lock:
            attempts += 1
            selected = attempts
        assert stdout is not None
        if selected == 1:
            while not token.requested:
                time.sleep(0.002)
            first_cancelled.set()
            release_first.wait(3)
            stdout(b"old generation\n")
            first_finished.set()
            return _exited(2, error="old failure")
        second_started.set()
        release_second.wait(3)
        stdout(b"new generation\n")
        return _exited()

    executor = executor_factory(2, 2)
    provider = CommandStreamProvider(
        ProviderConfig(
            "stream-deadline",
            timeout_ms=50,
            retry=RetryConfig(base_ms=10, cap_ms=10),
            jitter=0.0,
        ),
        CommandSpec(("/fake",), parser=ParserSpec("lines")),
        executor=executor,
        execute=execute,
    )
    clock, application, _manager, samples = _fixture(provider)
    _wait_until(application, lambda: attempts == 1)

    clock.advance(50)
    application.drain(4096)
    assert first_cancelled.wait(2)
    assert len(samples) == 1
    assert samples[0].metadata["timeout"] is True
    assert provider.stream_counters.timed_out == 1
    assert provider.stream_counters.late_discarded == 1

    clock.advance(10)
    _wait_until(application, second_started.is_set)
    assert provider.alive_and_streaming
    assert provider.stream_counters.active == 1

    release_first.set()
    assert first_finished.wait(2)
    deadline = time.monotonic() + 2
    while executor.active != 1 and time.monotonic() < deadline:
        time.sleep(0.002)
    assert executor.active == 1
    application.drain(4096)
    assert provider.alive_and_streaming
    assert provider.stream_counters.active == 1
    assert len(samples) == 1

    release_second.set()
    _wait_until(application, lambda: len(samples) == 2)
    assert samples[-1].value == [{"line": "new generation"}]
    assert not provider.alive_and_streaming
    assert provider.stream_counters.active == 0


def test_stream_evicted_completion_recovers_at_deadline(
    executor_factory: Callable[[int, int | None], CommandStreamExecutor],
) -> None:
    started = threading.Event()
    release = threading.Event()
    executor = executor_factory(1, 1)

    def execute(
        _spec: ExecSpec,
        _token: ProcessCancellation,
        stdout: OutputChunkSink | None,
        _stderr: StderrLogSink | None,
        _idle: OutputIdleSink | None,
    ) -> ExecResult:
        started.set()
        release.wait(3)
        assert stdout is not None
        stdout(b"undeliverable\n")
        return _exited()

    provider = CommandStreamProvider(
        ProviderConfig(
            "stream-evicted",
            timeout_ms=50,
            retry=RetryConfig(base_ms=1_000, cap_ms=1_000),
            jitter=0.0,
        ),
        CommandSpec(("/fake",), parser=ParserSpec("lines")),
        executor=executor,
        execute=execute,
    )
    clock, application, _manager, samples = _fixture(provider)
    _wait_until(application, started.is_set)

    capacity = lane_capacity(Lane.PROVIDER)
    for _ in range(capacity):
        application.queue.post(Message(Lane.PROVIDER, lambda: None))
    release.set()
    deadline = time.monotonic() + 2
    while (
        executor.active or application.queue.counters(Lane.PROVIDER).dropped < 2
    ) and time.monotonic() < deadline:
        time.sleep(0.002)
    assert executor.active == 0
    assert application.queue.counters(Lane.PROVIDER).dropped >= 2
    for index in range(capacity):
        application.queue.post(
            Message(
                Lane.PROVIDER,
                lambda: None,
                coalesce_key=f"evict-stream-{index}",
            )
        )

    clock.advance(50)
    application.drain(4096)
    assert len(samples) == 1
    assert samples[0].metadata["timeout"] is True
    assert provider.stream_counters.timed_out == 1
    assert provider.stream_counters.active == 0


def test_stop_restart_discards_late_old_generation(
    executor_factory: Callable[[int, int | None], CommandStreamExecutor],
) -> None:
    attempts = 0
    lock = threading.Lock()
    first_started = threading.Event()

    def execute(
        _spec: ExecSpec,
        token: ProcessCancellation,
        stdout: OutputChunkSink | None,
        _stderr: StderrLogSink | None,
        _idle: OutputIdleSink | None,
    ) -> ExecResult:
        nonlocal attempts
        with lock:
            attempts += 1
            selected = attempts
        assert stdout is not None
        if selected == 1:
            first_started.set()
            while not token.requested:
                time.sleep(0.002)
            stdout(b"old\n")
            return _exited()
        stdout(b"fresh\n")
        return _exited()

    provider = CommandStreamProvider(
        ProviderConfig("restart"),
        CommandSpec(("/fake",), parser=ParserSpec("lines")),
        executor=executor_factory(2, 2),
        execute=execute,
    )
    _clock, application, manager, samples = _fixture(provider)
    _wait_until(application, first_started.is_set)
    manager.stop("restart")
    manager.start("restart")
    _wait_until(application, lambda: bool(samples))
    records = [record for sample in samples for record in sample.value]
    assert records == [{"line": "fresh"}]
    assert provider.state is ProviderState.READY
