"""Bounded, process-tree-owned command execution (AVUI-DAT-012..015/020)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from enum import Enum
import os
import re
import selectors
import signal
import subprocess
import threading
import time
from types import MappingProxyType

from avui.errors import CapabilityError, ValidationError

from .models import JsonObject
from .parsers import sanitize_for_parsing
from .redaction import Redactor
from .sample import valid_provider_address


DEFAULT_MAX_OUTPUT = 8 * 1024 * 1024
STDERR_HEAD_BYTES = 2048
MAX_EXEC_BYTES = 2**63 - 1
MAX_EXEC_MS = 2**63 - 1
_READ_BYTES = 64 * 1024
_POLL_SECONDS = 0.010
_HOOK_NAME = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")


class TokenizeError(ValidationError):
    def __init__(self, message: str, position: int) -> None:
        super().__init__(f"{message} at byte offset {position}")
        self.message = message
        self.position = position


def _shell_metacharacter(character: str) -> bool:
    return character in "|&;<>()$`"


def shlex_split(command: str) -> tuple[str, ...]:
    """Tokenize POSIX shell words while rejecting unquoted shell constructs."""

    if not isinstance(command, str):
        raise TypeError("cmd declaration must be a string")
    words: list[str] = []
    word: list[str] = []
    have_word = False
    position = 0

    def flush() -> None:
        nonlocal have_word
        if have_word:
            words.append("".join(word))
            word.clear()
            have_word = False

    while position < len(command):
        character = command[position]
        if character in " \t\n\r":
            flush()
            position += 1
            continue
        if character == "\x00":
            raise TokenizeError("NUL is not valid in a cmd string", position)
        have_word = True
        if character == "\\":
            if position + 1 >= len(command):
                raise TokenizeError("trailing backslash", position)
            if command[position + 1] != "\n":
                word.append(command[position + 1])
            position += 2
            continue
        if character == "'":
            close = command.find("'", position + 1)
            if close < 0:
                raise TokenizeError("unterminated single quote", position)
            word.append(command[position + 1 : close])
            position = close + 1
            continue
        if character == '"':
            start = position
            position += 1
            while position < len(command) and command[position] != '"':
                selected = command[position]
                if (
                    selected == "\\"
                    and position + 1 < len(command)
                    and command[position + 1] in '$`"\\'
                ):
                    word.append(command[position + 1])
                    position += 2
                elif (
                    selected == "\\"
                    and position + 1 < len(command)
                    and command[position + 1] == "\n"
                ):
                    position += 2
                else:
                    if selected == "\x00":
                        raise TokenizeError(
                            "NUL is not valid in a cmd string", position
                        )
                    word.append(selected)
                    position += 1
            if position >= len(command):
                raise TokenizeError("unterminated double quote", start)
            position += 1
            continue
        if _shell_metacharacter(character):
            raise TokenizeError(
                f"shell metacharacter {character!r} is invalid in cmd "
                "(no shell is invoked)",
                position,
            )
        word.append(character)
        position += 1
    flush()
    return tuple(words)


def shlex_quote(value: str) -> str:
    if not isinstance(value, str):
        raise TypeError("shell quote value must be a string")
    if not value:
        return "''"
    safe = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_@%+=:,./-"
    if all(character in safe for character in value):
        return value
    return "'" + value.replace("'", "'\\''") + "'"


class StderrDisposition(str, Enum):
    CAPTURE = "capture"
    LOG = "log"
    MERGE = "merge"
    IGNORE = "ignore"


class ExecOutcome(str, Enum):
    EXITED = "exited"
    SPAWN_FAILED = "spawn-failed"
    TIMEOUT = "timeout"
    TRUNCATED = "truncated"
    CANCELLED = "cancelled"


def _text_sequence(value: object, name: str) -> tuple[str, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise TypeError(f"execution {name} must be a sequence of strings")
    selected = tuple(value)
    if not all(isinstance(item, str) for item in selected):
        raise TypeError(f"execution {name} must contain only strings")
    if any("\x00" in item for item in selected):
        raise ValueError(f"execution {name} must not contain NUL")
    try:
        for item in selected:
            item.encode("utf-8")
    except UnicodeEncodeError as error:
        raise ValueError(f"execution {name} must contain valid UTF-8 text") from error
    return selected


def _utf8_exec_text(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"execution {name} must be a string")
    if "\x00" in value:
        raise ValueError(f"execution {name} must not contain NUL")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as error:
        raise ValueError(f"execution {name} must contain valid UTF-8 text") from error
    return value


@dataclass(frozen=True, slots=True)
class ExecSpec:
    argv: tuple[str, ...] = ()
    shell: bool = False
    shell_command: str = ""
    shell_quoted: bool = False
    cwd: str = ""
    env: Mapping[str, str] = field(default_factory=dict)
    env_clear: bool = False
    max_output: int = DEFAULT_MAX_OUTPUT
    stderr_mode: StderrDisposition = StderrDisposition.CAPTURE
    ok_exit_codes: tuple[int, ...] = (0,)
    timeout_ms: int = 30_000
    kill_signal: int = signal.SIGTERM
    kill_grace_ms: int = 2_000

    def __post_init__(self) -> None:
        argv = _text_sequence(self.argv, "argv")
        if type(self.shell) is not bool or type(self.shell_quoted) is not bool:
            raise TypeError("execution shell flags must be booleans")
        shell_command = _utf8_exec_text(self.shell_command, "shell_command")
        if self.shell:
            if argv or not self.shell_command:
                raise ValueError(
                    "shell execution requires shell_command and forbids argv"
                )
        elif not argv or not argv[0] or self.shell_command:
            raise ValueError(
                "non-shell execution requires non-empty argv and forbids shell_command"
            )
        cwd = _utf8_exec_text(self.cwd, "cwd")
        if not isinstance(self.env, Mapping):
            raise TypeError("execution env must be a string mapping")
        environment: dict[str, str] = {}
        for key, value in self.env.items():
            selected_key = _utf8_exec_text(key, "environment name")
            if not selected_key or "=" in selected_key:
                raise ValueError(
                    "environment names must be non-empty and contain no '=' or NUL"
                )
            environment[selected_key] = _utf8_exec_text(value, "environment value")
        if type(self.env_clear) is not bool:
            raise TypeError("execution env_clear must be a boolean")
        if (
            type(self.max_output) is not int
            or not 1 <= self.max_output <= MAX_EXEC_BYTES
        ):
            raise ValueError(
                f"execution max_output must be in range 1..{MAX_EXEC_BYTES}"
            )
        if not isinstance(self.stderr_mode, StderrDisposition):
            raise TypeError("execution stderr_mode must be a StderrDisposition")
        exit_codes = tuple(self.ok_exit_codes)
        if not exit_codes or any(type(code) is not int for code in exit_codes):
            raise ValueError("execution ok_exit_codes must contain integers")
        if len(set(exit_codes)) != len(exit_codes):
            raise ValueError("execution ok_exit_codes must be unique")
        for name in ("timeout_ms", "kill_grace_ms"):
            value = getattr(self, name)
            if type(value) is not int or not 0 <= value <= MAX_EXEC_MS:
                raise ValueError(f"execution {name} must be non-negative int64")
        if (
            isinstance(self.kill_signal, bool)
            or not isinstance(self.kill_signal, int)
            or int(self.kill_signal)
            not in {int(selected) for selected in signal.valid_signals()}
        ):
            raise ValueError("execution kill_signal must be a valid signal number")
        object.__setattr__(self, "argv", argv)
        object.__setattr__(self, "shell_command", shell_command)
        object.__setattr__(self, "cwd", cwd)
        object.__setattr__(self, "env", MappingProxyType(environment))
        object.__setattr__(self, "ok_exit_codes", exit_codes)
        object.__setattr__(self, "kill_signal", int(self.kill_signal))

    @classmethod
    def from_cmd(
        cls,
        command: str,
        *,
        shell_quoted: bool = False,
        cwd: str = "",
        env: Mapping[str, str] | None = None,
        env_clear: bool = False,
        max_output: int = DEFAULT_MAX_OUTPUT,
        stderr_mode: StderrDisposition = StderrDisposition.CAPTURE,
        ok_exit_codes: tuple[int, ...] = (0,),
        timeout_ms: int = 30_000,
        kill_signal: int = signal.SIGTERM,
        kill_grace_ms: int = 2_000,
    ) -> ExecSpec:
        argv = shlex_split(command)
        if not argv:
            raise ValueError("cmd declaration resolves to empty argv")
        return cls(
            argv=argv,
            shell_quoted=shell_quoted,
            cwd=cwd,
            env={} if env is None else env,
            env_clear=env_clear,
            max_output=max_output,
            stderr_mode=stderr_mode,
            ok_exit_codes=ok_exit_codes,
            timeout_ms=timeout_ms,
            kill_signal=kill_signal,
            kill_grace_ms=kill_grace_ms,
        )


@dataclass(frozen=True, slots=True)
class ExecResult:
    outcome: ExecOutcome
    exit_code: int | None = None
    term_signal: int | None = None
    stdout_bytes: bytes = b""
    stderr_head: bytes = b""
    duration_ms: int = 0
    error: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.outcome, ExecOutcome):
            raise TypeError("execution outcome must be typed")
        if self.exit_code is not None and type(self.exit_code) is not int:
            raise TypeError("execution exit_code must be an integer or None")
        if self.term_signal is not None and type(self.term_signal) is not int:
            raise TypeError("execution term_signal must be an integer or None")
        if not isinstance(self.stdout_bytes, bytes) or not isinstance(
            self.stderr_head, bytes
        ):
            raise TypeError("execution output must be bytes")
        if len(self.stderr_head) > STDERR_HEAD_BYTES:
            raise ValueError("execution stderr head exceeds its bound")
        if type(self.duration_ms) is not int or self.duration_ms < 0:
            raise ValueError("execution duration must be non-negative")
        if not isinstance(self.error, str):
            raise TypeError("execution error must be text")

    def ok(self, spec: ExecSpec) -> bool:
        return (
            self.outcome is ExecOutcome.EXITED and self.exit_code in spec.ok_exit_codes
        )

    def error_record(
        self,
        provider_address: str,
        *,
        encoding: str = "utf-8",
        errors: str = "replace",
        redactor: Redactor | None = None,
    ) -> JsonObject:
        if not valid_provider_address(provider_address):
            raise ValueError("execution error record requires a provider address")
        selected = redactor or Redactor()
        stderr = sanitize_for_parsing(
            self.stderr_head, encoding=encoding, errors=errors
        )
        error = sanitize_for_parsing(self.error)
        return {
            "_error": selected.redact_text(error or self.outcome.value),
            "duration_ms": self.duration_ms,
            "exit_code": self.exit_code,
            "provider": provider_address,
            "signal": self.term_signal,
            "stderr": selected.redact_text(stderr),
        }


class ProcessCancellation:
    __slots__ = ("_event",)

    def __init__(self) -> None:
        self._event = threading.Event()

    def request(self) -> None:
        self._event.set()

    @property
    def requested(self) -> bool:
        return self._event.is_set()


OutputChunkSink = Callable[[bytes], None]
OutputIdleSink = Callable[[], None]
StderrLogSink = Callable[[bytes], None]


def _duration_ms(start_ns: int) -> int:
    return max(0, (time.monotonic_ns() - start_ns) // 1_000_000)


def _kill_process_group(
    process: subprocess.Popen[bytes], kill_signal: int, grace_ms: int
) -> None:
    try:
        os.killpg(process.pid, kill_signal)
    except ProcessLookupError:
        pass
    deadline = time.monotonic() + grace_ms / 1000.0
    while process.poll() is None and time.monotonic() < deadline:
        try:
            process.wait(timeout=min(0.005, max(0.0, deadline - time.monotonic())))
        except subprocess.TimeoutExpired:
            pass
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    try:
        process.wait()
    except ChildProcessError:
        pass


def _spawn_failure(start_ns: int, message: str) -> ExecResult:
    return ExecResult(
        ExecOutcome.SPAWN_FAILED,
        duration_ms=_duration_ms(start_ns),
        error=message,
    )


async def _terminate_async_process_group(
    process: asyncio.subprocess.Process,
    kill_signal: int,
    grace_ms: int,
) -> None:
    try:
        os.killpg(process.pid, kill_signal)
    except ProcessLookupError:
        pass
    try:
        await asyncio.wait_for(process.wait(), timeout=grace_ms / 1000)
    except TimeoutError:
        pass
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    try:
        await process.wait()
    except ChildProcessError:
        pass


async def _wait_for_process_cancellation(token: ProcessCancellation) -> None:
    while not token.requested:
        await asyncio.sleep(_POLL_SECONDS)


async def run_process_async(
    spec: ExecSpec,
    cancellation: ProcessCancellation | None = None,
    on_stdout_chunk: OutputChunkSink | None = None,
    stderr_log: StderrLogSink | None = None,
    *,
    on_output_idle: OutputIdleSink | None = None,
    retain_stdout: bool = True,
) -> ExecResult:
    """Supervise one POSIX process tree with asyncio subprocess transports."""

    if not isinstance(spec, ExecSpec):
        raise TypeError("run_process_async requires an ExecSpec")
    if cancellation is not None and not isinstance(cancellation, ProcessCancellation):
        raise TypeError("execution cancellation token has the wrong type")
    if on_stdout_chunk is not None and not callable(on_stdout_chunk):
        raise TypeError("stdout chunk sink must be callable")
    if on_output_idle is not None and not callable(on_output_idle):
        raise TypeError("output idle sink must be callable")
    if stderr_log is not None and not callable(stderr_log):
        raise TypeError("stderr log sink must be callable")
    if type(retain_stdout) is not bool:
        raise TypeError("retain_stdout must be a boolean")
    start_ns = time.monotonic_ns()
    cancel = cancellation or ProcessCancellation()
    if cancel.requested:
        return ExecResult(
            ExecOutcome.CANCELLED,
            duration_ms=_duration_ms(start_ns),
            error="cancelled before spawn",
        )
    if os.name != "posix":
        return _spawn_failure(
            start_ns,
            "asyncio process supervision is unavailable on this platform",
        )

    argv = ("/bin/sh", "-c", spec.shell_command) if spec.shell else spec.argv
    environment = {} if spec.env_clear else dict(os.environ)
    environment.update(spec.env)
    stderr_target: int = asyncio.subprocess.PIPE
    if spec.stderr_mode is StderrDisposition.MERGE:
        stderr_target = asyncio.subprocess.STDOUT
    elif spec.stderr_mode is StderrDisposition.IGNORE:
        stderr_target = asyncio.subprocess.DEVNULL
    spawn_task = asyncio.create_task(
        asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=stderr_target,
            cwd=spec.cwd or None,
            env=environment,
            start_new_session=True,
            close_fds=True,
            limit=_READ_BYTES,
        ),
        name="avui-process-spawn",
    )
    try:
        process = await asyncio.shield(spawn_task)
    except asyncio.CancelledError:
        cancel.request()
        try:
            process = await spawn_task
        except BaseException:
            pass
        else:
            await _terminate_async_process_group(
                process,
                spec.kill_signal,
                spec.kill_grace_ms,
            )
        raise
    except (OSError, ValueError, subprocess.SubprocessError):
        return _spawn_failure(start_ns, "process spawn failed")

    assert process.stdout is not None
    stdout_stream = process.stdout
    stdout = bytearray()
    stderr_head = bytearray()
    stop_reading = asyncio.Event()
    output_truncated = False
    stdout_sink_failed = False
    stderr_log_failed = False

    async def read_stdout() -> None:
        nonlocal output_truncated, stdout_sink_failed
        seen = 0
        while True:
            try:
                chunk = await asyncio.wait_for(
                    stdout_stream.read(_READ_BYTES),
                    timeout=_POLL_SECONDS,
                )
            except TimeoutError:
                if on_output_idle is not None:
                    try:
                        on_output_idle()
                    except BaseException:
                        stdout_sink_failed = True
                        stop_reading.set()
                        return
                continue
            if not chunk:
                return
            room = spec.max_output - seen
            delivered = chunk[:room]
            if delivered:
                seen += len(delivered)
                if retain_stdout:
                    stdout.extend(delivered)
                if on_stdout_chunk is not None:
                    try:
                        on_stdout_chunk(delivered)
                    except BaseException:
                        stdout_sink_failed = True
                        stop_reading.set()
                        return
            if len(chunk) > room:
                output_truncated = True
                stop_reading.set()
                return

    async def read_stderr() -> None:
        nonlocal stderr_log_failed
        stream = process.stderr
        if stream is None:
            return
        while True:
            chunk = await stream.read(_READ_BYTES)
            if not chunk:
                return
            if (
                spec.stderr_mode is StderrDisposition.LOG
                and stderr_log is not None
                and not stderr_log_failed
            ):
                try:
                    stderr_log(chunk)
                except BaseException:
                    stderr_log_failed = True
            room = STDERR_HEAD_BYTES - len(stderr_head)
            if room > 0:
                stderr_head.extend(chunk[:room])

    stdout_task = asyncio.create_task(
        read_stdout(), name="avui-process-stdout"
    )
    stderr_task = asyncio.create_task(
        read_stderr(), name="avui-process-stderr"
    )
    wait_task = asyncio.create_task(process.wait(), name="avui-process-wait")
    cancel_task = asyncio.create_task(
        _wait_for_process_cancellation(cancel),
        name="avui-process-cancel",
    )
    stop_task = asyncio.create_task(
        stop_reading.wait(), name="avui-process-output-bound"
    )
    outcome = ExecOutcome.EXITED
    error = ""
    killed = False
    try:
        loop = asyncio.get_running_loop()
        deadline = (
            None
            if spec.timeout_ms == 0
            else loop.time() + spec.timeout_ms / 1000
        )
        timeout = None if deadline is None else max(0.0, deadline - loop.time())
        await asyncio.wait(
            {wait_task, cancel_task, stop_task},
            timeout=timeout,
            return_when=asyncio.FIRST_COMPLETED,
        )
        if output_truncated:
            outcome = ExecOutcome.TRUNCATED
            error = f"output exceeded max_output ({spec.max_output} bytes)"
        elif stdout_sink_failed:
            outcome = ExecOutcome.SPAWN_FAILED
            error = "stdout chunk sink failed: internal"
        elif cancel.requested:
            outcome = ExecOutcome.CANCELLED
            error = "execution cancelled"
        elif wait_task.done():
            outcome = ExecOutcome.EXITED
        else:
            outcome = ExecOutcome.TIMEOUT
            error = f"timeout after {spec.timeout_ms} ms"
        if outcome is not ExecOutcome.EXITED:
            await _terminate_async_process_group(
                process,
                spec.kill_signal,
                spec.kill_grace_ms,
            )
            killed = True
            for reader_task in (stdout_task, stderr_task):
                if not reader_task.done():
                    reader_task.cancel()
            await asyncio.gather(
                stdout_task,
                stderr_task,
                return_exceptions=True,
            )
        else:
            await wait_task
            remaining = (
                None if deadline is None else max(0.0, deadline - loop.time())
            )
            try:
                await asyncio.wait_for(
                    asyncio.gather(stdout_task, stderr_task),
                    timeout=remaining,
                )
            except TimeoutError:
                if output_truncated:
                    outcome = ExecOutcome.TRUNCATED
                    error = (
                        f"output exceeded max_output ({spec.max_output} bytes)"
                    )
                elif stdout_sink_failed:
                    outcome = ExecOutcome.SPAWN_FAILED
                    error = "stdout chunk sink failed: internal"
                else:
                    outcome = ExecOutcome.TIMEOUT
                    error = f"timeout after {spec.timeout_ms} ms"
                await _terminate_async_process_group(
                    process,
                    spec.kill_signal,
                    spec.kill_grace_ms,
                )
                killed = True
            if outcome is ExecOutcome.EXITED and output_truncated:
                outcome = ExecOutcome.TRUNCATED
                error = f"output exceeded max_output ({spec.max_output} bytes)"
            elif outcome is ExecOutcome.EXITED and stdout_sink_failed:
                outcome = ExecOutcome.SPAWN_FAILED
                error = "stdout chunk sink failed: internal"
    except asyncio.CancelledError:
        cancel.request()
        await _terminate_async_process_group(
            process,
            spec.kill_signal,
            spec.kill_grace_ms,
        )
        killed = True
        raise
    finally:
        for monitor_task in (cancel_task, stop_task):
            if not monitor_task.done():
                monitor_task.cancel()
        if not wait_task.done():
            wait_task.cancel()
        if killed:
            for pending_reader in (stdout_task, stderr_task):
                if not pending_reader.done():
                    pending_reader.cancel()
        await asyncio.gather(
            stdout_task,
            stderr_task,
            wait_task,
            cancel_task,
            stop_task,
            return_exceptions=True,
        )

    return_code = process.returncode
    exit_code: int | None = None
    term_signal: int | None = None
    if outcome is ExecOutcome.EXITED and return_code is not None:
        if return_code < 0:
            term_signal = -return_code
            exit_code = 128 + term_signal
        else:
            exit_code = return_code
    if stderr_log_failed and not error:
        error = "stderr log sink failed: internal"
    return ExecResult(
        outcome,
        exit_code,
        term_signal,
        bytes(stdout),
        bytes(stderr_head),
        _duration_ms(start_ns),
        error,
    )


def run_process(
    spec: ExecSpec,
    cancellation: ProcessCancellation | None = None,
    on_stdout_chunk: OutputChunkSink | None = None,
    stderr_log: StderrLogSink | None = None,
    *,
    on_output_idle: OutputIdleSink | None = None,
    retain_stdout: bool = True,
) -> ExecResult:
    """Synchronously supervise one process tree; call from a worker thread."""

    if not isinstance(spec, ExecSpec):
        raise TypeError("run_process requires an ExecSpec")
    if cancellation is not None and not isinstance(cancellation, ProcessCancellation):
        raise TypeError("execution cancellation token has the wrong type")
    if on_stdout_chunk is not None and not callable(on_stdout_chunk):
        raise TypeError("stdout chunk sink must be callable")
    if on_output_idle is not None and not callable(on_output_idle):
        raise TypeError("output idle sink must be callable")
    if stderr_log is not None and not callable(stderr_log):
        raise TypeError("stderr log sink must be callable")
    if type(retain_stdout) is not bool:
        raise TypeError("retain_stdout must be a boolean")
    start_ns = time.monotonic_ns()
    cancel = cancellation or ProcessCancellation()
    if cancel.requested:
        return ExecResult(
            ExecOutcome.CANCELLED,
            duration_ms=_duration_ms(start_ns),
            error="cancelled before spawn",
        )
    if os.name == "nt":
        try:
            from ._win32_execution import make_windows_process_api, run_windows_process

            windows_api = make_windows_process_api()
        except BaseException:
            return _spawn_failure(start_ns, "process spawn failed")

        return run_windows_process(
            spec,
            cancel,
            on_stdout_chunk,
            stderr_log,
            on_output_idle=on_output_idle,
            retain_stdout=retain_stdout,
            api=windows_api,
            start_ns=start_ns,
        )
    if os.name != "posix":
        return _spawn_failure(
            start_ns, "owned process-tree execution is unavailable on this platform"
        )

    argv = ("/bin/sh", "-c", spec.shell_command) if spec.shell else spec.argv
    environment = {} if spec.env_clear else dict(os.environ)
    environment.update(spec.env)
    stderr_target: int = subprocess.PIPE
    if spec.stderr_mode is StderrDisposition.MERGE:
        stderr_target = subprocess.STDOUT
    elif spec.stderr_mode is StderrDisposition.IGNORE:
        stderr_target = subprocess.DEVNULL
    try:
        process = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=stderr_target,
            cwd=spec.cwd or None,
            env=environment,
            shell=False,
            start_new_session=True,
            close_fds=True,
            bufsize=0,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return _spawn_failure(start_ns, "process spawn failed")

    assert process.stdout is not None
    selector = selectors.DefaultSelector()
    stdout_fd = process.stdout.fileno()
    selector.register(stdout_fd, selectors.EVENT_READ, "stdout")
    stderr_stream = process.stderr
    if stderr_stream is not None:
        selector.register(stderr_stream.fileno(), selectors.EVENT_READ, "stderr")
    stdout = bytearray()
    stdout_seen = 0
    stderr_head = bytearray()
    outcome = ExecOutcome.EXITED
    error = ""
    killed = False
    log_failed = False
    deadline = time.monotonic() + spec.timeout_ms / 1000.0 if spec.timeout_ms else None
    try:
        while selector.get_map() or process.poll() is None:
            if cancel.requested:
                outcome = ExecOutcome.CANCELLED
                error = "execution cancelled"
                _kill_process_group(process, spec.kill_signal, spec.kill_grace_ms)
                killed = True
                break
            now = time.monotonic()
            if deadline is not None and now >= deadline:
                outcome = ExecOutcome.TIMEOUT
                error = f"timeout after {spec.timeout_ms} ms"
                _kill_process_group(process, spec.kill_signal, spec.kill_grace_ms)
                killed = True
                break
            timeout = _POLL_SECONDS
            if deadline is not None:
                timeout = min(timeout, max(0.0, deadline - now))
            events = selector.select(timeout)
            for key, _ in events:
                try:
                    chunk = os.read(key.fd, _READ_BYTES)
                except OSError:
                    chunk = b""
                if not chunk:
                    try:
                        selector.unregister(key.fd)
                    except KeyError:
                        pass
                    continue
                if key.data == "stderr":
                    if (
                        spec.stderr_mode is StderrDisposition.LOG
                        and stderr_log is not None
                        and not log_failed
                    ):
                        try:
                            stderr_log(chunk)
                        except BaseException:
                            log_failed = True
                    room = STDERR_HEAD_BYTES - len(stderr_head)
                    if room > 0:
                        stderr_head.extend(chunk[:room])
                    continue
                room = spec.max_output - stdout_seen
                delivered = chunk[:room]
                if delivered:
                    stdout_seen += len(delivered)
                    if retain_stdout:
                        stdout.extend(delivered)
                    if on_stdout_chunk is not None:
                        try:
                            on_stdout_chunk(delivered)
                        except BaseException:
                            outcome = ExecOutcome.SPAWN_FAILED
                            error = "stdout chunk sink failed: internal"
                            _kill_process_group(
                                process, spec.kill_signal, spec.kill_grace_ms
                            )
                            killed = True
                            break
                if len(chunk) > room:
                    outcome = ExecOutcome.TRUNCATED
                    error = f"output exceeded max_output ({spec.max_output} bytes)"
                    _kill_process_group(process, spec.kill_signal, spec.kill_grace_ms)
                    killed = True
                    break
            if killed:
                break
            if on_output_idle is not None:
                try:
                    on_output_idle()
                except BaseException:
                    outcome = ExecOutcome.SPAWN_FAILED
                    error = "output idle sink failed: internal"
                    _kill_process_group(process, spec.kill_signal, spec.kill_grace_ms)
                    killed = True
                    break
    finally:
        selector.close()
        process.stdout.close()
        if stderr_stream is not None:
            stderr_stream.close()

    if not killed:
        return_code = process.wait()
    else:
        return_code = process.returncode
    exit_code: int | None = None
    term_signal: int | None = None
    if outcome is ExecOutcome.EXITED and return_code is not None:
        if return_code < 0:
            term_signal = -return_code
            exit_code = 128 + term_signal
        else:
            exit_code = return_code
    if log_failed and not error:
        error = "stderr log sink failed: internal"
    return ExecResult(
        outcome,
        exit_code,
        term_signal,
        bytes(stdout),
        bytes(stderr_head),
        _duration_ms(start_ns),
        error,
    )


class SandboxHookError(CapabilityError):
    pass


SandboxHook = Callable[[ExecSpec], ExecSpec]


class SandboxHookRegistry:
    __slots__ = ("_hooks", "_lock")

    def __init__(self) -> None:
        self._hooks: dict[str, SandboxHook] = {}
        self._lock = threading.RLock()

    def register(self, name: str, hook: SandboxHook, *, replace: bool = False) -> None:
        if not isinstance(name, str) or _HOOK_NAME.fullmatch(name) is None:
            raise ValueError("sandbox hook name must be a stable lowercase name")
        if not callable(hook):
            raise TypeError("sandbox hook must be callable")
        if type(replace) is not bool:
            raise TypeError("sandbox hook replace flag must be a boolean")
        with self._lock:
            if name in self._hooks and not replace:
                raise ValueError(f"sandbox hook {name!r} is already registered")
            self._hooks[name] = hook

    def has(self, name: str) -> bool:
        with self._lock:
            return name in self._hooks

    def names(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._hooks))

    def lookup(self, name: str) -> SandboxHook | None:
        with self._lock:
            return self._hooks.get(name)

    def apply(self, name: str, spec: ExecSpec) -> ExecSpec:
        hook = self.lookup(name)
        if hook is None:
            raise SandboxHookError(f"sandbox hook {name!r} is not registered")
        try:
            result = hook(spec)
        except BaseException as error:
            raise SandboxHookError(f"sandbox hook {name!r} failed: internal") from error
        if not isinstance(result, ExecSpec):
            raise SandboxHookError(
                f"sandbox hook {name!r} returned an invalid execution declaration"
            )
        return result


@dataclass(frozen=True, slots=True)
class ProcessTask:
    future: Future[ExecResult]
    cancellation: ProcessCancellation

    def cancel(self) -> None:
        self.cancellation.request()


class ProcessExecutor:
    """Dedicated bounded worker pool for blocking process supervision."""

    __slots__ = (
        "_active",
        "_capacity",
        "_lock",
        "_pool",
        "_shutdown",
        "max_pending",
        "max_workers",
    )

    def __init__(
        self,
        max_workers: int | None = None,
        max_pending: int | None = None,
    ) -> None:
        workers = (
            min(32, max(1, (os.cpu_count() or 1) * 2))
            if max_workers is None
            else max_workers
        )
        pending = workers * 4 if max_pending is None else max_pending
        if type(workers) is not int or workers <= 0:
            raise ValueError("process executor max_workers must be positive")
        if type(pending) is not int or pending < workers:
            raise ValueError("process executor max_pending must cover all workers")
        self.max_workers = workers
        self.max_pending = pending
        self._pool = ThreadPoolExecutor(
            max_workers=workers, thread_name_prefix="avui-process"
        )
        self._capacity = threading.BoundedSemaphore(pending)
        self._lock = threading.RLock()
        self._active: dict[Future[ExecResult], ProcessCancellation] = {}
        self._shutdown = False

    def submit(
        self,
        spec: ExecSpec,
        cancellation: ProcessCancellation | None = None,
        on_stdout_chunk: OutputChunkSink | None = None,
        stderr_log: StderrLogSink | None = None,
    ) -> ProcessTask | None:
        if not self._capacity.acquire(blocking=False):
            return None
        token = cancellation or ProcessCancellation()
        with self._lock:
            if self._shutdown:
                self._capacity.release()
                return None
            try:
                future = self._pool.submit(
                    run_process,
                    spec,
                    token,
                    on_stdout_chunk,
                    stderr_log,
                )
            except RuntimeError:
                self._capacity.release()
                return None
            self._active[future] = token

        def completed(selected: Future[ExecResult]) -> None:
            with self._lock:
                self._active.pop(selected, None)
            self._capacity.release()

        future.add_done_callback(completed)
        return ProcessTask(future, token)

    @property
    def active(self) -> int:
        with self._lock:
            return len(self._active)

    def shutdown(self, *, wait: bool = True, cancel: bool = True) -> None:
        if type(wait) is not bool or type(cancel) is not bool:
            raise TypeError("process executor shutdown flags must be booleans")
        with self._lock:
            if self._shutdown:
                return
            self._shutdown = True
            tokens = tuple(self._active.values())
        if cancel:
            for token in tokens:
                token.request()
        self._pool.shutdown(wait=wait, cancel_futures=True)


__all__ = [
    "DEFAULT_MAX_OUTPUT",
    "MAX_EXEC_BYTES",
    "MAX_EXEC_MS",
    "STDERR_HEAD_BYTES",
    "ExecOutcome",
    "ExecResult",
    "ExecSpec",
    "OutputIdleSink",
    "OutputChunkSink",
    "ProcessCancellation",
    "ProcessExecutor",
    "ProcessTask",
    "SandboxHook",
    "SandboxHookError",
    "SandboxHookRegistry",
    "StderrDisposition",
    "StderrLogSink",
    "TokenizeError",
    "run_process",
    "shlex_quote",
    "shlex_split",
]
