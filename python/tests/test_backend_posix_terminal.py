"""Real-PTY POSIX ANSI/VT transport conformance (AVUI-BCK-007/011/014)."""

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
from types import FrameType
from typing import Any, cast

import pytest

from avui.backend import (
    AnsiVtBackend,
    AnsiVtConfig,
    BackendError,
    DiscoveryOptions,
    KeyboardProtocol,
    ReadStatus,
    TerminalControl,
)
from avui.backend.posix_terminal import (
    PosixTerminalConfig,
    _make_posix_terminal_transport_for_fds,
)
from avui.core import Point, Size
from avui.render import Cell, Color, Cursor, CursorShape, Style
from avui.runtime import VirtualClock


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


class VtScreen:
    def __init__(self, width: int, height: int) -> None:
        self.cells = [[" " for _x in range(width)] for _y in range(height)]
        self.width = width
        self.height = height
        self.x = 0
        self.y = 0
        self.alternate = False
        self.cursor_visible = True

    def feed(self, data: bytes) -> None:
        offset = 0
        while offset < len(data):
            if data[offset] != 0x1B:
                byte = data[offset]
                offset += 1
                if (
                    0x20 <= byte <= 0x7E
                    and 0 <= self.x < self.width
                    and 0 <= self.y < self.height
                ):
                    self.cells[self.y][self.x] = chr(byte)
                    self.x += 1
                continue
            if offset + 1 >= len(data):
                return
            if data[offset + 1] == ord("["):
                final = offset + 2
                while final < len(data) and not 0x40 <= data[final] <= 0x7E:
                    final += 1
                if final >= len(data):
                    return
                self._csi(data[offset + 2 : final], chr(data[final]))
                offset = final + 1
                continue
            if data[offset + 1] == ord("]"):
                end = data.find(b"\x1b\\", offset + 2)
                if end < 0:
                    return
                offset = end + 2
                continue
            offset += 2

    def _csi(self, parameters: bytes, final: str) -> None:
        if final == "H" and parameters.count(b";") == 1:
            row, column = parameters.split(b";", 1)
            self.y = int(row) - 1
            self.x = int(column) - 1
        elif final in ("h", "l") and parameters.startswith(b"?"):
            enabled = final == "h"
            if parameters == b"?1049":
                self.alternate = enabled
            elif parameters == b"?25":
                self.cursor_visible = enabled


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
        screen = VtScreen(10, 3)
        screen.feed(_drain(pair.master))
        assert screen.alternate
        assert not screen.cursor_visible

        style = Style(fg=Color.rgb(4, 5, 6))
        backend.begin_transaction()
        backend.write_run(Point(2, 1), style, (Cell("h"), Cell("i")))
        backend.set_cursor(Cursor(Point(4, 2), CursorShape.BAR, True, False))
        assert backend.commit()
        screen.feed(_drain(pair.master))
        assert screen.cells[1][2:4] == ["h", "i"]
        assert (screen.x, screen.y) == (4, 2)
        assert screen.cursor_visible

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
