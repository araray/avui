"""Application/view/container/plugin/handler failure-boundary adapters.

Implements the general (non-provider) failure boundaries of spec file 14
§15.1 (AVUI-REL-003…009):

* every boundary selects **exactly one** policy per failure from the closed
  set ``retry | replace | disable | propagate | shutdown`` (AVUI-REL-003);
* ordinary failures are contained behind user-visible structured state
  (:class:`BoundaryResult` carries the Schema 15.1 record — surfaces render
  the user-safe ``summary`` plus ``code`` only, AVUI-REL-009);
* escalation is monotone to the application boundary; a boundary with
  no decide function applies its Table 15.1 scope default
  (AVUI-REL-002), a provided decide that declines (``None``) behaves
  as ``propagate``, and no path drops an error without a typed
  diagnostic (AVUI-REL-005);
* process-fatal conditions (non-``Exception`` ``BaseException``) are never
  contained: one structured ``runtime.fatal_condition`` diagnostic is
  delivered and the original exception propagates untouched
  (AVUI-REL-006);
* every framework error carries the full Schema 15.1 context and no
  arbitrary exception text survives wrapping (AVUI-REL-007/008); and
* cleanup of a failed operation runs while sibling operations continue
  (containment does not abort the group).

Parity contract with the C++ ``avui/runtime/boundary.hpp`` realization:
identical stable codes, identical closed policy/kind/state enums, identical
monotone scope ordering, identical quarantine transitions, and the shared
corpus at ``tests/errors/avui_boundary_v1.json`` (AVUI-TEST-035).

The plugin kind delegates identity wrapping conventions to the plugin
boundary adapters; provider retry scheduling stays owned by the data
lifecycle (AVUI-DAT-017) and is not re-implemented here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Mapping
from collections.abc import Sequence

from avui.errors import (
    AvuiError,
    ErrorScope,
    _free_text,
    _MAX_CAUSE_DEPTH,
)
from avui.errors import ArgumentError
from avui.runtime.retry import (
    RetryClock,
    RetryPolicy,
    RetryExhaustedError,
    VirtualRetryClock,
    run_with_retry,
)

__all__ = [
    "BOUNDARY_ERROR_CODE",
    "BOUNDARY_DISABLED_CODE",
    "BOUNDARY_QUARANTINED_CODE",
    "FATAL_CONDITION_CODE",
    "BoundaryKind",
    "BoundaryPolicy",
    "BoundaryResult",
    "BoundarySite",
    "BoundaryStatus",
    "CircuitState",
    "ErrorBoundary",
    "EscalationChain",
    "EscalationOutcome",
    "MAX_BOUNDARY_NAME_BYTES",
    "QuarantineGuard",
    "QuarantinePolicy",
    "QuarantinedError",
    "SiblingOperation",
    "SiblingOutcome",
    "SiblingRunResult",
    "escalation_rank",
    "make_boundary_site",
    "run_sibling_group",
    "wrap_boundary_failure",
]

_SOURCE = "avui.runtime.boundary"

BOUNDARY_ERROR_CODE = "runtime.boundary_error"
BOUNDARY_DISABLED_CODE = "runtime.boundary_disabled"
BOUNDARY_QUARANTINED_CODE = "runtime.boundary_quarantined"
FATAL_CONDITION_CODE = "runtime.fatal_condition"

MAX_BOUNDARY_NAME_BYTES = 512


class BoundaryKind(str, Enum):
    """Closed boundary inventory of the failure-boundary matrix (§15.1.2)."""

    APPLICATION = "application"
    VIEW = "view"
    CONTAINER = "container"
    PLUGIN = "plugin"
    HANDLER = "handler"


class BoundaryPolicy(str, Enum):
    """The exactly-one selection per failure (AVUI-REL-003)."""

    RETRY = "retry"
    REPLACE = "replace"
    DISABLE = "disable"
    PROPAGATE = "propagate"
    SHUTDOWN = "shutdown"


class BoundaryStatus(str, Enum):
    """Outcome status of one contained operation."""

    COMPLETED = "completed"
    CONTAINED = "contained"


class CircuitState(str, Enum):
    """Closed quarantine (circuit) state machine (§15.1.5)."""

    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half-open"


#: Monotone escalation order over the closed Table 15.1 scopes; escalation
#: may never lower this rank (AVUI-REL-005).
_ESCALATION_RANK: Mapping[ErrorScope, int] = {
    ErrorScope.PROPERTY: 0,
    ErrorScope.WIDGET: 1,
    ErrorScope.PROVIDER: 2,
    ErrorScope.VIEW: 3,
    ErrorScope.BACKEND: 4,
    ErrorScope.APPLICATION: 5,
}

#: Default containment scope per boundary kind (Table 15.1 rows).
_KIND_SCOPES: Mapping[BoundaryKind, ErrorScope] = {
    BoundaryKind.APPLICATION: ErrorScope.APPLICATION,
    BoundaryKind.VIEW: ErrorScope.VIEW,
    BoundaryKind.CONTAINER: ErrorScope.WIDGET,
    BoundaryKind.PLUGIN: ErrorScope.WIDGET,
    BoundaryKind.HANDLER: ErrorScope.PROPERTY,
}

#: Chain position per boundary kind, innermost → application boundary.
_KIND_ORDER: Mapping[BoundaryKind, int] = {
    BoundaryKind.HANDLER: 0,
    BoundaryKind.CONTAINER: 1,
    BoundaryKind.PLUGIN: 1,
    BoundaryKind.VIEW: 2,
    BoundaryKind.APPLICATION: 3,
}


def _table_15_1_default_policy(
    error: AvuiError, retry_declared: bool
) -> BoundaryPolicy:
    """Table 15.1 per-scope default response (AVUI-REL-002).

    The standing policy a boundary applies when no decide function is
    provided: PROPERTY/WIDGET/VIEW failures replace at the nearest
    boundary; PROVIDER failures retry only when the failure is retry-safe
    and the boundary declares a bounded retry policy, else retain the
    last good value; BACKEND failures retry under the same gate else shut
    down in a controlled way; APPLICATION failures shut down. A provided
    decide that declines never reaches this table (AVUI-REL-005), and
    RETRY is never selected without a bounded policy (AVUI-REL-004).
    """

    if error.scope in (ErrorScope.PROPERTY, ErrorScope.WIDGET,
                        ErrorScope.VIEW):
        return BoundaryPolicy.REPLACE
    if error.scope is ErrorScope.PROVIDER:
        if error.retry_safe and retry_declared:
            return BoundaryPolicy.RETRY
        return BoundaryPolicy.REPLACE
    if error.scope is ErrorScope.BACKEND:
        if error.retry_safe and retry_declared:
            return BoundaryPolicy.RETRY
        return BoundaryPolicy.SHUTDOWN
    return BoundaryPolicy.SHUTDOWN


def escalation_rank(scope: ErrorScope) -> int:
    """Return the monotone escalation rank of a closed scope."""

    if not isinstance(scope, ErrorScope):
        raise ArgumentError(
            "boundary: scope must be an ErrorScope",
            parameter="scope",
            source=_SOURCE,
        )
    return _ESCALATION_RANK[scope]


@dataclass(frozen=True)
class BoundarySite:
    """One declared boundary: kind, bounded name, containment scope."""

    kind: BoundaryKind
    name: str
    scope: ErrorScope


def make_boundary_site(kind: BoundaryKind, name: str, *,
                       scope: ErrorScope | None = None) -> BoundarySite:
    """Validate and bound one boundary identity.

    The name is required non-empty, single-line, and within the closed
    byte bound; validation failures raise :class:`ArgumentError` and never
    echo the hostile input.
    """

    if not isinstance(kind, BoundaryKind):
        raise ArgumentError(
            "boundary: kind must be a BoundaryKind",
            parameter="kind",
            source="avui.runtime.boundary.make_boundary_site",
        )
    if not isinstance(name, str):
        raise ArgumentError(
            "boundary: name must be a string",
            parameter="name",
            source="avui.runtime.boundary.make_boundary_site",
        )
    if len(name.encode("utf-8")) > MAX_BOUNDARY_NAME_BYTES:
        raise ArgumentError(
            "boundary: name exceeds its closed bound",
            parameter="name",
            source="avui.runtime.boundary.make_boundary_site",
        )
    selected_scope = _KIND_SCOPES[kind] if scope is None else scope
    if not isinstance(selected_scope, ErrorScope):
        raise ArgumentError(
            "boundary: scope must be an ErrorScope",
            parameter="scope",
            source="avui.runtime.boundary.make_boundary_site",
        )
    minimum = _KIND_SCOPES[kind]
    if escalation_rank(selected_scope) < escalation_rank(minimum):
        raise ArgumentError(
            "boundary: scope must not be narrower than the boundary kind",
            parameter="scope",
            source="avui.runtime.boundary.make_boundary_site",
        )
    bounded = _free_text(name, "boundary name")
    if not bounded:
        raise ArgumentError(
            "boundary: name must be non-empty",
            parameter="name",
            source="avui.runtime.boundary.make_boundary_site",
        )
    return BoundarySite(kind=kind, name=bounded, scope=selected_scope)


def wrap_boundary_failure(site: BoundarySite, error: BaseException, *,
                          scope: ErrorScope | None = None) -> AvuiError:
    """Wrap one already-caught ordinary failure into a structured error.

    ``AvuiError`` failures keep their code, trace id, and cause chain
    (extended, never replaced) and gain boundary provenance; unstructured
    exceptions become ``runtime.boundary_error`` with a classification
    token and a sanitized, single-line, bounded cause — no arbitrary
    exception text is retained (AVUI-REL-008/009).
    """

    if not isinstance(site, BoundarySite):
        raise ArgumentError(
            "boundary: site must be a BoundarySite",
            parameter="site",
            source="avui.runtime.boundary.wrap_boundary_failure",
        )
    selected_scope = site.scope if scope is None else scope
    if not isinstance(selected_scope, ErrorScope):
        raise ArgumentError(
            "boundary: scope must be an ErrorScope",
            parameter="scope",
            source="avui.runtime.boundary.wrap_boundary_failure",
        )
    # Monotone containment: the wrapped scope is never narrower than the
    # boundary's own scope.
    if escalation_rank(selected_scope) < escalation_rank(site.scope):
        selected_scope = site.scope
    context: dict[str, Any] = {
        "boundary": {"kind": site.kind.value, "name": site.name},
    }
    causes: list[dict[str, str]] = []
    trace_id = ""
    if isinstance(error, AvuiError):
        code = error.code
        trace_id = error.trace_id
        causes.extend(dict(cause) for cause in error.causes)
        context["original"] = {
            "code": error.code,
            "retrySafe": error.retry_safe,
            "classification": "avui-error",
        }
    else:
        code = BOUNDARY_ERROR_CODE
        classification = (
            _free_text(type(error).__name__, "boundary cause type")
            or "unknown-throwable"
        )
        cause_message = _free_text(str(error), "boundary cause")
        causes.append({"type": classification, "message": cause_message})
        context["original"] = {"classification": classification}
    # Keep the most recent causes so the closed chain depth leaves room
    # for the immediate containment cause (mirrors the plugin boundary).
    keep = _MAX_CAUSE_DEPTH - 1
    if len(causes) > keep:
        causes = causes[len(causes) - keep :]
    causes.append({
        "type": "boundary",
        "message": f"contained at {site.kind.value} boundary "
                   f"'{site.name}'",
    })
    return AvuiError(
        f"{site.kind.value} boundary '{site.name}' contained a failure",
        code=code,
        scope=selected_scope,
        retry_safe=bool(getattr(error, "retry_safe", False)),
        context=context,
        trace_id=trace_id or None,
        remediation=(
            "Inspect the structured context; retry the operation if the "
            "boundary declares it recoverable."
        ),
        causes=causes,
    )


@dataclass(frozen=True)
class BoundaryResult:
    """User-visible structured state of one boundary-guarded operation.

    Surfaces render ``record["summary"]`` plus ``record["code"]`` only;
    tracebacks and full context stay in logs/inspector (AVUI-REL-009).
    """

    status: BoundaryStatus
    value: Any
    error: AvuiError | None
    policy: BoundaryPolicy | None = None
    attempts: int = 1

    @property
    def completed(self) -> bool:
        return self.status is BoundaryStatus.COMPLETED

    @property
    def record(self) -> Mapping[str, Any]:
        """Schema 15.1 projection of the contained error (or empty)."""

        if self.error is None:
            return {}
        return self.error.to_error_record()


class ErrorBoundary:
    """One containment boundary with an exactly-one policy decision.

    ``decide`` receives the structured failure and must return a
    :class:`BoundaryPolicy` (returning ``None`` declines to decide,
    which behaves as ``propagate`` per AVUI-REL-005). When no ``decide``
    is provided the Table 15.1 scope default applies (AVUI-REL-002).
    ``on_diagnostic`` is the audit sink; every failure is delivered
    there exactly once, before the policy dispatch, and a raising sink is
    contained.
    """

    def __init__(
        self,
        site: BoundarySite,
        *,
        decide: Callable[[AvuiError], BoundaryPolicy | None] | None = None,
        on_diagnostic: Callable[[AvuiError], None] | None = None,
        retry_policy: RetryPolicy | None = None,
        clock: RetryClock | None = None,
        quarantine: QuarantinePolicy | None = None,
    ) -> None:
        if not isinstance(site, BoundarySite):
            raise ArgumentError(
                "boundary: site must be a BoundarySite",
                parameter="site",
                source="avui.runtime.boundary.ErrorBoundary",
            )
        self.site = site
        self._decide = decide
        self._on_diagnostic = on_diagnostic
        self._retry_policy = retry_policy
        self._clock = clock if clock is not None else VirtualRetryClock()
        self._quarantine = (
            QuarantineGuard(quarantine, self._clock)
            if quarantine is not None
            else None
        )
        self._disabled = False
        self._last_error: AvuiError | None = None
        self.contained_count = 0

    @property
    def last_error(self) -> AvuiError | None:
        return self._last_error

    @property
    def disabled(self) -> bool:
        return self._disabled

    @property
    def quarantined(self) -> bool:
        return self._quarantine is not None and self._quarantine.state in (
            CircuitState.OPEN,
            CircuitState.HALF_OPEN,
        )

    def reset(self) -> None:
        """Clear the disabled flag and the quarantine circuit."""

        self._disabled = False
        self._last_error = None
        if self._quarantine is not None:
            self._quarantine.reset()

    def _diagnose(self, error: AvuiError) -> None:
        """Deliver one typed diagnostic; a raising sink is contained."""

        if self._on_diagnostic is None:
            return
        try:
            self._on_diagnostic(error)
        except Exception:  # noqa: BLE001 - audit failures never escalate
            pass

    def _boolean_failure(self) -> AvuiError:
        """The stable synthetic error for the boolean-failure form."""

        return AvuiError(
            "operation reported a failure",
            code=BOUNDARY_ERROR_CODE,
            retry_safe=True,  # eligible for the bounded retry
            remediation=(
                "Inspect the structured context; retry the "
                "operation if the boundary declares it recoverable."
            ),
            context={"boundary": {
                "kind": self.site.kind.value,
                "name": self.site.name,
            }},
        )

    def run(self, operation: Callable[[], Any]) -> BoundaryResult:
        """Execute ``operation`` under this boundary's containment."""

        if not callable(operation):
            raise ArgumentError(
                "boundary: operation must be callable",
                parameter="operation",
                source="avui.runtime.boundary.ErrorBoundary.run",
            )
        if self._disabled:
            raise AvuiError(
                f"boundary '{self.site.name}' is disabled by a prior failure",
                code=BOUNDARY_DISABLED_CODE,
                scope=self.site.scope,
                retry_safe=False,
                remediation="Repair the component and reset the boundary.",
                context={"boundary": {
                    "kind": self.site.kind.value, "name": self.site.name,
                }},
            )
        if self._quarantine is not None:
            self._quarantine.admit()
        try:
            value = operation()
            if value is False:
                # Boolean-failure form (mirrors the C++ ``bool`` contract):
                # one ordinary failure with a stable synthetic structured
                # error — no arbitrary exception text.
                raise self._boolean_failure()
        except Exception as error:  # noqa: BLE001 - the containment point
            structured = wrap_boundary_failure(self.site, error)
            self._last_error = structured
            self.contained_count += 1
            self._diagnose(structured)
            if self._quarantine is not None:
                self._quarantine.record_failure()
            decision: BoundaryPolicy | None
            if self._decide is None:
                # No decide function provided: the Table 15.1 scope
                # default applies (AVUI-REL-002).
                decision = _table_15_1_default_policy(
                    structured, self._retry_policy is not None
                )
            else:
                decision = self._decide(structured)
                if decision is None:
                    # A decline behaves as propagate (AVUI-REL-005).
                    decision = BoundaryPolicy.PROPAGATE
            return self._dispatch(decision, structured, operation)
        except BaseException:
            # Process-fatal conditions are never contained (AVUI-REL-006):
            # one structured diagnostic is delivered, then the original
            # condition propagates untouched toward the §15.1.3 restoration
            # path.
            fatal = AvuiError(
                f"boundary '{self.site.name}' raised a fatal condition; "
                "propagating unwrapped",
                code=FATAL_CONDITION_CODE,
                scope=ErrorScope.APPLICATION,
                retry_safe=False,
                remediation=(
                    "Let the fatal condition propagate; the runtime "
                    "restoration path owns it."
                ),
                context={"boundary": {
                    "kind": self.site.kind.value, "name": self.site.name,
                }},
            )
            self._last_error = fatal
            self._diagnose(fatal)
            raise
        else:
            if self._quarantine is not None:
                self._quarantine.record_success()
            return BoundaryResult(
                BoundaryStatus.COMPLETED, value=value, error=None
            )

    def _dispatch(self, decision: BoundaryPolicy,
                  error: AvuiError, operation: Callable[[], Any]
                  ) -> BoundaryResult:
        if decision is BoundaryPolicy.REPLACE:
            return BoundaryResult(
                BoundaryStatus.CONTAINED, value=None, error=error,
                policy=decision,
            )
        if decision is BoundaryPolicy.DISABLE:
            self._disabled = True
            return BoundaryResult(
                BoundaryStatus.CONTAINED, value=None, error=error,
                policy=decision,
            )
        if decision is BoundaryPolicy.RETRY:
            if self._retry_policy is None:
                # A retry decision without a bounded policy would be an
                # unbounded retry (forbidden by AVUI-REL-004); decline.
                raise error
            retries = [0]

            def as_exception_operation() -> object:
                retries[0] += 1
                result = operation()
                if result is False:
                    raise self._boolean_failure()
                return result

            try:
                value = run_with_retry(
                    as_exception_operation, self._retry_policy, self._clock,
                    eligible=lambda failure: failure.retry_safe,
                    on_retry=lambda _attempt, _delay, _failure: None,
                )
            except RetryExhaustedError as exhausted:
                # Escalate the exhausted retry to the application boundary:
                # monotone, never dropped.
                escalated = wrap_boundary_failure(
                    self.site, exhausted, scope=ErrorScope.APPLICATION
                )
                self._last_error = escalated
                self._diagnose(escalated)
                raise escalated from exhausted
            except AvuiError:
                raise
            else:
                return BoundaryResult(
                    BoundaryStatus.COMPLETED, value=value, error=error,
                    policy=decision,
                    # The initial failed attempt ran outside the retry loop.
                    attempts=retries[0] + 1,
                )
        if decision is BoundaryPolicy.SHUTDOWN:
            escalated = wrap_boundary_failure(
                self.site, error, scope=ErrorScope.APPLICATION
            )
            self._last_error = escalated
            self._diagnose(escalated)
            raise escalated
        raise error  # PROPAGATE (the decline default)


@dataclass(frozen=True)
class EscalationOutcome:
    """Terminal state of one monotone escalation (AVUI-REL-005)."""

    contained_by: BoundaryKind
    policy: BoundaryPolicy
    error: AvuiError
    diagnostics: int


class EscalationChain:
    """Monotone error escalation from innermost boundary to the application.

    The chain is ordered innermost → outermost. Each boundary may
    decide: a boundary with no decide function applies its Table 15.1
    scope default (AVUI-REL-002) and a declined decision behaves as
    ``propagate``, moving the error one step outward, never to a lower
    scope rank. If every boundary declines, the application boundary is
    forced to ``shutdown`` — the error is
    escalated to Application scope and delivered to the terminal sink, so
    no path drops an error without a typed diagnostic (escalation
    liveness, AVUI-REL-005).
    """

    def __init__(
        self,
        boundaries: Sequence[ErrorBoundary],
        *,
        on_escalation: Callable[[AvuiError, BoundaryKind], None] | None = None,
    ) -> None:
        if not boundaries:
            raise ArgumentError(
                "escalation chain: at least one boundary is required",
                parameter="boundaries",
                source="avui.runtime.boundary.EscalationChain",
            )
        for boundary in boundaries:
            if not isinstance(boundary, ErrorBoundary):
                raise ArgumentError(
                    "escalation chain: members must be ErrorBoundary",
                    parameter="boundaries",
                    source="avui.runtime.boundary.EscalationChain",
                )
        self._boundaries = tuple(boundaries)
        self._on_escalation = on_escalation

    def escalate(self, error: BaseException) -> EscalationOutcome:
        structured = wrap_boundary_failure(self._boundaries[0].site, error)
        diagnostics = 0
        current = structured
        rank = escalation_rank(self._boundaries[0].site.scope)
        for boundary in self._boundaries:
            if escalation_rank(boundary.site.scope) < rank:
                raise ArgumentError(
                    "escalation chain: boundary order must be monotone",
                    parameter="boundaries",
                    source="avui.runtime.boundary.EscalationChain",
                )
            rank = max(rank, escalation_rank(boundary.site.scope))
            current = wrap_boundary_failure(boundary.site, current)
            diagnostics += 1
            boundary._diagnose(current)
            if self._on_escalation is not None:
                self._on_escalation(current, boundary.site.kind)
            decision: BoundaryPolicy | None
            if boundary._decide is None:
                decision = _table_15_1_default_policy(
                    current, boundary._retry_policy is not None
                )
            else:
                decision = boundary._decide(current)
            if decision in (
                BoundaryPolicy.REPLACE, BoundaryPolicy.DISABLE,
                BoundaryPolicy.SHUTDOWN,
            ):
                assert decision is not None
                if decision is BoundaryPolicy.SHUTDOWN:
                    current = wrap_boundary_failure(
                        boundary.site, current, scope=ErrorScope.APPLICATION
                    )
                    boundary._diagnose(current)
                    diagnostics += 1
                return EscalationOutcome(
                    contained_by=boundary.site.kind,
                    policy=decision,
                    error=current,
                    diagnostics=diagnostics,
                )
            # RETRY and PROPAGATE (declines) continue the monotone walk.
        # Liveness: the application boundary decides even when it declined.
        terminal = self._boundaries[-1]
        current = wrap_boundary_failure(
            terminal.site, current, scope=ErrorScope.APPLICATION
        )
        terminal._diagnose(current)
        return EscalationOutcome(
            contained_by=BoundaryKind.APPLICATION,
            policy=BoundaryPolicy.SHUTDOWN,
            error=current,
            diagnostics=diagnostics + 1,
        )


@dataclass(frozen=True)
class QuarantinePolicy:
    """Circuit/quarantine thresholds for one boundary (§15.1.5)."""

    threshold: int = 3
    reset_after_ms: int = 30_000
    half_open_successes: int = 1

    def __post_init__(self) -> None:
        for name in ("threshold", "reset_after_ms", "half_open_successes"):
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool) or value < 1:
                raise ArgumentError(
                    f"quarantine policy: {name} must be a positive integer",
                    parameter=name,
                    source=_SOURCE,
                )


class QuarantinedError(AvuiError):
    """Fail-fast rejection raised while a boundary circuit is open."""

    default_code = BOUNDARY_QUARANTINED_CODE
    default_retry_safe = True
    default_remediation = (
        "Wait for the quarantine reset window before retrying the operation."
    )


class QuarantineGuard:
    """Closed → open → half-open circuit guarding one boundary."""

    def __init__(self, policy: QuarantinePolicy,
                 clock: RetryClock | None = None) -> None:
        if not isinstance(policy, QuarantinePolicy):
            raise ArgumentError(
                "quarantine: policy must be a QuarantinePolicy",
                parameter="policy",
                source="avui.runtime.boundary.QuarantineGuard",
            )
        self.policy = policy
        self._clock = clock if clock is not None else VirtualRetryClock()
        self.state = CircuitState.CLOSED
        self.consecutive_failures = 0
        self.half_open_successes = 0
        self._opened_at_ms: int | None = None

    def reset(self) -> None:
        self.state = CircuitState.CLOSED
        self.consecutive_failures = 0
        self.half_open_successes = 0
        self._opened_at_ms = None

    def admit(self) -> None:
        """Fail fast while the circuit is open; may move to half-open."""

        if self.state is CircuitState.CLOSED:
            return
        now = self._clock.now_ms()
        if (
            self.state is CircuitState.OPEN
            and now - (self._opened_at_ms or 0) >= self.policy.reset_after_ms
        ):
            self.state = CircuitState.HALF_OPEN
            self.half_open_successes = 0
            return
        if self.state is CircuitState.OPEN:
            raise QuarantinedError(
                "boundary circuit is open; retry after the reset window",
                context={
                    "consecutive_failures": self.consecutive_failures,
                    "remaining_ms": max(
                        0,
                        self.policy.reset_after_ms
                        - (now - (self._opened_at_ms or 0)),
                    ),
                },
            )
        # HALF_OPEN: a single probe is allowed through.

    def record_success(self) -> None:
        if self.state is CircuitState.HALF_OPEN:
            self.half_open_successes += 1
            if self.half_open_successes >= self.policy.half_open_successes:
                self.reset()
                return
        self.consecutive_failures = 0

    def record_failure(self) -> None:
        if self.state is CircuitState.HALF_OPEN:
            self.state = CircuitState.OPEN
            self._opened_at_ms = self._clock.now_ms()
            self.consecutive_failures += 1
            self.half_open_successes = 0
            return
        self.consecutive_failures += 1
        if self.consecutive_failures >= self.policy.threshold:
            self.state = CircuitState.OPEN
            self._opened_at_ms = self._clock.now_ms()


@dataclass(frozen=True)
class SiblingOutcome:
    """Per-sibling result of a containment group."""

    name: str
    completed: bool


@dataclass(frozen=True)
class SiblingRunResult:
    """Group result: failed siblings never abort the remaining ones."""

    outcomes: tuple[SiblingOutcome, ...]
    diagnostics: tuple[AvuiError, ...]

    @property
    def ok(self) -> bool:
        return all(outcome.completed for outcome in self.outcomes)


@dataclass(frozen=True)
class SiblingOperation:
    """One entry of a sibling group: operation plus optional cleanup."""

    name: str
    operation: Callable[[], Any]
    cleanup: Callable[[], None] | None = field(default=None)


def _diagnose_cleanup_failure(
    boundary: ErrorBoundary,
    item: SiblingOperation,
    error: Exception,
    after: bool,
    diagnostics: list[AvuiError],
) -> None:
    """Contain one raising cleanup as a separate typed diagnostic.

    A cleanup failure never masks the sibling's own failure (AVUI-REL-005).
    """

    cleanup = AvuiError(
        f"cleanup for '{item.name}' failed "
        + ("after completion" if after else "during containment"),
        code=BOUNDARY_ERROR_CODE,
        scope=boundary.site.scope,
        retry_safe=False,
        context={
            "boundary": {
                "kind": boundary.site.kind.value,
                "name": boundary.site.name,
            },
            "cleanup": True,
            "sibling": item.name,
        },
        causes=[{
            "type": "cleanup",
            "message": _free_text(str(error), "cleanup cause"),
        }],
    )
    diagnostics.append(cleanup)
    boundary._diagnose(cleanup)


def run_sibling_group(
    boundary: ErrorBoundary,
    operations: Sequence[SiblingOperation],
) -> SiblingRunResult:
    """Run every sibling regardless of earlier failures.

    A failing sibling is contained: its cleanup runs (a raising cleanup is
    itself contained as a separate typed diagnostic and never masks the
    original failure), and the remaining siblings still execute. Every
    failure is delivered to the boundary's diagnostic sink — none is
    dropped (AVUI-REL-005).
    """

    if not isinstance(boundary, ErrorBoundary):
        raise ArgumentError(
            "sibling group: boundary must be an ErrorBoundary",
            parameter="boundary",
            source="avui.runtime.boundary.run_sibling_group",
        )
    outcomes: list[SiblingOutcome] = []
    diagnostics: list[AvuiError] = []
    for item in operations:
        if not isinstance(item, SiblingOperation):
            raise ArgumentError(
                "sibling group: entries must be SiblingOperation",
                parameter="operations",
                source="avui.runtime.boundary.run_sibling_group",
            )
        try:
            item.operation()
        except Exception as error:  # noqa: BLE001 - containment point
            structured = wrap_boundary_failure(boundary.site, error)
            diagnostics.append(structured)
            boundary._diagnose(structured)
            if item.cleanup is not None:
                try:
                    item.cleanup()
                except Exception as cleanup_error:  # noqa: BLE001
                    _diagnose_cleanup_failure(
                        boundary, item, cleanup_error, False, diagnostics
                    )
            outcomes.append(
                SiblingOutcome(name=item.name, completed=False)
            )
            continue
        if item.cleanup is not None:
            try:
                item.cleanup()
            except Exception as cleanup_error:  # noqa: BLE001
                _diagnose_cleanup_failure(
                    boundary, item, cleanup_error, True, diagnostics
                )
        outcomes.append(SiblingOutcome(name=item.name, completed=True))
    return SiblingRunResult(
        outcomes=tuple(outcomes), diagnostics=tuple(diagnostics)
    )
