"""Command-provider lifecycle, scheduling, overlap, and rebind conformance."""

from __future__ import annotations

from collections.abc import Callable, Iterator
import sys
import threading
import time

import pytest

from avui import ArgumentError, ProviderError as StructuredProviderError
from avui.data import (
    CommandExecutor,
    CommandProvider,
    CommandSpec,
    ExecOutcome,
    ExecResult,
    ExecSpec,
    OverlapCounters,
    OverlapPolicy,
    ParserSpec,
    ProcessCancellation,
    ProviderConfig,
    ProviderError,
    ProviderManager,
    ProviderRefreshStatus,
    ProviderState,
    RetryConfig,
    Sample,
    SampleQuality,
    SandboxHookRegistry,
)
from avui.data.execution import OutputChunkSink, StderrLogSink
from avui.runtime import Application, Lane, Message, VirtualClock, lane_capacity


@pytest.fixture
def executor_factory() -> Iterator[Callable[[int], CommandExecutor]]:
    executors: list[CommandExecutor] = []

    def create(workers: int = 2) -> CommandExecutor:
        executor = CommandExecutor(max_workers=workers, max_pending=workers)
        executors.append(executor)
        return executor

    yield create
    for executor in executors:
        executor.shutdown(cancel=True)


def _result(value: str = "ok", *, code: int = 0) -> ExecResult:
    return ExecResult(
        ExecOutcome.EXITED,
        exit_code=code,
        stdout_bytes=(value + "\n").encode(),
        duration_ms=1,
    )


def _wait_until(
    application: Application,
    predicate: Callable[[], bool],
    timeout: float = 3.0,
) -> None:
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        application.drain(4096)
        time.sleep(0.002)
    application.drain(4096)
    assert predicate()


class BlockingRuns:
    def __init__(self, blocked_runs: int) -> None:
        self.blocked_runs = blocked_runs
        self.release = threading.Event()
        self.lock = threading.Lock()
        self.seen: list[tuple[str, ...]] = []
        self.cancelled = 0

    def execute(
        self,
        spec: ExecSpec,
        token: ProcessCancellation,
        _stdout: OutputChunkSink | None,
        _stderr: StderrLogSink | None,
    ) -> ExecResult:
        with self.lock:
            self.seen.append(spec.argv)
            run_number = len(self.seen)
        if run_number <= self.blocked_runs:
            while not token.requested and not self.release.wait(0.005):
                pass
        if token.requested:
            with self.lock:
                self.cancelled += 1
            return ExecResult(
                ExecOutcome.CANCELLED,
                duration_ms=1,
                error="execution cancelled",
            )
        return _result(spec.argv[-1] if len(spec.argv) > 1 else "ok")

    def started(self, count: int) -> bool:
        with self.lock:
            return len(self.seen) >= count


def _fixture(
    provider: CommandProvider,
) -> tuple[VirtualClock, Application, ProviderManager, list[Sample]]:
    clock = VirtualClock()
    application = Application("commands", clock)
    manager = ProviderManager(application)
    samples: list[Sample] = []
    manager.add(provider)
    manager.subscribe(provider.id, samples.append)
    manager.start(provider.id)
    return clock, application, manager, samples


# Covers AVUI-PY-021: argv-list execution with no shell by default (the
# shell path below needs the explicit opt-in warning) and supervised
# real-command execution through the manager and parser.
def test_configuration_is_inert_closed_and_warns_only_for_shell(
    executor_factory: Callable[[int], CommandExecutor],
) -> None:
    warned: list[str] = []
    shell = CommandProvider(
        ProviderConfig("shell"),
        CommandSpec.from_shell("printf hi"),
        executor=executor_factory(1),
        shell_warning=warned.append,
    )
    assert warned == ["shell"]
    assert shell.state is ProviderState.CREATED
    assert shell.command_spec.shell

    hooks = SandboxHookRegistry()
    with pytest.raises(ProviderError, match="sandbox"):
        CommandProvider(
            ProviderConfig("hook"),
            CommandSpec(("/fake",), sandbox_hook="bwrap"),
            executor=executor_factory(1),
            sandbox_hooks=hooks,
        )
    with pytest.raises(ProviderError, match="parallel"):
        CommandProvider(
            ProviderConfig("parallel", overlap=OverlapPolicy.PARALLEL),
            CommandSpec(("/fake",)),
            executor=executor_factory(1),
        )


def test_public_arguments_are_structured_and_warning_failure_is_contained() -> None:
    spec = CommandSpec(("/fake",))
    with pytest.raises(ArgumentError) as config_failure:
        CommandProvider(object(), spec)  # type: ignore[arg-type]
    assert config_failure.value.context == {
        "parameter": "config",
        "source": "avui.data.CommandProvider",
    }

    with pytest.raises(ArgumentError) as counter_failure:
        OverlapCounters(skipped=-1)
    assert counter_failure.value.context == {
        "maximum": 2**64 - 1,
        "minimum": 0,
        "parameter": "skipped",
        "source": "avui.data.OverlapCounters",
    }

    def fail_warning(_provider_id: str) -> None:
        raise OSError("warning sink failed")

    with pytest.raises(StructuredProviderError) as warning_failure:
        CommandProvider(
            ProviderConfig("warning-failure"),
            CommandSpec.from_shell("echo safe"),
            shell_warning=fail_warning,
        )
    assert warning_failure.value.code == "io.command_warning_failed"
    assert warning_failure.value.context == {
        "provider_id": "warning-failure",
        "source": "avui.data.CommandProvider",
    }


def test_parameter_retention_is_bounded_owned_and_atomic() -> None:
    provider = CommandProvider(
        ProviderConfig("bounded-params"),
        CommandSpec(("/fake", "{params.kept}")),
    )
    provider.set_param("kept", "value")
    snapshot = provider.params

    with pytest.raises(ArgumentError) as unicode_failure:
        provider.set_param("bad", "\ud800")
    assert unicode_failure.value.context == {
        "parameter": "value",
        "source": "avui.data.CommandProvider.set_param",
    }
    assert provider.params == {"kept": "value"}
    assert snapshot == {"kept": "value"}

    for index in range(255):
        provider.set_param(f"p{index}", "x")
    with pytest.raises(ArgumentError) as count_failure:
        provider.set_param("overflow", "x")
    assert count_failure.value.context == {
        "maximum_items": 256,
        "parameter": "name",
        "source": "avui.data.CommandProvider.set_param",
    }
    assert len(provider.params) == 256

    provider._set_address("avui://app/test/provider/bounded-params")
    with pytest.raises(ArgumentError) as value_failure:
        provider.set_param("kept", "x" * (1024 * 1024 + 1))
    assert value_failure.value.context == {
        "address": "avui://app/test/provider/bounded-params",
        "maximum_utf8_bytes": 1024 * 1024,
        "parameter": "value",
        "source": "avui.data.CommandProvider.set_param",
    }
    assert provider.params["kept"] == "value"

    aggregate = CommandProvider(
        ProviderConfig("aggregate-params"),
        CommandSpec(("/fake",)),
    )
    one_mib = "x" * (1024 * 1024)
    for index in range(15):
        aggregate.set_param(f"p{index}", one_mib)
    with pytest.raises(ArgumentError) as aggregate_failure:
        aggregate.set_param("p15", one_mib)
    assert aggregate_failure.value.context == {
        "maximum_utf8_bytes": 16 * 1024 * 1024,
        "parameter": "value",
        "source": "avui.data.CommandProvider.set_param",
    }
    assert len(aggregate.params) == 15


def test_real_command_runs_off_writer_through_manager_and_parser(
    executor_factory: Callable[[int], CommandExecutor],
) -> None:
    spec = CommandSpec(
        (
            sys.executable,
            "-c",
            "print('{\"a\":1}');print('{\"a\":2}')",
        ),
        parser=ParserSpec("jsonl"),
    )
    provider = CommandProvider(
        ProviderConfig("real", jitter=0.0),
        spec,
        executor=executor_factory(1),
    )
    _clock, application, manager, samples = _fixture(provider)
    _wait_until(application, lambda: bool(samples))
    assert samples[0].quality is SampleQuality.GOOD
    assert samples[0].value == [{"a": 1}, {"a": 2}]
    assert samples[0].metadata["records"] == 2
    assert manager.lookup("real") is provider
    assert provider.state.value == ProviderState.READY.value


def test_missing_parameter_follows_provider_failure_path_without_execution(
    executor_factory: Callable[[int], CommandExecutor],
) -> None:
    executed = False

    def execute(
        _spec: ExecSpec,
        _token: ProcessCancellation,
        _stdout: OutputChunkSink | None,
        _stderr: StderrLogSink | None,
    ) -> ExecResult:
        nonlocal executed
        executed = True
        return _result()

    provider = CommandProvider(
        ProviderConfig("missing", jitter=0.0),
        CommandSpec(("/fake", "{params.host}")),
        executor=executor_factory(1),
        execute=execute,
    )
    _clock, application, _manager, samples = _fixture(provider)
    _wait_until(application, lambda: bool(samples))
    assert not executed
    assert samples[0].quality is SampleQuality.ERROR
    assert samples[0].metadata["param_error"] is True
    assert provider.state is ProviderState.DEGRADED


def test_initial_delay_and_bounded_executor_rejection_are_real_provider_paths(
    executor_factory: Callable[[int], CommandExecutor],
) -> None:
    delayed_attempts = 0

    def delayed_execute(
        _spec: ExecSpec,
        _token: ProcessCancellation,
        _stdout: OutputChunkSink | None,
        _stderr: StderrLogSink | None,
    ) -> ExecResult:
        nonlocal delayed_attempts
        delayed_attempts += 1
        return _result()

    delayed = CommandProvider(
        ProviderConfig(
            "delayed",
            run_on_start=False,
            initial_delay_ms=100,
            jitter=0.0,
        ),
        CommandSpec(("/fake",)),
        executor=executor_factory(1),
        execute=delayed_execute,
    )
    clock, application, _manager, samples = _fixture(delayed)
    application.drain(4096)
    assert delayed_attempts == 0 and not samples
    clock.advance(99)
    application.drain(4096)
    assert delayed_attempts == 0
    clock.advance(1)
    _wait_until(application, lambda: delayed_attempts == 1 and bool(samples))

    saturated_executor = executor_factory(1)
    blocker = BlockingRuns(blocked_runs=1)
    occupied = saturated_executor.submit(
        CommandSpec(("/fake", "occupied")), execute=blocker.execute
    )
    assert occupied is not None
    deadline = time.monotonic() + 2
    while not blocker.started(1) and time.monotonic() < deadline:
        time.sleep(0.002)
    assert blocker.started(1)
    rejected = CommandProvider(
        ProviderConfig("rejected", jitter=0.0),
        CommandSpec(("/fake",)),
        executor=saturated_executor,
        execute=delayed_execute,
    )
    _clock, rejected_app, _manager, rejected_samples = _fixture(rejected)
    rejected_app.drain(4096)
    assert rejected.overlap_counters.executor_rejected == 1
    assert rejected_samples[0].quality is SampleQuality.ERROR
    assert "queue full" in rejected_samples[0].metadata["error"]
    blocker.release.set()


def test_rebinding_cancels_inflight_and_immediately_runs_new_argv(
    executor_factory: Callable[[int], CommandExecutor],
) -> None:
    runs = BlockingRuns(blocked_runs=1)
    provider = CommandProvider(
        ProviderConfig("rebind", interval_ms=60_000, jitter=0.0),
        CommandSpec(("/fake", "{params.q}")),
        executor=executor_factory(2),
        execute=runs.execute,
    )
    provider.set_param("q", "one")
    _clock, application, _manager, samples = _fixture(provider)
    _wait_until(application, lambda: runs.started(1))
    provider.set_param("q", "two")
    _wait_until(application, lambda: runs.started(2))
    _wait_until(application, lambda: bool(samples) and runs.cancelled == 1)
    assert runs.seen[:2] == [("/fake", "one"), ("/fake", "two")]
    assert runs.cancelled == 1
    assert samples[-1].value == [{"line": "two"}]
    assert provider.overlap_counters.rebinding_cancels == 1
    assert provider.overlap_counters.parallel_active == 0


def test_command_deadline_cancels_and_discards_late_completion(
    executor_factory: Callable[[int], CommandExecutor],
) -> None:
    runs = BlockingRuns(blocked_runs=1)
    provider = CommandProvider(
        ProviderConfig(
            "deadline",
            timeout_ms=50,
            retry=RetryConfig(base_ms=1_000, cap_ms=1_000),
            jitter=0.0,
        ),
        CommandSpec(("/fake",)),
        executor=executor_factory(1),
        execute=runs.execute,
    )
    clock, application, _manager, samples = _fixture(provider)
    _wait_until(application, lambda: runs.started(1))

    clock.advance(50)
    application.drain(4096)
    assert len(samples) == 1
    assert samples[0].quality is SampleQuality.ERROR
    assert samples[0].metadata["timeout"] is True
    assert provider.overlap_counters.timed_out == 1
    assert provider.overlap_counters.late_discarded == 1
    assert provider.overlap_counters.parallel_active == 0
    _wait_until(application, lambda: runs.cancelled == 1)
    assert len(samples) == 1


def test_command_evicted_completion_recovers_at_deadline(
    executor_factory: Callable[[int], CommandExecutor],
) -> None:
    runs = BlockingRuns(blocked_runs=1)
    executor = executor_factory(1)
    provider = CommandProvider(
        ProviderConfig(
            "evicted-completion",
            timeout_ms=50,
            retry=RetryConfig(base_ms=1_000, cap_ms=1_000),
            jitter=0.0,
        ),
        CommandSpec(("/fake",)),
        executor=executor,
        execute=runs.execute,
    )
    clock, application, _manager, samples = _fixture(provider)
    _wait_until(application, lambda: runs.started(1))

    capacity = lane_capacity(Lane.PROVIDER)
    for _ in range(capacity):
        application.queue.post(Message(Lane.PROVIDER, lambda: None))
    runs.release.set()
    deadline = time.monotonic() + 2
    while (
        application.queue.counters(Lane.PROVIDER).dropped == 0
        and time.monotonic() < deadline
    ):
        time.sleep(0.002)
    assert application.queue.counters(Lane.PROVIDER).dropped == 1

    for index in range(capacity):
        application.queue.post(
            Message(
                Lane.PROVIDER,
                lambda: None,
                coalesce_key=f"evict-command-{index}",
            )
        )
    clock.advance(50)
    application.drain(4096)
    assert len(samples) == 1
    assert samples[0].metadata["timeout"] is True
    assert provider.overlap_counters.timed_out == 1
    assert provider.overlap_counters.parallel_active == 0


def test_overlap_skip_and_queue_are_counted_and_bounded(
    executor_factory: Callable[[int], CommandExecutor],
) -> None:
    skip_runs = BlockingRuns(blocked_runs=1)
    skip = CommandProvider(
        ProviderConfig(
            "skip",
            interval_ms=100,
            interval_from_start=True,
            jitter=0.0,
            overlap=OverlapPolicy.SKIP,
        ),
        CommandSpec(("/fake", "skip")),
        executor=executor_factory(1),
        execute=skip_runs.execute,
    )
    skip_clock, skip_app, _manager, skip_samples = _fixture(skip)
    _wait_until(skip_app, lambda: skip_runs.started(1))
    skip_clock.advance(100)
    skip_app.drain(4096)
    assert skip.overlap_counters.skipped == 1
    assert skip_runs.started(1) and not skip_runs.started(2)
    skip_runs.release.set()
    _wait_until(skip_app, lambda: bool(skip_samples))

    queue_runs = BlockingRuns(blocked_runs=1)
    queued = CommandProvider(
        ProviderConfig(
            "queue",
            interval_ms=100,
            interval_from_start=True,
            jitter=0.0,
            overlap=OverlapPolicy.QUEUE,
        ),
        CommandSpec(("/fake", "queue")),
        executor=executor_factory(1),
        execute=queue_runs.execute,
    )
    queue_clock, queue_app, _manager, queue_samples = _fixture(queued)
    _wait_until(queue_app, lambda: queue_runs.started(1))
    queue_clock.advance(100)
    queue_app.drain(4096)
    queue_clock.advance(100)
    queue_app.drain(4096)
    assert queued.overlap_counters.queued == 1
    assert queued.overlap_counters.collapsed == 1
    queue_runs.release.set()
    _wait_until(queue_app, lambda: queue_runs.started(2))
    _wait_until(
        queue_app,
        lambda: bool(queue_samples) and queued.overlap_counters.parallel_active == 0,
    )
    assert queue_runs.started(2) and not queue_runs.started(3)


def test_overlap_parallel_cap_and_kill_policy_are_exact(
    executor_factory: Callable[[int], CommandExecutor],
) -> None:
    parallel_runs = BlockingRuns(blocked_runs=2)
    parallel = CommandProvider(
        ProviderConfig(
            "parallel",
            interval_ms=100,
            interval_from_start=True,
            jitter=0.0,
            overlap=OverlapPolicy.PARALLEL,
        ),
        CommandSpec(("/fake", "parallel"), max_parallel=2),
        executor=executor_factory(2),
        execute=parallel_runs.execute,
    )
    parallel_clock, parallel_app, _manager, parallel_samples = _fixture(parallel)
    _wait_until(parallel_app, lambda: parallel_runs.started(1))
    parallel_clock.advance(100)
    _wait_until(parallel_app, lambda: parallel_runs.started(2))
    assert parallel.overlap_counters.parallel_active == 2
    parallel_clock.advance(100)
    parallel_app.drain(4096)
    assert parallel.overlap_counters.skipped == 1
    parallel_runs.release.set()
    _wait_until(
        parallel_app,
        lambda: (
            bool(parallel_samples) and parallel.overlap_counters.parallel_active == 0
        ),
    )

    kill_runs = BlockingRuns(blocked_runs=1)
    kill = CommandProvider(
        ProviderConfig(
            "kill",
            interval_ms=100,
            interval_from_start=True,
            jitter=0.0,
            overlap=OverlapPolicy.KILL,
        ),
        CommandSpec(("/fake", "kill")),
        executor=executor_factory(2),
        execute=kill_runs.execute,
    )
    kill_clock, kill_app, _manager, kill_samples = _fixture(kill)
    _wait_until(kill_app, lambda: kill_runs.started(1))
    kill_clock.advance(100)
    _wait_until(kill_app, lambda: kill_runs.started(2))
    _wait_until(
        kill_app, lambda: bool(kill_samples) and kill_runs.cancelled == 1
    )
    assert kill.overlap_counters.killed_overlap == 1
    assert kill_runs.cancelled == 1
    assert kill.counters.failures == 0


def test_failure_backoff_and_manual_refresh_use_virtual_monotonic_time(
    executor_factory: Callable[[int], CommandExecutor],
) -> None:
    attempts = 0

    def execute(
        _spec: ExecSpec,
        _token: ProcessCancellation,
        _stdout: OutputChunkSink | None,
        _stderr: StderrLogSink | None,
    ) -> ExecResult:
        nonlocal attempts
        attempts += 1
        return _result("failed", code=2) if attempts == 1 else _result("recovered")

    provider = CommandProvider(
        ProviderConfig(
            "retry",
            jitter=0.0,
            retry=RetryConfig(base_ms=100, cap_ms=100),
        ),
        CommandSpec(("/fake",)),
        executor=executor_factory(1),
        execute=execute,
    )
    clock, application, _manager, samples = _fixture(provider)
    _wait_until(application, lambda: len(samples) == 1)
    assert provider.state is ProviderState.DEGRADED and attempts == 1
    clock.advance(99)
    application.drain(4096)
    assert attempts == 1
    clock.advance(1)
    _wait_until(application, lambda: attempts == 2 and len(samples) == 2)
    assert provider.state.value == ProviderState.READY.value
    assert samples[-1].value == [{"line": "recovered"}]

    refresh = provider.request_refresh()
    assert refresh.status is ProviderRefreshStatus.ACCEPTED
    _wait_until(application, lambda: attempts == 3)


def test_stop_cancels_tree_and_drops_late_completion_across_restart(
    executor_factory: Callable[[int], CommandExecutor],
) -> None:
    runs = BlockingRuns(blocked_runs=1)
    provider = CommandProvider(
        ProviderConfig("stop", jitter=0.0),
        CommandSpec(("/fake", "old")),
        executor=executor_factory(2),
        execute=runs.execute,
    )
    _clock, application, manager, samples = _fixture(provider)
    _wait_until(application, lambda: runs.started(1))
    manager.stop("stop")
    assert provider.state is ProviderState.STOPPED
    manager.start("stop")
    _wait_until(application, lambda: runs.started(2))
    _wait_until(application, lambda: bool(samples) and runs.cancelled == 1)
    assert runs.cancelled == 1
    assert len(samples) == 1
    assert provider.state.value == ProviderState.READY.value
