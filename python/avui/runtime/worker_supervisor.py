"""Deterministic isolated-View worker supervision (RUN-017/020/042)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from weakref import ref

from avui.errors import LifecycleError

from .clock import Clock
from .ipc import (
    IpcDecodeError,
    IpcCodecError,
    IpcEnqueueResult,
    IpcErrorCode,
    IpcFrame,
    IpcHandshakeConfig,
    IpcMessageType,
    IpcPeerRole,
    IpcVmRequest,
    IpcVmRequestReason,
    decode_ipc_json,
    encode_ipc_json,
    ipc_hello_from_json,
    ipc_vm_delta_from_json,
    ipc_vm_full_from_json,
    ipc_vm_request_to_json,
    ipc_welcome_to_json,
    make_ipc_error_frame,
    negotiate_ipc_hello,
)
from .scheduler import Scheduler
from .scope import Scope, ScopeCleanupError, ScopeKind
from .view import ViewLifecycleMode, ViewRegistry, ViewState


_MAX_DURATION_MS = 86_400_000


@dataclass(frozen=True, slots=True)
class ViewWorkerExit:
    exit_code: int = -1
    term_signal: int = 0

    def __post_init__(self) -> None:
        if type(self.exit_code) is not int or type(self.term_signal) is not int:
            raise TypeError("worker exit fields must be integers")


@dataclass(frozen=True, slots=True)
class ViewWorkerTransportCallbacks:
    on_frame: Callable[[IpcFrame], None]
    on_decode_error: Callable[[IpcDecodeError], None]
    on_exit: Callable[[ViewWorkerExit], None]

    def __post_init__(self) -> None:
        if not all(
            callable(callback)
            for callback in (self.on_frame, self.on_decode_error, self.on_exit)
        ):
            raise TypeError("worker transport callbacks must be callable")


class ViewWorkerTransport(ABC):
    """One process connection; callbacks execute later on the runtime writer."""

    @property
    @abstractmethod
    def pid(self) -> int: ...

    @abstractmethod
    def send(self, frame: IpcFrame) -> IpcEnqueueResult: ...

    @abstractmethod
    def request_terminate(self) -> None: ...

    @abstractmethod
    def force_kill(self) -> None: ...

    @abstractmethod
    def close(self) -> None: ...


def _bounded_text(
    value: object, field_name: str, max_bytes: int, *, allow_empty: bool = False
) -> str:
    if (
        not isinstance(value, str)
        or (not value and not allow_empty)
        or "\x00" in value
        or len(value.encode("utf-8")) > max_bytes
    ):
        raise ViewWorkerSupervisorError(f"invalid worker {field_name}")
    return value


@dataclass(frozen=True, slots=True)
class ViewWorkerConfig:
    view_id: str
    peer_id: str
    argv: tuple[str, ...]
    theme_digest: str
    cwd: str = ""
    env: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    view_spec: Mapping[str, object] = field(
        default_factory=lambda: MappingProxyType({})
    )
    config_subset: Mapping[str, object] = field(
        default_factory=lambda: MappingProxyType({})
    )
    heartbeat_period_ms: int = 5_000
    missed_heartbeat_limit: int = 2
    handshake_timeout_ms: int = 60_000
    restart_initial_ms: int = 100
    restart_max_ms: int = 30_000
    restart_max_attempts: int = 8
    shutdown_grace_ms: int = 3_000

    def __post_init__(self) -> None:
        if not isinstance(self.argv, tuple):
            raise TypeError("worker argv must be a tuple")
        if not isinstance(self.env, Mapping):
            raise TypeError("worker environment must be a mapping")
        if not isinstance(self.view_spec, Mapping) or not isinstance(
            self.config_subset, Mapping
        ):
            raise TypeError("worker handshake context must contain mappings")
        object.__setattr__(
            self, "view_id", _bounded_text(self.view_id, "view ID", 256)
        )
        object.__setattr__(
            self, "peer_id", _bounded_text(self.peer_id, "peer ID", 256)
        )
        object.__setattr__(
            self,
            "theme_digest",
            _bounded_text(self.theme_digest, "theme digest", 512),
        )
        object.__setattr__(
            self, "cwd", _bounded_text(self.cwd, "cwd", 4096, allow_empty=True)
        )
        selected_argv = tuple(self.argv)
        if not selected_argv or len(selected_argv) > 256:
            raise ViewWorkerSupervisorError("invalid worker argv")
        for argument in selected_argv:
            _bounded_text(argument, "argument", 64 * 1024)
        selected_env: dict[str, str] = {}
        if len(self.env) > 1024:
            raise ViewWorkerSupervisorError("worker environment exceeds its bound")
        for key, value in self.env.items():
            selected_key = _bounded_text(key, "environment name", 1024)
            if "=" in selected_key:
                raise ViewWorkerSupervisorError("invalid worker environment name")
            selected_env[selected_key] = _bounded_text(
                value, "environment value", 64 * 1024, allow_empty=True
            )
        selected_view = deepcopy(dict(self.view_spec))
        selected_config = deepcopy(dict(self.config_subset))
        encode_ipc_json(
            {
                "$schema": "avui.ipc.worker-context/v1",
                "view_spec": selected_view,
                "config_subset": selected_config,
            }
        )
        for name in (
            "heartbeat_period_ms",
            "handshake_timeout_ms",
            "restart_initial_ms",
            "restart_max_ms",
            "shutdown_grace_ms",
        ):
            value = getattr(self, name)
            if type(value) is not int or not 1 <= value <= _MAX_DURATION_MS:
                raise ViewWorkerSupervisorError(f"invalid worker {name}")
        if (
            type(self.missed_heartbeat_limit) is not int
            or not 1 <= self.missed_heartbeat_limit <= 64
            or type(self.restart_max_attempts) is not int
            or not 0 <= self.restart_max_attempts <= 64
            or self.restart_initial_ms > self.restart_max_ms
        ):
            raise ViewWorkerSupervisorError("invalid worker restart bounds")
        object.__setattr__(self, "argv", selected_argv)
        object.__setattr__(self, "env", MappingProxyType(selected_env))
        object.__setattr__(self, "view_spec", MappingProxyType(selected_view))
        object.__setattr__(
            self, "config_subset", MappingProxyType(selected_config)
        )


class ViewWorkerStatus(str, Enum):
    STOPPED = "stopped"
    STARTING = "starting"
    RUNNING = "running"
    AWAITING_EXIT = "awaiting-exit"
    BACKOFF = "backoff"
    EXHAUSTED = "exhausted"


class ViewWorkerSupervisorError(LifecycleError):
    pass


ViewWorkerSpawner = Callable[
    [ViewWorkerConfig, ViewWorkerTransportCallbacks], ViewWorkerTransport
]
ViewWorkerFrameObserver = Callable[[str, IpcFrame], None]


@dataclass(slots=True)
class _Entry:
    config: ViewWorkerConfig
    status: ViewWorkerStatus = ViewWorkerStatus.STOPPED
    transport: ViewWorkerTransport | None = None
    generation: int = 0
    handshaken: bool = False
    deliberate_stop: bool = False
    failure_pending: bool = False
    next_nonce: int = 1
    pending_nonce: int | None = None
    missed_heartbeats: int = 0
    restart_attempts: int = 0
    next_restart_ms: int | None = None
    last_pong_ms: int | None = None
    last_failure: str = ""
    heartbeat_timer: int = 0
    handshake_timer: int = 0
    restart_timer: int = 0
    terminate_timer: int = 0
    kill_timer: int = 0
    activity_scope: Scope | None = None
    activity_cleanup_id: int = 0
    reaping_scope: Scope | None = None
    view_model_revisions: dict[str, int] = field(default_factory=dict)
    synchronized_components: set[str] = field(default_factory=set)
    invalid_view_model_payloads: int = 0
    view_model_desyncs: int = 0


class ViewWorkerSupervisor:
    def __init__(
        self,
        views: ViewRegistry,
        scheduler: Scheduler,
        clock: Clock,
        run_id: str,
        spawner: ViewWorkerSpawner,
    ) -> None:
        if not isinstance(views, ViewRegistry):
            raise TypeError("worker supervisor requires a ViewRegistry")
        if views.mode is not ViewLifecycleMode.ISOLATION_WARMTH:
            raise ViewWorkerSupervisorError(
                "View worker supervision requires isolation/warmth View mode"
            )
        if not isinstance(scheduler, Scheduler):
            raise TypeError("worker supervisor requires a Scheduler")
        if type(clock.now_ms) is not int or clock.now_ms < 0:
            raise TypeError("worker supervisor requires a monotonic Clock")
        if not callable(spawner):
            raise TypeError("worker supervisor spawner must be callable")
        self._views = views
        self._scheduler = scheduler
        self._clock = clock
        self._run_id = _bounded_text(run_id, "run ID", 256)
        self._spawner = spawner
        self._reaping_scope = Scope(
            ScopeKind.APPLICATION, f"worker-supervisor:{self._run_id}"
        )
        self._entries: dict[str, _Entry] = {}
        self._frame_observers: list[ViewWorkerFrameObserver] = []
        self._shutting_down = False
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed

    def _ensure_open(self) -> None:
        if self._closed:
            raise ViewWorkerSupervisorError("worker supervisor is closed")

    def add(self, config: ViewWorkerConfig) -> None:
        self._ensure_open()
        if not isinstance(config, ViewWorkerConfig):
            raise TypeError("worker supervisor requires a ViewWorkerConfig")
        if not self._views.contains(config.view_id):
            raise ViewWorkerSupervisorError(
                "View worker requires an existing View registry entry"
            )
        if config.view_id in self._entries:
            raise ViewWorkerSupervisorError("duplicate supervised View worker")
        activity_scope = self._views.lifecycle_scope(config.view_id)
        if activity_scope.cancel_requested or activity_scope.torn_down:
            raise ViewWorkerSupervisorError(
                "View worker requires a live View lifecycle scope"
            )
        reaping_scope = self._reaping_scope.create_child(
            ScopeKind.COMMAND, f"worker-reaping:{config.view_id}"
        )
        entry = _Entry(
            config, activity_scope=activity_scope, reaping_scope=reaping_scope
        )
        self._entries[config.view_id] = entry

        owner = ref(self)

        def teardown(view_id: str = config.view_id) -> None:
            selected = owner()
            if selected is not None:
                selected._handle_activity_scope_teardown(view_id)

        try:
            entry.activity_cleanup_id = activity_scope.on_cleanup(teardown)
        except BaseException:
            del self._entries[config.view_id]
            raise

    def contains(self, view_id: str) -> bool:
        return isinstance(view_id, str) and view_id in self._entries

    @property
    def size(self) -> int:
        return len(self._entries)

    def _require(self, view_id: str) -> _Entry:
        self._ensure_open()
        if not isinstance(view_id, str):
            raise TypeError("worker View ID must be text")
        try:
            return self._entries[view_id]
        except KeyError as error:
            raise ViewWorkerSupervisorError(
                "unknown supervised View worker"
            ) from error

    def status(self, view_id: str) -> ViewWorkerStatus:
        return self._require(view_id).status

    def add_frame_observer(self, observer: ViewWorkerFrameObserver) -> None:
        self._ensure_open()
        if not callable(observer):
            raise TypeError("worker frame observer must be callable")
        self._frame_observers.append(observer)

    def view_model_revision(self, view_id: str, component: str) -> int | None:
        entry = self._require(view_id)
        selected = _bounded_text(component, "component", 256)
        return entry.view_model_revisions.get(selected)

    def request_view_model(
        self,
        view_id: str,
        component: str,
        reason: IpcVmRequestReason,
    ) -> bool:
        entry = self._require(view_id)
        request = IpcVmRequest(view_id, component, reason)
        if entry.transport is None or not entry.handshaken:
            return False
        entry.synchronized_components.discard(request.component)
        return self._send_vm_request(entry, request)

    def start(self, view_id: str) -> None:
        entry = self._require(view_id)
        if self._shutting_down or self._live_activity_scope(entry) is None:
            return
        if entry.status not in {
            ViewWorkerStatus.STOPPED,
            ViewWorkerStatus.BACKOFF,
            ViewWorkerStatus.EXHAUSTED,
        }:
            return
        if entry.status is ViewWorkerStatus.EXHAUSTED:
            entry.restart_attempts = 0
        self._cancel_timer(entry, "restart_timer")
        entry.deliberate_stop = False
        self._spawn(entry)

    def _spawn(self, entry: _Entry) -> None:
        if self._live_activity_scope(entry) is None:
            entry.status = ViewWorkerStatus.STOPPED
            return
        self._cancel_live_timers(entry)
        entry.transport = None
        entry.status = ViewWorkerStatus.STARTING
        entry.handshaken = False
        entry.failure_pending = False
        entry.pending_nonce = None
        entry.missed_heartbeats = 0
        entry.last_pong_ms = None
        entry.next_restart_ms = None
        entry.generation += 1
        entry.synchronized_components.clear()
        views = self._views
        spawner = self._spawner
        if views.state(entry.config.view_id) is not ViewState.WIP:
            views.begin_wip(entry.config.view_id, "worker handshake")
        generation = entry.generation
        view_id = entry.config.view_id
        if self._closed or self._entries.get(view_id) is not entry:
            return
        owner = ref(self)

        def on_frame(frame: IpcFrame) -> None:
            selected = owner()
            if selected is not None:
                selected._handle_frame(view_id, generation, frame)

        def on_decode_error(error: IpcDecodeError) -> None:
            selected = owner()
            if selected is not None:
                selected._handle_decode_error(view_id, generation, error)

        def on_exit(worker_exit: ViewWorkerExit) -> None:
            selected = owner()
            if selected is not None:
                selected._handle_exit(view_id, generation, worker_exit)

        callbacks = ViewWorkerTransportCallbacks(
            on_frame,
            on_decode_error,
            on_exit,
        )
        try:
            transport = spawner(entry.config, callbacks)
        except BaseException:
            transport = None
        if self._closed or self._entries.get(view_id) is not entry:
            if isinstance(transport, ViewWorkerTransport):
                try:
                    transport.force_kill()
                except BaseException:
                    pass
                try:
                    transport.close()
                except BaseException:
                    pass
            return
        if not isinstance(transport, ViewWorkerTransport):
            self._record_failure(entry, "worker spawn failed")
            return
        entry.transport = transport
        self._arm_handshake_timeout(entry)

    def _handshake_config(self, entry: _Entry) -> IpcHandshakeConfig:
        return IpcHandshakeConfig(
            self._run_id,
            entry.config.theme_digest,
            capabilities=("heartbeat",),
            capability_min_minor={"heartbeat": 0},
            view_spec=entry.config.view_spec,
            config_subset=entry.config.config_subset,
        )

    def _handle_frame(
        self, view_id: str, generation: int, frame: IpcFrame
    ) -> None:
        entry = self._entries.get(view_id)
        if (
            entry is None
            or entry.generation != generation
            or entry.transport is None
        ):
            return
        try:
            if not entry.handshaken:
                if frame.message_type is not IpcMessageType.HELLO:
                    self._fail_connection(entry, "worker sent traffic before HELLO")
                    return
                self._handle_hello(entry, frame)
                return
            if frame.message_type is IpcMessageType.PING:
                self._handle_ping(entry, frame)
                return
            if frame.message_type is IpcMessageType.PONG:
                self._handle_pong(entry, frame)
                return
            if frame.message_type in {
                IpcMessageType.VM_FULL,
                IpcMessageType.VM_DELTA,
            } and not self._handle_view_model(entry, frame):
                return
            if frame.message_type is IpcMessageType.VM_REQUEST:
                self._handle_invalid_view_model(entry)
                return
            for observer in tuple(self._frame_observers):
                try:
                    observer(view_id, frame)
                except BaseException:
                    pass
        except BaseException:
            self._fail_connection(entry, "worker sent an invalid IPC payload")

    def _handle_hello(self, entry: _Entry, frame: IpcFrame) -> None:
        if frame.compressed:
            raise ViewWorkerSupervisorError("HELLO must not be compressed")
        hello = ipc_hello_from_json(decode_ipc_json(frame.payload))
        if (
            hello.role is not IpcPeerRole.VIEW_WORKER
            or hello.peer_id != entry.config.peer_id
            or entry.transport is None
            or hello.pid != entry.transport.pid
        ):
            raise ViewWorkerSupervisorError("worker HELLO identity mismatch")
        welcome = negotiate_ipc_hello(hello, self._handshake_config(entry))
        if not self._send(
            entry,
            IpcFrame(
                IpcMessageType.WELCOME,
                encode_ipc_json(ipc_welcome_to_json(welcome)),
            ),
        ):
            return
        self._cancel_timer(entry, "handshake_timer")
        entry.handshaken = True
        entry.status = ViewWorkerStatus.RUNNING
        entry.last_pong_ms = self._clock.now_ms
        self._views.complete_wip(entry.config.view_id, "worker ready")
        for component in sorted(entry.view_model_revisions):
            if not self._send_vm_request(
                entry,
                IpcVmRequest(
                    entry.config.view_id,
                    component,
                    IpcVmRequestReason.REVIVE,
                ),
            ):
                return
        self._arm_heartbeat(entry)

    def _send_vm_request(
        self, entry: _Entry, request: IpcVmRequest
    ) -> bool:
        return self._send(
            entry,
            IpcFrame(
                IpcMessageType.VM_REQUEST,
                encode_ipc_json(ipc_vm_request_to_json(request)),
            ),
        )

    def _handle_invalid_view_model(self, entry: _Entry) -> None:
        entry.invalid_view_model_payloads += 1
        self._send(
            entry,
            make_ipc_error_frame(
                IpcDecodeError(IpcErrorCode.INVALID_PAYLOAD)
            ),
        )

    def _request_desync(self, entry: _Entry, component: str) -> None:
        entry.view_model_desyncs += 1
        entry.synchronized_components.discard(component)
        self._send_vm_request(
            entry,
            IpcVmRequest(
                entry.config.view_id,
                component,
                IpcVmRequestReason.DESYNC,
            ),
        )

    def _handle_view_model(self, entry: _Entry, frame: IpcFrame) -> bool:
        if frame.compressed:
            self._handle_invalid_view_model(entry)
            return False
        try:
            payload = decode_ipc_json(frame.payload)
            if frame.message_type is IpcMessageType.VM_FULL:
                full = ipc_vm_full_from_json(payload)
                if full.view_id != entry.config.view_id:
                    self._handle_invalid_view_model(entry)
                    return False
                current = entry.view_model_revisions.get(full.component)
                if (
                    full.component in entry.synchronized_components
                    and current is not None
                    and full.revision < current
                ):
                    self._request_desync(entry, full.component)
                    return False
                entry.view_model_revisions[full.component] = full.revision
                entry.synchronized_components.add(full.component)
                return True
            delta = ipc_vm_delta_from_json(payload)
            if delta.view_id != entry.config.view_id:
                self._handle_invalid_view_model(entry)
                return False
            current = entry.view_model_revisions.get(delta.component)
            if (
                delta.component not in entry.synchronized_components
                or current != delta.base_revision
            ):
                self._request_desync(entry, delta.component)
                return False
            entry.view_model_revisions[delta.component] = delta.revision
            return True
        except IpcCodecError:
            self._handle_invalid_view_model(entry)
            return False

    @staticmethod
    def _heartbeat_nonce(frame: IpcFrame, schema: str) -> int:
        if frame.compressed:
            raise ViewWorkerSupervisorError(
                "heartbeat frames must not be compressed"
            )
        payload = decode_ipc_json(frame.payload)
        if set(payload) != {"$schema", "nonce", "ts_ms"}:
            raise ViewWorkerSupervisorError("invalid heartbeat payload")
        if payload["$schema"] != schema:
            raise ViewWorkerSupervisorError("invalid heartbeat schema")
        nonce = payload["nonce"]
        timestamp = payload["ts_ms"]
        if type(nonce) is not int or nonce < 0 or type(timestamp) is not int:
            raise ViewWorkerSupervisorError("invalid heartbeat fields")
        return nonce

    def _heartbeat_frame(self, message_type: IpcMessageType, nonce: int) -> IpcFrame:
        schema = (
            "avui.ipc.ping/v1"
            if message_type is IpcMessageType.PING
            else "avui.ipc.pong/v1"
        )
        return IpcFrame(
            message_type,
            encode_ipc_json(
                {
                    "$schema": schema,
                    "nonce": nonce,
                    "ts_ms": self._clock.now_ms,
                }
            ),
        )

    def _handle_ping(self, entry: _Entry, frame: IpcFrame) -> None:
        nonce = self._heartbeat_nonce(frame, "avui.ipc.ping/v1")
        self._send(entry, self._heartbeat_frame(IpcMessageType.PONG, nonce))

    def _handle_pong(self, entry: _Entry, frame: IpcFrame) -> None:
        nonce = self._heartbeat_nonce(frame, "avui.ipc.pong/v1")
        if entry.pending_nonce is None:
            return
        if nonce > entry.pending_nonce:
            raise ViewWorkerSupervisorError("worker PONG nonce mismatch")
        entry.missed_heartbeats = 0
        entry.last_pong_ms = self._clock.now_ms
        if nonce == entry.pending_nonce:
            entry.pending_nonce = None
            entry.restart_attempts = 0
            entry.next_restart_ms = None

    def _handle_decode_error(
        self, view_id: str, generation: int, error: IpcDecodeError
    ) -> None:
        entry = self._entries.get(view_id)
        if (
            entry is None
            or entry.generation != generation
            or entry.transport is None
        ):
            return
        if not error.fatal:
            self._send(entry, make_ipc_error_frame(error))
            return
        self._fail_connection(entry, "worker transport framing failed")

    def _handle_exit(
        self, view_id: str, generation: int, worker_exit: ViewWorkerExit
    ) -> None:
        entry = self._entries.get(view_id)
        if entry is None or entry.generation != generation:
            return
        self._cancel_live_timers(entry)
        self._cancel_timer(entry, "terminate_timer")
        self._cancel_timer(entry, "kill_timer")
        transport = entry.transport
        entry.transport = None
        entry.synchronized_components.clear()
        if transport is not None:
            try:
                transport.close()
            except BaseException:
                pass
        if entry.deliberate_stop or self._shutting_down:
            entry.status = ViewWorkerStatus.STOPPED
            entry.failure_pending = False
            return
        reason = (
            entry.last_failure
            if entry.failure_pending
            else (
                "worker exited by signal"
                if worker_exit.term_signal
                else "worker exited unexpectedly"
            )
        )
        self._record_failure(entry, reason)

    def _arm_handshake_timeout(self, entry: _Entry) -> None:
        scope = self._live_activity_scope(entry)
        if scope is None:
            return
        view_id = entry.config.view_id
        generation = entry.generation
        owner = ref(self)

        def timeout() -> None:
            supervisor = owner()
            if supervisor is None:
                return
            selected = supervisor._entries.get(view_id)
            if (
                selected is not None
                and selected.generation == generation
                and not selected.handshaken
            ):
                selected.handshake_timer = 0
                supervisor._fail_connection(selected, "worker HELLO timed out")

        entry.handshake_timer = self._scheduler.call_later(
            entry.config.handshake_timeout_ms,
            timeout,
            scope,
        )

    def _arm_heartbeat(self, entry: _Entry) -> None:
        scope = self._live_activity_scope(entry)
        if scope is None:
            return
        view_id = entry.config.view_id
        generation = entry.generation
        owner = ref(self)

        def heartbeat() -> None:
            supervisor = owner()
            if supervisor is not None:
                supervisor._heartbeat_tick(view_id, generation)

        entry.heartbeat_timer = self._scheduler.call_later(
            entry.config.heartbeat_period_ms,
            heartbeat,
            scope,
        )

    def _heartbeat_tick(self, view_id: str, generation: int) -> None:
        entry = self._entries.get(view_id)
        if entry is None or entry.generation != generation:
            return
        entry.heartbeat_timer = 0
        if (
            entry.transport is None
            or not entry.handshaken
            or entry.status is not ViewWorkerStatus.RUNNING
        ):
            return
        if entry.pending_nonce is not None:
            entry.missed_heartbeats += 1
            if entry.missed_heartbeats >= entry.config.missed_heartbeat_limit:
                self._fail_connection(entry, "worker missed heartbeat limit")
                return
        nonce = entry.next_nonce
        entry.next_nonce += 1
        entry.pending_nonce = nonce
        if not self._send(
            entry, self._heartbeat_frame(IpcMessageType.PING, nonce)
        ):
            return
        self._arm_heartbeat(entry)

    def _send(self, entry: _Entry, frame: IpcFrame) -> bool:
        if entry.transport is None:
            return False
        try:
            result = entry.transport.send(frame)
        except BaseException:
            self._fail_connection(entry, "worker outbound transport failed")
            return False
        if result is IpcEnqueueResult.BACKPRESSURE:
            self._fail_connection(entry, "worker outbound queue saturated")
            return False
        return True

    def _fail_connection(self, entry: _Entry, reason: str) -> None:
        if entry.transport is None or entry.failure_pending:
            return
        entry.failure_pending = True
        entry.last_failure = reason
        entry.status = ViewWorkerStatus.AWAITING_EXIT
        self._cancel_live_timers(entry)
        try:
            entry.transport.force_kill()
        except BaseException:
            pass
        view_id = entry.config.view_id
        generation = entry.generation
        scope = self._live_reaping_scope(entry)
        if scope is None:
            entry.deliberate_stop = True
            self._handle_exit(view_id, generation, ViewWorkerExit(-1, 9))
            return
        owner = ref(self)

        def exit_watchdog() -> None:
            supervisor = owner()
            if supervisor is None:
                return
            selected = supervisor._entries.get(view_id)
            if (
                selected is not None
                and selected.generation == generation
                and selected.transport is not None
                and selected.failure_pending
            ):
                selected.kill_timer = 0
                supervisor._handle_exit(
                    view_id, generation, ViewWorkerExit(-1, 9)
                )

        entry.kill_timer = self._scheduler.call_later(
            entry.config.shutdown_grace_ms,
            exit_watchdog,
            scope,
        )

    def _record_failure(self, entry: _Entry, reason: str) -> None:
        self._cancel_live_timers(entry)
        entry.handshaken = False
        entry.failure_pending = False
        entry.pending_nonce = None
        entry.synchronized_components.clear()
        entry.last_failure = reason
        if self._views.contains(entry.config.view_id) and self._views.state(
            entry.config.view_id
        ) is not ViewState.TERMINATED:
            self._views.mark_worker_died(entry.config.view_id, reason)
        self._schedule_restart(entry)

    def _schedule_restart(self, entry: _Entry) -> None:
        if (
            self._shutting_down
            or entry.deliberate_stop
            or entry.restart_attempts >= entry.config.restart_max_attempts
            or self._live_activity_scope(entry) is None
        ):
            entry.status = ViewWorkerStatus.EXHAUSTED
            entry.next_restart_ms = None
            return
        delay = min(
            entry.config.restart_initial_ms * (2**entry.restart_attempts),
            entry.config.restart_max_ms,
        )
        entry.restart_attempts += 1
        entry.status = ViewWorkerStatus.BACKOFF
        entry.next_restart_ms = self._clock.now_ms + delay
        view_id = entry.config.view_id
        generation = entry.generation
        scope = self._live_activity_scope(entry)
        if scope is None:
            entry.status = ViewWorkerStatus.EXHAUSTED
            entry.next_restart_ms = None
            return
        owner = ref(self)

        def restart() -> None:
            supervisor = owner()
            if supervisor is not None:
                supervisor._restart(view_id, generation)

        entry.restart_timer = self._scheduler.call_later(
            delay,
            restart,
            scope,
        )

    def _restart(self, view_id: str, generation: int) -> None:
        entry = self._entries.get(view_id)
        if entry is None or entry.generation != generation:
            return
        entry.restart_timer = 0
        if (
            entry.status is not ViewWorkerStatus.BACKOFF
            or entry.deliberate_stop
            or self._shutting_down
        ):
            return
        self._spawn(entry)

    @staticmethod
    def _shutdown_frame(reason: str) -> IpcFrame:
        return IpcFrame(
            IpcMessageType.CONTROL,
            encode_ipc_json(
                {
                    "$schema": "avui.ipc.control/v1",
                    "operation": "shutdown",
                    "reason": reason,
                }
            ),
        )

    def stop(self, view_id: str, reason: str) -> None:
        if not isinstance(reason, str):
            raise TypeError("worker stop reason must be text")
        entry = self._require(view_id)
        if (
            entry.deliberate_stop
            and entry.status is ViewWorkerStatus.AWAITING_EXIT
        ):
            return
        entry.deliberate_stop = True
        entry.next_restart_ms = None
        self._cancel_timer(entry, "restart_timer")
        self._cancel_live_timers(entry)
        if entry.transport is None:
            entry.status = ViewWorkerStatus.STOPPED
            return
        entry.status = ViewWorkerStatus.AWAITING_EXIT
        try:
            entry.transport.send(self._shutdown_frame(reason))
        except BaseException:
            pass
        generation = entry.generation
        scope = self._live_reaping_scope(entry)
        if scope is None:
            try:
                entry.transport.force_kill()
            except BaseException:
                pass
            self._handle_exit(view_id, generation, ViewWorkerExit(-1, 9))
            return
        owner = ref(self)

        def terminate() -> None:
            supervisor = owner()
            if supervisor is None:
                return
            selected = supervisor._entries.get(view_id)
            if (
                selected is None
                or selected.generation != generation
                or selected.transport is None
            ):
                return
            selected.terminate_timer = 0
            try:
                selected.transport.request_terminate()
            except BaseException:
                pass
            selected_scope = supervisor._live_reaping_scope(selected)
            if selected_scope is None:
                try:
                    selected.transport.force_kill()
                except BaseException:
                    pass
                supervisor._handle_exit(
                    view_id, generation, ViewWorkerExit(-1, 9)
                )
                return

            def kill() -> None:
                selected_supervisor = owner()
                if selected_supervisor is None:
                    return
                current = selected_supervisor._entries.get(view_id)
                if (
                    current is not None
                    and current.generation == generation
                    and current.transport is not None
                ):
                    current.kill_timer = 0
                    try:
                        current.transport.force_kill()
                    except BaseException:
                        pass

            selected.kill_timer = supervisor._scheduler.call_later(
                selected.config.shutdown_grace_ms,
                kill,
                selected_scope,
            )

        entry.terminate_timer = self._scheduler.call_later(
            entry.config.shutdown_grace_ms,
            terminate,
            scope,
        )

    def shutdown_all(self, reason: str) -> None:
        if not isinstance(reason, str):
            raise TypeError("worker shutdown reason must be text")
        self._shutting_down = True
        for view_id in tuple(self._entries):
            self.stop(view_id, reason)

    def _cancel_timer(self, entry: _Entry, name: str) -> None:
        timer = getattr(entry, name)
        if timer:
            self._scheduler.cancel(timer)
            setattr(entry, name, 0)

    def _cancel_live_timers(self, entry: _Entry) -> None:
        self._cancel_timer(entry, "heartbeat_timer")
        self._cancel_timer(entry, "handshake_timer")

    @staticmethod
    def _live_activity_scope(entry: _Entry) -> Scope | None:
        scope = entry.activity_scope
        if scope is None or scope.cancel_requested or scope.torn_down:
            return None
        return scope

    @staticmethod
    def _live_reaping_scope(entry: _Entry) -> Scope | None:
        scope = entry.reaping_scope
        if scope is None or scope.cancel_requested or scope.torn_down:
            return None
        return scope

    @staticmethod
    def _detach_activity_cleanup(entry: _Entry) -> None:
        if entry.activity_cleanup_id == 0 or entry.activity_scope is None:
            return
        if not entry.activity_scope.torn_down:
            try:
                entry.activity_scope.remove_cleanup(entry.activity_cleanup_id)
            except BaseException:
                pass
        entry.activity_cleanup_id = 0

    def _handle_activity_scope_teardown(self, view_id: str) -> None:
        entry = self._entries.get(view_id)
        if entry is None:
            return
        entry.activity_cleanup_id = 0
        try:
            self.stop(view_id, "View lifecycle scope teardown")
        except BaseException:
            entry.deliberate_stop = True
            entry.next_restart_ms = None
            for name in (
                "heartbeat_timer",
                "handshake_timer",
                "restart_timer",
                "terminate_timer",
                "kill_timer",
            ):
                self._cancel_timer(entry, name)
            if entry.transport is not None:
                try:
                    entry.transport.force_kill()
                except BaseException:
                    pass
                try:
                    entry.transport.close()
                except BaseException:
                    pass
                entry.transport = None
            entry.status = ViewWorkerStatus.STOPPED

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._shutting_down = True
        entries = tuple(self._entries.values())
        self._entries.clear()
        self._frame_observers.clear()
        scheduler = self._scheduler
        reaping_scope = self._reaping_scope
        del self._views
        del self._scheduler
        del self._clock
        del self._spawner
        del self._reaping_scope
        errors: list[BaseException] = []
        for entry in entries:
            activity_scope = entry.activity_scope
            activity_cleanup_id = entry.activity_cleanup_id
            entry.activity_scope = None
            entry.activity_cleanup_id = 0
            timers = tuple(
                (name, getattr(entry, name))
                for name in (
                    "heartbeat_timer",
                    "handshake_timer",
                    "restart_timer",
                    "terminate_timer",
                    "kill_timer",
                )
            )
            for name, _timer in timers:
                setattr(entry, name, 0)
            transport = entry.transport
            entry.transport = None
            entry.reaping_scope = None
            entry.status = ViewWorkerStatus.STOPPED
            entry.handshaken = False
            entry.failure_pending = False
            entry.pending_nonce = None
            entry.next_restart_ms = None
            entry.synchronized_components.clear()
            entry.view_model_revisions.clear()
            if (
                activity_scope is not None
                and activity_cleanup_id
                and not activity_scope.torn_down
            ):
                try:
                    activity_scope.remove_cleanup(activity_cleanup_id)
                except BaseException as error:
                    errors.append(error)
            for _name, timer in timers:
                if not timer:
                    continue
                try:
                    scheduler.cancel(timer)
                except BaseException as error:
                    errors.append(error)
            if transport is not None:
                try:
                    transport.force_kill()
                except BaseException as error:
                    errors.append(error)
                try:
                    transport.close()
                except BaseException as error:
                    errors.append(error)
        try:
            reaping_scope.teardown()
        except ScopeCleanupError as error:
            errors.extend(error.errors)
        except BaseException as error:
            errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("worker supervisor close failed", errors)

    def inspect(self) -> dict[str, object]:
        workers: list[dict[str, object]] = []
        for view_id, entry in self._entries.items():
            workers.append(
                {
                    "view": view_id,
                    "peer_id": entry.config.peer_id,
                    "status": entry.status.value,
                    "pid": entry.transport.pid if entry.transport else None,
                    "generation": entry.generation,
                    "handshaken": entry.handshaken,
                    "heartbeat_age_ms": (
                        None
                        if entry.last_pong_ms is None
                        else max(0, self._clock.now_ms - entry.last_pong_ms)
                    ),
                    "missed_heartbeats": entry.missed_heartbeats,
                    "restart_attempts": entry.restart_attempts,
                    "restart_max_attempts": entry.config.restart_max_attempts,
                    "next_restart_ms": entry.next_restart_ms,
                    "last_failure": entry.last_failure,
                    "view_models": [
                        {
                            "component": component,
                            "revision": revision,
                            "synchronized": component
                            in entry.synchronized_components,
                        }
                        for component, revision in sorted(
                            entry.view_model_revisions.items()
                        )
                    ],
                    "invalid_view_model_payloads": (
                        entry.invalid_view_model_payloads
                    ),
                    "view_model_desyncs": entry.view_model_desyncs,
                }
            )
        return {
            "run_id": self._run_id,
            "shutting_down": self._shutting_down,
            "workers": workers,
        }


__all__ = [
    "ViewWorkerConfig",
    "ViewWorkerExit",
    "ViewWorkerFrameObserver",
    "ViewWorkerSpawner",
    "ViewWorkerStatus",
    "ViewWorkerSupervisor",
    "ViewWorkerSupervisorError",
    "ViewWorkerTransport",
    "ViewWorkerTransportCallbacks",
]
