"""Neutral adapter-host seam: application-scoped adapter lifecycle, bounded
sessions, and per-request rechecked submission into the neutral dispatcher
(AVUI-CTL-008…018/021…024 foundations).

This module exposes — never duplicates — the neutral control owners: the
envelope codec, operation catalog, resolver, dispatcher, sessions, grants,
policy, approval, audit, subscriptions, and cancellation all stay with their
existing implementations. MCP/AHP adapters implement ControlAdapter and
receive an AdapterSessionApi at start; that handle is the only authority an
adapter obtains, and every request through it re-enters the ordinary
envelope → dispatcher → queue → writer path.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from threading import Lock
from typing import Final, Protocol

from avui.core import AddressError, canonicalize_address, encode_segment, parse_address
from avui.errors import ProtocolError
from avui.runtime import Lane, Message, RuntimeQueue, Scheduler

from .approval import ApprovalRegistry
from .audit import INTERNAL_AUDIT_IDENTITY, AuditClientIdentity, AuditEntry, AuditLog
from .capabilities import DEFAULT_MAX_ENVELOPE_BYTES
from .dispatcher import (
    ControlCompletion,
    ControlDispatcher,
    ControlOutcome,
    StructuredControlError,
)
from .envelope import ControlEnvelope, ControlErrorCode, decode_control_envelope
from .session import (
    DEFAULT_CAPABILITY_TOKEN_TTL_MS,
    MAX_CONTROL_SESSIONS,
    CapabilityGrant,
    ClientIdentity,
    SessionActivation,
    SessionAdapter,
    SessionCleanupError,
    SessionCleanupHooks,
    SessionError,
    SessionRecord,
    SessionRegistry,
    SessionState,
)

DEFAULT_MAX_ADAPTER_SESSIONS: Final = 4
DEFAULT_MAX_ADAPTER_SUBSCRIPTIONS: Final = 16
DEFAULT_ADAPTER_REQUEST_WINDOW_LIMIT: Final = 64
DEFAULT_ADAPTER_REQUEST_WINDOW_MS: Final = 1_000
MAX_ADAPTER_LIFECYCLE_RECORDS: Final = 256

_MAX_DISPATCHER_SUBSCRIPTIONS: Final = 64


class AdapterHostError(ProtocolError):
    """An adapter-host declaration or lifecycle transition is invalid."""


def _bounded_text(value: str, field: str, maximum: int, *, empty: bool = False) -> None:
    if (
        not isinstance(value, str)
        or (not empty and not value)
        or "\x00" in value
        or len(value) > maximum
    ):
        raise AdapterHostError(f"{field} must be bounded valid text")


def _seam_error(
    code: ControlErrorCode,
    category: str,
    retryable: bool,
    message: str,
    context: dict[str, object] | None = None,
) -> StructuredControlError:
    return StructuredControlError(code, category, retryable, message, context)


@dataclass(frozen=True, slots=True)
class AdapterDescriptor:
    """Explicit adapter identity declared at registration.

    `origin` names the transport origin stance (for example "same-user" or a
    remote endpoint label); it is displayed to operators and recorded on
    lifecycle records.
    """

    name: str
    version: str
    session_adapter: SessionAdapter
    origin: str

    def __post_init__(self) -> None:
        _bounded_text(self.name, "adapter name", 64)
        if self.name in {"internal", "host"}:
            raise AdapterHostError("adapter name is reserved")
        _bounded_text(self.version, "adapter version", 128)
        if not isinstance(self.session_adapter, SessionAdapter):
            raise TypeError("session adapter must be a SessionAdapter")
        _bounded_text(self.origin, "adapter origin", 256)

    def to_json(self) -> dict[str, object]:
        return {
            "name": self.name,
            "version": self.version,
            "sessionAdapter": self.session_adapter.value,
            "origin": self.origin,
        }


@dataclass(frozen=True, slots=True)
class AdapterHostLimits:
    max_sessions_per_adapter: int = DEFAULT_MAX_ADAPTER_SESSIONS
    max_envelope_bytes: int = DEFAULT_MAX_ENVELOPE_BYTES
    max_subscriptions_per_session: int = DEFAULT_MAX_ADAPTER_SUBSCRIPTIONS
    max_requests_per_window: int = DEFAULT_ADAPTER_REQUEST_WINDOW_LIMIT
    request_window_ms: int = DEFAULT_ADAPTER_REQUEST_WINDOW_MS

    def __post_init__(self) -> None:
        if (
            type(self.max_sessions_per_adapter) is not int
            or not 1 <= self.max_sessions_per_adapter <= MAX_CONTROL_SESSIONS
        ):
            raise AdapterHostError(
                "max sessions per adapter must be within control-session bounds"
            )
        if (
            type(self.max_envelope_bytes) is not int
            or not 1_024 <= self.max_envelope_bytes <= DEFAULT_MAX_ENVELOPE_BYTES
        ):
            raise AdapterHostError(
                "max envelope bytes must be within the envelope byte ceiling"
            )
        if (
            type(self.max_subscriptions_per_session) is not int
            or not 1 <= self.max_subscriptions_per_session <= _MAX_DISPATCHER_SUBSCRIPTIONS
        ):
            raise AdapterHostError(
                "max subscriptions per session must stay within dispatcher bounds"
            )
        if (
            type(self.max_requests_per_window) is not int
            or not 1 <= self.max_requests_per_window <= 10_000
            or type(self.request_window_ms) is not int
            or not 1 <= self.request_window_ms <= 60_000
        ):
            raise AdapterHostError("request rate window must be bounded")


@dataclass(frozen=True, slots=True)
class AdapterSessionView:
    """One row of the per-session oversight projection (AVUI-CTL-024)."""

    identifier: str
    state: SessionState
    active_subscriptions: int
    requests_in_window: int

    def to_json(self) -> dict[str, object]:
        return {
            "identifier": self.identifier,
            "state": self.state.value,
            "activeSubscriptions": self.active_subscriptions,
            "requestsInWindow": self.requests_in_window,
        }


@dataclass(frozen=True, slots=True)
class AdapterHostSnapshot:
    """Oversight snapshot for one registered adapter."""

    descriptor: AdapterDescriptor
    enabled: bool
    running: bool
    enabled_by: str
    sessions: tuple[AdapterSessionView, ...]

    def to_json(self) -> dict[str, object]:
        return {
            "descriptor": self.descriptor.to_json(),
            "enabled": self.enabled,
            "running": self.running,
            "enabledBy": self.enabled_by,
            "sessions": [view.to_json() for view in self.sessions],
        }


@dataclass(frozen=True, slots=True)
class AdapterLifecycleRecord:
    """One adapter lifecycle transition recorded by the host.

    Runtime events and audit records use closed taxonomies (Table 5.9,
    Schema 11.2) that have no adapter-lifecycle vocabulary yet, so the host
    keeps this bounded in-memory log for oversight; session-level transitions
    remain audited through the ordinary session FSM records.
    """

    event: str
    descriptor: AdapterDescriptor
    enabled_by: str
    reason: str
    sequence: int

    def to_json(self) -> dict[str, object]:
        return {
            "event": self.event,
            "descriptor": self.descriptor.to_json(),
            "enabledBy": self.enabled_by,
            "reason": self.reason,
            "sequence": self.sequence,
        }


class ControlAdapter(Protocol):
    """Implemented by protocol adapters (MCP, AHP, …).

    The host calls start() only after explicit author/user enablement, and
    stop() on disable, host stop, or application shutdown; stop() must
    tolerate repeated invocation.
    """

    def descriptor(self) -> AdapterDescriptor: ...

    def start(self, api: AdapterSessionApi) -> None: ...

    def stop(self) -> None: ...


@dataclass(slots=True)
class _SessionTrack:
    """Per-session request/subscription accounting.

    Watches are counted from submission until their terminal (failure)
    outcome; one-shot operations release their cancellation token on first
    completion. All watch streams in the neutral dispatcher terminate with a
    failure outcome (expiry, cancellation, authorization loss, or denial), so
    terminal detection is uniform.
    """

    identifier: str
    window_start_ms: int = -1
    window_requests: int = 0
    active_subscriptions: int = 0
    quarantine_posted: bool = False
    cancellation_tokens: dict[str, bool] = field(default_factory=dict)


@dataclass(slots=True)
class _Admission:
    descriptor: AdapterDescriptor
    enabled: bool
    running: bool


class _AdapterHostShared:
    """Admission-side mirror readable from adapter transport threads.

    `host` is cleared by AdapterHost.close(), after which api handles fail
    closed.
    """

    def __init__(self, host: AdapterHost) -> None:
        self.host: AdapterHost | None = host
        self.lock = Lock()
        self.adapters: dict[str, _Admission] = {}
        self.tracks: dict[str, dict[str, _SessionTrack]] = {}


class AdapterSessionApi:
    """The application-scoped authority an adapter holds while running.

    Session lifecycle delegates to SessionRegistry (state-attached cleanup
    hooks, pending-approval withdrawal, FSM audit); submit() rechecks
    enablement, session ownership/activity, rate/size/subscription bounds,
    and same-application targeting before forwarding to the central-queue
    dispatcher. Lifecycle methods run on the application writer thread;
    submit()/decode()/find_session()/running()/descriptor() are
    admission-safe.
    """

    def __init__(self, state: _AdapterHostShared, adapter_name: str) -> None:
        self._state = state
        self._adapter_name = adapter_name

    def descriptor(self) -> AdapterDescriptor:
        with self._state.lock:
            admission = self._state.adapters.get(self._adapter_name)
            if self._state.host is None or admission is None:
                raise AdapterHostError("adapter is no longer registered")
            return admission.descriptor

    def running(self) -> bool:
        with self._state.lock:
            admission = self._state.adapters.get(self._adapter_name)
            return (
                self._state.host is not None
                and admission is not None
                and admission.enabled
                and admission.running
            )

    def _require_running(self) -> AdapterHost:
        with self._state.lock:
            host = self._state.host
            admission = self._state.adapters.get(self._adapter_name)
            if host is None or host.closed:
                raise AdapterHostError("adapter host is closed")
            if admission is None or not admission.enabled or not admission.running:
                raise AdapterHostError(
                    f"adapter '{self._adapter_name}' is not enabled and running"
                )
            return host

    def connect(
        self,
        identifier: str,
        identity: ClientIdentity,
        trace_id: str,
        hooks: SessionCleanupHooks | None = None,
    ) -> SessionRecord:
        host = self._require_running()
        return host._api_connect(
            self._adapter_name, identifier, identity, trace_id, hooks
        )

    def authenticate(
        self,
        identifier: str,
        trace_id: str,
        identity: ClientIdentity | None = None,
    ) -> SessionRecord:
        host = self._require_running()
        return host.sessions.authenticate(identifier, trace_id, identity=identity)

    def activate(
        self,
        identifier: str,
        negotiated_versions: tuple[str, ...],
        grants: tuple[CapabilityGrant, ...],
        trace_id: str,
        token_ttl_ms: int = DEFAULT_CAPABILITY_TOKEN_TTL_MS,
    ) -> SessionActivation:
        host = self._require_running()
        return host.sessions.activate(
            identifier, negotiated_versions, grants, trace_id,
            token_ttl_ms=token_ttl_ms,
        )

    def pause(self, identifier: str, trace_id: str, reason: str) -> SessionRecord:
        host = self._require_running()
        return host.sessions.pause(identifier, trace_id, reason)

    def resume(self, identifier: str, trace_id: str, reason: str = "") -> SessionRecord:
        host = self._require_running()
        return host.sessions.resume(identifier, trace_id, reason)

    def quarantine(self, identifier: str, trace_id: str, reason: str) -> SessionRecord:
        host = self._require_running()
        # The quarantine transition runs the session's cancel_all and
        # drop_subscriptions cleanup, which cancels this session's tracked
        # dispatcher operations before the accounting row is dropped.
        record = host.sessions.quarantine(identifier, trace_id, reason)
        host._api_forget_session(self._adapter_name, identifier)
        return record

    def disconnect(self, identifier: str, trace_id: str, reason: str) -> SessionRecord:
        host = self._require_running()
        record = host.sessions.disconnect(identifier, trace_id, reason)
        host._api_forget_session(self._adapter_name, identifier)
        return record

    def transport_lost(
        self, identifier: str, trace_id: str, reason: str
    ) -> SessionRecord:
        """Transport loss converges on the exact disconnect path (AVUI-CTL-014)."""
        return self.disconnect(identifier, trace_id, reason)

    def decode(self, payload: str) -> ControlEnvelope:
        """Bounded decode through the shared envelope codec."""
        with self._state.lock:
            host = self._state.host
            max_bytes = (
                DEFAULT_MAX_ENVELOPE_BYTES
                if host is None
                else host.limits.max_envelope_bytes
            )
        return decode_control_envelope(payload, max_bytes=max_bytes)

    def submit(self, envelope: ControlEnvelope, completion: ControlCompletion) -> bool:
        """Per-request rechecked submission.

        False means dispatcher backpressure; seam-level rejections deliver a
        terminal failure outcome and return True.
        """
        if not isinstance(envelope, ControlEnvelope):
            raise TypeError("adapter submit requires a ControlEnvelope")
        if not callable(completion):
            raise TypeError("control completion must be callable")
        state = self._state
        with state.lock:
            host = state.host
            admission = state.adapters.get(self._adapter_name)
            if host is None or host.closed or admission is None:
                completion(
                    ControlOutcome(
                        envelope.id,
                        envelope.trace_id,
                        error=_seam_error(
                            ControlErrorCode.SESSION_NOT_ACTIVE,
                            "capability",
                            True,
                            "adapter host is closed",
                        ),
                    )
                )
                return True
            if not admission.enabled or not admission.running:
                _audit_rejection(
                    host,
                    admission.descriptor,
                    envelope,
                    None,
                    ControlErrorCode.SESSION_NOT_ACTIVE,
                    "adapter is not enabled and running",
                )
                completion(
                    ControlOutcome(
                        envelope.id,
                        envelope.trace_id,
                        error=_seam_error(
                            ControlErrorCode.SESSION_NOT_ACTIVE,
                            "capability",
                            True,
                            "adapter is not enabled and running",
                        ),
                    )
                )
                return True

            # Session ownership: the envelope must name a session this adapter
            # opened through this api, and the neutral registry must still
            # hold it.
            session_id = envelope.session_id
            adapter_tracks = state.tracks.get(self._adapter_name)
            track = (
                None
                if session_id is None or adapter_tracks is None
                else adapter_tracks.get(session_id)
            )
            record = (
                None
                if session_id is None
                else host.sessions.find_for_admission(session_id)
            )
            if (
                session_id is None
                or track is None
                or record is None
                or record.adapter is not admission.descriptor.session_adapter
            ):
                if session_id is not None and track is not None and record is None:
                    # The session disappeared outside this api; drop the row.
                    assert adapter_tracks is not None
                    adapter_tracks.pop(session_id, None)
                _audit_rejection(
                    host,
                    admission.descriptor,
                    envelope,
                    None,
                    ControlErrorCode.SESSION_NOT_ACTIVE,
                    "session is not owned by this adapter or is gone",
                )
                completion(
                    ControlOutcome(
                        envelope.id,
                        envelope.trace_id,
                        error=_seam_error(
                            ControlErrorCode.SESSION_NOT_ACTIVE,
                            "capability",
                            True,
                            "control session is not active",
                            {"sessionId": session_id or ""},
                        ),
                    )
                )
                return True
            if record.state is not SessionState.ACTIVE:
                _audit_rejection(
                    host,
                    admission.descriptor,
                    envelope,
                    record,
                    ControlErrorCode.SESSION_NOT_ACTIVE,
                    "control session is not active",
                )
                completion(
                    ControlOutcome(
                        envelope.id,
                        envelope.trace_id,
                        error=_seam_error(
                            ControlErrorCode.SESSION_NOT_ACTIVE,
                            "capability",
                            True,
                            "control session is not active",
                            {"sessionId": session_id},
                        ),
                    )
                )
                return True

            # No cross-application resolution absent an explicit broker
            # (AVUI-CTL-010): targets must be canonical addresses inside the
            # hosting application.
            if not _same_application(host.app_address, envelope.target):
                _audit_rejection(
                    host,
                    admission.descriptor,
                    envelope,
                    record,
                    ControlErrorCode.ADDRESS_UNRESOLVABLE,
                    "control target is outside the hosting application",
                )
                completion(
                    ControlOutcome(
                        envelope.id,
                        envelope.trace_id,
                        error=_seam_error(
                            ControlErrorCode.ADDRESS_UNRESOLVABLE,
                            "protocol",
                            False,
                            "control target is outside the hosting application",
                            {"target": envelope.target},
                        ),
                    )
                )
                return True

            # Rate bound: sustained overflow quarantines the session through
            # the ordinary central-queue path.
            limits = host.limits
            now_ms = host.scheduler_now_ms
            if (
                track.window_start_ms < 0
                or now_ms - track.window_start_ms >= limits.request_window_ms
            ):
                track.window_start_ms = now_ms
                track.window_requests = 0
                track.quarantine_posted = False
            if track.window_requests >= limits.max_requests_per_window:
                post_quarantine = not track.quarantine_posted
                track.quarantine_posted = True
                if post_quarantine:
                    host._post_rate_limit_quarantine(
                        state, self._adapter_name, session_id, envelope.trace_id
                    )
                _audit_rejection(
                    host,
                    admission.descriptor,
                    envelope,
                    record,
                    ControlErrorCode.SESSION_NOT_ACTIVE,
                    "request rate limit exceeded; session quarantined",
                )
                completion(
                    ControlOutcome(
                        envelope.id,
                        envelope.trace_id,
                        error=_seam_error(
                            ControlErrorCode.SESSION_NOT_ACTIVE,
                            "capability",
                            False,
                            "request rate limit exceeded; session quarantined",
                            {"sessionId": session_id},
                        ),
                    )
                )
                return True
            track.window_requests += 1

            # Subscription bound (tighter than, and never replacing, the
            # dispatcher's own per-session bound).
            is_watch = envelope.method == "watch"
            if is_watch and (
                track.active_subscriptions >= limits.max_subscriptions_per_session
            ):
                _audit_rejection(
                    host,
                    admission.descriptor,
                    envelope,
                    record,
                    ControlErrorCode.VALIDATION_FAILED,
                    "session watch-subscription bound is full",
                )
                completion(
                    ControlOutcome(
                        envelope.id,
                        envelope.trace_id,
                        error=_seam_error(
                            ControlErrorCode.VALIDATION_FAILED,
                            "protocol",
                            True,
                            "session watch-subscription bound is full",
                            {
                                "maxSubscriptionsPerSession": (
                                    limits.max_subscriptions_per_session
                                )
                            },
                        ),
                    )
                )
                return True

            cancellation = envelope.cancellation_token
            if is_watch:
                track.active_subscriptions += 1
            if cancellation is not None:
                track.cancellation_tokens[cancellation] = is_watch

        # The wrapper releases seam accounting exactly once per operation: on
        # the first completion of a one-shot operation, or on the terminal
        # (failure) outcome of a watch stream.
        adapter_name = self._adapter_name
        session_key = session_id

        def wrapped(outcome: ControlOutcome) -> None:
            if not is_watch or not outcome.ok:
                with state.lock:
                    session_track = state.tracks.get(adapter_name, {}).get(session_key)
                    if session_track is not None:
                        if is_watch and session_track.active_subscriptions > 0:
                            session_track.active_subscriptions -= 1
                        if cancellation is not None:
                            session_track.cancellation_tokens.pop(cancellation, None)
            completion(outcome)

        try:
            accepted = host.dispatcher.submit(envelope, wrapped)
        except BaseException:
            with state.lock:
                if is_watch and track.active_subscriptions > 0:
                    track.active_subscriptions -= 1
                if cancellation is not None:
                    track.cancellation_tokens.pop(cancellation, None)
            raise
        if not accepted:
            with state.lock:
                if is_watch and track.active_subscriptions > 0:
                    track.active_subscriptions -= 1
                if cancellation is not None:
                    track.cancellation_tokens.pop(cancellation, None)
        return accepted

    def find_session(self, identifier: str) -> SessionRecord | None:
        with self._state.lock:
            host = self._state.host
            if host is None or host.closed:
                return None
            track = self._state.tracks.get(self._adapter_name, {}).get(identifier)
            if track is None:
                return None
            return host.sessions.find_for_admission(identifier)


def _same_application(app_address: str, target: str) -> bool:
    try:
        if canonicalize_address(target) != target:
            return False
        parsed = parse_address(target)
    except (AddressError, TypeError, ValueError):
        return False
    return f"avui://app/{encode_segment(parsed.app)}" == app_address


def _audit_rejection(
    host: AdapterHost,
    descriptor: AdapterDescriptor,
    envelope: ControlEnvelope,
    session: SessionRecord | None,
    code: ControlErrorCode,
    message: str,
) -> None:
    audit = host.audit
    if audit is None:
        return
    target: str | None = None
    try:
        if (
            envelope.target
            and envelope.target.startswith("avui://app/")
            and canonicalize_address(envelope.target) == envelope.target
        ):
            target = envelope.target
    except (AddressError, TypeError, ValueError):
        target = None
    identity = (
        INTERNAL_AUDIT_IDENTITY
        if session is None
        else AuditClientIdentity(
            session.identity.name,
            session.identity.version,
            session.identity.transport,
            session.identity.origin,
        )
    )
    audit.append(
        AuditEntry(
            envelope.session_id or "",
            descriptor.session_adapter.value,
            identity,
            envelope.trace_id,
            "operation.result",
            "denied",
            {"reason": message, "adapter": descriptor.name},
            operation=envelope.method,
            target=target,
            error_code=code.value,
        )
    )


@dataclass(slots=True)
class _AdapterEntry:
    adapter: ControlAdapter
    descriptor: AdapterDescriptor
    enabled: bool = False
    running: bool = False
    enabled_by: str = ""
    session_order: list[str] = field(default_factory=list)


class AdapterHost:
    """Application-scoped registry and lifecycle owner for control adapters."""

    def __init__(
        self,
        app_address: str,
        queue: RuntimeQueue,
        scheduler: Scheduler,
        sessions: SessionRegistry,
        approvals: ApprovalRegistry,
        dispatcher: ControlDispatcher,
        *,
        audit: AuditLog | None = None,
        limits: AdapterHostLimits | None = None,
    ) -> None:
        _bounded_text(app_address, "application address", 4_096)
        try:
            parsed = parse_address(app_address)
            if canonicalize_address(app_address) != app_address or parsed.chain:
                raise AdapterHostError(
                    "application address must be a canonical application address"
                )
        except (AddressError, TypeError) as error:
            if isinstance(error, AdapterHostError):
                raise
            raise AdapterHostError(
                "application address must be a canonical application address"
            ) from error
        if not isinstance(queue, RuntimeQueue):
            raise TypeError("adapter host requires a RuntimeQueue")
        if not isinstance(scheduler, Scheduler):
            raise TypeError("adapter host requires a Scheduler")
        if not isinstance(sessions, SessionRegistry):
            raise TypeError("adapter host requires a SessionRegistry")
        if not isinstance(approvals, ApprovalRegistry):
            raise TypeError("adapter host requires an ApprovalRegistry")
        if not isinstance(dispatcher, ControlDispatcher):
            raise TypeError("adapter host requires a ControlDispatcher")
        if audit is not None and not isinstance(audit, AuditLog):
            raise TypeError("adapter host audit must be an AuditLog")
        selected_limits = limits or AdapterHostLimits()
        if not isinstance(selected_limits, AdapterHostLimits):
            raise TypeError("adapter host limits must be AdapterHostLimits")
        self._app_address = app_address
        self._queue = queue
        self._scheduler = scheduler
        self._sessions = sessions
        self._approvals = approvals
        self._dispatcher = dispatcher
        self._audit = audit
        self._limits = selected_limits
        self._order: list[str] = []
        self._entries: dict[str, _AdapterEntry] = {}
        self._lifecycle: list[AdapterLifecycleRecord] = []
        self._next_lifecycle_sequence = 0
        self._closed = False
        self._shared = _AdapterHostShared(self)

    @property
    def app_address(self) -> str:
        return self._app_address

    @property
    def limits(self) -> AdapterHostLimits:
        return self._limits

    @property
    def sessions(self) -> SessionRegistry:
        return self._sessions

    @property
    def approvals(self) -> ApprovalRegistry:
        return self._approvals

    @property
    def dispatcher(self) -> ControlDispatcher:
        return self._dispatcher

    @property
    def audit(self) -> AuditLog | None:
        return self._audit

    @property
    def scheduler_now_ms(self) -> int:
        return self._scheduler.now_ms

    @property
    def closed(self) -> bool:
        return self._closed

    def _entry(self, name: str) -> _AdapterEntry:
        selected = self._entries.get(name)
        if selected is None:
            raise AdapterHostError("adapter is not registered")
        return selected

    def _record_lifecycle(
        self, selected: _AdapterEntry, event: str, reason: str
    ) -> None:
        _bounded_text(reason, "adapter lifecycle reason", 1_024, empty=True)
        if len(self._lifecycle) >= MAX_ADAPTER_LIFECYCLE_RECORDS:
            self._lifecycle.pop(0)
        self._next_lifecycle_sequence += 1
        self._lifecycle.append(
            AdapterLifecycleRecord(
                event,
                selected.descriptor,
                selected.enabled_by,
                reason,
                self._next_lifecycle_sequence,
            )
        )

    def _publish_admission(self, selected: _AdapterEntry) -> None:
        with self._shared.lock:
            self._shared.adapters[selected.descriptor.name] = _Admission(
                selected.descriptor, selected.enabled, selected.running
            )

    def register_adapter(self, adapter: ControlAdapter) -> None:
        """Registration is application-scoped and always starts disabled."""
        if self._closed:
            raise AdapterHostError("adapter host is closed")
        if adapter is None:
            raise AdapterHostError("adapter must not be None")
        descriptor = adapter.descriptor()
        if not isinstance(descriptor, AdapterDescriptor):
            raise TypeError("adapter descriptor must be an AdapterDescriptor")
        if descriptor.name in self._entries:
            raise AdapterHostError(
                f"adapter '{descriptor.name}' is already registered"
            )
        selected = _AdapterEntry(adapter, descriptor)
        self._entries[descriptor.name] = selected
        self._order.append(descriptor.name)
        self._publish_admission(selected)
        self._record_lifecycle(selected, "registered", "")

    def set_enabled(self, name: str, enabled: bool, enabled_by: str = "") -> None:
        if self._closed:
            raise AdapterHostError("adapter host is closed")
        if type(enabled) is not bool:
            raise TypeError("adapter enablement must be a boolean")
        _bounded_text(enabled_by, "enablement source", 64, empty=not enabled)
        selected = self._entry(name)
        if not enabled:
            if selected.running:
                self.stop(name)
            selected.enabled = False
            selected.enabled_by = ""
            self._publish_admission(selected)
            self._record_lifecycle(selected, "disabled", "")
            return
        selected.enabled = True
        selected.enabled_by = enabled_by
        self._publish_admission(selected)
        self._record_lifecycle(selected, "enabled", "")

    def is_enabled(self, name: str) -> bool:
        selected = self._entries.get(name)
        return selected is not None and selected.enabled

    def is_running(self, name: str) -> bool:
        selected = self._entries.get(name)
        return selected is not None and selected.running

    def start(self, name: str) -> None:
        if self._closed:
            raise AdapterHostError("adapter host is closed")
        selected = self._entry(name)
        if selected.running:
            return
        if not selected.enabled:
            raise AdapterHostError(
                f"adapter '{selected.descriptor.name}' must be explicitly "
                "enabled before start"
            )
        selected.running = True
        self._publish_admission(selected)
        self._record_lifecycle(selected, "started", "")
        api = AdapterSessionApi(self._shared, selected.descriptor.name)
        try:
            selected.adapter.start(api)
        except BaseException:
            selected.running = False
            try:
                self._teardown_sessions(selected, "adapter start failed")
            except BaseException:
                pass
            self._publish_admission(selected)
            self._record_lifecycle(selected, "stopped", "adapter start failed")
            raise

    def stop(self, name: str) -> None:
        """Idempotent: disconnects the adapter's sessions through the ordinary
        session teardown path, then invokes the adapter's stop()."""
        selected = self._entry(name)
        if not selected.running:
            return
        # Mark not-running first so a reentrant stop/close during teardown or
        # the adapter's own stop() is a no-op.
        selected.running = False
        self._publish_admission(selected)
        self._teardown_sessions(selected, "adapter stopped")
        self._record_lifecycle(selected, "stopped", "")
        selected.adapter.stop()

    def descriptor(self, name: str) -> AdapterDescriptor | None:
        selected = self._entries.get(name)
        return None if selected is None else selected.descriptor

    def adapter_names(self) -> tuple[str, ...]:
        return tuple(self._order)

    def snapshot(self, name: str) -> AdapterHostSnapshot:
        selected = self._entry(name)
        with self._shared.lock:
            tracks = self._shared.tracks.get(selected.descriptor.name, {})
            views = []
            for identifier in selected.session_order:
                record = self._sessions.find_for_admission(identifier)
                track = tracks.get(identifier)
                views.append(
                    AdapterSessionView(
                        identifier,
                        SessionState.DISCONNECTED if record is None else record.state,
                        0 if track is None else track.active_subscriptions,
                        0 if track is None else track.window_requests,
                    )
                )
        return AdapterHostSnapshot(
            selected.descriptor,
            selected.enabled,
            selected.running,
            selected.enabled_by,
            tuple(views),
        )

    def lifecycle_log(self) -> tuple[AdapterLifecycleRecord, ...]:
        return tuple(self._lifecycle)

    def close(self) -> None:
        """Idempotent; stops every running adapter in registration order."""
        if self._closed:
            return
        self._closed = True
        with self._shared.lock:
            self._shared.host = None
        errors: list[BaseException] = []
        for name in self._order:
            try:
                self.stop(name)
            except BaseException as error:
                errors.append(error)
        with self._shared.lock:
            self._shared.tracks.clear()
            self._shared.adapters.clear()
        self._entries.clear()
        self._order.clear()
        if errors:
            raise SessionCleanupError(tuple(errors))

    def _prune_sessions(self, selected: _AdapterEntry) -> None:
        retained = []
        for identifier in selected.session_order:
            if self._sessions.find(identifier) is not None:
                retained.append(identifier)
            else:
                self._api_forget_session(selected.descriptor.name, identifier)
        selected.session_order = retained

    def _api_forget_session(self, adapter_name: str, identifier: str) -> None:
        selected = self._entries.get(adapter_name)
        if selected is not None and identifier in selected.session_order:
            selected.session_order.remove(identifier)
        with self._shared.lock:
            tracks = self._shared.tracks.get(adapter_name)
            if tracks is not None:
                tracks.pop(identifier, None)

    def _teardown_sessions(self, selected: _AdapterEntry, reason: str) -> None:
        self._prune_sessions(selected)
        errors: list[BaseException] = []
        for identifier in tuple(selected.session_order):
            record = self._sessions.find(identifier)
            if record is None:
                continue
            try:
                if record.state in (SessionState.CONNECTING, SessionState.NEGOTIATING):
                    self._sessions.reject(
                        identifier, f"adapter-teardown:{identifier}", reason
                    )
                else:
                    self._sessions.disconnect(
                        identifier, f"adapter-teardown:{identifier}", reason
                    )
            except BaseException as error:
                errors.append(error)
        with self._shared.lock:
            self._shared.tracks.pop(selected.descriptor.name, None)
        selected.session_order.clear()
        if errors:
            raise SessionCleanupError(tuple(errors))

    def _api_connect(
        self,
        adapter_name: str,
        identifier: str,
        identity: ClientIdentity,
        trace_id: str,
        hooks: SessionCleanupHooks | None,
    ) -> SessionRecord:
        selected = self._entry(adapter_name)
        self._prune_sessions(selected)
        if len(selected.session_order) >= self._limits.max_sessions_per_adapter:
            raise AdapterHostError(
                f"adapter '{adapter_name}' session bound is full"
            )
        _bounded_text(identifier, "session identifier", 256)

        # Compose state-attached cleanup: the host cancels this session's
        # tracked dispatcher operations (subscriptions and in-flight
        # requests), then the adapter's own hooks run (transport release,
        # audit flush, …).
        provided = hooks or SessionCleanupHooks()
        if not isinstance(provided, SessionCleanupHooks):
            raise TypeError("session hooks must be SessionCleanupHooks")
        shared = self._shared
        session_key = identifier
        owner_name = adapter_name

        def cancel_matching(watches: bool) -> None:
            with shared.lock:
                host = shared.host
                session_track = shared.tracks.get(owner_name, {}).get(session_key)
                if session_track is None:
                    return
                tokens = [
                    token
                    for token, is_watch in session_track.cancellation_tokens.items()
                    if is_watch == watches
                ]
            if host is None:
                return
            for token in tokens:
                host.dispatcher.cancel(token)

        def compose(
            first: Callable[[], None] | None, second: Callable[[], None] | None
        ) -> Callable[[], None] | None:
            if first is None:
                return second
            if second is None:
                return first

            def both() -> None:
                first()
                second()

            return both

        def cancel_all_tracked() -> None:
            cancel_matching(False)
            cancel_matching(True)

        def cancel_watches() -> None:
            cancel_matching(True)

        composed = SessionCleanupHooks(
            cancel_cancellable=compose(
                lambda: cancel_matching(False), provided.cancel_cancellable
            ),
            cancel_all=compose(cancel_all_tracked, provided.cancel_all),
            suspend_subscriptions=provided.suspend_subscriptions,
            drop_subscriptions=compose(cancel_watches, provided.drop_subscriptions),
            release_transport=provided.release_transport,
            flush_audit=provided.flush_audit,
        )

        record = self._sessions.connect(
            identifier,
            selected.descriptor.session_adapter,
            identity,
            trace_id,
            composed,
        )
        with shared.lock:
            shared.tracks.setdefault(adapter_name, {})[record.identifier] = (
                _SessionTrack(record.identifier)
            )
        selected.session_order.append(record.identifier)
        return record

    def _post_rate_limit_quarantine(
        self,
        state: _AdapterHostShared,
        adapter_name: str,
        session_id: str,
        trace_id: str,
    ) -> None:
        def apply() -> None:
            with state.lock:
                host = state.host
            if host is None:
                return
            try:
                host.sessions.quarantine(
                    session_id, trace_id, "request rate limit exceeded"
                )
            except SessionError:
                # Already quarantined, disconnected, or rejected by the FSM.
                pass

        self._queue.post(Message(lane=Lane.INTERNAL, callback=apply))

    def __enter__(self) -> AdapterHost:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()
