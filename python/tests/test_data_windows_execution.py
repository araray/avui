"""Windows Job Object execution seam and native conditional coverage."""

from __future__ import annotations

import asyncio
from collections import deque
import ctypes
import json
import os
from pathlib import Path
import sys
import threading
import time

import pytest

from avui import Application
from avui.backend import HeadlessBackend
from avui.data import (
    CommandProvider,
    CommandSpec,
    CommandStreamProvider,
    ParserSpec,
    ProviderConfig,
    ProviderState,
    Sample,
)
from avui.data._win32_execution import (
    _INFINITE,
    _IO_COUNTERS,
    _JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
    _PROCESS_INFORMATION,
    _SECURITY_ATTRIBUTES,
    _STARTUPINFOEXW,
    _Win32ExecutionError,
    _WindowsOwnedProcess,
    _WindowsPipeRead,
    _WindowsPipeReadStatus,
    _WindowsProcessApi,
    _quote_windows_argument,
    _windows_command_line,
    _windows_environment_block,
    run_windows_process,
)
from avui.data.execution import (
    ExecOutcome,
    ExecSpec,
    ProcessCancellation,
    StderrDisposition,
    run_process,
)
from avui.runtime import ScopeKind
from avui.widgets import Label


class FakeWindowsProcess:
    def __init__(
        self,
        *,
        stdout: tuple[bytes | BaseException | None, ...] = (None,),
        stderr: tuple[bytes | BaseException | None, ...] = (None,),
        done: bool = True,
        selected_exit_code: int = 0,
    ) -> None:
        self.stdout = deque(stdout)
        self.stderr = deque(stderr)
        self.done = done
        self.selected_exit_code = selected_exit_code
        self.terminated = False
        self.closed = False
        self.waits: list[int] = []

    @staticmethod
    def _read(
        values: deque[bytes | BaseException | None],
        max_bytes: int,
    ) -> _WindowsPipeRead:
        if not values:
            return _WindowsPipeRead(_WindowsPipeReadStatus.WOULD_BLOCK)
        selected = values.popleft()
        if isinstance(selected, BaseException):
            raise selected
        if selected is None:
            return _WindowsPipeRead(_WindowsPipeReadStatus.END_OF_STREAM)
        if len(selected) > max_bytes:
            values.appendleft(selected[max_bytes:])
            selected = selected[:max_bytes]
        return _WindowsPipeRead(_WindowsPipeReadStatus.DATA, selected)

    def read_stdout(self, max_bytes: int) -> _WindowsPipeRead:
        if self.terminated and not self.stdout:
            return _WindowsPipeRead(_WindowsPipeReadStatus.END_OF_STREAM)
        return self._read(self.stdout, max_bytes)

    def read_stderr(self, max_bytes: int) -> _WindowsPipeRead:
        if self.terminated and not self.stderr:
            return _WindowsPipeRead(_WindowsPipeReadStatus.END_OF_STREAM)
        return self._read(self.stderr, max_bytes)

    def wait(self, timeout_ms: int) -> bool:
        self.waits.append(timeout_ms)
        if timeout_ms == _INFINITE:
            self.done = True
        return self.done

    def exit_code(self) -> int:
        if not self.done:
            raise _Win32ExecutionError("injected exit query", 259)
        return self.selected_exit_code

    def terminate_tree(self) -> None:
        self.terminated = True
        self.done = True
        self.stdout.clear()
        self.stderr.clear()

    def close(self) -> None:
        self.closed = True


class FakeWindowsApi:
    def __init__(
        self,
        process: _WindowsOwnedProcess | None = None,
        failure: BaseException | None = None,
    ) -> None:
        self.process = process or FakeWindowsProcess()
        self.failure = failure
        self.specs: list[ExecSpec] = []

    def start(self, spec: ExecSpec) -> _WindowsOwnedProcess:
        self.specs.append(spec)
        if self.failure is not None:
            raise self.failure
        return self.process


def _run_fake(
    spec: ExecSpec,
    api: _WindowsProcessApi,
    cancellation: ProcessCancellation | None = None,
    **kwargs: object,
):
    return run_windows_process(
        spec,
        cancellation or ProcessCancellation(),
        kwargs.get("on_stdout_chunk"),  # type: ignore[arg-type]
        kwargs.get("stderr_log"),  # type: ignore[arg-type]
        on_output_idle=kwargs.get("on_output_idle"),  # type: ignore[arg-type]
        retain_stdout=bool(kwargs.get("retain_stdout", True)),
        api=api,
    )


def test_windows_encoding_helpers_preserve_direct_argv_and_environment() -> None:
    spec = ExecSpec(
        ("child", "a b", 'quote"slash\\', "", "plain"),
        env={"PATH": "new"},
    )
    assert _windows_command_line(spec, {}) == (
        'child "a b" "quote\\"slash\\\\" "" plain'
    )
    assert _quote_windows_argument("trailing\\") == "trailing\\"

    block = _windows_environment_block(
        spec,
        {"Path": "old", "KEEP": "yes", "=C:": "C:\\work"},
    )
    entries = block[:-1].split("\x00")
    assert block.endswith("\x00\x00")
    assert "PATH=new" in entries and "Path=old" not in entries
    assert "KEEP=yes" in entries
    assert "=C:=C:\\work" in entries
    assert (
        _windows_environment_block(
            ExecSpec(("child",), env_clear=True),
            {"DROP": "yes"},
        )
        == "\x00\x00"
    )

    shell = ExecSpec(shell=True, shell_command="echo exact", env={"ComSpec": "x"})
    assert _windows_command_line(shell, {"COMSPEC": "old"}) == (
        'x /D /S /C "echo exact"'
    )


def test_windows_supervisor_streams_bounds_and_reports_exit() -> None:
    process = FakeWindowsProcess(
        stdout=(b"one", b"two", None),
        stderr=(b"warning", None),
        selected_exit_code=7,
    )
    chunks: list[bytes] = []
    logged: list[bytes] = []
    api = FakeWindowsApi(process)
    result = _run_fake(
        ExecSpec(("child",), stderr_mode=StderrDisposition.LOG),
        api,
        on_stdout_chunk=chunks.append,
        stderr_log=logged.append,
    )
    assert api.specs[0].argv == ("child",)
    assert result.outcome is ExecOutcome.EXITED
    assert result.exit_code == 7
    assert result.stdout_bytes == b"onetwo"
    assert result.stderr_head == b"warning"
    assert chunks == [b"one", b"two"]
    assert logged == [b"warning"]
    assert process.closed and not process.terminated

    streamed = _run_fake(
        ExecSpec(("child",)),
        FakeWindowsApi(FakeWindowsProcess(stdout=(b"value", None))),
        retain_stdout=False,
    )
    assert streamed.outcome is ExecOutcome.EXITED
    assert streamed.stdout_bytes == b""


def test_windows_supervisor_terminates_tree_on_bounds_and_callback_faults() -> None:
    truncated_process = FakeWindowsProcess(stdout=(b"abcdef", None))
    chunks: list[bytes] = []
    truncated = _run_fake(
        ExecSpec(("child",), max_output=4),
        FakeWindowsApi(truncated_process),
        on_stdout_chunk=chunks.append,
    )
    assert truncated.outcome is ExecOutcome.TRUNCATED
    assert truncated.stdout_bytes == b"abcd"
    assert chunks == [b"abcd"]
    assert truncated_process.terminated and truncated_process.closed

    failed_process = FakeWindowsProcess(stdout=(b"secret", None))

    def broken(_: bytes) -> None:
        raise RuntimeError("private callback detail")

    failed = _run_fake(
        ExecSpec(("child",)),
        FakeWindowsApi(failed_process),
        on_stdout_chunk=broken,
    )
    assert failed.outcome is ExecOutcome.SPAWN_FAILED
    assert failed.error == "stdout chunk sink failed: internal"
    assert "private callback detail" not in failed.error
    assert failed_process.terminated and failed_process.closed


def test_windows_supervisor_cancellation_timeout_and_failures_are_safe() -> None:
    cancellation = ProcessCancellation()
    cancelled_process = FakeWindowsProcess(done=False, stdout=(), stderr=())

    def request_cancel() -> None:
        cancellation.request()

    cancelled = _run_fake(
        ExecSpec(("child",), timeout_ms=60_000),
        FakeWindowsApi(cancelled_process),
        cancellation,
        on_output_idle=request_cancel,
    )
    assert cancelled.outcome is ExecOutcome.CANCELLED
    assert cancelled.error == "execution cancelled"
    assert cancelled_process.terminated and _INFINITE in cancelled_process.waits

    timed_process = FakeWindowsProcess(done=False, stdout=(), stderr=())
    timed = _run_fake(
        ExecSpec(("child",), timeout_ms=1),
        FakeWindowsApi(timed_process),
    )
    assert timed.outcome is ExecOutcome.TIMEOUT
    assert timed_process.terminated

    spawn = _run_fake(
        ExecSpec(("child",)),
        FakeWindowsApi(failure=RuntimeError("private native detail")),
    )
    assert spawn.outcome is ExecOutcome.SPAWN_FAILED
    assert "RuntimeError" in spawn.error
    assert "private native detail" not in spawn.error

    read_process = FakeWindowsProcess(
        stdout=(RuntimeError("private pipe detail"),),
    )
    read = _run_fake(ExecSpec(("child",)), FakeWindowsApi(read_process))
    assert read.outcome is ExecOutcome.SPAWN_FAILED
    assert "RuntimeError" in read.error
    assert "private pipe detail" not in read.error
    assert read_process.terminated


@pytest.mark.asyncio
async def test_scoped_command_provider_awaits_win32_supervisor_off_loop() -> None:
    process = FakeWindowsProcess(done=False, stdout=(), stderr=())
    api = FakeWindowsApi(process)
    entered = threading.Event()
    worker_thread = 0

    def execute(spec, cancellation, stdout, stderr):  # type: ignore[no-untyped-def]
        nonlocal worker_thread
        worker_thread = threading.get_ident()
        entered.set()
        return run_windows_process(
            spec,
            cancellation,
            stdout,
            stderr,
            on_output_idle=None,
            retain_stdout=True,
            api=api,
        )

    app = Application(
        id="scoped-win32-command",
        backend=HeadlessBackend(),
        blocking_workers=1,
        blocking_queue_capacity=1,
    )
    app.set_root(Label("Win32 command"))
    provider = CommandProvider(
        ProviderConfig("command", timeout_ms=60_000, jitter=0.0),
        CommandSpec(("child",), parser=ParserSpec("jsonl")),
        execute=execute,
    )
    app.providers.add(provider)
    loop_thread = threading.get_ident()

    running = asyncio.create_task(app.run_until_stopped())
    try:
        for _ in range(300):
            if entered.is_set():
                break
            await asyncio.sleep(0.005)
        else:
            pytest.fail("portable Win32 command supervisor did not start")
        scope = provider.provider_scope
        counters = app.providers.application.async_runtime.counters(scope)
        assert scope.kind is ScopeKind.PROVIDER
        assert counters.active == 2
        assert counters.active_timers == 1
        assert worker_thread not in {0, loop_thread}
        assert app.workers.counters.submitted == 1
        assert app.workers.counters.active == 1
    finally:
        app.stop(reason="cancel scoped Win32 command")

    assert await asyncio.wait_for(running, timeout=2) == 0
    assert process.terminated and process.closed
    assert provider.state is ProviderState.STOPPED
    assert scope.torn_down
    assert app.workers.counters.cancelled == 1


@pytest.mark.asyncio
async def test_scoped_command_stream_preserves_win32_incremental_delivery() -> None:
    process = FakeWindowsProcess(
        done=False,
        stdout=(b'{"state":"streaming","value":7}\n',),
        stderr=(),
    )
    api = FakeWindowsApi(process)
    entered = threading.Event()
    worker_thread = 0

    def execute(  # type: ignore[no-untyped-def]
        spec,
        cancellation,
        stdout,
        stderr,
        output_idle,
    ):
        nonlocal worker_thread
        worker_thread = threading.get_ident()
        entered.set()
        return run_windows_process(
            spec,
            cancellation,
            stdout,
            stderr,
            on_output_idle=output_idle,
            retain_stdout=False,
            api=api,
        )

    app = Application(
        id="scoped-win32-stream",
        backend=HeadlessBackend(),
        blocking_workers=1,
        blocking_queue_capacity=1,
    )
    app.set_root(Label("Win32 command stream"))
    provider = CommandStreamProvider(
        ProviderConfig("stream", timeout_ms=60_000, jitter=0.0),
        CommandSpec(("child",), parser=ParserSpec("jsonl")),
        execute=execute,
    )
    samples: list[Sample] = []
    app.providers.add(provider)
    app.providers.subscribe("stream", samples.append)
    loop_thread = threading.get_ident()

    running = asyncio.create_task(app.run_until_stopped())
    try:
        for _ in range(400):
            if samples:
                break
            await asyncio.sleep(0.005)
        else:
            pytest.fail("portable Win32 stream did not emit incrementally")
        scope = provider.provider_scope
        counters = app.providers.application.async_runtime.counters(scope)
        assert entered.is_set()
        assert samples[0].value == [{"state": "streaming", "value": 7}]
        assert provider.stream_counters.records == 1
        assert provider.stream_counters.time_flushes == 1
        assert counters.active == 2
        assert counters.active_timers == 1
        assert worker_thread not in {0, loop_thread}
        assert app.workers.counters.submitted == 1
        assert app.workers.counters.active == 1
    finally:
        app.stop(reason="cancel scoped Win32 stream")

    assert await asyncio.wait_for(running, timeout=2) == 0
    assert process.terminated and process.closed
    assert provider.state is ProviderState.STOPPED
    assert scope.torn_down
    assert app.workers.counters.cancelled == 1


def test_windows_native_structures_have_fixed_width_abi_layouts() -> None:
    pointer_bytes = ctypes.sizeof(ctypes.c_void_p)
    assert ctypes.sizeof(_SECURITY_ATTRIBUTES) == (24 if pointer_bytes == 8 else 12)
    assert ctypes.sizeof(_PROCESS_INFORMATION) == (24 if pointer_bytes == 8 else 16)
    assert ctypes.sizeof(_STARTUPINFOEXW) == (112 if pointer_bytes == 8 else 72)
    assert ctypes.sizeof(_IO_COUNTERS) == 48
    assert ctypes.sizeof(_JOBOBJECT_EXTENDED_LIMIT_INFORMATION) == (
        144 if pointer_bytes == 8 else 112
    )


@pytest.mark.skipif(os.name != "nt", reason="requires native Windows Job Objects")
def test_native_windows_execution_preserves_argv_env_cwd_stderr_and_exit(
    tmp_path: Path,
) -> None:
    script = (
        "import json,os,sys;"
        "print(json.dumps([sys.argv[1:],os.getcwd(),os.getenv('AVUI_VALUE')]));"
        "sys.stderr.write('diagnostic');"
        "raise SystemExit(3)"
    )
    chunks: list[bytes] = []
    result = run_process(
        ExecSpec(
            (
                sys.executable,
                "-c",
                script,
                "a b",
                'quote"slash\\',
                "",
            ),
            cwd=str(tmp_path),
            env={"AVUI_VALUE": "exact"},
            env_clear=False,
            ok_exit_codes=(0, 3),
        ),
        on_stdout_chunk=chunks.append,
    )
    assert result.outcome is ExecOutcome.EXITED
    assert result.exit_code == 3
    assert result.stderr_head == b"diagnostic"
    assert b"".join(chunks) == result.stdout_bytes
    argv, cwd, value = json.loads(result.stdout_bytes)
    assert argv == ["a b", 'quote"slash\\', ""]
    assert Path(cwd) == tmp_path
    assert value == "exact"


@pytest.mark.skipif(os.name != "nt", reason="requires native Windows Job Objects")
def test_native_windows_timeout_kills_owned_descendants(tmp_path: Path) -> None:
    sentinel = tmp_path / "escaped.txt"
    grandchild = (
        "import pathlib,sys,time;"
        "time.sleep(.7);"
        "pathlib.Path(sys.argv[1]).write_text('escaped',encoding='utf-8')"
    )
    parent = (
        "import subprocess,sys,time;"
        "subprocess.Popen([sys.executable,'-c',sys.argv[1],sys.argv[2]]);"
        "print('spawned',flush=True);"
        "time.sleep(60)"
    )
    result = run_process(
        ExecSpec(
            (sys.executable, "-u", "-c", parent, grandchild, str(sentinel)),
            timeout_ms=150,
            kill_grace_ms=0,
        )
    )
    assert result.outcome is ExecOutcome.TIMEOUT
    assert b"spawned" in result.stdout_bytes
    time.sleep(1.0)
    assert not sentinel.exists()
