"""Deterministic supervision conformance (RUN-017/020/042)."""

from __future__ import annotations

from dataclasses import dataclass, field

from avui.runtime import (
    Application,
    IpcDecodeError,
    IpcEnqueueResult,
    IpcErrorCode,
    IpcFrame,
    IpcHello,
    IpcMessageType,
    IpcPeerRole,
    IpcProtocolVersion,
    IpcVmDelta,
    IpcVmRequestReason,
    ViewLifecycleMode,
    ViewState,
    ViewWorkerConfig,
    ViewWorkerExit,
    ViewWorkerStatus,
    ViewWorkerSupervisor,
    ViewWorkerTransport,
    ViewWorkerTransportCallbacks,
    VirtualClock,
    decode_ipc_json,
    encode_ipc_json,
    ipc_hello_to_json,
    ipc_vm_delta_to_json,
    ipc_vm_full_to_json,
    ipc_vm_request_from_json,
    ipc_welcome_from_json,
    make_ipc_vm_full,
)


@dataclass(slots=True)
class FakeState:
    pid: int
    callbacks: ViewWorkerTransportCallbacks
    sent: list[IpcFrame] = field(default_factory=list)
    terminate_calls: int = 0
    kill_calls: int = 0
    close_calls: int = 0
    fail_sends: bool = False


class FakeTransport(ViewWorkerTransport):
    def __init__(self, state: FakeState) -> None:
        self.state = state

    @property
    def pid(self) -> int:
        return self.state.pid

    def send(self, frame: IpcFrame) -> IpcEnqueueResult:
        if self.state.fail_sends:
            raise RuntimeError("transport write failed")
        self.state.sent.append(frame)
        return IpcEnqueueResult.ACCEPTED

    def request_terminate(self) -> None:
        self.state.terminate_calls += 1

    def force_kill(self) -> None:
        self.state.kill_calls += 1

    def close(self) -> None:
        self.state.close_calls += 1


class Fixture:
    def __init__(self) -> None:
        self.clock = VirtualClock()
        self.application = Application("workers", self.clock)
        self.application.views.set_mode(ViewLifecycleMode.ISOLATION_WARMTH)
        self.states: list[FakeState] = []
        self.spawn_calls = 0
        self.fail_all_spawns = False

        def spawn(
            _config: ViewWorkerConfig,
            callbacks: ViewWorkerTransportCallbacks,
        ) -> ViewWorkerTransport:
            self.spawn_calls += 1
            if self.fail_all_spawns:
                raise RuntimeError("spawn failed")
            state = FakeState(1000 + self.spawn_calls, callbacks)
            self.states.append(state)
            return FakeTransport(state)

        self.supervisor = ViewWorkerSupervisor(
            self.application.views,
            self.application.scheduler,
            self.clock,
            "run-1",
            spawn,
        )

    @staticmethod
    def config(attempts: int = 8) -> ViewWorkerConfig:
        return ViewWorkerConfig(
            "metrics",
            "view:metrics",
            ("worker",),
            "sha256:theme",
            view_spec={"view": "metrics"},
            config_subset={"refresh_ms": 1000},
            restart_max_attempts=attempts,
        )

    def add_and_start(self, attempts: int = 8) -> None:
        self.application.views.add("metrics", {"focus": "filter"})
        self.supervisor.add(self.config(attempts))
        self.supervisor.start("metrics")

    def hello(
        self,
        index: int = 0,
        version: IpcProtocolVersion = IpcProtocolVersion(1, 0),
    ) -> None:
        state = self.states[index]
        hello = IpcHello(
            IpcPeerRole.VIEW_WORKER,
            "view:metrics",
            state.pid,
            version,
            ("codec:json", "heartbeat"),
        )
        state.callbacks.on_frame(
            IpcFrame(
                IpcMessageType.HELLO,
                encode_ipc_json(ipc_hello_to_json(hello)),
            )
        )

    def advance(self, milliseconds: int) -> None:
        self.clock.advance(milliseconds)
        self.application.drain(4096)


def test_strict_handshake_makes_worker_available_and_observable() -> None:
    fixture = Fixture()
    fixture.add_and_start()
    assert fixture.application.views.state("metrics") is ViewState.WIP
    assert len(fixture.states) == 1
    fixture.hello()

    assert fixture.supervisor.status("metrics") is ViewWorkerStatus.RUNNING
    assert fixture.application.views.state("metrics") is ViewState.AVAILABLE
    assert len(fixture.states[0].sent) == 1
    assert fixture.states[0].sent[0].message_type is IpcMessageType.WELCOME
    welcome = ipc_welcome_from_json(
        decode_ipc_json(fixture.states[0].sent[0].payload)
    )
    assert welcome.run_id == "run-1"
    assert welcome.capabilities == ("codec:json", "heartbeat")
    inspected = fixture.supervisor.inspect()["workers"]
    assert isinstance(inspected, list) and inspected[0]["pid"] == 1001
    fixture.supervisor.close()


def test_two_misses_kill_then_restart_with_monotonic_backoff() -> None:
    fixture = Fixture()
    fixture.add_and_start()
    fixture.hello()

    fixture.advance(5_000)
    assert fixture.states[0].sent[-1].message_type is IpcMessageType.PING
    ping = decode_ipc_json(fixture.states[0].sent[-1].payload)
    fixture.states[0].callbacks.on_frame(
        IpcFrame(
            IpcMessageType.PONG,
            encode_ipc_json(
                {
                    "$schema": "avui.ipc.pong/v1",
                    "nonce": ping["nonce"],
                    "ts_ms": fixture.clock.now_ms,
                }
            ),
        )
    )

    fixture.advance(5_000)
    fixture.advance(5_000)
    assert fixture.states[0].kill_calls == 0
    fixture.advance(5_000)
    assert fixture.states[0].kill_calls == 1
    assert fixture.supervisor.status("metrics") is ViewWorkerStatus.AWAITING_EXIT

    fixture.states[0].callbacks.on_exit(ViewWorkerExit(-1, 9))
    assert fixture.application.views.state("metrics") is ViewState.UNAVAILABLE
    assert fixture.application.views.stale("metrics")
    assert fixture.supervisor.status("metrics") is ViewWorkerStatus.BACKOFF
    inspected = fixture.supervisor.inspect()["workers"]
    assert isinstance(inspected, list) and inspected[0]["next_restart_ms"] == 20_100

    fixture.advance(99)
    assert fixture.spawn_calls == 1
    fixture.advance(1)
    assert fixture.spawn_calls == 2
    assert fixture.application.views.state("metrics") is ViewState.WIP
    fixture.supervisor.close()


def test_restart_attempts_are_strictly_bounded() -> None:
    fixture = Fixture()
    fixture.fail_all_spawns = True
    fixture.add_and_start(2)
    assert fixture.spawn_calls == 1
    assert fixture.supervisor.status("metrics") is ViewWorkerStatus.BACKOFF
    fixture.advance(100)
    assert fixture.spawn_calls == 2
    fixture.advance(200)
    assert fixture.spawn_calls == 3
    assert fixture.supervisor.status("metrics") is ViewWorkerStatus.EXHAUSTED
    fixture.advance(30_000)
    assert fixture.spawn_calls == 3
    inspected = fixture.supervisor.inspect()["workers"]
    assert isinstance(inspected, list) and inspected[0]["restart_attempts"] == 2
    fixture.supervisor.close()


def test_shutdown_uses_control_then_terminate_then_kill_without_restart() -> None:
    fixture = Fixture()
    fixture.add_and_start()
    fixture.hello()
    fixture.supervisor.stop("metrics", "application shutdown")
    assert fixture.states[0].sent[-1].message_type is IpcMessageType.CONTROL
    control = decode_ipc_json(fixture.states[0].sent[-1].payload)
    assert control["operation"] == "shutdown"

    fixture.advance(2_999)
    assert fixture.states[0].terminate_calls == 0
    fixture.advance(1)
    assert fixture.states[0].terminate_calls == 1
    fixture.advance(3_000)
    assert fixture.states[0].kill_calls == 1
    fixture.states[0].callbacks.on_exit(ViewWorkerExit(0, 0))
    assert fixture.supervisor.status("metrics") is ViewWorkerStatus.STOPPED
    fixture.supervisor.shutdown_all("application shutdown")
    fixture.supervisor.start("metrics")
    fixture.advance(30_000)
    assert fixture.spawn_calls == 1
    fixture.supervisor.close()


def test_view_teardown_cancels_restart_and_stops_worker_activity() -> None:
    fixture = Fixture()
    fixture.add_and_start()
    fixture.states[0].callbacks.on_exit(ViewWorkerExit(7, 0))
    assert fixture.supervisor.status("metrics") is ViewWorkerStatus.BACKOFF
    assert fixture.spawn_calls == 1

    fixture.application.views.terminate("metrics", "View removed")
    fixture.application.views.end_frame()
    assert fixture.supervisor.status("metrics") is ViewWorkerStatus.STOPPED
    assert fixture.application.scheduler.pending_count == 0

    fixture.advance(30_000)
    assert fixture.spawn_calls == 1
    fixture.supervisor.close()


def test_reaping_timers_survive_presentation_scope_teardown() -> None:
    fixture = Fixture()
    fixture.add_and_start()
    fixture.hello()
    fixture.supervisor.stop("metrics", "View removed")

    fixture.application.root_scope.cancel()
    fixture.application.views.terminate("metrics", "View removed")
    fixture.application.views.end_frame()
    assert not fixture.application.views.contains("metrics")
    assert fixture.application.scheduler.pending_count == 1

    fixture.advance(2_999)
    assert fixture.states[0].terminate_calls == 0
    fixture.advance(1)
    assert fixture.states[0].terminate_calls == 1
    fixture.advance(3_000)
    assert fixture.states[0].kill_calls == 1
    fixture.states[0].callbacks.on_exit(ViewWorkerExit(0, 0))
    assert fixture.supervisor.status("metrics") is ViewWorkerStatus.STOPPED
    fixture.supervisor.close()


def test_bad_handshake_and_fatal_framing_fail_closed() -> None:
    fixture = Fixture()
    fixture.add_and_start()
    fixture.hello(0, IpcProtocolVersion(2, 0))
    assert fixture.states[0].kill_calls == 1
    fixture.states[0].callbacks.on_exit(ViewWorkerExit(1, 0))
    fixture.advance(100)
    assert len(fixture.states) == 2
    fixture.hello(1)
    fixture.states[1].callbacks.on_decode_error(
        IpcDecodeError(IpcErrorCode.OVERSIZE_FRAME, fatal=True)
    )
    assert fixture.states[1].kill_calls == 1
    fixture.supervisor.close()


def test_transport_write_failure_fails_closed_without_escaping() -> None:
    fixture = Fixture()
    fixture.add_and_start()
    fixture.states[0].fail_sends = True
    fixture.hello()
    assert fixture.states[0].kill_calls == 1
    assert fixture.supervisor.status("metrics") is ViewWorkerStatus.AWAITING_EXIT
    assert fixture.application.views.state("metrics") is ViewState.WIP
    fixture.supervisor.close()


def test_view_model_full_delta_desync_and_recovery_are_revisioned() -> None:
    fixture = Fixture()
    fixture.add_and_start()
    fixture.hello()
    observed: list[IpcFrame] = []
    fixture.supervisor.add_frame_observer(
        lambda _view_id, frame: observed.append(frame)
    )

    full = make_ipc_vm_full(
        "metrics", "table", 7, {"rows": [{"id": "a"}]}
    )
    fixture.states[0].callbacks.on_frame(
        IpcFrame(
            IpcMessageType.VM_FULL,
            encode_ipc_json(ipc_vm_full_to_json(full)),
        )
    )
    assert fixture.supervisor.view_model_revision("metrics", "table") == 7
    assert observed[-1].message_type is IpcMessageType.VM_FULL

    delta = IpcVmDelta(
        "metrics", "table", 7, ({"op": "append", "rows": []},)
    )
    fixture.states[0].callbacks.on_frame(
        IpcFrame(
            IpcMessageType.VM_DELTA,
            encode_ipc_json(ipc_vm_delta_to_json(delta)),
        )
    )
    assert fixture.supervisor.view_model_revision("metrics", "table") == 8
    assert int(observed[-1].message_type) == int(IpcMessageType.VM_DELTA)

    observed_count = len(observed)
    stale = IpcVmDelta("metrics", "table", 4, ({"op": "meta"},))
    fixture.states[0].callbacks.on_frame(
        IpcFrame(
            IpcMessageType.VM_DELTA,
            encode_ipc_json(ipc_vm_delta_to_json(stale)),
        )
    )
    assert len(observed) == observed_count
    assert fixture.supervisor.view_model_revision("metrics", "table") == 8
    request_frame = fixture.states[0].sent[-1]
    assert request_frame.message_type is IpcMessageType.VM_REQUEST
    request = ipc_vm_request_from_json(decode_ipc_json(request_frame.payload))
    assert request.reason is IpcVmRequestReason.DESYNC
    assert request.component == "table"

    recovered = make_ipc_vm_full("metrics", "table", 2, {"rows": []})
    fixture.states[0].callbacks.on_frame(
        IpcFrame(
            IpcMessageType.VM_FULL,
            encode_ipc_json(ipc_vm_full_to_json(recovered)),
        )
    )
    assert fixture.supervisor.view_model_revision("metrics", "table") == 2
    inspected = fixture.supervisor.inspect()["workers"]
    assert isinstance(inspected, list)
    assert inspected[0]["view_model_desyncs"] == 1
    assert inspected[0]["view_models"] == [
        {"component": "table", "revision": 2, "synchronized": True}
    ]
    fixture.supervisor.close()


def test_invalid_view_model_is_recoverable_and_restart_requests_revive() -> None:
    fixture = Fixture()
    fixture.add_and_start()
    fixture.hello()
    full = make_ipc_vm_full("metrics", "table", 5, {"rows": []})
    fixture.states[0].callbacks.on_frame(
        IpcFrame(
            IpcMessageType.VM_FULL,
            encode_ipc_json(ipc_vm_full_to_json(full)),
        )
    )
    corrupted = ipc_vm_full_to_json(full)
    corrupted["crc32"] = full.crc32 + 1
    fixture.states[0].callbacks.on_frame(
        IpcFrame(IpcMessageType.VM_FULL, encode_ipc_json(corrupted))
    )
    assert fixture.supervisor.status("metrics") is ViewWorkerStatus.RUNNING
    assert fixture.states[0].sent[-1].message_type is IpcMessageType.ERROR
    inspected = fixture.supervisor.inspect()["workers"]
    assert isinstance(inspected, list)
    assert inspected[0]["invalid_view_model_payloads"] == 1
    fixture.states[0].callbacks.on_frame(
        IpcFrame(
            IpcMessageType.VM_DELTA,
            encode_ipc_json(
                ipc_vm_delta_to_json(
                    IpcVmDelta(
                        "metrics", "table", 5, ({"op": "meta"},)
                    )
                )
            ),
        )
    )
    assert fixture.supervisor.view_model_revision("metrics", "table") == 6

    fixture.states[0].callbacks.on_exit(ViewWorkerExit(7, 0))
    fixture.advance(100)
    fixture.hello(1)
    revive_frame = fixture.states[1].sent[-1]
    assert revive_frame.message_type is IpcMessageType.VM_REQUEST
    revive = ipc_vm_request_from_json(decode_ipc_json(revive_frame.payload))
    assert revive.reason is IpcVmRequestReason.REVIVE
    assert revive.component == "table"
    assert fixture.supervisor.request_view_model(
        "metrics", "table", IpcVmRequestReason.RESIZE
    )
    resize = ipc_vm_request_from_json(
        decode_ipc_json(fixture.states[1].sent[-1].payload)
    )
    assert resize.reason is IpcVmRequestReason.RESIZE
    fixture.supervisor.close()
