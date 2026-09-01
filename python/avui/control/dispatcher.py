"""Central-queue dispatch for the neutral AVUI control plane."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from threading import Lock
from types import MappingProxyType
from typing import Final, cast
import weakref

from avui.core import canonicalize_address, parse_address
from avui.runtime import Clock, Lane, Message, PostResult, RuntimeQueue

from .envelope import (
    ControlEnvelope,
    ControlEnvelopeError,
    ControlErrorCode,
)
from .runtime_objects import (
    ControlObjectResolver,
    ControlObjectResolverError,
    InspectionReport,
)
from .session import (
    AuthorizationResult,
    GrantId,
    SessionRegistry,
    SessionState,
)

_ERROR_CATEGORIES: Final = frozenset(
    {
        "property",
        "widget",
        "provider",
        "view",
        "backend",
        "application",
        "protocol",
        "capability",
    }
)
_MAX_LIST_MEMBERS: Final = 10_000
_DEFAULT_PAGE_SIZE: Final = 100
_MAX_PAGE_SIZE: Final = 1000


def _freeze_json(value: object) -> object:
    if isinstance(value, Mapping):
        return MappingProxyType(
            {str(key): _freeze_json(item) for key, item in value.items()}
        )
    if isinstance(value, list):
        return tuple(_freeze_json(item) for item in value)
    if isinstance(value, tuple):
        return tuple(_freeze_json(item) for item in value)
    return deepcopy(value)


def _thaw_json(value: object) -> object:
    if isinstance(value, Mapping):
        return {str(key): _thaw_json(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw_json(item) for item in value]
    return deepcopy(value)


def _freeze_mapping(value: Mapping[str, object]) -> Mapping[str, object]:
    return cast(Mapping[str, object], _freeze_json(value))


@dataclass(frozen=True, slots=True)
class StructuredControlError:
    code: ControlErrorCode
    category: str
    retryable: bool
    message: str
    context: Mapping[str, object] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.code, ControlErrorCode):
            raise TypeError("control error code must be a ControlErrorCode")
        if self.category not in _ERROR_CATEGORIES:
            raise ValueError("control error category is unknown")
        if type(self.retryable) is not bool:
            raise TypeError("control error retryable must be a boolean")
        if (
            not isinstance(self.message, str)
            or not self.message
            or "\x00" in self.message
            or "\n" in self.message
            or "\r" in self.message
            or len(self.message) > 1024
        ):
            raise ValueError("control error message must be bounded single-line text")
        if self.context is not None:
            if not isinstance(self.context, Mapping):
                raise TypeError("control error context must be a mapping or None")
            object.__setattr__(self, "context", _freeze_mapping(self.context))

    def to_json(self) -> dict[str, object]:
        output: dict[str, object] = {
            "code": self.code.value,
            "category": self.category,
            "retryable": self.retryable,
            "message": self.message,
        }
        if self.context is not None:
            output["context"] = _thaw_json(self.context)
        return output


@dataclass(frozen=True, slots=True)
class ControlOutcome:
    id: str
    trace_id: str
    result: Mapping[str, object] | None = None
    error: StructuredControlError | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id:
            raise ValueError("control outcome id must be non-empty text")
        if not isinstance(self.trace_id, str) or not self.trace_id:
            raise ValueError("control outcome trace id must be non-empty text")
        if (self.result is None) == (self.error is None):
            raise ValueError("control outcome requires exactly one result or error")
        if self.result is not None:
            if not isinstance(self.result, Mapping):
                raise TypeError("control outcome result must be a mapping")
            object.__setattr__(self, "result", _freeze_mapping(self.result))

    @property
    def ok(self) -> bool:
        return self.error is None

    def to_json(self) -> dict[str, object]:
        output: dict[str, object] = {"id": self.id, "traceId": self.trace_id}
        if self.result is not None:
            output["result"] = _thaw_json(self.result)
        else:
            assert self.error is not None
            output["error"] = self.error.to_json()
        return output


@dataclass(frozen=True, slots=True)
class ControlDispatcherCounters:
    accepted: int = 0
    rejected: int = 0
    completed: int = 0
    failed: int = 0
    cancelled_on_close: int = 0
    completion_failures: int = 0


ControlCompletion = Callable[[ControlOutcome], None]


def _error(
    envelope: ControlEnvelope,
    code: ControlErrorCode,
    category: str,
    retryable: bool,
    message: str,
    context: Mapping[str, object] | None = None,
) -> ControlOutcome:
    return ControlOutcome(
        envelope.id,
        envelope.trace_id,
        error=StructuredControlError(code, category, retryable, message, context),
    )


def _validate_dispatch_arguments(envelope: ControlEnvelope) -> tuple[int, int]:
    arguments = dict(envelope.arguments)
    if envelope.method in {"inspect", "get"}:
        if arguments:
            raise ControlEnvelopeError(
                ControlErrorCode.VALIDATION_FAILED,
                f"{envelope.method} arguments must be empty",
            )
        return 0, _DEFAULT_PAGE_SIZE
    if envelope.method != "list":
        raise ControlEnvelopeError(
            ControlErrorCode.VALIDATION_FAILED,
            f"control operation {envelope.method!r} has no installed handler",
        )
    if set(arguments).difference({"cursor", "pageSize"}):
        raise ControlEnvelopeError(
            ControlErrorCode.VALIDATION_FAILED,
            "list arguments contain an unknown field",
        )
    cursor = arguments.get("cursor")
    if cursor is None:
        offset = 0
    elif (
        not isinstance(cursor, str)
        or not cursor
        or len(cursor) > 256
        or not cursor.isascii()
        or not cursor.isdigit()
    ):
        raise ControlEnvelopeError(
            ControlErrorCode.VALIDATION_FAILED,
            "list cursor must be a non-empty decimal string",
        )
    else:
        offset = int(cursor)
    page_size = arguments.get("pageSize", _DEFAULT_PAGE_SIZE)
    if type(page_size) is not int or not 1 <= page_size <= _MAX_PAGE_SIZE:
        raise ControlEnvelopeError(
            ControlErrorCode.VALIDATION_FAILED,
            "list pageSize must be an integer in [1, 1000]",
        )
    return offset, page_size


def _execute(
    resolver: ControlObjectResolver,
    sessions: SessionRegistry | None,
    clock: Clock,
    envelope: ControlEnvelope,
    submitted_ms: int,
    offset: int,
    page_size: int,
) -> ControlOutcome:
    if clock.now_ms >= submitted_ms + envelope.effective_timeout_ms:
        return _error(
            envelope,
            ControlErrorCode.OPERATION_TIMEOUT,
            "protocol",
            True,
            "control operation exceeded its timeout",
            {"target": envelope.target, "method": envelope.method},
        )
    try:
        external_session = (
            envelope.session_id
            if envelope.session_id not in {None, "internal"}
            else None
        )
        if external_session is not None:
            session = sessions.find(external_session) if sessions is not None else None
            if session is None or session.state is not SessionState.ACTIVE:
                return _error(
                    envelope,
                    ControlErrorCode.SESSION_NOT_ACTIVE,
                    "capability",
                    True,
                    "control session is not active",
                    {"sessionId": external_session},
                )
        if envelope.method == "inspect":
            report = resolver.inspect(envelope.target)
            if report is None:
                return _error(
                    envelope,
                    ControlErrorCode.ADDRESS_UNRESOLVABLE,
                    "protocol",
                    False,
                    "control target is no longer live",
                    {
                        "target": envelope.target,
                        "class": parse_address(envelope.target).object_class,
                    },
                )
            if external_session is not None:
                assert sessions is not None
                if not sessions.address_visible(external_session, envelope.target):
                    return _error(
                        envelope,
                        ControlErrorCode.CAPABILITY_DENIED,
                        "capability",
                        False,
                        "control session cannot inspect this address",
                        {"target": envelope.target},
                    )
                report = InspectionReport(
                    report.object_class,
                    report.identifier,
                    report.summary,
                    tuple(
                        address
                        for address in report.child_addresses
                        if sessions.address_visible(external_session, address)
                    ),
                )
            return ControlOutcome(envelope.id, envelope.trace_id, report.to_json())

        if envelope.method == "get":
            if external_session is not None:
                assert sessions is not None
                target_class = parse_address(envelope.target).object_class
                required = (
                    GrantId.TREE_READ
                    if target_class == "semantree"
                    else GrantId.STATE_READ
                )
                authorization = sessions.authorize(
                    external_session,
                    envelope.capability_token,
                    required,
                    envelope.target,
                )
                if authorization is not AuthorizationResult.GRANTED:
                    return _error(
                        envelope,
                        (
                            ControlErrorCode.SESSION_NOT_ACTIVE
                            if authorization is AuthorizationResult.SESSION_NOT_ACTIVE
                            else ControlErrorCode.CAPABILITY_DENIED
                        ),
                        "capability",
                        authorization is AuthorizationResult.TOKEN_EXPIRED,
                        "control session cannot read this object state",
                        {
                            "target": envelope.target,
                            "authorization": authorization.value,
                        },
                    )
            state = resolver.get(envelope.target)
            if state is None:
                return _error(
                    envelope,
                    ControlErrorCode.ADDRESS_UNRESOLVABLE,
                    "protocol",
                    False,
                    "control target is no longer live",
                    {
                        "target": envelope.target,
                        "class": parse_address(envelope.target).object_class,
                    },
                )
            return ControlOutcome(envelope.id, envelope.trace_id, state.to_json())

        addresses = resolver.list(envelope.target)
        if addresses is None:
            return _error(
                envelope,
                ControlErrorCode.ADDRESS_UNRESOLVABLE,
                "protocol",
                False,
                "control target is no longer live",
                {"target": envelope.target},
            )
        if len(addresses) > _MAX_LIST_MEMBERS:
            raise ControlObjectResolverError("control list exceeds its member bound")
        if external_session is not None:
            assert sessions is not None
            addresses = tuple(
                address
                for address in addresses
                if sessions.address_visible(external_session, address)
            )
        canonical = sorted(set(addresses))
        if len(canonical) != len(addresses) or any(
            not isinstance(address, str)
            or len(address) > 4096
            or canonicalize_address(address) != address
            for address in canonical
        ):
            raise ControlObjectResolverError(
                "control list contains duplicate or non-canonical addresses"
            )
        if offset > len(canonical):
            return _error(
                envelope,
                ControlErrorCode.VALIDATION_FAILED,
                "property",
                True,
                "list cursor is outside the current address page",
                {"cursor": str(offset)},
            )
        selected = canonical[offset : offset + page_size]
        next_offset = offset + len(selected)
        return ControlOutcome(
            envelope.id,
            envelope.trace_id,
            {
                "addresses": selected,
                "cursor": str(next_offset) if next_offset < len(canonical) else None,
            },
        )
    except (ControlObjectResolverError, ValueError, TypeError):
        return _error(
            envelope,
            ControlErrorCode.VALIDATION_FAILED,
            "application",
            False,
            "control object resolver rejected the operation",
            {"target": envelope.target, "method": envelope.method},
        )


class _DispatcherState:
    __slots__ = (
        "__weakref__",
        "clock",
        "accepted",
        "rejected",
        "cancelled_on_close",
        "completion_failures",
        "completed",
        "failed",
        "lock",
        "next_request",
        "pending",
        "resolver",
        "sessions",
        "closed",
    )

    def __init__(
        self,
        resolver: ControlObjectResolver,
        clock: Clock,
        sessions: SessionRegistry | None,
    ) -> None:
        self.resolver: ControlObjectResolver | None = resolver
        self.sessions: SessionRegistry | None = sessions
        self.clock = clock
        self.lock = Lock()
        self.closed = False
        self.next_request = 0
        self.pending: dict[int, tuple[ControlEnvelope, ControlCompletion]] = {}
        self.accepted = 0
        self.rejected = 0
        self.cancelled_on_close = 0
        self.completed = 0
        self.failed = 0
        self.completion_failures = 0

    def deliver(self, completion: ControlCompletion, outcome: ControlOutcome) -> None:
        with self.lock:
            if outcome.ok:
                self.completed += 1
            else:
                self.failed += 1
        try:
            completion(outcome)
        except Exception:
            with self.lock:
                self.completion_failures += 1


class ControlDispatcher:
    """Validate before admission and execute inspect/list on Lane.INTERNAL."""

    def __init__(
        self,
        queue: RuntimeQueue,
        clock: Clock,
        resolver: ControlObjectResolver,
        sessions: SessionRegistry | None = None,
    ) -> None:
        if not isinstance(queue, RuntimeQueue):
            raise TypeError("control dispatcher requires a RuntimeQueue")
        if type(clock.now_ms) is not int:
            raise TypeError("control dispatcher clock must expose integer now_ms")
        if not isinstance(resolver, ControlObjectResolver):
            raise TypeError("control dispatcher resolver does not satisfy its protocol")
        self._queue = queue
        if sessions is not None and not isinstance(sessions, SessionRegistry):
            raise TypeError("control sessions must be a SessionRegistry")
        self._state = _DispatcherState(resolver, clock, sessions)

    def submit(
        self,
        envelope: ControlEnvelope,
        completion: ControlCompletion,
    ) -> bool:
        if not isinstance(envelope, ControlEnvelope):
            raise TypeError("control submit requires a ControlEnvelope")
        if not callable(completion):
            raise TypeError("control completion must be callable")
        offset, page_size = _validate_dispatch_arguments(envelope)
        state = self._state
        with state.lock:
            if state.closed:
                raise RuntimeError("control dispatcher is closed")
            state.next_request += 1
            request = state.next_request
            state.pending[request] = (envelope, completion)
            submitted_ms = state.clock.now_ms
        owner = weakref.ref(state)

        def execute() -> None:
            selected = owner()
            if selected is None:
                return
            with selected.lock:
                pending = selected.pending.pop(request, None)
                resolver = selected.resolver
                sessions = selected.sessions
            if pending is None or resolver is None:
                return
            _pending_envelope, callback = pending
            outcome = _execute(
                resolver,
                sessions,
                selected.clock,
                envelope,
                submitted_ms,
                offset,
                page_size,
            )
            selected.deliver(callback, outcome)

        posted = self._queue.post(Message(Lane.INTERNAL, execute))
        if posted is PostResult.REJECTED:
            with state.lock:
                state.pending.pop(request, None)
                state.rejected += 1
            return False
        with state.lock:
            state.accepted += 1
        return True

    @property
    def counters(self) -> ControlDispatcherCounters:
        state = self._state
        with state.lock:
            return ControlDispatcherCounters(
                accepted=state.accepted,
                rejected=state.rejected,
                completed=state.completed,
                failed=state.failed,
                cancelled_on_close=state.cancelled_on_close,
                completion_failures=state.completion_failures,
            )

    def close(self) -> None:
        state = self._state
        with state.lock:
            if state.closed:
                return
            state.closed = True
            pending = tuple(state.pending.values())
            state.pending.clear()
            state.resolver = None
            state.sessions = None
            state.cancelled_on_close += len(pending)
        for envelope, completion in pending:
            outcome = ControlOutcome(
                envelope.id,
                envelope.trace_id,
                error=StructuredControlError(
                    ControlErrorCode.OPERATION_CANCELLED,
                    "protocol",
                    False,
                    "control dispatcher closed before execution",
                ),
            )
            state.deliver(completion, outcome)

    def __enter__(self) -> ControlDispatcher:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()
