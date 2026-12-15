"""Qualified-name custom-widget work delegation (AVUI-WID-034)."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from enum import Enum
import importlib
import inspect
import json
import math
import os
from threading import Lock
from types import FunctionType
from typing import Final, cast
import weakref

from avui.errors import CommandError, ValidationError

from .queue import Lane, Message, PostResult, RuntimeQueue
from .scheduler import Scheduler
from .scope import Scope
from .worker_types import (
    MAX_WORKER_CENSUS,
    MAX_WORKER_OBSERVERS,
    WORKER_EXCEPTION_KINDS,
    WORKER_TERMINAL_STATES,
    WORKER_TRANSITIONS,
    WorkerEventCounters,
    WorkerEventObserver,
    WorkerExecutionContext,
    WorkerLifecycleRecord,
    WorkerProgressCounters,
    WorkerProgressObserver,
    WorkerProgressRecord,
    WorkerSnapshot,
    WorkerState,
    installed_worker_context,
    validated_worker_deadline,
    validated_worker_progress,
    worker_group_text,
    worker_name_text,
)


WIDGET_WORKER_MAX_VALUE_BYTES: Final = 1024 * 1024
WIDGET_WORKER_MAX_NODES: Final = 100_000
WIDGET_WORKER_MAX_DEPTH: Final = 64
WIDGET_WORKER_MAX_NAME_BYTES: Final = 256
WIDGET_WORKER_DEFAULT_COMPLETION_TIMEOUT_MS: Final = 30_000

WidgetWorkerFunction = Callable[[object], object]
WidgetWorkerCompletionCallback = Callable[["WidgetWorkerCompletion"], None]


class WidgetWorkerRegistrationError(ValidationError):
    """A callable cannot cross the worker boundary by qualified name."""


def _ascii_identifier(value: str) -> bool:
    if not value:
        return False
    first = value[0]
    if not ("a" <= first <= "z" or "A" <= first <= "Z" or first == "_"):
        return False
    return all(
        "a" <= character <= "z"
        or "A" <= character <= "Z"
        or "0" <= character <= "9"
        or character == "_"
        for character in value[1:]
    )


def _qualified_name_shape(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value
        or "\x00" in value
        or len(value.encode("utf-8")) > WIDGET_WORKER_MAX_NAME_BYTES
    ):
        raise WidgetWorkerRegistrationError(
            "widget worker function name must be bounded text"
        )
    parts = value.split(".")
    if len(parts) < 2 or any(not _ascii_identifier(part) for part in parts):
        raise WidgetWorkerRegistrationError(
            "widget worker function must use an importable qualified name"
        )
    return value


def _resolve_qualified_name(value: str) -> WidgetWorkerFunction:
    selected = _qualified_name_shape(value)
    parts = selected.split(".")
    resolved: object | None = None
    for module_end in range(len(parts) - 1, 0, -1):
        module_name = ".".join(parts[:module_end])
        try:
            resolved = importlib.import_module(module_name)
        except ImportError:
            continue
        try:
            for attribute in parts[module_end:]:
                resolved = getattr(resolved, attribute)
        except AttributeError as error:
            raise WidgetWorkerRegistrationError(
                f"widget worker function {selected!r} cannot be imported"
            ) from error
        break
    if not isinstance(resolved, FunctionType):
        raise WidgetWorkerRegistrationError(
            f"widget worker function {selected!r} is not an importable function"
        )
    if resolved.__closure__ is not None:
        raise WidgetWorkerRegistrationError(
            "widget worker closures are not accepted; register an importable "
            "module or static function"
        )
    return cast(WidgetWorkerFunction, resolved)


def qualified_widget_worker_name(function: object) -> str:
    """Return an importable stable name, rejecting lambdas and closures."""

    if not isinstance(function, FunctionType):
        raise WidgetWorkerRegistrationError(
            "widget worker requires an importable function; callable objects "
            "and bound methods are not accepted"
        )
    module = function.__module__
    qualname = function.__qualname__
    if (
        not module
        or module == "__main__"
        or "<locals>" in qualname
        or "<lambda>" in qualname
        or function.__closure__ is not None
    ):
        raise WidgetWorkerRegistrationError(
            "widget worker closures and lambdas are not accepted; use an "
            "importable module or static function"
        )
    selected = _qualified_name_shape(f"{module}.{qualname}")
    if _resolve_qualified_name(selected) is not function:
        raise WidgetWorkerRegistrationError(
            "widget worker function is not reachable by its qualified name"
        )
    try:
        inspect.signature(function).bind({})
    except (TypeError, ValueError) as error:
        raise WidgetWorkerRegistrationError(
            "widget worker function must accept one JSON argument"
        ) from error
    return selected


def _validate_json(
    value: object,
    depth: int,
    nodes: list[int],
) -> None:
    nodes[0] += 1
    if nodes[0] > WIDGET_WORKER_MAX_NODES or depth > WIDGET_WORKER_MAX_DEPTH:
        raise ValueError("widget worker JSON exceeds structural bounds")
    if value is None or type(value) in {bool, str}:
        return
    if type(value) is int:
        if not -(2**63) <= value <= 2**64 - 1:
            raise ValueError("widget worker JSON integer is out of range")
        return
    if type(value) is float:
        if not math.isfinite(value):
            raise ValueError("widget worker JSON number must be finite")
        return
    if isinstance(value, list):
        for item in value:
            _validate_json(item, depth + 1, nodes)
        return
    if isinstance(value, dict):
        if any(not isinstance(key, str) for key in value):
            raise ValueError("widget worker JSON object keys must be strings")
        for item in value.values():
            _validate_json(item, depth + 1, nodes)
        return
    raise ValueError("widget worker values must be exact JSON")


def _copy_exact_json(value: object) -> object:
    _validate_json(value, 0, [0])
    try:
        encoded = json.dumps(
            value,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeError) as error:
        raise ValueError("widget worker value cannot be serialized") from error
    if len(encoded) > WIDGET_WORKER_MAX_VALUE_BYTES:
        raise ValueError("widget worker JSON exceeds the one MiB bound")
    return cast(object, json.loads(encoded))


def invoke_qualified_widget_worker(function_name: str, payload: object) -> object:
    """Invoke one named function using only isolated exact-JSON values.

    This top-level function and its arguments are spawn-compatible: process
    executors receive only the qualified name and JSON value, never a callable.
    """

    function = _resolve_qualified_name(function_name)
    selected = _copy_exact_json(payload)
    return _copy_exact_json(function(selected))


@dataclass(frozen=True, slots=True)
class WidgetWorkerRegistration:
    name: str
    origin: str


@dataclass(frozen=True, slots=True)
class WidgetWorkerRegistrationResult:
    ok: bool = False
    diagnostic: str = ""


class WidgetWorkerRegistry:
    """Stable-name registry containing no serialized callable objects."""

    def __init__(self) -> None:
        self._functions: dict[str, WidgetWorkerRegistration] = {}

    def add(
        self,
        function: object,
        origin: str,
        *,
        override_existing: bool = False,
    ) -> WidgetWorkerRegistrationResult:
        if not isinstance(origin, str) or not origin or len(origin) > 4096:
            return WidgetWorkerRegistrationResult(
                False, "widget worker function must declare a bounded origin"
            )
        if type(override_existing) is not bool:
            raise TypeError("widget worker override flag must be a boolean")
        try:
            name = qualified_widget_worker_name(function)
        except WidgetWorkerRegistrationError as error:
            return WidgetWorkerRegistrationResult(False, str(error))
        existing = self._functions.get(name)
        if existing is not None:
            both = (
                f"existing origin {existing.origin!r}, incoming origin "
                f"{origin!r}"
            )
            if not override_existing:
                return WidgetWorkerRegistrationResult(
                    False,
                    f"widget.worker.duplicate: {name!r} is already registered "
                    f"({both})",
                )
            self._functions[name] = WidgetWorkerRegistration(name, origin)
            return WidgetWorkerRegistrationResult(
                True,
                f"widget.worker.override: {name!r} registration replaced "
                f"({both})",
            )
        self._functions[name] = WidgetWorkerRegistration(name, origin)
        return WidgetWorkerRegistrationResult(True)

    def lookup(self, name: str) -> WidgetWorkerRegistration | None:
        if not isinstance(name, str):
            raise TypeError("widget worker lookup name must be a string")
        return self._functions.get(name)

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._functions))

    @property
    def size(self) -> int:
        return len(self._functions)


class WidgetWorkerErrorCode(str, Enum):
    NONE = "none"
    INVALID_FUNCTION = "invalid-function"
    UNKNOWN_FUNCTION = "unknown-function"
    INVALID_PAYLOAD = "invalid-payload"
    SATURATED = "saturated"
    CLOSED = "closed"
    FUNCTION_FAILURE = "function-failure"
    INVALID_RESULT = "invalid-result"
    COMPLETION_TIMEOUT = "completion-timeout"
    DEADLINE_EXCEEDED = "deadline-exceeded"


@dataclass(frozen=True, slots=True)
class WidgetWorkerSubmission:
    accepted: bool = False
    task_id: int = 0
    error: WidgetWorkerErrorCode = WidgetWorkerErrorCode.NONE
    diagnostic: str = ""


@dataclass(frozen=True, slots=True)
class WidgetWorkerCompletion:
    task_id: int
    function_name: str
    ok: bool
    result: object = None
    error: WidgetWorkerErrorCode = WidgetWorkerErrorCode.NONE


@dataclass(frozen=True, slots=True)
class WidgetWorkerCounters:
    submitted: int = 0
    rejected: int = 0
    completed: int = 0
    delivered: int = 0
    function_failures: int = 0
    invalid_results: int = 0
    queue_rejected: int = 0
    cancelled: int = 0
    callback_failures: int = 0
    timed_out: int = 0
    late_discarded: int = 0
    outstanding: int = 0


@dataclass(slots=True)
class _WidgetWorkerEntry:
    """One tracked widget-worker call (RUN-048/050).

    Entries persist past their terminal transition so ``snapshot`` can
    project the full lifecycle; the census counts only live states.
    ``pending_emitted`` guards the lazy admission record: whichever
    thread first moves the entry away from PENDING posts the admission
    record first, so a worker thread that starts before ``submit``
    finishes cannot strand the entry without its PENDING record.
    """

    task_id: int
    name: str
    group: str
    scope: Scope | None
    state: WorkerState = WorkerState.PENDING
    exception_kind: str = ""
    pending_emitted: bool = False
    cancel_requested: bool = False


def _entry_record(
    entry: _WidgetWorkerEntry,
    prior_state: WorkerState | None,
    new_state: WorkerState,
    exception_kind: str = "",
) -> WorkerLifecycleRecord:
    if entry.scope is None:
        scope_kind = ""
        scope_name = ""
    else:
        scope_kind = entry.scope.kind.value
        scope_name = entry.scope.name
    return WorkerLifecycleRecord(
        worker_id=entry.task_id,
        name=entry.name,
        group=entry.group,
        scope_kind=scope_kind,
        scope_name=scope_name,
        prior_state=prior_state,
        new_state=new_state,
        exception_kind=exception_kind,
    )


class _BoundedExecutor:
    def __init__(self, max_workers: int, max_pending: int) -> None:
        self._max_pending = max_pending
        self._pool = ThreadPoolExecutor(
            max_workers=max_workers,
            thread_name_prefix="avui-widget-worker",
        )
        self._lock = Lock()
        self._futures: set[Future[None]] = set()
        self._closed = False

    def submit(self, task: Callable[[], None]) -> bool:
        with self._lock:
            if self._closed or len(self._futures) >= self._max_pending:
                return False
            try:
                future = self._pool.submit(task)
            except RuntimeError:
                return False
            self._futures.add(future)
        future.add_done_callback(self._complete)
        return True

    def _complete(self, future: Future[None]) -> None:
        with self._lock:
            self._futures.discard(future)

    def shutdown(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self._pool.shutdown(wait=True, cancel_futures=True)


class _WorkerState:
    def __init__(self, queue: RuntimeQueue, scheduler: Scheduler) -> None:
        self.queue: RuntimeQueue | None = queue
        self.scheduler: Scheduler | None = scheduler
        self.lock = Lock()
        self.active = True
        self.next_task_id = 0
        self.outstanding: set[int] = set()
        self.deadlines: dict[int, int] = {}
        self.callbacks: dict[int, WidgetWorkerCompletionCallback] = {}
        self.workers: dict[int, _WidgetWorkerEntry] = {}
        self.event_observers: dict[int, WorkerEventObserver] = {}
        self.next_observer_id = 0
        self.events_emitted = 0
        self.events_rejected = 0
        self.event_observer_failures = 0
        self.progress_observers: dict[int, WorkerProgressObserver] = {}
        self.next_progress_observer_id = 0
        self.progress_reported = 0
        self.progress_emitted = 0
        self.progress_coalesced = 0
        self.progress_rejected = 0
        self.progress_observer_failures = 0
        self.per_call_deadline: set[int] = set()
        self.submitted = 0
        self.rejected = 0
        self.completed = 0
        self.delivered = 0
        self.function_failures = 0
        self.invalid_results = 0
        self.queue_rejected = 0
        self.cancelled = 0
        self.callback_failures = 0
        self.timed_out = 0
        self.late_discarded = 0


class WidgetWorkerFacility:
    """Application-owned bounded worker facility, inert until first use."""

    def __init__(
        self,
        queue: RuntimeQueue,
        scheduler: Scheduler,
        *,
        max_workers: int | None = None,
        max_pending: int = 256,
        completion_timeout_ms: int = WIDGET_WORKER_DEFAULT_COMPLETION_TIMEOUT_MS,
    ) -> None:
        if not isinstance(queue, RuntimeQueue):
            raise TypeError("widget worker facility requires a RuntimeQueue")
        if not isinstance(scheduler, Scheduler):
            raise TypeError("widget worker facility requires a Scheduler")
        workers = (
            min(32, max(1, (os.cpu_count() or 1) * 2))
            if max_workers is None
            else max_workers
        )
        if type(workers) is not int or workers <= 0:
            raise ValueError("widget worker max_workers must be positive")
        if type(max_pending) is not int or max_pending <= 0:
            raise ValueError("widget worker max_pending must be positive")
        if type(completion_timeout_ms) is not int or completion_timeout_ms <= 0:
            raise ValueError(
                "widget worker completion timeout must be a positive integer"
            )
        self.registry = WidgetWorkerRegistry()
        self._state = _WorkerState(queue, scheduler)
        self._queue = queue
        self._max_workers = workers
        self._max_pending = max_pending
        self._completion_timeout_ms = completion_timeout_ms
        self._executor: _BoundedExecutor | None = None

    def _ensure_executor(self) -> _BoundedExecutor:
        if self._executor is None:
            self._executor = _BoundedExecutor(
                self._max_workers, self._max_pending
            )
        return self._executor

    def _reject(
        self, error: WidgetWorkerErrorCode, diagnostic: str
    ) -> WidgetWorkerSubmission:
        with self._state.lock:
            self._state.rejected += 1
        return WidgetWorkerSubmission(False, 0, error, diagnostic)

    # --- worker lifecycle events (RUN-049) -------------------------------

    def _apply_entry_state(
        self,
        task_id: int,
        new_state: WorkerState,
        exception_kind: str = "",
    ) -> None:
        """Apply one validated transition and post its record (RUN-049).

        Stale or duplicate transitions drop silently. The admission
        (PENDING) record is emitted lazily by whichever thread first
        moves the entry, so a worker thread that starts before ``submit``
        finishes still yields an ordered pending-then-target pair. Records
        are posted while the state lock is held, which keeps one entry's
        records ordered across threads; observers never run inline.
        """

        if exception_kind and exception_kind not in WORKER_EXCEPTION_KINDS:
            raise ValueError(
                "worker exception kind is outside the closed domain"
            )
        pending_record: WorkerLifecycleRecord | None = None
        record: WorkerLifecycleRecord | None = None
        with self._state.lock:
            entry = self._state.workers.get(task_id)
            if entry is None:
                return
            prior = entry.state
            if new_state is prior:
                if (
                    new_state is WorkerState.PENDING
                    and not entry.pending_emitted
                ):
                    entry.pending_emitted = True
                    pending_record = _entry_record(
                        entry, None, WorkerState.PENDING
                    )
            elif new_state in WORKER_TRANSITIONS[prior]:
                if prior is WorkerState.PENDING and not entry.pending_emitted:
                    entry.pending_emitted = True
                    pending_record = _entry_record(
                        entry, None, WorkerState.PENDING
                    )
                entry.state = new_state
                entry.exception_kind = exception_kind
                record = _entry_record(
                    entry, prior, new_state, exception_kind
                )
        if pending_record is not None:
            self._emit_worker_event_locked(pending_record)
        if record is not None:
            self._emit_worker_event_locked(record)

    def _emit_worker_event_locked(
        self, record: WorkerLifecycleRecord
    ) -> None:
        """Post one record to the provider lane; the state lock is held."""

        def deliver_observers() -> None:
            self._deliver_worker_event(record)

        if self._queue.post(
            Message(Lane.PROVIDER, deliver_observers)
        ) is PostResult.REJECTED:
            self._state.events_rejected += 1
            return
        self._state.events_emitted += 1

    def _deliver_worker_event(self, record: WorkerLifecycleRecord) -> None:
        with self._state.lock:
            observers = tuple(self._state.event_observers.values())
        for observer in observers:
            try:
                observer(record)
            except BaseException:
                with self._state.lock:
                    self._state.event_observer_failures += 1

    def add_worker_observer(self, observer: WorkerEventObserver) -> int:
        """Register one lifecycle-record observer; return its token."""

        if not callable(observer):
            raise TypeError("worker event observer must be callable")
        with self._state.lock:
            if len(self._state.event_observers) >= MAX_WORKER_OBSERVERS:
                raise CommandError(
                    "worker observer capacity is exhausted",
                    code="runtime.worker_observer_capacity_exhausted",
                    retry_safe=True,
                    context={"maximum": MAX_WORKER_OBSERVERS},
                    remediation="Remove an observer before adding another.",
                )
            self._state.next_observer_id += 1
            identifier = self._state.next_observer_id
            self._state.event_observers[identifier] = observer
            return identifier

    def remove_worker_observer(self, identifier: int) -> bool:
        """Remove one observer by token; False for unknown tokens."""

        if type(identifier) is not int or identifier <= 0:
            return False
        with self._state.lock:
            return self._state.event_observers.pop(identifier, None) is not None

    @property
    def event_counters(self) -> WorkerEventCounters:
        with self._state.lock:
            return WorkerEventCounters(
                self._state.events_emitted,
                self._state.events_rejected,
                self._state.event_observer_failures,
            )

    # --- worker progress channel (RUN-051) ------------------------------

    def add_progress_observer(
        self, observer: WorkerProgressObserver
    ) -> int:
        """Register one progress-record observer; return its removal token."""

        if not callable(observer):
            raise TypeError("worker progress observer must be callable")
        with self._state.lock:
            if len(self._state.progress_observers) >= MAX_WORKER_OBSERVERS:
                raise CommandError(
                    "worker observer capacity is exhausted",
                    code="runtime.worker_observer_capacity_exhausted",
                    retry_safe=True,
                    context={"maximum": MAX_WORKER_OBSERVERS},
                    remediation="Remove an observer before adding another.",
                )
            self._state.next_progress_observer_id += 1
            identifier = self._state.next_progress_observer_id
            self._state.progress_observers[identifier] = observer
            return identifier

    def remove_progress_observer(self, identifier: int) -> bool:
        """Remove one progress observer by token; False for unknown tokens."""

        if type(identifier) is not int or identifier <= 0:
            return False
        with self._state.lock:
            return (
                self._state.progress_observers.pop(identifier, None) is not None
            )

    @property
    def progress_counters(self) -> WorkerProgressCounters:
        with self._state.lock:
            return WorkerProgressCounters(
                self._state.progress_reported,
                self._state.progress_emitted,
                self._state.progress_coalesced,
                self._state.progress_rejected,
                self._state.progress_observer_failures,
            )

    def report_progress(
        self,
        task_id: object,
        completed: object,
        total: object = None,
    ) -> bool:
        """Report scalar progress for one live call (RUN-051).

        Delivery is one latest-value-coalesced provider-lane message per
        worker, bounded by lane capacity with counted rejection; a
        rejected or coalesced post never raises inside the worker
        thread. Malformed scalars raise; unknown or terminal task ids
        refuse the report (False, uncounted).
        """

        completed_value, total_value = validated_worker_progress(
            completed, total
        )
        if type(task_id) is not int or task_id <= 0:
            return False
        with self._state.lock:
            entry = self._state.workers.get(task_id)
            if (
                entry is None
                or entry.state
                not in {WorkerState.PENDING, WorkerState.RUNNING}
            ):
                return False
            record = WorkerProgressRecord(
                task_id,
                entry.name,
                entry.group,
                completed_value,
                total_value,
            )
            self._state.progress_reported += 1

            def deliver_progress() -> None:
                self._deliver_progress(record)

            post_result = self._queue.post(
                Message(
                    Lane.PROVIDER,
                    deliver_progress,
                    coalesce_key=f"worker-progress:{task_id}",
                    replace_on_coalesce=True,
                )
            )
            if post_result is PostResult.ACCEPTED:
                self._state.progress_emitted += 1
            elif post_result is PostResult.COALESCED:
                self._state.progress_coalesced += 1
            elif post_result is PostResult.REJECTED:
                self._state.progress_rejected += 1
                return False
            return True

    def cancel_requested(self, task_id: object) -> bool:
        """Cooperative cancellation probe for one call (RUN-052)."""

        if type(task_id) is not int or task_id <= 0:
            return False
        with self._state.lock:
            entry = self._state.workers.get(task_id)
            return entry is not None and entry.cancel_requested

    def _deliver_progress(self, record: WorkerProgressRecord) -> None:
        with self._state.lock:
            observers = tuple(self._state.progress_observers.values())
        for observer in observers:
            try:
                observer(record)
            except BaseException:
                with self._state.lock:
                    self._state.progress_observer_failures += 1

    def submit(
        self,
        function_name: str,
        payload: object,
        callback: WidgetWorkerCompletionCallback,
        *,
        scope: Scope | None = None,
        group: str = "",
        exclusive: bool = False,
        name: str = "",
        deadline_ms: int | None = None,
    ) -> WidgetWorkerSubmission:
        if not callable(callback):
            raise TypeError("widget worker completion callback must be callable")
        selected_deadline = validated_worker_deadline(deadline_ms)
        try:
            selected_name = _qualified_name_shape(function_name)
        except WidgetWorkerRegistrationError as error:
            return self._reject(
                WidgetWorkerErrorCode.INVALID_FUNCTION,
                f"{error}; closures and callable objects are not accepted",
            )
        if self.registry.lookup(selected_name) is None:
            return self._reject(
                WidgetWorkerErrorCode.UNKNOWN_FUNCTION,
                f"unknown widget worker function {selected_name!r}",
            )
        try:
            selected_payload = _copy_exact_json(payload)
        except ValueError:
            return self._reject(
                WidgetWorkerErrorCode.INVALID_PAYLOAD,
                "widget worker input must be bounded exact JSON",
            )
        if scope is not None and not isinstance(scope, Scope):
            raise TypeError("widget worker scope must be a Scope or None")
        if not isinstance(group, str):
            raise TypeError("widget worker group must be a string")
        if type(exclusive) is not bool:
            raise TypeError("widget worker exclusive flag must be a boolean")
        if not isinstance(name, str):
            raise TypeError("widget worker name must be a string")
        selected_group = worker_group_text(group)
        selected_display = worker_name_text(name if name else selected_name)
        if scope is not None and (scope.cancel_requested or scope.torn_down):
            return self._reject(
                WidgetWorkerErrorCode.CLOSED,
                "widget worker scope is already cancelled",
            )
        with self._state.lock:
            if not self._state.active:
                self._state.rejected += 1
                return WidgetWorkerSubmission(
                    False,
                    0,
                    WidgetWorkerErrorCode.CLOSED,
                    "widget worker facility is closed",
                )
            self._state.next_task_id += 1
            task_id = self._state.next_task_id
            self._state.outstanding.add(task_id)
            self._state.callbacks[task_id] = callback
            entry = _WidgetWorkerEntry(
                task_id, selected_display, selected_group, scope
            )
            self._state.workers[task_id] = entry
            scheduler = self._state.scheduler
        if scheduler is None:
            with self._state.lock:
                self._state.outstanding.discard(task_id)
                self._state.callbacks.pop(task_id, None)
                self._state.workers.pop(task_id, None)
            raise RuntimeError("active widget worker lost its scheduler")
        state_ref = weakref.ref(self._state)
        scope_ref = None if scope is None else weakref.ref(scope)

        def run() -> None:
            state = state_ref()
            if state is None:
                return
            self._apply_entry_state(task_id, WorkerState.RUNNING)
            try:
                function = _resolve_qualified_name(selected_name)
                try:
                    # The worker context is installed only around the
                    # user function (RUN-051): the reporter and the
                    # cancellation probe both cross the facility thread-
                    # safely and never raise for rejection.
                    def _report(
                        completed: int, total: int | None = None
                    ) -> bool:
                        return self.report_progress(task_id, completed, total)

                    context = WorkerExecutionContext(
                        progress_reporter=_report,
                        cancel_probe=lambda: self.cancel_requested(task_id),
                    )
                    with installed_worker_context(context):
                        raw_result = function(selected_payload)
                except BaseException:
                    completion = WidgetWorkerCompletion(
                        task_id,
                        selected_name,
                        False,
                        None,
                        WidgetWorkerErrorCode.FUNCTION_FAILURE,
                    )
                else:
                    try:
                        result = _copy_exact_json(raw_result)
                    except ValueError:
                        completion = WidgetWorkerCompletion(
                            task_id,
                            selected_name,
                            False,
                            None,
                            WidgetWorkerErrorCode.INVALID_RESULT,
                        )
                    else:
                        completion = WidgetWorkerCompletion(
                            task_id, selected_name, True, result
                        )
            except WidgetWorkerRegistrationError:
                completion = WidgetWorkerCompletion(
                    task_id,
                    selected_name,
                    False,
                    None,
                    WidgetWorkerErrorCode.FUNCTION_FAILURE,
                )
            with state.lock:
                state.completed += 1
                if completion.error is WidgetWorkerErrorCode.FUNCTION_FAILURE:
                    state.function_failures += 1
                elif completion.error is WidgetWorkerErrorCode.INVALID_RESULT:
                    state.invalid_results += 1
                if not state.active or task_id not in state.outstanding:
                    return

            def deliver() -> None:
                delivery_state = state_ref()
                if delivery_state is None:
                    return
                selected_scope = None if scope_ref is None else scope_ref()
                deadline = 0
                completion_callback: WidgetWorkerCompletionCallback | None = None
                should_deliver = False
                scheduler: Scheduler | None = None
                with delivery_state.lock:
                    deadline = delivery_state.deadlines.pop(task_id, 0)
                    delivery_state.per_call_deadline.discard(task_id)
                    was_outstanding = task_id in delivery_state.outstanding
                    delivery_state.outstanding.discard(task_id)
                    completion_callback = delivery_state.callbacks.pop(
                        task_id, None
                    )
                    scheduler = delivery_state.scheduler
                    scope_cancelled = scope_ref is not None and (
                        selected_scope is None or selected_scope.cancel_requested
                    )
                    if was_outstanding and scope_cancelled:
                        delivery_state.cancelled += 1
                    should_deliver = (
                        was_outstanding
                        and delivery_state.active
                        and not scope_cancelled
                        and completion_callback is not None
                    )
                if deadline and scheduler is not None:
                    scheduler.cancel(deadline)
                if completion.ok:
                    self._apply_entry_state(
                        task_id,
                        WorkerState.COMPLETED
                        if should_deliver
                        else WorkerState.CANCELLED,
                    )
                elif should_deliver:
                    self._apply_entry_state(
                        task_id, WorkerState.FAILED, "error"
                    )
                else:
                    self._apply_entry_state(task_id, WorkerState.CANCELLED)
                if not should_deliver or completion_callback is None:
                    return
                try:
                    completion_callback(completion)
                except BaseException:
                    with delivery_state.lock:
                        delivery_state.callback_failures += 1
                else:
                    with delivery_state.lock:
                        delivery_state.delivered += 1

            with state.lock:
                queue = state.queue
            if queue is None:
                return
            if queue.post(Message(Lane.PROVIDER, deliver)) is PostResult.REJECTED:
                with state.lock:
                    state.queue_rejected += 1

        try:
            accepted = self._ensure_executor().submit(run)
        except BaseException:
            with self._state.lock:
                self._state.outstanding.discard(task_id)
                self._state.callbacks.pop(task_id, None)
                self._state.workers.pop(task_id, None)
            raise
        with self._state.lock:
            if not accepted:
                self._state.outstanding.discard(task_id)
                self._state.callbacks.pop(task_id, None)
                self._state.workers.pop(task_id, None)
                self._state.rejected += 1
                return WidgetWorkerSubmission(
                    False,
                    0,
                    WidgetWorkerErrorCode.SATURATED,
                    "widget worker executor is saturated or stopping",
                )
            self._state.submitted += 1
        self._apply_entry_state(task_id, WorkerState.PENDING)
        if exclusive and selected_group:
            with self._state.lock:
                predecessor_ids = tuple(
                    other.task_id
                    for other in sorted(
                        self._state.workers.values(),
                        key=lambda entry: entry.task_id,
                    )
                    if other.task_id != task_id
                    and other.group == selected_group
                    and other.state not in WORKER_TERMINAL_STATES
                    and (
                        (other.scope is None and scope is None)
                        or other.scope is scope
                    )
                )
            for predecessor_id in predecessor_ids:
                self.cancel(predecessor_id)
        def timeout() -> None:
            state = state_ref()
            if state is None:
                return
            selected_scope = None if scope_ref is None else scope_ref()
            completion_callback: WidgetWorkerCompletionCallback | None = None
            scope_cancelled = False
            deadline_exceeded = False
            with state.lock:
                state.deadlines.pop(task_id, None)
                deadline_exceeded = task_id in state.per_call_deadline
                state.per_call_deadline.discard(task_id)
                entry = state.workers.get(task_id)
                if deadline_exceeded and entry is not None:
                    # Per-call deadline expiry is a cooperative cancel
                    # request: entered user code observes it through the
                    # worker context probe (RUN-052).
                    entry.cancel_requested = True
                if not state.active or task_id not in state.outstanding:
                    state.callbacks.pop(task_id, None)
                    return
                state.outstanding.discard(task_id)
                completion_callback = state.callbacks.pop(task_id, None)
                scope_cancelled = scope_ref is not None and (
                    selected_scope is None or selected_scope.cancel_requested
                )
                if scope_cancelled:
                    state.cancelled += 1
                elif completion_callback is not None:
                    state.timed_out += 1
                    state.late_discarded += 1
            if scope_cancelled:
                self._apply_entry_state(task_id, WorkerState.CANCELLED)
                return
            self._apply_entry_state(task_id, WorkerState.FAILED, "timeout")
            if completion_callback is None:
                return
            completion = WidgetWorkerCompletion(
                task_id,
                selected_name,
                False,
                None,
                WidgetWorkerErrorCode.DEADLINE_EXCEEDED
                if deadline_exceeded
                else WidgetWorkerErrorCode.COMPLETION_TIMEOUT,
            )
            try:
                completion_callback(completion)
            except BaseException:
                with state.lock:
                    state.callback_failures += 1
            else:
                with state.lock:
                    state.delivered += 1

        armed_ms = (
            self._completion_timeout_ms
            if selected_deadline is None
            else selected_deadline
        )
        if selected_deadline:
            with self._state.lock:
                self._state.per_call_deadline.add(task_id)
        if armed_ms:
            try:
                deadline = scheduler.call_later(
                    armed_ms,
                    timeout,
                    scope,
                )
            except BaseException:
                with self._state.lock:
                    self._state.outstanding.discard(task_id)
                    self._state.callbacks.pop(task_id, None)
                    self._state.per_call_deadline.discard(task_id)
                self._apply_entry_state(task_id, WorkerState.FAILED, "error")
                with self._state.lock:
                    self._state.workers.pop(task_id, None)
                raise
            with self._state.lock:
                if self._state.active and task_id in self._state.outstanding:
                    self._state.deadlines[task_id] = deadline
                else:
                    scheduler.cancel(deadline)
        return WidgetWorkerSubmission(True, task_id)

    def cancel(self, task_id: int) -> bool:
        if type(task_id) is not int or task_id <= 0:
            return False
        with self._state.lock:
            if not self._state.active or task_id not in self._state.outstanding:
                return False
            self._state.outstanding.discard(task_id)
            deadline = self._state.deadlines.pop(task_id, 0)
            self._state.per_call_deadline.discard(task_id)
            entry = self._state.workers.get(task_id)
            if entry is not None:
                entry.cancel_requested = True
            self._state.callbacks.pop(task_id, None)
            scheduler = self._state.scheduler
            self._state.cancelled += 1
        if deadline and scheduler is not None:
            scheduler.cancel(deadline)
        self._apply_entry_state(task_id, WorkerState.CANCELLED)
        return True

    def close(self) -> None:
        with self._state.lock:
            if not self._state.active:
                return
            self._state.active = False
            self._state.cancelled += len(self._state.outstanding)
            live_ids = tuple(
                sorted(
                    entry.task_id
                    for entry in self._state.workers.values()
                    if entry.state not in WORKER_TERMINAL_STATES
                )
            )
            for live_id in live_ids:
                entry = self._state.workers.get(live_id)
                if entry is not None:
                    entry.cancel_requested = True
            self._state.outstanding.clear()
            deadlines = tuple(self._state.deadlines.values())
            self._state.deadlines.clear()
            self._state.per_call_deadline.clear()
            self._state.callbacks.clear()
            scheduler, self._state.scheduler = self._state.scheduler, None
            self._state.queue = None
            executor, self._executor = self._executor, None
        for live_id in live_ids:
            self._apply_entry_state(live_id, WorkerState.CANCELLED)
        errors: list[BaseException] = []
        for deadline in deadlines:
            if scheduler is None:
                break
            try:
                scheduler.cancel(deadline)
            except BaseException as error:
                errors.append(error)
        if executor is not None:
            try:
                executor.shutdown()
            except BaseException as error:
                errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("widget worker close failed", errors)

    @property
    def closed(self) -> bool:
        with self._state.lock:
            return not self._state.active

    @property
    def counters(self) -> WidgetWorkerCounters:
        with self._state.lock:
            return WidgetWorkerCounters(
                self._state.submitted,
                self._state.rejected,
                self._state.completed,
                self._state.delivered,
                self._state.function_failures,
                self._state.invalid_results,
                self._state.queue_rejected,
                self._state.cancelled,
                self._state.callback_failures,
                self._state.timed_out,
                self._state.late_discarded,
                len(self._state.outstanding),
            )

    def snapshot(self, task_id: int) -> WorkerSnapshot | None:
        """Project one tracked call's current identity and state."""

        if type(task_id) is not int or task_id <= 0:
            return None
        with self._state.lock:
            entry = self._state.workers.get(task_id)
            if entry is None:
                return None
            return WorkerSnapshot(
                entry.task_id, entry.name, entry.group, entry.state
            )

    def cancel_group(self, group: str, *, scope: Scope | None = None) -> int:
        """End same-group live members of one scope (RUN-050/053).

        Returns how many members this call ended; unknown or empty groups
        return 0 with no error.
        """

        if not isinstance(group, str):
            raise TypeError("widget worker group must be a string")
        if not group:
            return 0
        selected_group = worker_group_text(group)
        with self._state.lock:
            member_ids = tuple(
                entry.task_id
                for entry in sorted(
                    self._state.workers.values(),
                    key=lambda candidate: candidate.task_id,
                )
                if entry.group == selected_group
                and entry.state not in WORKER_TERMINAL_STATES
                and (
                    (entry.scope is None and scope is None)
                    or entry.scope is scope
                )
            )
        ended = 0
        for member_id in member_ids:
            if self.cancel(member_id):
                ended += 1
        return ended

    @property
    def live_worker_count(self) -> int:
        with self._state.lock:
            return sum(
                1
                for entry in self._state.workers.values()
                if entry.state not in WORKER_TERMINAL_STATES
            )

    def worker_census(self) -> dict[str, object]:
        """Deterministic live-worker projection for diagnostics (RUN-055)."""

        with self._state.lock:
            live = sorted(
                (
                    entry
                    for entry in self._state.workers.values()
                    if entry.state not in WORKER_TERMINAL_STATES
                ),
                key=lambda entry: entry.task_id,
            )
            entries = [
                {
                    "group": entry.group,
                    "id": entry.task_id,
                    "name": entry.name,
                    "state": entry.state.value,
                }
                for entry in live[:MAX_WORKER_CENSUS]
            ]
            counters = WidgetWorkerCounters(
                self._state.submitted,
                self._state.rejected,
                self._state.completed,
                self._state.delivered,
                self._state.function_failures,
                self._state.invalid_results,
                self._state.queue_rejected,
                self._state.cancelled,
                self._state.callback_failures,
                self._state.timed_out,
                self._state.late_discarded,
                len(self._state.outstanding),
            )
        return {
            "config": {
                "completionTimeoutMs": self._completion_timeout_ms,
                "maxPending": self._max_pending,
            },
            "counters": {
                "submitted": counters.submitted,
                "rejected": counters.rejected,
                "completed": counters.completed,
                "delivered": counters.delivered,
                "functionFailures": counters.function_failures,
                "invalidResults": counters.invalid_results,
                "queueRejected": counters.queue_rejected,
                "cancelled": counters.cancelled,
                "callbackFailures": counters.callback_failures,
                "timedOut": counters.timed_out,
                "lateDiscarded": counters.late_discarded,
                "outstanding": counters.outstanding,
            },
            "entries": entries,
        }

    def inspect(self) -> dict[str, object]:
        counters = self.counters
        return {
            "closed": self.closed,
            "registered_functions": self.registry.names,
            "submitted": counters.submitted,
            "rejected": counters.rejected,
            "completed": counters.completed,
            "delivered": counters.delivered,
            "function_failures": counters.function_failures,
            "invalid_results": counters.invalid_results,
            "queue_rejected": counters.queue_rejected,
            "cancelled": counters.cancelled,
            "callback_failures": counters.callback_failures,
            "timed_out": counters.timed_out,
            "late_discarded": counters.late_discarded,
            "outstanding": counters.outstanding,
            "completion_timeout_ms": self._completion_timeout_ms,
        }


__all__ = [
    "WIDGET_WORKER_MAX_DEPTH",
    "WIDGET_WORKER_MAX_NAME_BYTES",
    "WIDGET_WORKER_MAX_NODES",
    "WIDGET_WORKER_MAX_VALUE_BYTES",
    "WIDGET_WORKER_DEFAULT_COMPLETION_TIMEOUT_MS",
    "WidgetWorkerCompletion",
    "WidgetWorkerCompletionCallback",
    "WidgetWorkerCounters",
    "WidgetWorkerErrorCode",
    "WidgetWorkerFacility",
    "WidgetWorkerFunction",
    "WidgetWorkerRegistration",
    "WidgetWorkerRegistrationError",
    "WidgetWorkerRegistrationResult",
    "WidgetWorkerRegistry",
    "WidgetWorkerSubmission",
    "invoke_qualified_widget_worker",
    "qualified_widget_worker_name",
]
