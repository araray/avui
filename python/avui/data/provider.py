"""Provider lifecycle, polling, retry, and freshness scheduling."""

from __future__ import annotations

import asyncio
from abc import ABC
from collections.abc import Callable, Coroutine, Mapping
from copy import deepcopy
from dataclasses import dataclass, field, replace
from enum import Enum
import math
from typing import Any

from avui.errors import ArgumentError, ProviderError as StructuredProviderError
from avui.i18n import Argument
from avui.runtime import RuntimeQueue, Scheduler, Scope

from .messages import translate
from .sample import SampleError, _copy_exact_json, valid_provider_address


def _provider_argument(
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


def _provider_text(
    value: object,
    parameter: str,
    source: str,
    *,
    allow_empty: bool = False,
    address: str | None = None,
    context: Mapping[str, object] | None = None,
) -> str:
    if not isinstance(value, str) or (not allow_empty and not value) or "\x00" in value:
        qualifier = "NUL-free text" if allow_empty else "non-empty NUL-free text"
        raise _provider_argument(
            f"provider {parameter} must be {qualifier}",
            parameter,
            source,
            address=address,
            context=context,
        )
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as error:
        raise _provider_argument(
            f"provider {parameter} must contain valid UTF-8 text",
            parameter,
            source,
            address=address,
            context=context,
        ) from error
    return value


def _safe_context_text(value: str, name: str) -> dict[str, object]:
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError:
        return {name: f"<invalid Unicode: {len(value)} characters>"}
    if len(encoded) <= 1024 and "\x00" not in value:
        return {name: value}
    return {name: f"<{len(encoded)} UTF-8 bytes>"}


def _safe_failure_digest(error: BaseException) -> str:
    try:
        selected = str(error) or type(error).__name__
        encoded = selected.replace("\x00", "?").encode("utf-8")
    except BaseException:
        return "provider callback failed: internal"
    if len(encoded) <= 4096:
        return encoded.decode("utf-8")
    return encoded[:4096].decode("utf-8", errors="ignore") + "…"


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
        *,
        address: str | None = None,
        source: str | None = None,
    ) -> None:
        if not isinstance(current_state, (ProviderState, str)):
            raise _provider_argument(
                "provider current state must be a ProviderState or string",
                "current_state",
                "avui.data.ProviderError",
            )
        state = (
            current_state.value
            if isinstance(current_state, ProviderState)
            else current_state
        )
        state = _provider_text(
            state,
            "current_state",
            "avui.data.ProviderError",
        )
        operation = _provider_text(
            operation,
            "operation",
            "avui.data.ProviderError",
        )
        if not isinstance(provider_id, str) or not provider_id:
            raise _provider_argument(
                "provider provider_id must be non-empty text",
                "provider_id",
                "avui.data.ProviderError",
            )
        state_context = _safe_context_text(state, "current_state")
        operation_context = _safe_context_text(operation, "operation")
        provider_context = _safe_context_text(provider_id, "provider_id")
        display_state = str(next(iter(state_context.values())))
        display_operation = str(next(iter(operation_context.values())))
        display_provider = str(next(iter(provider_context.values())))
        super().__init__(
            translate(
                "data.provider.invalid_state",
                {
                    "provider": Argument.text(repr(display_provider)),
                    "operation": Argument.text(display_operation),
                    "state": Argument.text(display_state),
                },
            ),
            code="io.provider_invalid_state",
            retry_safe=False,
            context={
                **provider_context,
                **state_context,
                **operation_context,
            },
            address=address,
            source=source,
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
            raise _provider_argument(
                "provider refresh status must be typed",
                "status",
                "avui.data.ProviderRefreshResult",
            )
        _provider_text(
            self.message,
            "message",
            "avui.data.ProviderRefreshResult",
            allow_empty=True,
        )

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
_MAX_U64 = 2**64 - 1


def _bounded_ms(
    value: int,
    name: str,
    *,
    parameter: str,
    source: str,
    allow_zero: bool,
) -> None:
    minimum = 0 if allow_zero else 1
    if type(value) is not int or not minimum <= value <= _MAX_MS:
        relation = "non-negative" if allow_zero else "positive"
        raise _provider_argument(
            f"provider {name} must be {relation} milliseconds",
            parameter,
            source,
            context={"minimum": minimum, "maximum": _MAX_MS},
        )


@dataclass(frozen=True, slots=True)
class RetryConfig:
    max_failures: int = 3
    backoff: BackoffKind = BackoffKind.EXPONENTIAL
    base_ms: int = 1000
    cap_ms: int = 30000

    def __post_init__(self) -> None:
        source = "avui.data.RetryConfig"
        if type(self.max_failures) is not int or self.max_failures <= 0:
            raise _provider_argument(
                "provider retry.max_failures must be positive",
                "max_failures",
                source,
                context={"minimum": 1},
            )
        if not isinstance(self.backoff, BackoffKind):
            raise _provider_argument(
                "provider retry.backoff must be a BackoffKind",
                "backoff",
                source,
            )
        _bounded_ms(
            self.base_ms,
            "retry.base",
            parameter="base_ms",
            source=source,
            allow_zero=False,
        )
        _bounded_ms(
            self.cap_ms,
            "retry.cap",
            parameter="cap_ms",
            source=source,
            allow_zero=False,
        )
        if self.base_ms > self.cap_ms:
            raise _provider_argument(
                "provider retry.base must not exceed retry.cap",
                "base_ms/cap_ms",
                source,
                context={"base_ms": self.base_ms, "cap_ms": self.cap_ms},
            )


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
        source = "avui.data.ProviderConfig"
        _provider_text(self.id, "id", source)
        if not isinstance(self.mode, ProviderMode):
            raise _provider_argument(
                "provider mode must be a ProviderMode",
                "mode",
                source,
            )
        if self.interval_ms is not None:
            _bounded_ms(
                self.interval_ms,
                "interval",
                parameter="interval_ms",
                source=source,
                allow_zero=False,
            )
        _bounded_ms(
            self.initial_delay_ms,
            "initial_delay",
            parameter="initial_delay_ms",
            source=source,
            allow_zero=True,
        )
        _bounded_ms(
            self.timeout_ms,
            "timeout",
            parameter="timeout_ms",
            source=source,
            allow_zero=False,
        )
        if type(self.interval_from_start) is not bool:
            raise _provider_argument(
                "provider interval_from_start must be a boolean",
                "interval_from_start",
                source,
            )
        if type(self.run_on_start) is not bool:
            raise _provider_argument(
                "provider run_on_start must be a boolean",
                "run_on_start",
                source,
            )
        if type(self.jitter) not in {int, float} or not math.isfinite(
            float(self.jitter)
        ):
            raise _provider_argument(
                "provider jitter must be finite",
                "jitter",
                source,
            )
        if not 0.0 <= float(self.jitter) <= 1.0:
            raise _provider_argument(
                "provider jitter must be in [0, 1]",
                "jitter",
                source,
                context={"minimum": 0.0, "maximum": 1.0},
            )
        if not isinstance(self.retry, RetryConfig):
            raise _provider_argument(
                "provider retry must be a RetryConfig",
                "retry",
                source,
            )
        if self.stale_after_ms is not None:
            _bounded_ms(
                self.stale_after_ms,
                "stale_after",
                parameter="stale_after_ms",
                source=source,
                allow_zero=False,
            )
        if not isinstance(self.overlap, OverlapPolicy):
            raise _provider_argument(
                "provider overlap must be an OverlapPolicy",
                "overlap",
                source,
            )
        if not isinstance(self.coalesce, CoalesceMode):
            raise _provider_argument(
                "provider coalesce must be a CoalesceMode",
                "coalesce",
                source,
            )
        if not isinstance(self.default_merge, str) or self.default_merge not in {
            "replace",
            "append",
            "upsert",
        }:
            raise _provider_argument(
                "provider default_merge must be replace, append, or upsert",
                "default_merge",
                source,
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
        source = "avui.data.PollResult"
        for name in ("ok", "replace", "degraded", "no_sample"):
            if type(getattr(self, name)) is not bool:
                raise _provider_argument(
                    f"poll result {name} must be a boolean",
                    name,
                    source,
                )
        _provider_text(
            self.error,
            "error",
            source,
            allow_empty=True,
        )
        if self.exit_code is not None and type(self.exit_code) is not int:
            raise _provider_argument(
                "poll result exit_code must be an integer or None",
                "exit_code",
                source,
            )
        if self.duration_ms is not None:
            _bounded_ms(
                self.duration_ms,
                "duration",
                parameter="duration_ms",
                source=source,
                allow_zero=True,
            )
        if type(self.malformed) is not int or self.malformed < 0:
            raise _provider_argument(
                "poll result malformed count must be non-negative",
                "malformed",
                source,
                context={"minimum": 0},
            )
        if type(self.metadata) is not dict:
            raise _provider_argument(
                "poll result metadata must be an object",
                "metadata",
                source,
            )
        self._normalize_payload()

    def _normalize_payload(self) -> None:
        try:
            self.value = _copy_exact_json(self.value, "$.value")
        except SampleError as error:
            raise _provider_argument(
                str(error),
                "value",
                "avui.data.PollResult",
            ) from error
        try:
            self.metadata = _copy_exact_json(self.metadata, "$.metadata")
        except SampleError as error:
            raise _provider_argument(
                str(error),
                "metadata",
                "avui.data.PollResult",
            ) from error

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

    def __post_init__(self) -> None:
        for name in (
            "samples",
            "dropped",
            "malformed",
            "failures",
            "restarts",
            "probes",
            "polls",
            "consecutive_failures",
        ):
            value = getattr(self, name)
            maximum = 2**32 - 1 if name == "consecutive_failures" else 2**64 - 1
            if type(value) is not int or not 0 <= value <= maximum:
                context = {"minimum": 0}
                if type(value) is int and value > maximum:
                    context["maximum"] = maximum
                raise _provider_argument(
                    f"provider counter {name} must be an unsigned bounded integer",
                    name,
                    "avui.data.ProviderCounters",
                    context=context,
                )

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

    def __post_init__(self) -> None:
        source = "avui.data.ProviderStateChange"
        if not isinstance(self.from_state, ProviderState):
            raise _provider_argument(
                "provider state change source must be typed",
                "from_state",
                source,
            )
        if not isinstance(self.to_state, ProviderState):
            raise _provider_argument(
                "provider state change target must be typed",
                "to_state",
                source,
            )
        _provider_text(self.reason, "reason", source)
        _provider_text(
            self.error_digest,
            "error_digest",
            source,
            allow_empty=True,
        )
        if (
            type(self.restart_count) is not int
            or not 0 <= self.restart_count <= 2**64 - 1
        ):
            raise _provider_argument(
                "provider state change restart_count must be a uint64 integer",
                "restart_count",
                source,
                context={"minimum": 0, "maximum": 2**64 - 1},
            )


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
    _spawn_task: Callable[[Coroutine[Any, Any, Any], str], asyncio.Task[Any]] | None = (
        field(default=None, init=False, repr=False, compare=False)
    )
    _call_later: Callable[[float, Callable[[], None]], asyncio.TimerHandle] | None = (
        field(default=None, init=False, repr=False, compare=False)
    )
    _cancel_timer: Callable[[asyncio.TimerHandle], None] | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _run_blocking: Callable[[Callable[[], Any]], Coroutine[Any, Any, Any]] | None = (
        field(default=None, init=False, repr=False, compare=False)
    )

    def __post_init__(self) -> None:
        source = "avui.data.ProviderContext"
        if not isinstance(self.scheduler, Scheduler):
            raise _provider_argument(
                "provider context scheduler must be a Scheduler",
                "scheduler",
                source,
            )
        if not isinstance(self.queue, RuntimeQueue):
            raise _provider_argument(
                "provider context queue must be a RuntimeQueue",
                "queue",
                source,
            )
        if not isinstance(self.scope, Scope):
            raise _provider_argument(
                "provider context scope must be a Scope",
                "scope",
                source,
            )
        for name in ("uniform", "on_state_change", "on_deliver"):
            if not callable(getattr(self, name)):
                raise _provider_argument(
                    f"provider context {name} must be callable",
                    name,
                    source,
                )
        if self.wall_now is not None and not callable(self.wall_now):
            raise _provider_argument(
                "provider context wall_now must be callable or None",
                "wall_now",
                source,
            )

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
            raise _provider_argument(
                "provider context task spawner must be callable",
                "spawner",
                "avui.data.ProviderContext._install_async_services",
            )
        if not callable(call_later):
            raise _provider_argument(
                "provider context timer service must be callable",
                "call_later",
                "avui.data.ProviderContext._install_async_services",
            )
        if not callable(cancel_timer):
            raise _provider_argument(
                "provider context timer canceller must be callable",
                "cancel_timer",
                "avui.data.ProviderContext._install_async_services",
            )
        if run_blocking is not None and not callable(run_blocking):
            raise _provider_argument(
                "provider context blocking runner must be callable or None",
                "run_blocking",
                "avui.data.ProviderContext._install_async_services",
            )
        object.__setattr__(self, "_spawn_task", spawner)
        object.__setattr__(self, "_call_later", call_later)
        object.__setattr__(self, "_cancel_timer", cancel_timer)
        object.__setattr__(self, "_run_blocking", run_blocking)


class Provider(ABC):
    """One lifecycle-managed source; acquisition never mutates UI directly."""

    def __init__(self, config: ProviderConfig) -> None:
        if not isinstance(config, ProviderConfig):
            raise _provider_argument(
                "provider requires a ProviderConfig",
                "config",
                "avui.data.Provider",
            )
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
        self._last_poll_duration_ms: int | None = None
        self._poll_timer = 0
        self._stale_timer = 0
        self._flow_paused = False
        self._stop_in_progress = False

    def _state_error(self, operation: str, source: str) -> ProviderError:
        return ProviderError(
            self._state,
            operation,
            self.id,
            address=self._address or None,
            source=source,
        )

    def _argument(
        self,
        message: str,
        parameter: str,
        source: str,
        *,
        context: Mapping[str, object] | None = None,
    ) -> ArgumentError:
        selected_context = dict(context or {})
        selected_context.update(_safe_context_text(self.id, "provider_id"))
        return _provider_argument(
            message,
            parameter,
            source,
            address=self._address or None,
            context=selected_context,
        )

    @property
    def id(self) -> str:
        return self._config.id

    @property
    def id_is_generated(self) -> bool:
        """Whether the provider is awaiting an application-scoped stable ID."""

        return self._id_generated

    def _mark_id_generated(self) -> None:
        if self._state is not ProviderState.CREATED or self._address:
            raise self._state_error(
                "mark assigned id as generated",
                "avui.data.Provider._mark_id_generated",
            )
        self._id_generated = True

    def _claim_id(self, identifier: str) -> None:
        """Claim an anonymous code provider before manager registration."""

        _provider_text(
            identifier,
            "identifier",
            "avui.data.Provider._claim_id",
            address=self._address or None,
            context=_safe_context_text(self.id, "provider_id"),
        )
        if self._state is not ProviderState.CREATED or self._address:
            raise self._state_error(
                "replace registered id",
                "avui.data.Provider._claim_id",
            )
        if not self._id_generated:
            if identifier != self.id:
                raise self._state_error(
                    "claim a configured provider under a different id",
                    "avui.data.Provider._claim_id",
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
        if not valid_provider_address(address):
            raise self._argument(
                "provider address must be canonical",
                "address",
                "avui.data.Provider._set_address",
            )
        if self._address:
            raise self._state_error(
                "replace assigned address",
                "avui.data.Provider._set_address",
            )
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
            raise self._state_error(
                "read absent last-good value",
                "avui.data.Provider.last_good_value",
            )
        return deepcopy(self._last_good_value)

    @property
    def last_good_timestamp_ms(self) -> int:
        return self._last_good_timestamp_ms if self._has_good_sample else 0

    @property
    def last_poll_duration_ms(self) -> int | None:
        """Duration of the most recent completed poll, or None before one."""
        return self._last_poll_duration_ms

    def _increment_counter(self, name: str, amount: int = 1) -> None:
        if name not in ProviderCounters.__dataclass_fields__:
            raise self._argument(
                "provider counter name is not registered",
                "name",
                "avui.data.Provider._increment_counter",
            )
        if type(amount) is not int or amount < 0:
            raise self._argument(
                "provider counter increment must be non-negative",
                "amount",
                "avui.data.Provider._increment_counter",
                context={"minimum": 0},
            )
        maximum = 2**32 - 1 if name == "consecutive_failures" else _MAX_U64
        self._counters = replace(
            self._counters,
            **{name: min(maximum, getattr(self._counters, name) + amount)},
        )

    def _next_sequence(self) -> int:
        if self._sequence >= _MAX_U64:
            raise self._state_error(
                "allocate sample sequence after uint64 exhaustion",
                "avui.data.Provider._next_sequence",
            )
        self._sequence += 1
        return self._sequence

    def _inject_sequence_gap(self, count: int) -> None:
        if type(count) is not int or not 0 <= count <= _MAX_U64 - self._sequence:
            raise self._argument(
                "provider sequence gap must fit the remaining uint64 domain",
                "count",
                "avui.data.Provider._inject_sequence_gap",
                context={"minimum": 0, "maximum": _MAX_U64 - self._sequence},
            )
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
        source = "avui.data.Provider._transition"
        if not isinstance(target, ProviderState):
            raise self._argument(
                "provider transition target must be a ProviderState",
                "target",
                source,
            )
        _provider_text(
            reason,
            "reason",
            source,
            address=self._address or None,
            context=_safe_context_text(self.id, "provider_id"),
        )
        _provider_text(
            error_digest,
            "error_digest",
            source,
            allow_empty=True,
            address=self._address or None,
            context=_safe_context_text(self.id, "provider_id"),
        )
        if not self.can_transition(target):
            raise self._state_error(
                f"transition to {target.value} (reason: {reason})",
                source,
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
            raise self._argument(
                "provider start requires a ProviderContext",
                "context",
                "avui.data.Provider.start",
            )
        if self._state not in {ProviderState.CREATED, ProviderState.STOPPED}:
            raise self._state_error("start", "avui.data.Provider.start")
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
            self.start_failed(_safe_failure_digest(error))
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
        _provider_text(
            reason,
            "reason",
            "avui.data.Provider.stop",
            address=self._address or None,
            context=_safe_context_text(self.id, "provider_id"),
        )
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
                translate(
                    "data.provider.not_manually_refreshable",
                    {"provider": Argument.text(repr(self.id))},
                )
            )
        if self._flow_paused:
            return ProviderRefreshResult.skipped(
                translate(
                    "data.provider.flow_controlled",
                    {"provider": Argument.text(repr(self.id))},
                )
            )
        if self._state not in {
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
                        "state": Argument.text(self._state.value),
                    },
                )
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
        raise self._state_error(
            "poll (not a pull provider)",
            "avui.data.Provider.poll",
        )

    def mark_ready(self) -> None:
        self._transition(ProviderState.READY, ProviderReason.READY)

    def start_failed(self, error_digest: str) -> None:
        _provider_text(
            error_digest,
            "error_digest",
            "avui.data.Provider.start_failed",
            allow_empty=True,
            address=self._address or None,
            context=_safe_context_text(self.id, "provider_id"),
        )
        self._transition(ProviderState.FAILED, ProviderReason.INIT_ERROR, error_digest)

    def note_stale(self) -> None:
        if not self._has_good_sample:
            raise self._state_error(
                "go stale without a last-good value",
                "avui.data.Provider.note_stale",
            )
        self._transition(ProviderState.STALE, ProviderReason.STALE_AFTER)

    def note_failure(self, error_digest: str) -> None:
        _provider_text(
            error_digest,
            "error_digest",
            "avui.data.Provider.note_failure",
            allow_empty=True,
            address=self._address or None,
            context=_safe_context_text(self.id, "provider_id"),
        )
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
            raise self._state_error(
                "access inactive scope",
                "avui.data.Provider.provider_scope",
            )
        return self._context.scope

    @property
    def provider_scheduler(self) -> Scheduler:
        if self._context is None:
            raise self._state_error(
                "access inactive scheduler",
                "avui.data.Provider.provider_scheduler",
            )
        return self._context.scheduler

    def _deliver(self, result: PollResult) -> None:
        if not isinstance(result, PollResult):
            raise self._argument(
                "provider delivery requires a PollResult",
                "result",
                "avui.data.Provider._deliver",
            )
        if self._state in {ProviderState.STOPPING, ProviderState.STOPPED}:
            self._note_dropped_post()
            return
        try:
            # PollResult is intentionally mutable so concrete providers can
            # attach run facts. Revalidate after those mutations and before
            # last-good bookkeeping or manager fan-out.
            result._normalize()
        except (SampleError, TypeError, ValueError) as error:
            result = PollResult.failure(_safe_failure_digest(error))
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
                translate(
                    "data.provider.flow_controlled",
                    {"provider": Argument.text(repr(self.id))},
                )
            )
        if self._state is ProviderState.FAILED:
            self.note_probe_entered()
        if self._state not in {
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
        self._last_poll_start_ms = self.now_ms
        try:
            result = self.poll()
            if not isinstance(result, PollResult):
                raise self._argument(
                    "poll returned a non-PollResult value",
                    "result",
                    "avui.data.Provider._execute_poll",
                )
        except Exception as error:
            result = PollResult.failure(_safe_failure_digest(error))
        result.duration_ms = self.now_ms - self._last_poll_start_ms
        self._last_poll_duration_ms = result.duration_ms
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
                error_message
                or translate(
                    "data.provider.poll.failed",
                    {"provider": Argument.text(repr(self.id))},
                )
            )
        if degraded:
            return ProviderRefreshResult.failed(
                error_message
                or translate(
                    "data.provider.poll.degraded",
                    {"provider": Argument.text(repr(self.id))},
                )
            )
        if no_sample:
            return ProviderRefreshResult.accepted(
                translate(
                    "data.provider.poll.no_sample",
                    {"provider": Argument.text(repr(self.id))},
                )
            )
        return ProviderRefreshResult.accepted(
            translate(
                "data.provider.poll.refreshed",
                {"provider": Argument.text(repr(self.id))},
            )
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
        try:
            uniform = context.uniform()
        except Exception as error:
            raise self._state_error(
                "sample jitter source that failed",
                "avui.data.Provider._jittered_interval_ms",
            ) from error
        if type(uniform) not in {int, float} or not 0.0 <= uniform <= 1.0:
            raise self._state_error(
                "sample invalid jitter source",
                "avui.data.Provider._jittered_interval_ms",
            )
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
