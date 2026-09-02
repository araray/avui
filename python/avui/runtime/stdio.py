"""Process-wide standard-stream guard for interactive terminal ownership."""

from __future__ import annotations

from collections.abc import Callable
import sys
import threading
from typing import BinaryIO, TextIO, cast

from avui.errors import LifecycleError
from avui.text import sanitize


_MAX_DIAGNOSTICS = 256
_MAX_DIAGNOSTIC_BYTES = 4096
_CAPTURE_LOCK = threading.RLock()
_ACTIVE_CAPTURE: _TerminalStdioCapture | None = None


def _bounded_safe_text(value: str | bytes) -> str:
    selected = sanitize(value)
    encoded = selected.encode("utf-8")
    if len(encoded) <= _MAX_DIAGNOSTIC_BYTES:
        return selected
    prefix = encoded[: _MAX_DIAGNOSTIC_BYTES - 3].decode("utf-8", "ignore")
    return prefix + "..."


class _CapturedBinaryStream:
    def __init__(self, owner: _TerminalStdioCapture, stream: str) -> None:
        self._owner = owner
        self._stream = stream

    def write(self, value: bytes | bytearray | memoryview) -> int:
        if not isinstance(value, (bytes, bytearray, memoryview)):
            raise TypeError("captured binary stream writes must be bytes-like")
        selected = bytes(value)
        if not self._owner.active:
            original_buffer = getattr(self._owner.original(self._stream), "buffer", None)
            if original_buffer is None:
                raise OSError("original standard stream has no binary buffer")
            return int(original_buffer.write(selected))
        self._owner.write(self._stream, selected)
        return len(selected)

    def flush(self) -> None:
        self._owner.flush(self._stream)

    def writable(self) -> bool:
        return True

    def isatty(self) -> bool:
        return self._owner.original(self._stream).isatty()

    def fileno(self) -> int:
        return self._owner.original(self._stream).fileno()

    def __getattr__(self, name: str) -> object:
        original_buffer = getattr(self._owner.original(self._stream), "buffer", None)
        if original_buffer is None:
            raise AttributeError(name)
        return getattr(original_buffer, name)


class _CapturedTextStream:
    def __init__(self, owner: _TerminalStdioCapture, stream: str) -> None:
        self._owner = owner
        self._stream = stream
        self._buffer = _CapturedBinaryStream(owner, stream)
        original = owner.original(stream)
        self.encoding = original.encoding or "utf-8"
        self.errors = original.errors

    @property
    def name(self) -> str:
        original_name = getattr(self._owner.original(self._stream), "name", None)
        return str(original_name or f"<{self._stream}>")

    @property
    def buffer(self) -> BinaryIO:
        return cast(BinaryIO, self._buffer)

    def write(self, value: str) -> int:
        if not isinstance(value, str):
            raise TypeError("captured text stream writes must be text")
        self._owner.write(self._stream, value)
        return len(value)

    def flush(self) -> None:
        self._owner.flush(self._stream)

    def writable(self) -> bool:
        return True

    def isatty(self) -> bool:
        return self._owner.original(self._stream).isatty()

    def fileno(self) -> int:
        return self._owner.original(self._stream).fileno()

    def __getattr__(self, name: str) -> object:
        return getattr(self._owner.original(self._stream), name)


class _TerminalStdioCapture:
    """Replace both process streams while one interactive backend owns them."""

    def __init__(
        self,
        *,
        strict: bool,
        diagnostic_sink: Callable[[str], None] | None,
        violation_sink: Callable[[LifecycleError], None] | None,
    ) -> None:
        self._strict = strict
        self._diagnostic_sink = diagnostic_sink
        self._violation_sink = violation_sink
        self._lock = threading.RLock()
        self._active = False
        self._sink_active = False
        self._stdout: TextIO | None = None
        self._stderr: TextIO | None = None
        self._stdout_proxy: _CapturedTextStream | None = None
        self._stderr_proxy: _CapturedTextStream | None = None
        self._diagnostics: list[str] = []
        self._writes = 0
        self._dropped = 0

    @property
    def active(self) -> bool:
        with self._lock:
            return self._active

    @property
    def diagnostics(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._diagnostics)

    @property
    def writes(self) -> int:
        with self._lock:
            return self._writes

    @property
    def dropped(self) -> int:
        with self._lock:
            return self._dropped

    def original(self, stream: str) -> TextIO:
        with self._lock:
            selected = self._stdout if stream == "stdout" else self._stderr
        if selected is None:
            fallback = sys.__stdout__ if stream == "stdout" else sys.__stderr__
            if fallback is None:
                raise OSError(f"original {stream} is unavailable")
            return fallback
        return selected

    def activate(self) -> None:
        global _ACTIVE_CAPTURE
        with _CAPTURE_LOCK:
            if self._active:
                return
            if _ACTIVE_CAPTURE is not None and _ACTIVE_CAPTURE is not self:
                raise LifecycleError(
                    "another interactive runtime already captures standard streams",
                    code="runtime.stdio_capture_conflict",
                    context={"streams": ["stdout", "stderr"]},
                    remediation="Run only one terminal-owning runtime per process.",
                )
            self._stdout = sys.stdout
            self._stderr = sys.stderr
            self._stdout_proxy = _CapturedTextStream(self, "stdout")
            self._stderr_proxy = _CapturedTextStream(self, "stderr")
            self._active = True
            _ACTIVE_CAPTURE = self
            sys.stdout = cast(TextIO, self._stdout_proxy)
            sys.stderr = cast(TextIO, self._stderr_proxy)

    def release(self) -> None:
        global _ACTIVE_CAPTURE
        with _CAPTURE_LOCK:
            if not self._active:
                return
            stdout_proxy = self._stdout_proxy
            stderr_proxy = self._stderr_proxy
            stdout = self._stdout
            stderr = self._stderr
            self._active = False
            if stdout_proxy is not None and sys.stdout is stdout_proxy and stdout:
                sys.stdout = stdout
            if stderr_proxy is not None and sys.stderr is stderr_proxy and stderr:
                sys.stderr = stderr
            if _ACTIVE_CAPTURE is self:
                _ACTIVE_CAPTURE = None

    def flush(self, stream: str) -> None:
        if not self.active:
            try:
                self.original(stream).flush()
            except (OSError, ValueError):
                pass

    def _records(self, stream: str, value: str | bytes) -> tuple[str, ...]:
        safe = _bounded_safe_text(value)
        lines = tuple(line for line in safe.splitlines() if line)
        if not lines and safe and not safe.isspace():
            lines = (safe,)
        return tuple(f"stdio.{stream}: {line}" for line in lines)

    def write(self, stream: str, value: str | bytes) -> None:
        if not value:
            return
        original = self.original(stream)
        with self._lock:
            if not self._active:
                original.write(value)  # type: ignore[arg-type]
                return
            self._writes += 1
            records = self._records(stream, value)
            retained: list[str] = []
            for record in records:
                if len(self._diagnostics) >= _MAX_DIAGNOSTICS:
                    self._dropped += 1
                    continue
                self._diagnostics.append(record)
                retained.append(record)
            deliver = not self._sink_active
            if deliver:
                self._sink_active = True
        if deliver:
            try:
                sink = self._diagnostic_sink
                if sink is not None:
                    for record in retained:
                        try:
                            sink(record)
                        except BaseException:
                            with self._lock:
                                self._dropped += 1
            finally:
                with self._lock:
                    self._sink_active = False
        if not self._strict:
            return
        failure = LifecycleError(
            f"stray write to sys.{stream} while terminal mode is active",
            code="runtime.strict_stdio_write",
            context={"stream": stream},
            remediation=(
                "Use a host-owned diagnostic sink or suspend terminal ownership "
                "before writing to standard streams."
            ),
        )
        violation_sink = self._violation_sink
        if violation_sink is not None:
            violation_sink(failure)
        raise failure


__all__: list[str] = []
