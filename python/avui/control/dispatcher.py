"""Central-queue dispatch for the neutral AVUI control plane."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass, field, replace
import json
from pathlib import Path
from threading import Lock
from types import MappingProxyType
from typing import Final, cast
import weakref

from avui.core import canonicalize_address, parse_address
from avui.core.persistence import JsonValue
from avui.runtime import Lane, Message, PostResult, RuntimeQueue, Scheduler
from avui.persistence.export import (
    ExportFormat,
    ExportOperationResult,
    ExportRequest,
    ExportScope,
)

from .approval import (
    MAX_PENDING_APPROVALS,
    ApprovalOrigin,
    ApprovalOriginKind,
    ApprovalRecord,
    ApprovalRegistry,
    ApprovalRequest,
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
    CommandInvocationAdmission,
    CommandInvocationResult,
    ControlObjectResolver,
    ControlObjectResolverError,
    InspectionReport,
    validate_input_events,
)
from .snapshot_service import SnapshotOperationResult
from .operation_catalog import operation_catalog
from .policy import (
    CapabilityPolicyDecision,
    CapabilityPolicyEngine,
    CapabilityPolicyRequest,
    CapabilityPolicyVerdict,
)
from .remembered_policy import RememberedPolicyRegistry
from .session import (
    AuthorizationResult,
    CapabilityGrant,
    GrantId,
    SessionRegistry,
    SessionState,
)

_ERROR_CATEGORIES: Final = frozenset(
    {
        "config",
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
_MAX_PARKED_ENVELOPES: Final = MAX_PENDING_APPROVALS
_WATCH_POLL_INTERVAL_MS: Final = 50
_MAX_COMMAND_IDEMPOTENCY_ENTRIES: Final = 1024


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
    active_parked: int = 0
    consent_required: int = 0
    consent_resumed: int = 0
    consent_denied: int = 0
    consent_continuation_rejected: int = 0
    active_command_invocations: int = 0
    command_cancelled: int = 0
    command_timed_out: int = 0
    active_exports: int = 0
    export_cancelled: int = 0
    export_timed_out: int = 0
    active_snapshots: int = 0
    snapshot_cancelled: int = 0
    snapshot_timed_out: int = 0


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
    property_name: str | None = None
    property_value: JsonValue | None = None
    selection_ranges: tuple[JsonValue, ...] | None = None
    scroll_row: int | None = None
    scroll_column: int = 0
    scroll_anchor: JsonValue | None = None
    command_arguments: Mapping[str, JsonValue] | None = None
    command_admission: CommandInvocationAdmission | None = None
    input_events: tuple[dict[str, JsonValue], ...] | None = None
    input_redacted_arguments: dict[str, JsonValue] | None = None
    export_request: ExportRequest | None = None
    snapshot_address: str | None = None
    lifecycle_action: str | None = None
    lifecycle_reason: str = ""


@dataclass(slots=True)
class _CommandOperation:
    envelope: ControlEnvelope
    completion: ControlCompletion
    correlation_id: str
    cancellation_token: str | None
    timer_id: int = 0
    idempotency_cache_key: str | None = None


@dataclass(slots=True)
class _ExportOperation:
    envelope: ControlEnvelope
    completion: ControlCompletion
    correlation_id: str
    cancellation_token: str | None
    request: ExportRequest
    timer_id: int = 0


@dataclass(slots=True)
class _SnapshotOperation:
    envelope: ControlEnvelope
    completion: ControlCompletion
    correlation_id: str
    cancellation_token: str | None
    snapshot_address: str | None
    timer_id: int = 0


@dataclass(slots=True)
class _CommandWaiter:
    envelope: ControlEnvelope
    completion: ControlCompletion


@dataclass(slots=True)
class _CommandIdempotencyEntry:
    fingerprint: str
    waiters: list[_CommandWaiter]
    terminal: ControlOutcome | None = None


@dataclass(frozen=True, slots=True)
class _ConsentAdmission:
    grant: GrantId
    resource: str
    decision: CapabilityPolicyDecision


@dataclass(frozen=True, slots=True)
class _CapabilityOverride:
    grant: GrantId
    resource: str
    remembered_policy: RememberedPolicyRegistry | None = None
    remembered_policy_id: str = ""
    operation: str = ""
    arguments: Mapping[str, JsonValue] = field(
        default_factory=lambda: MappingProxyType({})
    )

    def matches(self, grant: GrantId, resource: str) -> bool:
        if self.grant is not grant or self.resource != resource:
            return False
        return self.remembered_policy is None or self.remembered_policy.matches(
            self.remembered_policy_id,
            grant,
            self.operation,
            resource,
            self.arguments,
        )


@dataclass(slots=True)
class _ParkedEnvelope:
    envelope: ControlEnvelope
    completion: ControlCompletion
    arguments: _DispatchArguments
    grant: GrantId
    resource: str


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
    if envelope.method == "command.invoke":
        return _DispatchArguments(
            command_arguments=cast(Mapping[str, JsonValue], arguments)
        )
    if envelope.method == "input.inject":
        if set(arguments) != {"events"}:
            raise ControlEnvelopeError(
                ControlErrorCode.VALIDATION_FAILED,
                "input.inject arguments must contain exactly events",
            )
        try:
            events = validate_input_events(_thaw_json(arguments["events"]))
        except (ControlObjectResolverError, TypeError, ValueError) as error:
            raise ControlEnvelopeError(
                ControlErrorCode.VALIDATION_FAILED,
                f"input.inject arguments are invalid: {error}",
            ) from error
        redacted_events = deepcopy(list(events))
        for projection in redacted_events:
            payload = cast(dict[str, JsonValue], projection["payload"])
            if payload.get("text") is not None:
                payload["text"] = "[REDACTED]"
        return _DispatchArguments(
            input_events=events,
            input_redacted_arguments=cast(
                dict[str, JsonValue], {"events": redacted_events}
            ),
        )
    if envelope.method == "model.export":
        required = {"format", "destination", "scope", "force"}
        if set(arguments).difference(
            required | {"presentation"}
        ) or not required.issubset(arguments):
            raise ControlEnvelopeError(
                ControlErrorCode.VALIDATION_FAILED,
                "model.export arguments must contain format, destination, scope, force, and optional presentation",
            )
        try:
            format = ExportFormat(arguments["format"])
            export_scope = ExportScope(arguments["scope"])
        except (TypeError, ValueError) as error:
            raise ControlEnvelopeError(
                ControlErrorCode.VALIDATION_FAILED,
                "model.export format or scope is unknown",
            ) from error
        destination = arguments["destination"]
        force = arguments["force"]
        presentation = arguments.get("presentation")
        if not isinstance(destination, str) or type(force) is not bool:
            raise ControlEnvelopeError(
                ControlErrorCode.VALIDATION_FAILED,
                "model.export destination must be text and force must be boolean",
            )
        if presentation is not None and not isinstance(presentation, str):
            raise ControlEnvelopeError(
                ControlErrorCode.VALIDATION_FAILED,
                "model.export presentation must be a widget address",
            )
        target_class = parse_address(envelope.target).object_class
        if export_scope is ExportScope.WHAT_I_SEE:
            if target_class == "model" and presentation is None:
                raise ControlEnvelopeError(
                    ControlErrorCode.VALIDATION_FAILED,
                    "model export-what-I-see requires an explicit presentation",
                )
            if target_class != "model" and presentation is not None:
                raise ControlEnvelopeError(
                    ControlErrorCode.VALIDATION_FAILED,
                    "non-model export targets do not accept a presentation",
                )
        elif presentation is not None:
            raise ControlEnvelopeError(
                ControlErrorCode.VALIDATION_FAILED,
                "export-all does not accept a presentation",
            )
        try:
            request = ExportRequest(
                format,
                Path(destination),
                export_scope,
                force,
                presentation,
            )
        except (OSError, TypeError, ValueError) as error:
            raise ControlEnvelopeError(
                ControlErrorCode.VALIDATION_FAILED,
                f"model.export arguments are invalid: {error}",
            ) from error
        return _DispatchArguments(export_request=request)
    if envelope.method == "snapshot.capture":
        if arguments:
            raise ControlEnvelopeError(
                ControlErrorCode.VALIDATION_FAILED,
                "snapshot.capture arguments must be empty",
            )
        return _DispatchArguments()
    if envelope.method == "snapshot.restore":
        if set(arguments) != {"snapshot"} or not isinstance(
            arguments.get("snapshot"), str
        ):
            raise ControlEnvelopeError(
                ControlErrorCode.VALIDATION_FAILED,
                "snapshot.restore arguments must contain exactly snapshot",
            )
        snapshot_address = cast(str, arguments["snapshot"])
        try:
            parsed = parse_address(snapshot_address)
            target = parse_address(envelope.target)
            if (
                canonicalize_address(snapshot_address) != snapshot_address
                or parsed.object_class != "snapshot"
                or parsed.app != target.app
            ):
                raise ValueError("invalid snapshot address")
        except (TypeError, ValueError) as error:
            raise ControlEnvelopeError(
                ControlErrorCode.VALIDATION_FAILED,
                "snapshot.restore snapshot must be a canonical same-app snapshot address",
            ) from error
        return _DispatchArguments(snapshot_address=snapshot_address)
    if envelope.method == "lifecycle.control":
        if set(arguments).difference({"action", "reason"}):
            raise ControlEnvelopeError(
                ControlErrorCode.VALIDATION_FAILED,
                "lifecycle.control arguments contain an unknown field",
            )
        action = arguments.get("action")
        reason = arguments.get("reason", "control lifecycle request")
        if (
            not isinstance(action, str)
            or not action
            or "\x00" in action
            or len(action) > 32
            or not isinstance(reason, str)
            or not reason
            or "\x00" in reason
            or len(reason) > 1024
        ):
            raise ControlEnvelopeError(
                ControlErrorCode.VALIDATION_FAILED,
                "lifecycle.control action and reason must be bounded text",
            )
        object_class = parse_address(envelope.target).object_class
        valid = (
            (object_class in {"app", "view"} and action == "stop")
            or (
                object_class == "session"
                and action in {"pause", "resume", "quarantine", "stop"}
            )
        )
        if not valid:
            raise ControlEnvelopeError(
                ControlErrorCode.VALIDATION_FAILED,
                "lifecycle.control action is not supported for the target class",
            )
        return _DispatchArguments(
            lifecycle_action=action,
            lifecycle_reason=reason,
        )
    if envelope.method in {
        "inspect",
        "get",
        "watch",
        "focus.set",
        "provider.refresh",
        "binding.update",
    }:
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
    if envelope.method == "property.set":
        if set(arguments).difference({"property", "value"}):
            raise ControlEnvelopeError(
                ControlErrorCode.VALIDATION_FAILED,
                "property.set arguments contain an unknown field",
            )
        property_name = arguments.get("property")
        if (
            not isinstance(property_name, str)
            or not property_name
            or "\x00" in property_name
            or len(property_name) > 256
        ):
            raise ControlEnvelopeError(
                ControlErrorCode.VALIDATION_FAILED,
                "property.set property must be bounded non-empty text",
            )
        if "value" not in arguments:
            raise ControlEnvelopeError(
                ControlErrorCode.VALIDATION_FAILED,
                "property.set value is required",
            )
        return _DispatchArguments(
            property_name=property_name,
            property_value=cast(JsonValue, _thaw_json(arguments["value"])),
        )
    if envelope.method == "selection.apply":
        if set(arguments) != {"ranges"}:
            raise ControlEnvelopeError(
                ControlErrorCode.VALIDATION_FAILED,
                "selection.apply arguments must contain exactly ranges",
            )
        ranges = arguments["ranges"]
        if not isinstance(ranges, (list, tuple)) or len(ranges) > 4096:
            raise ControlEnvelopeError(
                ControlErrorCode.VALIDATION_FAILED,
                "selection.apply ranges must be a bounded array",
            )
        return _DispatchArguments(
            selection_ranges=tuple(
                cast(JsonValue, _thaw_json(value)) for value in ranges
            )
        )
    if envelope.method == "scroll.to":
        if set(arguments).difference({"offset", "anchor", "column"}):
            raise ControlEnvelopeError(
                ControlErrorCode.VALIDATION_FAILED,
                "scroll.to arguments contain an unknown field",
            )
        has_offset = "offset" in arguments
        has_anchor = "anchor" in arguments
        if has_offset == has_anchor:
            raise ControlEnvelopeError(
                ControlErrorCode.VALIDATION_FAILED,
                "scroll.to requires exactly one offset or anchor",
            )

        def nonnegative(value: object, maximum: int, field: str) -> int:
            if type(value) is not int or not 0 <= value <= maximum:
                raise ControlEnvelopeError(
                    ControlErrorCode.VALIDATION_FAILED,
                    f"{field} must be a bounded non-negative integer",
                )
            return value

        if has_offset:
            offset = arguments["offset"]
            if (
                "column" in arguments
                or not isinstance(offset, Mapping)
                or set(offset).difference({"row", "column"})
                or "row" not in offset
            ):
                raise ControlEnvelopeError(
                    ControlErrorCode.VALIDATION_FAILED,
                    "scroll.to offset must be {row, column?} with no other fields",
                )
            return _DispatchArguments(
                scroll_row=nonnegative(
                    offset["row"], 2**63 - 1, "scroll.to offset.row"
                ),
                scroll_column=nonnegative(
                    offset.get("column", 0), 1_000_000, "scroll.to offset.column"
                ),
            )
        anchor = arguments["anchor"]
        if anchor is None:
            raise ControlEnvelopeError(
                ControlErrorCode.VALIDATION_FAILED,
                "scroll.to anchor must be a non-null exact JSON value",
            )
        return _DispatchArguments(
            scroll_column=nonnegative(
                arguments.get("column", 0), 1_000_000, "scroll.to column"
            ),
            scroll_anchor=cast(JsonValue, _thaw_json(anchor)),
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


def _catalog_grant_for_operation(envelope: ControlEnvelope) -> GrantId | None:
    descriptor = operation_catalog().descriptor(envelope.method)
    capabilities = descriptor.capabilities_for_target(
        parse_address(envelope.target).object_class
    )
    if not capabilities:
        return None
    if len(capabilities) != 1:
        raise RuntimeError(
            "control operation requires an explicit alternative-grant selector"
        )
    try:
        return _CAPABILITY_GRANTS[capabilities[0]]
    except KeyError as error:
        raise RuntimeError(
            "control operation catalog capability is unmapped"
        ) from error


def _approval_result(record: ApprovalRecord) -> dict[str, object]:
    outcome = (
        "withdrawn"
        if record.state is ApprovalState.WITHDRAWN
        else None
        if record.verdict is None
        else record.verdict.value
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
    redacted_payload: JsonValue | None = None,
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
            redacted_payload=redacted_payload,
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
    redacted_payload: JsonValue | None = None,
) -> None:
    result = "granted" if authorization is AuthorizationResult.GRANTED else "denied"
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
        redacted_payload=redacted_payload,
    )


def _audit_policy(
    audit: AuditLog | None,
    sessions: SessionRegistry | None,
    envelope: ControlEnvelope,
    grant: GrantId,
    authorization: AuthorizationResult,
    verdict: CapabilityPolicyVerdict,
    *,
    approval_ref: str | None = None,
    redacted_payload: JsonValue | None = None,
) -> None:
    _audit_append(
        audit,
        sessions,
        envelope,
        "capability.check",
        verdict.value,
        payload=cast(JsonValue, envelope.to_json()),
        capability_check=AuditCapabilityCheck(grant.value, verdict.value),
        approval_ref=approval_ref,
        error_code=(
            None
            if verdict is CapabilityPolicyVerdict.GRANTED
            else (
                ControlErrorCode.CONSENT_REQUIRED.value
                if verdict is CapabilityPolicyVerdict.CONSENT_REQUIRED
                else (
                    ControlErrorCode.CAPABILITY_DENIED.value
                    if authorization is AuthorizationResult.GRANTED
                    else authorization.value
                )
            )
        ),
        redacted_payload=redacted_payload,
    )


def _audit_result(
    audit: AuditLog | None,
    sessions: SessionRegistry | None,
    envelope: ControlEnvelope,
    outcome: ControlOutcome,
    *,
    approval_ref: str | None = None,
) -> None:
    _audit_append(
        audit,
        sessions,
        envelope,
        "operation.result",
        "succeeded" if outcome.ok else "failed",
        payload=cast(JsonValue, outcome.to_json()),
        approval_ref=(
            approval_ref
            if approval_ref is not None
            else (
                envelope.target
                if parse_address(envelope.target).object_class == "approval"
                else None
            )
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
    one_shot: _CapabilityOverride | None = None,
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
                allowed = authorization is AuthorizationResult.GRANTED or (
                    one_shot is not None
                    and one_shot.matches(required, envelope.target)
                    and authorization
                    in {AuthorizationResult.DENIED, AuthorizationResult.OUT_OF_SCOPE}
                )
                if not allowed:
                    _audit_capability(
                        audit,
                        sessions,
                        envelope,
                        required,
                        authorization,
                    )
                if not allowed:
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

        if envelope.method == "focus.set":
            required = GrantId.PROPERTY_WRITE
            if external_session is not None:
                assert sessions is not None
                authorization = sessions.authorize(
                    external_session,
                    envelope.capability_token,
                    required,
                    envelope.target,
                )
                allowed = authorization is AuthorizationResult.GRANTED or (
                    one_shot is not None
                    and one_shot.matches(required, envelope.target)
                    and authorization
                    in {AuthorizationResult.DENIED, AuthorizationResult.OUT_OF_SCOPE}
                )
                if not allowed:
                    _audit_capability(
                        audit,
                        sessions,
                        envelope,
                        required,
                        authorization,
                    )
                    return _error(
                        envelope,
                        (
                            ControlErrorCode.SESSION_NOT_ACTIVE
                            if authorization is AuthorizationResult.SESSION_NOT_ACTIVE
                            else ControlErrorCode.CAPABILITY_DENIED
                        ),
                        "capability",
                        authorization is AuthorizationResult.TOKEN_EXPIRED,
                        "control session cannot change focus for this target",
                        {
                            "target": envelope.target,
                            "authorization": authorization.value,
                        },
                    )
            try:
                focus_result = resolver.focus_set(envelope.target)
                if focus_result is None:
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
                return ControlOutcome(
                    envelope.id,
                    envelope.trace_id,
                    focus_result.to_json(),
                )
            except Exception as failure:
                return _error(
                    envelope,
                    ControlErrorCode.VALIDATION_FAILED,
                    "widget",
                    False,
                    "focus target rejected the requested focus change",
                    {"target": envelope.target, "diagnostic": str(failure)},
                )

        if envelope.method == "selection.apply":
            required = GrantId.PROPERTY_WRITE
            if external_session is not None:
                assert sessions is not None
                authorization = sessions.authorize(
                    external_session,
                    envelope.capability_token,
                    required,
                    envelope.target,
                )
                allowed = authorization is AuthorizationResult.GRANTED or (
                    one_shot is not None
                    and one_shot.matches(required, envelope.target)
                    and authorization
                    in {AuthorizationResult.DENIED, AuthorizationResult.OUT_OF_SCOPE}
                )
                if not allowed:
                    _audit_capability(
                        audit,
                        sessions,
                        envelope,
                        required,
                        authorization,
                    )
                    return _error(
                        envelope,
                        (
                            ControlErrorCode.SESSION_NOT_ACTIVE
                            if authorization is AuthorizationResult.SESSION_NOT_ACTIVE
                            else ControlErrorCode.CAPABILITY_DENIED
                        ),
                        "capability",
                        authorization is AuthorizationResult.TOKEN_EXPIRED,
                        "control session cannot change selection for this target",
                        {
                            "target": envelope.target,
                            "authorization": authorization.value,
                        },
                    )
            try:
                if arguments.selection_ranges is None:
                    raise RuntimeError("selection ranges were not validated")
                selection_result = resolver.selection_apply(
                    envelope.target,
                    arguments.selection_ranges,
                )
                if selection_result is None:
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
                return ControlOutcome(
                    envelope.id,
                    envelope.trace_id,
                    selection_result.to_json(),
                )
            except Exception as failure:
                return _error(
                    envelope,
                    ControlErrorCode.VALIDATION_FAILED,
                    "widget",
                    False,
                    "selection target rejected the requested ranges",
                    {"target": envelope.target, "diagnostic": str(failure)},
                )

        if envelope.method == "scroll.to":
            required = GrantId.PROPERTY_WRITE
            if external_session is not None:
                assert sessions is not None
                authorization = sessions.authorize(
                    external_session,
                    envelope.capability_token,
                    required,
                    envelope.target,
                )
                allowed = authorization is AuthorizationResult.GRANTED or (
                    one_shot is not None
                    and one_shot.matches(required, envelope.target)
                    and authorization
                    in {AuthorizationResult.DENIED, AuthorizationResult.OUT_OF_SCOPE}
                )
                if not allowed:
                    _audit_capability(
                        audit,
                        sessions,
                        envelope,
                        required,
                        authorization,
                    )
                    return _error(
                        envelope,
                        (
                            ControlErrorCode.SESSION_NOT_ACTIVE
                            if authorization is AuthorizationResult.SESSION_NOT_ACTIVE
                            else ControlErrorCode.CAPABILITY_DENIED
                        ),
                        "capability",
                        authorization is AuthorizationResult.TOKEN_EXPIRED,
                        "control session cannot scroll this target",
                        {
                            "target": envelope.target,
                            "authorization": authorization.value,
                        },
                    )
            try:
                scroll_result = resolver.scroll_to(
                    envelope.target,
                    arguments.scroll_row,
                    arguments.scroll_column,
                    arguments.scroll_anchor,
                )
                if scroll_result is None:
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
                return ControlOutcome(
                    envelope.id,
                    envelope.trace_id,
                    scroll_result.to_json(),
                )
            except Exception as failure:
                return _error(
                    envelope,
                    ControlErrorCode.VALIDATION_FAILED,
                    "widget",
                    False,
                    "scroll target rejected the requested position",
                    {"target": envelope.target, "diagnostic": str(failure)},
                )

        if envelope.method == "input.inject":
            required = GrantId.INPUT_INJECT
            if external_session is not None:
                assert sessions is not None
                authorization = sessions.authorize(
                    external_session,
                    envelope.capability_token,
                    required,
                    envelope.target,
                )
                allowed = authorization is AuthorizationResult.GRANTED or (
                    one_shot is not None
                    and one_shot.matches(required, envelope.target)
                    and authorization
                    in {AuthorizationResult.DENIED, AuthorizationResult.OUT_OF_SCOPE}
                )
                if not allowed:
                    _audit_capability(
                        audit,
                        sessions,
                        envelope,
                        required,
                        authorization,
                    )
                    return _error(
                        envelope,
                        (
                            ControlErrorCode.SESSION_NOT_ACTIVE
                            if authorization is AuthorizationResult.SESSION_NOT_ACTIVE
                            else ControlErrorCode.CAPABILITY_DENIED
                        ),
                        "capability",
                        authorization is AuthorizationResult.TOKEN_EXPIRED,
                        "control session cannot inject input into this target",
                        {
                            "target": envelope.target,
                            "authorization": authorization.value,
                        },
                    )
            try:
                if arguments.input_events is None:
                    raise RuntimeError("input events were not validated")
                input_result = resolver.input_inject(
                    envelope.target,
                    arguments.input_events,
                    envelope.trace_id,
                )
                if input_result is None:
                    return _error(
                        envelope,
                        ControlErrorCode.ADDRESS_UNRESOLVABLE,
                        "protocol",
                        False,
                        "control target is no longer live",
                        {"target": envelope.target},
                    )
                payload = input_result.to_json()
                _audit_append(
                    audit,
                    sessions,
                    envelope,
                    "input.inject",
                    "succeeded",
                    payload=cast(JsonValue, payload),
                )
                return ControlOutcome(envelope.id, envelope.trace_id, payload)
            except Exception as failure:
                return _error(
                    envelope,
                    ControlErrorCode.VALIDATION_FAILED,
                    "widget",
                    False,
                    "input target rejected the normalized event batch",
                    {"target": envelope.target, "diagnostic": str(failure)},
                )

        if envelope.method == "provider.refresh":
            required = GrantId.PROVIDER_EXEC
            if external_session is not None:
                assert sessions is not None
                authorization = sessions.authorize(
                    external_session,
                    envelope.capability_token,
                    required,
                    envelope.target,
                )
                allowed = authorization is AuthorizationResult.GRANTED or (
                    one_shot is not None
                    and one_shot.matches(required, envelope.target)
                    and authorization
                    in {AuthorizationResult.DENIED, AuthorizationResult.OUT_OF_SCOPE}
                )
                if not allowed:
                    _audit_capability(
                        audit,
                        sessions,
                        envelope,
                        required,
                        authorization,
                    )
                    return _error(
                        envelope,
                        (
                            ControlErrorCode.SESSION_NOT_ACTIVE
                            if authorization is AuthorizationResult.SESSION_NOT_ACTIVE
                            else ControlErrorCode.CAPABILITY_DENIED
                        ),
                        "capability",
                        authorization is AuthorizationResult.TOKEN_EXPIRED,
                        "control session cannot refresh this provider",
                        {
                            "target": envelope.target,
                            "authorization": authorization.value,
                        },
                    )
            try:
                provider_result = resolver.provider_refresh(
                    envelope.target, envelope.id
                )
                if provider_result is None:
                    return _error(
                        envelope,
                        ControlErrorCode.ADDRESS_UNRESOLVABLE,
                        "protocol",
                        False,
                        "control target is no longer live",
                        {"target": envelope.target, "class": "provider"},
                    )
                return ControlOutcome(
                    envelope.id,
                    envelope.trace_id,
                    provider_result.to_json(),
                )
            except Exception as failure:
                return _error(
                    envelope,
                    ControlErrorCode.VALIDATION_FAILED,
                    "provider",
                    False,
                    "provider rejected the refresh request",
                    {"target": envelope.target, "diagnostic": str(failure)},
                )

        if envelope.method == "binding.update":
            required = GrantId.PROPERTY_WRITE
            if external_session is not None:
                assert sessions is not None
                authorization = sessions.authorize(
                    external_session,
                    envelope.capability_token,
                    required,
                    envelope.target,
                )
                allowed = authorization is AuthorizationResult.GRANTED or (
                    one_shot is not None
                    and one_shot.matches(required, envelope.target)
                    and authorization
                    in {AuthorizationResult.DENIED, AuthorizationResult.OUT_OF_SCOPE}
                )
                if not allowed:
                    _audit_capability(
                        audit,
                        sessions,
                        envelope,
                        required,
                        authorization,
                    )
                    return _error(
                        envelope,
                        (
                            ControlErrorCode.SESSION_NOT_ACTIVE
                            if authorization is AuthorizationResult.SESSION_NOT_ACTIVE
                            else ControlErrorCode.CAPABILITY_DENIED
                        ),
                        "capability",
                        authorization is AuthorizationResult.TOKEN_EXPIRED,
                        "control session cannot update this binding",
                        {
                            "target": envelope.target,
                            "authorization": authorization.value,
                        },
                    )
            try:
                binding_result = resolver.binding_update(envelope.target)
                if binding_result is None:
                    return _error(
                        envelope,
                        ControlErrorCode.ADDRESS_UNRESOLVABLE,
                        "protocol",
                        False,
                        "control target is no longer live",
                        {"target": envelope.target, "class": "binding"},
                    )
                return ControlOutcome(
                    envelope.id,
                    envelope.trace_id,
                    binding_result.to_json(),
                )
            except Exception as failure:
                return _error(
                    envelope,
                    ControlErrorCode.VALIDATION_FAILED,
                    "binding",
                    False,
                    "binding rejected the re-evaluation request",
                    {"target": envelope.target, "diagnostic": str(failure)},
                )

        if envelope.method == "property.set":
            required = GrantId.PROPERTY_WRITE
            if external_session is not None:
                assert sessions is not None
                authorization = sessions.authorize(
                    external_session,
                    envelope.capability_token,
                    required,
                    envelope.target,
                )
                allowed = authorization is AuthorizationResult.GRANTED or (
                    one_shot is not None
                    and one_shot.matches(required, envelope.target)
                    and authorization
                    in {AuthorizationResult.DENIED, AuthorizationResult.OUT_OF_SCOPE}
                )
                if not allowed:
                    _audit_capability(
                        audit,
                        sessions,
                        envelope,
                        required,
                        authorization,
                    )
                    return _error(
                        envelope,
                        (
                            ControlErrorCode.SESSION_NOT_ACTIVE
                            if authorization is AuthorizationResult.SESSION_NOT_ACTIVE
                            else ControlErrorCode.CAPABILITY_DENIED
                        ),
                        "capability",
                        authorization is AuthorizationResult.TOKEN_EXPIRED,
                        "control session cannot mutate this widget property",
                        {
                            "target": envelope.target,
                            "authorization": authorization.value,
                        },
                    )
            assert arguments.property_name is not None
            try:
                property_result = resolver.property_set(
                    envelope.target,
                    arguments.property_name,
                    arguments.property_value,
                )
                if property_result is None:
                    return _error(
                        envelope,
                        ControlErrorCode.ADDRESS_UNRESOLVABLE,
                        "protocol",
                        False,
                        "control target is no longer live",
                        {"target": envelope.target, "class": "widget"},
                    )
                return ControlOutcome(
                    envelope.id,
                    envelope.trace_id,
                    property_result.to_json(),
                )
            except Exception as failure:
                return _error(
                    envelope,
                    ControlErrorCode.VALIDATION_FAILED,
                    "property",
                    False,
                    "widget property rejected the requested value",
                    {
                        "target": envelope.target,
                        "property": arguments.property_name,
                        "validationDiagnostics": [str(failure)],
                    },
                )

        if envelope.method == "lifecycle.control":
            required = GrantId.LIFECYCLE_CONTROL
            if external_session is not None:
                assert sessions is not None
                target = parse_address(envelope.target)
                if (
                    target.object_class == "session"
                    and target.chain
                    and target.chain[-1][1] == external_session
                ):
                    return _error(
                        envelope,
                        ControlErrorCode.CAPABILITY_DENIED,
                        "capability",
                        False,
                        "external sessions cannot lifecycle-control themselves",
                        {"target": envelope.target},
                    )
                authorization = sessions.authorize(
                    external_session,
                    envelope.capability_token,
                    required,
                    envelope.target,
                )
                allowed = authorization is AuthorizationResult.GRANTED or (
                    one_shot is not None
                    and one_shot.matches(required, envelope.target)
                    and authorization
                    in {AuthorizationResult.DENIED, AuthorizationResult.OUT_OF_SCOPE}
                )
                if not allowed:
                    _audit_capability(
                        audit,
                        sessions,
                        envelope,
                        required,
                        authorization,
                    )
                    return _error(
                        envelope,
                        (
                            ControlErrorCode.SESSION_NOT_ACTIVE
                            if authorization is AuthorizationResult.SESSION_NOT_ACTIVE
                            else ControlErrorCode.CAPABILITY_DENIED
                        ),
                        "capability",
                        authorization is AuthorizationResult.TOKEN_EXPIRED,
                        "control session cannot change this lifecycle",
                        {
                            "target": envelope.target,
                            "authorization": authorization.value,
                        },
                    )
            try:
                if arguments.lifecycle_action is None:
                    raise RuntimeError("lifecycle action was not validated")
                lifecycle_result = resolver.lifecycle_control(
                    envelope.target,
                    arguments.lifecycle_action,
                    arguments.lifecycle_reason,
                    envelope.trace_id,
                )
                if lifecycle_result is None:
                    return _error(
                        envelope,
                        ControlErrorCode.ADDRESS_UNRESOLVABLE,
                        "protocol",
                        False,
                        "lifecycle target is no longer live",
                        {"target": envelope.target},
                    )
                payload = lifecycle_result.to_json()
                _audit_append(
                    audit,
                    sessions,
                    envelope,
                    "lifecycle.control",
                    "succeeded",
                    payload=cast(JsonValue, payload),
                )
                return ControlOutcome(envelope.id, envelope.trace_id, payload)
            except Exception as failure:
                return _error(
                    envelope,
                    ControlErrorCode.VALIDATION_FAILED,
                    "application",
                    False,
                    "lifecycle target rejected the requested transition",
                    {"target": envelope.target, "diagnostic": str(failure)},
                )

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
                recipient_record = (
                    sessions.find(recipient) if sessions is not None else None
                )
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
                if scope in {ApprovalScope.SESSION, ApprovalScope.SCOPED}:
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
                        "*"
                        if scope is ApprovalScope.SESSION
                        else (
                            record.request.capability_resource
                            or record.request.target
                        ),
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
        selected = canonical[arguments.offset : arguments.offset + arguments.page_size]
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
        "parked",
        "next_approval",
        "resolver",
        "sessions",
        "approvals",
        "audit",
        "policy",
        "watches",
        "watches_by_cancellation",
        "next_subscription",
        "watch_timer_id",
        "watch_events",
        "watch_events_coalesced",
        "watch_expired",
        "watch_cancelled",
        "consent_required",
        "consent_resumed",
        "consent_denied",
        "consent_continuation_rejected",
        "command_operations",
        "commands_by_cancellation",
        "command_cancelled",
        "command_timed_out",
        "command_idempotency",
        "completed_command_idempotency",
        "export_operations",
        "exports_by_cancellation",
        "export_cancelled",
        "export_timed_out",
        "snapshot_operations",
        "snapshots_by_cancellation",
        "snapshot_cancelled",
        "snapshot_timed_out",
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
        policy: CapabilityPolicyEngine,
    ) -> None:
        self.queue = queue
        self.resolver: ControlObjectResolver | None = resolver
        self.sessions: SessionRegistry | None = sessions
        self.approvals: ApprovalRegistry | None = approvals
        self.audit: AuditLog | None = audit
        self.policy = policy
        self.scheduler = scheduler
        self.lock = Lock()
        self.closed = False
        self.next_request = 0
        self.pending: dict[int, tuple[ControlEnvelope, ControlCompletion]] = {}
        self.parked: dict[str, _ParkedEnvelope] = {}
        self.next_approval = 0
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
        self.consent_required = 0
        self.consent_resumed = 0
        self.consent_denied = 0
        self.consent_continuation_rejected = 0
        self.command_operations: dict[str, _CommandOperation] = {}
        self.commands_by_cancellation: dict[str, str] = {}
        self.command_cancelled = 0
        self.command_timed_out = 0
        self.command_idempotency: dict[str, _CommandIdempotencyEntry] = {}
        self.completed_command_idempotency: list[str] = []
        self.export_operations: dict[str, _ExportOperation] = {}
        self.exports_by_cancellation: dict[str, str] = {}
        self.export_cancelled = 0
        self.export_timed_out = 0
        self.snapshot_operations: dict[str, _SnapshotOperation] = {}
        self.snapshots_by_cancellation: dict[str, str] = {}
        self.snapshot_cancelled = 0
        self.snapshot_timed_out = 0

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
    required = GrantId.TREE_READ if target_class == "semantree" else GrantId.STATE_READ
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
    *,
    approval_ref: str | None = None,
) -> None:
    _audit_result(
        state.audit,
        state.sessions,
        envelope,
        outcome,
        approval_ref=approval_ref,
    )
    state.deliver(completion, outcome)


def _notify_outcome(
    state: _DispatcherState,
    completion: ControlCompletion,
    outcome: ControlOutcome,
) -> None:
    try:
        completion(outcome)
    except Exception:
        with state.lock:
            state.completion_failures += 1


def _approval_terminal(state: _DispatcherState, record: ApprovalRecord) -> None:
    identifier = record.request.identifier
    with state.lock:
        if identifier not in state.parked:
            return
    owner = weakref.ref(state)

    def continue_parked() -> None:
        selected = owner()
        if selected is None:
            return
        with selected.lock:
            parked = selected.parked.pop(identifier, None)
        if parked is None:
            return
        envelope = parked.envelope
        allowed = (
            record.verdict is ApprovalVerdict.ALLOW
            and record.scope is not None
            and record.state in {ApprovalState.DECIDED, ApprovalState.TIMED_OUT}
        )
        if not allowed:
            with selected.lock:
                selected.consent_denied += 1
            _deliver_outcome(
                selected,
                envelope,
                parked.completion,
                _error(
                    envelope,
                    ControlErrorCode.CONSENT_DENIED,
                    "capability",
                    False,
                    "operator consent was not granted",
                    {
                        "approval": record.address,
                        "state": record.state.value,
                        "target": envelope.target,
                    },
                ),
                approval_ref=record.address,
            )
            return

        one_shot: _CapabilityOverride | None = None
        if record.scope is ApprovalScope.ONCE:
            one_shot = _CapabilityOverride(parked.grant, parked.resource)
        elif record.scope is ApprovalScope.REMEMBERED:
            with selected.lock:
                approvals = selected.approvals
            remembered = (
                None if approvals is None else approvals.remembered_policy
            )
            if remembered is None or record.remembered_policy_id is None:
                with selected.lock:
                    selected.consent_denied += 1
                _deliver_outcome(
                    selected,
                    envelope,
                    parked.completion,
                    _error(
                        envelope,
                        ControlErrorCode.CONSENT_DENIED,
                        "capability",
                        True,
                        "remembered capability could not be revalidated",
                        {"approval": record.address, "target": envelope.target},
                    ),
                    approval_ref=record.address,
                )
                return
            one_shot = _CapabilityOverride(
                parked.grant,
                parked.resource,
                remembered,
                record.remembered_policy_id,
                record.request.operation,
                MappingProxyType(deepcopy(record.request.arguments)),
            )
        else:
            with selected.lock:
                sessions = selected.sessions
            try:
                if sessions is None or not record.request.session_id:
                    raise RuntimeError("approval requester session is unavailable")
                sessions.grant(
                    record.request.session_id,
                    CapabilityGrant(
                        parked.grant,
                        "*"
                        if record.scope is ApprovalScope.SESSION
                        else parked.resource,
                    ),
                )
            except (RuntimeError, ValueError, TypeError):
                with selected.lock:
                    selected.consent_denied += 1
                _deliver_outcome(
                    selected,
                    envelope,
                    parked.completion,
                    _error(
                        envelope,
                        ControlErrorCode.CONSENT_DENIED,
                        "capability",
                        True,
                        "approved capability could not be issued to the requester",
                        {
                            "approval": record.address,
                            "sessionId": record.request.session_id,
                            "target": envelope.target,
                        },
                    ),
                    approval_ref=record.address,
                )
                return

        with selected.lock:
            closed = selected.closed
            resolver = selected.resolver
            sessions = selected.sessions
            approvals = selected.approvals
            audit = selected.audit
            if not closed and resolver is not None:
                selected.consent_resumed += 1
        if closed or resolver is None:
            _deliver_outcome(
                selected,
                envelope,
                parked.completion,
                _error(
                    envelope,
                    ControlErrorCode.OPERATION_CANCELLED,
                    "protocol",
                    False,
                    "control dispatcher closed before consent continuation",
                    {"approval": record.address, "target": envelope.target},
                ),
                approval_ref=record.address,
            )
            return
        resumed_ms = selected.scheduler.now_ms
        if envelope.method == "watch":
            _execute_watch(
                selected,
                envelope,
                resumed_ms,
                parked.completion,
                one_shot,
            )
            return
        if envelope.method == "command.invoke":
            _execute_command(
                selected,
                envelope,
                resumed_ms,
                parked.arguments,
                parked.completion,
                one_shot,
            )
            return
        if envelope.method == "model.export":
            _execute_export(
                selected,
                envelope,
                resumed_ms,
                parked.arguments,
                parked.completion,
                one_shot,
            )
            return
        if envelope.method in {"snapshot.capture", "snapshot.restore"}:
            _execute_snapshot(
                selected,
                envelope,
                resumed_ms,
                parked.arguments,
                parked.completion,
                one_shot,
            )
            return
        outcome = _execute(
            resolver,
            sessions,
            approvals,
            audit,
            selected.scheduler,
            envelope,
            resumed_ms,
            parked.arguments,
            one_shot,
        )
        _deliver_outcome(
            selected,
            envelope,
            parked.completion,
            outcome,
            approval_ref=record.address,
        )

    posted = state.queue.post(Message(Lane.INTERNAL, continue_parked))
    if posted is PostResult.REJECTED:
        with state.lock:
            state.consent_continuation_rejected += 1
            parked = state.parked.pop(identifier, None)
        if parked is None:
            return
        _deliver_outcome(
            state,
            parked.envelope,
            parked.completion,
            _error(
                parked.envelope,
                ControlErrorCode.OPERATION_CANCELLED,
                "protocol",
                True,
                "control queue rejected the consent continuation",
                {
                    "approval": record.address,
                    "target": parked.envelope.target,
                },
            ),
            approval_ref=record.address,
        )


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
            record = None if sessions is None else sessions.find(session_id)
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
        should_retry = selected.pending is not None and not selected.delivery_posted
    if kind is not None:
        _queue_watch_event(state, identifier, kind)
    elif should_retry:
        _post_watch_delivery(state, identifier)


def _execute_watch(
    state: _DispatcherState,
    envelope: ControlEnvelope,
    submitted_ms: int,
    completion: ControlCompletion,
    one_shot: _CapabilityOverride | None = None,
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
    allowed = authorization is AuthorizationResult.GRANTED or (
        one_shot is not None
        and one_shot.matches(required, envelope.target)
        and authorization
        in {AuthorizationResult.DENIED, AuthorizationResult.OUT_OF_SCOPE}
    )
    if not allowed:
        _audit_capability(
            state.audit,
            state.sessions,
            envelope,
            required,
            authorization,
        )
    if not allowed:
        _deliver_outcome(
            state,
            envelope,
            completion,
            _watch_denied(envelope, authorization),
        )
        return
    assert envelope.cancellation_token is not None
    with state.lock:
        existing_id = state.watches_by_cancellation.get(envelope.cancellation_token)
        existing = None if existing_id is None else state.watches.get(existing_id)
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
            selected.expires_ms = state.scheduler.now_ms + envelope.effective_timeout_ms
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
        count = sum(item.session_key == session_key for item in state.watches.values())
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


def _deliver_command_outcome(
    state: _DispatcherState,
    operation: _CommandOperation,
    outcome: ControlOutcome,
) -> None:
    cache_key = operation.idempotency_cache_key
    if cache_key is None:
        _deliver_outcome(state, operation.envelope, operation.completion, outcome)
        return
    with state.lock:
        entry = state.command_idempotency.get(cache_key)
        if entry is None or entry.terminal is not None:
            return
        entry.terminal = outcome
        waiters = tuple(entry.waiters)
        entry.waiters.clear()
        state.completed_command_idempotency.append(cache_key)
        while (
            len(state.completed_command_idempotency) > _MAX_COMMAND_IDEMPOTENCY_ENTRIES
        ):
            expired = state.completed_command_idempotency.pop(0)
            state.command_idempotency.pop(expired, None)
    for waiter in waiters:
        selected = (
            ControlOutcome(
                waiter.envelope.id,
                waiter.envelope.trace_id,
                outcome.result,
            )
            if outcome.ok
            else ControlOutcome(
                waiter.envelope.id,
                waiter.envelope.trace_id,
                error=outcome.error,
            )
        )
        _deliver_outcome(state, waiter.envelope, waiter.completion, selected)


def _command_terminal(
    state: _DispatcherState,
    correlation_id: str,
    terminal: CommandInvocationResult,
) -> None:
    with state.lock:
        operation = state.command_operations.pop(correlation_id, None)
        if operation is None:
            return
        if operation.cancellation_token is not None:
            state.commands_by_cancellation.pop(operation.cancellation_token, None)
    if operation.timer_id:
        state.scheduler.cancel(operation.timer_id)
    if terminal.correlation_id != correlation_id:
        outcome = _error(
            operation.envelope,
            ControlErrorCode.VALIDATION_FAILED,
            "application",
            False,
            "command completion correlation did not match its invocation",
            {"target": operation.envelope.target},
        )
    else:
        outcome = ControlOutcome(
            operation.envelope.id,
            operation.envelope.trace_id,
            terminal.to_json(),
        )
    _deliver_command_outcome(state, operation, outcome)


def _command_timeout(state: _DispatcherState, correlation_id: str) -> None:
    with state.lock:
        operation = state.command_operations.pop(correlation_id, None)
        if operation is None:
            return
        if operation.cancellation_token is not None:
            state.commands_by_cancellation.pop(operation.cancellation_token, None)
        resolver = state.resolver
        state.command_timed_out += 1
    if resolver is not None:
        resolver.command_cancel(correlation_id, "control operation timed out")
    _deliver_command_outcome(
        state,
        operation,
        _error(
            operation.envelope,
            ControlErrorCode.OPERATION_TIMEOUT,
            "protocol",
            True,
            "command invocation exceeded its timeout",
            {
                "target": operation.envelope.target,
                "correlationId": correlation_id,
            },
        ),
    )


def _execute_command(
    state: _DispatcherState,
    envelope: ControlEnvelope,
    submitted_ms: int,
    arguments: _DispatchArguments,
    completion: ControlCompletion,
    one_shot: _CapabilityOverride | None = None,
) -> None:
    admission = arguments.command_admission
    command_arguments = arguments.command_arguments
    if admission is None or command_arguments is None:
        _deliver_outcome(
            state,
            envelope,
            completion,
            _error(
                envelope,
                ControlErrorCode.VALIDATION_FAILED,
                "protocol",
                False,
                "command invocation was not admitted",
            ),
        )
        return
    elapsed = max(0, state.scheduler.now_ms - submitted_ms)
    if elapsed >= envelope.effective_timeout_ms:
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
    required = _CAPABILITY_GRANTS.get(admission.capability)
    if required is None:
        _deliver_outcome(
            state,
            envelope,
            completion,
            _error(
                envelope,
                ControlErrorCode.VALIDATION_FAILED,
                "capability",
                False,
                "command admission selected an unknown capability",
            ),
        )
        return
    if envelope.session_id not in {None, "internal"}:
        assert envelope.session_id is not None
        authorization = (
            AuthorizationResult.SESSION_NOT_ACTIVE
            if state.sessions is None
            else state.sessions.authorize(
                envelope.session_id,
                envelope.capability_token,
                required,
                admission.resource,
            )
        )
        allowed = authorization is AuthorizationResult.GRANTED or (
            one_shot is not None
            and one_shot.matches(required, admission.resource)
            and authorization
            in {AuthorizationResult.DENIED, AuthorizationResult.OUT_OF_SCOPE}
        )
        if not allowed:
            _audit_capability(
                state.audit,
                state.sessions,
                envelope,
                required,
                authorization,
                redacted_payload=cast(
                    JsonValue,
                    replace(envelope, arguments=admission.redacted_arguments).to_json(),
                ),
            )
            _deliver_outcome(
                state,
                envelope,
                completion,
                _error(
                    envelope,
                    (
                        ControlErrorCode.SESSION_NOT_ACTIVE
                        if authorization is AuthorizationResult.SESSION_NOT_ACTIVE
                        else ControlErrorCode.CAPABILITY_DENIED
                    ),
                    "capability",
                    authorization is AuthorizationResult.TOKEN_EXPIRED,
                    "control session cannot invoke this command",
                    {
                        "target": envelope.target,
                        "resource": admission.resource,
                        "authorization": authorization.value,
                    },
                ),
            )
            return
    idempotency_cache_key: str | None = None
    if envelope.idempotency_key is not None:
        idempotency_cache_key = (
            f"{envelope.session_id or 'internal'}\x1f{envelope.idempotency_key}"
        )
        fingerprint = "\n".join(
            (
                envelope.method,
                envelope.target,
                json.dumps(
                    dict(command_arguments),
                    allow_nan=False,
                    ensure_ascii=False,
                    separators=(",", ":"),
                    sort_keys=True,
                ),
            )
        )
        with state.lock:
            entry = state.command_idempotency.get(idempotency_cache_key)
            if entry is None:
                state.command_idempotency[idempotency_cache_key] = (
                    _CommandIdempotencyEntry(
                        fingerprint,
                        [_CommandWaiter(envelope, completion)],
                    )
                )
                cached = None
                conflict = False
                joined = False
            elif entry.fingerprint != fingerprint:
                cached = None
                conflict = True
                joined = False
            elif entry.terminal is not None:
                cached = entry.terminal
                conflict = False
                joined = False
            else:
                entry.waiters.append(_CommandWaiter(envelope, completion))
                cached = None
                conflict = False
                joined = True
        if conflict:
            _deliver_outcome(
                state,
                envelope,
                completion,
                _error(
                    envelope,
                    ControlErrorCode.VALIDATION_FAILED,
                    "protocol",
                    False,
                    "idempotencyKey was reused for a different command request",
                ),
            )
            return
        if cached is not None:
            selected = (
                ControlOutcome(envelope.id, envelope.trace_id, cached.result)
                if cached.ok
                else ControlOutcome(envelope.id, envelope.trace_id, error=cached.error)
            )
            _deliver_outcome(state, envelope, completion, selected)
            return
        if joined:
            return

    def finish_immediate(outcome: ControlOutcome) -> None:
        _deliver_command_outcome(
            state,
            _CommandOperation(
                envelope,
                completion,
                envelope.trace_id,
                envelope.cancellation_token,
                idempotency_cache_key=idempotency_cache_key,
            ),
            outcome,
        )

    with state.lock:
        active_identity_conflict = envelope.trace_id in state.command_operations or (
            envelope.cancellation_token is not None
            and (
                envelope.cancellation_token in state.commands_by_cancellation
                or envelope.cancellation_token in state.exports_by_cancellation
                or envelope.cancellation_token in state.snapshots_by_cancellation
                or envelope.cancellation_token in state.watches_by_cancellation
            )
        )
        resolver = state.resolver
    if active_identity_conflict:
        finish_immediate(
            _error(
                envelope,
                ControlErrorCode.VALIDATION_FAILED,
                "protocol",
                False,
                "command trace or cancellation token is already active",
            )
        )
        return
    if resolver is None:
        return
    owner = weakref.ref(state)

    def completed(terminal: CommandInvocationResult) -> None:
        selected = owner()
        if selected is None:
            return
        _command_terminal(selected, terminal.correlation_id, terminal)

    try:
        start = resolver.command_invoke(
            envelope.target,
            dict(command_arguments),
            envelope.trace_id,
            admission,
            completed,
        )
    except (ControlObjectResolverError, ValueError, TypeError):
        start = None
    if start is None:
        finish_immediate(
            _error(
                envelope,
                ControlErrorCode.VALIDATION_FAILED,
                "application",
                False,
                "command target rejected the invocation",
                {"target": envelope.target},
            )
        )
        return
    if start.terminal is not None:
        finish_immediate(
            ControlOutcome(envelope.id, envelope.trace_id, start.terminal.to_json())
        )
        return
    operation = _CommandOperation(
        envelope,
        completion,
        start.correlation_id,
        envelope.cancellation_token,
        idempotency_cache_key=idempotency_cache_key,
    )
    with state.lock:
        state.command_operations[start.correlation_id] = operation
        if envelope.cancellation_token is not None:
            state.commands_by_cancellation[envelope.cancellation_token] = (
                start.correlation_id
            )
    remaining = envelope.effective_timeout_ms - elapsed
    timer_id = state.scheduler.call_later(
        remaining,
        lambda: _command_timeout(state, start.correlation_id),
    )
    with state.lock:
        retained = state.command_operations.get(start.correlation_id)
        if retained is None:
            state.scheduler.cancel(timer_id)
        else:
            retained.timer_id = timer_id


def _export_audit(
    state: _DispatcherState,
    operation: _ExportOperation,
    outcome: ControlOutcome,
) -> None:
    result = dict(outcome.result) if outcome.result is not None else None
    payload: dict[str, JsonValue] = {
        "destination": str(operation.request.destination),
        "format": operation.request.format.value,
        "scope": operation.request.scope.value,
        "rowCount": (cast(int, result.get("rowCount", 0)) if result is not None else 0),
    }
    if result is not None:
        payload["result"] = cast(JsonValue, result)
    elif outcome.error is not None:
        payload["error"] = outcome.error.code.value
    _audit_append(
        state.audit,
        state.sessions,
        operation.envelope,
        "data.export",
        "succeeded" if outcome.ok else "failed",
        payload=payload,
    )


def _deliver_export_outcome(
    state: _DispatcherState,
    operation: _ExportOperation,
    outcome: ControlOutcome,
) -> None:
    _export_audit(state, operation, outcome)
    _deliver_outcome(state, operation.envelope, operation.completion, outcome)


def _export_terminal(
    state: _DispatcherState,
    correlation_id: str,
    terminal: ExportOperationResult,
) -> None:
    with state.lock:
        operation = state.export_operations.pop(correlation_id, None)
        if operation is None:
            return
        if operation.cancellation_token is not None:
            state.exports_by_cancellation.pop(operation.cancellation_token, None)
    if operation.timer_id:
        state.scheduler.cancel(operation.timer_id)
    if terminal.correlation_id != correlation_id:
        outcome = _error(
            operation.envelope,
            ControlErrorCode.VALIDATION_FAILED,
            "application",
            False,
            "export completion correlation did not match its operation",
            {"target": operation.envelope.target},
        )
    elif terminal.status == "completed":
        assert terminal.result is not None
        outcome = ControlOutcome(
            operation.envelope.id,
            operation.envelope.trace_id,
            terminal.result.to_json(),
        )
    else:
        outcome = _error(
            operation.envelope,
            (
                ControlErrorCode.OPERATION_CANCELLED
                if terminal.status == "cancelled"
                else ControlErrorCode.VALIDATION_FAILED
            ),
            "application",
            terminal.status == "failed",
            terminal.diagnostic or "export failed",
            {"target": operation.envelope.target},
        )
    _deliver_export_outcome(state, operation, outcome)


def _export_timeout(state: _DispatcherState, correlation_id: str) -> None:
    with state.lock:
        operation = state.export_operations.pop(correlation_id, None)
        if operation is None:
            return
        if operation.cancellation_token is not None:
            state.exports_by_cancellation.pop(operation.cancellation_token, None)
        resolver = state.resolver
        state.export_timed_out += 1
    if resolver is not None:
        resolver.model_export_cancel(correlation_id, "control operation timed out")
    _deliver_export_outcome(
        state,
        operation,
        _error(
            operation.envelope,
            ControlErrorCode.OPERATION_TIMEOUT,
            "protocol",
            True,
            "model export exceeded its timeout",
            {
                "target": operation.envelope.target,
                "correlationId": correlation_id,
            },
        ),
    )


def _execute_export(
    state: _DispatcherState,
    envelope: ControlEnvelope,
    submitted_ms: int,
    arguments: _DispatchArguments,
    completion: ControlCompletion,
    one_shot: _CapabilityOverride | None = None,
) -> None:
    request = arguments.export_request
    if request is None:
        _deliver_outcome(
            state,
            envelope,
            completion,
            _error(
                envelope,
                ControlErrorCode.VALIDATION_FAILED,
                "protocol",
                False,
                "model export was not admitted",
            ),
        )
        return
    elapsed = max(0, state.scheduler.now_ms - submitted_ms)
    if elapsed >= envelope.effective_timeout_ms:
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
    required = GrantId.DATA_EXPORT
    if envelope.session_id not in {None, "internal"}:
        assert envelope.session_id is not None
        authorization = (
            AuthorizationResult.SESSION_NOT_ACTIVE
            if state.sessions is None
            else state.sessions.authorize(
                envelope.session_id,
                envelope.capability_token,
                required,
                envelope.target,
            )
        )
        allowed = authorization is AuthorizationResult.GRANTED or (
            one_shot is not None
            and one_shot.matches(required, envelope.target)
            and authorization
            in {AuthorizationResult.DENIED, AuthorizationResult.OUT_OF_SCOPE}
        )
        if not allowed:
            _audit_capability(
                state.audit,
                state.sessions,
                envelope,
                required,
                authorization,
            )
            _deliver_outcome(
                state,
                envelope,
                completion,
                _error(
                    envelope,
                    (
                        ControlErrorCode.SESSION_NOT_ACTIVE
                        if authorization is AuthorizationResult.SESSION_NOT_ACTIVE
                        else ControlErrorCode.CAPABILITY_DENIED
                    ),
                    "capability",
                    authorization is AuthorizationResult.TOKEN_EXPIRED,
                    "control session cannot export this target",
                    {
                        "target": envelope.target,
                        "authorization": authorization.value,
                    },
                ),
            )
            return
    with state.lock:
        conflict = envelope.trace_id in state.export_operations or (
            envelope.cancellation_token is not None
            and (
                envelope.cancellation_token in state.exports_by_cancellation
                or envelope.cancellation_token in state.commands_by_cancellation
                or envelope.cancellation_token in state.snapshots_by_cancellation
                or envelope.cancellation_token in state.watches_by_cancellation
            )
        )
        resolver = state.resolver
    operation = _ExportOperation(
        envelope,
        completion,
        envelope.trace_id,
        envelope.cancellation_token,
        request,
    )
    if conflict:
        _deliver_export_outcome(
            state,
            operation,
            _error(
                envelope,
                ControlErrorCode.VALIDATION_FAILED,
                "protocol",
                False,
                "export trace or cancellation token is already active",
            ),
        )
        return
    if resolver is None:
        return
    with state.lock:
        state.export_operations[envelope.trace_id] = operation
        if envelope.cancellation_token is not None:
            state.exports_by_cancellation[envelope.cancellation_token] = (
                envelope.trace_id
            )
    owner = weakref.ref(state)

    def completed(terminal: ExportOperationResult) -> None:
        selected = owner()
        if selected is not None:
            _export_terminal(selected, terminal.correlation_id, terminal)

    try:
        start = resolver.model_export(
            envelope.target,
            request,
            envelope.trace_id,
            completed,
        )
    except (ControlObjectResolverError, OSError, TypeError, ValueError):
        start = None
    if start is None:
        with state.lock:
            retained = state.export_operations.pop(envelope.trace_id, None)
            if envelope.cancellation_token is not None:
                state.exports_by_cancellation.pop(envelope.cancellation_token, None)
        if retained is None:
            return
        _deliver_export_outcome(
            state,
            operation,
            _error(
                envelope,
                ControlErrorCode.ADDRESS_UNRESOLVABLE,
                "application",
                False,
                "export target rejected the request",
                {"target": envelope.target},
            ),
        )
        return
    if start.correlation_id != envelope.trace_id:
        with state.lock:
            retained = state.export_operations.pop(envelope.trace_id, None)
            if envelope.cancellation_token is not None:
                state.exports_by_cancellation.pop(envelope.cancellation_token, None)
        if retained is not None:
            _deliver_export_outcome(
                state,
                operation,
                _error(
                    envelope,
                    ControlErrorCode.VALIDATION_FAILED,
                    "application",
                    False,
                    "export start correlation did not match its operation",
                    {"target": envelope.target},
                ),
            )
        return
    if start.terminal is not None:
        with state.lock:
            retained = state.export_operations.pop(envelope.trace_id, None)
            if envelope.cancellation_token is not None:
                state.exports_by_cancellation.pop(envelope.cancellation_token, None)
        if retained is None:
            return
        if start.terminal.status == "completed":
            assert start.terminal.result is not None
            outcome = ControlOutcome(
                envelope.id,
                envelope.trace_id,
                start.terminal.result.to_json(),
            )
        else:
            outcome = _error(
                envelope,
                (
                    ControlErrorCode.OPERATION_CANCELLED
                    if start.terminal.status == "cancelled"
                    else ControlErrorCode.VALIDATION_FAILED
                ),
                "application",
                start.terminal.status == "failed",
                start.terminal.diagnostic or "export failed",
                {"target": envelope.target},
            )
        _deliver_export_outcome(state, operation, outcome)
        return
    remaining = envelope.effective_timeout_ms - elapsed
    timer_id = state.scheduler.call_later(
        remaining,
        lambda: _export_timeout(state, start.correlation_id),
    )
    with state.lock:
        retained = state.export_operations.get(start.correlation_id)
        if retained is None:
            state.scheduler.cancel(timer_id)
        else:
            retained.timer_id = timer_id


def _snapshot_audit(
    state: _DispatcherState,
    operation: _SnapshotOperation,
    outcome: ControlOutcome,
) -> None:
    payload: dict[str, JsonValue] = {
        "target": operation.envelope.target,
        "snapshot": operation.snapshot_address,
    }
    if outcome.result is not None:
        payload["result"] = cast(JsonValue, dict(outcome.result))
    elif outcome.error is not None:
        payload["error"] = outcome.error.code.value
    _audit_append(
        state.audit,
        state.sessions,
        operation.envelope,
        operation.envelope.method,
        "succeeded" if outcome.ok else "failed",
        payload=payload,
    )


def _deliver_snapshot_outcome(
    state: _DispatcherState,
    operation: _SnapshotOperation,
    outcome: ControlOutcome,
) -> None:
    _snapshot_audit(state, operation, outcome)
    _deliver_outcome(state, operation.envelope, operation.completion, outcome)


def _snapshot_terminal(
    state: _DispatcherState,
    correlation_id: str,
    terminal: SnapshotOperationResult,
) -> None:
    with state.lock:
        operation = state.snapshot_operations.pop(correlation_id, None)
        if operation is None:
            return
        if operation.cancellation_token is not None:
            state.snapshots_by_cancellation.pop(operation.cancellation_token, None)
    if operation.timer_id:
        state.scheduler.cancel(operation.timer_id)
    if terminal.correlation_id != correlation_id:
        outcome = _error(
            operation.envelope,
            ControlErrorCode.VALIDATION_FAILED,
            "application",
            False,
            "snapshot completion correlation did not match its operation",
            {"target": operation.envelope.target},
        )
    elif terminal.status == "completed":
        assert terminal.result is not None
        outcome = ControlOutcome(
            operation.envelope.id,
            operation.envelope.trace_id,
            terminal.result,
        )
    else:
        outcome = _error(
            operation.envelope,
            (
                ControlErrorCode.OPERATION_CANCELLED
                if terminal.status == "cancelled"
                else ControlErrorCode.VALIDATION_FAILED
            ),
            "application",
            terminal.status == "failed",
            terminal.diagnostic or "snapshot operation failed",
            {"target": operation.envelope.target},
        )
    _deliver_snapshot_outcome(state, operation, outcome)


def _snapshot_timeout(state: _DispatcherState, correlation_id: str) -> None:
    with state.lock:
        operation = state.snapshot_operations.pop(correlation_id, None)
        if operation is None:
            return
        if operation.cancellation_token is not None:
            state.snapshots_by_cancellation.pop(operation.cancellation_token, None)
        resolver = state.resolver
        state.snapshot_timed_out += 1
    if resolver is not None:
        resolver.snapshot_cancel(correlation_id, "control operation timed out")
    _deliver_snapshot_outcome(
        state,
        operation,
        _error(
            operation.envelope,
            ControlErrorCode.OPERATION_TIMEOUT,
            "protocol",
            True,
            "snapshot operation exceeded its timeout",
            {
                "target": operation.envelope.target,
                "correlationId": correlation_id,
            },
        ),
    )


def _execute_snapshot(
    state: _DispatcherState,
    envelope: ControlEnvelope,
    submitted_ms: int,
    arguments: _DispatchArguments,
    completion: ControlCompletion,
    one_shot: _CapabilityOverride | None = None,
) -> None:
    restoring = envelope.method == "snapshot.restore"
    if restoring and arguments.snapshot_address is None:
        _deliver_outcome(
            state,
            envelope,
            completion,
            _error(
                envelope,
                ControlErrorCode.VALIDATION_FAILED,
                "protocol",
                False,
                "snapshot restore was not admitted",
            ),
        )
        return
    elapsed = max(0, state.scheduler.now_ms - submitted_ms)
    if elapsed >= envelope.effective_timeout_ms:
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
    required = GrantId.LIFECYCLE_CONTROL if restoring else GrantId.DATA_EXPORT
    if envelope.session_id not in {None, "internal"}:
        assert envelope.session_id is not None
        authorization = (
            AuthorizationResult.SESSION_NOT_ACTIVE
            if state.sessions is None
            else state.sessions.authorize(
                envelope.session_id,
                envelope.capability_token,
                required,
                envelope.target,
            )
        )
        allowed = authorization is AuthorizationResult.GRANTED or (
            one_shot is not None
            and one_shot.matches(required, envelope.target)
            and authorization
            in {AuthorizationResult.DENIED, AuthorizationResult.OUT_OF_SCOPE}
        )
        if not allowed:
            _audit_capability(
                state.audit, state.sessions, envelope, required, authorization
            )
            _deliver_outcome(
                state,
                envelope,
                completion,
                _error(
                    envelope,
                    (
                        ControlErrorCode.SESSION_NOT_ACTIVE
                        if authorization is AuthorizationResult.SESSION_NOT_ACTIVE
                        else ControlErrorCode.CAPABILITY_DENIED
                    ),
                    "capability",
                    authorization is AuthorizationResult.TOKEN_EXPIRED,
                    (
                        "control session cannot restore this target"
                        if restoring
                        else "control session cannot capture this target"
                    ),
                    {
                        "target": envelope.target,
                        "authorization": authorization.value,
                    },
                ),
            )
            return
    operation = _SnapshotOperation(
        envelope,
        completion,
        envelope.trace_id,
        envelope.cancellation_token,
        arguments.snapshot_address,
    )
    with state.lock:
        conflict = envelope.trace_id in state.snapshot_operations or (
            envelope.cancellation_token is not None
            and (
                envelope.cancellation_token in state.snapshots_by_cancellation
                or envelope.cancellation_token in state.exports_by_cancellation
                or envelope.cancellation_token in state.commands_by_cancellation
                or envelope.cancellation_token in state.watches_by_cancellation
            )
        )
        resolver = state.resolver
    if conflict:
        _deliver_snapshot_outcome(
            state,
            operation,
            _error(
                envelope,
                ControlErrorCode.VALIDATION_FAILED,
                "protocol",
                False,
                "snapshot trace or cancellation token is already active",
            ),
        )
        return
    if resolver is None:
        return
    with state.lock:
        state.snapshot_operations[envelope.trace_id] = operation
        if envelope.cancellation_token is not None:
            state.snapshots_by_cancellation[envelope.cancellation_token] = (
                envelope.trace_id
            )
    owner = weakref.ref(state)

    def completed(terminal: SnapshotOperationResult) -> None:
        selected = owner()
        if selected is not None:
            _snapshot_terminal(selected, terminal.correlation_id, terminal)

    try:
        start = (
            resolver.snapshot_restore(
                envelope.target,
                arguments.snapshot_address or "",
                envelope.trace_id,
                completed,
            )
            if restoring
            else resolver.snapshot_capture(
                envelope.target, envelope.trace_id, completed
            )
        )
    except (ControlObjectResolverError, OSError, TypeError, ValueError):
        start = None

    def release() -> _SnapshotOperation | None:
        with state.lock:
            retained = state.snapshot_operations.pop(envelope.trace_id, None)
            if envelope.cancellation_token is not None:
                state.snapshots_by_cancellation.pop(envelope.cancellation_token, None)
            return retained

    if start is None:
        if release() is not None:
            _deliver_snapshot_outcome(
                state,
                operation,
                _error(
                    envelope,
                    ControlErrorCode.ADDRESS_UNRESOLVABLE,
                    "application",
                    False,
                    "snapshot target rejected the request",
                    {"target": envelope.target},
                ),
            )
        return
    if start.correlation_id != envelope.trace_id:
        if release() is not None:
            _deliver_snapshot_outcome(
                state,
                operation,
                _error(
                    envelope,
                    ControlErrorCode.VALIDATION_FAILED,
                    "application",
                    False,
                    "snapshot start correlation did not match its operation",
                    {"target": envelope.target},
                ),
            )
        return
    if start.terminal is not None:
        if release() is None:
            return
        terminal = start.terminal
        outcome = (
            ControlOutcome(envelope.id, envelope.trace_id, terminal.result)
            if terminal.status == "completed" and terminal.result is not None
            else _error(
                envelope,
                (
                    ControlErrorCode.OPERATION_CANCELLED
                    if terminal.status == "cancelled"
                    else ControlErrorCode.VALIDATION_FAILED
                ),
                "application",
                terminal.status == "failed",
                terminal.diagnostic or "snapshot operation failed",
                {"target": envelope.target},
            )
        )
        _deliver_snapshot_outcome(state, operation, outcome)
        return
    remaining = envelope.effective_timeout_ms - elapsed
    timer_id = state.scheduler.call_later(
        remaining,
        lambda: _snapshot_timeout(state, start.correlation_id),
    )
    with state.lock:
        retained = state.snapshot_operations.get(start.correlation_id)
        if retained is None:
            state.scheduler.cancel(timer_id)
        else:
            retained.timer_id = timer_id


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
        policy: CapabilityPolicyEngine | None = None,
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
        if policy is not None and not isinstance(policy, CapabilityPolicyEngine):
            raise TypeError("control policy must be a CapabilityPolicyEngine")
        self._state = _DispatcherState(
            queue,
            resolver,
            scheduler,
            sessions,
            approvals,
            audit,
            policy
            or CapabilityPolicyEngine(
                remembered=(
                    None if approvals is None else approvals.remembered_policy
                )
            ),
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
            resolver = state.resolver
            sessions = state.sessions
            approvals = state.approvals
            audit = state.audit
            policy = state.policy
        if envelope.method == "command.invoke":
            assert resolver is not None
            try:
                admission = resolver.command_invocation_admission(
                    envelope.target,
                    cast(dict[str, JsonValue], dict(envelope.arguments)),
                )
            except (ControlObjectResolverError, ValueError, TypeError) as error:
                raise ControlEnvelopeError(
                    ControlErrorCode.VALIDATION_FAILED,
                    f"command.invoke admission rejected: {error}",
                ) from error
            if admission is None:
                raise ControlEnvelopeError(
                    ControlErrorCode.VALIDATION_FAILED,
                    "command.invoke target is not an exposed live command",
                )
            arguments = replace(arguments, command_admission=admission)
        audit_envelope = (
            replace(
                envelope,
                arguments=arguments.command_admission.redacted_arguments,
            )
            if arguments.command_admission is not None
            else (
                replace(
                    envelope,
                    arguments=arguments.input_redacted_arguments,
                )
                if arguments.input_redacted_arguments is not None
                else envelope
            )
        )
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
            redacted_payload=(
                cast(JsonValue, audit_envelope.to_json())
                if arguments.command_admission is not None
                or arguments.input_redacted_arguments is not None
                else None
            ),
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
        consent: _ConsentAdmission | None = None
        policy_override: _CapabilityOverride | None = None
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

            target_address = parse_address(envelope.target)
            if (
                envelope.method == "lifecycle.control"
                and target_address.object_class == "session"
                and target_address.chain
                and target_address.chain[-1][1] == external_session
            ):
                _audit_capability(
                    audit,
                    sessions,
                    envelope,
                    GrantId.LIFECYCLE_CONTROL,
                    AuthorizationResult.DENIED,
                )
                complete_before_queue(
                    _error(
                        envelope,
                        ControlErrorCode.CAPABILITY_DENIED,
                        "capability",
                        False,
                        "external sessions cannot lifecycle-control themselves",
                        {"target": envelope.target},
                    )
                )
                return True

            required = (
                _CAPABILITY_GRANTS.get(arguments.command_admission.capability)
                if arguments.command_admission is not None
                else _catalog_grant_for_operation(envelope)
            )
            resource = (
                arguments.command_admission.resource
                if arguments.command_admission is not None
                else envelope.target
            )
            capability_approval_ref: str | None = None
            if envelope.method == "approval.decide":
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
                requested_grant = _CAPABILITY_GRANTS.get(retained.request.capability)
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
                try:
                    descriptor = operation_catalog().descriptor(envelope.method)
                    decision = policy.evaluate(
                        CapabilityPolicyRequest(
                            required,
                            authorization,
                            resource,
                            envelope.method,
                            descriptor.side_effect,
                            envelope.target,
                            (
                                arguments.command_admission.redacted_arguments
                                if arguments.command_admission is not None
                                else (
                                    arguments.input_redacted_arguments
                                    if arguments.input_redacted_arguments is not None
                                    else cast(
                                        Mapping[str, JsonValue], envelope.arguments
                                    )
                                )
                            ),
                            external_session,
                            session.adapter,
                            session.identity,
                        )
                    )
                except Exception:
                    decision = CapabilityPolicyDecision.denied(
                        "capability policy failed closed"
                    )
                _audit_policy(
                    audit,
                    sessions,
                    envelope,
                    required,
                    authorization,
                    decision.verdict,
                    approval_ref=capability_approval_ref,
                    redacted_payload=(
                        cast(JsonValue, audit_envelope.to_json())
                        if arguments.command_admission is not None
                        or arguments.input_redacted_arguments is not None
                        else None
                    ),
                )
                if decision.verdict is CapabilityPolicyVerdict.CONSENT_REQUIRED:
                    consent = _ConsentAdmission(required, resource, decision)
                elif decision.verdict is not CapabilityPolicyVerdict.GRANTED:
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
                            decision.reason,
                            {
                                "target": envelope.target,
                                "authorization": authorization.value,
                            },
                        )
                    )
                    return True
                elif decision.remembered_policy_id is not None:
                    remembered = (
                        None if approvals is None else approvals.remembered_policy
                    )
                    if remembered is None:
                        complete_before_queue(
                            _error(
                                envelope,
                                ControlErrorCode.CAPABILITY_DENIED,
                                "capability",
                                False,
                                "remembered policy registry is unavailable",
                                {"target": envelope.target},
                            )
                        )
                        return True
                    override_arguments = (
                        arguments.command_admission.redacted_arguments
                        if arguments.command_admission is not None
                        else (
                            arguments.input_redacted_arguments
                            if arguments.input_redacted_arguments is not None
                            else cast(Mapping[str, JsonValue], envelope.arguments)
                        )
                    )
                    policy_override = _CapabilityOverride(
                        required,
                        resource,
                        remembered,
                        decision.remembered_policy_id,
                        envelope.method,
                        MappingProxyType(deepcopy(dict(override_arguments))),
                    )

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
            if consent is not None:
                if approvals is None:
                    with selected.lock:
                        selected.consent_denied += 1
                    _deliver_outcome(
                        selected,
                        envelope,
                        callback,
                        _error(
                            envelope,
                            ControlErrorCode.CONSENT_DENIED,
                            "capability",
                            False,
                            "approval service is unavailable",
                            {
                                "target": envelope.target,
                                "capability": consent.grant.value,
                            },
                        ),
                    )
                    return
                with selected.lock:
                    parked_full = len(selected.parked) >= _MAX_PARKED_ENVELOPES
                    if parked_full:
                        approval_identifier = ""
                    else:
                        while True:
                            selected.next_approval += 1
                            approval_identifier = f"control-{selected.next_approval}"
                            if (
                                approval_identifier not in selected.parked
                                and approvals.find(approval_identifier) is None
                            ):
                                break
                        selected.parked[approval_identifier] = _ParkedEnvelope(
                            envelope,
                            callback,
                            arguments,
                            consent.grant,
                            consent.resource,
                        )
                if parked_full:
                    with selected.lock:
                        selected.consent_denied += 1
                    _deliver_outcome(
                        selected,
                        envelope,
                        callback,
                        _error(
                            envelope,
                            ControlErrorCode.CONSENT_DENIED,
                            "capability",
                            True,
                            "parked consent-request bound is full",
                            {
                                "target": envelope.target,
                                "maxParked": _MAX_PARKED_ENVELOPES,
                            },
                        ),
                    )
                    return
                session_record = (
                    None
                    if sessions is None or envelope.session_id is None
                    else sessions.find(envelope.session_id)
                )
                try:
                    if session_record is None or envelope.session_id is None:
                        raise RuntimeError("approval requester session disappeared")
                    identity = session_record.identity
                    record = approvals.create(
                        ApprovalRequest(
                            approval_identifier,
                            consent.grant.value,
                            envelope.method,
                            envelope.target,
                            (
                                arguments.command_admission.redacted_arguments
                                if arguments.command_admission is not None
                                else (
                                    arguments.input_redacted_arguments
                                    if arguments.input_redacted_arguments is not None
                                    else selected.policy.redact_arguments(
                                        cast(
                                            Mapping[str, JsonValue],
                                            envelope.arguments,
                                        )
                                    )
                                )
                            ),
                            ApprovalOrigin(
                                ApprovalOriginKind.EXTERNAL,
                                identity.name,
                                identity.version,
                                identity.transport,
                                session_record.adapter.value,
                                identity.origin,
                            ),
                            consent.decision.risk,
                            envelope.trace_id,
                            consent.decision.consequences,
                            preview_ref=consent.decision.preview_ref,
                            data_leaving=consent.decision.data_leaving,
                            timeout_ms=consent.decision.timeout_ms,
                            timeout_default=consent.decision.timeout_default,
                            session_id=envelope.session_id,
                            capability_resource=consent.resource,
                        )
                    )
                    parked_owner = weakref.ref(selected)

                    def terminal(terminal_record: ApprovalRecord) -> None:
                        owner_state = parked_owner()
                        if owner_state is not None:
                            _approval_terminal(owner_state, terminal_record)

                    approvals.set_terminal_sink(approval_identifier, terminal)
                    with selected.lock:
                        selected.consent_required += 1
                    _notify_outcome(
                        selected,
                        callback,
                        _error(
                            envelope,
                            ControlErrorCode.CONSENT_REQUIRED,
                            "capability",
                            True,
                            consent.decision.reason,
                            {
                                "approval": record.address,
                                "capability": consent.grant.value,
                                "risk": consent.decision.risk.value,
                                "target": envelope.target,
                            },
                        ),
                    )
                except Exception:
                    with selected.lock:
                        parked = selected.parked.pop(approval_identifier, None)
                        if parked is not None:
                            selected.consent_denied += 1
                    if parked is not None:
                        _deliver_outcome(
                            selected,
                            envelope,
                            parked.completion,
                            _error(
                                envelope,
                                ControlErrorCode.CONSENT_DENIED,
                                "capability",
                                True,
                                "approval request could not be created",
                                {
                                    "target": envelope.target,
                                    "capability": consent.grant.value,
                                },
                            ),
                        )
                return
            if envelope.method == "watch":
                _execute_watch(
                    selected, envelope, submitted_ms, callback, policy_override
                )
            elif envelope.method == "command.invoke":
                _execute_command(
                    selected,
                    envelope,
                    submitted_ms,
                    arguments,
                    callback,
                    policy_override,
                )
            elif envelope.method == "model.export":
                _execute_export(
                    selected,
                    envelope,
                    submitted_ms,
                    arguments,
                    callback,
                    policy_override,
                )
            elif envelope.method in {"snapshot.capture", "snapshot.restore"}:
                _execute_snapshot(
                    selected,
                    envelope,
                    submitted_ms,
                    arguments,
                    callback,
                    policy_override,
                )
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
                    policy_override,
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
                active_parked=len(state.parked),
                consent_required=state.consent_required,
                consent_resumed=state.consent_resumed,
                consent_denied=state.consent_denied,
                consent_continuation_rejected=(state.consent_continuation_rejected),
                active_command_invocations=len(state.command_operations),
                command_cancelled=state.command_cancelled,
                command_timed_out=state.command_timed_out,
                active_exports=len(state.export_operations),
                export_cancelled=state.export_cancelled,
                export_timed_out=state.export_timed_out,
                active_snapshots=len(state.snapshot_operations),
                snapshot_cancelled=state.snapshot_cancelled,
                snapshot_timed_out=state.snapshot_timed_out,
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
                correlation = state.commands_by_cancellation.get(cancellation_token)
                if correlation is None:
                    correlation = state.exports_by_cancellation.get(cancellation_token)
                    if correlation is not None:
                        export = True
                        snapshot = False
                        export_operation = state.export_operations.get(correlation)
                        if export_operation is None:
                            return False
                        envelope = export_operation.envelope
                    else:
                        correlation = state.snapshots_by_cancellation.get(
                            cancellation_token
                        )
                        export = False
                        snapshot = correlation is not None
                        snapshot_operation = (
                            None
                            if correlation is None
                            else state.snapshot_operations.get(correlation)
                        )
                        if snapshot_operation is None:
                            return False
                        envelope = snapshot_operation.envelope
                else:
                    export = False
                    snapshot = False
                    command_operation = state.command_operations.get(correlation)
                    if command_operation is None:
                        return False
                    envelope = command_operation.envelope
            else:
                correlation = None
                export = False
                snapshot = False
                subscription = state.watches.get(identifier)
                if subscription is None:
                    return False
                envelope = subscription.envelope
        owner = weakref.ref(state)

        if correlation is not None:
            if snapshot:

                def cancel_snapshot() -> None:
                    selected = owner()
                    if selected is None:
                        return
                    with selected.lock:
                        current = selected.snapshots_by_cancellation.get(
                            cancellation_token
                        )
                        operation = selected.snapshot_operations.get(correlation)
                        if current != correlation or operation is None:
                            return
                        del selected.snapshot_operations[correlation]
                        del selected.snapshots_by_cancellation[cancellation_token]
                        resolver = selected.resolver
                        selected.snapshot_cancelled += 1
                    if operation.timer_id:
                        selected.scheduler.cancel(operation.timer_id)
                    if resolver is not None:
                        resolver.snapshot_cancel(
                            correlation, "control operation cancelled"
                        )
                    _deliver_snapshot_outcome(
                        selected,
                        operation,
                        _error(
                            operation.envelope,
                            ControlErrorCode.OPERATION_CANCELLED,
                            "protocol",
                            False,
                            "snapshot operation cancelled",
                            {
                                "correlationId": correlation,
                                "target": operation.envelope.target,
                            },
                        ),
                    )

                return (
                    state.queue.post(Message(Lane.INTERNAL, cancel_snapshot))
                    is not PostResult.REJECTED
                )

            if export:

                def cancel_export() -> None:
                    selected = owner()
                    if selected is None:
                        return
                    with selected.lock:
                        current = selected.exports_by_cancellation.get(
                            cancellation_token
                        )
                        operation = selected.export_operations.get(correlation)
                        if current != correlation or operation is None:
                            return
                        del selected.export_operations[correlation]
                        del selected.exports_by_cancellation[cancellation_token]
                        resolver = selected.resolver
                        selected.export_cancelled += 1
                    if operation.timer_id:
                        selected.scheduler.cancel(operation.timer_id)
                    if resolver is not None:
                        resolver.model_export_cancel(
                            correlation, "control operation cancelled"
                        )
                    _deliver_export_outcome(
                        selected,
                        operation,
                        _error(
                            operation.envelope,
                            ControlErrorCode.OPERATION_CANCELLED,
                            "protocol",
                            False,
                            "model export cancelled",
                            {
                                "correlationId": correlation,
                                "target": operation.envelope.target,
                            },
                        ),
                    )

                return (
                    state.queue.post(Message(Lane.INTERNAL, cancel_export))
                    is not PostResult.REJECTED
                )

            def cancel_command() -> None:
                selected = owner()
                if selected is None:
                    return
                with selected.lock:
                    current = selected.commands_by_cancellation.get(cancellation_token)
                    operation = selected.command_operations.get(correlation)
                    if current != correlation or operation is None:
                        return
                    del selected.command_operations[correlation]
                    del selected.commands_by_cancellation[cancellation_token]
                    resolver = selected.resolver
                    selected.command_cancelled += 1
                if operation.timer_id:
                    selected.scheduler.cancel(operation.timer_id)
                if resolver is not None:
                    resolver.command_cancel(correlation, "control operation cancelled")
                _deliver_command_outcome(
                    selected,
                    operation,
                    _error(
                        operation.envelope,
                        ControlErrorCode.OPERATION_CANCELLED,
                        "protocol",
                        False,
                        "command invocation cancelled",
                        {
                            "correlationId": correlation,
                            "target": operation.envelope.target,
                        },
                    ),
                )

            return (
                state.queue.post(Message(Lane.INTERNAL, cancel_command))
                is not PostResult.REJECTED
            )

        assert identifier is not None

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

        return (
            state.queue.post(Message(Lane.INTERNAL, cancel_watch))
            is not PostResult.REJECTED
        )

    def close(self) -> None:
        state = self._state
        with state.lock:
            if state.closed:
                return
            state.closed = True
            pending = tuple(state.pending.values())
            state.pending.clear()
            parked = tuple(state.parked.items())
            state.parked.clear()
            watches = tuple(state.watches.values())
            state.watches.clear()
            state.watches_by_cancellation.clear()
            command_operations = tuple(state.command_operations.values())
            state.command_operations.clear()
            state.commands_by_cancellation.clear()
            export_operations = tuple(state.export_operations.values())
            state.export_operations.clear()
            state.exports_by_cancellation.clear()
            snapshot_operations = tuple(state.snapshot_operations.values())
            state.snapshot_operations.clear()
            state.snapshots_by_cancellation.clear()
            watch_timer_id = state.watch_timer_id
            state.watch_timer_id = 0
            resolver = state.resolver
            state.resolver = None
            sessions = state.sessions
            approvals = state.approvals
            audit = state.audit
            state.cancelled_on_close += (
                len(pending)
                + len(parked)
                + len(watches)
                + len(command_operations)
                + len(export_operations)
                + len(snapshot_operations)
            )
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
        for identifier, parked_request in parked:
            approval_ref: str | None = None
            if approvals is not None:
                try:
                    record = approvals.find(identifier)
                    if record is not None:
                        approval_ref = record.address
                        if not record.terminal:
                            approvals.withdraw(identifier)
                except (RuntimeError, ValueError, TypeError):
                    pass
            outcome = _error(
                parked_request.envelope,
                ControlErrorCode.OPERATION_CANCELLED,
                "protocol",
                False,
                "control dispatcher closed parked consent request",
                {
                    "approval": approval_ref,
                    "target": parked_request.envelope.target,
                },
            )
            _audit_result(
                audit,
                sessions,
                parked_request.envelope,
                outcome,
                approval_ref=approval_ref,
            )
            state.deliver(parked_request.completion, outcome)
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
        for command_operation in command_operations:
            if command_operation.timer_id:
                state.scheduler.cancel(command_operation.timer_id)
            if resolver is not None:
                try:
                    resolver.command_cancel(
                        command_operation.correlation_id,
                        "control dispatcher closed",
                    )
                except (ControlObjectResolverError, ValueError, TypeError):
                    pass
            outcome = _error(
                command_operation.envelope,
                ControlErrorCode.OPERATION_CANCELLED,
                "protocol",
                False,
                "control dispatcher closed command invocation",
                {
                    "correlationId": command_operation.correlation_id,
                    "target": command_operation.envelope.target,
                },
            )
            _deliver_command_outcome(state, command_operation, outcome)
        for export_operation in export_operations:
            if export_operation.timer_id:
                state.scheduler.cancel(export_operation.timer_id)
            if resolver is not None:
                try:
                    resolver.model_export_cancel(
                        export_operation.correlation_id,
                        "control dispatcher closed",
                    )
                except (ControlObjectResolverError, ValueError, TypeError):
                    pass
            outcome = _error(
                export_operation.envelope,
                ControlErrorCode.OPERATION_CANCELLED,
                "protocol",
                False,
                "control dispatcher closed model export",
                {
                    "correlationId": export_operation.correlation_id,
                    "target": export_operation.envelope.target,
                },
            )
            _deliver_export_outcome(state, export_operation, outcome)
        for snapshot_operation in snapshot_operations:
            if snapshot_operation.timer_id:
                state.scheduler.cancel(snapshot_operation.timer_id)
            if resolver is not None:
                try:
                    resolver.snapshot_cancel(
                        snapshot_operation.correlation_id,
                        "control dispatcher closed",
                    )
                except (ControlObjectResolverError, ValueError, TypeError):
                    pass
            outcome = _error(
                snapshot_operation.envelope,
                ControlErrorCode.OPERATION_CANCELLED,
                "protocol",
                False,
                "control dispatcher closed snapshot operation",
                {
                    "correlationId": snapshot_operation.correlation_id,
                    "target": snapshot_operation.envelope.target,
                },
            )
            _deliver_snapshot_outcome(state, snapshot_operation, outcome)
        with state.lock:
            state.command_idempotency.clear()
            state.completed_command_idempotency.clear()
            state.sessions = None
            state.approvals = None
            state.audit = None

    def __enter__(self) -> ControlDispatcher:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()
