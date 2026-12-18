"""Deterministic conformance tests for the POSIX stdlib-curses Backend.

First-tier curses conformance with real-PTY coverage (AVUI-PY-016), and
the curses mechanics: single-window batched doupdate commits, bounded
color-pair cache, nonblocking fd input, typed failures (AVUI-PY-019).
"""

from __future__ import annotations

import pytest

# POSIX-only surfaces (curses/termios/pty backends): the Windows
# counterparts are the tiered Console/VT/ConPTY tests.
pytest.importorskip("fcntl")
pytest.importorskip("termios")

import asyncio
from collections import deque
import os
from pathlib import Path
import signal
import subprocess
import sys
from types import SimpleNamespace
from typing import Any

import pytest

from avui.backend import (
    BackendError,
    CursesBackend,
    CursesConfig,
    InputModes,
    MouseMode,
)
from avui.core import Point, Rect, Size
from avui.render import Cell, Color, FramePipeline, Paintable, Painter, Style
from avui.runtime import AppState, Application, RuntimeSession, VirtualClock


class FakeCursesError(RuntimeError):
    pass


class FakeWindow:
    def __init__(self, size: Size = Size(20, 5)) -> None:
        self.size = size
        self.input: deque[str | int] = deque()
        self.calls: list[tuple[Any, ...]] = []
        self.fail_addstr = 0

    def getmaxyx(self) -> tuple[int, int]:
        return self.size.height, self.size.width

    def keypad(self, flag: bool) -> None:
        self.calls.append(("keypad", flag))

    def nodelay(self, flag: bool) -> None:
        self.calls.append(("nodelay", flag))

    def get_wch(self) -> str | int:
        if not self.input:
            raise FakeCursesError("would block")
        return self.input.popleft()

    def addstr(self, y: int, x: int, text: str, attr: int = 0) -> None:
        self.calls.append(("addstr", y, x, text, attr))
        if self.fail_addstr:
            self.fail_addstr -= 1
            raise FakeCursesError("write failed")

    def move(self, y: int, x: int) -> None:
        self.calls.append(("move", y, x))

    def noutrefresh(self) -> None:
        self.calls.append(("noutrefresh",))

    def clearok(self, flag: bool) -> None:
        self.calls.append(("clearok", flag))


class FakeCurses:
    error = FakeCursesError
    ncurses_version = SimpleNamespace(major=6, minor=5, patch=20240427)
    COLORS = 256
    COLOR_PAIRS = 8
    COLOR_BLACK = 0
    COLOR_WHITE = 7
    A_BOLD = 1 << 0
    A_DIM = 1 << 1
    A_ITALIC = 1 << 2
    A_UNDERLINE = 1 << 3
    A_REVERSE = 1 << 4
    A_BLINK = 1 << 5
    A_STRIKEOUT = 1 << 6
    KEY_UP = 101
    KEY_DOWN = 102
    KEY_LEFT = 103
    KEY_RIGHT = 104
    KEY_HOME = 105
    KEY_END = 106
    KEY_PPAGE = 107
    KEY_NPAGE = 108
    KEY_IC = 109
    KEY_DC = 110
    KEY_BACKSPACE = 111
    KEY_ENTER = 112
    KEY_BTAB = 113
    KEY_SLEFT = 114
    KEY_SRIGHT = 115
    KEY_SHOME = 116
    KEY_SEND = 117
    KEY_SDC = 118
    KEY_SIC = 119
    KEY_F0 = 200
    KEY_MOUSE = 300
    KEY_RESIZE = 301
    BUTTON_SHIFT = 1 << 20
    BUTTON_CTRL = 1 << 21
    BUTTON_ALT = 1 << 22
    BUTTON1_PRESSED = 1 << 0
    BUTTON1_RELEASED = 1 << 1
    BUTTON1_CLICKED = 1 << 2
    BUTTON1_DOUBLE_CLICKED = 1 << 3
    BUTTON1_TRIPLE_CLICKED = 1 << 4
    BUTTON2_PRESSED = 1 << 5
    BUTTON2_RELEASED = 1 << 6
    BUTTON2_CLICKED = 1 << 7
    BUTTON2_DOUBLE_CLICKED = 1 << 8
    BUTTON2_TRIPLE_CLICKED = 1 << 9
    BUTTON3_PRESSED = 1 << 10
    BUTTON3_RELEASED = 1 << 11
    BUTTON3_CLICKED = 1 << 12
    BUTTON3_DOUBLE_CLICKED = 1 << 13
    BUTTON3_TRIPLE_CLICKED = 1 << 14
    BUTTON4_PRESSED = 1 << 15
    BUTTON5_PRESSED = 1 << 16
    REPORT_MOUSE_POSITION = 1 << 17
    ALL_MOUSE_EVENTS = (1 << 18) - 1

    def __init__(self, window: FakeWindow | None = None) -> None:
        self.window = window or FakeWindow()
        self.calls: list[tuple[Any, ...]] = []
        self.fail_cbreak = False
        self.fail_updates = 0
        self.mouse = (0, 0, 0, 0, 0)
        self.escdelay = 1000

    def initscr(self) -> FakeWindow:
        self.calls.append(("initscr",))
        return self.window

    def endwin(self) -> None:
        self.calls.append(("endwin",))

    def noecho(self) -> None:
        self.calls.append(("noecho",))

    def echo(self) -> None:
        self.calls.append(("echo",))

    def cbreak(self) -> None:
        self.calls.append(("cbreak",))
        if self.fail_cbreak:
            raise FakeCursesError("cbreak failed")

    def nocbreak(self) -> None:
        self.calls.append(("nocbreak",))

    def curs_set(self, visibility: int) -> int:
        self.calls.append(("curs_set", visibility))
        return 1

    def has_colors(self) -> bool:
        return True

    def start_color(self) -> None:
        self.calls.append(("start_color",))

    def use_default_colors(self) -> None:
        self.calls.append(("use_default_colors",))

    def init_pair(self, pair_number: int, fg: int, bg: int) -> None:
        self.calls.append(("init_pair", pair_number, fg, bg))

    def color_pair(self, pair_number: int) -> int:
        return pair_number << 24

    def doupdate(self) -> None:
        self.calls.append(("doupdate",))
        if self.fail_updates:
            self.fail_updates -= 1
            raise FakeCursesError("update failed")

    def mousemask(self, mousemask: int) -> tuple[int, int]:
        self.calls.append(("mousemask", mousemask))
        return mousemask, 0

    def getmouse(self) -> tuple[int, int, int, int, int]:
        return self.mouse

    def putp(self, string: bytes) -> None:
        self.calls.append(("putp", string))

    def tigetstr(self, capname: str) -> bytes | None:
        return b"supported" if capname in {"cup", "kmous"} else None

    def update_lines_cols(self) -> None:
        self.calls.append(("update_lines_cols",))

    def get_escdelay(self) -> int:
        return self.escdelay

    def set_escdelay(self, delay: int) -> None:
        self.calls.append(("set_escdelay", delay))
        self.escdelay = delay

    def keyname(self, code: int) -> bytes:
        return str(code).encode("ascii")


class TextRoot(Paintable):
    def __init__(self, text: str = "curses") -> None:
        self.text = text
        self.rect = Rect()

    def measure(self, available: Size) -> Size:
        return available

    def arrange(self, final_rect: Rect) -> None:
        self.rect = final_rect

    def paint(self, painter: Painter) -> None:
        painter.write_text(self.rect.origin, self.text)


def config(input_fd: int, **changes: Any) -> CursesConfig:
    values: dict[str, Any] = {
        "environment": {"TERM": "xterm-256color", "LANG": "en_US.UTF-8"},
        "input_fd": input_fd,
        "enable_signal_resize": False,
    }
    values.update(changes)
    return CursesConfig(**values)


def initialized(
    *,
    clock: VirtualClock | None = None,
    api: FakeCurses | None = None,
    **changes: Any,
) -> tuple[CursesBackend, FakeCurses, int, int]:
    read_fd, write_fd = os.pipe()
    os.set_blocking(read_fd, False)
    selected_api = api or FakeCurses()
    backend = CursesBackend(
        config(read_fd, **changes),
        clock=clock,
        _api=selected_api,
    )
    backend.initialize()
    return backend, selected_api, read_fd, write_fd


def close(backend: CursesBackend, read_fd: int, write_fd: int) -> None:
    backend.shutdown()
    os.close(read_fd)
    os.close(write_fd)


def test_construction_is_inert_and_profile_is_capability_gated() -> None:
    read_fd, write_fd = os.pipe()
    api = FakeCurses()
    backend = CursesBackend(config(read_fd), _api=api)
    assert api.calls == []
    assert backend.size == Size(80, 24)
    with pytest.raises(BackendError):
        _ = backend.capabilities
    profile = backend.initialize()
    assert profile.backend.name == "curses"
    assert profile.size == Size(20, 5)
    assert profile.color.level.value == "256"
    assert profile.unicode.utf8
    assert profile.input.mouse is MouseMode.SGR_1006
    assert profile.input.bracketed_paste
    assert profile.output.cursor_control

    effective = backend.set_input_modes(
        InputModes(True, True, MouseMode.SGR_1006, True)
    )
    assert effective == InputModes(True, False, MouseMode.SGR_1006, False)
    backend.shutdown()
    assert api.escdelay == 1000
    assert ("putp", b"\x1b[?2004h") in api.calls
    assert ("putp", b"\x1b[?2004l") in api.calls
    assert api.calls[-1] == ("endwin",)
    assert backend.shutdown_called
    backend.shutdown()
    assert backend.initialize().size == Size(20, 5)
    assert backend.initialized and not backend.shutdown_called
    backend.shutdown()
    assert [call for call in api.calls if call == ("endwin",)] == [
        ("endwin",),
        ("endwin",),
    ]
    os.close(read_fd)
    os.close(write_fd)


def test_term_dumb_refuses_before_terminal_acquisition() -> None:
    api = FakeCurses()
    backend = CursesBackend(
        CursesConfig(
            environment={"TERM": "dumb"},
            enable_signal_resize=False,
        ),
        _api=api,
    )
    with pytest.raises(BackendError, match="TERM=dumb"):
        backend.initialize()
    assert api.calls == []


def test_config_rejects_non_string_environment_entries() -> None:
    with pytest.raises(TypeError, match="environment must map strings to strings"):
        CursesConfig(environment={"TERM": 1})  # type: ignore[dict-item]


def test_partial_startup_rolls_back_and_releases_process_owner() -> None:
    read_fd, write_fd = os.pipe()
    broken_api = FakeCurses()
    broken_api.fail_cbreak = True
    broken = CursesBackend(config(read_fd), _api=broken_api)
    with pytest.raises(BackendError, match="acquisition failed"):
        broken.initialize()
    assert ("endwin",) in broken_api.calls

    healthy_api = FakeCurses()
    healthy = CursesBackend(config(read_fd), _api=healthy_api)
    healthy.initialize()
    healthy.shutdown()
    broken.shutdown()
    os.close(read_fd)
    os.close(write_fd)


def test_transaction_uses_pairs_and_exactly_one_doupdate() -> None:
    backend, api, read_fd, write_fd = initialized()
    try:
        style = Style(fg=Color.named(2), bg=Color.named(4))
        backend.begin_transaction()
        backend.write_run(
            Point(1, 1),
            style,
            (Cell("h", style=style), Cell("i", style=style)),
        )
        backend.clear_region(Rect.from_xywh(3, 2, 2, 1), Style())
        backend.hide_cursor()
        backend.set_title("not supported")
        assert backend.commit()
        assert len([call for call in api.calls if call[0] == "doupdate"]) == 1
        assert any(call[0] == "init_pair" for call in api.calls)
        assert ("addstr", 1, 1, "h", (1 << 24)) in api.window.calls
        assert ("addstr", 1, 2, "i", (1 << 24)) in api.window.calls
        assert ("noutrefresh",) in api.window.calls
        assert backend.titles_dropped == 1
    finally:
        close(backend, read_fd, write_fd)


def test_commit_failure_is_recoverable_then_escalates_without_false_success() -> None:
    backend, api, read_fd, write_fd = initialized(max_recoverable_commits=2)
    try:
        api.fail_updates = 2
        for attempt in range(2):
            backend.begin_transaction()
            backend.write_run(Point(), Style(), (Cell("x"),))
            if attempt == 0:
                assert not backend.commit()
                assert ("clearok", True) in api.window.calls
            else:
                with pytest.raises(BackendError, match="repeated curses"):
                    backend.commit()
    finally:
        close(backend, read_fd, write_fd)


# Covers AVUI-BCK-012: evicting the bounded (fg, bg) color-pair
# cache requests backend-neutral full damage of dependent cells.
def test_color_pair_eviction_requests_backend_neutral_full_damage() -> None:
    backend, _api, read_fd, write_fd = initialized(max_color_pairs=1)
    try:
        for color in (1, 2):
            style = Style(fg=Color.named(color))
            backend.begin_transaction()
            backend.write_run(Point(), style, (Cell("x", style=style),))
            assert backend.commit()
        assert backend.pair_evictions == 1
        assert backend.full_damage_requested
        assert backend.take_full_damage_request()
        assert not backend.take_full_damage_request()
    finally:
        close(backend, read_fd, write_fd)


def test_theme_epoch_drops_color_pairs_and_requests_full_damage() -> None:
    backend, api, read_fd, write_fd = initialized()
    try:
        style = Style(fg=Color.named(2), bg=Color.named(4))
        backend.begin_transaction()
        backend.write_run(Point(), style, (Cell("x", style=style),))
        assert backend.commit()
        assert len([call for call in api.calls if call[0] == "init_pair"]) == 1

        backend.set_theme_epoch(1)
        assert backend.take_full_damage_request()
        assert ("clearok", True) in api.window.calls
        backend.set_theme_epoch(1)
        assert not backend.take_full_damage_request()

        backend.begin_transaction()
        backend.write_run(Point(), style, (Cell("x", style=style),))
        assert backend.commit()
        pair_calls = [call for call in api.calls if call[0] == "init_pair"]
        assert len(pair_calls) == 2
        assert pair_calls[0][1] == pair_calls[1][1] == 1

        with pytest.raises(ValueError, match="theme epoch"):
            backend.set_theme_epoch(-1)
    finally:
        close(backend, read_fd, write_fd)


def test_no_color_profile_never_allocates_pairs() -> None:
    read_fd, write_fd = os.pipe()
    api = FakeCurses()
    backend = CursesBackend(
        CursesConfig(
            environment={
                "TERM": "xterm-256color",
                "LANG": "C.UTF-8",
                "NO_COLOR": "1",
            },
            input_fd=read_fd,
            enable_signal_resize=False,
        ),
        _api=api,
    )
    try:
        assert backend.initialize().color.level.value == "mono"
        style = Style(fg=Color.named(2))
        backend.begin_transaction()
        backend.write_run(Point(), style, (Cell("x", style=style),))
        assert backend.commit()
        assert not any(call[0] == "init_pair" for call in api.calls)
    finally:
        close(backend, read_fd, write_fd)


def test_text_keys_control_chords_and_bounded_bracketed_paste_normalize() -> None:
    backend, api, read_fd, write_fd = initialized(paste_cap_bytes=4)
    try:
        api.window.input.extend(
            [
                "h",
                "i",
                api.KEY_LEFT,
                "\x03",
                *"\x1b[200~abcdef\x1b[201~",
            ]
        )
        events = []
        while (event := backend.poll_event()) is not None:
            events.append(event)
        assert [event.type for event in events] == [
            "input.text",
            "input.text",
            "input.key.pressed",
            "input.key.pressed",
            "input.paste",
        ]
        assert events[2].payload["key"] == "Left"
        assert events[3].payload["key"] == "Ctrl+C"
        assert events[3].modifiers == ("ctrl",)
        assert events[4].payload == {
            "text": "abcd",
            "size": 6,
            "truncated": True,
        }
    finally:
        close(backend, read_fd, write_fd)


def test_readable_descriptor_without_decoded_input_becomes_shutdown_intent() -> None:
    backend, _api, read_fd, write_fd = initialized()
    try:
        os.write(write_fd, b"eof")
        assert backend.poll_event() is None
        assert backend.take_shutdown_request()
        assert not backend.take_shutdown_request()
        os.read(read_fd, 3)
    finally:
        close(backend, read_fd, write_fd)


def test_mouse_click_and_motion_are_normalized_without_constants_leaking() -> None:
    backend, api, read_fd, write_fd = initialized()
    try:
        api.mouse = (0, 4, 2, 0, api.BUTTON1_CLICKED | api.BUTTON_CTRL)
        api.window.input.append(api.KEY_MOUSE)
        pressed = backend.poll_event()
        released = backend.poll_event()
        assert pressed is not None and pressed.type == "input.mouse.pressed"
        assert released is not None and released.type == "input.mouse.released"
        assert pressed.payload["x"] == 4 and pressed.payload["y"] == 2
        assert pressed.payload["button"] == "left"
        assert pressed.modifiers == ("ctrl",)

        api.mouse = (0, 8, 3, 0, api.REPORT_MOUSE_POSITION)
        api.window.input.append(api.KEY_MOUSE)
        moved = backend.poll_event()
        assert moved is not None and moved.type == "input.mouse.moved"
        assert moved.payload["x"] == 8
    finally:
        close(backend, read_fd, write_fd)


def test_resize_waits_for_settle_then_updates_profile_and_emits_once() -> None:
    clock = VirtualClock()
    backend, api, read_fd, write_fd = initialized(clock=clock)
    try:
        api.window.size = Size(30, 8)
        api.window.input.extend((api.KEY_RESIZE, api.KEY_RESIZE))
        assert backend.poll_event() is None
        clock.advance(119)
        assert backend.pending_events == 0
        clock.advance(1)
        assert backend.pending_events == 1
        resized = backend.poll_event()
        assert resized is not None and resized.type == "view.resized"
        assert resized.payload["old"] == {"width": 20, "height": 5}
        assert resized.payload["new"] == {"width": 30, "height": 8}
        assert backend.capabilities.size == Size(30, 8)
        assert backend.poll_event() is None
    finally:
        close(backend, read_fd, write_fd)


def test_async_wait_uses_fd_reader_and_does_not_block_ui_thread() -> None:
    backend, api, read_fd, write_fd = initialized()

    async def scenario() -> None:
        waiting = asyncio.create_task(backend.wait_for_event_async(1000))
        await asyncio.sleep(0)
        api.window.input.append("x")
        os.write(write_fd, b"x")
        assert await asyncio.wait_for(waiting, 1)
        os.read(read_fd, 1)
        event = backend.poll_event()
        assert event is not None and event.payload == {"text": "x"}

    try:
        asyncio.run(scenario())
    finally:
        close(backend, read_fd, write_fd)


@pytest.mark.skipif(not hasattr(signal, "SIGWINCH"), reason="POSIX signal only")
# Covers AVUI-AGT-017: signal handlers only queue input and resize
# events across the self-pipe seam, and shutdown restores the host's
# exact handlers.
# Covers AVUI-RUN-012 (POSIX half): signal handlers only queue
# self-pipe bytes; all handling executes on the runtime queue.
def test_signal_handlers_queue_controls_resize_and_restore_host_handlers() -> None:
    clock = VirtualClock()
    read_fd, write_fd = os.pipe()
    api = FakeCurses()
    before = signal.getsignal(signal.SIGWINCH)
    before_interrupt = signal.getsignal(signal.SIGINT)
    before_quit = signal.getsignal(signal.SIGQUIT)
    backend = CursesBackend(
        CursesConfig(
            environment={"TERM": "xterm-256color", "LANG": "C.UTF-8"},
            input_fd=read_fd,
            enable_signal_resize=True,
        ),
        clock=clock,
        _api=api,
    )
    try:
        backend.initialize()
        signal.raise_signal(signal.SIGINT)
        signal.raise_signal(signal.SIGQUIT)
        assert backend.wait_for_event(100)
        interrupted = backend.poll_event()
        quit_event = backend.poll_event()
        assert interrupted is not None
        assert interrupted.payload["key"] == "Ctrl+C"
        assert quit_event is not None
        assert quit_event.payload["key"] == "Ctrl+\\"

        api.window.size = Size(25, 6)
        signal.raise_signal(signal.SIGWINCH)
        assert backend.wait_for_event(100)
        assert backend.pending_events == 0
        clock.advance(120)
        assert backend.pending_events == 1
        event = backend.poll_event()
        assert event is not None and event.type == "view.resized"
    finally:
        backend.shutdown()
        os.close(read_fd)
        os.close(write_fd)
    assert signal.getsignal(signal.SIGWINCH) == before
    assert signal.getsignal(signal.SIGINT) == before_interrupt
    assert signal.getsignal(signal.SIGQUIT) == before_quit


def test_runtime_session_commits_input_and_ordered_restoration() -> None:
    clock = VirtualClock()
    read_fd, write_fd = os.pipe()
    os.set_blocking(read_fd, False)
    api = FakeCurses()
    backend = CursesBackend(config(read_fd), clock=clock, _api=api)
    application = Application("curses-runtime", clock)
    pipeline = FramePipeline(backend, clock)
    pipeline.mount("root", TextRoot())
    session = RuntimeSession(application, backend, pipeline)
    delivered = []

    def handle(event: object) -> None:
        delivered.append(event)
        session.request_shutdown("input complete")

    session.set_event_handler(handle)
    api.window.input.append("q")
    try:
        session.start()
        assert application.state is AppState.RUNNING
        assert len([call for call in api.calls if call[0] == "doupdate"]) == 1
        session.run_cycle()
        session.run_cycle()
        assert len(delivered) == 1
        assert application.state is AppState.TERMINATED
        assert api.calls[-1] == ("endwin",)
    finally:
        session.close()
        os.close(read_fd)
        os.close(write_fd)


@pytest.mark.skipif(os.name != "posix", reason="POSIX pseudo-terminal only")
def test_real_curses_transaction_and_exact_tty_restoration_through_pty() -> None:
    import fcntl
    import pty
    import struct
    import termios

    master_fd, slave_fd = pty.openpty()
    fcntl.ioctl(slave_fd, termios.TIOCSWINSZ, struct.pack("HHHH", 6, 30, 0, 0))
    before = termios.tcgetattr(slave_fd)
    repository = Path(__file__).resolve().parents[2]
    child = """
import fcntl
import os
import signal
import struct
import termios
import time
from avui.backend import CursesBackend, CursesConfig
from avui.core import Point
from avui.render import Cell, Style

backend = CursesBackend(CursesConfig(enable_signal_resize=True))
profile = backend.initialize()
assert profile.backend.name == "curses"
assert profile.size.width == 30 and profile.size.height == 6
backend.begin_transaction()
backend.write_run(Point(1, 1), Style(), (Cell("O"), Cell("K")))
backend.hide_cursor()
assert backend.commit()
fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 8, 40, 0, 0))
signal.raise_signal(signal.SIGWINCH)
assert backend.wait_for_event(100)
time.sleep(0.13)
resized = backend.poll_event()
assert resized is not None and resized.type == "view.resized"
assert resized.payload["new"] == {"width": 40, "height": 8}
backend.shutdown()
os.write(1, b"AVUI_CURSES_OK\\n")
"""
    environment = dict(os.environ)
    environment.update(
        {
            "PYTHONPATH": str(repository / "python"),
            "TERM": "xterm-256color",
            "LANG": "C.UTF-8",
        }
    )
    process = subprocess.Popen(
        [sys.executable, "-c", child],
        stdin=slave_fd,
        stdout=slave_fd,
        stderr=slave_fd,
        env=environment,
        close_fds=True,
    )
    os.set_blocking(master_fd, False)
    output = bytearray()
    try:
        process.wait(timeout=5)
        while True:
            try:
                chunk = os.read(master_fd, 65536)
            except BlockingIOError:
                break
            if not chunk:
                break
            output.extend(chunk)
        after = termios.tcgetattr(slave_fd)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=1)
        os.close(master_fd)
        os.close(slave_fd)
    assert process.returncode == 0, output.decode("utf-8", "replace")
    assert b"AVUI_CURSES_OK" in output
    assert after == before
