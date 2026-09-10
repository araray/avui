"""Lifecycle-managed pull command provider (AVUI-DAT-016..020)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from concurrent.futures import CancelledError
from dataclasses import dataclass, replace
import os
import threading
from types import MappingProxyType
from typing import cast

from avui.errors import (
    ArgumentError,
    ProviderError as StructuredProviderError,
)
from avui.i18n import Argument
from avui.runtime import BlockingWorkRejectedError, Lane, Message, PostResult
from avui.secrets import SecretProvider, SecretResolutionLimits

from .command import (
    CommandExecFn,
    CommandExecutor,
    CommandRunResult,
    CommandSpec,
    CommandTask,
    _validated_parameter_update,
    run_command,
    run_command_async,
)
from .messages import translate
from .execution import (
    ExecOutcome,
    ProcessCancellation,
    SandboxHookRegistry,
    StderrLogSink,
)
from .provider import (
    CoalesceMode,
    OverlapPolicy,
    PollResult,
    Provider,
    ProviderConfig,
    ProviderError,
    ProviderMode,
    ProviderRefreshResult,
    ProviderState,
)


ShellWarningSink = Callable[[str], None]
_MAX_U64 = 2**64 - 1
_MAX_U32 = 2**32 - 1


def _command_provider_argument(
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


@dataclass(frozen=True, slots=True)
class OverlapCounters:
    skipped: int = 0
    queued: int = 0
    collapsed: int = 0
    killed_overlap: int = 0
    rebinding_cancels: int = 0
    parallel_active: int = 0
    executor_rejected: int = 0
    queue_rejected: int = 0
    timed_out: int = 0
    late_discarded: int = 0

    def __post_init__(self) -> None:
        source = "avui.data.OverlapCounters"
        for name in (
            "skipped",
            "queued",
            "collapsed",
            "killed_overlap",
            "rebinding_cancels",
            "parallel_active",
            "executor_rejected",
            "queue_rejected",
            "timed_out",
            "late_discarded",
        ):
            value = getattr(self, name)
            maximum = _MAX_U32 if name == "parallel_active" else _MAX_U64
            if type(value) is not int or not 0 <= value <= maximum:
                raise _command_provider_argument(
                    f"command overlap {name} is outside its counter range",
                    name,
                    source,
                    context={"minimum": 0, "maximum": maximum},
                )

    def to_json(self) -> dict[str, int]:
        return {
            "skipped": self.skipped,
            "queued": self.queued,
            "collapsed": self.collapsed,
            "killed_overlap": self.killed_overlap,
            "rebinding_cancels": self.rebinding_cancels,
            "parallel_active": self.parallel_active,
            "executor_rejected": self.executor_rejected,
            "queue_rejected": self.queue_rejected,
            "timed_out": self.timed_out,
            "late_discarded": self.late_discarded,
        }


@dataclass(frozen=True, slots=True)
class _RunState:
    task: CommandTask | _AsyncCommandTask
    generation: int
    timeout_timer: int | asyncio.TimerHandle


@dataclass(frozen=True, slots=True)
class _AsyncCommandTask:
    future: asyncio.Task[CommandRunResult]
    cancellation: ProcessCancellation

    def cancel(self) -> None:
        self.cancellation.request()
        self.future.cancel()


_DEFAULT_EXECUTOR_LOCK = threading.Lock()
_DEFAULT_EXECUTOR: CommandExecutor | None = None


def default_command_executor() -> CommandExecutor:
    global _DEFAULT_EXECUTOR
    with _DEFAULT_EXECUTOR_LOCK:
        if _DEFAULT_EXECUTOR is None:
            _DEFAULT_EXECUTOR = CommandExecutor()
        return _DEFAULT_EXECUTOR


class CommandProvider(Provider):
    """Asynchronous scheduled command snapshots with exact overlap semantics."""

    def __init__(
        self,
        config: ProviderConfig,
        spec: CommandSpec,
        *,
        executor: CommandExecutor | None = None,
        execute: CommandExecFn | None = None,
        sandbox_hooks: SandboxHookRegistry | None = None,
        shell_warning: ShellWarningSink | None = None,
        secret_provider: SecretProvider | None = None,
        secret_limits: SecretResolutionLimits = SecretResolutionLimits(),
        stderr_log: StderrLogSink | None = None,
    ) -> None:
        source = "avui.data.CommandProvider"
        if not isinstance(config, ProviderConfig):
            raise _command_provider_argument(
                "command provider requires a ProviderConfig",
                "config",
                source,
            )
        if not isinstance(spec, CommandSpec):
            raise _command_provider_argument(
                "command provider requires a CommandSpec",
                "spec",
                source,
            )
        if executor is not None and not isinstance(executor, CommandExecutor):
            raise _command_provider_argument(
                "command provider executor has the wrong type",
                "executor",
                source,
            )
        if execute is not None and not callable(execute):
            raise _command_provider_argument(
                "command provider execution seam must be callable",
                "execute",
                source,
            )
        if sandbox_hooks is not None and not isinstance(
            sandbox_hooks, SandboxHookRegistry
        ):
            raise _command_provider_argument(
                "command provider sandbox registry has the wrong type",
                "sandbox_hooks",
                source,
            )
        if shell_warning is not None and not callable(shell_warning):
            raise _command_provider_argument(
                "command provider shell warning sink must be callable",
                "shell_warning",
                source,
            )
        if secret_provider is not None and not isinstance(
            secret_provider, SecretProvider
        ):
            raise _command_provider_argument(
                "command provider secret service has the wrong type",
                "secret_provider",
                source,
            )
        if not isinstance(secret_limits, SecretResolutionLimits):
            raise _command_provider_argument(
                "command provider secret limits have the wrong type",
                "secret_limits",
                source,
            )
        if stderr_log is not None and not callable(stderr_log):
            raise _command_provider_argument(
                "command provider stderr log sink must be callable",
                "stderr_log",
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
        if config.overlap is OverlapPolicy.PARALLEL and spec.max_parallel is None:
            raise ProviderError(
                ProviderState.CREATED,
                "configure parallel overlap without max_parallel",
                config.id,
                source=source,
            )
        super().__init__(
            replace(
                config,
                mode=ProviderMode.PULL,
                coalesce=CoalesceMode.LATEST_VALUE,
                default_merge="replace",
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
        self._params: dict[str, str] = {}
        self._overlap = OverlapCounters()
        self._counter_lock = threading.RLock()
        self._runs: dict[int, _RunState] = {}
        self._superseded_runs: set[int] = set()
        self._next_run_id = 1
        self._queued_run = False
        self._generation = 0
        self._loop_poll_timer: asyncio.TimerHandle | None = None
        self._completion_key = f"command-complete:{config.id}"
        if spec.shell and shell_warning is not None:
            try:
                shell_warning(config.id)
            except Exception as error:
                raise StructuredProviderError(
                    translate("data.command.shell_warning_failed"),
                    code="io.command_warning_failed",
                    context={"provider_id": config.id},
                    source=source,
                    remediation="Repair or remove the shell warning callback.",
                ) from error

    @property
    def command_spec(self) -> CommandSpec:
        return self._spec

    @property
    def params(self) -> Mapping[str, str]:
        return MappingProxyType(dict(self._params))

    @property
    def overlap_counters(self) -> OverlapCounters:
        with self._counter_lock:
            return self._overlap

    def supports_manual_refresh(self) -> bool:
        return True

    def self_scheduled(self) -> bool:
        return True

    def set_param(self, name: str, value: str) -> None:
        self._params = _validated_parameter_update(
            self._params,
            name,
            value,
            source="avui.data.CommandProvider.set_param",
            address=self.address or None,
        )
        if self._context is None:
            return
        current = tuple(
            (run_id, run)
            for run_id, run in self._runs.items()
            if run.generation == self._generation
        )
        if current:
            self._bump("rebinding_cancels")
            for run_id, run in current:
                self._superseded_runs.add(run_id)
                run.task.cancel()
        self._queued_run = False
        self._schedule_due(0, rebind=True)

    def on_start(self) -> None:
        self._generation += 1
        self._queued_run = False
        self._update_active_gauge()
        delay = 0 if self.config.run_on_start else self.config.initial_delay_ms
        self._schedule_due(delay)

    def on_stop(self) -> None:
        if self._loop_poll_timer is not None:
            self._cancel_loop_timer(self._loop_poll_timer)
            self._loop_poll_timer = None
        for run in tuple(self._runs.values()):
            run.task.cancel()
            self._cancel_run_timer(run.timeout_timer)
        discarded = len(self._runs)
        self._runs.clear()
        self._superseded_runs.clear()
        self._queued_run = False
        self._generation += 1
        with self._counter_lock:
            self._overlap = replace(
                self._overlap,
                parallel_active=0,
                late_discarded=self._overlap.late_discarded + discarded,
            )

    def request_refresh(self) -> ProviderRefreshResult:
        if self.state not in {
            ProviderState.READY,
            ProviderState.STALE,
            ProviderState.DEGRADED,
            ProviderState.FAILED,
        }:
            return ProviderRefreshResult.failed(
                translate(
                    "data.provider.refresh.invalid_state",
                    {
                        "provider": Argument.text(repr(self.id)),
                        "state": Argument.text(self.state.value),
                    },
                )
            )
        self._cancel_poll_timer()
        return self._run_due()

    def _schedule_due(self, delay_ms: int, *, rebind: bool = False) -> None:
        self._cancel_poll_timer()
        generation = self._generation

        def due() -> None:
            self._poll_timer = 0
            self._loop_poll_timer = None
            if generation != self._generation:
                return
            if rebind:
                self._run_rebind()
            else:
                self._run_due()

        context = self._context
        if context is not None and context._call_later is not None:
            self._loop_poll_timer = context._call_later(delay_ms / 1000, due)
        else:
            self._poll_timer = self.provider_scheduler.call_later(
                delay_ms, due, self.provider_scope
            )

    def _cancel_poll_timer(self) -> None:
        if self._loop_poll_timer is not None:
            self._cancel_loop_timer(self._loop_poll_timer)
            self._loop_poll_timer = None
        if self._poll_timer and self._context is not None:
            self.provider_scheduler.cancel(self._poll_timer)
            self._poll_timer = 0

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

    def _run_rebind(self) -> None:
        if self.state is ProviderState.FAILED:
            self.note_probe_entered()
        if self.state not in {
            ProviderState.READY,
            ProviderState.STALE,
            ProviderState.DEGRADED,
        }:
            return
        self._increment_counter("polls")
        self._start_run()

    def _run_due(self) -> ProviderRefreshResult:
        if self.state is ProviderState.FAILED:
            self.note_probe_entered()
        if self.state not in {
            ProviderState.READY,
            ProviderState.STALE,
            ProviderState.DEGRADED,
        }:
            return ProviderRefreshResult.failed(
                translate(
                    "data.provider.refresh.not_refreshable",
                    {"provider": Argument.text(repr(self.id))},
                )
            )
        self._increment_counter("polls")
        self._arm_periodic_from_start()
        active = self._current_runs()
        if active:
            policy = self.config.overlap
            if policy is OverlapPolicy.SKIP:
                self._bump("skipped")
                return ProviderRefreshResult.skipped(
                    translate(
                        "data.provider.refresh.skipped_overlap",
                        {"provider": Argument.text(repr(self.id))},
                    )
                )
            if policy is OverlapPolicy.QUEUE:
                if self._queued_run:
                    self._bump("collapsed")
                else:
                    self._queued_run = True
                    self._bump("queued")
                return ProviderRefreshResult.accepted(
                    translate(
                        "data.provider.refresh.queued_overlap",
                        {"provider": Argument.text(repr(self.id))},
                    )
                )
            if policy is OverlapPolicy.PARALLEL:
                assert self._spec.max_parallel is not None
                if len(active) >= self._spec.max_parallel:
                    self._bump("skipped")
                    return ProviderRefreshResult.skipped(
                        translate(
                            "data.provider.refresh.skipped_parallel_cap",
                            {"provider": Argument.text(repr(self.id))},
                        )
                    )
            elif policy is OverlapPolicy.KILL:
                for run_id, run in self._runs.items():
                    if run.generation != self._generation:
                        continue
                    self._superseded_runs.add(run_id)
                    run.task.cancel()
                    self._bump("killed_overlap")
        if self._start_run():
            return ProviderRefreshResult.accepted(
                translate(
                    "data.provider.refresh.accepted",
                    {"provider": Argument.text(repr(self.id))},
                )
            )
        return ProviderRefreshResult.failed(
            translate(
                "data.provider.refresh.rejected_executor",
                {"provider": Argument.text(repr(self.id))},
            )
        )

    def _start_run(self) -> bool:
        token = ProcessCancellation()
        context = self._context
        task: CommandTask | _AsyncCommandTask | None
        if (
            self._async_process
            and context is not None
            and context._spawn_task is not None
        ):
            coroutine = run_command_async(
                self._spec,
                dict(self._params),
                timeout_ms=self.config.timeout_ms,
                cancellation=token,
                secret_provider=self._secret_provider,
                secret_limits=self._secret_limits,
                sandbox_hooks=self._sandbox_hooks,
                stderr_log=self._stderr_log,
            )
            future = context._spawn_task(
                coroutine,
                f"avui-provider-command:{self.id}:{self._next_run_id}",
            )
            task = _AsyncCommandTask(future, token)
        elif (
            self._executor is None
            and context is not None
            and context._spawn_task is not None
            and context._run_blocking is not None
        ):
            params = dict(self._params)

            def work() -> CommandRunResult:
                return run_command(
                    self._spec,
                    params,
                    timeout_ms=self.config.timeout_ms,
                    cancellation=token,
                    secret_provider=self._secret_provider,
                    secret_limits=self._secret_limits,
                    sandbox_hooks=self._sandbox_hooks,
                    stderr_log=self._stderr_log,
                    execute=self._execute,
                )

            future = cast(
                asyncio.Task[CommandRunResult],
                context._spawn_task(
                    context._run_blocking(work),
                    f"avui-provider-command-worker:{self.id}:{self._next_run_id}",
                ),
            )
            task = _AsyncCommandTask(future, token)
        else:
            executor = self._executor or default_command_executor()
            task = executor.submit(
                self._spec,
                dict(self._params),
                timeout_ms=self.config.timeout_ms,
                cancellation=token,
                secret_provider=self._secret_provider,
                secret_limits=self._secret_limits,
                sandbox_hooks=self._sandbox_hooks,
                stderr_log=self._stderr_log,
                execute=self._execute,
            )
        if task is None:
            self._bump("executor_rejected")
            failure = PollResult.failure(
                "executor submission queue full (AVUI-RUN-040 bounded skip)"
            )
            self._deliver(failure)
            self._schedule_after_run(False)
            return False
        run_id = self._next_run_id
        self._next_run_id += 1
        timeout_timer = self._schedule_run_timer(
            self.config.timeout_ms,
            lambda: self._on_run_timeout(run_id),
        )
        self._runs[run_id] = _RunState(
            task, self._generation, timeout_timer
        )
        self._update_active_gauge()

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
        return True

    def _drain_completed_runs(self) -> None:
        ready = tuple(
            run_id
            for run_id, state in sorted(self._runs.items())
            if state.task.future.done()
        )
        completed = tuple(self._runs.pop(run_id) for run_id in ready)
        self._superseded_runs.difference_update(ready)
        self._update_active_gauge()
        for state in completed:
            self._cancel_run_timer(state.timeout_timer)
            try:
                result = state.task.future.result()
            except (CancelledError, asyncio.CancelledError):
                result = CommandRunResult(
                    PollResult(no_sample=True),
                    cancelled=True,
                    outcome=ExecOutcome.CANCELLED,
                )
            except BlockingWorkRejectedError:
                self._bump("executor_rejected")
                result = CommandRunResult(
                    PollResult.failure(
                        "executor submission queue full "
                        "(AVUI-RUN-040 bounded skip)"
                    ),
                    outcome=ExecOutcome.SPAWN_FAILED,
                )
            except BaseException:
                result = CommandRunResult(
                    PollResult.failure("command worker failed: internal"),
                    outcome=ExecOutcome.SPAWN_FAILED,
                )
            self._on_run_complete(state.generation, result)

    def _on_run_timeout(self, run_id: int) -> None:
        run = self._runs.pop(run_id, None)
        if run is None:
            return
        already_cancelled = run_id in self._superseded_runs
        self._superseded_runs.discard(run_id)
        run.task.cancel()
        self._update_active_gauge()
        self._bump("late_discarded")
        if already_cancelled:
            return
        self._bump("timed_out")
        failure = PollResult.failure(
            f"command timed out after {self.config.timeout_ms} ms"
        )
        failure.metadata["timeout"] = True
        self._deliver(failure)
        self._schedule_after_run(False)

    def _on_run_complete(self, generation: int, result: CommandRunResult) -> None:
        if generation != self._generation or self.state in {
            ProviderState.STOPPING,
            ProviderState.STOPPED,
        }:
            self._bump("late_discarded")
            return
        if result.cancelled:
            self._bump("late_discarded")
            return
        ok = result.poll.ok
        self._deliver(result.poll)
        self._schedule_after_run(ok)

    def _arm_periodic_from_start(self) -> None:
        if not self.config.interval_from_start or self.config.interval_ms is None:
            return
        self._schedule_due(self._jittered_interval_ms())

    def _schedule_after_run(self, ok: bool) -> None:
        if self._context is None or self.state in {
            ProviderState.STOPPING,
            ProviderState.STOPPED,
        }:
            return
        if self._queued_run:
            self._queued_run = False
            self._schedule_due(0)
            return
        if self.config.interval_ms is None and self.state not in {
            ProviderState.FAILED,
            ProviderState.DEGRADED,
        }:
            return
        if self.state is ProviderState.FAILED:
            delay = self.config.retry.cap_ms
        elif not ok:
            delay = self._backoff_delay_ms()
        elif self.config.interval_from_start:
            return
        else:
            delay = self._jittered_interval_ms()
        self._schedule_due(delay)

    def _current_runs(self) -> tuple[_RunState, ...]:
        return tuple(
            state
            for state in self._runs.values()
            if state.generation == self._generation
        )

    def _update_active_gauge(self) -> None:
        with self._counter_lock:
            self._overlap = replace(
                self._overlap, parallel_active=len(self._current_runs())
            )

    def _bump(self, name: str, amount: int = 1) -> None:
        with self._counter_lock:
            self._overlap = replace(
                self._overlap,
                **{name: getattr(self._overlap, name) + amount},
            )


__all__ = [
    "CommandProvider",
    "OverlapCounters",
    "ShellWarningSink",
    "default_command_executor",
]
