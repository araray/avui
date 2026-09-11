"""Bounded retry with backoff, deterministic jitter, and eligibility.

Boundary-level retry engine (AVUI-REL-004; spec file 14 §15.1.4). One
operation-scoped retry decision made by a failure boundary is executed here:
a declared retry is explicit and bounded — maximum attempts, backoff,
jitter, and reset condition — and honors the ``retry_safe`` flag of the
structured error root (AVUI-REL-007): only failures flagged ``retry_safe``
are eligible, everything else escalates on the first failure.

The engine is deliberately provider-agnostic; the data lifecycle owns
provider pull/poll retry (AVUI-DAT-017) and this module must not grow a
second provider scheduling policy.

Clock injection: :class:`RetryClock` decouples scheduling from wall time so
the focused tests and acceptance scenarios run under a fake clock. Jitter is
derived from a seeded splitmix64 stream (never from ambient randomness) so a
given policy produces byte-identical delay schedules in every runtime —
the shared corpus at ``tests/errors/avui_boundary_v1.json`` pins the exact
sequences for the Python and C++ realizations (AVUI-TEST-035 parity).

No routine here catches ``BaseException`` outside ``Exception``, so
process-fatal conditions (``KeyboardInterrupt``, ``SystemExit``,
``GeneratorExit`` and any other non-``Exception`` ``BaseException``) bypass
retry containment entirely (AVUI-REL-006).
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import time
from typing import Callable

from avui.errors import AvuiError, _free_text
from avui.errors import ArgumentError

__all__ = [
    "MAX_RETRY_ATTEMPTS",
    "MAX_BACKOFF_MS",
    "MAX_JITTER_FRACTION",
    "MAX_MULTIPLIER",
    "MAX_RESET_AFTER_MS",
    "MAX_RETRY_SEED",
    "RETRY_EXHAUSTED_CODE",
    "RETRY_INELIGIBLE_CODE",
    "RetryBudget",
    "RetryClock",
    "RetryExhaustedError",
    "RetryPolicy",
    "SystemRetryClock",
    "VirtualRetryClock",
    "run_with_retry",
    "splitmix64",
]

_SOURCE = "avui.runtime.retry"

RETRY_EXHAUSTED_CODE = "runtime.retry_exhausted"
RETRY_INELIGIBLE_CODE = "runtime.retry_ineligible"

MAX_RETRY_ATTEMPTS = 32
MAX_BACKOFF_MS = 3_600_000
MAX_MULTIPLIER = 8.0
MAX_JITTER_FRACTION = 1.0
MAX_RESET_AFTER_MS = 86_400_000
MAX_RETRY_SEED = (1 << 64) - 1

_MASK64 = (1 << 64) - 1
_GOLDEN = 0x9E3779B97F4A7C15
_POW32 = 4294967296.0
_POW64 = 18446744073709551616.0


def splitmix64(state: int) -> tuple[int, int]:
    """Advance a splitmix64 stream; returns ``(next_state, output)``.

    The C++ realization implements the identical 64-bit arithmetic so seeded
    delay schedules agree byte-for-byte across runtimes.
    """

    state = (state + _GOLDEN) & _MASK64
    z = state
    z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & _MASK64
    z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & _MASK64
    return state, z ^ (z >> 31)


class RetryClock:
    """Scheduling seam injected into the retry engine (fake-clock tests)."""

    def now_ms(self) -> int:
        raise NotImplementedError

    def sleep_ms(self, milliseconds: int) -> None:
        raise NotImplementedError


class SystemRetryClock(RetryClock):
    """Monotonic wall-clock realization used by real applications."""

    def now_ms(self) -> int:
        return int(time.monotonic() * 1000)

    def sleep_ms(self, milliseconds: int) -> None:
        if milliseconds > 0:
            time.sleep(milliseconds / 1000)


class VirtualRetryClock(RetryClock):
    """Manual fake clock: records sleeps and advances only when told to."""

    def __init__(self, start_ms: int = 0) -> None:
        if not isinstance(start_ms, int) or isinstance(start_ms, bool):
            raise ArgumentError(
                "retry clock start must be an integer",
                parameter="start_ms",
                source="avui.runtime.retry.VirtualRetryClock",
            )
        self._now_ms = start_ms
        self.sleeps_ms: list[int] = []

    def now_ms(self) -> int:
        return self._now_ms

    def sleep_ms(self, milliseconds: int) -> None:
        if not isinstance(milliseconds, int) or isinstance(milliseconds, bool):
            raise ArgumentError(
                "retry sleep must be an integer",
                parameter="milliseconds",
                source="avui.runtime.retry.VirtualRetryClock.sleep_ms",
            )
        self.sleeps_ms.append(milliseconds)
        self._now_ms += milliseconds

    def advance(self, milliseconds: int) -> None:
        self.sleep_ms(milliseconds)


@dataclass(frozen=True)
class RetryPolicy:
    """Explicit, bounded retry declaration (AVUI-REL-004).

    ``reset_after_ms`` is the reset condition for the shared
    :class:`RetryBudget`: a failure budget older than the window resets
    before the next failure is counted; any successful attempt also resets
    it immediately.
    """

    max_attempts: int = 3
    initial_backoff_ms: int = 100
    max_backoff_ms: int = 5_000
    multiplier: float = 2.0
    jitter_fraction: float = 0.1
    reset_after_ms: int = 0
    seed: int = 0

    def __post_init__(self) -> None:
        _validate_policy_field("max_attempts", self.max_attempts, int,
                               1, MAX_RETRY_ATTEMPTS)
        _validate_policy_field("initial_backoff_ms", self.initial_backoff_ms,
                               int, 0, MAX_BACKOFF_MS)
        _validate_policy_field("max_backoff_ms", self.max_backoff_ms, int,
                               0, MAX_BACKOFF_MS)
        if self.initial_backoff_ms > self.max_backoff_ms:
            raise ArgumentError(
                "retry policy: initial backoff must not exceed the cap",
                parameter="initial_backoff_ms",
                source=_SOURCE,
            )
        if not isinstance(self.multiplier, (int, float)) or isinstance(
            self.multiplier, bool
        ) or not (1.0 <= float(self.multiplier) <= MAX_MULTIPLIER):
            raise ArgumentError(
                "retry policy: multiplier must be within the closed bound",
                parameter="multiplier",
                source=_SOURCE,
            )
        if not isinstance(self.jitter_fraction, (int, float)) or isinstance(
            self.jitter_fraction, bool
        ) or not (0.0 <= float(self.jitter_fraction) <= MAX_JITTER_FRACTION):
            raise ArgumentError(
                "retry policy: jitter fraction must be within [0, 1]",
                parameter="jitter_fraction",
                source=_SOURCE,
            )
        _validate_policy_field("reset_after_ms", self.reset_after_ms, int,
                               0, MAX_RESET_AFTER_MS)
        if not isinstance(self.seed, int) or isinstance(self.seed, bool):
            raise ArgumentError(
                "retry policy: seed must be an integer",
                parameter="seed",
                source=_SOURCE,
            )
        if not 0 <= self.seed <= MAX_RETRY_SEED:
            raise ArgumentError(
                "retry policy: seed must be within the closed bound",
                parameter="seed",
                source=_SOURCE,
            )

    def backoff_base_ms(self, failure_index: int) -> float:
        """Backoff base (before jitter) for the ``failure_index``-th failure
        (1-based): ``initial`` grown by ``multiplier`` per consecutive
        failure, capped at ``max_backoff_ms``. The growth is stepped
        multiplication — never ``pow`` — so every runtime rounds
        identically."""

        if failure_index < 1:
            raise ArgumentError(
                "retry backoff: failure index starts at 1",
                parameter="failure_index",
                source=_SOURCE,
            )
        base = float(self.initial_backoff_ms)
        for _ in range(failure_index - 1):
            base = base * self.multiplier
            if base >= float(self.max_backoff_ms):
                return float(self.max_backoff_ms)
        return min(base, float(self.max_backoff_ms))

    def delay_ms(self, failure_index: int, state: int) -> tuple[int, int]:
        """Jittered delay for one failure; returns ``(delay_ms, state)``.

        The delay never exceeds ``max_backoff_ms`` after jitter.
        """

        base = self.backoff_base_ms(failure_index)
        if self.jitter_fraction > 0.0 and base > 0.0:
            state, unit = splitmix64(state)
            delay = base * (1.0 + self.jitter_fraction * (unit / _POW64))
        else:
            delay = base
        return min(int(math.floor(delay + 0.5)), self.max_backoff_ms), state


def _validate_policy_field(name: str, value: int, expected_type: type,
                           low: int, high: int) -> None:
    if not isinstance(value, expected_type) or isinstance(value, bool):
        raise ArgumentError(
            f"retry policy: {name} must be an integer",
            parameter=name,
            source=_SOURCE,
        )
    if not low <= value <= high:
        raise ArgumentError(
            f"retry policy: {name} must be within the closed bound",
            parameter=name,
            source=_SOURCE,
        )


class RetryExhaustedError(AvuiError):
    """The bounded retry budget was spent without a successful attempt."""

    default_code = RETRY_EXHAUSTED_CODE
    default_retry_safe = True
    default_remediation = (
        "Retry the operation manually or inspect the failing dependency; "
        "the automatic retry budget is spent."
    )


class RetryBudget:
    """Consecutive-failure budget for one repeated operation.

    Eligibility is the structured ``retry_safe`` flag only; a successful
    attempt resets the consecutive count (reset condition), as does a
    failure recorded after ``reset_after_ms`` of quiet time.
    """

    def __init__(self, policy: RetryPolicy, clock: RetryClock | None = None) -> None:
        if not isinstance(policy, RetryPolicy):
            raise ArgumentError(
                "retry budget: policy must be a RetryPolicy",
                parameter="policy",
                source="avui.runtime.retry.RetryBudget",
            )
        self._policy = policy
        self._clock = clock
        self.consecutive_failures = 0
        self.last_failure_ms: int | None = None
        self.jitter_state = policy.seed & _MASK64

    @property
    def exhausted(self) -> bool:
        return self.consecutive_failures >= self._policy.max_attempts

    def record_success(self) -> None:
        self.consecutive_failures = 0
        self.last_failure_ms = None

    def record_failure(self) -> int:
        """Record one failure; returns the 1-based failure index.

        The reset condition applies before counting: a budget idle longer
        than ``reset_after_ms`` restarts from zero.
        """

        if (
            self._policy.reset_after_ms > 0
            and self.last_failure_ms is not None
            and self._clock is not None
            and self._clock.now_ms() - self.last_failure_ms
            >= self._policy.reset_after_ms
        ):
            self.consecutive_failures = 0
        self.consecutive_failures += 1
        if self._clock is not None:
            self.last_failure_ms = self._clock.now_ms()
        return self.consecutive_failures

    def delay_ms(self) -> int:
        """Next bounded, jittered delay for the pending failure."""

        delay, self.jitter_state = self._policy.delay_ms(
            self.consecutive_failures, self.jitter_state
        )
        return delay


EligibilityPredicate = Callable[[AvuiError], bool]


def _wrap_ineligible(error: BaseException) -> AvuiError:
    """Wrap an unstructured exception as a non-retryable structured failure.

    No arbitrary exception text survives: the classification token and the
    sanitized single-line cause are bounded like the plugin-boundary
    adapters (AVUI-REL-009).
    """

    classification = _free_text(type(error).__name__, "retry cause type")
    cause_message = _free_text(str(error), "retry cause")
    return AvuiError(
        "operation failed with an unstructured exception; not eligible for "
        "retry",
        code=RETRY_INELIGIBLE_CODE,
        retry_safe=False,
        remediation="Correct the operation so it reports structured errors.",
        context={"classification": classification or "unknown-throwable"},
        causes=[{"type": classification or "unknown-throwable",
                 "message": cause_message}],
    )


def run_with_retry(
    operation: Callable[[], object],
    policy: RetryPolicy,
    clock: RetryClock,
    *,
    eligible: EligibilityPredicate | None = None,
    on_retry: Callable[[int, int, AvuiError], None] | None = None,
) -> object:
    """Run ``operation`` under the bounded retry policy.

    Returns the operation's result. Raises the last structured error when
    the budget is exhausted (wrapped in :class:`RetryExhaustedError` with
    the attempt schedule in context), or the original error immediately
    when it is not retry-eligible. ``eligible`` may further restrict
    retryability; it can never make a ``retry_safe=False`` failure
    retryable.
    """

    if not callable(operation):
        raise ArgumentError(
            "retry: operation must be callable",
            parameter="operation",
            source="avui.runtime.retry.run_with_retry",
        )
    if not isinstance(clock, RetryClock):
        raise ArgumentError(
            "retry: clock must be a RetryClock",
            parameter="clock",
            source="avui.runtime.retry.run_with_retry",
        )
    budget = RetryBudget(policy, clock)
    schedule: list[int] = []
    attempts = 0
    while True:
        attempts += 1
        try:
            result = operation()
        except AvuiError as error:
            eligible_now = error.retry_safe and (
                eligible is None or eligible(error)
            )
            if not eligible_now or attempts >= policy.max_attempts:
                if eligible_now:
                    raise RetryExhaustedError(
                        "operation failed after the bounded retry budget "
                        "was spent",
                        retry_safe=True,
                        context={
                            "attempts": attempts,
                            "max_attempts": policy.max_attempts,
                            "schedule_ms": schedule,
                            "seed": policy.seed & _MASK64,
                        },
                        trace_id=error.trace_id or None,
                        causes=[{"type": "retry-exhausted",
                                 "message": f"attempt {attempts} of "
                                            f"{policy.max_attempts} failed"}],
                    ) from error
                raise
            budget.record_failure()
            delay = budget.delay_ms()
            schedule.append(delay)
            if on_retry is not None:
                on_retry(attempts, delay, error)
            clock.sleep_ms(delay)
        except Exception as error:  # noqa: BLE001 - structured wrap, no echo
            raise _wrap_ineligible(error) from error
        else:
            budget.record_success()
            return result
