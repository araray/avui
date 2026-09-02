"""Provider lifecycle, polling, retry, and freshness scheduling."""

from __future__ import annotations

import asyncio
from abc import ABC
from collections.abc import Callable, Coroutine
from copy import deepcopy
from dataclasses import dataclass, field, replace
from enum import Enum
import math
from typing import Any

from avui.errors import ProviderError as StructuredProviderError
from avui.runtime import RuntimeQueue, Scheduler, Scope

from .sample import SampleError, _copy_exact_json


class ProviderState(str, Enum):
    CREATED = "CREATED"
    STARTING = "STARTING"
    READY = "READY"
    STALE = "STALE"
    DEGRADED = "DEGRADED"
    FAILED = "FAILED"
    STOPPING = "STOPPING"
    STOPPED = "STOPPED"

    @property
    def json_spelling(self) -> str:
        return self.value.lower()


_LEGAL_TRANSITIONS: dict[ProviderState, frozenset[ProviderState]] = {
    ProviderState.CREATED: frozenset({ProviderState.STARTING, ProviderState.STOPPING}),
    ProviderState.STARTING: frozenset(
        {ProviderState.READY, ProviderState.FAILED, ProviderState.STOPPING}
    ),
    ProviderState.READY: frozenset(
        {ProviderState.STALE, ProviderState.DEGRADED, ProviderState.STOPPING}
    ),
    ProviderState.STALE: frozenset(
        {ProviderState.READY, ProviderState.DEGRADED, ProviderState.STOPPING}
    ),
    ProviderState.DEGRADED: frozenset(
        {ProviderState.READY, ProviderState.FAILED, ProviderState.STOPPING}
    ),
    ProviderState.FAILED: frozenset(
        {ProviderState.DEGRADED, ProviderState.READY, ProviderState.STOPPING}
    ),
    ProviderState.STOPPING: frozenset({ProviderState.STOPPED}),
    ProviderState.STOPPED: frozenset({ProviderState.STARTING}),
}


def legal_provider_transition(source: ProviderState, target: ProviderState) -> bool:
    if not isinstance(source, ProviderState) or not isinstance(target, ProviderState):
        return False
    return target in _LEGAL_TRANSITIONS[source]


class ProviderReason:
    START = "start"
    RESTART = "restart"
    READY = "ready"
    INIT_ERROR = "init-error"
    STALE_AFTER = "stale-after"
    GOOD_SAMPLE = "good-sample"
    RECOVERABLE_FAILURE = "recoverable-failure"
    MAX_FAILURES = "max-failures"
    RECOVERY = "recovery"
    PROBE = "probe"
    PROBE_SUCCESS = "probe-success"
    STOP_REQUEST = "stop-request"
    SCOPE_CANCELLED = "scope-cancelled"
    TEARDOWN_COMPLETE = "teardown-complete"


class ProviderError(StructuredProviderError):
    """An invalid provider declaration, access, or lifecycle operation."""

    def __init__(
        self,
        current_state: ProviderState | str,
        operation: str,
        provider_id: str,
    ) -> None:
        state = (
            current_state.value
            if isinstance(current_state, ProviderState)
            else current_state
        )
        try:
            provider_context = provider_id.encode("utf-8").decode("utf-8")
        except UnicodeError:
            provider_context = "<invalid-unicode>"
        super().__init__(
            f"provider {provider_id!r}: cannot {operation} from state {state}",
            code="io.provider_invalid_state",
            retry_safe=False,
            context={
                "provider_id": provider_context,
                "current_state": state,
                "operation": operation,
            },
        )
        self.current_state = state
        self.operation = operation
        self.provider_id = provider_id


class ProviderMode(str, Enum):
    PULL = "pull"
    PUSH = "push"


class ProviderRefreshStatus(str, Enum):
    ACCEPTED = "accepted"
    SKIPPED = "skipped"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class ProviderRefreshResult:
    status: ProviderRefreshStatus
    message: str

    def __post_init__(self) -> None:
        if not isinstance(self.status, ProviderRefreshStatus):
            raise TypeError("provider refresh status must be typed")
        if not isinstance(self.message, str):
            raise TypeError("provider refresh message must be a string")

    @classmethod
    def accepted(cls, message: str) -> ProviderRefreshResult:
        return cls(ProviderRefreshStatus.ACCEPTED, message)

    @classmethod
    def skipped(cls, message: str) -> ProviderRefreshResult:
        return cls(ProviderRefreshStatus.SKIPPED, message)

    @classmethod
    def failed(cls, message: str) -> ProviderRefreshResult:
        return cls(ProviderRefreshStatus.FAILED, message)


class BackoffKind(str, Enum):
    EXPONENTIAL = "exponential"
    FIXED = "fixed"


class OverlapPolicy(str, Enum):
    SKIP = "skip"
    QUEUE = "queue"
    PARALLEL = "parallel"
    KILL = "kill"


class CoalesceMode(str, Enum):
    LATEST_VALUE = "latest-value"
    APPEND_CONCAT = "append-concat"
    NONE = "none"


_MAX_MS = 2**63 - 1


def _bounded_ms(value: int, name: str, *, allow_zero: bool) -> None:
    minimum = 0 if allow_zero else 1
    if type(value) is not int or not minimum <= value <= _MAX_MS:
        relation = "non-negative" if allow_zero else "positive"
        raise ValueError(f"provider {name} must be {relation} milliseconds")


@dataclass(frozen=True, slots=True)
class RetryConfig:
    max_failures: int = 3
    backoff: BackoffKind = BackoffKind.EXPONENTIAL
    base_ms: int = 1000
    cap_ms: int = 30000

    def __post_init__(self) -> None:
        if type(self.max_failures) is not int or self.max_failures <= 0:
            raise ValueError("provider retry.max_failures must be positive")
        if not isinstance(self.backoff, BackoffKind):
            raise TypeError("provider retry.backoff must be a BackoffKind")
        _bounded_ms(self.base_ms, "retry.base", allow_zero=False)
        _bounded_ms(self.cap_ms, "retry.cap", allow_zero=False)
        if self.base_ms > self.cap_ms:
            raise ValueError("provider retry.base must not exceed retry.cap")


@dataclass(frozen=True, slots=True)
class ProviderConfig:
    id: str
    mode: ProviderMode = ProviderMode.PULL
    interval_ms: int | None = None
    interval_from_start: bool = False
    initial_delay_ms: int = 0
    run_on_start: bool = True
    timeout_ms: int = 30000
    jitter: float = 0.10
    retry: RetryConfig = RetryConfig()
    stale_after_ms: int | None = None
    overlap: OverlapPolicy = OverlapPolicy.SKIP
    coalesce: CoalesceMode = CoalesceMode.LATEST_VALUE
    default_merge: str = "replace"

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id:
            raise ValueError("provider id must be a non-empty string")
        if not isinstance(self.mode, ProviderMode):
            raise TypeError("provider mode must be a ProviderMode")
        if self.interval_ms is not None:
            _bounded_ms(self.interval_ms, "interval", allow_zero=False)
        _bounded_ms(self.initial_delay_ms, "initial_delay", allow_zero=True)
        _bounded_ms(self.timeout_ms, "timeout", allow_zero=False)
        if type(self.interval_from_start) is not bool:
            raise TypeError("provider interval_from_start must be a boolean")
        if type(self.run_on_start) is not bool:
            raise TypeError("provider run_on_start must be a boolean")
        if type(self.jitter) not in {int, float} or not math.isfinite(
            float(self.jitter)
        ):
            raise ValueError("provider jitter must be finite")
        if not 0.0 <= float(self.jitter) <= 1.0:
            raise ValueError("provider jitter must be in [0, 1]")
        if not isinstance(self.retry, RetryConfig):
            raise TypeError("provider retry must be a RetryConfig")
        if self.stale_after_ms is not None:
            _bounded_ms(self.stale_after_ms, "stale_after", allow_zero=False)
        if not isinstance(self.overlap, OverlapPolicy):
            raise TypeError("provider overlap must be an OverlapPolicy")
        if not isinstance(self.coalesce, CoalesceMode):
            raise TypeError("provider coalesce must be a CoalesceMode")
        if self.default_merge not in {"replace", "append", "upsert"}:
            raise ValueError(
                "provider default_merge must be replace, append, or upsert"
            )


@dataclass(slots=True)
class PollResult:
    ok: bool = True
    value: Any = None
    replace: bool = True
    degraded: bool = False
    no_sample: bool = False
    error: str = ""
    exit_code: int | None = None
    duration_ms: int | None = None
    malformed: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self._normalize()

    def _normalize(self) -> None:
        for name in ("ok", "replace", "degraded", "no_sample"):
            if type(getattr(self, name)) is not bool:
                raise TypeError(f"poll result {name} must be a boolean")
        if not isinstance(self.error, str):
            raise TypeError("poll result error must be a string")
        if self.exit_code is not None and type(self.exit_code) is not int:
            raise TypeError("poll result exit_code must be an integer or None")
        if self.duration_ms is not None:
            _bounded_ms(self.duration_ms, "duration", allow_zero=True)
        if type(self.malformed) is not int or self.malformed < 0:
            raise ValueError("poll result malformed count must be non-negative")
        if type(self.metadata) is not dict:
            raise TypeError("poll result metadata must be an object")
        self._normalize_payload()

    def _normalize_payload(self) -> None:
        self.value = _copy_exact_json(self.value, "$.value")
        self.metadata = _copy_exact_json(self.metadata, "$.metadata")

    @classmethod
    def good(cls, value: Any, replace: bool = True) -> PollResult:
        return cls(value=value, replace=replace)

    @classmethod
    def failure(cls, error: str) -> PollResult:
        return cls(ok=False, error=error)


@dataclass(frozen=True, slots=True)
class ProviderCounters:
    samples: int = 0
    dropped: int = 0
    malformed: int = 0
    failures: int = 0
    restarts: int = 0
    probes: int = 0
    polls: int = 0
    consecutive_failures: int = 0

    def to_json(self) -> dict[str, int]:
        return {
            "samples": self.samples,
            "dropped": self.dropped,
            "malformed": self.malformed,
            "failures": self.failures,
            "restarts": self.restarts,
            "probes": self.probes,
            "polls": self.polls,
            "consecutive_failures": self.consecutive_failures,
        }


@dataclass(frozen=True, slots=True)
class ProviderStateChange:
    from_state: ProviderState
    to_state: ProviderState
    reason: str
    error_digest: str = ""
    restart_count: int = 0


StateChangeSink = Callable[["Provider", ProviderStateChange], None]
DeliverySink = Callable[["Provider", PollResult], None]


@dataclass(frozen=True, slots=True)
class ProviderContext:
    scheduler: Scheduler
    queue: RuntimeQueue
    scope: Scope
    uniform: Callable[[], float]
    on_state_change: StateChangeSink
    on_deliver: DeliverySink
    wall_now: Callable[[], int] | None = None
    _spawn_task: (
        Callable[[Coroutine[Any, Any, Any], str], asyncio.Task[Any]] | None
    ) = field(default=None, init=False, repr=False, compare=False)
    _call_later: (
        Callable[[float, Callable[[], None]], asyncio.TimerHandle] | None
    ) = field(default=None, init=False, repr=False, compare=False)
    _cancel_timer: Callable[[asyncio.TimerHandle], None] | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _run_blocking: (
        Callable[[Callable[[], Any]], Coroutine[Any, Any, Any]] | None
    ) = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not isinstance(self.scheduler, Scheduler):
            raise TypeError("provider context scheduler must be a Scheduler")
        if not isinstance(self.queue, RuntimeQueue):
            raise TypeError("provider context queue must be a RuntimeQueue")
        if not isinstance(self.scope, Scope):
            raise TypeError("provider context scope must be a Scope")
        for name in ("uniform", "on_state_change", "on_deliver"):
            if not callable(getattr(self, name)):
                raise TypeError(f"provider context {name} must be callable")
        if self.wall_now is not None and not callable(self.wall_now):
            raise TypeError("provider context wall_now must be callable or None")

    def _install_async_services(
        self,
        spawner: Callable[[Coroutine[Any, Any, Any], str], asyncio.Task[Any]],
        call_later: Callable[[float, Callable[[], None]], asyncio.TimerHandle],
        cancel_timer: Callable[[asyncio.TimerHandle], None],
        run_blocking: (
            Callable[[Callable[[], Any]], Coroutine[Any, Any, Any]] | None
        ) = None,
    ) -> None:
        if not callable(spawner):
            raise TypeError("provider context task spawner must be callable")
        if not callable(call_later):
            raise TypeError("provider context timer service must be callable")
        if not callable(cancel_timer):
            raise TypeError("provider context timer canceller must be callable")
        if run_blocking is not None and not callable(run_blocking):
            raise TypeError("provider context blocking runner must be callable or None")
        object.__setattr__(self, "_spawn_task", spawner)
        object.__setattr__(self, "_call_later", call_later)
        object.__setattr__(self, "_cancel_timer", cancel_timer)
        object.__setattr__(self, "_run_blocking", run_blocking)


class Provider(ABC):
    """One lifecycle-managed source; acquisition never mutates UI directly."""

    def __init__(self, config: ProviderConfig) -> None:
        if not isinstance(config, ProviderConfig):
            raise TypeError("provider requires a ProviderConfig")
        self._config = config
        self._id_generated = False
        self._address = ""
        self._state = ProviderState.CREATED
        self._counters = ProviderCounters()
        self._sequence = 0
        self._last_good_value: Any = None
        self._last_good_timestamp_ms = 0
        self._has_good_sample = False
        self._context: ProviderContext | None = None
        self._last_poll_start_ms = 0
        self._poll_timer = 0
        self._stale_timer = 0
        self._flow_paused = False
        self._stop_in_progress = False

    @property
    def id(self) -> str:
        return self._config.id

    @property
    def id_is_generated(self) -> bool:
        """Whether the provider is awaiting an application-scoped stable ID."""

        return self._id_generated

    def _mark_id_generated(self) -> None:
        if self._state is not ProviderState.CREATED or self._address:
            raise ProviderError(self._state, "mark assigned id as generated", self.id)
        self._id_generated = True

    def _claim_id(self, identifier: str) -> None:
        """Claim an anonymous code provider before manager registration."""

        if not isinstance(identifier, str) or not identifier:
            raise ValueError("provider claimed id must be non-empty text")
        if self._state is not ProviderState.CREATED or self._address:
            raise ProviderError(self._state, "replace registered id", self.id)
        if not self._id_generated:
            if identifier != self.id:
                raise ProviderError(
                    self._state,
                    f"claim configured id as {identifier!r}",
                    self.id,
                )
            return
        previous = self.id
        self._config = replace(self._config, id=identifier)
        self._id_generated = False
        self._on_id_claimed(previous, identifier)

    def _on_id_claimed(self, previous: str, identifier: str) -> None:
        """Let a concrete provider update identity-derived private keys."""

        del previous, identifier

    @property
    def address(self) -> str:
        return self._address

    def _set_address(self, address: str) -> None:
        if self._address:
            raise ProviderError(self._state, "replace assigned address", self.id)
        self._address = address

    @property
    def state(self) -> ProviderState:
        return self._state

    @property
    def mode(self) -> ProviderMode:
        return self._config.mode

    @property
    def config(self) -> ProviderConfig:
        return self._config

    @property
    def counters(self) -> ProviderCounters:
        return self._counters

    @property
    def has_good_sample(self) -> bool:
        return self._has_good_sample

    @property
    def last_good_value(self) -> Any:
        if not self._has_good_sample:
            raise ProviderError(self._state, "read absent last-good value", self.id)
        return deepcopy(self._last_good_value)

    @property
    def last_good_timestamp_ms(self) -> int:
        return self._last_good_timestamp_ms if self._has_good_sample else 0

    def _increment_counter(self, name: str, amount: int = 1) -> None:
        self._counters = replace(
            self._counters,
            **{name: getattr(self._counters, name) + amount},
        )

    def _next_sequence(self) -> int:
        self._sequence += 1
        return self._sequence

    def _inject_sequence_gap(self, count: int) -> None:
        if type(count) is not int or count < 0:
            raise ValueError("provider sequence gap must be non-negative")
        self._sequence += count

    def _note_sample_posted(self) -> None:
        self._increment_counter("samples")

    def _note_dropped_post(self) -> None:
        self._increment_counter("dropped")

    def can_transition(self, target: ProviderState) -> bool:
        return legal_provider_transition(self._state, target)

    def _transition(
        self,
        target: ProviderState,
        reason: str,
        error_digest: str = "",
    ) -> None:
        if not self.can_transition(target):
            raise ProviderError(
                self._state,
                f"transition to {target.value} (reason: {reason})",
                self.id,
            )
        change = ProviderStateChange(
            self._state,
            target,
            reason,
            error_digest,
            self._counters.restarts,
        )
        self._state = target
        context = self._context
        if context is not None:
            context.on_state_change(self, change)

    def start(self, context: ProviderContext) -> None:
        if not isinstance(context, ProviderContext):
            raise TypeError("provider start requires a ProviderContext")
        if self._state not in {ProviderState.CREATED, ProviderState.STOPPED}:
            raise ProviderError(self._state, "start", self.id)
        restarting = self._state is ProviderState.STOPPED
        self._context = context
        self._flow_paused = False
        if restarting:
            self._increment_counter("restarts")
            self._counters = replace(self._counters, consecutive_failures=0)
            self._transition(ProviderState.STARTING, ProviderReason.RESTART)
        else:
            self._transition(ProviderState.STARTING, ProviderReason.START)

        context.scope.on_cleanup(self._stop_from_scope)
        try:
            self.on_start()
        except Exception as error:
            self.start_failed(str(error))
            return
        if self._state is ProviderState.STARTING:
            self.mark_ready()
        if (
            self._state is ProviderState.READY
            and self.mode is ProviderMode.PULL
            and not self.self_scheduled()
        ):
            self._schedule_initial_poll()

    def _stop_from_scope(self) -> None:
        self._stop_impl(ProviderReason.SCOPE_CANCELLED)

    def stop(self, reason: str = ProviderReason.STOP_REQUEST) -> None:
        if not isinstance(reason, str):
            raise TypeError("provider stop reason must be a string")
        self._stop_impl(reason)

    def _stop_impl(self, reason: str) -> None:
        if self._state is ProviderState.STOPPED or self._stop_in_progress:
            return
        self._stop_in_progress = True
        errors: list[BaseException] = []
        try:
            if self._state is not ProviderState.STOPPING:
                try:
                    self._transition(ProviderState.STOPPING, reason)
                except BaseException as error:
                    errors.append(error)
            try:
                self._cancel_timers()
            except BaseException as error:
                errors.append(error)
            context = self._context
            if context is not None:
                try:
                    context.scope.cancel()
                except BaseException as error:
                    errors.append(error)
            try:
                self.on_stop()
            except BaseException as error:
                errors.append(error)
            self._flow_paused = False
            try:
                self._transition(
                    ProviderState.STOPPED, ProviderReason.TEARDOWN_COMPLETE
                )
            except BaseException as error:
                errors.append(error)
            self._context = None
        finally:
            self._stop_in_progress = False
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("provider stop failed", errors)

    def supports_manual_refresh(self) -> bool:
        return self.mode is ProviderMode.PULL and not self.self_scheduled()

    def request_refresh(self) -> ProviderRefreshResult:
        if not self.supports_manual_refresh():
            return ProviderRefreshResult.failed(
                f"provider {self.id!r} is not manually refreshable"
            )
        if self._flow_paused:
            return ProviderRefreshResult.skipped(
                f"provider {self.id!r} is flow-controlled"
            )
        if self._state not in {
            ProviderState.READY,
            ProviderState.STALE,
            ProviderState.DEGRADED,
            ProviderState.FAILED,
        }:
            return ProviderRefreshResult.failed(
                f"provider {self.id!r} cannot refresh from state {self._state.value}"
            )
        if self._poll_timer and self._context is not None:
            self._context.scheduler.cancel(self._poll_timer)
            self._poll_timer = 0
        return self._execute_poll()

    def supports_flow_control(self) -> bool:
        return self.mode is ProviderMode.PULL and not self.self_scheduled()

    @property
    def flow_paused(self) -> bool:
        return self._flow_paused

    def pause_flow(self) -> bool:
        if not self.supports_flow_control():
            return False
        if self._flow_paused:
            return True
        if self._state in {ProviderState.STOPPING, ProviderState.STOPPED}:
            return False
        self._flow_paused = True
        context = self._context
        if self._poll_timer and context is not None:
            context.scheduler.cancel(self._poll_timer)
            self._poll_timer = 0
        self.on_flow_paused()
        return True

    def resume_flow(self) -> bool:
        if not self.supports_flow_control() or not self._flow_paused:
            return False
        self._flow_paused = False
        self.on_flow_resumed()
        if (
            self.mode is ProviderMode.PULL
            and not self.self_scheduled()
            and self._config.interval_ms is not None
            and self._context is not None
            and self._state not in {ProviderState.STOPPING, ProviderState.STOPPED}
        ):
            self._schedule_next_poll()
        return True

    def poll(self) -> PollResult:
        raise ProviderError(self._state, "poll (not a pull provider)", self.id)

    def mark_ready(self) -> None:
        self._transition(ProviderState.READY, ProviderReason.READY)

    def start_failed(self, error_digest: str) -> None:
        self._transition(ProviderState.FAILED, ProviderReason.INIT_ERROR, error_digest)

    def note_stale(self) -> None:
        if not self._has_good_sample:
            raise ProviderError(
                self._state, "go stale without a last-good value", self.id
            )
        self._transition(ProviderState.STALE, ProviderReason.STALE_AFTER)

    def note_failure(self, error_digest: str) -> None:
        self._increment_counter("failures")
        self._increment_counter("consecutive_failures")
        if self._state in {ProviderState.READY, ProviderState.STALE}:
            self._transition(
                ProviderState.DEGRADED,
                ProviderReason.RECOVERABLE_FAILURE,
                error_digest,
            )
        if (
            self._state is ProviderState.DEGRADED
            and self._counters.consecutive_failures >= self._config.retry.max_failures
        ):
            self._transition(
                ProviderState.FAILED,
                ProviderReason.MAX_FAILURES,
                error_digest,
            )

    def note_probe_entered(self) -> None:
        self._increment_counter("probes")
        self._transition(ProviderState.DEGRADED, ProviderReason.PROBE)

    def on_start(self) -> None:
        return None

    def on_stop(self) -> None:
        return None

    def on_flow_paused(self) -> None:
        return None

    def on_flow_resumed(self) -> None:
        return None

    def self_scheduled(self) -> bool:
        return False

    @property
    def now_ms(self) -> int:
        return 0 if self._context is None else self._context.scheduler.now_ms

    @property
    def provider_scope(self) -> Scope:
        if self._context is None:
            raise ProviderError(self._state, "access inactive scope", self.id)
        return self._context.scope

    @property
    def provider_scheduler(self) -> Scheduler:
        if self._context is None:
            raise ProviderError(self._state, "access inactive scheduler", self.id)
        return self._context.scheduler

    def _deliver(self, result: PollResult) -> None:
        if not isinstance(result, PollResult):
            raise TypeError("provider delivery requires a PollResult")
        if self._state in {ProviderState.STOPPING, ProviderState.STOPPED}:
            self._note_dropped_post()
            return
        try:
            # PollResult is intentionally mutable so concrete providers can
            # attach run facts. Revalidate after those mutations and before
            # last-good bookkeeping or manager fan-out.
            result._normalize()
        except (SampleError, TypeError, ValueError) as error:
            result = PollResult.failure(str(error))
        silent = result.no_sample
        self._handle_outcome(result)
        context = self._context
        if not silent and context is not None:
            context.on_deliver(self, result)

    def _handle_outcome(self, result: PollResult) -> None:
        if result.malformed:
            self._increment_counter("malformed", result.malformed)
        if result.no_sample:
            self._counters = replace(self._counters, consecutive_failures=0)
            if self._state is ProviderState.DEGRADED:
                self._transition(ProviderState.READY, ProviderReason.RECOVERY)
            elif self._state is ProviderState.FAILED:
                self._transition(ProviderState.READY, ProviderReason.PROBE_SUCCESS)
            return
        if result.ok and not result.degraded:
            self._counters = replace(self._counters, consecutive_failures=0)
            self._last_good_value = deepcopy(result.value)
            self._last_good_timestamp_ms = self.now_ms
            self._has_good_sample = True
            if self._state is ProviderState.STALE:
                self._transition(ProviderState.READY, ProviderReason.GOOD_SAMPLE)
            elif self._state is ProviderState.DEGRADED:
                self._transition(ProviderState.READY, ProviderReason.RECOVERY)
            elif self._state is ProviderState.FAILED:
                self._transition(ProviderState.READY, ProviderReason.PROBE_SUCCESS)
            self._arm_stale_timer()
        elif result.ok and result.degraded:
            if self._state in {ProviderState.READY, ProviderState.STALE}:
                self._transition(
                    ProviderState.DEGRADED,
                    ProviderReason.RECOVERABLE_FAILURE,
                    result.error or "partial data",
                )
        else:
            self.note_failure(result.error or "unspecified failure")

    def _cancel_timers(self) -> None:
        context = self._context
        if context is None:
            return
        if self._poll_timer:
            context.scheduler.cancel(self._poll_timer)
            self._poll_timer = 0
        if self._stale_timer:
            context.scheduler.cancel(self._stale_timer)
            self._stale_timer = 0

    def _schedule_initial_poll(self) -> None:
        context = self._context
        if self.mode is not ProviderMode.PULL or context is None or self._flow_paused:
            return
        delay = 0 if self._config.run_on_start else self._config.initial_delay_ms

        def poll_once() -> None:
            self._execute_poll()

        self._poll_timer = context.scheduler.call_later(delay, poll_once, context.scope)

    def _schedule_next_poll(self) -> None:
        context = self._context
        if self._flow_paused or self._config.interval_ms is None or context is None:
            return
        base = (
            self._last_poll_start_ms
            if self._config.interval_from_start
            else self.now_ms
        )

        def poll_once() -> None:
            self._execute_poll()

        self._poll_timer = context.scheduler.call_at(
            base + self._jittered_interval_ms(), poll_once, context.scope
        )

    def _schedule_retry_or_probe(self) -> None:
        context = self._context
        if self._flow_paused or context is None:
            return
        delay = (
            self._config.retry.cap_ms
            if self._state is ProviderState.FAILED
            else self._backoff_delay_ms()
        )

        def poll_once() -> None:
            self._execute_poll()

        self._poll_timer = context.scheduler.call_later(delay, poll_once, context.scope)

    def _execute_poll(self) -> ProviderRefreshResult:
        self._poll_timer = 0
        if self._flow_paused:
            return ProviderRefreshResult.skipped(
                f"provider {self.id!r} is flow-controlled"
            )
        if self._state is ProviderState.FAILED:
            self.note_probe_entered()
        if self._state not in {
            ProviderState.READY,
            ProviderState.STALE,
            ProviderState.DEGRADED,
        }:
            return ProviderRefreshResult.failed(
                f"provider {self.id!r} is not in a refreshable state"
            )
        self._increment_counter("polls")
        self._last_poll_start_ms = self.now_ms
        try:
            result = self.poll()
            if not isinstance(result, PollResult):
                raise TypeError("poll returned a non-PollResult value")
        except Exception as error:
            result = PollResult.failure(str(error) or type(error).__name__)
        result.duration_ms = self.now_ms - self._last_poll_start_ms
        ok = result.ok
        degraded = result.degraded
        no_sample = result.no_sample
        error_message = result.error
        self._deliver(result)
        if self._state is ProviderState.FAILED or not ok:
            self._schedule_retry_or_probe()
        else:
            self._schedule_next_poll()
        if not ok:
            return ProviderRefreshResult.failed(
                error_message or f"provider {self.id!r} refresh failed"
            )
        if degraded:
            return ProviderRefreshResult.failed(
                error_message or f"provider {self.id!r} refresh returned degraded data"
            )
        return ProviderRefreshResult.accepted(
            f"provider {self.id!r} refreshed without a new sample"
            if no_sample
            else f"provider {self.id!r} refreshed"
        )

    def _arm_stale_timer(self) -> None:
        context = self._context
        window = self._config.stale_after_ms
        if context is None or window is None:
            return
        if self._stale_timer:
            context.scheduler.cancel(self._stale_timer)
        if self._last_good_timestamp_ms > _MAX_MS - window - 1:
            return
        deadline = self._last_good_timestamp_ms + window + 1

        def stale_if_due() -> None:
            self._stale_timer = 0
            if (
                self._state is ProviderState.READY
                and self._has_good_sample
                and self.now_ms > self._last_good_timestamp_ms + window
            ):
                self.note_stale()

        self._stale_timer = context.scheduler.call_at(
            deadline, stale_if_due, context.scope
        )

    def _jittered_interval_ms(self) -> int:
        interval = self._config.interval_ms or self._config.retry.base_ms
        context = self._context
        if self._config.jitter <= 0.0 or context is None:
            return interval
        uniform = context.uniform()
        if type(uniform) not in {int, float} or not 0.0 <= uniform <= 1.0:
            raise ProviderError(self._state, "sample invalid jitter source", self.id)
        factor = 1.0 + self._config.jitter * (2.0 * uniform - 1.0)
        return max(1, math.floor(interval * factor + 0.5))

    def _backoff_delay_ms(self) -> int:
        retry = self._config.retry
        if retry.backoff is BackoffKind.FIXED:
            return retry.base_ms
        delay = retry.base_ms
        for _ in range(1, self._counters.consecutive_failures):
            if delay > retry.cap_ms // 2:
                return retry.cap_ms
            delay *= 2
        return min(delay, retry.cap_ms)


__all__ = [
    "BackoffKind",
    "CoalesceMode",
    "OverlapPolicy",
    "PollResult",
    "Provider",
    "ProviderConfig",
    "ProviderContext",
    "ProviderCounters",
    "ProviderError",
    "ProviderMode",
    "ProviderReason",
    "ProviderRefreshResult",
    "ProviderRefreshStatus",
    "ProviderState",
    "ProviderStateChange",
    "RetryConfig",
    "legal_provider_transition",
]
