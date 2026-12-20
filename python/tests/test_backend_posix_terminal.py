"""Real-PTY POSIX ANSI/VT transport conformance (AVUI-BCK-007/011/014).

Startup width probe with a per-TERM cache (AVUI-TXT-003)."""

from __future__ import annotations

import pytest

# POSIX-only surfaces (curses/termios/pty backends): the Windows
# counterparts are the tiered Console/VT/ConPTY tests.
pytest.importorskip("fcntl")
pytest.importorskip("termios")

import asyncio
import fcntl
import os
from pathlib import Path
import pty
import signal
import struct
import termios
import threading
import time
from types import FrameType
from typing import Any, cast

import pytest

from avui.backend import (
    ActiveProbeResults,
    AnsiVtBackend,
    AnsiVtConfig,
    BackendError,
    CapabilityProfile,
    DiscoveryOptions,
    InputCapabilities,
    InputModes,
    KeyboardProtocol,
    MouseMode,
    OutputCapabilities,
    PixelSize,
    ReadStatus,
    SizeCapabilities,
    TerminalControl,
    TerminalSuspension,
)
from avui.backend._probe import probe_query
from avui.backend.posix_terminal import (
    PosixTerminalConfig,
    _make_posix_terminal_transport_for_fds,
)
import avui.backend.posix_terminal as posix_terminal_module
from avui.core import Point, Size
from avui.render import Cell, Color, Cursor, CursorShape, Style
from avui.runtime import VirtualClock
from avui.testing import VtScreen


class PtyPair:
    def __init__(self, columns: int = 80, rows: int = 24) -> None:
        self.master, self.slave = pty.openpty()
        self.set_size(columns, rows)

    def set_size(self, columns: int, rows: int) -> None:
        fcntl.ioctl(
            self.slave,
            termios.TIOCSWINSZ,
            struct.pack("HHHH", rows, columns, 0, 0),
        )

    def close(self) -> None:
        for name in ("master", "slave"):
            descriptor = getattr(self, name)
            if descriptor >= 0:
                os.close(descriptor)
                setattr(self, name, -1)

    def __enter__(self) -> PtyPair:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()


def _drain(descriptor: int) -> bytes:
    flags = fcntl.fcntl(descriptor, fcntl.F_GETFL)
    fcntl.fcntl(descriptor, fcntl.F_SETFL, flags | os.O_NONBLOCK)
    selected = bytearray()
    while True:
        try:
            chunk = os.read(descriptor, 4096)
        except BlockingIOError:
            break
        if not chunk:
            break
        selected.extend(chunk)
    return bytes(selected)


def _control_value(value: int | bytes) -> int:
    return value if isinstance(value, int) else value[0]


def test_transport_is_inert_then_enters_raw_mode_and_restores_exactly() -> None:
    with PtyPair(97, 31) as pair:
        before = termios.tcgetattr(pair.slave)
        flags_before = fcntl.fcntl(pair.slave, fcntl.F_GETFL)
        transport = _make_posix_terminal_transport_for_fds(
            pair.slave,
            pair.slave,
            PosixTerminalConfig(enable_signal_resize=False),
        )
        assert not transport.acquired
        assert termios.tcgetattr(pair.slave) == before
        transport.acquire()
        assert transport.acquired
        assert transport.query_size() == Size(97, 31)
        raw = termios.tcgetattr(pair.slave)
        assert raw[3] & (termios.ECHO | termios.ICANON | termios.ISIG) == 0
        assert raw[1] & termios.OPOST == 0
        assert _control_value(raw[6][termios.VMIN]) == 1
        assert _control_value(raw[6][termios.VTIME]) == 0
        assert fcntl.fcntl(pair.slave, fcntl.F_GETFL) & os.O_NONBLOCK
        transport.release()
        transport.release()
        assert not transport.acquired
        assert termios.tcgetattr(pair.slave) == before
        assert fcntl.fcntl(pair.slave, fcntl.F_GETFL) == flags_before


def test_backpressure_preserves_frame_bytes_and_stalled_output_times_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with PtyPair() as pair:
        transport = _make_posix_terminal_transport_for_fds(
            pair.slave, pair.slave, PosixTerminalConfig(enable_signal_resize=False)
        )
        before = termios.tcgetattr(pair.slave)
        transport.acquire()
        data = "\x1b[32mPorto Alegre • Arco\x1b[0m".encode() * 4096
        received = bytearray()
        blocked = threading.Event()
        write = os.write

        def watch_write(fd: int, payload: bytes) -> int:
            try:
                return write(fd, payload)
            except BlockingIOError:
                if fd == pair.slave:
                    blocked.set()
                raise

        def read_late() -> None:
            if not blocked.wait(2):
                return
            deadline = time.monotonic() + 2
            while len(received) < len(data) and time.monotonic() < deadline:
                received.extend(_drain(pair.master))
                time.sleep(0.001)

        reader = threading.Thread(target=read_late)
        reader.start()
        try:
            monkeypatch.setattr(os, "write", watch_write)
            assert transport.write_all(data)
            assert blocked.is_set()
            reader.join(3)
            assert received == data
            assert not transport.write_all(data)
        finally:
            reader.join()
            transport.release()
        assert termios.tcgetattr(pair.slave) == before


def test_nonblocking_input_complete_output_and_eof_use_real_pty() -> None:
    with PtyPair() as pair:
        transport = _make_posix_terminal_transport_for_fds(
            pair.slave,
            pair.slave,
            PosixTerminalConfig(enable_signal_resize=False),
        )
        transport.acquire()
        assert transport.read(32).status is ReadStatus.WOULD_BLOCK
        assert not transport.wait_readable(0)
        os.write(pair.master, b"abc")
        assert transport.wait_readable(20)
        result = transport.read(2)
        assert result.status is ReadStatus.DATA
        assert result.data == b"ab"
        assert transport.read(32).data == b"c"
        output = b"\x1b[2;3Hhello"
        assert transport.write_all(output)
        assert os.read(pair.master, len(output)) == output
        os.close(pair.master)
        pair.master = -1
        assert transport.read(32).status is ReadStatus.END_OF_INPUT
        transport.release()


def test_transport_recovers_when_shared_input_flags_change(monkeypatch: pytest.MonkeyPatch) -> None:
    with PtyPair() as pair:
        transport = _make_posix_terminal_transport_for_fds(
            pair.slave, pair.slave, PosixTerminalConfig(enable_signal_resize=False),
        )
        original_read = os.read

        def require_nonblocking(descriptor: int, count: int) -> bytes:
            if descriptor == pair.slave:
                assert not os.get_blocking(descriptor)
            return original_read(descriptor, count)

        monkeypatch.setattr(os, "read", require_nonblocking)
        transport.acquire()
        try:
            shared = os.dup(pair.slave)
            try:
                os.set_blocking(shared, True)
                assert transport.read(32).status is ReadStatus.WOULD_BLOCK
                os.set_blocking(shared, True)
                os.write(pair.master, b"x")
                assert transport.read(32).data == b"x"
            finally:
                os.close(shared)
        finally:
            transport.release()
        assert os.get_blocking(pair.slave)


def test_sigwinch_handler_only_queues_and_restores_previous_handler() -> None:
    observed = 0

    def previous(_signum: int, _frame: FrameType | None) -> None:
        nonlocal observed
        observed += 1

    original = signal.getsignal(signal.SIGWINCH)
    signal.signal(signal.SIGWINCH, previous)
    try:
        with PtyPair() as pair:
            transport = _make_posix_terminal_transport_for_fds(
                pair.slave,
                pair.slave,
            )
            transport.acquire()
            assert not transport.consume_resize_notification()
            signal.raise_signal(signal.SIGWINCH)
            signal.raise_signal(signal.SIGWINCH)
            assert transport.wait_for_activity(20)
            assert transport.consume_resize_notification()
            assert not transport.consume_resize_notification()
            assert observed == 0
            transport.release()
            signal.raise_signal(signal.SIGWINCH)
            assert observed == 1
    finally:
        signal.signal(signal.SIGWINCH, cast(Any, original))


def test_control_signals_queue_in_order_and_restore_previous_handlers() -> None:
    observed: list[int] = []

    def previous(signum: int, _frame: FrameType | None) -> None:
        observed.append(signum)

    original_interrupt = signal.getsignal(signal.SIGINT)
    original_quit = signal.getsignal(signal.SIGQUIT)
    signal.signal(signal.SIGINT, previous)
    signal.signal(signal.SIGQUIT, previous)
    try:
        with PtyPair() as pair:
            transport = _make_posix_terminal_transport_for_fds(
                pair.slave,
                pair.slave,
            )
            transport.acquire()
            assert transport.consume_control_notification() is TerminalControl.NONE
            signal.raise_signal(signal.SIGINT)
            signal.raise_signal(signal.SIGQUIT)
            signal.raise_signal(signal.SIGINT)
            assert transport.wait_for_activity(20)
            assert (
                transport.consume_control_notification()
                is TerminalControl.INTERRUPT
            )
            assert transport.consume_control_notification() is TerminalControl.QUIT
            assert (
                transport.consume_control_notification()
                is TerminalControl.INTERRUPT
            )
            assert transport.consume_control_notification() is TerminalControl.NONE
            assert observed == []
            transport.release()
            signal.raise_signal(signal.SIGINT)
            signal.raise_signal(signal.SIGQUIT)
            assert observed == [signal.SIGINT, signal.SIGQUIT]
    finally:
        signal.signal(signal.SIGINT, cast(Any, original_interrupt))
        signal.signal(signal.SIGQUIT, cast(Any, original_quit))


def test_same_physical_terminal_cannot_be_acquired_twice() -> None:
    with PtyPair() as pair:
        first = _make_posix_terminal_transport_for_fds(pair.slave, pair.slave)
        second = _make_posix_terminal_transport_for_fds(pair.slave, pair.slave)
        first.acquire()
        try:
            with pytest.raises(BackendError, match="already acquired"):
                second.acquire()
        finally:
            first.release()
        second.acquire()
        second.release()


def test_non_terminal_descriptors_are_rejected_without_state_change() -> None:
    read_fd, write_fd = os.pipe()
    try:
        transport = _make_posix_terminal_transport_for_fds(read_fd, write_fd)
        with pytest.raises(BackendError, match="both be terminals"):
            transport.acquire()
        assert not transport.acquired
    finally:
        os.close(read_fd)
        os.close(write_fd)


def test_async_wait_uses_event_loop_native_reader_wake() -> None:
    async def scenario() -> None:
        with PtyPair() as pair:
            transport = _make_posix_terminal_transport_for_fds(
                pair.slave,
                pair.slave,
                PosixTerminalConfig(enable_signal_resize=False),
            )
            transport.acquire()
            loop = asyncio.get_running_loop()
            loop.call_later(0.01, os.write, pair.master, b"x")
            assert await transport.wait_for_activity_async(200)
            assert transport.read(8).data == b"x"
            transport.release()

    asyncio.run(scenario())


def test_backend_async_wait_pumps_normalized_input_without_polling() -> None:
    async def scenario() -> None:
        with PtyPair() as pair:
            transport = _make_posix_terminal_transport_for_fds(
                pair.slave,
                pair.slave,
                PosixTerminalConfig(enable_signal_resize=False),
            )
            backend = AnsiVtBackend(
                transport,
                AnsiVtConfig(
                    environment={
                        "TERM": "xterm-256color",
                        "LANG": "C.UTF-8",
                    }
                ),
            )
            backend.initialize()
            _drain(pair.master)
            asyncio.get_running_loop().call_later(
                0.01,
                os.write,
                pair.master,
                b"a",
            )
            assert await backend.wait_for_event_async(200)
            event = backend.poll_event()
            assert event is not None
            assert event.type == "input.text"
            assert event.payload["text"] == "a"
            backend.shutdown()

    asyncio.run(scenario())


def test_live_probes_preserve_input_and_second_session_uses_cache(
    tmp_path: Path,
) -> None:
    cache = tmp_path / "cache" / "terminal-probes.json"
    options = DiscoveryOptions(
        enable_active_probes=True,
        probe_cache_path=cache,
        probe_timeout_ms=50,
    )
    with PtyPair() as pair:
        transport = _make_posix_terminal_transport_for_fds(
            pair.slave,
            pair.slave,
            PosixTerminalConfig(enable_signal_resize=False),
        )
        transport.acquire()

        def respond() -> None:
            received = bytearray()
            while not received.endswith(b"\x1b[?u"):
                received.extend(os.read(pair.master, 4096))
            os.write(
                pair.master,
                b"user"
                b"\x1b[?1;2c"
                b"\x1bP>|kitty 0.40\x1b\\"
                b"\x1b[1;3R\x1b[1;4R"
                b"\x1b[?1u",
            )

        responder = threading.Thread(target=respond)
        responder.start()
        profile = transport.discover_profile(
            {"TERM": "xterm-256color", "LANG": "C.UTF-8"},
            transport.query_size(),
            "1.0",
            options,
        )
        responder.join(timeout=1)
        assert not responder.is_alive()
        assert profile.discovery.probes == (
            "da1",
            "xtversion",
            "width",
            "kitty-keyboard",
        )
        assert "active-probe" in profile.discovery.sources
        assert profile.terminal.program == "kitty 0.40"
        assert profile.input.keyboard_protocol is KeyboardProtocol.KITTY
        assert profile.output.synchronized_output
        assert transport.wait_for_activity(0)
        assert transport.read(16).data == b"user"
        transport.release()
    assert cache.is_file()

    with PtyPair() as pair:
        transport = _make_posix_terminal_transport_for_fds(
            pair.slave,
            pair.slave,
            PosixTerminalConfig(enable_signal_resize=False),
        )
        transport.acquire()
        profile = transport.discover_profile(
            {"TERM": "xterm-256color", "LANG": "C.UTF-8"},
            transport.query_size(),
            "1.0",
            options,
        )
        assert "probe-cache" in profile.discovery.sources
        assert "active-probe" not in profile.discovery.sources
        assert _drain(pair.master) == b""
        transport.release()


def test_real_backend_pty_transaction_input_resize_and_restoration() -> None:
    with PtyPair(10, 3) as pair:
        before = termios.tcgetattr(pair.slave)
        transport = _make_posix_terminal_transport_for_fds(
            pair.slave,
            pair.slave,
        )
        clock = VirtualClock()
        backend = AnsiVtBackend(
            transport,
            AnsiVtConfig(
                environment={"TERM": "xterm-256color", "LANG": "C.UTF-8"}
            ),
            clock=clock,
        )
        assert backend.initialize().size == Size(10, 3)
        screen = VtScreen(Size(10, 3))
        screen.feed(_drain(pair.master))
        assert screen.alternate
        assert not screen.cursor_visible

        style = Style(fg=Color.rgb(4, 5, 6))
        backend.begin_transaction()
        backend.write_run(Point(2, 1), style, (Cell("h"), Cell("i")))
        backend.set_cursor(Cursor(Point(4, 2), CursorShape.BAR, True, False))
        assert backend.commit()
        screen.feed(_drain(pair.master))
        assert screen.plain_text().splitlines()[1] == "  hi"
        assert screen.cursor == Point(4, 2)
        assert screen.cursor_visible

        backend.begin_transaction()
        backend.write_run(Point(0, 0), style, (Cell("x"), Cell("x"), Cell(" "), Cell("猫", width=2),
                                               Cell.wide_continuation(), Cell("e\u0301")))
        assert backend.commit()
        backend.begin_transaction()
        backend.write_run(Point(0, 0), style, (Cell("o"), Cell("k")))
        assert backend.commit()
        for byte in _drain(pair.master):
            screen.feed(bytes([byte]))
        assert screen.plain_text().splitlines()[0] == "ok 猫e\u0301"

        os.write(pair.master, b"q")
        assert backend.wait_for_event(20)
        event = backend.poll_event()
        assert event is not None
        assert event.type == "input.text"
        assert event.payload["text"] == "q"

        pair.set_size(12, 4)
        signal.raise_signal(signal.SIGWINCH)
        assert backend.poll_event() is None
        clock.advance_ms(120)
        resized = backend.poll_event()
        assert resized is not None
        assert resized.type == "view.resized"
        assert backend.size == Size(12, 4)
        assert backend.take_full_damage_request()

        backend.shutdown()
        screen.feed(_drain(pair.master))
        assert not screen.alternate
        assert screen.cursor_visible
        assert termios.tcgetattr(pair.slave) == before


def test_suspend_signals_queue_in_order_and_restore_previous_handlers() -> None:
    observed: list[int] = []

    def previous(signum: int, _frame: FrameType | None) -> None:
        observed.append(signum)

    original_tstp = signal.getsignal(signal.SIGTSTP)
    original_cont = signal.getsignal(signal.SIGCONT)
    signal.signal(signal.SIGTSTP, previous)
    signal.signal(signal.SIGCONT, previous)
    try:
        with PtyPair() as pair:
            transport = _make_posix_terminal_transport_for_fds(
                pair.slave,
                pair.slave,
            )
            transport.acquire()
            assert (
                transport.consume_suspend_notification()
                is TerminalSuspension.NONE
            )
            signal.raise_signal(signal.SIGTSTP)
            signal.raise_signal(signal.SIGCONT)
            assert transport.wait_for_activity(20)
            assert (
                transport.consume_suspend_notification()
                is TerminalSuspension.STOP
            )
            assert (
                transport.consume_suspend_notification()
                is TerminalSuspension.CONTINUE
            )
            assert (
                transport.consume_suspend_notification()
                is TerminalSuspension.NONE
            )
            assert observed == []
            transport.release()
            signal.raise_signal(signal.SIGTSTP)
            signal.raise_signal(signal.SIGCONT)
            assert observed == [signal.SIGTSTP, signal.SIGCONT]
    finally:
        signal.signal(signal.SIGTSTP, cast(Any, original_tstp))
        signal.signal(signal.SIGCONT, cast(Any, original_cont))


def test_allow_terminal_signals_false_keeps_the_pair_inert() -> None:
    # AVUI-PORT-012: an embedding host that owns suspension itself
    # configures the gate off; the pair is never installed and the
    # previous dispositions keep receiving the signals.
    observed: list[int] = []

    def previous(signum: int, _frame: FrameType | None) -> None:
        observed.append(signum)

    original_tstp = signal.getsignal(signal.SIGTSTP)
    original_cont = signal.getsignal(signal.SIGCONT)
    signal.signal(signal.SIGTSTP, previous)
    signal.signal(signal.SIGCONT, previous)
    try:
        with PtyPair() as pair:
            transport = _make_posix_terminal_transport_for_fds(
                pair.slave,
                pair.slave,
                PosixTerminalConfig(allow_terminal_signals=False),
            )
            transport.acquire()
            signal.raise_signal(signal.SIGTSTP)
            signal.raise_signal(signal.SIGCONT)
            assert observed == [signal.SIGTSTP, signal.SIGCONT]
            assert (
                transport.consume_suspend_notification()
                is TerminalSuspension.NONE
            )
            transport.release()
    finally:
        signal.signal(signal.SIGTSTP, cast(Any, original_tstp))
        signal.signal(signal.SIGCONT, cast(Any, original_cont))


def test_released_transport_leaves_suspension_with_previous_handler() -> None:
    # AVUI-PORT-012 suspend_for borrow: release unregisters the pair,
    # so a later SIGTSTP reaches the previous handler and the
    # transport reports no suspension (like its resize/control siblings).
    observed: list[int] = []

    def previous(signum: int, _frame: FrameType | None) -> None:
        observed.append(signum)

    original_tstp = signal.getsignal(signal.SIGTSTP)
    original_cont = signal.getsignal(signal.SIGCONT)
    signal.signal(signal.SIGTSTP, previous)
    signal.signal(signal.SIGCONT, previous)
    try:
        with PtyPair() as pair:
            transport = _make_posix_terminal_transport_for_fds(
                pair.slave,
                pair.slave,
            )
            transport.acquire()
            transport.release()
            signal.raise_signal(signal.SIGTSTP)
            assert observed == [signal.SIGTSTP]
            with pytest.raises(BackendError):
                transport.consume_suspend_notification()
    finally:
        signal.signal(signal.SIGTSTP, cast(Any, original_tstp))
        signal.signal(signal.SIGCONT, cast(Any, original_cont))


def test_non_kitty_pty_receives_no_kitty_push() -> None:
    # AVUI-BCK-016 acceptance: a non-kitty PTY shows zero kitty writes
    # while the other negotiated modes still reach the terminal.
    with PtyPair() as pair:
        transport = _make_posix_terminal_transport_for_fds(
            pair.slave,
            pair.slave,
        )
        backend = AnsiVtBackend(
            transport,
            AnsiVtConfig(
                environment={"TERM": "xterm-256color", "LANG": "C.UTF-8"}
            ),
        )
        profile = backend.initialize()
        assert profile.input.keyboard_protocol is KeyboardProtocol.LEGACY
        _drain(pair.master)
        modes = backend.set_input_modes(
            InputModes(True, True, MouseMode.SGR_1006, True)
        )
        assert not modes.keyboard_enhancement
        drained = _drain(pair.master)
        assert b"\x1b[?2004h" in drained
        assert b"\x1b[>" not in drained
        assert b"\x1b[<u" not in drained
        backend.shutdown()


def _kitty_affirming_backend(
    slave_fd: int,
) -> tuple[AnsiVtBackend, Any]:
    transport = _make_posix_terminal_transport_for_fds(slave_fd, slave_fd)
    probes = ActiveProbeResults(
        cached=True,
        completed=("da1", "xtversion", "kitty-keyboard"),
        keyboard_protocol=KeyboardProtocol.KITTY,
    )
    backend = AnsiVtBackend(
        transport,
        AnsiVtConfig(
            environment={"TERM": "xterm-256color", "LANG": "C.UTF-8"},
            discovery=DiscoveryOptions(probe_results=probes),
        ),
        clock=VirtualClock(),
    )
    return backend, transport


def test_stop_pump_restores_cooked_and_continue_renegotiates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # AVUI-PORT-012 in-process leg: the stop pump restores cooked modes,
    # hands the stop to the seamed default disposition, and returns before
    # reading input; the continue pump renegotiates raw modes, re-pushes
    # the negotiated set, and requests full damage.
    with PtyPair() as pair:
        cooked_before = termios.tcgetattr(pair.slave)
        backend, transport = _kitty_affirming_backend(pair.slave)
        backend.initialize()
        _drain(pair.master)
        modes = backend.set_input_modes(
            InputModes(True, True, MouseMode.SGR_1006, True)
        )
        assert modes.keyboard_enhancement
        pushed_block = _drain(pair.master)
        assert pushed_block.endswith(b"\x1b[>25u")

        stops: list[int] = []
        monkeypatch.setattr(
            posix_terminal_module,
            "_complete_background_stop",
            lambda: stops.append(1),
        )
        transport._staged_input.extend(b"zz")
        signal.raise_signal(signal.SIGTSTP)
        assert backend.wait_for_event(100)
        assert stops == [1]
        assert termios.tcgetattr(pair.slave) == cooked_before
        assert backend.pending_events == 0

        signal.raise_signal(signal.SIGCONT)
        assert backend.wait_for_event(100)
        assert backend.take_full_damage_request()
        raw = termios.tcgetattr(pair.slave)
        assert raw[3] & (termios.ECHO | termios.ICANON | termios.ISIG) == 0
        renegotiated = _drain(pair.master)
        assert pushed_block in renegotiated
        first = backend.poll_event()
        second = backend.poll_event()
        assert first is not None and first.payload["text"] == "z"
        assert second is not None and second.payload["text"] == "z"
        assert backend.poll_event() is None
        backend.shutdown()


def _worker_stop_continue_session(slave_fd: int) -> None:
    # Worker leg of the relay: the relay process already made the pty the
    # controlling terminal. The worker joins its own process group and makes
    # that group the terminal's foreground group: the relay then counts as
    # a same-session parent OUTSIDE the group -- the kernel
    # (kernel/exit.c will_become_orphaned_pgrp) only honors default-action
    # stops for groups kept alive by exactly such a parent -- while
    # staying foreground keeps the kernel's job-control signals
    # (SIGTTIN/SIGTTOU) away from the worker's own reads and writes.
    # The worker exits without shutdown() on purpose: the renegotiated raw
    # modes must still be in effect when the test parent asserts them, and
    # the forked throwaway process releases nothing anyway.
    try:
        os.setpgid(0, 0)
        # A background group's tcsetpgrp() would itself raise SIGTTOU and
        # stop the worker before the handoff lands; ignoring the pair lets
        # the call through, and once foreground the worker never sees them.
        signal.signal(signal.SIGTTIN, signal.SIG_IGN)
        signal.signal(signal.SIGTTOU, signal.SIG_IGN)
        os.tcsetpgrp(slave_fd, os.getpid())
        backend, _transport = _kitty_affirming_backend(slave_fd)
        assert backend.initialize().input.keyboard_protocol is (
            KeyboardProtocol.KITTY
        )
        modes = backend.set_input_modes(
            InputModes(True, True, MouseMode.SGR_1006, True)
        )
        assert modes.keyboard_enhancement
        os.write(slave_fd, b"CHILD:READY:%d\n" % os.getpid())
        deadline = time.monotonic() + 30
        resumed = False
        while time.monotonic() < deadline:
            backend.wait_for_event(200)
            if backend.take_full_damage_request():
                resumed = True
                break
        assert resumed
        backend.begin_transaction()
        backend.write_run(Point(0, 0), Style(), (Cell("Z"),))
        assert backend.commit()
        os.write(slave_fd, b"CHILD:DAMAGED\n")
        os._exit(0)
    except BaseException:
        os._exit(1)


def _stop_continue_relay(slave_fd: int) -> None:
    # Relay leg: makes the pty its controlling terminal, ignores SIGTSTP so a
    # group-directed stop can never take the relay down, and stays awake to
    # report the worker's stop and relay its exit status. The worker runs
    # in its own process group, which this same-session parent keeps
    # non-orphaned.
    try:
        os.setsid()
        fcntl.ioctl(slave_fd, termios.TIOCSCTTY, 0)
        signal.signal(signal.SIGTSTP, signal.SIG_IGN)
        worker_pid = os.fork()
        if worker_pid == 0:
            _worker_stop_continue_session(slave_fd)
            os._exit(1)
        while True:
            _, status = os.waitpid(worker_pid, os.WUNTRACED)
            if os.WIFSTOPPED(status):
                os.write(slave_fd, b"CHILD:STOPPED\n")
                continue
            if os.WIFEXITED(status):
                os._exit(os.WEXITSTATUS(status))
            if os.WIFSIGNALED(status):
                os._exit(1)
    except BaseException:
        os._exit(1)


def _read_until(descriptor: int, marker: bytes, timeout_s: float = 10.0) -> bytes:
    flags = fcntl.fcntl(descriptor, fcntl.F_GETFL)
    fcntl.fcntl(descriptor, fcntl.F_SETFL, flags | os.O_NONBLOCK)
    selected = bytearray()
    deadline = time.monotonic() + timeout_s
    while marker not in selected:
        if time.monotonic() >= deadline:
            pytest.fail(f"marker {marker!r} never arrived: {bytes(selected)!r}")
        try:
            chunk = os.read(descriptor, 4096)
        except BlockingIOError:
            time.sleep(0.01)
            continue
        if not chunk:
            pytest.fail(f"pty closed before {marker!r}: {bytes(selected)!r}")
        selected.extend(chunk)
    return bytes(selected)


def _read_marker_line(
    descriptor: int,
    prefix: bytes,
    timeout_s: float = 10.0,
) -> tuple[bytes, bytes]:
    """Read one newline-terminated marker line starting with ``prefix``.

    Returns the bytes seen up to the marker and the marker line's payload
    (the prefix itself is excluded), so callers can parse a pid reported
    by a forked session.
    """
    head = _read_until(descriptor, prefix, timeout_s)
    tail = bytearray(head.split(prefix)[-1])
    deadline = time.monotonic() + timeout_s
    while b"\n" not in tail:
        if time.monotonic() >= deadline:
            pytest.fail(f"line after {prefix!r} never completed: {bytes(tail)!r}")
        try:
            chunk = os.read(descriptor, 4096)
        except BlockingIOError:
            time.sleep(0.01)
            continue
        if not chunk:
            pytest.fail(f"pty closed before {prefix!r} line ended: {bytes(tail)!r}")
        tail.extend(chunk)
    return head, bytes(tail).split(b"\n")[0]


def _reap(pid: int, timeout_s: float = 10.0) -> int:
    deadline = time.monotonic() + timeout_s
    status = 0
    while time.monotonic() < deadline:
        try:
            reaped, status = os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            return 0
        if reaped:
            return status
        time.sleep(0.01)
    os.kill(pid, signal.SIGKILL)
    _, status = os.waitpid(pid, 0)
    return status


def test_real_pty_stop_continue_restores_cooked_and_renegotiates() -> None:
    # AVUI-PORT-012 acceptance: a forked worker owning the pty as its
    # controlling terminal is really stopped and continued. The middle
    # relay process owns the session, the worker runs in its own process
    # group, and the relay reports the stop, so the parent can assert the
    # state transitions. Cooked modes are restored on stop; the continue
    # renegotiates raw modes, re-pushes the negotiated mode set, and
    # repaints.
    with PtyPair() as pair:
        cooked_before = termios.tcgetattr(pair.slave)
        pid = os.fork()
        if pid == 0:
            _stop_continue_relay(pair.slave)
            os._exit(1)
        worker_pid = 0
        try:
            pre, ready_line = _read_marker_line(pair.master, b"CHILD:READY:")
            worker_pid = int(ready_line)
            assert b"\x1b[>25u" in pre
            os.killpg(worker_pid, signal.SIGTSTP)
            # Cooked modes restore the ONLCR bit, so the relay's marker
            # arrives with CRLF; match the payload without the newline.
            _read_until(pair.master, b"CHILD:STOPPED")
            assert termios.tcgetattr(pair.slave) == cooked_before
            _drain(pair.master)
            os.killpg(worker_pid, signal.SIGCONT)
            post = _read_until(pair.master, b"CHILD:DAMAGED")
            assert b"\x1b[>25u" in post
            assert b"\x1b[?2004h" in post
            assert b"Z" in post
            raw = termios.tcgetattr(pair.slave)
            assert raw[3] & (termios.ECHO | termios.ICANON | termios.ISIG) == 0
            exit_status = _reap(pid)
            assert os.WIFEXITED(exit_status)
            assert os.WEXITSTATUS(exit_status) == 0
        finally:
            # The worker dies first: killing the relay alone would orphan
            # the worker's group and let it linger.
            if worker_pid:
                for kill_signal in (signal.SIGCONT, signal.SIGKILL):
                    try:
                        os.killpg(worker_pid, kill_signal)
                    except ProcessLookupError:
                        break
            for kill_signal in (signal.SIGCONT, signal.SIGKILL):
                try:
                    os.kill(pid, kill_signal)
                except ProcessLookupError:
                    break
            try:
                os.waitpid(pid, 0)
            except ChildProcessError:
                pass


PTY_STARTUP = b"\x1b[?1049h\x1b[?7l\x1b[?25l\x1b[0m"
PTY_MOUSE_DISABLE_ALL = (
    b"\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l\x1b[?1016l"
)


def _posix_transport(pair: "PtyPair") -> Any:
    transport = _make_posix_terminal_transport_for_fds(
        pair.slave,
        pair.slave,
        PosixTerminalConfig(enable_signal_resize=False),
    )
    transport.acquire()
    return transport


def _probe_responder(
    pair: "PtyPair",
    received: bytearray,
    reply: bytes,
) -> threading.Thread:
    def respond() -> None:
        while not received.endswith(b"\x1b[?u"):
            received.extend(os.read(pair.master, 4096))
        os.write(pair.master, reply)

    responder = threading.Thread(target=respond)
    responder.start()
    return responder


def test_live_mode_probes_assert_exact_query_bytes_and_parse_replies(
    tmp_path: Path,
) -> None:
    # AVUI-BCK-017/AVUI-BCK-018 acceptance over a real PTY: the query carries the
    # DECRQSS/2048 block, exact replies are consumed, unrelated input is
    # preserved, the run stays inside the bounded never-hang budget, and
    # the cache round-trips the new capabilities.
    cache = tmp_path / "cache" / "terminal-probes.json"
    options = DiscoveryOptions(
        enable_active_probes=True,
        probe_cache_path=cache,
        probe_timeout_ms=50,
    )
    with PtyPair() as pair:
        transport = _posix_transport(pair)
        received = bytearray()
        responder = _probe_responder(
            pair,
            received,
            b"user"
            b"\x1b[?1;2c"
            b"\x1b[?2026;2$y"
            b"\x1b[?2048;1$y"
            b"\x1b[48;24;80;600;800t"
            b"\x1b[?1u",
        )
        started = time.monotonic()
        profile = transport.discover_profile(
            {"TERM": "xterm-256color", "LANG": "C.UTF-8"},
            transport.query_size(),
            "1.0",
            options,
        )
        elapsed = time.monotonic() - started
        responder.join(timeout=1)
        assert not responder.is_alive()
        assert bytes(received) == probe_query(width=True, modes=True)
        assert profile.discovery.probes == ("da1", "kitty-keyboard", "modes")
        assert profile.size_capabilities.in_band_resize is True
        assert profile.size_capabilities.pixel_size == PixelSize(800, 600)
        assert profile.output.synchronized_output
        assert elapsed < 2.0
        assert transport.wait_for_activity(0)
        assert transport.read(64).data == b"user"
        transport.release()
    assert cache.is_file()

    with PtyPair() as pair:
        transport = _posix_transport(pair)
        cached = transport.discover_profile(
            {"TERM": "xterm-256color", "LANG": "C.UTF-8"},
            transport.query_size(),
            "1.0",
            options,
        )
        assert "probe-cache" in cached.discovery.sources
        assert "active-probe" not in cached.discovery.sources
        assert cached.size_capabilities.in_band_resize is True
        assert cached.size_capabilities.pixel_size == PixelSize(800, 600)
        assert _drain(pair.master) == b""
        transport.release()


def test_apple_terminal_suppresses_the_mode_probe_queries(
    tmp_path: Path,
) -> None:
    # AVUI-BCK-017: Apple_Terminal never receives the mode-query block; the
    # wire bytes stay exactly the pre-existing query.
    cache = tmp_path / "cache" / "terminal-probes.json"
    options = DiscoveryOptions(
        enable_active_probes=True,
        probe_cache_path=cache,
        probe_timeout_ms=50,
    )
    with PtyPair() as pair:
        transport = _posix_transport(pair)
        received = bytearray()
        responder = _probe_responder(
            pair,
            received,
            b"\x1b[?1;2c\x1b[?1u",
        )
        profile = transport.discover_profile(
            {
                "TERM": "xterm-256color",
                "LANG": "C.UTF-8",
                "TERM_PROGRAM": "Apple_Terminal",
            },
            transport.query_size(),
            "1.0",
            options,
        )
        responder.join(timeout=1)
        assert not responder.is_alive()
        assert bytes(received) == probe_query(width=True, modes=False)
        assert "modes" not in profile.discovery.probes
        assert profile.size_capabilities.in_band_resize is False
        assert profile.size_capabilities.pixel_size is None
        transport.release()


def test_backend_pty_enables_2048_and_writes_exact_mouse_chains(
    tmp_path: Path,
) -> None:
    # AVUI-BCK-015/AVUI-BCK-018 acceptance end-to-end: the ?2048 enable follows the
    # startup write only on probe affirmation; unaffirmed motion clamps
    # to SGR_1006 with the exact disable/enable bytes on the wire; the
    # ordered teardown carries ?1016l and ?2048l.
    cache = tmp_path / "cache" / "terminal-probes.json"
    options = DiscoveryOptions(
        enable_active_probes=True,
        probe_cache_path=cache,
        probe_timeout_ms=50,
    )
    with PtyPair() as pair:
        transport = _posix_transport(pair)
        clock = VirtualClock()
        backend = AnsiVtBackend(
            transport,
            AnsiVtConfig(
                environment={"TERM": "xterm-256color", "LANG": "C.UTF-8"},
                discovery=options,
            ),
            clock=clock,
        )
        received = bytearray()
        responder = _probe_responder(
            pair,
            received,
            b"\x1b[?1;2c"
            b"\x1b[?2026;2$y"
            b"\x1b[?2048;1$y"
            b"\x1b[48;24;80;600;800t"
            b"\x1b[?1u",
        )
        profile = backend.initialize()
        responder.join(timeout=1)
        assert not responder.is_alive()
        assert profile.size_capabilities.in_band_resize is True
        assert profile.size_capabilities.pixel_size == PixelSize(800, 600)
        assert _drain(pair.master).endswith(PTY_STARTUP + b"\x1b[?2048h")

        effective = backend.set_input_modes(
            InputModes(True, True, MouseMode.ANY_MOTION_1003, False)
        )
        assert effective.mouse is MouseMode.SGR_1006
        assert _drain(pair.master) == (
            b"\x1b[?2004h\x1b[?1004h"
            + PTY_MOUSE_DISABLE_ALL
            + b"\x1b[?1000h\x1b[?1006h"
        )
        backend.shutdown()
        leave = _drain(pair.master)
        assert b"\x1b[?1016l" in leave
        assert b"\x1b[?2026l\x1b[?2048l" in leave
        assert leave.index(b"\x1b[?1016l") < leave.index(b"\x1b[?2026l")
        before = termios.tcgetattr(pair.slave)
        assert termios.tcgetattr(pair.slave) == before


def test_backend_pty_pixel_mouse_decodes_reported_geometry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # AVUI-BCK-019 acceptance: pixel coordinates decode over a real PTY with
    # the geometry a probe/bundled stamp affirmed; values clamp to the
    # reported size and the teardown disables 1016.
    with PtyPair(80, 24) as pair:
        transport = _posix_transport(pair)
        pinned = CapabilityProfile(
            size=Size(80, 24),
            input=InputCapabilities(
                mouse=MouseMode.PIXEL_1016,
                focus_events=True,
                bracketed_paste=True,
            ),
            output=OutputCapabilities(cursor_control=True, synchronized_output=True),
            size_capabilities=SizeCapabilities(True, PixelSize(800, 600)),
        )
        monkeypatch.setattr(
            transport, "discover_profile", lambda *args, **kwargs: pinned
        )
        backend = AnsiVtBackend(
            transport,
            AnsiVtConfig(environment={"TERM": "xterm-256color"}),
        )
        assert backend.initialize().size == Size(80, 24)
        _drain(pair.master)
        assert backend.set_input_modes(
            InputModes(True, True, MouseMode.PIXEL_1016, False)
        ).mouse is MouseMode.PIXEL_1016
        assert _drain(pair.master).endswith(
            PTY_MOUSE_DISABLE_ALL
            + b"\x1b[?1000h\x1b[?1002h\x1b[?1003h\x1b[?1006h\x1b[?1016h"
        )
        os.write(pair.master, b"\x1b[<0;400;300M")
        assert backend.wait_for_event(200)
        event = backend.poll_event()
        assert event is not None and event.type == "input.mouse.pressed"
        assert event.payload["pixel"] == {"x": 399, "y": 299}
        assert (event.payload["x"], event.payload["y"]) == (39, 11)
        os.write(pair.master, b"\x1b[<35;900;900M")
        assert backend.wait_for_event(200)
        moved = backend.poll_event()
        assert moved is not None and moved.type == "input.mouse.moved"
        assert moved.payload["pixel"] == {"x": 799, "y": 599}
        assert (moved.payload["x"], moved.payload["y"]) == (79, 23)
        backend.shutdown()
        leave = _drain(pair.master)
        assert b"\x1b[?1016l" in leave
        assert b"\x1b[?2026l\x1b[?2048l" in leave
