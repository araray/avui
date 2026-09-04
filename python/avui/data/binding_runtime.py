"""Scoped, bounded one-way binding delivery (AVUI-DAT-032/034/037)."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, replace
from enum import Enum
import math
from threading import RLock
from typing import TypeAlias, TypeVar, cast
import weakref

from avui.errors import ArgumentError
from avui.runtime import (
    Clock,
    Event,
    Lane,
    Message,
    PostResult,
    RuntimeQueue,
    Scheduler,
    Scope,
    ScopeKind,
)
from avui.widget.presentation import PresentationState
from avui.widget.property import PropertyAssignStatus

from .backpressure import (
    BindingOverflow,
    BindingPush,
    BindingQueue,
    BindingQueueConfig,
    BindingQueueCounters,
    UpdateMode,
)
from .binding import (
    MAX_BINDING_ERROR_TEXT_BYTES,
    NO_FALLBACK,
    BindingDeclaration,
    BindingDirection,
    BindingError,
    BindingErrorRecord,
    BindingRefKind,
    ErrorPolicy,
    NullPolicy,
)
from .binding_resolution import BindingContext, ResolvedBinding, resolve_binding
from .freshness import evaluate_provider_freshness, presentation_for_evaluation
from .manager import SampleDisposition
from .models import (
    JsonValue,
    JsonPointerSegment,
    MergePolicy,
    Model,
    ModelPathSegment,
    ModelError,
    json_type_matches,
    json_type_name,
)
from .parsers import sanitize_for_parsing
from .sample import Sample, SampleQuality
from .transform_executor import TransformExecutor
from .transforms import TransformPlacement, TransformRegistry


MAX_BINDING_ERRORS = 32
BINDING_PUMP_RECOVERY_MS = 50
_UNSET = object()

BindingErrorSink: TypeAlias = Callable[[BindingErrorRecord], None]
_DeliveryResult = TypeVar("_DeliveryResult")


def _bounded_binding_error_message(message: str) -> str:
    scan_limit = MAX_BINDING_ERROR_TEXT_BYTES * 4
    input_truncated = len(message) > scan_limit
    safe = sanitize_for_parsing(message[:scan_limit])
    encoded = safe.encode("utf-8")
    if input_truncated or len(encoded) > MAX_BINDING_ERROR_TEXT_BYTES:
        suffix = "…"
        prefix = encoded[: MAX_BINDING_ERROR_TEXT_BYTES - len(suffix.encode())]
        safe = prefix.decode("utf-8", errors="ignore") + suffix
    return safe or "binding update failed"


@dataclass(frozen=True, slots=True)
class _DetachedClock:
    now_ms: int = 0


@dataclass(frozen=True, slots=True)
class BindingServices:
    """Application services used by one live binding.

    A binding scope is optional for low-level embeddings, but application
    owners should supply a ``ScopeKind.BINDING`` child so teardown detaches
    subscriptions even when the binding object remains referenced elsewhere.
    """

    queue: RuntimeQueue
    clock: Clock
    scope: Scope | None = None
    scheduler: Scheduler | None = None
    transform_executor: TransformExecutor | None = None
    error_sink: BindingErrorSink | None = None
    error_boundary: BindingErrorSink | None = None
    transform_timeout_ms: int = 30_000

    def __post_init__(self) -> None:
        if not isinstance(self.queue, RuntimeQueue):
            raise ArgumentError(
                "binding services queue must be a RuntimeQueue",
                parameter="queue",
                source="avui.data.BindingServices",
            )
        now_ms = getattr(self.clock, "now_ms", None)
        if type(now_ms) is not int or now_ms < 0:
            raise ArgumentError(
                "binding services clock must expose non-negative now_ms",
                parameter="clock",
                source="avui.data.BindingServices",
            )
        if self.scope is not None:
            if not isinstance(self.scope, Scope):
                raise ArgumentError(
                    "binding services scope must be a Scope or None",
                    parameter="scope",
                    source="avui.data.BindingServices",
                )
            if self.scope.kind is not ScopeKind.BINDING:
                raise BindingError("binding services scope must have binding kind")
            if self.scope.torn_down:
                raise BindingError("binding services scope is already torn down")
        if self.scheduler is not None and not isinstance(self.scheduler, Scheduler):
            raise ArgumentError(
                "binding services scheduler must be a Scheduler or None",
                parameter="scheduler",
                source="avui.data.BindingServices",
            )
        if self.transform_executor is not None and not isinstance(
            self.transform_executor, TransformExecutor
        ):
            raise ArgumentError(
                "binding services transform executor must be a TransformExecutor "
                "or None",
                parameter="transform_executor",
                source="avui.data.BindingServices",
            )
        if type(self.transform_timeout_ms) is not int or self.transform_timeout_ms <= 0:
            raise ArgumentError(
                "binding transform timeout must be a positive integer",
                parameter="transform_timeout_ms",
                source="avui.data.BindingServices",
            )
        for name in ("error_sink", "error_boundary"):
            callback = getattr(self, name)
            if callback is not None and not callable(callback):
                raise ArgumentError(
                    f"binding services {name} must be callable or None",
                    parameter=name,
                    source="avui.data.BindingServices",
                )


@dataclass(frozen=True, slots=True)
class BindingCounters:
    updates: int = 0
    errors: int = 0
    null_skips: int = 0
    error_samples: int = 0
    consecutive_failures: int = 0
    worker_submitted: int = 0
    worker_rejected: int = 0
    worker_completed: int = 0
    pump_queue_rejected: int = 0
    pump_recovered: int = 0
    worker_queue_rejected: int = 0
    worker_timed_out: int = 0
    worker_late_discarded: int = 0


class BindingReevaluationOutcome(str, Enum):
    QUEUED = "queued"
    APPLIED = "applied"
    NO_SOURCE_VALUE = "no-source-value"
    BACKPRESSURED = "backpressured"
    DISABLED = "disabled"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class BindingReevaluation:
    revision: int
    outcome: BindingReevaluationOutcome


@dataclass(frozen=True, slots=True)
class _TransformOutcome:
    ok: bool
    value: JsonValue
    sequence: int
    error: str = ""
    received_type: str = ""
    transform_name: str | None = None
    transform_index: int | None = None


@dataclass(frozen=True, slots=True)
class _WorkerRun:
    generation: int
    sequence: int
    input_type: str
    transform_name: str
    transform_index: int
    timeout_timer: int


@dataclass(slots=True)
class _BindingCallbackLease:
    binding: Binding | None


def _path_value(value: JsonValue, path: tuple[ModelPathSegment, ...]) -> JsonValue:
    current: JsonValue = value
    for segment in path:
        if isinstance(segment, JsonPointerSegment):
            if isinstance(current, dict):
                if segment.token not in current:
                    return None
                current = current[segment.token]
                continue
            if isinstance(current, list):
                token = segment.token
                if (
                    not token
                    or (len(token) > 1 and token.startswith("0"))
                    or not token.isascii()
                    or not token.isdigit()
                ):
                    return None
                index = int(token)
                if index >= len(current):
                    return None
                current = current[index]
                continue
            return None
        if type(segment) is int:
            if type(current) is not list or segment >= len(current):
                return None
            current = current[segment]
            continue
        if type(current) is not dict or segment not in current:
            return None
        current = current[segment]
    return deepcopy(current)


def _json_equal(left: object, right: object) -> bool:
    if type(left) in {int, float} and type(right) in {int, float}:
        return float(cast(int | float, left)) == float(cast(int | float, right))
    if type(left) is not type(right):
        return False
    if type(left) is list:
        right_list = cast(list[object], right)
        return len(left) == len(right_list) and all(
            _json_equal(item, right_list[index])
            for index, item in enumerate(cast(list[object], left))
        )
    if type(left) is dict:
        left_dict = cast(dict[str, object], left)
        right_dict = cast(dict[str, object], right)
        return left_dict.keys() == right_dict.keys() and all(
            _json_equal(value, right_dict[key]) for key, value in left_dict.items()
        )
    return left == right


class Binding:
    """One resolved, subscribed, bounded binding in any declared direction."""

    def __init__(
        self,
        declaration: BindingDeclaration,
        context: BindingContext,
        services: BindingServices,
        transforms: TransformRegistry,
    ) -> None:
        if not isinstance(services, BindingServices):
            raise ArgumentError(
                "binding runtime requires BindingServices",
                parameter="services",
                source="avui.data.Binding",
            )
        resolved = resolve_binding(declaration, context, transforms)
        if declaration.queue_overflow is BindingOverflow.PAUSE_UPSTREAM:
            if resolved.source.kind is not BindingRefKind.PROVIDER:
                raise BindingError(
                    f"binding {declaration.id!r}: pause-upstream requires "
                    "a provider source"
                )
            if (
                resolved.provider is None
                or not resolved.provider.supports_flow_control()
            ):
                provider_id = resolved.source.id
                raise BindingError(
                    f"binding {declaration.id!r}: provider {provider_id!r} does "
                    "not support pause-upstream flow control"
                )
        if (
            (
                declaration.stale_after is not None
                and resolved.provider is not None
                and resolved.target_data_widget is not None
            )
            or declaration.update_mode is UpdateMode.WINDOW
        ) and services.scheduler is None:
            feature = (
                "window update mode"
                if declaration.update_mode is UpdateMode.WINDOW
                else "binding stale_after"
            )
            raise BindingError(
                f"binding {declaration.id!r}: {feature} requires a runtime scheduler"
            )
        mode = declaration.update_mode
        if mode is UpdateMode.LATEST_VALUE and declaration.merge is MergePolicy.APPEND:
            mode = UpdateMode.EVERY_SAMPLE
        self._declaration = declaration
        self._context = context
        self._services = services
        self._resolved = resolved
        self._requires_worker = any(
            transform.placement is TransformPlacement.MANAGED_WORKER
            for transform in resolved.chain
        )
        if self._requires_worker and services.transform_executor is None:
            raise BindingError(
                f"binding {declaration.id!r}: managed-worker transform requires "
                "a bounded transform executor"
            )
        if self._requires_worker and services.scheduler is None:
            raise BindingError(
                f"binding {declaration.id!r}: managed-worker transform requires "
                "a runtime scheduler for completion recovery"
            )
        self._address = ""
        self._queue = BindingQueue(
            BindingQueueConfig(
                depth=declaration.queue_depth,
                overflow=declaration.queue_overflow,
                mode=mode,
                sample_n=declaration.sample_n,
            )
        )
        self._enabled = True
        self._applying = False
        self._pump_posted = False
        self._worker_in_flight = False
        self._worker_run: _WorkerRun | None = None
        self._next_worker_generation = 1
        self._generation = 0
        self._reevaluation_revision = 0
        self._last_reevaluation_outcome: BindingReevaluationOutcome | None = None
        self._sample_subscription = 0
        self._state_subscription = 0
        self._model_subscription = 0
        self._source_widget_observer = 0
        self._target_widget_observer = 0
        self._target_model_subscription = 0
        self._last_source_model_value: object = _UNSET
        self._last_target_model_value: object = _UNSET
        self._stale_timer = 0
        self._window_timer = 0
        self._pump_recovery_timer = 0
        self._last_error = ""
        self._counters = BindingCounters()
        self._counter_lock = RLock()
        self._errors: deque[BindingErrorRecord] = deque(maxlen=MAX_BINDING_ERRORS)
        self._delivery_depth = 0
        self._release_pending = False
        self._runtime_released = False
        self._detaching = False
        self._callback_lease = _BindingCallbackLease(self)
        scope_cleanup = 0
        if services.scope is not None:
            lease = self._callback_lease

            def detach_owner() -> None:
                binding = lease.binding
                if binding is not None:
                    binding.detach()

            scope_cleanup = services.scope.on_cleanup(detach_owner)
        try:
            self._subscribe_source()
        except BaseException as error:
            cleanup_errors: list[BaseException] = []
            try:
                self.detach()
            except BaseException as cleanup_error:
                cleanup_errors.append(cleanup_error)
            if services.scope is not None:
                try:
                    services.scope.remove_cleanup(scope_cleanup)
                except BaseException as cleanup_error:
                    cleanup_errors.append(cleanup_error)
            if cleanup_errors:
                raise BaseExceptionGroup(
                    "binding construction and cleanup failed",
                    [error, *cleanup_errors],
                )
            raise

    @property
    def declaration(self) -> BindingDeclaration:
        return self._declaration

    @property
    def resolved(self) -> ResolvedBinding:
        return self._resolved

    @property
    def id(self) -> str:
        return self._declaration.id

    @property
    def address(self) -> str:
        return self._address

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def counters(self) -> BindingCounters:
        with self._counter_lock:
            return self._counters

    @property
    def queue_counters(self) -> BindingQueueCounters:
        return self._queue.counters

    @property
    def errors(self) -> tuple[BindingErrorRecord, ...]:
        return tuple(self._errors)

    @property
    def reevaluation_revision(self) -> int:
        return self._reevaluation_revision

    @property
    def last_reevaluation_outcome(self) -> BindingReevaluationOutcome | None:
        return self._last_reevaluation_outcome

    def _set_address(self, address: str) -> None:
        if not isinstance(address, str) or not address:
            raise BindingError("binding runtime address must be non-empty")
        if self._address:
            raise BindingError(f"binding {self.id!r}: address is already assigned")
        self._address = address

    def _bump(self, name: str) -> None:
        with self._counter_lock:
            self._counters = replace(
                self._counters,
                **{name: getattr(self._counters, name) + 1},
            )

    def _guard_delivery(
        self, callback: Callable[[], _DeliveryResult]
    ) -> _DeliveryResult:
        self._delivery_depth += 1
        try:
            return callback()
        finally:
            self._delivery_depth -= 1
            if self._delivery_depth == 0 and self._release_pending:
                self._release_runtime()

    def _release_runtime(self) -> None:
        if self._runtime_released:
            return
        resolved = self._resolved
        transform_timeout_ms = self._services.transform_timeout_ms
        self._queue.clear()
        self._context = BindingContext()
        self._services = BindingServices(
            RuntimeQueue(),
            _DetachedClock(),
            transform_timeout_ms=transform_timeout_ms,
        )
        self._resolved = ResolvedBinding(
            source=resolved.source,
            target=resolved.target,
            source_path=resolved.source_path,
            chain=(),
            effective_type=resolved.effective_type,
        )
        self._requires_worker = False
        self._applying = False
        self._pump_posted = False
        self._worker_in_flight = False
        self._worker_run = None
        self._last_source_model_value = _UNSET
        self._last_target_model_value = _UNSET
        self._release_pending = False
        self._runtime_released = True

    def _subscribe_source(self) -> None:
        forward = self._declaration.direction is not BindingDirection.ONE_WAY_TO_SOURCE
        lease = self._callback_lease
        if self._resolved.source.kind is BindingRefKind.PROVIDER:
            providers = self._context.providers
            if providers is None:
                raise BindingError(
                    "resolved provider binding lost its manager",
                    code="runtime.binding_invariant",
                    context={"binding_id": self.id, "endpoint": "provider-source"},
                    remediation="Rebuild the binding against a live provider manager.",
                )
            subscribe = (
                providers.subscribe_flow
                if self._queue.config.overflow is BindingOverflow.PAUSE_UPSTREAM
                else providers.subscribe
            )

            def receive_sample(sample: Sample) -> SampleDisposition:
                binding = lease.binding
                if binding is None:
                    return SampleDisposition.ACCEPTED
                return binding._guard_delivery(lambda: binding._on_sample(sample))

            def receive_state(event: Event) -> None:
                binding = lease.binding
                if binding is not None:
                    binding._guard_delivery(lambda: binding._on_state_event(event))

            self._sample_subscription = subscribe(
                self._resolved.source.id, receive_sample
            )
            self._state_subscription = providers.subscribe_state(
                self._resolved.source.id, receive_state
            )
            self.refresh_freshness()
        elif self._resolved.source.kind is BindingRefKind.MODEL:
            model = self._resolved.source_model
            if model is None:
                raise BindingError(
                    "resolved model binding lost its source",
                    code="runtime.binding_invariant",
                    context={"binding_id": self.id, "endpoint": "model-source"},
                    remediation="Re-resolve the binding against a live source model.",
                )
            if forward:
                self._last_source_model_value = model.value_at(
                    self._resolved.source.path
                )

                def source_model_changed(_changed: Model) -> None:
                    binding = lease.binding
                    if binding is not None:
                        binding._guard_delivery(binding._on_model_change)

                self._model_subscription = model.subscribe(source_model_changed)
        else:
            adapter = self._resolved.source_adapter
            if forward and adapter is not None and adapter.observe is not None:

                def source_widget_changed() -> None:
                    binding = lease.binding
                    if binding is not None:
                        binding._guard_delivery(binding._on_source_widget_change)

                self._source_widget_observer = adapter.observe(source_widget_changed)
        if self._declaration.direction is BindingDirection.ONE_WAY:
            return
        if self._resolved.target.kind is BindingRefKind.WIDGET:
            adapter = self._resolved.target_adapter
            if adapter is None or adapter.observe is None:
                raise BindingError(
                    "resolved reverse widget target is not observable",
                    code="runtime.binding_invariant",
                    context={"binding_id": self.id, "endpoint": "widget-target"},
                    remediation="Expose an observable widget target or use one-way binding.",
                )

            def target_widget_changed() -> None:
                binding = lease.binding
                if binding is not None:
                    binding._guard_delivery(binding._on_target_change)

            self._target_widget_observer = adapter.observe(target_widget_changed)
        else:
            model = self._resolved.target_model
            if model is None:
                raise BindingError(
                    "resolved reverse model target is unavailable",
                    code="runtime.binding_invariant",
                    context={"binding_id": self.id, "endpoint": "model-target"},
                    remediation="Re-resolve the binding against a live target model.",
                )
            self._last_target_model_value = model.value_at(self._resolved.target.path)

            def target_model_changed(_changed: Model) -> None:
                binding = lease.binding
                if binding is not None:
                    binding._guard_delivery(binding._on_target_change)

            self._target_model_subscription = model.subscribe(target_model_changed)

    def synchronize(self) -> None:
        """Queue the current model/widget value after graph construction."""

        self._guard_delivery(self._synchronize)

    def _synchronize(self) -> None:
        if (
            not self._enabled
            or self._declaration.direction is BindingDirection.ONE_WAY_TO_SOURCE
        ):
            return
        if self._resolved.source.kind is BindingRefKind.MODEL:
            self._on_model_change(force=True)
        elif self._resolved.source.kind is BindingRefKind.WIDGET:
            adapter = self._resolved.source_adapter
            if adapter is not None:
                self._push_value(adapter.current(), 0)

    def reevaluate(self) -> BindingReevaluation:
        """Force one direction-aware pass through the ordinary binding path."""

        return self._guard_delivery(self._reevaluate)

    def _reevaluate(self) -> BindingReevaluation:
        if self._reevaluation_revision >= 2**64 - 1:
            raise BindingError(f"binding {self.id!r}: re-evaluation revision exhausted")

        def complete(outcome: BindingReevaluationOutcome) -> BindingReevaluation:
            self._reevaluation_revision += 1
            self._last_reevaluation_outcome = outcome
            return BindingReevaluation(self._reevaluation_revision, outcome)

        if not self._enabled:
            return complete(BindingReevaluationOutcome.DISABLED)
        if self._declaration.direction is BindingDirection.ONE_WAY_TO_SOURCE:
            errors_before = self.counters.errors
            self._on_target_change(force=True)
            return complete(
                BindingReevaluationOutcome.APPLIED
                if self.counters.errors == errors_before
                else BindingReevaluationOutcome.FAILED
            )

        source = self._resolved.source
        sequence = 0
        timestamp_ms = self._services.clock.now_ms
        source_id = "avui://app/binding/provider/runtime"
        try:
            if source.kind is BindingRefKind.PROVIDER:
                self._refresh_freshness()
                provider = self._resolved.provider
                if provider is None or not provider.has_good_sample:
                    return complete(BindingReevaluationOutcome.NO_SOURCE_VALUE)
                value = provider.last_good_value
                timestamp_ms = provider.last_good_timestamp_ms
                sequence = provider.counters.samples
                source_id = provider.address
            elif source.kind is BindingRefKind.MODEL:
                model = self._resolved.source_model
                if model is None:
                    return complete(BindingReevaluationOutcome.FAILED)
                value = model.value_at(source.path)
                sequence = model.version
                self._last_source_model_value = deepcopy(value)
            else:
                adapter = self._resolved.source_adapter
                if adapter is None:
                    return complete(BindingReevaluationOutcome.FAILED)
                value = adapter.current()
        except (BindingError, ModelError, ValueError, TypeError) as error:
            self._apply_failure(f"source read failed: {error}", "unavailable", sequence)
            return complete(BindingReevaluationOutcome.FAILED)

        sample = Sample(
            value,
            timestamp_ms=timestamp_ms,
            sequence=sequence,
            source_id=source_id,
        )
        if self._queue.push(sample) is BindingPush.PAUSE_REQUESTED:
            return complete(BindingReevaluationOutcome.BACKPRESSURED)
        self._request_pump()
        return complete(BindingReevaluationOutcome.QUEUED)

    def detach(self) -> None:
        """Stop all future delivery and detach source observers, idempotently."""

        if self._detaching or (
            not self._enabled
            and not self._sample_subscription
            and not self._state_subscription
            and not self._model_subscription
            and not self._source_widget_observer
            and not self._target_widget_observer
            and not self._target_model_subscription
            and not self._stale_timer
            and not self._window_timer
            and not self._pump_recovery_timer
        ):
            return
        self._detaching = True
        errors: list[BaseException] = []

        def attempt(callback: Callable[[], object]) -> None:
            try:
                callback()
            except BaseException as error:
                errors.append(error)

        self._enabled = False
        self._callback_lease.binding = None
        self._generation += 1
        self._pump_posted = False
        if self._worker_run is not None:
            scheduler = self._services.scheduler
            timeout_timer = self._worker_run.timeout_timer
            self._worker_run = None
            self._worker_in_flight = False
            self._bump("worker_late_discarded")
            if timeout_timer and scheduler is not None:
                selected_scheduler = scheduler
                attempt(lambda: selected_scheduler.cancel(timeout_timer))
        providers = self._context.providers
        if self._sample_subscription:
            subscription = self._sample_subscription
            self._sample_subscription = 0
            if providers is not None:
                attempt(lambda: providers.unsubscribe(subscription))
        if self._state_subscription:
            subscription = self._state_subscription
            self._state_subscription = 0
            if providers is not None:
                attempt(lambda: providers.unsubscribe(subscription))
        scheduler = self._services.scheduler
        if self._stale_timer:
            timer = self._stale_timer
            self._stale_timer = 0
            if scheduler is not None:
                attempt(lambda: scheduler.cancel(timer))
        if self._window_timer:
            timer = self._window_timer
            self._window_timer = 0
            if scheduler is not None:
                attempt(lambda: scheduler.cancel(timer))
        if self._pump_recovery_timer:
            timer = self._pump_recovery_timer
            self._pump_recovery_timer = 0
            if scheduler is not None:
                attempt(lambda: scheduler.cancel(timer))
        model = self._resolved.source_model
        if self._model_subscription:
            subscription = self._model_subscription
            self._model_subscription = 0
            if model is not None:
                attempt(lambda: model.unsubscribe(subscription))
        target_model = self._resolved.target_model
        if self._target_model_subscription:
            subscription = self._target_model_subscription
            self._target_model_subscription = 0
            if target_model is not None:
                attempt(lambda: target_model.unsubscribe(subscription))
        adapter = self._resolved.source_adapter
        if self._source_widget_observer:
            observer = self._source_widget_observer
            self._source_widget_observer = 0
            if adapter is not None and adapter.unobserve is not None:
                unobserve = adapter.unobserve
                attempt(lambda: unobserve(observer))
        target_adapter = self._resolved.target_adapter
        if self._target_widget_observer:
            observer = self._target_widget_observer
            self._target_widget_observer = 0
            if target_adapter is not None and target_adapter.unobserve is not None:
                unobserve = target_adapter.unobserve
                attempt(lambda: unobserve(observer))
        self._last_source_model_value = _UNSET
        self._last_target_model_value = _UNSET
        self._release_pending = True
        if self._delivery_depth == 0:
            self._release_runtime()
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("binding detach failed", errors)

    def _on_sample(self, sample: Sample) -> SampleDisposition:
        if not self._enabled:
            return SampleDisposition.ACCEPTED
        error = sample.metadata.get("error")
        if sample.quality is SampleQuality.ERROR and isinstance(error, str):
            self._last_error = error
        elif sample.quality is SampleQuality.GOOD:
            self._last_error = ""
        self.refresh_freshness()
        if sample.quality is not SampleQuality.GOOD:
            self._bump("error_samples")
            return SampleDisposition.ACCEPTED
        if self._queue.push(sample) is BindingPush.PAUSE_REQUESTED:
            return SampleDisposition.PAUSE
        self._request_pump()
        return SampleDisposition.ACCEPTED

    def _request_pump(self) -> None:
        if self._queue.config.mode is not UpdateMode.WINDOW:
            self._post_pump()
            return
        scheduler = self._services.scheduler
        if scheduler is None:
            raise BindingError(
                "window binding lost its required scheduler",
                code="runtime.binding_invariant",
                context={"binding_id": self.id, "service": "scheduler"},
                remediation="Construct windowed bindings with a live scheduler service.",
            )
        if self._window_timer or not self._enabled:
            return
        delay_ms = max(1, math.ceil(self._declaration.update_window_seconds * 1000))
        generation = self._generation
        owner = weakref.ref(self)

        def release_window() -> None:
            binding = owner()
            if binding is None:
                return

            def deliver() -> None:
                if not binding._enabled or generation != binding._generation:
                    return
                binding._window_timer = 0
                binding._post_pump()

            binding._guard_delivery(deliver)

        self._window_timer = scheduler.call_later(
            delay_ms,
            release_window,
            self._services.scope,
        )

    def _on_state_event(self, event: Event) -> None:
        if not self._enabled:
            return
        payload = event.payload
        if isinstance(payload, dict):
            error = payload.get("error")
            if isinstance(error, str):
                self._last_error = error
        self.refresh_freshness()

    def refresh_freshness(self) -> None:
        """Project provider lifecycle and monotonic age onto a data target."""

        self._guard_delivery(self._refresh_freshness)

    def _refresh_freshness(self) -> None:
        if not self._enabled:
            return
        provider = self._resolved.provider
        data_widget = self._resolved.target_data_widget
        if provider is None or data_widget is None:
            return
        evaluation = evaluate_provider_freshness(
            provider,
            self._services.clock.now_ms,
            self._binding_stale_after_ms(),
        )
        data_widget.set_presentation_state(
            presentation_for_evaluation(evaluation), self._last_error
        )
        self._arm_stale_timer(evaluation.effective_stale_after_ms)

    def _binding_stale_after_ms(self) -> int | None:
        seconds = self._declaration.stale_after
        if seconds is None:
            return None
        milliseconds = seconds * 1000.0
        if not math.isfinite(milliseconds) or milliseconds >= 2**63 - 1:
            return 2**63 - 1
        return max(1, math.floor(milliseconds + 0.5))

    def _arm_stale_timer(self, stale_after_ms: int | None) -> None:
        scheduler = self._services.scheduler
        if self._stale_timer and scheduler is not None:
            scheduler.cancel(self._stale_timer)
            self._stale_timer = 0
        provider = self._resolved.provider
        if (
            scheduler is None
            or provider is None
            or not provider.has_good_sample
            or stale_after_ms is None
        ):
            return
        evaluation = evaluate_provider_freshness(
            provider,
            self._services.clock.now_ms,
            self._binding_stale_after_ms(),
        )
        if evaluation.freshness is SampleQuality.STALE:
            return
        deadline = provider.last_good_timestamp_ms + stale_after_ms + 1
        generation = self._generation
        owner = weakref.ref(self)

        def stale_if_due() -> None:
            binding = owner()
            if binding is None:
                return

            def deliver() -> None:
                if not binding._enabled or generation != binding._generation:
                    return
                binding._stale_timer = 0
                binding._refresh_freshness()

            binding._guard_delivery(deliver)

        self._stale_timer = scheduler.call_at(
            deadline,
            stale_if_due,
            self._services.scope,
        )

    def _on_model_change(self, *, force: bool = False) -> None:
        if (
            not self._enabled
            or self._applying
            or self._declaration.direction is BindingDirection.ONE_WAY_TO_SOURCE
        ):
            return
        model = self._resolved.source_model
        if model is None:
            return
        try:
            value = model.value_at(self._resolved.source.path)
        except (BindingError, ModelError, ValueError, TypeError) as error:
            self._apply_failure(
                f"source read failed: {error}", "unavailable", model.version
            )
            return
        if (
            not force
            and self._last_source_model_value is not _UNSET
            and _json_equal(value, self._last_source_model_value)
        ):
            return
        self._last_source_model_value = deepcopy(value)
        self._push_value(value, model.version)

    def _on_source_widget_change(self) -> None:
        if (
            not self._enabled
            or self._applying
            or self._declaration.direction is BindingDirection.ONE_WAY_TO_SOURCE
        ):
            return
        adapter = self._resolved.source_adapter
        if adapter is not None:
            try:
                value = adapter.current()
            except (BindingError, ModelError, ValueError, TypeError) as error:
                self._apply_failure(f"source read failed: {error}", "unavailable", None)
                return
            self._push_value(value, 0)

    def _on_target_change(self, *, force: bool = False) -> None:
        if (
            not self._enabled
            or self._applying
            or self._declaration.direction is BindingDirection.ONE_WAY
        ):
            return
        if self._resolved.target.kind is BindingRefKind.WIDGET:
            adapter = self._resolved.target_adapter
            if adapter is None:
                return
            try:
                value = adapter.current()
            except (BindingError, ModelError, ValueError, TypeError) as error:
                self._apply_failure(
                    f"write-back read failed: {error}", "unavailable", None
                )
                return
        else:
            model = self._resolved.target_model
            if model is None:
                return
            try:
                value = model.value_at(self._resolved.target.path)
            except (BindingError, ModelError, ValueError, TypeError) as error:
                self._apply_failure(
                    f"write-back read failed: {error}", "unavailable", None
                )
                return
            if (
                not force
                and self._last_target_model_value is not _UNSET
                and _json_equal(value, self._last_target_model_value)
            ):
                return
            self._last_target_model_value = deepcopy(value)
        self._write_back(value)

    def _push_value(self, value: JsonValue, sequence: int) -> None:
        sample = Sample(
            value,
            timestamp_ms=self._services.clock.now_ms,
            sequence=sequence,
            source_id="avui://app/binding/provider/runtime",
        )
        if self._queue.push(sample) is not BindingPush.PAUSE_REQUESTED:
            self._request_pump()

    def _post_pump(self) -> None:
        if self._pump_posted or not self._enabled:
            return
        self._pump_posted = True
        generation = self._generation
        owner = weakref.ref(self)

        def run() -> None:
            binding = owner()
            if binding is None:
                return

            def deliver() -> None:
                if not binding._enabled or generation != binding._generation:
                    return
                binding._deliver_pump(recovered=False)

            binding._guard_delivery(deliver)

        result = self._services.queue.post(
            Message(
                Lane.PROVIDER,
                run,
                coalesce_key=f"binding-drain:{self.id}",
            )
        )
        if result is PostResult.REJECTED:
            self._pump_posted = False
            self._bump("pump_queue_rejected")
        self._arm_pump_recovery()

    def _deliver_pump(self, *, recovered: bool) -> None:
        self._pump_posted = False
        if not self._enabled or self._queue.empty or self._worker_in_flight:
            self._maybe_cancel_pump_recovery()
            return
        if recovered:
            self._bump("pump_recovered")
        self._pump()
        self._maybe_cancel_pump_recovery()

    def _arm_pump_recovery(self) -> None:
        scheduler = self._services.scheduler
        if (
            scheduler is None
            or self._pump_recovery_timer
            or not self._enabled
            or self._queue.empty
            or self._worker_in_flight
        ):
            return
        owner = weakref.ref(self)

        def recover() -> None:
            binding = owner()
            if binding is not None:
                binding._guard_delivery(binding._recover_pump)

        self._pump_recovery_timer = scheduler.call_later(
            BINDING_PUMP_RECOVERY_MS,
            recover,
            self._services.scope,
        )

    def _maybe_cancel_pump_recovery(self) -> None:
        scheduler = self._services.scheduler
        if (
            scheduler is None
            or not self._pump_recovery_timer
            or (self._enabled and not self._queue.empty and not self._worker_in_flight)
        ):
            return
        if scheduler.cancel(self._pump_recovery_timer):
            self._pump_recovery_timer = 0

    def _recover_pump(self) -> None:
        self._pump_recovery_timer = 0
        if self._enabled and not self._queue.empty and not self._worker_in_flight:
            self._deliver_pump(recovered=True)

    def _pump(self) -> None:
        if self._worker_in_flight:
            return
        window = self._queue.config.mode is UpdateMode.WINDOW

        def resume_upstream() -> None:
            providers = self._context.providers
            if (
                self._sample_subscription
                and self._queue.config.overflow is BindingOverflow.PAUSE_UPSTREAM
                and providers is not None
            ):
                providers.resume(self._sample_subscription)

        while self._enabled:
            sample = self._queue.pop()
            if sample is None:
                return
            resume_upstream()
            if self._deliver(sample):
                return
            if window:
                return

    def _deliver(self, sample: Sample) -> bool:
        value = sample.value
        if (
            self._resolved.source.kind is BindingRefKind.PROVIDER
            and self._resolved.source_path
        ):
            if self._resolved.source.path == "records" and isinstance(value, list):
                # Record providers project their raw batch through the canonical
                # ``.records`` spelling used by both declarative and code APIs.
                pass
            elif self._queue.config.mode is UpdateMode.WINDOW and isinstance(
                value, list
            ):
                value = [
                    _path_value(item, self._resolved.source_path) for item in value
                ]
            else:
                value = _path_value(value, self._resolved.source_path)
        if value is None:
            if self._declaration.on_null is NullPolicy.SKIP:
                self._bump("null_skips")
                return False
            if self._declaration.on_null is NullPolicy.FALLBACK:
                value = cast(JsonValue, deepcopy(self._declaration.fallback))
            else:
                self._apply_failure(
                    "null or missing source value", "null", sample.sequence
                )
                return False
        return self._continue_transforms(value, sample.sequence, 0)

    def _continue_transforms(
        self, value: JsonValue, sequence: int, next_index: int
    ) -> bool:
        """Run inline members and pause only at a managed chain member."""

        for index in range(next_index, len(self._resolved.chain)):
            transform = self._resolved.chain[index]
            if transform.placement is TransformPlacement.MANAGED_WORKER:
                return self._submit_transform(value, sequence, index)
            transformed = transform.apply(value)
            if not transformed.ok:
                self._apply_failure(
                    transformed.error,
                    json_type_name(value),
                    sequence,
                    transform.spelling,
                    index,
                )
                return False
            value = cast(JsonValue, transformed.value)
        self._finish_delivery(value, sequence)
        return False

    def _submit_transform(self, value: JsonValue, sequence: int, index: int) -> bool:
        executor = self._services.transform_executor
        transform = self._resolved.chain[index]
        if executor is None:
            self._bump("worker_rejected")
            self._apply_failure(
                "transform.worker_unavailable: managed transform executor is "
                "unavailable",
                json_type_name(value),
                sequence,
                transform.spelling,
                index,
            )
            return False
        queue = self._services.queue
        owner = weakref.ref(self)
        generation = self._generation
        worker_generation = self._next_worker_generation
        self._next_worker_generation += 1
        input_type = json_type_name(value)

        def run() -> None:
            try:
                transformed = transform.apply(value)
                outcome = _TransformOutcome(
                    transformed.ok,
                    cast(JsonValue, transformed.value) if transformed.ok else None,
                    sequence,
                    "" if transformed.ok else transformed.error,
                    json_type_name(value),
                    transform.spelling,
                    index,
                )
            except BaseException as error:
                outcome = _TransformOutcome(
                    False,
                    None,
                    sequence,
                    "transform.failure: managed transform raised "
                    f"{type(error).__name__}: {error}",
                    json_type_name(value),
                    transform.spelling,
                    index,
                )

            def finish() -> None:
                binding = owner()
                if (
                    binding is not None
                    and binding._enabled
                    and binding._generation == generation
                ):
                    binding._guard_delivery(
                        lambda: binding._finish_worker_transform(
                            worker_generation, outcome
                        )
                    )

            result = queue.post(Message(Lane.PROVIDER, finish))
            if result is PostResult.REJECTED:
                binding = owner()
                if binding is not None:
                    binding._bump("worker_queue_rejected")

        if not executor.submit(run):
            self._bump("worker_rejected")
            self._apply_failure(
                "transform.worker_busy: managed transform executor rejected "
                "the binding update",
                input_type,
                sequence,
                transform.spelling,
                index,
            )
            return False
        self._worker_in_flight = True
        scheduler = self._services.scheduler
        assert scheduler is not None
        timeout_owner = weakref.ref(self)

        def worker_timeout() -> None:
            binding = timeout_owner()
            if binding is not None:
                binding._guard_delivery(
                    lambda: binding._on_worker_timeout(worker_generation)
                )

        timeout_timer = scheduler.call_later(
            self._services.transform_timeout_ms,
            worker_timeout,
            self._services.scope,
        )
        self._worker_run = _WorkerRun(
            worker_generation,
            sequence,
            input_type,
            transform.spelling,
            index,
            timeout_timer,
        )
        self._bump("worker_submitted")
        return True

    def _finish_worker_transform(
        self, worker_generation: int, outcome: _TransformOutcome
    ) -> None:
        run = self._worker_run
        if run is None or run.generation != worker_generation:
            return
        scheduler = self._services.scheduler
        if run.timeout_timer and scheduler is not None:
            scheduler.cancel(run.timeout_timer)
        self._worker_run = None
        self._worker_in_flight = False
        self._bump("worker_completed")
        continued_async = False
        if outcome.ok:
            next_index = (
                len(self._resolved.chain)
                if outcome.transform_index is None
                else outcome.transform_index + 1
            )
            continued_async = self._continue_transforms(
                outcome.value,
                outcome.sequence,
                next_index,
            )
        else:
            self._apply_failure(
                outcome.error,
                outcome.received_type,
                outcome.sequence,
                outcome.transform_name,
                outcome.transform_index,
            )
        if self._enabled and not continued_async:
            if (
                self._queue.config.mode is not UpdateMode.WINDOW
                or not self._window_timer
            ):
                self._pump()

    def _on_worker_timeout(self, worker_generation: int) -> None:
        run = self._worker_run
        if (
            run is None
            or run.generation != worker_generation
            or not self._worker_in_flight
        ):
            return
        self._worker_run = None
        self._worker_in_flight = False
        self._bump("worker_timed_out")
        self._bump("worker_late_discarded")
        self._apply_failure(
            "transform.worker_timeout: managed transform exceeded "
            f"{self._services.transform_timeout_ms} ms",
            run.input_type,
            run.sequence,
            run.transform_name,
            run.transform_index,
        )
        if self._enabled and (
            self._queue.config.mode is not UpdateMode.WINDOW or not self._window_timer
        ):
            self._pump()

    def _finish_delivery(self, value: JsonValue, sequence: int) -> None:
        if not json_type_matches(value, self._resolved.effective_type):
            received = json_type_name(value)
            self._apply_failure(
                f"type mismatch (expected {self._resolved.effective_type!r}, "
                f"got {received})",
                received,
                sequence,
            )
            return
        validation_error = self._validation_error(value)
        if validation_error:
            self._apply_failure(
                f"target-side validation failed: {validation_error}",
                json_type_name(value),
                sequence,
            )
            return
        self._assign(value, sequence)

    def _validation_error(self, value: JsonValue) -> str:
        rules = self._declaration.validate
        if rules is None:
            return ""
        numeric = type(value) in {int, float} and math.isfinite(
            float(cast(int | float, value))
        )
        minimum = rules.get("min")
        if (
            numeric
            and type(minimum) in {int, float}
            and math.isfinite(float(cast(int | float, minimum)))
            and float(cast(int | float, value)) < float(cast(int | float, minimum))
        ):
            return "below validate.min"
        maximum = rules.get("max")
        if (
            numeric
            and type(maximum) in {int, float}
            and math.isfinite(float(cast(int | float, maximum)))
            and float(cast(int | float, value)) > float(cast(int | float, maximum))
        ):
            return "above validate.max"
        allowed = rules.get("enum")
        if type(allowed) is list and not any(
            _json_equal(value, candidate) for candidate in allowed
        ):
            return "not in validate.enum"
        return ""

    def _assign(self, value: JsonValue, sequence: int) -> None:
        records = self._resolved.target_records
        merge = self._declaration.merge
        if records is not None and merge is not None:
            self._applying = True
            try:
                outcome = records.apply_merge(value, merge)
            finally:
                self._applying = False
            if not outcome.ok:
                self._apply_failure(outcome.error, json_type_name(value), sequence)
                return
            self._last_target_model_value = records.value_at(self._resolved.target.path)
            self._assignment_succeeded()
            return
        try:
            self._applying = True
            if self._resolved.target.kind is BindingRefKind.WIDGET:
                adapter = self._resolved.target_adapter
                if adapter is None:
                    raise BindingError("resolved widget target is unavailable")
                status = adapter.assign(value)
                if status is PropertyAssignStatus.REJECTED:
                    raise BindingError("target property rejected the assignment")
                if not isinstance(status, PropertyAssignStatus):
                    raise BindingError("target property returned an invalid status")
            else:
                model = self._resolved.target_model
                if model is None:
                    raise BindingError("resolved model target is unavailable")
                model.set_value_at(self._resolved.target.path, value)
                self._last_target_model_value = model.value_at(
                    self._resolved.target.path
                )
        except (BindingError, ModelError, ValueError, TypeError) as error:
            self._apply_failure(str(error), json_type_name(value), sequence)
            return
        finally:
            self._applying = False
        self._assignment_succeeded()

    def _write_back(self, value: JsonValue) -> None:
        try:
            self._applying = True
            if self._resolved.source.kind is BindingRefKind.MODEL:
                model = self._resolved.source_model
                if model is None:
                    raise BindingError("resolved reverse model source is unavailable")
                model.set_value_at(self._resolved.source.path, value)
                self._last_source_model_value = model.value_at(
                    self._resolved.source.path
                )
            elif self._resolved.source.kind is BindingRefKind.WIDGET:
                adapter = self._resolved.source_adapter
                if adapter is None:
                    raise BindingError("resolved reverse widget source is unavailable")
                status = adapter.assign(value)
                if status is PropertyAssignStatus.REJECTED:
                    raise BindingError("source property rejected the write-back")
                if not isinstance(status, PropertyAssignStatus):
                    raise BindingError("source property returned an invalid status")
            else:
                raise BindingError("providers do not accept binding write-back")
        except (BindingError, ModelError, ValueError, TypeError) as error:
            self._apply_failure(
                f"write-back failed: {error}",
                json_type_name(value),
                None,
            )
            return
        finally:
            self._applying = False

    def _assignment_succeeded(self) -> None:
        self._counters = replace(
            self._counters,
            updates=self._counters.updates + 1,
            consecutive_failures=0,
        )

    def _apply_failure(
        self,
        message: str,
        received_type: str,
        sequence: int | None,
        transform_name: str | None = None,
        transform_index: int | None = None,
    ) -> None:
        message = _bounded_binding_error_message(message)
        self._counters = replace(
            self._counters,
            errors=self._counters.errors + 1,
            consecutive_failures=self._counters.consecutive_failures + 1,
        )
        record = BindingErrorRecord(
            binding_id=self.id,
            source=self._declaration.source,
            target=self._declaration.target,
            received_type=received_type,
            expected_type=self._resolved.effective_type,
            policy=self._declaration.on_error,
            message=message,
            location=self._declaration.location,
            transform_name=transform_name,
            transform_index=transform_index,
            sample_sequence=sequence,
        )
        self._errors.append(record)
        if self._services.error_sink is not None:
            self._services.error_sink(record)
        policy = self._declaration.on_error
        data_widget = self._resolved.target_data_widget
        if policy is ErrorPolicy.KEEP_LAST_GOOD:
            if data_widget is not None:
                data_widget.set_presentation_state(PresentationState.STALE, message)
        elif policy is ErrorPolicy.ASSIGN_FALLBACK:
            self._assign_fallback()
        elif policy is ErrorPolicy.MARK_TARGET_ERROR:
            if data_widget is not None:
                data_widget.set_presentation_state(PresentationState.ERROR, message)
        elif policy is ErrorPolicy.DISABLE_BINDING:
            if self._counters.consecutive_failures >= self._declaration.disable_after:
                self.detach()
        elif self._services.error_boundary is not None:
            self._services.error_boundary(record)

    def _assign_fallback(self) -> None:
        fallback = self._declaration.fallback
        if fallback is NO_FALLBACK:
            return
        try:
            self._applying = True
            if self._resolved.target.kind is BindingRefKind.WIDGET:
                adapter = self._resolved.target_adapter
                if adapter is not None:
                    adapter.assign(deepcopy(fallback))
            else:
                model = self._resolved.target_model
                if model is not None:
                    model.set_value_at(
                        self._resolved.target.path,
                        deepcopy(fallback),
                    )
                    self._last_target_model_value = model.value_at(
                        self._resolved.target.path
                    )
        except (BindingError, ModelError, ValueError, TypeError):
            pass
        finally:
            self._applying = False


__all__ = [
    "BINDING_PUMP_RECOVERY_MS",
    "MAX_BINDING_ERRORS",
    "Binding",
    "BindingCounters",
    "BindingErrorSink",
    "BindingReevaluation",
    "BindingReevaluationOutcome",
    "BindingServices",
]
