"""Addressable approval lifecycle and bounded retained registry."""

from __future__ import annotations

import weakref
from collections import OrderedDict
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, replace
from enum import Enum
from threading import Lock
from typing import TYPE_CHECKING, Final

from avui.core import canonicalize_address, encode_segment
from avui.core.persistence import JsonValue, exact_json_value
from avui.errors import CapabilityError
from avui.messages import translate
from avui.runtime import Event, EventEmitter, Scheduler, Scope

from .audit import AuditClientIdentity, AuditEntry, AuditLog

if TYPE_CHECKING:
    from .remembered_policy import RememberedPolicyRegistry

DEFAULT_APPROVAL_TIMEOUT_MS: Final = 60_000
MIN_APPROVAL_TIMEOUT_MS: Final = 1_000
MAX_APPROVAL_TIMEOUT_MS: Final = 300_000
MAX_PENDING_APPROVALS: Final = 64
MAX_RETAINED_APPROVALS: Final = 1_024
MAX_APPROVAL_ARGUMENT_BYTES: Final = 65_536


class ApprovalError(CapabilityError):
    """An approval declaration or lifecycle transition is invalid."""


class ApprovalState(str, Enum):
    REQUESTED = "REQUESTED"
    PRESENTED = "PRESENTED"
    DECIDED = "DECIDED"
    TIMED_OUT = "TIMED_OUT"
    WITHDRAWN = "WITHDRAWN"


class ApprovalRisk(str, Enum):
    LOW = "low"
    MODERATE = "moderate"
    HIGH = "high"


class ApprovalVerdict(str, Enum):
    ALLOW = "allow"
    DENY = "deny"


class ApprovalScope(str, Enum):
    ONCE = "once"
    SESSION = "session"
    SCOPED = "scoped"
    REMEMBERED = "remembered"


class ApprovalVia(str, Enum):
    POLICY = "policy"
    OPERATOR = "operator"
    TIMEOUT_DEFAULT = "timeout-default"
    WITHDRAWN = "withdrawn"


class ApprovalOriginKind(str, Enum):
    LOCAL = "local"
    SESSION = "session"
    EXTERNAL = "external"


def _bounded_text(
    value: object, field: str, maximum: int, *, empty: bool = False
) -> str:
    if not isinstance(value, str) or (not empty and not value):
        raise ApprovalError(f"approval {field} must be bounded text")
    try:
        encoded = value.encode("utf-8")
    except UnicodeError as error:
        raise ApprovalError(f"approval {field} must be valid Unicode") from error
    if b"\0" in encoded or len(encoded) > maximum:
        raise ApprovalError(f"approval {field} must be bounded text")
    return value


@dataclass(frozen=True, slots=True)
class ApprovalOrigin:
    kind: ApprovalOriginKind
    name: str
    version: str = ""
    transport: str = ""
    adapter: str = "host"
    transport_origin: str = "local"

    def __post_init__(self) -> None:
        if not isinstance(self.kind, ApprovalOriginKind):
            raise TypeError("approval origin kind must be an ApprovalOriginKind")
        _bounded_text(self.name, "origin name", 256)
        _bounded_text(self.version, "origin version", 128, empty=True)
        _bounded_text(self.transport, "origin transport", 128, empty=True)
        if self.adapter not in {"mcp", "ahp", "host"}:
            raise ApprovalError("approval origin adapter is unknown")
        _bounded_text(self.transport_origin, "origin transport origin", 256)

    def to_json(self) -> dict[str, JsonValue]:
        return {
            "kind": self.kind.value,
            "name": self.name,
            "version": self.version,
            "transport": self.transport,
            "adapter": self.adapter,
            "origin": self.transport_origin,
        }


@dataclass(frozen=True, slots=True)
class ApprovalRequest:
    identifier: str
    capability: str
    operation: str
    target: str
    arguments: dict[str, JsonValue]
    origin: ApprovalOrigin
    risk: ApprovalRisk
    trace_id: str
    consequences: str
    preview_ref: str = ""
    data_leaving: bool = False
    timeout_ms: int = DEFAULT_APPROVAL_TIMEOUT_MS
    timeout_default: ApprovalVerdict = ApprovalVerdict.DENY
    session_id: str = ""
    capability_resource: str = ""

    def __post_init__(self) -> None:
        _bounded_text(self.identifier, "id", 256)
        if self.identifier in {".", ".."}:
            raise ApprovalError(translate("control.approval.id_reserved"))
        _bounded_text(self.capability, "capability", 256)
        _bounded_text(self.operation, "operation", 128)
        _bounded_text(self.trace_id, "trace id", 256)
        _bounded_text(self.consequences, "consequences", 4_096)
        _bounded_text(self.preview_ref, "preview reference", 4_096, empty=True)
        if self.preview_ref:
            try:
                canonical = canonicalize_address(self.preview_ref)
            except ValueError as error:
                raise ApprovalError(
                    translate("control.approval.preview_ref_address")
                ) from error
            if canonical != self.preview_ref:
                raise ApprovalError(
                    translate("control.approval.preview_ref_address")
                )
        _bounded_text(self.session_id, "session id", 256, empty=True)
        _bounded_text(
            self.capability_resource, "capability resource", 4_096, empty=True
        )
        if canonicalize_address(self.target) != self.target:
            raise ApprovalError(translate("control.approval.target_address"))
        if not isinstance(self.origin, ApprovalOrigin):
            raise TypeError("approval origin must be an ApprovalOrigin")
        if not isinstance(self.risk, ApprovalRisk):
            raise TypeError("approval risk must be an ApprovalRisk")
        if not isinstance(self.timeout_default, ApprovalVerdict):
            raise TypeError("approval timeout default must be an ApprovalVerdict")
        if type(self.data_leaving) is not bool:
            raise TypeError("approval data-leaving flag must be a boolean")
        if (
            type(self.timeout_ms) is not int
            or not MIN_APPROVAL_TIMEOUT_MS <= self.timeout_ms <= MAX_APPROVAL_TIMEOUT_MS
        ):
            raise ApprovalError(translate("control.approval.timeout_bounds"))
        selected = exact_json_value(
            self.arguments, context="approval redacted arguments"
        )
        if not isinstance(selected, dict):
            raise ApprovalError(translate("control.approval.arguments_type"))
        import json

        if (
            len(
                json.dumps(selected, ensure_ascii=False, separators=(",", ":")).encode(
                    "utf-8"
                )
            )
            > MAX_APPROVAL_ARGUMENT_BYTES
        ):
            raise ApprovalError(translate("control.approval.arguments_bounds"))
        object.__setattr__(self, "arguments", deepcopy(selected))


@dataclass(frozen=True, slots=True)
class ApprovalRecord:
    request: ApprovalRequest
    address: str
    state: ApprovalState
    created_ms: int
    updated_ms: int
    verdict: ApprovalVerdict | None = None
    scope: ApprovalScope | None = None
    via: ApprovalVia | None = None
    remembered_policy_id: str | None = None

    @property
    def terminal(self) -> bool:
        return self.state in {
            ApprovalState.DECIDED,
            ApprovalState.TIMED_OUT,
            ApprovalState.WITHDRAWN,
        }


@dataclass(slots=True)
class _ApprovalEntry:
    record: ApprovalRecord
    timer_id: int
    requester_scope: Scope | None
    cleanup_id: int
    terminal_sink: ApprovalTerminalSink | None = None
    terminal_sink_installed: bool = False


ApprovalEventSink = Callable[[Event], None]
ApprovalTerminalSink = Callable[[ApprovalRecord], None]
ApprovalTransitionObserver = Callable[[ApprovalRecord], None]


class ApprovalRegistry:
    """Writer-owned exact approval FSM with terminal-record retention."""

    def __init__(
        self,
        app_address: str,
        scheduler: Scheduler,
        emitter: EventEmitter,
        event_sink: ApprovalEventSink | None = None,
        *,
        audit: AuditLog | None = None,
        trusted: bool = False,
        remembered_allowed: bool = False,
        max_pending: int = MAX_PENDING_APPROVALS,
        max_retained: int = MAX_RETAINED_APPROVALS,
        remembered_policy: RememberedPolicyRegistry | None = None,
    ) -> None:
        from .remembered_policy import RememberedPolicyRegistry

        if canonicalize_address(
            app_address
        ) != app_address or "/" in app_address.removeprefix("avui://app/"):
            raise ApprovalError("approval registry requires an application address")
        if not isinstance(scheduler, Scheduler):
            raise TypeError("approval registry requires a Scheduler")
        if not isinstance(emitter, EventEmitter):
            raise TypeError("approval registry requires an EventEmitter")
        if event_sink is not None and not callable(event_sink):
            raise TypeError("approval event sink must be callable")
        if audit is not None and not isinstance(audit, AuditLog):
            raise TypeError("approval audit must be an AuditLog")
        if type(trusted) is not bool or type(remembered_allowed) is not bool:
            raise TypeError("approval trust settings must be booleans")
        if remembered_allowed and not trusted:
            raise ApprovalError("remembered approvals require a trusted posture")
        if remembered_allowed and remembered_policy is None:
            raise ApprovalError(
                "remembered approvals require a persisted policy registry"
            )
        if remembered_policy is not None and not isinstance(
            remembered_policy, RememberedPolicyRegistry
        ):
            raise TypeError(
                "remembered approval policy must be a RememberedPolicyRegistry"
            )
        if (
            remembered_allowed
            and remembered_policy is not None
            and not remembered_policy.enabled
        ):
            raise ApprovalError(
                "remembered approvals require an enabled policy registry"
            )
        if remembered_policy is not None and remembered_policy.trusted != trusted:
            raise ApprovalError(
                "remembered policy trust posture does not match the approval registry"
            )
        if type(max_pending) is not int or not 1 <= max_pending <= 1_024:
            raise ApprovalError("approval pending bound is invalid")
        if type(max_retained) is not int or not max_pending <= max_retained <= 10_000:
            raise ApprovalError("approval retention bound is invalid")
        self._app_address = app_address
        self._scheduler = scheduler
        self._emitter = emitter
        self._event_sink = event_sink
        self._audit = audit
        self._trusted = trusted
        self._remembered_allowed = remembered_allowed
        self._remembered_policy = remembered_policy
        self._max_pending = max_pending
        self._max_retained = max_retained
        self._entries: OrderedDict[str, _ApprovalEntry] = OrderedDict()
        self._closed = False
        self._admission_lock = Lock()
        self._admission_records: dict[str, ApprovalRecord] = {}
        self._transition_observers: dict[int, ApprovalTransitionObserver] = {}
        self._next_transition_observer = 1
        self._transition_observer_failures = 0
        self._presenter_owner = ""

    @property
    def identifiers(self) -> tuple[str, ...]:
        return tuple(self._entries)

    @property
    def pending_identifiers(self) -> tuple[str, ...]:
        return tuple(
            identifier
            for identifier, entry in self._entries.items()
            if not entry.record.terminal
        )

    @property
    def remembered_allowed(self) -> bool:
        return self._remembered_allowed

    @property
    def remembered_policy(self) -> RememberedPolicyRegistry | None:
        return self._remembered_policy

    def remembered_policy_inspection(self) -> dict[str, JsonValue]:
        if self._remembered_policy is None:
            return {
                "schema": "avui.approvals.policy/v1",
                "enabled": False,
                "trusted": self._trusted,
                "count": 0,
                "entries": [],
            }
        return self._remembered_policy.inspection()

    def revoke_remembered_policy(self, identifier: str) -> bool:
        _bounded_text(identifier, "remembered policy id", 256)
        return (
            self._remembered_policy is not None
            and self._remembered_policy.revoke(identifier)
        )

    @property
    def transition_observer_failures(self) -> int:
        return self._transition_observer_failures

    @property
    def presenter_owner(self) -> str:
        return self._presenter_owner

    def add_transition_observer(self, observer: ApprovalTransitionObserver) -> int:
        if not callable(observer):
            raise TypeError("approval transition observer must be callable")
        registration = self._next_transition_observer
        self._next_transition_observer += 1
        self._transition_observers[registration] = observer
        return registration

    def remove_transition_observer(self, registration: int) -> bool:
        if type(registration) is not int:
            raise TypeError("approval transition observer ID must be an int")
        return self._transition_observers.pop(registration, None) is not None

    def claim_presenter(self, owner_id: str) -> bool:
        _bounded_text(owner_id, "presenter owner", 256)
        if self._closed or (
            self._presenter_owner and self._presenter_owner != owner_id
        ):
            return False
        self._presenter_owner = owner_id
        return True

    def release_presenter(self, owner_id: str) -> bool:
        if not isinstance(owner_id, str):
            raise TypeError("approval presenter owner must be a string")
        if self._presenter_owner != owner_id:
            return False
        self._presenter_owner = ""
        return True

    def _address(self, identifier: str) -> str:
        return f"{self._app_address}/approval/{encode_segment(identifier)}"

    def find(self, identifier: str) -> ApprovalRecord | None:
        entry = self._entries.get(identifier)
        return None if entry is None else entry.record

    def find_for_admission(self, identifier: str) -> ApprovalRecord | None:
        with self._admission_lock:
            return self._admission_records.get(identifier)

    def _publish_admission_record(self, record: ApprovalRecord) -> None:
        with self._admission_lock:
            self._admission_records[record.request.identifier] = record

    def _erase_admission_record(self, identifier: str) -> None:
        with self._admission_lock:
            self._admission_records.pop(identifier, None)

    def withdraw_session(self, session_id: str) -> int:
        """Withdraw every pending request owned by one ending session."""
        _bounded_text(session_id, "session id", 256)
        identifiers = tuple(
            identifier
            for identifier, entry in self._entries.items()
            if not entry.record.terminal
            and entry.record.request.session_id == session_id
        )
        for identifier in identifiers:
            self.withdraw(identifier)
        return len(identifiers)

    def _emit(self, record: ApprovalRecord, event_type: str) -> None:
        self._publish_admission_record(record)
        event = self._emitter.emit(
            event_type,
            {
                "approval": record.address,
                "state": record.state.value,
                "capability": record.request.capability,
                "risk": record.request.risk.value,
                "verdict": None if record.verdict is None else record.verdict.value,
                "scope": None if record.scope is None else record.scope.value,
                "via": None if record.via is None else record.via.value,
                "rememberedPolicyId": record.remembered_policy_id,
            },
            record.address,
            trace_id=record.request.trace_id,
        )
        if self._audit is not None:
            origin = record.request.origin
            self._audit.append(
                AuditEntry(
                    record.request.session_id or "internal",
                    origin.adapter,
                    AuditClientIdentity(
                        origin.name,
                        origin.version,
                        origin.transport or "internal",
                        origin.transport_origin,
                    ),
                    record.request.trace_id,
                    event_type,
                    record.state.value,
                    {
                        "capability": record.request.capability,
                        "arguments": record.request.arguments,
                        "risk": record.request.risk.value,
                        "verdict": (
                            None if record.verdict is None else record.verdict.value
                        ),
                        "scope": None if record.scope is None else record.scope.value,
                        "via": None if record.via is None else record.via.value,
                        "rememberedPolicyId": record.remembered_policy_id,
                    },
                    operation=record.request.operation,
                    target=record.request.target,
                    approval_ref=record.address,
                )
            )
        if self._event_sink is not None:
            self._event_sink(event)
        for observer in tuple(self._transition_observers.values()):
            try:
                observer(record)
            except BaseException:
                self._transition_observer_failures += 1

    def _evict_one_terminal(self) -> bool:
        for identifier, entry in self._entries.items():
            if entry.record.terminal:
                del self._entries[identifier]
                self._erase_admission_record(identifier)
                return True
        return False

    def create(
        self,
        request: ApprovalRequest,
        requester_scope: Scope | None = None,
    ) -> ApprovalRecord:
        if self._closed:
            raise ApprovalError("approval registry is closed")
        if not isinstance(request, ApprovalRequest):
            raise TypeError("approval registry requires an ApprovalRequest")
        if requester_scope is not None and not isinstance(requester_scope, Scope):
            raise TypeError("approval requester scope must be a Scope")
        if requester_scope is not None and (
            requester_scope.cancel_requested or requester_scope.torn_down
        ):
            raise ApprovalError("approval requester scope is not alive")
        if request.timeout_default is ApprovalVerdict.ALLOW and not self._trusted:
            raise ApprovalError("allow-on-timeout requires a trusted posture")
        if request.identifier in self._entries:
            raise ApprovalError("approval id is already registered")
        if len(self.pending_identifiers) >= self._max_pending:
            raise ApprovalError("approval pending bound is full")
        while len(self._entries) >= self._max_retained:
            if not self._evict_one_terminal():
                raise ApprovalError("approval retention bound is full")

        owned_request = replace(request, arguments=deepcopy(request.arguments))
        now = self._scheduler.now_ms
        record = ApprovalRecord(
            owned_request,
            self._address(request.identifier),
            ApprovalState.REQUESTED,
            now,
            now,
        )
        weak_self = weakref.ref(self)

        def timeout(identifier: str = request.identifier) -> None:
            owner = weak_self()
            if owner is not None:
                owner._timeout(identifier)

        timer_id = self._scheduler.call_later(request.timeout_ms, timeout)
        cleanup_id = 0
        if requester_scope is not None:

            def withdraw(identifier: str = request.identifier) -> None:
                owner = weak_self()
                if owner is not None:
                    owner.withdraw(identifier)

            try:
                cleanup_id = requester_scope.on_cleanup(withdraw)
            except BaseException:
                self._scheduler.cancel(timer_id)
                raise
        self._entries[request.identifier] = _ApprovalEntry(
            record, timer_id, requester_scope, cleanup_id
        )
        try:
            self._emit(record, "approval.requested")
        except BaseException:
            self._entries.pop(request.identifier, None)
            self._erase_admission_record(request.identifier)
            self._scheduler.cancel(timer_id)
            if requester_scope is not None and cleanup_id:
                requester_scope.remove_cleanup(cleanup_id)
            raise
        return record

    def _entry(self, identifier: str) -> _ApprovalEntry:
        entry = self._entries.get(identifier)
        if entry is None:
            raise ApprovalError("approval request is not registered")
        return entry

    def present(self, identifier: str) -> ApprovalRecord:
        entry = self._entry(identifier)
        if entry.record.state is not ApprovalState.REQUESTED:
            raise ApprovalError("approval can be presented only from REQUESTED")
        entry.record = replace(
            entry.record,
            state=ApprovalState.PRESENTED,
            updated_ms=self._scheduler.now_ms,
        )
        self._emit(entry.record, "approval.presented")
        return entry.record

    def _finish(
        self,
        entry: _ApprovalEntry,
        state: ApprovalState,
        verdict: ApprovalVerdict | None,
        scope: ApprovalScope | None,
        via: ApprovalVia,
        event_type: str,
    ) -> ApprovalRecord:
        self._scheduler.cancel(entry.timer_id)
        entry.timer_id = 0
        if entry.requester_scope is not None and entry.cleanup_id:
            try:
                entry.requester_scope.remove_cleanup(entry.cleanup_id)
            except RuntimeError:
                pass
            entry.cleanup_id = 0
        entry.record = replace(
            entry.record,
            state=state,
            updated_ms=self._scheduler.now_ms,
            verdict=verdict,
            scope=scope,
            via=via,
        )
        terminal_sink = entry.terminal_sink
        entry.terminal_sink = None
        errors: list[BaseException] = []
        try:
            self._emit(entry.record, event_type)
        except BaseException as error:
            errors.append(error)
        if terminal_sink is not None:
            try:
                terminal_sink(entry.record)
            except BaseException as error:
                errors.append(error)
        if errors:
            if len(errors) == 1:
                raise errors[0]
            raise BaseExceptionGroup("approval terminal delivery failed", errors)
        return entry.record

    def set_terminal_sink(
        self,
        identifier: str,
        sink: ApprovalTerminalSink,
    ) -> None:
        if not callable(sink):
            raise TypeError("approval terminal sink must be callable")
        entry = self._entry(identifier)
        if entry.terminal_sink_installed:
            raise ApprovalError("approval terminal sink is already installed")
        entry.terminal_sink_installed = True
        if entry.record.terminal:
            sink(entry.record)
            return
        entry.terminal_sink = sink

    def decide_policy(
        self,
        identifier: str,
        verdict: ApprovalVerdict,
        scope: ApprovalScope | None = None,
    ) -> ApprovalRecord:
        entry = self._entry(identifier)
        if entry.record.state is not ApprovalState.REQUESTED:
            raise ApprovalError("policy can decide only a REQUESTED approval")
        return self._decide(entry, verdict, scope, ApprovalVia.POLICY)

    def decide_operator(
        self,
        identifier: str,
        verdict: ApprovalVerdict,
        scope: ApprovalScope | None = None,
    ) -> ApprovalRecord:
        entry = self._entry(identifier)
        if entry.record.state is not ApprovalState.PRESENTED:
            raise ApprovalError("operator can decide only a PRESENTED approval")
        return self._decide(entry, verdict, scope, ApprovalVia.OPERATOR)

    def _decide(
        self,
        entry: _ApprovalEntry,
        verdict: ApprovalVerdict,
        scope: ApprovalScope | None,
        via: ApprovalVia,
    ) -> ApprovalRecord:
        if not isinstance(verdict, ApprovalVerdict):
            raise TypeError("approval verdict must be an ApprovalVerdict")
        if scope is not None and not isinstance(scope, ApprovalScope):
            raise TypeError("approval scope must be an ApprovalScope")
        if verdict is ApprovalVerdict.ALLOW and scope is None:
            scope = ApprovalScope.ONCE
        if verdict is ApprovalVerdict.DENY:
            scope = None
        if scope is ApprovalScope.REMEMBERED and not self._remembered_allowed:
            raise ApprovalError("remembered approval scope is not permitted")
        if scope is ApprovalScope.REMEMBERED:
            from .session import GrantId

            aliases = {
                "filesystem.read": GrantId.FS_READ,
                "filesystem.write": GrantId.FS_WRITE,
                "network.http": GrantId.NET_ACCESS,
                "network.access": GrantId.NET_ACCESS,
                "process.execute": GrantId.PROVIDER_EXEC,
                "secrets.reveal": GrantId.SECRET_REVEAL,
            }
            try:
                capability = (
                    aliases[entry.record.request.capability]
                    if entry.record.request.capability in aliases
                    else GrantId(entry.record.request.capability)
                )
            except ValueError as error:
                raise ApprovalError(
                    "remembered approval capability is unknown"
                ) from error
            assert self._remembered_policy is not None
            request = entry.record.request
            policy = self._remembered_policy.remember(
                capability,
                request.operation,
                request.capability_resource or request.target,
                request.arguments,
            )
            entry.record = replace(
                entry.record, remembered_policy_id=policy.identifier
            )
        return self._finish(
            entry,
            ApprovalState.DECIDED,
            verdict,
            scope,
            via,
            "approval.decided",
        )

    def _timeout(self, identifier: str) -> None:
        entry = self._entries.get(identifier)
        if entry is None or entry.record.terminal:
            return
        verdict = entry.record.request.timeout_default
        self._finish(
            entry,
            ApprovalState.TIMED_OUT,
            verdict,
            ApprovalScope.ONCE if verdict is ApprovalVerdict.ALLOW else None,
            ApprovalVia.TIMEOUT_DEFAULT,
            "approval.timed_out",
        )

    def withdraw(self, identifier: str) -> ApprovalRecord:
        entry = self._entry(identifier)
        if entry.record.terminal:
            raise ApprovalError("terminal approval cannot be withdrawn")
        return self._finish(
            entry,
            ApprovalState.WITHDRAWN,
            None,
            None,
            ApprovalVia.WITHDRAWN,
            "approval.withdrawn",
        )

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        errors: list[BaseException] = []
        for identifier in tuple(self.pending_identifiers):
            try:
                self.withdraw(identifier)
            except BaseException as error:
                errors.append(error)
        for entry in self._entries.values():
            self._scheduler.cancel(entry.timer_id)
        self._entries.clear()
        with self._admission_lock:
            self._admission_records.clear()
        self._event_sink = None
        self._audit = None
        self._remembered_policy = None
        self._transition_observers.clear()
        self._presenter_owner = ""
        if errors:
            raise BaseExceptionGroup("approval registry close failed", errors)


__all__ = [
    "DEFAULT_APPROVAL_TIMEOUT_MS",
    "MAX_PENDING_APPROVALS",
    "MAX_RETAINED_APPROVALS",
    "ApprovalError",
    "ApprovalOrigin",
    "ApprovalOriginKind",
    "ApprovalRecord",
    "ApprovalRegistry",
    "ApprovalRequest",
    "ApprovalRisk",
    "ApprovalScope",
    "ApprovalState",
    "ApprovalTransitionObserver",
    "ApprovalVerdict",
    "ApprovalVia",
]
