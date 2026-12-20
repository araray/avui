"""Native POSIX transport for the direct ANSI/VT backend."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass
import errno
import fcntl
import os
import select
import signal
import termios
import threading
import time
from types import FrameType
from typing import Any, cast

from avui.core import Size
from avui.runtime.clock import Clock

from ._probe import (
    default_probe_cache_path,
    load_probe_cache,
    run_active_probes,
    store_probe_cache,
)
from .ansi_vt import (
    AnsiVtBackend,
    AnsiVtConfig,
    ReadResult,
    ReadStatus,
    TerminalControl,
    TerminalSuspension,
    TerminalTransport,
)
from .base import BackendError, BackendErrorKind
from .capabilities import CapabilityProfile, MouseMode
from .curses_backend import read_terminfo_hints
from .discovery import (
    DiscoveryOptions,
    discover_profile,
)


MAX_PHYSICAL_TERMINALS = 32
_POLL_TIMEOUT_MAX_MS = 2_147_483_647
_RESIZE_BYTE = b"r"
_INTERRUPT_BYTE = b"i"
_QUIT_BYTE = b"q"
_SUSPEND_BYTE = b"s"
_CONTINUE_BYTE = b"c"


@dataclass(frozen=True, slots=True)
class PosixTerminalConfig:
    """POSIX transport policy.

    ``enable_signal_resize`` gates the shared SIGWINCH/SIGINT/SIGQUIT
    self-pipe machinery. ``allow_terminal_signals`` additionally gates the
    signal-posed suspension pair SIGTSTP/SIGCONT (AVUI-PORT-012): it is on
    for interactive POSIX by default and must be off when an embedding host
    owns suspension itself or in a no-side-effect embedding profile —
    the handlers are then never installed and stay inert. Windows has no
    job control: this module is POSIX-only and the Windows transports
    never see the pair (PORT-012 Windows: N/A).
    """

    enable_signal_resize: bool = True
    allow_terminal_signals: bool = True

    def __post_init__(self) -> None:
        if type(self.enable_signal_resize) is not bool:
            raise TypeError("enable_signal_resize must be a boolean")
        if type(self.allow_terminal_signals) is not bool:
            raise TypeError("allow_terminal_signals must be a boolean")


_signal_lock = threading.Lock()
_terminal_owners: dict[tuple[int, int], tuple[int, int, int]] = {}
_resize_write_fds: tuple[int, ...] = ()
_control_write_fds: tuple[int, ...] = ()
_suspend_write_fds: tuple[int, ...] = ()
_previous_sigwinch: Any = None
_previous_sigint: Any = None
_previous_sigquit: Any = None
_previous_sigtstp: Any = None
_previous_sigcont: Any = None
_sigwinch_installed = False
_control_signals_installed = False
_suspend_signals_installed = False


def _resize_signal_handler(_signum: int, _frame: FrameType | None) -> None:
    for descriptor in _resize_write_fds:
        try:
            os.write(descriptor, _RESIZE_BYTE)
        except OSError:
            continue


def _control_signal_handler(signum: int, _frame: FrameType | None) -> None:
    selected = _INTERRUPT_BYTE if signum == signal.SIGINT else _QUIT_BYTE
    for descriptor in _control_write_fds:
        try:
            os.write(descriptor, selected)
        except OSError:
            continue


def _suspend_signal_handler(signum: int, _frame: FrameType | None) -> None:
    # Signal-context work is bounded to one self-pipe byte (AVUI-PORT-012):
    # the runtime's own thread performs the termios restoration and the
    # repaint after waking on the pipe.
    selected = _SUSPEND_BYTE if signum == signal.SIGTSTP else _CONTINUE_BYTE
    for descriptor in _suspend_write_fds:
        try:
            os.write(descriptor, selected)
        except OSError:
            continue


def _complete_background_stop() -> None:
    """Hand SIGTSTP to the default disposition and stop until SIGCONT.

    Split from the transport so tests can seam the process-wide stop; the
    SIGTSTP handler is reinstalled on resume so the pair keeps working
    across stop/continue cycles.
    """

    previous = signal.getsignal(signal.SIGTSTP)
    signal.signal(signal.SIGTSTP, signal.SIG_DFL)
    try:
        signal.raise_signal(signal.SIGTSTP)
    finally:
        signal.signal(signal.SIGTSTP, cast(Any, previous))


def _terminal_identity(descriptor: int) -> tuple[int, int]:
    try:
        info = os.fstat(descriptor)
    except OSError as error:
        raise BackendError(
            BackendErrorKind.FATAL,
            "initialize",
            f"terminal identity failed (errno {error.errno})",
        ) from error
    return info.st_rdev, info.st_ino


def _register_signal_pipes(
    resize_write_fd: int,
    control_write_fd: int,
    suspend_write_fd: int,
    terminal_fd: int,
) -> tuple[int, int]:
    global _control_signals_installed, _control_write_fds
    global _previous_sigint, _previous_sigquit, _previous_sigwinch
    global _previous_sigcont, _previous_sigtstp
    global _resize_write_fds, _sigwinch_installed
    global _suspend_signals_installed, _suspend_write_fds
    if threading.current_thread() is not threading.main_thread():
        raise BackendError(
            BackendErrorKind.FATAL,
            "initialize",
            "POSIX resize handling must be installed on the main thread",
        )
    identity = _terminal_identity(terminal_fd)
    with _signal_lock:
        if identity in _terminal_owners:
            raise BackendError(
                BackendErrorKind.FATAL,
                "initialize",
                "physical terminal is already acquired",
            )
        if len(_terminal_owners) >= MAX_PHYSICAL_TERMINALS:
            raise BackendError(
                BackendErrorKind.FATAL,
                "initialize",
                "too many acquired physical terminals",
            )
        if not _sigwinch_installed:
            try:
                _previous_sigwinch = signal.getsignal(signal.SIGWINCH)
                signal.signal(signal.SIGWINCH, _resize_signal_handler)
            except (OSError, ValueError) as error:
                _previous_sigwinch = None
                raise BackendError(
                    BackendErrorKind.FATAL,
                    "initialize",
                    "SIGWINCH handler installation failed",
                ) from error
            _sigwinch_installed = True
        if not _control_signals_installed:
            try:
                _previous_sigint = signal.getsignal(signal.SIGINT)
                _previous_sigquit = signal.getsignal(signal.SIGQUIT)
                signal.signal(signal.SIGINT, _control_signal_handler)
                try:
                    signal.signal(signal.SIGQUIT, _control_signal_handler)
                except BaseException:
                    signal.signal(signal.SIGINT, cast(Any, _previous_sigint))
                    raise
            except (OSError, ValueError) as error:
                _previous_sigint = None
                _previous_sigquit = None
                if not _terminal_owners and _sigwinch_installed:
                    signal.signal(signal.SIGWINCH, cast(Any, _previous_sigwinch))
                    _previous_sigwinch = None
                    _sigwinch_installed = False
                raise BackendError(
                    BackendErrorKind.FATAL,
                    "initialize",
                    "SIGINT/SIGQUIT handler installation failed",
                ) from error
            _control_signals_installed = True
        if suspend_write_fd >= 0 and not _suspend_signals_installed:
            try:
                _previous_sigtstp = signal.getsignal(signal.SIGTSTP)
                _previous_sigcont = signal.getsignal(signal.SIGCONT)
                signal.signal(signal.SIGTSTP, _suspend_signal_handler)
                try:
                    signal.signal(signal.SIGCONT, _suspend_signal_handler)
                except BaseException:
                    signal.signal(signal.SIGTSTP, cast(Any, _previous_sigtstp))
                    raise
            except (OSError, ValueError) as error:
                _previous_sigtstp = None
                _previous_sigcont = None
                if not _terminal_owners and _sigwinch_installed:
                    signal.signal(signal.SIGWINCH, cast(Any, _previous_sigwinch))
                    _previous_sigwinch = None
                    _sigwinch_installed = False
                if not _terminal_owners and _control_signals_installed:
                    signal.signal(signal.SIGINT, cast(Any, _previous_sigint))
                    signal.signal(signal.SIGQUIT, cast(Any, _previous_sigquit))
                    _previous_sigint = None
                    _previous_sigquit = None
                    _control_signals_installed = False
                raise BackendError(
                    BackendErrorKind.FATAL,
                    "initialize",
                    "SIGTSTP/SIGCONT handler installation failed",
                ) from error
            _suspend_signals_installed = True
        _terminal_owners[identity] = (
            resize_write_fd,
            control_write_fd,
            suspend_write_fd,
        )
        _resize_write_fds = tuple(
            descriptors[0] for descriptors in _terminal_owners.values()
        )
        _control_write_fds = tuple(
            descriptors[1] for descriptors in _terminal_owners.values()
        )
        _suspend_write_fds = tuple(
            descriptors[2]
            for descriptors in _terminal_owners.values()
            if descriptors[2] >= 0
        )
    return identity


def _unregister_signal_pipes(identity: tuple[int, int] | None) -> bool:
    global _control_signals_installed, _control_write_fds
    global _previous_sigint, _previous_sigquit, _previous_sigwinch
    global _previous_sigcont, _previous_sigtstp
    global _resize_write_fds, _sigwinch_installed
    global _suspend_signals_installed, _suspend_write_fds
    if identity is None:
        return True
    restored = True
    with _signal_lock:
        _terminal_owners.pop(identity, None)
        _resize_write_fds = tuple(
            descriptors[0] for descriptors in _terminal_owners.values()
        )
        _control_write_fds = tuple(
            descriptors[1] for descriptors in _terminal_owners.values()
        )
        _suspend_write_fds = tuple(
            descriptors[2]
            for descriptors in _terminal_owners.values()
            if descriptors[2] >= 0
        )
        if not _terminal_owners and _sigwinch_installed:
            try:
                signal.signal(signal.SIGWINCH, cast(Any, _previous_sigwinch))
            except (OSError, ValueError):
                restored = False
            else:
                _previous_sigwinch = None
                _sigwinch_installed = False
        if not _terminal_owners and _control_signals_installed:
            try:
                signal.signal(signal.SIGINT, cast(Any, _previous_sigint))
                signal.signal(signal.SIGQUIT, cast(Any, _previous_sigquit))
            except (OSError, ValueError):
                restored = False
            else:
                _previous_sigint = None
                _previous_sigquit = None
                _control_signals_installed = False
        if not _terminal_owners and _suspend_signals_installed:
            try:
                signal.signal(signal.SIGTSTP, cast(Any, _previous_sigtstp))
                signal.signal(signal.SIGCONT, cast(Any, _previous_sigcont))
            except (OSError, ValueError):
                restored = False
            else:
                _previous_sigtstp = None
                _previous_sigcont = None
                _suspend_signals_installed = False
    return restored


def _create_self_pipe() -> tuple[int, int]:
    try:
        if hasattr(os, "pipe2"):
            flags = getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
            return os.pipe2(flags)
        read_fd, write_fd = os.pipe()  # pragma: no cover - old POSIX fallback
        for descriptor in (read_fd, write_fd):
            os.set_blocking(descriptor, False)
            os.set_inheritable(descriptor, False)
        return read_fd, write_fd
    except OSError as error:
        raise BackendError(
            BackendErrorKind.FATAL,
            "initialize",
            f"self-pipe creation failed (errno {error.errno})",
        ) from error


def _termios_mask(names: tuple[str, ...]) -> int:
    return sum(int(getattr(termios, name, 0)) for name in names)


def _raw_attributes(saved: list[Any]) -> list[Any]:
    raw = deepcopy(saved)
    raw[0] &= ~_termios_mask(
        (
            "IGNBRK",
            "BRKINT",
            "PARMRK",
            "ISTRIP",
            "INLCR",
            "IGNCR",
            "ICRNL",
            "IXON",
        )
    )
    raw[1] &= ~int(getattr(termios, "OPOST", 0))
    raw[3] &= ~_termios_mask(("ECHO", "ECHONL", "ICANON", "ISIG", "IEXTEN"))
    raw[2] &= ~_termios_mask(("CSIZE", "PARENB"))
    raw[2] |= int(getattr(termios, "CS8", 0))
    raw[6][termios.VMIN] = 1
    raw[6][termios.VTIME] = 0
    return raw


class _PosixTerminalTransport:
    """Borrowed-descriptor transport; descriptors never cross its protocol."""

    def __init__(
        self,
        input_fd: int,
        output_fd: int,
        config: PosixTerminalConfig,
    ) -> None:
        for name, descriptor in (("input_fd", input_fd), ("output_fd", output_fd)):
            if type(descriptor) is not int or descriptor < 0:
                raise ValueError(f"{name} must be a non-negative descriptor")
        if not isinstance(config, PosixTerminalConfig):
            raise TypeError("config must be PosixTerminalConfig")
        self._input_fd = input_fd
        self._output_fd = output_fd
        self._config = config
        self._saved_termios: list[Any] | None = None
        self._saved_input_flags: int | None = None
        self._termios_changed = False
        self._input_flags_changed = False
        self._resize_read_fd = -1
        self._resize_write_fd = -1
        self._control_read_fd = -1
        self._control_write_fd = -1
        self._suspend_read_fd = -1
        self._suspend_write_fd = -1
        self._terminal_identity: tuple[int, int] | None = None
        self._acquired = False
        self._staged_input = bytearray()
        self._cleanup_errors = 0

    @property
    def acquired(self) -> bool:
        return self._acquired

    @property
    def backend_name(self) -> str:
        return "ansi-vt"

    @property
    def cleanup_errors(self) -> int:
        return self._cleanup_errors

    def _require_acquired(self, operation: str) -> None:
        if not self._acquired:
            raise BackendError(
                BackendErrorKind.FATAL,
                operation,
                "terminal transport is not acquired",
            )

    def acquire(self) -> None:
        if self._acquired:
            return
        if not os.isatty(self._input_fd) or not os.isatty(self._output_fd):
            raise BackendError(
                BackendErrorKind.FATAL,
                "initialize",
                "input and output must both be terminals",
            )
        try:
            self._saved_termios = termios.tcgetattr(self._input_fd)
            self._saved_input_flags = fcntl.fcntl(self._input_fd, fcntl.F_GETFL)
        except (OSError, termios.error) as error:
            raise BackendError(
                BackendErrorKind.FATAL,
                "initialize",
                "terminal state acquisition failed",
            ) from error
        try:
            if self._config.enable_signal_resize:
                self._resize_read_fd, self._resize_write_fd = _create_self_pipe()
                self._control_read_fd, self._control_write_fd = _create_self_pipe()
                if self._config.allow_terminal_signals:
                    (
                        self._suspend_read_fd,
                        self._suspend_write_fd,
                    ) = _create_self_pipe()
                self._terminal_identity = _register_signal_pipes(
                    self._resize_write_fd,
                    self._control_write_fd,
                    self._suspend_write_fd,
                    self._input_fd,
                )
            raw = _raw_attributes(self._saved_termios)
            termios.tcsetattr(self._input_fd, termios.TCSAFLUSH, raw)
            self._termios_changed = True
            assert self._saved_input_flags is not None
            fcntl.fcntl(
                self._input_fd,
                fcntl.F_SETFL,
                self._saved_input_flags | os.O_NONBLOCK,
            )
            self._input_flags_changed = True
            self._acquired = True
        except BaseException as error:
            self._rollback_partial()
            if isinstance(error, BackendError):
                raise
            raise BackendError(
                BackendErrorKind.FATAL,
                "initialize",
                f"raw terminal entry failed: {type(error).__name__}",
            ) from error

    def restore_input(self) -> None:
        if self._input_flags_changed and self._saved_input_flags is not None:
            try:
                fcntl.fcntl(
                    self._input_fd,
                    fcntl.F_SETFL,
                    self._saved_input_flags,
                )
            except OSError:
                self._cleanup_errors += 1
            else:
                self._input_flags_changed = False
        if self._termios_changed and self._saved_termios is not None:
            try:
                termios.tcsetattr(
                    self._input_fd,
                    termios.TCSAFLUSH,
                    self._saved_termios,
                )
            except (OSError, termios.error):
                self._cleanup_errors += 1
            else:
                self._termios_changed = False

    def _rollback_terminal_hooks(self) -> None:
        if not _unregister_signal_pipes(self._terminal_identity):
            self._cleanup_errors += 1
        self._terminal_identity = None
        for name in (
            "_resize_read_fd",
            "_resize_write_fd",
            "_control_read_fd",
            "_control_write_fd",
            "_suspend_read_fd",
            "_suspend_write_fd",
        ):
            descriptor = cast(int, getattr(self, name))
            if descriptor >= 0:
                try:
                    os.close(descriptor)
                except OSError:
                    self._cleanup_errors += 1
                setattr(self, name, -1)

    def _rollback_partial(self) -> None:
        self.restore_input()
        self._rollback_terminal_hooks()
        self._acquired = False

    def release(self) -> None:
        self.restore_input()
        self._rollback_terminal_hooks()
        self._staged_input.clear()
        self._acquired = False

    def query_size(self) -> Size:
        self._require_acquired("size")
        selected: os.terminal_size | None = None
        for descriptor in (self._output_fd, self._input_fd):
            try:
                selected = os.get_terminal_size(descriptor)
                break
            except OSError:
                continue
        if selected is None:
            raise BackendError(
                BackendErrorKind.FATAL,
                "size",
                "terminal size query failed",
            )
        if selected.columns <= 0 or selected.lines <= 0:
            raise BackendError(
                BackendErrorKind.FATAL,
                "size",
                "terminal reported an impossible zero size",
            )
        return Size(selected.columns, selected.lines)

    def discover_profile(
        self,
        environment: Mapping[str, str],
        size: Size,
        backend_version: str,
        options: DiscoveryOptions,
    ) -> CapabilityProfile:
        self._require_acquired("capability discovery")
        terminfo_hints = read_terminfo_hints(
            self._output_fd,
            environment.get("TERM", ""),
        )
        probes = options.probe_results
        passive = discover_profile(
            environment=environment,
            terminfo=terminfo_hints,
            probes=probes,
            size=size,
            backend_name=self.backend_name,
            backend_version=backend_version,
            options=options,
        )
        injected = probes.enabled or probes.cached or bool(probes.completed)
        live_results = False
        cache_path = options.probe_cache_path or default_probe_cache_path()
        if (
            options.enable_active_probes
            and environment.get("TERM") != "dumb"
            and not injected
        ):
            if (
                options.enable_probe_cache
                and cache_path is not None
                and passive.terminal.cache_key
            ):
                cached = load_probe_cache(cache_path, passive.terminal.cache_key)
                if cached is not None:
                    probes = cached
            if not probes.cached:
                run = run_active_probes(
                    self,
                    timeout_ms=options.probe_timeout_ms,
                    probe_width=passive.unicode.utf8,
                    probe_modes=environment.get("TERM_PROGRAM") != "Apple_Terminal",
                )
                if run.end_of_input:
                    raise BackendError(
                        BackendErrorKind.FATAL,
                        "initialize",
                        "terminal input disconnected during active probe",
                    )
                probes = run.results
                self._staged_input.extend(run.preserved_input)
                live_results = bool(probes.completed)
        selected = discover_profile(
            environment=environment,
            terminfo=terminfo_hints,
            probes=probes,
            size=size,
            backend_name=self.backend_name,
            backend_version=backend_version,
            options=options,
        )
        if (
            live_results
            and options.enable_probe_cache
            and cache_path is not None
            and selected.terminal.cache_key
        ):
            store_probe_cache(cache_path, selected.terminal.cache_key, probes)
        return selected

    def read(self, max_bytes: int) -> ReadResult:
        self._require_acquired("read")
        if type(max_bytes) is not int or max_bytes <= 0:
            raise BackendError(
                BackendErrorKind.FATAL,
                "read",
                "input chunk bound must be positive",
            )
        if self._staged_input:
            selected = bytes(self._staged_input[:max_bytes])
            del self._staged_input[:max_bytes]
            return ReadResult(ReadStatus.DATA, selected)
        while True:
            try:
                # A child sharing the terminal's file description can change its flags.
                flags = fcntl.fcntl(self._input_fd, fcntl.F_GETFL)
                if not flags & os.O_NONBLOCK:
                    fcntl.fcntl(self._input_fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)
                selected = os.read(self._input_fd, max_bytes)
            except InterruptedError:
                continue
            except BlockingIOError:
                return ReadResult()
            except OSError as error:
                if error.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                    return ReadResult()
                if error.errno == errno.EIO:
                    return ReadResult(ReadStatus.END_OF_INPUT)
                raise BackendError(
                    BackendErrorKind.FATAL,
                    "read",
                    f"terminal input failed (errno {error.errno})",
                ) from error
            return (
                ReadResult(ReadStatus.DATA, selected)
                if selected
                else ReadResult(ReadStatus.END_OF_INPUT)
            )

    def _wait_descriptors(self, timeout_ms: int, *, include_resize: bool) -> bool:
        self._require_acquired("wait_for_event")
        if type(timeout_ms) is not int or timeout_ms < 0:
            raise BackendError(
                BackendErrorKind.FATAL,
                "wait_for_event",
                "read wait timeout must be non-negative",
            )
        if self._staged_input:
            return True
        descriptors = [self._input_fd]
        if include_resize and self._resize_read_fd >= 0:
            descriptors.append(self._resize_read_fd)
        if include_resize and self._control_read_fd >= 0:
            descriptors.append(self._control_read_fd)
        if include_resize and self._suspend_read_fd >= 0:
            descriptors.append(self._suspend_read_fd)
        poller = select.poll()
        mask = select.POLLIN | select.POLLHUP | select.POLLERR
        for descriptor in descriptors:
            poller.register(descriptor, mask)
        deadline_ns = time.monotonic_ns() + timeout_ms * 1_000_000
        while True:
            remaining_ns = max(deadline_ns - time.monotonic_ns(), 0)
            remaining_ms = min(
                (remaining_ns + 999_999) // 1_000_000,
                _POLL_TIMEOUT_MAX_MS,
            )
            try:
                ready = poller.poll(remaining_ms)
            except InterruptedError:
                if time.monotonic_ns() >= deadline_ns:
                    return False
                continue
            except OSError as error:
                raise BackendError(
                    BackendErrorKind.FATAL,
                    "wait_for_event",
                    f"terminal input wait failed (errno {error.errno})",
                ) from error
            for _descriptor, events in ready:
                if events & select.POLLNVAL:
                    raise BackendError(
                        BackendErrorKind.FATAL,
                        "wait_for_event",
                        "terminal input descriptor is invalid",
                    )
                if events & mask:
                    return True
            return False

    def wait_readable(self, timeout_ms: int) -> bool:
        return self._wait_descriptors(timeout_ms, include_resize=False)

    def wait_for_activity(self, timeout_ms: int) -> bool:
        return self._wait_descriptors(timeout_ms, include_resize=True)

    async def wait_for_activity_async(self, timeout_ms: int) -> bool:
        self._require_acquired("wait_for_event_async")
        if type(timeout_ms) is not int or timeout_ms < 0:
            raise BackendError(
                BackendErrorKind.FATAL,
                "wait_for_event_async",
                "read wait timeout must be non-negative",
            )
        if self._staged_input:
            return True
        loop = asyncio.get_running_loop()
        wake = asyncio.Event()
        ready = False

        def notify_ready() -> None:
            nonlocal ready
            ready = True
            wake.set()

        descriptors = {self._input_fd}
        if self._resize_read_fd >= 0:
            descriptors.add(self._resize_read_fd)
        if self._control_read_fd >= 0:
            descriptors.add(self._control_read_fd)
        if self._suspend_read_fd >= 0:
            descriptors.add(self._suspend_read_fd)
        installed: list[int] = []
        try:
            for descriptor in descriptors:
                loop.add_reader(descriptor, notify_ready)
                installed.append(descriptor)
        except (OSError, ValueError) as error:
            for descriptor in installed:
                loop.remove_reader(descriptor)
            raise BackendError(
                BackendErrorKind.FATAL,
                "wait_for_event_async",
                "event-loop terminal reader installation failed",
            ) from error
        timer = loop.call_later(timeout_ms / 1000, wake.set)
        try:
            await wake.wait()
        finally:
            timer.cancel()
            for descriptor in installed:
                loop.remove_reader(descriptor)
        return ready

    def write_all(self, data: bytes) -> bool:
        self._require_acquired("commit")
        if not isinstance(data, bytes):
            raise TypeError("terminal output must be bytes")
        offset = 0
        # A slow terminal may accept only a prefix. Resume at the first
        # unsent byte, with one bounded wait budget for the complete frame.
        deadline_ns = time.monotonic_ns() + 250_000_000
        view = memoryview(data)
        while offset < len(data):
            try:
                written = os.write(self._output_fd, view[offset:])
            except InterruptedError:
                if time.monotonic_ns() >= deadline_ns:
                    return False
                continue
            except OSError as error:
                if error.errno not in (errno.EAGAIN, errno.EWOULDBLOCK):
                    raise BackendError(
                        BackendErrorKind.FATAL,
                        "commit",
                        f"terminal output failed (errno {error.errno})",
                    ) from error
                remaining = deadline_ns - time.monotonic_ns()
                if remaining <= 0:
                    return False
                poller = select.poll()
                poller.register(self._output_fd, select.POLLOUT)
                try:
                    ready = poller.poll((remaining + 999_999) // 1_000_000)
                except InterruptedError:
                    continue
                except OSError as failure:
                    raise BackendError(
                        BackendErrorKind.FATAL, "commit",
                        f"wait for terminal output failed (errno {failure.errno})",
                    ) from failure
                if not ready:
                    return False
                if not ready[0][1] & select.POLLOUT:
                    raise BackendError(
                        BackendErrorKind.FATAL, "commit",
                        "terminal closed while waiting to flush",
                    )
                continue
            if written <= 0:
                raise BackendError(
                    BackendErrorKind.FATAL,
                    "commit",
                    "terminal output closed during flush",
                )
            offset += written
        return True

    def consume_resize_notification(self) -> bool:
        self._require_acquired("resize")
        if self._resize_read_fd < 0:
            return False
        observed = False
        while True:
            try:
                selected = os.read(self._resize_read_fd, 4096)
            except InterruptedError:
                continue
            except BlockingIOError:
                break
            except OSError as error:
                if error.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                    break
                raise BackendError(
                    BackendErrorKind.FATAL,
                    "resize",
                    f"self-pipe read failed (errno {error.errno})",
                ) from error
            if not selected:
                break
            observed = True
        return observed

    def consume_control_notification(self) -> TerminalControl:
        self._require_acquired("control signal")
        if self._control_read_fd < 0:
            return TerminalControl.NONE
        while True:
            try:
                selected = os.read(self._control_read_fd, 1)
            except InterruptedError:
                continue
            except BlockingIOError:
                return TerminalControl.NONE
            except OSError as error:
                if error.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                    return TerminalControl.NONE
                raise BackendError(
                    BackendErrorKind.FATAL,
                    "control signal",
                    f"control self-pipe read failed (errno {error.errno})",
                ) from error
            if not selected:
                return TerminalControl.NONE
            return (
                TerminalControl.INTERRUPT
                if selected == _INTERRUPT_BYTE
                else TerminalControl.QUIT
            )

    def consume_suspend_notification(self) -> TerminalSuspension:
        """Drain at most one signal-posed job-control byte (AVUI-PORT-012)."""

        self._require_acquired("suspension signal")
        if self._suspend_read_fd < 0:
            return TerminalSuspension.NONE
        while True:
            try:
                selected = os.read(self._suspend_read_fd, 1)
            except InterruptedError:
                continue
            except BlockingIOError:
                return TerminalSuspension.NONE
            except OSError as error:
                if error.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                    return TerminalSuspension.NONE
                raise BackendError(
                    BackendErrorKind.FATAL,
                    "suspension signal",
                    f"suspension self-pipe read failed (errno {error.errno})",
                ) from error
            if not selected:
                return TerminalSuspension.NONE
            if selected == _SUSPEND_BYTE:
                return TerminalSuspension.STOP
            if selected == _CONTINUE_BYTE:
                return TerminalSuspension.CONTINUE
            return TerminalSuspension.NONE

    def complete_background_stop(self) -> None:
        """Stop the process via the default SIGTSTP disposition.

        Runs on the runtime's own thread after ``restore_input``: the
        process stops inside this call and resumes on SIGCONT, at which
        point the installed handler has already queued the continue byte.
        """

        self._require_acquired("suspension stop")
        _complete_background_stop()

    def reenter_negotiated_input(self) -> None:
        """Re-apply the negotiated raw input modes after a continue."""

        self._require_acquired("suspension resume")
        assert self._saved_termios is not None
        assert self._saved_input_flags is not None
        try:
            raw = _raw_attributes(self._saved_termios)
            termios.tcsetattr(self._input_fd, termios.TCSAFLUSH, raw)
            fcntl.fcntl(
                self._input_fd,
                fcntl.F_SETFL,
                self._saved_input_flags | os.O_NONBLOCK,
            )
        except (OSError, termios.error) as error:
            raise BackendError(
                BackendErrorKind.FATAL,
                "suspension resume",
                f"raw mode re-entry failed: {type(error).__name__}",
            ) from error
        self._termios_changed = True
        self._input_flags_changed = True

    def input_modes_changed(self, focus_events: bool, mouse: MouseMode) -> None:
        if type(focus_events) is not bool or not isinstance(mouse, MouseMode):
            raise TypeError("effective input modes must be typed")


def _make_posix_terminal_transport_for_fds(
    input_fd: int,
    output_fd: int,
    config: PosixTerminalConfig | None = None,
) -> _PosixTerminalTransport:
    return _PosixTerminalTransport(
        input_fd,
        output_fd,
        config or PosixTerminalConfig(),
    )


def make_posix_terminal_transport(
    config: PosixTerminalConfig | None = None,
) -> TerminalTransport:
    """Create the inert production transport for standard input/output."""

    return _make_posix_terminal_transport_for_fds(0, 1, config)


def make_posix_terminal_backend(
    config: AnsiVtConfig | None = None,
    *,
    transport_config: PosixTerminalConfig | None = None,
    clock: Clock | None = None,
    seq_source: Callable[[], int] | None = None,
) -> AnsiVtBackend:
    """Create an inert production direct ANSI/VT Backend for POSIX."""

    return AnsiVtBackend(
        make_posix_terminal_transport(transport_config),
        config,
        clock=clock,
        seq_source=seq_source,
    )


__all__ = [
    "PosixTerminalConfig",
    "make_posix_terminal_backend",
    "make_posix_terminal_transport",
]
