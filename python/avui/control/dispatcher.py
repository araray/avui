"""Central-queue dispatch for the neutral AVUI control plane."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass
import json
from threading import Lock
from types import MappingProxyType
from typing import Final, cast
import weakref

from avui.core import canonicalize_address, parse_address
from avui.core.persistence import JsonValue
from avui.runtime import Lane, Message, PostResult, RuntimeQueue, Scheduler

from .approval import (
    ApprovalRecord,
    ApprovalRegistry,
    ApprovalScope,
    ApprovalState,
    ApprovalVerdict,
)
from .audit import (
    INTERNAL_AUDIT_IDENTITY,
    AuditCapabilityCheck,
    AuditClientIdentity,
    AuditEntry,
    AuditLog,
)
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
    CapabilityGrant,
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
_MAX_SUBSCRIPTIONS_PER_SESSION: Final = 64
_WATCH_POLL_INTERVAL_MS: Final = 50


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
    active_subscriptions: int = 0
    watch_events: int = 0
    watch_events_coalesced: int = 0
    watch_expired: int = 0
    watch_cancelled: int = 0


ControlCompletion = Callable[[ControlOutcome], None]


@dataclass(slots=True)
class _WatchSubscription:
    identifier: str
    envelope: ControlEnvelope
    completion: ControlCompletion
    session_key: str
    cancellation_token: str
    expires_ms: int
    snapshot: dict[str, object]
    fingerprint: str
    sequence: int = 1
    generation: int = 0
    suspended: bool = False
    pending: ControlOutcome | None = None
    delivery_posted: bool = False
    dropped_events: int = 0


@dataclass(frozen=True, slots=True)
class _DispatchArguments:
    offset: int = 0
    page_size: int = _DEFAULT_PAGE_SIZE
    approval_verdict: ApprovalVerdict | None = None
    approval_scope: ApprovalScope | None = None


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


def _validate_dispatch_arguments(envelope: ControlEnvelope) -> _DispatchArguments:
    arguments = dict(envelope.arguments)
    if envelope.method in {"inspect", "get", "watch"}:
        if arguments:
            raise ControlEnvelopeError(
                ControlErrorCode.VALIDATION_FAILED,
                f"{envelope.method} arguments must be empty",
            )
        if envelope.method == "watch" and envelope.cancellation_token is None:
            raise ControlEnvelopeError(
                ControlErrorCode.VALIDATION_FAILED,
                "watch requires a cancellationToken for subscribe, renew, and cancel",
            )
        return _DispatchArguments()
    if envelope.method == "approval.decide":
        if set(arguments).difference({"outcome", "scope"}):
            raise ControlEnvelopeError(
                ControlErrorCode.VALIDATION_FAILED,
                "approval.decide arguments contain an unknown field",
            )
        outcome = arguments.get("outcome")
        try:
            verdict = ApprovalVerdict(outcome)
        except (TypeError, ValueError) as error:
            raise ControlEnvelopeError(
                ControlErrorCode.VALIDATION_FAILED,
                "approval.decide outcome must be allow or deny",
            ) from error
        scope_value = arguments.get("scope")
        if verdict is ApprovalVerdict.DENY:
            if scope_value is not None:
                raise ControlEnvelopeError(
                    ControlErrorCode.VALIDATION_FAILED,
                    "approval.decide deny must not carry a scope",
                )
            scope = None
        elif scope_value is None:
            scope = ApprovalScope.ONCE
        else:
            try:
                scope = ApprovalScope(scope_value)
            except (TypeError, ValueError) as error:
                raise ControlEnvelopeError(
                    ControlErrorCode.VALIDATION_FAILED,
                    "approval.decide scope is unknown",
                ) from error
        return _DispatchArguments(
            approval_verdict=verdict,
            approval_scope=scope,
        )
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
    return _DispatchArguments(offset=offset, page_size=page_size)


_CAPABILITY_GRANTS: Final[dict[str, GrantId]] = {
    grant.value: grant for grant in GrantId
}
_CAPABILITY_GRANTS.update(
    {
        "filesystem.read": GrantId.FS_READ,
        "filesystem.write": GrantId.FS_WRITE,
        "network.access": GrantId.NET_ACCESS,
        "network.http": GrantId.NET_ACCESS,
        "secrets.read": GrantId.SECRET_REVEAL,
        "secrets.reveal": GrantId.SECRET_REVEAL,
        "process.execute": GrantId.PROVIDER_EXEC,
        "process.spawn": GrantId.PROVIDER_EXEC,
    }
)


def _approval_result(record: ApprovalRecord) -> dict[str, object]:
    outcome = (
        "withdrawn"
        if record.state is ApprovalState.WITHDRAWN
        else None if record.verdict is None else record.verdict.value
    )
    return {
        "outcome": outcome,
        "scope": None if record.scope is None else record.scope.value,
        "traceId": record.request.trace_id,
    }


def _audit_origin(
    sessions: SessionRegistry | None,
    envelope: ControlEnvelope,
) -> tuple[str, str, AuditClientIdentity]:
    session_id = envelope.session_id
    if session_id is None or session_id == "internal":
        return "internal", "host", INTERNAL_AUDIT_IDENTITY
    record = None if sessions is None else sessions.find_for_admission(session_id)
    if record is None:
        return (
            session_id,
            "host",
            AuditClientIdentity("unknown", "", "unknown", "unknown"),
        )
    return (
        session_id,
        record.adapter.value,
        AuditClientIdentity(
            record.identity.name,
            record.identity.version,
            record.identity.transport,
            record.identity.origin,
        ),
    )


def _audit_append(
    audit: AuditLog | None,
    sessions: SessionRegistry | None,
    envelope: ControlEnvelope,
    event: str,
    status: str,
    *,
    payload: JsonValue,
    capability_check: AuditCapabilityCheck | None = None,
    approval_ref: str | None = None,
    error_code: str | None = None,
) -> None:
    if audit is None:
        return
    session_id, adapter, identity = _audit_origin(sessions, envelope)
    audit.append(
        AuditEntry(
            session_id,
            adapter,
            identity,
            envelope.trace_id,
            event,
            status,
            payload,
            operation=envelope.method,
            target=envelope.target,
            capability_check=capability_check,
            approval_ref=approval_ref,
            error_code=error_code,
        )
    )


def _audit_capability(
    audit: AuditLog | None,
    sessions: SessionRegistry | None,
    envelope: ControlEnvelope,
    grant: GrantId,
    authorization: AuthorizationResult,
    *,
    approval_ref: str | None = None,
) -> None:
    result = (
        "granted"
        if authorization is AuthorizationResult.GRANTED
        else "denied"
    )
    _audit_append(
        audit,
        sessions,
        envelope,
        "capability.check",
        result,
        payload=cast(JsonValue, envelope.to_json()),
        capability_check=AuditCapabilityCheck(grant.value, result),
        approval_ref=approval_ref,
        error_code=(
            None
            if authorization is AuthorizationResult.GRANTED
            else authorization.value
        ),
    )


def _audit_result(
    audit: AuditLog | None,
    sessions: SessionRegistry | None,
    envelope: ControlEnvelope,
    outcome: ControlOutcome,
) -> None:
    _audit_append(
        audit,
        sessions,
        envelope,
        "operation.result",
        "succeeded" if outcome.ok else "failed",
        payload=cast(JsonValue, outcome.to_json()),
        approval_ref=(
            envelope.target
            if parse_address(envelope.target).object_class == "approval"
            else None
        ),
        error_code=None if outcome.error is None else outcome.error.code.value,
    )


def _execute(
    resolver: ControlObjectResolver,
    sessions: SessionRegistry | None,
    approvals: ApprovalRegistry | None,
    audit: AuditLog | None,
    scheduler: Scheduler,
    envelope: ControlEnvelope,
    submitted_ms: int,
    arguments: _DispatchArguments,
) -> ControlOutcome:
    if scheduler.now_ms >= submitted_ms + envelope.effective_timeout_ms:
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
                    _audit_capability(
                        audit,
                        sessions,
                        envelope,
                        required,
                        authorization,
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

        if envelope.method == "approval.decide":
            if approvals is None:
                return _error(
                    envelope,
                    ControlErrorCode.ADDRESS_UNRESOLVABLE,
                    "protocol",
                    False,
                    "approval registry is unavailable",
                    {"target": envelope.target},
                )
            parsed = parse_address(envelope.target)
            if parsed.object_class != "approval" or not parsed.chain:
                return _error(
                    envelope,
                    ControlErrorCode.ADDRESS_UNRESOLVABLE,
                    "protocol",
                    False,
                    "control target is not an approval",
                    {"target": envelope.target},
                )
            record = approvals.find(parsed.chain[-1][1])
            if record is None or record.address != envelope.target:
                return _error(
                    envelope,
                    ControlErrorCode.ADDRESS_UNRESOLVABLE,
                    "protocol",
                    False,
                    "approval target is no longer retained",
                    {"target": envelope.target},
                )
            if external_session is not None:
                assert sessions is not None
                if (
                    record.request.session_id == external_session
                    or _CAPABILITY_GRANTS.get(record.request.capability)
                    is GrantId.APPROVAL_MANAGE
                ):
                    _audit_capability(
                        audit,
                        sessions,
                        envelope,
                        GrantId.APPROVAL_MANAGE,
                        AuthorizationResult.DENIED,
                        approval_ref=record.address,
                    )
                    return _error(
                        envelope,
                        ControlErrorCode.CAPABILITY_DENIED,
                        "capability",
                        False,
                        "approval authority is never self-delegating",
                        {
                            "target": envelope.target,
                            "capability": record.request.capability,
                        },
                    )
                authorization = sessions.authorize(
                    external_session,
                    envelope.capability_token,
                    GrantId.APPROVAL_MANAGE,
                    record.request.capability,
                )
                if authorization is not AuthorizationResult.GRANTED:
                    _audit_capability(
                        audit,
                        sessions,
                        envelope,
                        GrantId.APPROVAL_MANAGE,
                        authorization,
                        approval_ref=record.address,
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
                        "control session cannot decide this capability class",
                        {
                            "target": envelope.target,
                            "authorization": authorization.value,
                        },
                    )
            if record.terminal:
                return ControlOutcome(
                    envelope.id,
                    envelope.trace_id,
                    _approval_result(record),
                )
            if record.state is not ApprovalState.PRESENTED:
                return _error(
                    envelope,
                    ControlErrorCode.VALIDATION_FAILED,
                    "application",
                    True,
                    "approval must be presented before an operator decision",
                    {"target": envelope.target, "state": record.state.value},
                )
            verdict = arguments.approval_verdict
            scope = arguments.approval_scope
            assert verdict is not None
            if scope is ApprovalScope.REMEMBERED and not approvals.remembered_allowed:
                return _error(
                    envelope,
                    ControlErrorCode.CONSENT_DENIED,
                    "capability",
                    False,
                    "remembered approval scope is not permitted by this profile",
                    {"target": envelope.target},
                )
            grant: CapabilityGrant | None = None
            recipient = record.request.session_id
            if verdict is ApprovalVerdict.ALLOW and recipient:
                recipient_record = sessions.find(recipient) if sessions is not None else None
                if recipient_record is None or recipient_record.state not in {
                    SessionState.ACTIVE,
                    SessionState.PAUSED,
                }:
                    return _error(
                        envelope,
                        ControlErrorCode.SESSION_NOT_ACTIVE,
                        "capability",
                        True,
                        "approval requester session is no longer active",
                        {"sessionId": recipient},
                    )
                if scope is not ApprovalScope.ONCE:
                    grant_id = _CAPABILITY_GRANTS.get(record.request.capability)
                    if grant_id is None:
                        return _error(
                            envelope,
                            ControlErrorCode.VALIDATION_FAILED,
                            "capability",
                            False,
                            "approval capability cannot issue a control grant",
                            {"capability": record.request.capability},
                        )
                    grant = CapabilityGrant(
                        grant_id,
                        "*" if scope is ApprovalScope.SESSION else record.request.target,
                    )
            decided = approvals.decide_operator(
                record.request.identifier,
                verdict,
                scope,
            )
            if grant is not None:
                assert sessions is not None
                sessions.grant(recipient, grant)
            return ControlOutcome(
                envelope.id,
                envelope.trace_id,
                _approval_result(decided),
            )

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
        if arguments.offset > len(canonical):
            return _error(
                envelope,
                ControlErrorCode.VALIDATION_FAILED,
                "property",
                True,
                "list cursor is outside the current address page",
                {"cursor": str(arguments.offset)},
            )
        selected = canonical[
            arguments.offset : arguments.offset + arguments.page_size
        ]
        next_offset = arguments.offset + len(selected)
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
        "queue",
        "scheduler",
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
        "approvals",
        "audit",
        "watches",
        "watches_by_cancellation",
        "next_subscription",
        "watch_timer_id",
        "watch_events",
        "watch_events_coalesced",
        "watch_expired",
        "watch_cancelled",
        "closed",
    )

    def __init__(
        self,
        queue: RuntimeQueue,
        resolver: ControlObjectResolver,
        scheduler: Scheduler,
        sessions: SessionRegistry | None,
        approvals: ApprovalRegistry | None,
        audit: AuditLog | None,
    ) -> None:
        self.queue = queue
        self.resolver: ControlObjectResolver | None = resolver
        self.sessions: SessionRegistry | None = sessions
        self.approvals: ApprovalRegistry | None = approvals
        self.audit: AuditLog | None = audit
        self.scheduler = scheduler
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
        self.watches: dict[str, _WatchSubscription] = {}
        self.watches_by_cancellation: dict[str, str] = {}
        self.next_subscription = 0
        self.watch_timer_id = 0
        self.watch_events = 0
        self.watch_events_coalesced = 0
        self.watch_expired = 0
        self.watch_cancelled = 0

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


def _watch_fingerprint(snapshot: Mapping[str, object]) -> str:
    return json.dumps(
        dict(snapshot),
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def _watch_event(
    subscription: _WatchSubscription,
    kind: str,
) -> ControlOutcome:
    return ControlOutcome(
        subscription.envelope.id,
        subscription.envelope.trace_id,
        {
            "subscriptionId": subscription.identifier,
            "target": subscription.envelope.target,
            "sequence": subscription.sequence,
            "generation": subscription.generation,
            "kind": kind,
            "diff": {
                "op": "replace",
                "path": "",
                "value": deepcopy(subscription.snapshot),
            },
            "droppedEvents": subscription.dropped_events,
            "leaseExpiresMs": subscription.expires_ms,
        },
    )


def _watch_authorization(
    sessions: SessionRegistry | None,
    envelope: ControlEnvelope,
) -> AuthorizationResult:
    session_id = envelope.session_id
    if session_id is None or session_id == "internal":
        return AuthorizationResult.GRANTED
    if sessions is None:
        return AuthorizationResult.SESSION_NOT_ACTIVE
    target_class = parse_address(envelope.target).object_class
    required = (
        GrantId.TREE_READ if target_class == "semantree" else GrantId.STATE_READ
    )
    return sessions.authorize(
        session_id,
        envelope.capability_token,
        required,
        envelope.target,
    )


def _watch_denied(
    envelope: ControlEnvelope,
    authorization: AuthorizationResult,
) -> ControlOutcome:
    return _error(
        envelope,
        (
            ControlErrorCode.SESSION_NOT_ACTIVE
            if authorization is AuthorizationResult.SESSION_NOT_ACTIVE
            else ControlErrorCode.CAPABILITY_DENIED
        ),
        "capability",
        authorization is AuthorizationResult.TOKEN_EXPIRED,
        "control session cannot watch this object state",
        {
            "target": envelope.target,
            "authorization": authorization.value,
        },
    )


def _end_watch(
    state: _DispatcherState,
    identifier: str,
    outcome: ControlOutcome,
) -> None:
    with state.lock:
        subscription = state.watches.pop(identifier, None)
        if subscription is None:
            return
        state.watches_by_cancellation.pop(subscription.cancellation_token, None)
    _audit_result(state.audit, state.sessions, subscription.envelope, outcome)
    state.deliver(subscription.completion, outcome)


def _deliver_outcome(
    state: _DispatcherState,
    envelope: ControlEnvelope,
    completion: ControlCompletion,
    outcome: ControlOutcome,
) -> None:
    _audit_result(state.audit, state.sessions, envelope, outcome)
    state.deliver(completion, outcome)


def _post_watch_delivery(state: _DispatcherState, identifier: str) -> None:
    owner = weakref.ref(state)

    def deliver() -> None:
        selected = owner()
        if selected is None:
            return
        with selected.lock:
            subscription = selected.watches.get(identifier)
            if subscription is None:
                return
            envelope = subscription.envelope
            expires_ms = subscription.expires_ms
            sessions = selected.sessions
        if selected.scheduler.now_ms >= expires_ms:
            with selected.lock:
                selected.watch_expired += 1
            _end_watch(
                selected,
                identifier,
                _error(
                    envelope,
                    ControlErrorCode.OPERATION_CANCELLED,
                    "protocol",
                    True,
                    "watch subscription lease expired before delivery",
                    {"subscriptionId": identifier, "target": envelope.target},
                ),
            )
            return
        session_id = envelope.session_id
        if session_id is not None and session_id != "internal":
            record = (
                None if sessions is None else sessions.find(session_id)
            )
            if record is not None and record.state is SessionState.PAUSED:
                with selected.lock:
                    subscription = selected.watches.get(identifier)
                    if subscription is not None:
                        if subscription.pending is not None:
                            subscription.dropped_events += 1
                            selected.watch_events_coalesced += 1
                        subscription.pending = None
                        subscription.delivery_posted = False
                        subscription.suspended = True
                return
            authorization = _watch_authorization(sessions, envelope)
            if authorization is not AuthorizationResult.GRANTED:
                required = (
                    GrantId.TREE_READ
                    if parse_address(envelope.target).object_class == "semantree"
                    else GrantId.STATE_READ
                )
                _audit_capability(
                    selected.audit,
                    sessions,
                    envelope,
                    required,
                    authorization,
                )
                _end_watch(
                    selected,
                    identifier,
                    _watch_denied(envelope, authorization),
                )
                return
        with selected.lock:
            subscription = selected.watches.get(identifier)
            if subscription is None:
                return
            outcome = subscription.pending
            subscription.pending = None
            subscription.delivery_posted = False
            callback = subscription.completion
            if outcome is not None:
                selected.watch_events += 1
        if outcome is None:
            return
        try:
            callback(outcome)
        except Exception:
            with selected.lock:
                selected.completion_failures += 1

    posted = state.queue.post(Message(Lane.INTERNAL, deliver))
    if posted is PostResult.REJECTED:
        return
    with state.lock:
        subscription = state.watches.get(identifier)
        if subscription is not None:
            subscription.delivery_posted = True


def _queue_watch_event(
    state: _DispatcherState,
    identifier: str,
    kind: str,
) -> None:
    with state.lock:
        subscription = state.watches.get(identifier)
        if subscription is None:
            return
        if subscription.pending is not None:
            subscription.dropped_events += 1
            state.watch_events_coalesced += 1
        subscription.pending = _watch_event(subscription, kind)
        should_post = not subscription.delivery_posted
    if should_post:
        _post_watch_delivery(state, identifier)


def _schedule_watch_tick(state: _DispatcherState) -> None:
    with state.lock:
        if state.closed or state.watch_timer_id or not state.watches:
            return
    owner = weakref.ref(state)

    def tick() -> None:
        selected = owner()
        if selected is None:
            return
        with selected.lock:
            selected.watch_timer_id = 0
            identifiers = tuple(selected.watches)
        for identifier in identifiers:
            _poll_watch(selected, identifier)
        _schedule_watch_tick(selected)

    timer_id = state.scheduler.call_later(_WATCH_POLL_INTERVAL_MS, tick)
    with state.lock:
        if state.closed or not state.watches:
            state.scheduler.cancel(timer_id)
        else:
            state.watch_timer_id = timer_id


def _poll_watch(state: _DispatcherState, identifier: str) -> None:
    with state.lock:
        subscription = state.watches.get(identifier)
        resolver = state.resolver
        sessions = state.sessions
        if subscription is None or resolver is None:
            return
        envelope = subscription.envelope
        expires_ms = subscription.expires_ms
    if state.scheduler.now_ms >= expires_ms:
        with state.lock:
            state.watch_expired += 1
        _end_watch(
            state,
            identifier,
            _error(
                envelope,
                ControlErrorCode.OPERATION_CANCELLED,
                "protocol",
                True,
                "watch subscription lease expired",
                {"subscriptionId": identifier, "target": envelope.target},
            ),
        )
        return
    session_id = envelope.session_id
    if session_id is not None and session_id != "internal":
        assert sessions is not None
        record = sessions.find(session_id)
        if record is not None and record.state is SessionState.PAUSED:
            with state.lock:
                selected = state.watches.get(identifier)
                if selected is not None:
                    selected.suspended = True
            return
        authorization = _watch_authorization(sessions, envelope)
        if authorization is not AuthorizationResult.GRANTED:
            required = (
                GrantId.TREE_READ
                if parse_address(envelope.target).object_class == "semantree"
                else GrantId.STATE_READ
            )
            _audit_capability(
                state.audit,
                sessions,
                envelope,
                required,
                authorization,
            )
            _end_watch(state, identifier, _watch_denied(envelope, authorization))
            return
    try:
        snapshot = resolver.watch_snapshot(envelope.target)
    except (ControlObjectResolverError, ValueError, TypeError):
        snapshot = None
    if snapshot is None:
        _end_watch(
            state,
            identifier,
            _error(
                envelope,
                ControlErrorCode.ADDRESS_UNRESOLVABLE,
                "protocol",
                False,
                "watched control target is no longer live",
                {"subscriptionId": identifier, "target": envelope.target},
            ),
        )
        return
    document = snapshot.to_json()
    fingerprint = _watch_fingerprint(document)
    kind: str | None = None
    should_retry = False
    with state.lock:
        selected = state.watches.get(identifier)
        if selected is None:
            return
        if selected.suspended:
            selected.suspended = False
            if fingerprint != selected.fingerprint:
                selected.generation += 1
            selected.sequence += 1
            selected.snapshot = document
            selected.fingerprint = fingerprint
            kind = "resumed"
        elif fingerprint != selected.fingerprint:
            selected.sequence += 1
            selected.generation += 1
            selected.snapshot = document
            selected.fingerprint = fingerprint
            kind = "changed"
        should_retry = (
            selected.pending is not None and not selected.delivery_posted
        )
    if kind is not None:
        _queue_watch_event(state, identifier, kind)
    elif should_retry:
        _post_watch_delivery(state, identifier)


def _execute_watch(
    state: _DispatcherState,
    envelope: ControlEnvelope,
    submitted_ms: int,
    completion: ControlCompletion,
) -> None:
    if state.scheduler.now_ms >= submitted_ms + envelope.effective_timeout_ms:
        _deliver_outcome(
            state,
            envelope,
            completion,
            _error(
                envelope,
                ControlErrorCode.OPERATION_TIMEOUT,
                "protocol",
                True,
                "control operation exceeded its timeout",
                {"target": envelope.target, "method": envelope.method},
            ),
        )
        return
    authorization = _watch_authorization(state.sessions, envelope)
    required = (
        GrantId.TREE_READ
        if parse_address(envelope.target).object_class == "semantree"
        else GrantId.STATE_READ
    )
    if authorization is not AuthorizationResult.GRANTED:
        _audit_capability(
            state.audit,
            state.sessions,
            envelope,
            required,
            authorization,
        )
    if authorization is not AuthorizationResult.GRANTED:
        _deliver_outcome(
            state,
            envelope,
            completion,
            _watch_denied(envelope, authorization),
        )
        return
    assert envelope.cancellation_token is not None
    with state.lock:
        existing_id = state.watches_by_cancellation.get(
            envelope.cancellation_token
        )
        existing = (
            None if existing_id is None else state.watches.get(existing_id)
        )
    if existing is not None:
        if (
            existing.session_key
            != (envelope.session_id if envelope.session_id is not None else "internal")
            or existing.envelope.target != envelope.target
        ):
            _deliver_outcome(
                state,
                envelope,
                completion,
                _error(
                    envelope,
                    ControlErrorCode.VALIDATION_FAILED,
                    "protocol",
                    False,
                    "cancellationToken already identifies another watch",
                    {"cancellationToken": envelope.cancellation_token},
                ),
            )
            return
        with state.lock:
            selected = state.watches.get(existing.identifier)
            if selected is None:
                return
            selected.expires_ms = (
                state.scheduler.now_ms + envelope.effective_timeout_ms
            )
            outcome = _watch_event(selected, "renewed")
            state.watch_events += 1
        _deliver_outcome(state, envelope, completion, outcome)
        _schedule_watch_tick(state)
        return
    resolver = state.resolver
    if resolver is None:
        return
    try:
        snapshot = resolver.watch_snapshot(envelope.target)
    except (ControlObjectResolverError, ValueError, TypeError):
        snapshot = None
    if snapshot is None:
        _deliver_outcome(
            state,
            envelope,
            completion,
            _error(
                envelope,
                ControlErrorCode.ADDRESS_UNRESOLVABLE,
                "protocol",
                False,
                "control target is no longer live",
                {
                    "target": envelope.target,
                    "class": parse_address(envelope.target).object_class,
                },
            ),
        )
        return
    session_key = envelope.session_id if envelope.session_id is not None else "internal"
    document = snapshot.to_json()
    with state.lock:
        count = sum(
            item.session_key == session_key for item in state.watches.values()
        )
        if count >= _MAX_SUBSCRIPTIONS_PER_SESSION:
            full = True
        else:
            full = False
            state.next_subscription += 1
            identifier = f"sub-{state.next_subscription}"
            subscription = _WatchSubscription(
                identifier,
                envelope,
                completion,
                session_key,
                envelope.cancellation_token,
                state.scheduler.now_ms + envelope.effective_timeout_ms,
                document,
                _watch_fingerprint(document),
            )
            state.watches[identifier] = subscription
            state.watches_by_cancellation[envelope.cancellation_token] = identifier
            state.watch_events += 1
            outcome = _watch_event(subscription, "snapshot")
    if full:
        _deliver_outcome(
            state,
            envelope,
            completion,
            _error(
                envelope,
                ControlErrorCode.VALIDATION_FAILED,
                "protocol",
                True,
                "session watch-subscription bound is full",
                {"maxSubscriptionsPerSession": _MAX_SUBSCRIPTIONS_PER_SESSION},
            ),
        )
        return
    _deliver_outcome(state, envelope, completion, outcome)
    _schedule_watch_tick(state)


class ControlDispatcher:
    """Run neutral operations and bounded watch streams on the runtime queue."""

    def __init__(
        self,
        queue: RuntimeQueue,
        scheduler: Scheduler,
        resolver: ControlObjectResolver,
        sessions: SessionRegistry | None = None,
        approvals: ApprovalRegistry | None = None,
        audit: AuditLog | None = None,
    ) -> None:
        if not isinstance(queue, RuntimeQueue):
            raise TypeError("control dispatcher requires a RuntimeQueue")
        if not isinstance(scheduler, Scheduler):
            raise TypeError("control dispatcher requires a Scheduler")
        if not isinstance(resolver, ControlObjectResolver):
            raise TypeError("control dispatcher resolver does not satisfy its protocol")
        self._queue = queue
        if sessions is not None and not isinstance(sessions, SessionRegistry):
            raise TypeError("control sessions must be a SessionRegistry")
        if approvals is not None and not isinstance(approvals, ApprovalRegistry):
            raise TypeError("control approvals must be an ApprovalRegistry")
        if audit is not None and not isinstance(audit, AuditLog):
            raise TypeError("control audit must be an AuditLog")
        self._state = _DispatcherState(
            queue,
            resolver,
            scheduler,
            sessions,
            approvals,
            audit,
        )

    def submit(
        self,
        envelope: ControlEnvelope,
        completion: ControlCompletion,
    ) -> bool:
        if not isinstance(envelope, ControlEnvelope):
            raise TypeError("control submit requires a ControlEnvelope")
        if not callable(completion):
            raise TypeError("control completion must be callable")
        arguments = _validate_dispatch_arguments(envelope)
        state = self._state
        with state.lock:
            if state.closed:
                raise RuntimeError("control dispatcher is closed")
            sessions = state.sessions
            approvals = state.approvals
            audit = state.audit
        approval_ref = (
            envelope.target
            if parse_address(envelope.target).object_class == "approval"
            else None
        )
        _audit_append(
            audit,
            sessions,
            envelope,
            "operation.invoke",
            "pending",
            payload=cast(JsonValue, envelope.to_json()),
            approval_ref=approval_ref,
        )

        def complete_before_queue(outcome: ControlOutcome) -> None:
            _audit_result(audit, sessions, envelope, outcome)
            with state.lock:
                state.accepted += 1
            state.deliver(completion, outcome)

        external_session = (
            envelope.session_id
            if envelope.session_id not in {None, "internal"}
            else None
        )
        if external_session is not None:
            session = (
                None
                if sessions is None
                else sessions.find_for_admission(external_session)
            )
            if session is None or session.state is not SessionState.ACTIVE:
                complete_before_queue(
                    _error(
                        envelope,
                        ControlErrorCode.SESSION_NOT_ACTIVE,
                        "capability",
                        True,
                        "control session is not active",
                        {"sessionId": external_session},
                    )
                )
                return True

            required: GrantId | None = None
            resource = envelope.target
            capability_approval_ref: str | None = None
            if envelope.method in {"get", "watch"}:
                required = (
                    GrantId.TREE_READ
                    if parse_address(envelope.target).object_class == "semantree"
                    else GrantId.STATE_READ
                )
            elif envelope.method == "approval.decide":
                parsed = parse_address(envelope.target)
                retained = (
                    None
                    if approvals is None or not parsed.chain
                    else approvals.find_for_admission(parsed.chain[-1][1])
                )
                if retained is None or retained.address != envelope.target:
                    complete_before_queue(
                        _error(
                            envelope,
                            ControlErrorCode.ADDRESS_UNRESOLVABLE,
                            "protocol",
                            False,
                            "approval target is no longer retained",
                            {"target": envelope.target},
                        )
                    )
                    return True
                capability_approval_ref = retained.address
                requested_grant = _CAPABILITY_GRANTS.get(
                    retained.request.capability
                )
                if (
                    retained.request.session_id == external_session
                    or requested_grant is GrantId.APPROVAL_MANAGE
                ):
                    _audit_capability(
                        audit,
                        sessions,
                        envelope,
                        GrantId.APPROVAL_MANAGE,
                        AuthorizationResult.DENIED,
                        approval_ref=capability_approval_ref,
                    )
                    complete_before_queue(
                        _error(
                            envelope,
                            ControlErrorCode.CAPABILITY_DENIED,
                            "capability",
                            False,
                            "approval authority is never self-delegating",
                            {
                                "target": envelope.target,
                                "capability": retained.request.capability,
                            },
                        )
                    )
                    return True
                required = GrantId.APPROVAL_MANAGE
                resource = retained.request.capability
            if required is not None:
                authorization = (
                    AuthorizationResult.SESSION_NOT_ACTIVE
                    if sessions is None
                    else sessions.authorize_for_admission(
                        external_session,
                        envelope.capability_token,
                        required,
                        resource,
                        state.scheduler.now_ms,
                    )
                )
                _audit_capability(
                    audit,
                    sessions,
                    envelope,
                    required,
                    authorization,
                    approval_ref=capability_approval_ref,
                )
                if authorization is not AuthorizationResult.GRANTED:
                    complete_before_queue(
                        _error(
                            envelope,
                            (
                                ControlErrorCode.SESSION_NOT_ACTIVE
                                if authorization
                                is AuthorizationResult.SESSION_NOT_ACTIVE
                                else ControlErrorCode.CAPABILITY_DENIED
                            ),
                            "capability",
                            authorization is AuthorizationResult.TOKEN_EXPIRED,
                            "control request failed pre-admission authorization",
                            {
                                "target": envelope.target,
                                "authorization": authorization.value,
                            },
                        )
                    )
                    return True

        closed_during_admission = False
        request = 0
        submitted_ms = 0
        with state.lock:
            if state.closed:
                closed_during_admission = True
            else:
                state.next_request += 1
                request = state.next_request
                state.pending[request] = (envelope, completion)
                submitted_ms = state.scheduler.now_ms
        if closed_during_admission:
            complete_before_queue(
                _error(
                    envelope,
                    ControlErrorCode.OPERATION_CANCELLED,
                    "protocol",
                    False,
                    "control dispatcher closed during admission",
                )
            )
            return True
        owner = weakref.ref(state)

        def execute() -> None:
            selected = owner()
            if selected is None:
                return
            with selected.lock:
                pending = selected.pending.pop(request, None)
                resolver = selected.resolver
                sessions = selected.sessions
                approvals = selected.approvals
                audit = selected.audit
            if pending is None or resolver is None:
                return
            _pending_envelope, callback = pending
            if envelope.method == "watch":
                _execute_watch(selected, envelope, submitted_ms, callback)
            else:
                outcome = _execute(
                    resolver,
                    sessions,
                    approvals,
                    audit,
                    selected.scheduler,
                    envelope,
                    submitted_ms,
                    arguments,
                )
                _audit_result(audit, sessions, envelope, outcome)
                selected.deliver(callback, outcome)

        posted = self._queue.post(Message(Lane.INTERNAL, execute))
        if posted is PostResult.REJECTED:
            with state.lock:
                state.pending.pop(request, None)
                state.rejected += 1
            _audit_result(
                audit,
                sessions,
                envelope,
                _error(
                    envelope,
                    ControlErrorCode.OPERATION_CANCELLED,
                    "protocol",
                    True,
                    "control queue rejected the admitted request",
                ),
            )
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
                active_subscriptions=len(state.watches),
                watch_events=state.watch_events,
                watch_events_coalesced=state.watch_events_coalesced,
                watch_expired=state.watch_expired,
                watch_cancelled=state.watch_cancelled,
            )

    def cancel(self, cancellation_token: str) -> bool:
        if (
            not isinstance(cancellation_token, str)
            or not cancellation_token
            or "\x00" in cancellation_token
            or len(cancellation_token) > 256
        ):
            raise ValueError("control cancellation token must be bounded text")
        state = self._state
        with state.lock:
            if state.closed:
                return False
            identifier = state.watches_by_cancellation.get(cancellation_token)
            if identifier is None:
                return False
            subscription = state.watches.get(identifier)
            if subscription is None:
                return False
            envelope = subscription.envelope
        owner = weakref.ref(state)

        def cancel_watch() -> None:
            selected = owner()
            if selected is None:
                return
            with selected.lock:
                current = selected.watches_by_cancellation.get(cancellation_token)
                if current != identifier:
                    return
                selected.watch_cancelled += 1
            _end_watch(
                selected,
                identifier,
                _error(
                    envelope,
                    ControlErrorCode.OPERATION_CANCELLED,
                    "protocol",
                    False,
                    "watch subscription cancelled",
                    {"subscriptionId": identifier, "target": envelope.target},
                ),
            )

        return state.queue.post(Message(Lane.INTERNAL, cancel_watch)) is not PostResult.REJECTED

    def close(self) -> None:
        state = self._state
        with state.lock:
            if state.closed:
                return
            state.closed = True
            pending = tuple(state.pending.values())
            state.pending.clear()
            watches = tuple(state.watches.values())
            state.watches.clear()
            state.watches_by_cancellation.clear()
            watch_timer_id = state.watch_timer_id
            state.watch_timer_id = 0
            state.resolver = None
            sessions = state.sessions
            audit = state.audit
            state.sessions = None
            state.approvals = None
            state.audit = None
            state.cancelled_on_close += len(pending) + len(watches)
        if watch_timer_id:
            state.scheduler.cancel(watch_timer_id)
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
            _audit_result(audit, sessions, envelope, outcome)
            state.deliver(completion, outcome)
        for subscription in watches:
            outcome = ControlOutcome(
                subscription.envelope.id,
                subscription.envelope.trace_id,
                error=StructuredControlError(
                    ControlErrorCode.OPERATION_CANCELLED,
                    "protocol",
                    False,
                    "control dispatcher closed watch subscription",
                    {
                        "subscriptionId": subscription.identifier,
                        "target": subscription.envelope.target,
                    },
                ),
            )
            _audit_result(audit, sessions, subscription.envelope, outcome)
            state.deliver(
                subscription.completion,
                outcome,
            )

    def __enter__(self) -> ControlDispatcher:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()
