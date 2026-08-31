"""Portable Win32 isolated-View transport seam coverage (RUN-017/023)."""

from __future__ import annotations

from collections.abc import Callable
import gc
import os
from pathlib import Path
import sys
import threading
import time
import weakref

import pytest

from avui.runtime import (
    Application,
    IpcEnqueueResult,
    IpcFrame,
    IpcFrameDecoder,
    IpcHello,
    IpcMessageType,
    IpcPeerRole,
    IpcProtocolVersion,
    ViewLifecycleMode,
    ViewWorkerConfig,
    ViewWorkerStatus,
    ViewWorkerSupervisor,
    ViewWorkerTransportCallbacks,
    VirtualClock,
    ViewWorkerProcessOptions,
    WindowsViewWorkerTransport,
    WindowsWorkerRead,
    WindowsWorkerReadStatus,
    decode_ipc_json,
    encode_ipc_frame,
    encode_ipc_json,
    ipc_hello_to_json,
    make_windows_view_worker_spawner,
)
from avui.runtime._win32_worker_process import (
    _IO_COUNTERS,
    _JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
    _PROCESS_INFORMATION,
    _SECURITY_ATTRIBUTES,
    _STARTUPINFOEXW,
    _command_line,
    _effective_environment,
    _environment_block,
)


class FakeWindowsWorkerProcess:
    def __init__(self, process_id: int = 7001) -> None:
        self._pid = process_id
        self._condition = threading.Condition()
        self._incoming = bytearray()
        self._pipe_closed = False
        self._done = False
        self._exit_code = 0
        self.writes: list[bytes] = []
        self.terminate_process_calls = 0
        self.terminate_job_calls = 0
        self.close_calls = 0

    @property
    def pid(self) -> int:
        return self._pid

    def feed(self, data: bytes) -> None:
        with self._condition:
            self._incoming.extend(data)
            self._condition.notify_all()

    def finish(self, exit_code: int = 0) -> None:
        with self._condition:
            self._exit_code = exit_code
            self._done = True
            self._pipe_closed = True
            self._condition.notify_all()

    def read(self, max_bytes: int) -> WindowsWorkerRead:
        with self._condition:
            if self._incoming:
                amount = min(max_bytes, len(self._incoming))
                selected = bytes(self._incoming[:amount])
                del self._incoming[:amount]
                return WindowsWorkerRead(
                    WindowsWorkerReadStatus.DATA, selected
                )
            if self._pipe_closed:
                return WindowsWorkerRead(
                    WindowsWorkerReadStatus.END_OF_STREAM
                )
        return WindowsWorkerRead(WindowsWorkerReadStatus.WOULD_BLOCK)

    def write(self, data: bytes) -> None:
        with self._condition:
            if self._pipe_closed:
                raise OSError("pipe closed")
            self.writes.append(data)
            self._condition.notify_all()

    def wait(self, timeout_ms: int) -> bool:
        with self._condition:
            if not self._done:
                self._condition.wait(timeout_ms / 1000)
            return self._done

    def exit_code(self) -> int:
        with self._condition:
            return self._exit_code

    def terminate_process(self) -> None:
        with self._condition:
            self.terminate_process_calls += 1

    def terminate_job(self) -> None:
        with self._condition:
            self.terminate_job_calls += 1
            self._done = True
            self._pipe_closed = True
            self._condition.notify_all()

    def close(self) -> None:
        with self._condition:
            self.close_calls += 1
            self._done = True
            self._pipe_closed = True
            self._condition.notify_all()


def _wait_until(
    application: Application,
    predicate: Callable[[], bool],
    timeout: float = 3.0,
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        application.drain(4096)
        if predicate():
            return
        time.sleep(0.002)
    application.drain(4096)
    assert predicate()


def _fixture() -> tuple[
    Application,
    VirtualClock,
    ViewWorkerSupervisor,
    FakeWindowsWorkerProcess,
]:
    clock = VirtualClock()
    application = Application("windows-worker", clock)
    application.views.set_mode(ViewLifecycleMode.ISOLATION_WARMTH)
    application.views.add("metrics")
    process = FakeWindowsWorkerProcess()
    supervisor = ViewWorkerSupervisor(
        application.views,
        application.scheduler,
        clock,
        "run-windows",
        make_windows_view_worker_spawner(
            application.queue, launcher=lambda _config: process
        ),
    )
    supervisor.add(
        ViewWorkerConfig(
            "metrics",
            "view:metrics",
            ("worker.exe", "--serve"),
            "sha256:theme",
            restart_max_attempts=0,
        )
    )
    return application, clock, supervisor, process


def _hello(process: FakeWindowsWorkerProcess) -> None:
    hello = IpcHello(
        IpcPeerRole.VIEW_WORKER,
        "view:metrics",
        process.pid,
        IpcProtocolVersion(1, 0),
        ("codec:json", "heartbeat"),
    )
    encoded = encode_ipc_frame(
        IpcFrame(
            IpcMessageType.HELLO,
            encode_ipc_json(ipc_hello_to_json(hello)),
        )
    )
    midpoint = len(encoded) // 2
    process.feed(encoded[:midpoint])
    process.feed(encoded[midpoint:])


def test_windows_seam_handshake_and_final_frame_precede_exit() -> None:
    application, _clock, supervisor, process = _fixture()
    observed: list[IpcFrame] = []
    supervisor.add_frame_observer(
        lambda _view_id, frame: observed.append(frame)
    )
    supervisor.start("metrics")
    _hello(process)
    _wait_until(
        application,
        lambda: supervisor.status("metrics") is ViewWorkerStatus.RUNNING
        and bool(process.writes),
    )
    decoded = IpcFrameDecoder().feed(process.writes[0])
    assert decoded.frames[0].message_type is IpcMessageType.WELCOME

    metric = encode_ipc_frame(
        IpcFrame(
            IpcMessageType.METRIC,
            encode_ipc_json(
                {"$schema": "avui.ipc.test-metric/v1", "value": 42}
            ),
        )
    )
    process.feed(metric)
    process.finish(7)
    _wait_until(
        application,
        lambda: supervisor.status("metrics") is ViewWorkerStatus.EXHAUSTED
        and any(
            frame.message_type is IpcMessageType.METRIC
            for frame in observed
        ),
    )
    assert process.terminate_job_calls == 1
    supervisor.close()
    assert process.close_calls == 1


def test_windows_seam_shutdown_escalates_leader_then_job() -> None:
    application, clock, supervisor, process = _fixture()
    supervisor.start("metrics")
    _hello(process)
    _wait_until(
        application,
        lambda: supervisor.status("metrics") is ViewWorkerStatus.RUNNING
    )

    supervisor.stop("metrics", "test shutdown")
    _wait_until(application, lambda: len(process.writes) >= 2)
    decoded = IpcFrameDecoder().feed(process.writes[-1])
    assert decoded.frames[0].message_type is IpcMessageType.CONTROL
    clock.advance(3_000)
    application.drain(4096)
    assert process.terminate_process_calls == 1
    assert process.terminate_job_calls == 0
    clock.advance(3_000)
    _wait_until(
        application,
        lambda: supervisor.status("metrics") is ViewWorkerStatus.STOPPED
    )
    assert process.terminate_job_calls >= 1
    supervisor.close()


def test_windows_transport_close_is_terminal_and_exhaustive() -> None:
    class HostileProcess(FakeWindowsWorkerProcess):
        def terminate_job(self) -> None:
            super().terminate_job()
            raise RuntimeError("job termination failed")

        def close(self) -> None:
            super().close()
            raise OSError("process handle close failed")

    class CallbackOwner:
        def on_frame(self, _frame: IpcFrame) -> None:
            raise AssertionError("closed transport delivered a frame")

        def on_error(self, _error: object) -> None:
            raise AssertionError("closed transport delivered a decode error")

        def on_exit(self, _exit: object) -> None:
            raise AssertionError("closed transport delivered an exit")

    process = HostileProcess()
    owner = CallbackOwner()
    owner_ref = weakref.ref(owner)
    callbacks = ViewWorkerTransportCallbacks(
        owner.on_frame,
        owner.on_error,
        owner.on_exit,
    )
    transport = WindowsViewWorkerTransport(
        Application("windows-close").queue,
        process,
        callbacks,
        ViewWorkerProcessOptions(),
    )

    with pytest.raises(
        BaseExceptionGroup, match="Windows worker transport close failed"
    ) as caught:
        transport.close()

    assert [str(error) for error in caught.value.exceptions] == [
        "job termination failed",
        "process handle close failed",
    ]
    assert process.terminate_job_calls == 1
    assert process.close_calls == 1
    assert transport._closed
    assert transport._closing
    assert transport._queue is None
    assert transport._callbacks is None
    assert transport.send(IpcFrame(IpcMessageType.PING, b"")) is (
        IpcEnqueueResult.BACKPRESSURE
    )
    transport.request_terminate()
    transport.force_kill()
    transport.close()
    assert process.terminate_job_calls == 1
    assert process.close_calls == 1

    del callbacks, owner
    gc.collect()
    assert owner_ref() is None


def test_windows_native_pure_helpers_preserve_argv_and_environment() -> None:
    assert _command_line(("worker.exe", "", 'a b', 'c\\\"d')) == (
        'worker.exe "" "a b" "c\\\\\\\"d"'
    )
    effective = _effective_environment(
        {"Path": "old", "=C:": "C:\\work"},
        {"PATH": "new", "AVUI_WORKER_VIEW_ID": "metrics"},
    )
    assert effective["path"] == ("PATH", "new")
    block = _environment_block(effective)
    assert "Path=old" not in block
    assert "PATH=new\x00" in block
    assert block.endswith("\x00\x00")


def test_windows_native_structures_have_fixed_width_abi_layouts() -> None:
    import ctypes

    pointer_bytes = ctypes.sizeof(ctypes.c_void_p)
    assert ctypes.sizeof(_SECURITY_ATTRIBUTES) == (
        24 if pointer_bytes == 8 else 12
    )
    assert ctypes.sizeof(_PROCESS_INFORMATION) == (
        24 if pointer_bytes == 8 else 16
    )
    assert ctypes.sizeof(_STARTUPINFOEXW) == (
        112 if pointer_bytes == 8 else 72
    )
    assert ctypes.sizeof(_IO_COUNTERS) == 48
    assert ctypes.sizeof(_JOBOBJECT_EXTENDED_LIMIT_INFORMATION) == (
        144 if pointer_bytes == 8 else 112
    )


def test_windows_worker_read_has_closed_typed_states() -> None:
    assert WindowsWorkerRead(
        WindowsWorkerReadStatus.DATA, b"x"
    ).data == b"x"
    for status, data in (
        (WindowsWorkerReadStatus.DATA, b""),
        (WindowsWorkerReadStatus.WOULD_BLOCK, b"x"),
        (WindowsWorkerReadStatus.END_OF_STREAM, b"x"),
    ):
        try:
            WindowsWorkerRead(status, data)
        except ValueError:
            pass
        else:
            raise AssertionError("invalid Windows read state was accepted")


@pytest.mark.skipif(os.name != "nt", reason="requires native Windows Jobs")
def test_native_windows_worker_handshake_stdio_cwd_and_exit(
    tmp_path: Path,
) -> None:
    helper = Path(__file__).parent / "helpers" / "view_worker_process_helper.py"
    clock = VirtualClock()
    application = Application("native-windows-worker", clock)
    application.views.set_mode(ViewLifecycleMode.ISOLATION_WARMTH)
    application.views.add("metrics")
    supervisor = ViewWorkerSupervisor(
        application.views,
        application.scheduler,
        clock,
        "run-native-windows",
        make_windows_view_worker_spawner(application.queue),
    )
    observed: list[IpcFrame] = []
    supervisor.add_frame_observer(
        lambda _view_id, frame: observed.append(frame)
    )
    supervisor.add(
        ViewWorkerConfig(
            "metrics",
            "view:metrics",
            (sys.executable, str(helper), "healthy"),
            "sha256:theme",
            cwd=str(tmp_path),
            env={"PYTHONPATH": str(Path(__file__).parents[1])},
        )
    )
    supervisor.start("metrics")
    _wait_until(
        application,
        lambda: supervisor.status("metrics") is ViewWorkerStatus.RUNNING
        and any(
            frame.message_type is IpcMessageType.METRIC
            for frame in observed
        ),
        timeout=10.0,
    )
    metric = next(
        frame
        for frame in observed
        if frame.message_type is IpcMessageType.METRIC
    )
    payload = decode_ipc_json(metric.payload)
    assert payload["stdio_isatty"] == [False, False, False]
    assert payload["cwd"] == str(tmp_path)
    supervisor.stop("metrics", "test complete")
    _wait_until(
        application,
        lambda: supervisor.status("metrics") is ViewWorkerStatus.STOPPED,
        timeout=10.0,
    )
    supervisor.close()
