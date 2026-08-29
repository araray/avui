"""Concrete provider types that require no process or parser subsystem."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from enum import Enum
from typing import Any

from .provider import (
    CoalesceMode,
    PollResult,
    Provider,
    ProviderConfig,
    ProviderError,
    ProviderMode,
    ProviderState,
)
from .sample import _copy_exact_json


class StaticProvider(Provider):
    """A fixed, one-shot pull value."""

    def __init__(self, config: ProviderConfig, value: Any) -> None:
        super().__init__(
            replace(
                config,
                mode=ProviderMode.PULL,
                default_merge="replace",
            )
        )
        self._value = _copy_exact_json(value, "$.value")

    def poll(self) -> PollResult:
        return PollResult.good(self._value)


class CallableProvider(Provider):
    """A trusted code-only pull callback contained by the provider base."""

    def __init__(
        self, config: ProviderConfig, callback: Callable[[], PollResult]
    ) -> None:
        if not callable(callback):
            raise ProviderError(
                ProviderState.CREATED,
                "configure empty callable",
                config.id,
            )
        super().__init__(
            replace(
                config,
                mode=ProviderMode.PULL,
                default_merge="replace",
            )
        )
        self._callback = callback

    def poll(self) -> PollResult:
        return self._callback()


class TimerProvider(Provider):
    """Monotonic push ticks driven only by the application scheduler."""

    def __init__(self, config: ProviderConfig) -> None:
        if config.interval_ms is None:
            raise ProviderError(
                ProviderState.CREATED,
                "configure timer without interval",
                config.id,
            )
        super().__init__(
            replace(
                config,
                mode=ProviderMode.PUSH,
                default_merge="replace",
            )
        )
        self._tick_timer = 0
        self._tick_count = 0

    def on_start(self) -> None:
        interval = self.config.interval_ms
        assert interval is not None

        def tick() -> None:
            if self.state is not ProviderState.READY:
                return
            count = self._tick_count
            self._tick_count += 1
            result = PollResult.good({"tick": count, "timestamp_ms": self.now_ms})
            result.metadata["tick"] = count
            self._deliver(result)

        self._tick_timer = self.provider_scheduler.call_every(
            interval, tick, self.provider_scope
        )

    def on_stop(self) -> None:
        if self._tick_timer:
            self.provider_scheduler.cancel(self._tick_timer)
            self._tick_timer = 0


class TestStepKind(str, Enum):
    EMIT_VALUE = "value"
    EMIT_DEGRADED = "degraded"
    EMIT_ERROR = "error"
    TIMEOUT = "timeout"
    MID_STREAM_KILL = "mid-stream-kill"
    OVERFLOW = "overflow"
    FLOOD = "flood"
    SEQUENCE_GAP = "gap"
    WAIT = "wait"


@dataclass(frozen=True, slots=True)
class TestStep:
    delay_ms: int = 0
    kind: TestStepKind = TestStepKind.EMIT_VALUE
    value: Any = None
    error: str = ""
    exit_code: int = 1
    malformed: int = 0
    count: int = 0

    def __post_init__(self) -> None:
        if type(self.delay_ms) is not int or self.delay_ms < 0:
            raise ValueError("test provider step delay must be non-negative")
        if not isinstance(self.kind, TestStepKind):
            raise TypeError("test provider step kind must be a TestStepKind")
        if not isinstance(self.error, str):
            raise TypeError("test provider step error must be a string")
        if type(self.exit_code) is not int:
            raise TypeError("test provider step exit_code must be an integer")
        if type(self.malformed) is not int or self.malformed < 0:
            raise ValueError("test provider step malformed count must be non-negative")
        if type(self.count) is not int or self.count < 0:
            raise ValueError("test provider step count must be non-negative")
        object.__setattr__(self, "value", _copy_exact_json(self.value, "$.value"))


class TestProvider(Provider):
    """Virtual-clock scripted values and production-path fault injection."""

    __test__ = False

    def __init__(
        self,
        config: ProviderConfig,
        steps: Sequence[TestStep],
        *,
        repeat: bool = False,
    ) -> None:
        if isinstance(steps, (str, bytes)) or not all(
            isinstance(step, TestStep) for step in steps
        ):
            raise TypeError("test provider steps must contain TestStep values")
        selected = tuple(replace(step, value=step.value) for step in steps)
        if not selected:
            raise ProviderError(
                ProviderState.CREATED,
                "configure empty test script",
                config.id,
            )
        if type(repeat) is not bool:
            raise TypeError("test provider repeat flag must be a boolean")
        if config.default_merge == "append":
            config = replace(config, coalesce=CoalesceMode.NONE)
        super().__init__(config)
        self._steps = selected
        self._repeat = repeat
        self._step_timer = 0

    @property
    def steps(self) -> tuple[TestStep, ...]:
        return self._steps

    @property
    def repeat(self) -> bool:
        return self._repeat

    def self_scheduled(self) -> bool:
        return True

    def on_start(self) -> None:
        self._schedule_step(0)

    def on_stop(self) -> None:
        if self._step_timer:
            self.provider_scheduler.cancel(self._step_timer)
            self._step_timer = 0

    def _schedule_step(self, index: int) -> None:
        def execute_selected(selected: int = index) -> None:
            self._execute_step(selected)

        self._step_timer = self.provider_scheduler.call_later(
            self._steps[index].delay_ms,
            execute_selected,
            self.provider_scope,
        )

    def _execute_step(self, index: int) -> None:
        self._step_timer = 0
        if self.state in {ProviderState.STOPPING, ProviderState.STOPPED}:
            return
        step = self._steps[index]
        replace_value = self.config.default_merge != "append"
        if step.kind is TestStepKind.EMIT_VALUE:
            self._deliver(PollResult.good(step.value, replace_value))
        elif step.kind is TestStepKind.EMIT_DEGRADED:
            result = PollResult.good(step.value, replace_value)
            result.degraded = True
            result.malformed = step.malformed or 1
            result.error = step.error
            self._deliver(result)
        elif step.kind is TestStepKind.EMIT_ERROR:
            result = PollResult.failure(step.error or "non-OK exit")
            result.exit_code = step.exit_code
            self._deliver(result)
        elif step.kind is TestStepKind.TIMEOUT:
            result = PollResult.failure(step.error or "timeout expired")
            result.metadata["timeout"] = True
            self._deliver(result)
        elif step.kind is TestStepKind.MID_STREAM_KILL:
            partial = PollResult.good(step.value, replace_value)
            partial.metadata["partial"] = True
            self._deliver(partial)
            killed = PollResult.failure(step.error or "mid-stream kill")
            killed.metadata["killed"] = True
            self._deliver(killed)
        elif step.kind is TestStepKind.OVERFLOW:
            result = PollResult.failure(step.error or "output limit exceeded")
            result.metadata["truncated"] = True
            self._deliver(result)
        elif step.kind is TestStepKind.FLOOD:
            for sequence in range(step.count or 1):
                value = {"flood": sequence} if step.value is None else step.value
                self._deliver(PollResult.good(value, replace_value))
        elif step.kind is TestStepKind.SEQUENCE_GAP:
            self._inject_sequence_gap(step.count or 1)

        following = index + 1
        if following < len(self._steps):
            self._schedule_step(following)
        elif self._repeat:
            self._schedule_step(0)


__all__ = [
    "CallableProvider",
    "StaticProvider",
    "TestProvider",
    "TestStep",
    "TestStepKind",
    "TimerProvider",
]
