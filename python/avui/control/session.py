"""Agent control sessions, scoped grants, and revocable capability tokens."""

from __future__ import annotations

import secrets
import weakref
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from enum import Enum
from threading import Lock
from typing import Final

from avui.core import AddressError, canonicalize_address, encode_segment, parse_address
from avui.errors import LifecycleError, ProtocolError
from avui.runtime import Event, EventEmitter, Scheduler

from .approval import ApprovalRegistry
from .audit import AuditClientIdentity, AuditEntry, AuditLog

DEFAULT_SESSION_TIMEOUT_MS: Final = 10_000
DEFAULT_CAPABILITY_TOKEN_TTL_MS: Final = 900_000
MIN_CAPABILITY_TOKEN_TTL_MS: Final = 1_000
MAX_CAPABILITY_TOKEN_TTL_MS: Final = 86_400_000
MAX_CONTROL_SESSIONS: Final = 8
MAX_GRANT_QUALIFIER_CHARACTERS: Final = 4_096


class SessionError(ProtocolError):
    """A control-session declaration or lifecycle transition is invalid."""


class SessionCleanupError(LifecycleError):
    """A transition completed, but one or more state-entry cleanups failed."""

    def __init__(self, errors: tuple[BaseException, ...]) -> None:
        super().__init__(f"{len(errors)} session cleanup callback(s) failed")
        self.errors = errors


class SessionState(str, Enum):
    CONNECTING = "CONNECTING"
    NEGOTIATING = "NEGOTIATING"
    ACTIVE = "ACTIVE"
    PAUSED = "PAUSED"
    QUARANTINED = "QUARANTINED"
    DISCONNECTED = "DISCONNECTED"


class SessionAdapter(str, Enum):
    MCP = "mcp"
    AHP = "ahp"
    HOST = "host"


class GrantId(str, Enum):
    TREE_READ = "tree.read"
    STATE_READ = "state.read"
    COMMAND_INVOKE = "command.invoke"
    PROPERTY_WRITE = "property.write"
    INPUT_INJECT = "input.inject"
    PROVIDER_EXEC = "provider.exec"
    FS_READ = "fs.read"
    FS_WRITE = "fs.write"
    NET_ACCESS = "net.access"
    SECRET_REVEAL = "secret.reveal"
    DATA_EXPORT = "data.export"
    LIFECYCLE_CONTROL = "lifecycle.control"
    APPROVAL_MANAGE = "approval.manage"


class AuthorizationResult(str, Enum):
    GRANTED = "granted"
    DENIED = "denied"
    SESSION_NOT_ACTIVE = "session-not-active"
    TOKEN_INVALID = "token-invalid"
    TOKEN_EXPIRED = "token-expired"
    OUT_OF_SCOPE = "out-of-scope"


def _bounded_text(
    value: object,
    field: str,
    maximum: int,
    *,
    empty: bool = False,
) -> str:
    if not isinstance(value, str) or (not empty and not value):
        raise SessionError(f"session {field} must be bounded text")
    try:
        encoded = value.encode("utf-8")
    except UnicodeError as error:
        raise SessionError(f"session {field} must be valid Unicode") from error
    if b"\0" in encoded or len(value) > maximum:
        raise SessionError(f"session {field} must be bounded text")
    return value


@dataclass(frozen=True, slots=True)
class ClientIdentity:
    name: str
    version: str
    transport: str
    origin: str

    def __post_init__(self) -> None:
        _bounded_text(self.name, "client name", 256)
        _bounded_text(self.version, "client version", 128)
        _bounded_text(self.transport, "client transport", 128)
        _bounded_text(self.origin, "client origin", 256)

    def to_json(self) -> dict[str, str]:
        return {
            "name": self.name,
            "version": self.version,
            "transport": self.transport,
            "origin": self.origin,
        }


@dataclass(frozen=True, slots=True)
class CapabilityGrant:
    identifier: GrantId
    qualifier: str = "*"

    def __post_init__(self) -> None:
        if not isinstance(self.identifier, GrantId):
            raise TypeError("capability grant id must be a GrantId")
        _bounded_text(
            self.qualifier,
            "grant qualifier",
            MAX_GRANT_QUALIFIER_CHARACTERS,
        )

    def matches(self, resource: str) -> bool:
        _bounded_text(resource, "grant resource", MAX_GRANT_QUALIFIER_CHARACTERS)
        if self.qualifier == "*":
            return True
        if self.qualifier.endswith("*"):
            return resource.startswith(self.qualifier[:-1])
        return resource == self.qualifier

    def to_json(self) -> dict[str, str]:
        return {"id": self.identifier.value, "qualifier": self.qualifier}


@dataclass(frozen=True, slots=True)
class SessionRecord:
    identifier: str
    address: str
    adapter: SessionAdapter
    identity: ClientIdentity
    state: SessionState
    created_ms: int
    updated_ms: int
    sequence: int
    negotiated_versions: tuple[str, ...] = ()
    grants: tuple[CapabilityGrant, ...] = ()
    token_expires_ms: int | None = None


@dataclass(frozen=True, slots=True)
class IssuedCapabilityToken:
    value: str
    session_id: str
    expires_ms: int
    grants: tuple[CapabilityGrant, ...]


@dataclass(frozen=True, slots=True)
class SessionActivation:
    record: SessionRecord
    token: IssuedCapabilityToken


CleanupCallback = Callable[[], None]


@dataclass(frozen=True, slots=True)
class SessionCleanupHooks:
    cancel_cancellable: CleanupCallback | None = None
    cancel_all: CleanupCallback | None = None
    suspend_subscriptions: CleanupCallback | None = None
    drop_subscriptions: CleanupCallback | None = None
    release_transport: CleanupCallback | None = None
    flush_audit: CleanupCallback | None = None

    def __post_init__(self) -> None:
        for callback in (
            self.cancel_cancellable,
            self.cancel_all,
            self.suspend_subscriptions,
            self.drop_subscriptions,
            self.release_transport,
            self.flush_audit,
        ):
            if callback is not None and not callable(callback):
                raise TypeError("session cleanup hook must be callable")


@dataclass(slots=True)
class _SessionEntry:
    record: SessionRecord
    hooks: SessionCleanupHooks
    timer_id: int = 0
    token: str | None = None


SessionEventSink = Callable[[Event], None]
TokenFactory = Callable[[], str]


def _default_token() -> str:
    return "capt_" + secrets.token_urlsafe(32)


class SessionRegistry:
    """Writer-owned session FSM with scoped grants and opaque bearer tokens."""

    def __init__(
        self,
        app_address: str,
        scheduler: Scheduler,
        emitter: EventEmitter,
        event_sink: SessionEventSink | None = None,
        *,
        approvals: ApprovalRegistry | None = None,
        audit: AuditLog | None = None,
        token_factory: TokenFactory | None = None,
        max_sessions: int = MAX_CONTROL_SESSIONS,
    ) -> None:
        try:
            parsed = parse_address(app_address)
            if canonicalize_address(app_address) != app_address or parsed.chain:
                raise SessionError(
                    "session registry requires a canonical application address"
                )
        except (AddressError, TypeError) as error:
            if isinstance(error, SessionError):
                raise
            raise SessionError(
                "session registry requires a canonical application address"
            ) from error
        if not isinstance(scheduler, Scheduler):
            raise TypeError("session registry requires a Scheduler")
        if not isinstance(emitter, EventEmitter):
            raise TypeError("session registry requires an EventEmitter")
        if event_sink is not None and not callable(event_sink):
            raise TypeError("session event sink must be callable")
        if approvals is not None and not isinstance(approvals, ApprovalRegistry):
            raise TypeError("session approvals must be an ApprovalRegistry")
        if audit is not None and not isinstance(audit, AuditLog):
            raise TypeError("session audit must be an AuditLog")
        selected_factory = _default_token if token_factory is None else token_factory
        if not callable(selected_factory):
            raise TypeError("session token factory must be callable")
        if type(max_sessions) is not int or not 1 <= max_sessions <= 1_024:
            raise SessionError("session bound is invalid")
        self._app_address = app_address
        self._scheduler = scheduler
        self._emitter = emitter
        self._event_sink = event_sink
        self._approvals = approvals
        self._audit = audit
        self._token_factory = selected_factory
        self._max_sessions = max_sessions
        self._entries: dict[str, _SessionEntry] = {}
        self._order: list[str] = []
        self._closed = False
        self._admission_lock = Lock()
        self._admission_authorities: dict[
            str, tuple[SessionRecord, str | None]
        ] = {}

    @property
    def identifiers(self) -> tuple[str, ...]:
        return tuple(self._order)

    def find(self, identifier: str) -> SessionRecord | None:
        entry = self._entries.get(identifier)
        return None if entry is None else entry.record

    def find_for_admission(self, identifier: str) -> SessionRecord | None:
        with self._admission_lock:
            selected = self._admission_authorities.get(identifier)
            return None if selected is None else selected[0]

    def _publish_admission_authority(self, entry: _SessionEntry) -> None:
        with self._admission_lock:
            self._admission_authorities[entry.record.identifier] = (
                entry.record,
                entry.token,
            )

    def _erase_admission_authority(self, identifier: str) -> None:
        with self._admission_lock:
            self._admission_authorities.pop(identifier, None)

    def _address(self, identifier: str) -> str:
        return f"{self._app_address}/session/{encode_segment(identifier)}"

    def _entry(self, identifier: str) -> _SessionEntry:
        entry = self._entries.get(identifier)
        if entry is None:
            raise SessionError("session is not registered")
        return entry

    def _emit(
        self,
        entry: _SessionEntry,
        event_type: str,
        trace_id: str,
        reason: str,
    ) -> None:
        _bounded_text(trace_id, "trace id", 256)
        _bounded_text(reason, "transition reason", 1_024, empty=True)
        record = entry.record
        self._publish_admission_authority(entry)
        event = self._emitter.emit(
            event_type,
            {
                "session": record.address,
                "sessionId": record.identifier,
                "state": record.state.value,
                "adapter": record.adapter.value,
                "clientIdentity": record.identity.to_json(),
                "reason": reason,
                "sessionSequence": record.sequence,
                "negotiatedVersions": list(record.negotiated_versions),
                "grants": [grant.to_json() for grant in record.grants],
            },
            target=record.address,
            trace_id=trace_id,
        )
        if self._audit is not None:
            self._audit.append(
                AuditEntry(
                    record.identifier,
                    record.adapter.value,
                    AuditClientIdentity(**record.identity.to_json()),
                    trace_id,
                    event_type,
                    record.state.value,
                    dict(event.payload),
                    target=record.address,
                )
            )
        if self._event_sink is not None:
            self._event_sink(event)

    def _set_state(
        self,
        entry: _SessionEntry,
        state: SessionState,
        event_type: str,
        trace_id: str,
        reason: str,
    ) -> None:
        entry.record = replace(
            entry.record,
            state=state,
            updated_ms=self._scheduler.now_ms,
            sequence=entry.record.sequence + 1,
        )
        self._emit(entry, event_type, trace_id, reason)

    def _schedule_timeout(self, identifier: str, delay_ms: int) -> int:
        owner = weakref.ref(self)

        def expire() -> None:
            registry = owner()
            if registry is not None:
                registry._timeout(identifier)

        return self._scheduler.call_later(delay_ms, expire)

    def connect(
        self,
        identifier: str,
        adapter: SessionAdapter,
        identity: ClientIdentity,
        trace_id: str,
        hooks: SessionCleanupHooks | None = None,
    ) -> SessionRecord:
        if self._closed:
            raise SessionError("session registry is closed")
        _bounded_text(identifier, "id", 256)
        if identifier in {".", "..", "internal"}:
            raise SessionError("session id is reserved")
        if not isinstance(adapter, SessionAdapter):
            raise TypeError("session adapter must be a SessionAdapter")
        if not isinstance(identity, ClientIdentity):
            raise TypeError("session identity must be a ClientIdentity")
        selected_hooks = hooks or SessionCleanupHooks()
        if not isinstance(selected_hooks, SessionCleanupHooks):
            raise TypeError("session hooks must be SessionCleanupHooks")
        if identifier in self._entries:
            raise SessionError("session id is already registered")
        if len(self._entries) >= self._max_sessions:
            raise SessionError("session bound is full")
        now = self._scheduler.now_ms
        entry = _SessionEntry(
            SessionRecord(
                identifier,
                self._address(identifier),
                adapter,
                identity,
                SessionState.CONNECTING,
                now,
                now,
                1,
            ),
            selected_hooks,
        )
        entry.timer_id = self._schedule_timeout(
            identifier, DEFAULT_SESSION_TIMEOUT_MS
        )
        self._entries[identifier] = entry
        self._order.append(identifier)
        try:
            self._emit(entry, "session.connecting", trace_id, "")
        except BaseException:
            self._scheduler.cancel(entry.timer_id)
            self._entries.pop(identifier, None)
            self._order.remove(identifier)
            self._erase_admission_authority(identifier)
            raise
        return entry.record

    def authenticate(
        self,
        identifier: str,
        trace_id: str,
        *,
        identity: ClientIdentity | None = None,
    ) -> SessionRecord:
        entry = self._entry(identifier)
        if entry.record.state is not SessionState.CONNECTING:
            raise SessionError("session can authenticate only from CONNECTING")
        if identity is not None:
            if not isinstance(identity, ClientIdentity):
                raise TypeError("session identity must be a ClientIdentity")
            entry.record = replace(entry.record, identity=identity)
        self._scheduler.cancel(entry.timer_id)
        entry.timer_id = self._schedule_timeout(
            identifier, DEFAULT_SESSION_TIMEOUT_MS
        )
        self._set_state(
            entry,
            SessionState.NEGOTIATING,
            "session.authenticated",
            trace_id,
            "",
        )
        return entry.record

    def _validate_grant(self, grant: CapabilityGrant) -> None:
        if not isinstance(grant, CapabilityGrant):
            raise TypeError("session grant must be a CapabilityGrant")
        qualifier = grant.qualifier
        if not qualifier.startswith("avui://"):
            return
        probe = qualifier[:-1] + "probe" if qualifier.endswith("/*") else qualifier
        try:
            parsed = parse_address(probe)
            if canonicalize_address(probe) != probe or (
                f"avui://app/{encode_segment(parsed.app)}" != self._app_address
            ):
                raise SessionError("grant address qualifier escapes the application")
        except (AddressError, TypeError) as error:
            if isinstance(error, SessionError):
                raise
            raise SessionError("grant address qualifier is invalid") from error

    @staticmethod
    def _normalize_grants(
        grants: Iterable[CapabilityGrant],
    ) -> tuple[CapabilityGrant, ...]:
        selected: dict[tuple[GrantId, str], CapabilityGrant] = {}
        for grant in grants:
            if not isinstance(grant, CapabilityGrant):
                raise TypeError("session grant must be a CapabilityGrant")
            key = (grant.identifier, grant.qualifier)
            if key in selected:
                raise SessionError("session grant id and qualifier are duplicated")
            selected[key] = grant
        return tuple(
            sorted(
                selected.values(),
                key=lambda grant: (grant.identifier.value, grant.qualifier),
            )
        )

    def _new_token(self) -> str:
        for _attempt in range(8):
            value = self._token_factory()
            if (
                isinstance(value, str)
                and 16 <= len(value) <= 256
                and value.isascii()
                and all(character.isalnum() or character in "-._~" for character in value)
                and all(entry.token != value for entry in self._entries.values())
            ):
                return value
        raise SessionError("session token factory did not produce a unique opaque token")

    def activate(
        self,
        identifier: str,
        negotiated_versions: Iterable[str],
        grants: Iterable[CapabilityGrant],
        trace_id: str,
        *,
        token_ttl_ms: int = DEFAULT_CAPABILITY_TOKEN_TTL_MS,
    ) -> SessionActivation:
        entry = self._entry(identifier)
        if entry.record.state is not SessionState.NEGOTIATING:
            raise SessionError("session can activate only from NEGOTIATING")
        versions = tuple(negotiated_versions)
        if not versions or len(versions) > 16 or len(set(versions)) != len(versions):
            raise SessionError("session negotiated versions must be bounded and unique")
        for version in versions:
            _bounded_text(version, "negotiated version", 128)
        selected_grants = self._normalize_grants(grants)
        for grant in selected_grants:
            self._validate_grant(grant)
        if (
            type(token_ttl_ms) is not int
            or not MIN_CAPABILITY_TOKEN_TTL_MS
            <= token_ttl_ms
            <= MAX_CAPABILITY_TOKEN_TTL_MS
        ):
            raise SessionError("session token lifetime is outside supported bounds")
        self._scheduler.cancel(entry.timer_id)
        entry.timer_id = 0
        entry.token = self._new_token()
        expires_ms = self._scheduler.now_ms + token_ttl_ms
        entry.record = replace(
            entry.record,
            negotiated_versions=versions,
            grants=selected_grants,
            token_expires_ms=expires_ms,
        )
        self._set_state(
            entry, SessionState.ACTIVE, "session.active", trace_id, ""
        )
        return SessionActivation(
            entry.record,
            IssuedCapabilityToken(
                entry.token,
                identifier,
                expires_ms,
                selected_grants,
            ),
        )

    @staticmethod
    def _run_hooks(callbacks: Iterable[CleanupCallback | None]) -> None:
        errors: list[BaseException] = []
        for callback in callbacks:
            if callback is None:
                continue
            try:
                callback()
            except BaseException as error:
                errors.append(error)
        if errors:
            raise SessionCleanupError(tuple(errors))

    def pause(self, identifier: str, trace_id: str, reason: str) -> SessionRecord:
        entry = self._entry(identifier)
        if entry.record.state is not SessionState.ACTIVE:
            raise SessionError("session can pause only from ACTIVE")
        self._set_state(
            entry, SessionState.PAUSED, "session.paused", trace_id, reason
        )
        self._run_hooks(
            (entry.hooks.cancel_cancellable, entry.hooks.suspend_subscriptions)
        )
        return entry.record

    def resume(self, identifier: str, trace_id: str, reason: str = "") -> SessionRecord:
        entry = self._entry(identifier)
        if entry.record.state is not SessionState.PAUSED:
            raise SessionError("session can resume only from PAUSED")
        self._set_state(
            entry, SessionState.ACTIVE, "session.resumed", trace_id, reason
        )
        return entry.record

    def quarantine(
        self,
        identifier: str,
        trace_id: str,
        reason: str,
    ) -> SessionRecord:
        entry = self._entry(identifier)
        if entry.record.state not in {SessionState.ACTIVE, SessionState.PAUSED}:
            raise SessionError("session can quarantine only from ACTIVE or PAUSED")
        entry.token = None
        entry.record = replace(entry.record, token_expires_ms=None)
        self._set_state(
            entry,
            SessionState.QUARANTINED,
            "session.quarantined",
            trace_id,
            reason,
        )
        self._run_hooks((entry.hooks.cancel_all, entry.hooks.drop_subscriptions))
        return entry.record

    def _remove(self, identifier: str) -> _SessionEntry:
        entry = self._entries.pop(identifier)
        self._order.remove(identifier)
        self._scheduler.cancel(entry.timer_id)
        entry.timer_id = 0
        entry.token = None
        self._erase_admission_authority(identifier)
        return entry

    def _finish_disconnected(
        self,
        identifier: str,
        trace_id: str,
        reason: str,
        event_type: str,
    ) -> SessionRecord:
        entry = self._entry(identifier)
        entry.token = None
        entry.record = replace(entry.record, token_expires_ms=None)
        self._set_state(
            entry,
            SessionState.DISCONNECTED,
            event_type,
            trace_id,
            reason,
        )
        final_record = entry.record
        removed = self._remove(identifier)
        errors: list[BaseException] = []
        callbacks = (
            removed.hooks.cancel_all,
            removed.hooks.drop_subscriptions,
            removed.hooks.release_transport,
            removed.hooks.flush_audit,
        )
        for callback in callbacks:
            if callback is not None:
                try:
                    callback()
                except BaseException as error:
                    errors.append(error)
        if self._approvals is not None:
            try:
                self._approvals.withdraw_session(identifier)
            except BaseException as error:
                errors.append(error)
        if errors:
            raise SessionCleanupError(tuple(errors))
        return final_record

    def reject(self, identifier: str, trace_id: str, reason: str) -> SessionRecord:
        entry = self._entry(identifier)
        if entry.record.state not in {
            SessionState.CONNECTING,
            SessionState.NEGOTIATING,
        }:
            raise SessionError("session can reject only before ACTIVE")
        return self._finish_disconnected(
            identifier, trace_id, reason, "session.rejected"
        )

    def disconnect(
        self,
        identifier: str,
        trace_id: str,
        reason: str,
    ) -> SessionRecord:
        entry = self._entry(identifier)
        if entry.record.state not in {
            SessionState.ACTIVE,
            SessionState.PAUSED,
            SessionState.QUARANTINED,
        }:
            raise SessionError("active session cannot disconnect from this state")
        return self._finish_disconnected(
            identifier, trace_id, reason, "session.disconnected"
        )

    def _timeout(self, identifier: str) -> None:
        entry = self._entries.get(identifier)
        if entry is None:
            return
        if entry.record.state is SessionState.CONNECTING:
            self.reject(identifier, f"session-timeout:{identifier}", "connect timeout")
        elif entry.record.state is SessionState.NEGOTIATING:
            self.reject(
                identifier,
                f"session-timeout:{identifier}",
                "negotiation timeout",
            )

    def grant(self, identifier: str, grant: CapabilityGrant) -> SessionRecord:
        entry = self._entry(identifier)
        if entry.record.state not in {
            SessionState.NEGOTIATING,
            SessionState.ACTIVE,
            SessionState.PAUSED,
        }:
            raise SessionError("session grants cannot change in this state")
        self._validate_grant(grant)
        selected = {
            (item.identifier, item.qualifier): item for item in entry.record.grants
        }
        selected[(grant.identifier, grant.qualifier)] = grant
        entry.record = replace(
            entry.record,
            grants=tuple(
                sorted(
                    selected.values(),
                    key=lambda item: (item.identifier.value, item.qualifier),
                )
            ),
            updated_ms=self._scheduler.now_ms,
        )
        self._publish_admission_authority(entry)
        return entry.record

    def revoke(
        self,
        identifier: str,
        grant_id: GrantId,
        qualifier: str | None = None,
    ) -> bool:
        if not isinstance(grant_id, GrantId):
            raise TypeError("capability grant id must be a GrantId")
        if qualifier is not None:
            _bounded_text(
                qualifier,
                "grant qualifier",
                MAX_GRANT_QUALIFIER_CHARACTERS,
            )
        entry = self._entry(identifier)
        selected = tuple(
            grant
            for grant in entry.record.grants
            if grant.identifier is not grant_id
            or (qualifier is not None and grant.qualifier != qualifier)
        )
        if len(selected) == len(entry.record.grants):
            return False
        entry.record = replace(
            entry.record,
            grants=selected,
            updated_ms=self._scheduler.now_ms,
        )
        self._publish_admission_authority(entry)
        return True

    def authorize(
        self,
        identifier: str,
        token: str | None,
        grant_id: GrantId,
        resource: str,
    ) -> AuthorizationResult:
        if not isinstance(grant_id, GrantId):
            raise TypeError("capability grant id must be a GrantId")
        entry = self._entries.get(identifier)
        if entry is None or entry.record.state is not SessionState.ACTIVE:
            return AuthorizationResult.SESSION_NOT_ACTIVE
        if token is None or token != entry.token:
            return AuthorizationResult.TOKEN_INVALID
        expires_ms = entry.record.token_expires_ms
        if expires_ms is None or self._scheduler.now_ms >= expires_ms:
            entry.token = None
            entry.record = replace(entry.record, token_expires_ms=None)
            self._publish_admission_authority(entry)
            return AuthorizationResult.TOKEN_EXPIRED
        grants = tuple(
            candidate
            for candidate in entry.record.grants
            if candidate.identifier is grant_id
        )
        if not grants:
            return AuthorizationResult.DENIED
        return (
            AuthorizationResult.GRANTED
            if any(grant.matches(resource) for grant in grants)
            else AuthorizationResult.OUT_OF_SCOPE
        )

    def authorize_for_admission(
        self,
        identifier: str,
        token: str | None,
        grant_id: GrantId,
        resource: str,
        now_ms: int,
    ) -> AuthorizationResult:
        if not isinstance(grant_id, GrantId):
            raise TypeError("capability grant id must be a GrantId")
        with self._admission_lock:
            selected = self._admission_authorities.get(identifier)
            if selected is None or selected[0].state is not SessionState.ACTIVE:
                return AuthorizationResult.SESSION_NOT_ACTIVE
            record, expected_token = selected
            if token is None or token != expected_token:
                return AuthorizationResult.TOKEN_INVALID
            if record.token_expires_ms is None or now_ms >= record.token_expires_ms:
                return AuthorizationResult.TOKEN_EXPIRED
            grants = tuple(
                candidate
                for candidate in record.grants
                if candidate.identifier is grant_id
            )
            if not grants:
                return AuthorizationResult.DENIED
            return (
                AuthorizationResult.GRANTED
                if any(grant.matches(resource) for grant in grants)
                else AuthorizationResult.OUT_OF_SCOPE
            )

    def address_visible(self, identifier: str, address: str) -> bool:
        entry = self._entries.get(identifier)
        if entry is None or entry.record.state is not SessionState.ACTIVE:
            return False
        try:
            parsed = parse_address(address)
            if canonicalize_address(address) != address or (
                f"avui://app/{encode_segment(parsed.app)}" != self._app_address
            ):
                return False
        except (AddressError, TypeError):
            return False
        object_class = parsed.object_class
        if object_class in {"app", "view", "overlay"}:
            return True
        if object_class == "session":
            return bool(parsed.chain and parsed.chain[-1][1] == identifier)
        required = {
            "semantree": GrantId.TREE_READ,
            "widget": GrantId.STATE_READ,
            "provider": GrantId.STATE_READ,
            "model": GrantId.STATE_READ,
            "binding": GrantId.STATE_READ,
            "selection": GrantId.STATE_READ,
            "tag": GrantId.STATE_READ,
            "diagnostic": GrantId.STATE_READ,
            "command": GrantId.COMMAND_INVOKE,
            "snapshot": GrantId.DATA_EXPORT,
            "approval": GrantId.APPROVAL_MANAGE,
        }.get(object_class)
        if required is None:
            return False
        resource = address
        if object_class == "approval":
            if self._approvals is None or not parsed.chain:
                return False
            approval = self._approvals.find(parsed.chain[-1][1])
            if approval is None:
                return False
            resource = approval.request.capability
        return any(
            candidate.identifier is required and candidate.matches(resource)
            for candidate in entry.record.grants
        )

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        errors: list[BaseException] = []
        for identifier in tuple(self._order):
            entry = self._entries.get(identifier)
            if entry is None:
                continue
            try:
                if entry.record.state in {
                    SessionState.CONNECTING,
                    SessionState.NEGOTIATING,
                }:
                    self.reject(
                        identifier,
                        f"session-close:{identifier}",
                        "application shutdown",
                    )
                else:
                    self.disconnect(
                        identifier,
                        f"session-close:{identifier}",
                        "application shutdown",
                    )
            except BaseException as error:
                errors.append(error)
        for entry in self._entries.values():
            self._scheduler.cancel(entry.timer_id)
        self._entries.clear()
        self._order.clear()
        with self._admission_lock:
            self._admission_authorities.clear()
        self._event_sink = None
        self._approvals = None
        self._audit = None
        if errors:
            raise SessionCleanupError(tuple(errors))

    def __enter__(self) -> SessionRegistry:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()
