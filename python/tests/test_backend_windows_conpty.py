"""Hosted-child Python ConPTY state, lifecycle, and native-seam coverage."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
import asyncio
import ctypes
import gc
import os
from pathlib import Path
import sys
import threading
import time
import weakref

import pytest

from avui.backend import (
    HostedTerminalError,
    HostedTerminalErrorKind,
    HostedTerminalReadStatus,
    HostedTerminalSession,
    HostedTerminalSpec,
)
from avui.backend import _win32_conpty
from avui.backend.windows_conpty import (
    _ConptyApiError,
    _ConptyNativeProcess,
    _HostedTerminalBuffers,
    _make_conpty_hosted_terminal,
    _quote_windows_argument,
    _windows_command_line,
    _windows_environment_block,
    make_conpty_hosted_terminal,
)
from avui.core import Size


def wait_until(predicate: Callable[[], bool], timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError("timed out waiting for hosted-terminal state")
        time.sleep(0.002)


def collect_until(
    session: HostedTerminalSession,
    expected: bytes,
    timeout: float = 10.0,
) -> bytes:
    output = bytearray()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        session.wait_for_activity(100)
        while True:
            selected = session.read_output(65536)
            if selected.status is HostedTerminalReadStatus.DATA:
                output.extend(selected.data)
                if expected in output:
                    return bytes(output)
                continue
            if selected.status is HostedTerminalReadStatus.FAILED:
                raise AssertionError(selected.error)
            break
    return bytes(output)


class FakeConptyProcess:
    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._output: deque[bytes | BaseException | None] = deque()
        self._exit_ready = threading.Event()
        self.input_closed = threading.Event()
        self.writes: list[bytes] = []
        self.resizes: list[Size] = []
        self.operations: list[str] = []
        self.terminated = False
        self.pseudo_closed = False
        self.output_closed = False
        self.closed = False
        self.selected_exit_code = 0
        self.write_error: BaseException | None = None

    def feed_output(self, value: bytes | BaseException) -> None:
        with self._condition:
            self._output.append(value)
            self._condition.notify_all()

    def finish(self, code: int = 0) -> None:
        self.selected_exit_code = code
        self._exit_ready.set()

    def write_input(self, data: bytes) -> int:
        self.operations.append("write_input")
        if self.write_error is not None:
            raise self.write_error
        self.writes.append(data)
        return len(data)

    def close_input(self) -> None:
        if not self.input_closed.is_set():
            self.operations.append("close_input")
            self.input_closed.set()

    def read_output(self, max_bytes: int) -> bytes:
        with self._condition:
            if not self._condition.wait_for(lambda: bool(self._output), 2.0):
                raise _ConptyApiError("injected output timeout", 1460)
            selected = self._output.popleft()
        if isinstance(selected, BaseException):
            raise selected
        return b"" if selected is None else selected[:max_bytes]

    def close_output(self) -> None:
        if not self.output_closed:
            self.operations.append("close_output")
            self.output_closed = True

    def wait_process(self) -> int:
        self.operations.append("wait_process")
        if not self._exit_ready.wait(2.0):
            raise _ConptyApiError("injected process wait", 1460)
        return self.selected_exit_code

    def resize(self, size: Size) -> None:
        self.operations.append("resize")
        self.resizes.append(size)

    def terminate_tree(self) -> None:
        if not self.terminated:
            self.operations.append("terminate_tree")
            self.terminated = True
            self.finish(1)

    def close_pseudo_console(self) -> None:
        if self.pseudo_closed:
            return
        self.operations.append("close_pseudo")
        self.pseudo_closed = True
        with self._condition:
            self._output.append(None)
            self._condition.notify_all()

    def close(self) -> None:
        if self.closed:
            return
        self.operations.append("close")
        self.closed = True
        self.close_input()
        self.close_pseudo_console()
        self.close_output()
        self.finish(1)


class FakeConptyApi:
    def __init__(
        self,
        process: _ConptyNativeProcess | None = None,
        failure: BaseException | None = None,
    ) -> None:
        self.process = process if process is not None else FakeConptyProcess()
        self.failure = failure
        self.specs: list[HostedTerminalSpec] = []

    def start(self, spec: HostedTerminalSpec) -> _ConptyNativeProcess:
        self.specs.append(spec)
        if self.failure is not None:
            raise self.failure
        return self.process


class InvalidConptyApi:
    def start(self, spec: HostedTerminalSpec) -> _ConptyNativeProcess:
        return object()  # type: ignore[return-value]


def test_spec_is_closed_utf8_immutable_and_bounded() -> None:
    source_env = {"NAME": "value"}
    spec = HostedTerminalSpec(
        ["child", "argument"],  # type: ignore[arg-type]
        cwd="work",
        env=source_env,
        env_clear=True,
        initial_size=Size(90, 30),
        max_pending_input_bytes=16,
        max_pending_output_bytes=32,
    )
    source_env["NAME"] = "changed"
    assert spec.argv == ("child", "argument")
    assert dict(spec.env) == {"NAME": "value"}
    with pytest.raises(TypeError):
        spec.env["NEW"] = "value"  # type: ignore[index]

    invalid = (
        {"argv": ()},
        {"argv": ("",)},
        {"argv": ("child\x00bad",)},
        {"argv": ("child", "\ud800")},
        {"argv": ("child",), "cwd": "bad\x00cwd"},
        {"argv": ("child",), "env": {"BAD=NAME": "value"}},
        {"argv": ("child",), "initial_size": Size(32768, 24)},
        {"argv": ("child",), "max_pending_output_bytes": 0},
    )
    for kwargs in invalid:
        with pytest.raises(HostedTerminalError) as captured:
            HostedTerminalSpec(**kwargs)
        assert captured.value.kind is HostedTerminalErrorKind.INVALID_ARGUMENT
        assert captured.value.operation == "configure"

    with pytest.raises(HostedTerminalError, match="32766 UTF-16"):
        HostedTerminalSpec(("x" * 32767,))


def test_windows_command_line_and_environment_are_exact_and_direct() -> None:
    argv = ("child", "a b", 'quote"slash\\', "", "plain")
    assert _windows_command_line(argv) == 'child "a b" "quote\\"slash\\\\" "" plain'
    assert _quote_windows_argument("trailing\\") == "trailing\\"

    spec = HostedTerminalSpec(("child",), env={"PATH": "new"})
    block = _windows_environment_block(
        spec,
        {"Path": "old", "KEEP": "yes", "=C:": "C:\\working"},
    )
    assert block.endswith("\x00\x00")
    entries = block[:-1].split("\x00")
    assert "PATH=new" in entries
    assert "Path=old" not in entries
    assert "KEEP=yes" in entries
    assert "=C:=C:\\working" in entries

    cleared = HostedTerminalSpec(("child",), env_clear=True)
    assert _windows_environment_block(cleared, {"DROP": "yes"}) == "\x00\x00"


def test_buffers_reject_input_atomically_then_drain_before_eof() -> None:
    buffers = _HostedTerminalBuffers(5, 16)
    assert buffers.enqueue_input(b"abc")
    assert buffers.enqueue_input(b"de")
    assert not buffers.enqueue_input(b"f")
    assert buffers.pending_input_bytes == 5
    assert buffers.input_bytes_rejected == 1
    buffers.close_input(discard_pending=False)
    assert buffers.wait_take_input() == b"abc"
    assert buffers.wait_take_input() == b"de"
    assert buffers.wait_take_input() is None
    with pytest.raises(HostedTerminalError) as captured:
        buffers.enqueue_input(b"x")
    assert captured.value.kind is HostedTerminalErrorKind.INVALID_STATE


def test_buffers_chunk_output_wait_eof_and_sticky_failures() -> None:
    buffers = _HostedTerminalBuffers(8, 6)
    assert not buffers.wait_for_activity(0)
    assert buffers.read_output(4).status is HostedTerminalReadStatus.WOULD_BLOCK
    assert buffers.append_output(b"abcdef")
    assert buffers.wait_for_activity(0)
    first = buffers.read_output(2)
    assert first.status is HostedTerminalReadStatus.DATA
    assert first.data == b"ab"
    assert buffers.pending_output_bytes == 4
    assert buffers.append_output(b"12")
    assert buffers.read_output(16).data == b"cdef12"
    buffers.mark_output_eof()
    assert buffers.read_output(1).status is HostedTerminalReadStatus.END_OF_STREAM

    overflow = _HostedTerminalBuffers(8, 4)
    assert overflow.append_output(b"abcd")
    assert not overflow.append_output(b"e")
    failed = overflow.read_output(8)
    assert failed.status is HostedTerminalReadStatus.FAILED
    assert "4 bytes" in failed.error
    overflow.mark_output_failure("must not replace overflow")
    assert "4 bytes" in overflow.read_output(8).error

    io_failed = _HostedTerminalBuffers(8, 8)
    io_failed.mark_output_failure("injected I/O failure")
    assert io_failed.wait_for_activity(0)
    assert io_failed.read_output(8).error == "injected I/O failure"
    with pytest.raises(HostedTerminalError):
        io_failed.read_output(0)
    with pytest.raises(HostedTerminalError):
        io_failed.wait_for_activity(-1)


# Covers AVUI-BCK-009: a hosted ConPTY child session transports
# input, output, resize, exit, and async wake with bounded I/O.
def test_session_transports_input_output_resize_exit_and_async_wake() -> None:
    process = FakeConptyProcess()
    api = FakeConptyApi(process)
    session = _make_conpty_hosted_terminal(
        HostedTerminalSpec(("child", "arg")),
        api,
    )
    try:
        assert api.specs[0].argv == ("child", "arg")
        assert session.running
        assert session.write_input(b"hello")
        wait_until(lambda: process.writes == [b"hello"])
        session.resize(Size(101, 33))
        assert process.resizes == [Size(101, 33)]

        async def receive() -> None:
            timer = threading.Timer(0.01, lambda: process.feed_output(b"ready"))
            timer.start()
            try:
                assert await session.wait_for_activity_async(1000)
            finally:
                timer.join()

        asyncio.run(receive())
        assert session.read_output(2).data == b"re"
        assert session.read_output(8).data == b"ady"
        session.close_input()
        assert process.input_closed.wait(1.0)
        process.finish(7)
        wait_until(lambda: not session.running)
        assert session.wait_for_activity(1000)
        assert session.read_output(8).status is HostedTerminalReadStatus.END_OF_STREAM
    finally:
        session.close()
    session.close()
    assert session.exit_code == 7
    assert process.closed
    assert process.operations.count("close") == 1


def test_session_backpressure_close_input_and_invalid_state_are_typed() -> None:
    process = FakeConptyProcess()
    session = _make_conpty_hosted_terminal(
        HostedTerminalSpec(("child",), max_pending_input_bytes=5),
        FakeConptyApi(process),
    )
    try:
        assert not session.write_input(b"abcdef")
        assert session.input_bytes_rejected == 6
        session.close_input()
        assert session.write_input(b"")
        with pytest.raises(HostedTerminalError) as captured:
            session.write_input(b"x")
        assert captured.value.kind is HostedTerminalErrorKind.INVALID_STATE
        process.finish()
        wait_until(lambda: not session.running)
    finally:
        session.close()
    with pytest.raises(HostedTerminalError) as stopped:
        session.resize(Size(80, 24))
    assert stopped.value.kind is HostedTerminalErrorKind.INVALID_STATE


def test_output_overflow_and_worker_failure_terminate_without_dropping_vt() -> None:
    overflow_process = FakeConptyProcess()
    overflow = _make_conpty_hosted_terminal(
        HostedTerminalSpec(("child",), max_pending_output_bytes=4),
        FakeConptyApi(overflow_process),
    )
    overflow_process.feed_output(b"abcde")
    assert overflow.wait_for_activity(1000)
    failed = overflow.read_output(8)
    assert failed.status is HostedTerminalReadStatus.FAILED
    assert "4 bytes" in failed.error
    wait_until(lambda: overflow_process.terminated)
    overflow.close()

    failed_process = FakeConptyProcess()
    failed_session = _make_conpty_hosted_terminal(
        HostedTerminalSpec(("child",)),
        FakeConptyApi(failed_process),
    )
    failed_process.feed_output(RuntimeError("secret child text"))
    assert failed_session.wait_for_activity(1000)
    read = failed_session.read_output(8)
    assert read.status is HostedTerminalReadStatus.FAILED
    assert "RuntimeError" in read.error
    assert "secret child text" not in read.error
    wait_until(lambda: failed_process.terminated)
    failed_session.close()

    input_process = FakeConptyProcess()
    input_process.write_error = _ConptyApiError("injected input write", 29)
    input_failed = _make_conpty_hosted_terminal(
        HostedTerminalSpec(("child",)),
        FakeConptyApi(input_process),
    )
    assert input_failed.write_input(b"input")
    assert input_failed.wait_for_activity(1000)
    input_read = input_failed.read_output(8)
    assert input_read.status is HostedTerminalReadStatus.FAILED
    assert "injected input write" in input_read.error
    wait_until(lambda: input_process.terminated)
    input_failed.close()


def test_close_is_concurrent_idempotent_and_finalizer_owns_child_tree() -> None:
    process = FakeConptyProcess()
    session = _make_conpty_hosted_terminal(
        HostedTerminalSpec(("child",)),
        FakeConptyApi(process),
    )
    closers = [threading.Thread(target=session.close) for _ in range(2)]
    for closer in closers:
        closer.start()
    for closer in closers:
        closer.join(2.0)
        assert not closer.is_alive()
    assert process.terminated
    assert process.closed
    assert process.operations.count("terminate_tree") == 1
    assert process.operations.count("close") == 1

    finalized_process = FakeConptyProcess()
    finalized = _make_conpty_hosted_terminal(
        HostedTerminalSpec(("child",)),
        FakeConptyApi(finalized_process),
    )
    reference = weakref.ref(finalized)
    del finalized
    gc.collect()
    assert reference() is None
    assert finalized_process.terminated
    assert finalized_process.closed


def test_native_start_failures_are_distinct_and_safe() -> None:
    unavailable = FakeConptyApi(
        failure=_ConptyApiError(
            "injected qualification",
            50,
            unavailable=True,
        )
    )
    with pytest.raises(HostedTerminalError) as missing:
        _make_conpty_hosted_terminal(HostedTerminalSpec(("child",)), unavailable)
    assert missing.value.kind is HostedTerminalErrorKind.UNAVAILABLE

    failed = FakeConptyApi(failure=RuntimeError("secret spawn detail"))
    with pytest.raises(HostedTerminalError) as spawn:
        _make_conpty_hosted_terminal(HostedTerminalSpec(("child",)), failed)
    assert spawn.value.kind is HostedTerminalErrorKind.SPAWN_FAILED
    assert "RuntimeError" in str(spawn.value)
    assert "secret spawn detail" not in str(spawn.value)

    with pytest.raises(HostedTerminalError, match="invalid process"):
        _make_conpty_hosted_terminal(
            HostedTerminalSpec(("child",)),
            InvalidConptyApi(),
        )


def test_native_structures_and_platform_factory_boundary() -> None:
    assert ctypes.sizeof(_win32_conpty._COORD) == 4
    pointer_bytes = ctypes.sizeof(ctypes.c_void_p)
    assert ctypes.sizeof(_win32_conpty._PROCESS_INFORMATION) == (
        24 if pointer_bytes == 8 else 16
    )
    assert ctypes.sizeof(_win32_conpty._STARTUPINFOEXW) == (
        112 if pointer_bytes == 8 else 72
    )
    assert ctypes.sizeof(_win32_conpty._JOBOBJECT_EXTENDED_LIMIT_INFORMATION) == (
        144 if pointer_bytes == 8 else 112
    )
    if os.name != "nt":
        with pytest.raises(HostedTerminalError) as captured:
            make_conpty_hosted_terminal(HostedTerminalSpec((sys.executable,)))
        assert captured.value.kind is HostedTerminalErrorKind.UNAVAILABLE
    else:
        import avui.backend as backend_module

        assert backend_module.make_conpty_hosted_terminal is not None


@pytest.mark.skipif(os.name != "nt", reason="requires native Windows ConPTY")
def test_native_conpty_preserves_argv_environment_output_and_exit() -> None:
    script = (
        "import os,sys;"
        "print(repr(sys.argv[1:]), flush=True);"
        "print(os.environ.get('AVUI_CONPTY_VALUE'), flush=True)"
    )
    spec = HostedTerminalSpec(
        (sys.executable, "-u", "-c", script, "a b", 'quote"slash\\', ""),
        env={"AVUI_CONPTY_VALUE": "exact-value"},
        env_clear=False,
    )
    session = make_conpty_hosted_terminal(spec)
    output = bytearray()
    try:
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            session.wait_for_activity(100)
            selected = session.read_output(65536)
            if selected.status is HostedTerminalReadStatus.DATA:
                output.extend(selected.data)
            elif selected.status is HostedTerminalReadStatus.END_OF_STREAM:
                break
            elif selected.status is HostedTerminalReadStatus.FAILED:
                pytest.fail(selected.error)
        wait_until(lambda: not session.running, 10.0)
    finally:
        session.close()
    decoded = output.decode("utf-8", "replace")
    assert "['a b', 'quote\"slash\\\\', '']" in decoded
    assert "exact-value" in decoded
    assert session.exit_code == 0


@pytest.mark.skipif(os.name != "nt", reason="requires native Windows ConPTY")
def test_native_conpty_hosts_interactive_input_resize_and_exit() -> None:
    script = r"""
import ctypes
import sys

from ctypes import wintypes

class COORD(ctypes.Structure):
    _fields_ = [("X", wintypes.SHORT), ("Y", wintypes.SHORT)]

class SMALL_RECT(ctypes.Structure):
    _fields_ = [
        ("Left", wintypes.SHORT),
        ("Top", wintypes.SHORT),
        ("Right", wintypes.SHORT),
        ("Bottom", wintypes.SHORT),
    ]

class INFO(ctypes.Structure):
    _fields_ = [
        ("dwSize", COORD),
        ("dwCursorPosition", COORD),
        ("wAttributes", wintypes.WORD),
        ("srWindow", SMALL_RECT),
        ("dwMaximumWindowSize", COORD),
    ]

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.GetStdHandle.argtypes = [wintypes.DWORD]
kernel32.GetStdHandle.restype = wintypes.HANDLE
kernel32.GetConsoleScreenBufferInfo.argtypes = [
    wintypes.HANDLE,
    ctypes.POINTER(INFO),
]
kernel32.GetConsoleScreenBufferInfo.restype = wintypes.BOOL
handle = kernel32.GetStdHandle(ctypes.c_uint32(-11).value)

def size():
    selected = INFO()
    if not kernel32.GetConsoleScreenBufferInfo(handle, ctypes.byref(selected)):
        raise OSError(ctypes.get_last_error())
    return selected.dwSize.X, selected.dwSize.Y

print("ready:%dx%d" % size(), flush=True)
for line in sys.stdin:
    selected = line.rstrip("\r\n")
    if selected == "size":
        print("size:%dx%d" % size(), flush=True)
    elif selected == "exit":
        print("bye", flush=True)
        break
    else:
        print("echo:" + selected, flush=True)
"""
    session = make_conpty_hosted_terminal(
        HostedTerminalSpec(
            (sys.executable, "-u", "-c", script),
            initial_size=Size(41, 13),
        )
    )
    try:
        assert b"ready:41x13" in collect_until(session, b"ready:41x13")
        assert session.write_input(b"hello\r")
        assert b"echo:hello" in collect_until(session, b"echo:hello")
        session.resize(Size(55, 17))
        assert session.write_input(b"size\r")
        assert b"size:55x17" in collect_until(session, b"size:55x17")
        assert session.write_input(b"exit\r")
        session.close_input()
        assert b"bye" in collect_until(session, b"bye")
        wait_until(lambda: not session.running, 10.0)
    finally:
        session.close()
    assert session.exit_code == 0


@pytest.mark.skipif(os.name != "nt", reason="requires native Windows ConPTY")
def test_native_conpty_close_terminates_owned_descendants(tmp_path: Path) -> None:
    sentinel = tmp_path / "late-descendant.txt"
    grandchild = (
        "import pathlib,sys,time;"
        "time.sleep(0.7);"
        "pathlib.Path(sys.argv[1]).write_text('late', encoding='utf-8')"
    )
    parent = (
        "import subprocess,sys,time;"
        "subprocess.Popen([sys.executable,'-c',sys.argv[1],sys.argv[2]]);"
        "print('spawned', flush=True);"
        "time.sleep(60)"
    )
    session = make_conpty_hosted_terminal(
        HostedTerminalSpec(
            (sys.executable, "-u", "-c", parent, grandchild, str(sentinel))
        )
    )
    assert b"spawned" in collect_until(session, b"spawned")
    session.close()
    time.sleep(1.0)
    assert not sentinel.exists()
