"""Semantic and native-seam coverage for the legacy Windows Console tier."""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
import asyncio
import ctypes
import os

import pytest

from avui.backend import (
    AnsiVtConfig,
    BackendError,
    ClipboardMode,
    ColorLevel,
    HeadlessBackend,
    InputModes,
    LegacyConsoleCell,
    LegacyWindowsConsoleBackend,
    LegacyWindowsConsoleConfig,
    MouseMode,
    ReadResult,
    ReadStatus,
    TerminalControl,
    WindowsTerminalTier,
    WindowsVtUnavailableError,
)
from avui.backend import _win32_console
from avui.backend.windows_legacy import _make_windows_legacy_transport
from avui.backend.windows_terminal import (
    ConsoleHandles,
    ConsoleInputRecord,
    ConsoleScreenInfo,
    WindowsApiError,
    make_windows_terminal_backend,
)
from avui.core import Point, Rect, Size
from avui.render import (
    Attr,
    Cell,
    Color,
    Cursor,
    CursorShape,
    FramePipeline,
    Paintable,
    Painter,
    Style,
)
from avui.runtime import AppState, Application, RuntimeSession, VirtualClock


@dataclass(frozen=True, slots=True)
class CapturedFrame:
    size: Size
    cells: tuple[LegacyConsoleCell, ...]
    cursor: Cursor | None
    title: str | None


class FakeLegacyTransport:
    def __init__(self) -> None:
        self.current_size = Size(6, 2)
        self.reads: deque[ReadResult] = deque()
        self.write_results: deque[bool | BaseException] = deque()
        self.frames: list[CapturedFrame] = []
        self.successful: list[CapturedFrame] = []
        self.operations: list[tuple[object, ...]] = []
        self.waits: list[int] = []
        self.resize_pending = False
        self.control_notifications: deque[TerminalControl] = deque()
        self.wait_ready = False
        self.modes: list[tuple[bool, MouseMode]] = []
        self._acquired = False
        self._input_bytes_dropped = 0

    @property
    def acquired(self) -> bool:
        return self._acquired

    @property
    def default_foreground(self) -> int:
        return 7

    @property
    def default_background(self) -> int:
        return 0

    @property
    def input_bytes_dropped(self) -> int:
        return self._input_bytes_dropped

    @property
    def cleanup_errors(self) -> int:
        return 0

    def acquire(self) -> None:
        self.operations.append(("acquire",))
        self._acquired = True

    def restore_input(self) -> None:
        self.operations.append(("restore_input",))

    def release(self) -> None:
        self.operations.append(("release",))
        self._acquired = False

    def query_size(self) -> Size:
        return self.current_size

    def read(self, max_bytes: int) -> ReadResult:
        self.operations.append(("read", max_bytes))
        return self.reads.popleft() if self.reads else ReadResult()

    def wait_for_activity(self, timeout_ms: int) -> bool:
        self.waits.append(timeout_ms)
        return self.wait_ready

    def consume_resize_notification(self) -> bool:
        selected = self.resize_pending
        self.resize_pending = False
        return selected

    def consume_control_notification(self) -> TerminalControl:
        return (
            self.control_notifications.popleft()
            if self.control_notifications
            else TerminalControl.NONE
        )

    def input_modes_changed(self, focus_events: bool, mouse: MouseMode) -> None:
        self.modes.append((focus_events, mouse))

    def write_frame(
        self,
        size: Size,
        cells: Sequence[LegacyConsoleCell],
        cursor: Cursor | None,
        title: str | None,
    ) -> bool:
        frame = CapturedFrame(size, tuple(cells), cursor, title)
        self.frames.append(frame)
        if self.write_results:
            selected = self.write_results.popleft()
            if isinstance(selected, BaseException):
                raise selected
            if not selected:
                return False
        self.successful.append(frame)
        return True


def initialized(
    config: LegacyWindowsConsoleConfig | None = None,
    *,
    clock: VirtualClock | None = None,
) -> tuple[LegacyWindowsConsoleBackend, FakeLegacyTransport]:
    transport = FakeLegacyTransport()
    selected = config or LegacyWindowsConsoleConfig(environment={})
    backend = LegacyWindowsConsoleBackend(transport, selected, clock=clock)
    backend.initialize()
    return backend, transport


def test_config_and_cell_enforce_closed_legacy_bounds() -> None:
    with pytest.raises(ValueError):
        LegacyWindowsConsoleConfig(max_transaction_bytes=0)
    with pytest.raises(TypeError):
        LegacyWindowsConsoleConfig(environment={"TERM": 1})  # type: ignore[dict-item]
    with pytest.raises(ValueError):
        LegacyConsoleCell("ab")
    with pytest.raises(ValueError):
        LegacyConsoleCell("😀")
    with pytest.raises(ValueError):
        LegacyConsoleCell("x", 16, 0)


def test_backend_publishes_honest_reduced_capabilities_and_modes() -> None:
    backend, transport = initialized(
        LegacyWindowsConsoleConfig(
            environment={},
            color_level_override=ColorLevel.TRUECOLOR,
        )
    )
    profile = backend.capabilities
    assert profile.backend.name == "windows-console-legacy"
    assert profile.color.level is ColorLevel.COLORS_16
    assert profile.attributes.bold and profile.attributes.reverse
    assert not profile.attributes.dim
    assert not profile.attributes.underline
    assert not profile.unicode.utf8
    assert not profile.unicode.emoji_wide
    assert profile.input.mouse is MouseMode.SGR_1006
    assert not profile.input.focus_events
    assert not profile.input.bracketed_paste
    assert profile.output.cursor_control
    assert not profile.output.cursor_shape
    assert profile.output.title
    assert not profile.output.hyperlinks
    assert profile.output.clipboard is ClipboardMode.NONE
    assert not profile.output.synchronized_output
    assert profile.terminal.cache_key == "windows-console-legacy"
    assert profile.discovery.sources == ("windows-console", "override")

    effective = backend.set_input_modes(InputModes(True, True, MouseMode.X10, True))
    assert effective == InputModes(False, False, MouseMode.SGR_1006, False)
    assert transport.modes == [(False, MouseMode.SGR_1006)]


def test_semantic_frame_reduces_style_text_links_title_and_cursor() -> None:
    backend, transport = initialized()
    style = Style(
        fg=Color.named(1),
        bg=Color.named(2),
        attrs=Attr.BOLD | Attr.REVERSE,
    )
    linked = Cell("A", link="https://example.invalid")
    combined = Cell("e\u0301")

    backend.set_title("legacy\nconsole")
    backend.begin_transaction()
    backend.write_run(
        Point(),
        style,
        (linked, Cell.wide_lead("界"), Cell.wide_continuation(), combined),
    )
    backend.clear_region(
        Rect.from_xywh(4, 0, 1, 1),
        Style(fg=Color.named(3), bg=Color.named(4)),
    )
    backend.set_cursor(Cursor(Point(3, 1), CursorShape.BAR))
    assert backend.commit()

    frame = transport.successful[-1]
    assert frame.size == Size(6, 2)
    assert frame.cells[:5] == (
        LegacyConsoleCell("A", 2, 9),
        LegacyConsoleCell("界", 2, 9),
        LegacyConsoleCell(" ", 2, 9),
        LegacyConsoleCell("\ufffd", 2, 9),
        LegacyConsoleCell(" ", 3, 4),
    )
    assert frame.cursor == Cursor(Point(3, 1), CursorShape.BAR)
    assert frame.title == "legacy console"
    assert backend.hyperlinks_dropped == 1
    assert backend.glyphs_replaced == 1
    assert backend.commits_succeeded == 1

    backend.begin_transaction()
    with pytest.raises(BackendError, match="valid Unicode scalar"):
        backend.write_run(Point(), Style(), (Cell("\ud800"),))


def test_recoverable_commit_keeps_shadow_requests_damage_and_escalates() -> None:
    backend, transport = initialized(
        LegacyWindowsConsoleConfig(
            environment={},
            max_recoverable_commits=2,
        )
    )
    backend.begin_transaction()
    assert backend.commit()

    transport.write_results.append(False)
    backend.begin_transaction()
    backend.write_run(Point(), Style(), (Cell("X"),))
    assert not backend.commit()
    assert backend.take_full_damage_request()

    backend.begin_transaction()
    assert backend.commit()
    assert transport.frames[-2].cells[0].glyph == "X"
    assert transport.frames[-1].cells[0].glyph == " "
    assert backend.commits_attempted == 3
    assert backend.commits_succeeded == 2

    transport.write_results.extend((False, False))
    backend.begin_transaction()
    assert not backend.commit()
    backend.begin_transaction()
    with pytest.raises(BackendError, match="repeated output failure"):
        backend.commit()


def test_input_resize_wait_bounds_and_shutdown_restoration() -> None:
    clock = VirtualClock()
    backend, transport = initialized(clock=clock)
    transport._input_bytes_dropped = 9
    transport.reads.append(ReadResult(ReadStatus.DATA, b"a\x1b[A"))

    first = backend.poll_event()
    second = backend.poll_event()
    assert first is not None and first.payload["text"] == "a"
    assert second is not None and second.payload["key"] == "Up"
    assert backend.input_bytes_dropped == 9

    transport.resize_pending = True
    transport.current_size = Size(9, 4)
    assert backend.poll_event() is None
    clock.advance_ms(119)
    assert backend.poll_event() is None
    clock.advance_ms(1)
    resized = backend.poll_event()
    assert resized is not None and resized.type == "view.resized"
    assert resized.payload["new"] == {"width": 9, "height": 4}
    assert backend.size == Size(9, 4)
    assert backend.take_full_damage_request()

    transport.reads.append(ReadResult(ReadStatus.DATA, b"\x1b"))
    assert backend.poll_event() is None
    assert not backend.wait_for_event(1000)
    assert transport.waits[-1] == 25

    async def wait() -> None:
        assert not await backend.wait_for_event_async(10)

    asyncio.run(wait())
    backend.shutdown()
    assert transport.operations[-2:] == [("restore_input",), ("release",)]
    assert backend.initialize().size == Size(9, 4)
    transport.reads.append(ReadResult(ReadStatus.DATA, b"x"))
    resumed = backend.poll_event()
    assert resumed is not None
    assert resumed.type == "input.text" and resumed.payload["text"] == "x"
    backend.shutdown()
    assert transport.operations.count(("acquire",)) == 2

    bounded_transport = FakeLegacyTransport()
    bounded = LegacyWindowsConsoleBackend(
        bounded_transport,
        LegacyWindowsConsoleConfig(environment={}, max_transaction_bytes=1),
    )
    with pytest.raises(BackendError, match="transaction bound"):
        bounded.initialize()
    assert bounded_transport.operations == [
        ("acquire",),
        ("restore_input",),
        ("release",),
    ]


# Covers AVUI-AGT-017: console control notifications become queued
# input events and never tear the frame transaction.
def test_control_notifications_cannot_tear_frame_transaction() -> None:
    backend, transport = initialized()
    transport.control_notifications.append(TerminalControl.INTERRUPT)

    backend.begin_transaction()
    interrupted = backend.poll_event()
    assert interrupted is not None and interrupted.payload["key"] == "Ctrl+C"
    assert backend.commit()

    transport.control_notifications.append(TerminalControl.QUIT)
    quit_event = backend.poll_event()
    assert quit_event is not None and quit_event.payload["key"] == "Ctrl+\\"
    assert backend.commits_attempted == 1
    assert backend.commits_succeeded == 1


class TextRoot(Paintable):
    def __init__(self) -> None:
        self.rect = Rect()

    def measure(self, available: Size) -> Size:
        return available

    def arrange(self, final_rect: Rect) -> None:
        self.rect = final_rect

    def paint(self, painter: Painter) -> None:
        painter.write_text(self.rect.origin, "ready")


def test_runtime_session_owns_frame_input_and_ordered_restoration() -> None:
    clock = VirtualClock()
    transport = FakeLegacyTransport()
    transport.reads.append(ReadResult(ReadStatus.DATA, b"q"))
    backend = LegacyWindowsConsoleBackend(
        transport,
        LegacyWindowsConsoleConfig(environment={}),
        clock=clock,
    )
    application = Application("legacy-runtime", clock)
    pipeline = FramePipeline(backend, clock)
    pipeline.mount("root", TextRoot())
    session = RuntimeSession(application, backend, pipeline)
    delivered: list[object] = []

    def handle(event: object) -> None:
        delivered.append(event)
        session.request_shutdown("input complete")

    session.set_event_handler(handle)
    session.start()
    assert application.state is AppState.RUNNING
    assert transport.successful[-1].cells[0].glyph == "r"
    session.run_cycle()
    session.run_cycle()
    assert len(delivered) == 1
    assert application.state is AppState.TERMINATED
    assert transport.operations[-1] == ("release",)
    session.close()


class FakeLegacyConsoleApi:
    def __init__(self) -> None:
        self.handles = ConsoleHandles(10, 11)
        self.modes = {10: 0x0067, 11: 0x0002, 12: 0x0000}
        self.info = {
            11: ConsoleScreenInfo(9, 4, 2, 1),
            12: ConsoleScreenInfo(9, 4, 0, 0),
        }
        self.records: deque[ConsoleInputRecord] = deque()
        self.operations: list[tuple[object, ...]] = []
        self.title = "original title"
        self.active = 11
        self.closed: list[object] = []
        self.frames: list[CapturedFrame] = []
        self.fail_activation = False

    def standard_handles(self) -> ConsoleHandles:
        self.operations.append(("standard_handles",))
        return self.handles

    def get_console_mode(self, handle: object) -> int:
        self.operations.append(("get_mode", handle))
        if type(handle) is not int or handle not in self.modes:
            raise WindowsApiError("injected mode query", 6)
        return self.modes[handle]

    def set_console_mode(self, handle: object, mode: int) -> None:
        self.operations.append(("set_mode", handle, mode))
        assert type(handle) is int
        self.modes[handle] = mode

    def get_input_code_page(self) -> int:
        return 437

    def set_input_code_page(self, code_page: int) -> None:
        self.operations.append(("set_input_cp", code_page))

    def get_output_code_page(self) -> int:
        return 437

    def set_output_code_page(self, code_page: int) -> None:
        self.operations.append(("set_output_cp", code_page))

    def screen_info(self, output: object) -> ConsoleScreenInfo:
        self.operations.append(("screen_info", output))
        if type(output) is not int or output not in self.info:
            raise WindowsApiError("injected screen query", 6)
        return self.info[output]

    def pending_input_count(self, input_handle: object) -> int:
        return len(self.records)

    def read_input(
        self,
        input_handle: object,
        max_records: int,
    ) -> tuple[ConsoleInputRecord, ...]:
        selected: list[ConsoleInputRecord] = []
        while self.records and len(selected) < max_records:
            selected.append(self.records.popleft())
        return tuple(selected)

    def wait_input(self, input_handle: object, timeout_ms: int) -> bool:
        return bool(self.records)

    def write(self, output: object, data: bytes) -> int | None:
        return len(data)

    def legacy_default_colors(self, output: object) -> tuple[int, int]:
        self.operations.append(("default_colors", output))
        return 7, 1

    def get_console_title(self) -> str:
        self.operations.append(("get_title",))
        return self.title

    def set_console_title(self, title: str) -> None:
        self.operations.append(("set_title", title))
        self.title = title

    def create_legacy_screen_buffer(
        self,
        size: Size,
        foreground: int,
        background: int,
    ) -> object:
        self.operations.append(("create_buffer", size, foreground, background))
        return 12

    def set_active_screen_buffer(self, output: object) -> None:
        self.operations.append(("activate", output))
        if self.fail_activation and output == 12:
            raise WindowsApiError("injected activation", 87)
        assert type(output) is int
        self.active = output

    def close_handle(self, handle: object) -> None:
        self.operations.append(("close", handle))
        self.closed.append(handle)

    def write_legacy_frame(
        self,
        output: object,
        size: Size,
        cells: Sequence[LegacyConsoleCell],
        cursor: Cursor | None,
        title: str | None,
    ) -> bool:
        self.operations.append(("write_frame", output, size))
        self.frames.append(CapturedFrame(size, tuple(cells), cursor, title))
        return self.info[output].width == size.width


def test_native_transport_owns_alternate_buffer_and_restores_exactly() -> None:
    api = FakeLegacyConsoleApi()
    transport = _make_windows_legacy_transport(api)
    assert not transport.acquired
    assert api.operations == []

    transport.acquire()
    assert transport.acquired
    assert transport.query_size() == Size(9, 4)
    assert transport.default_foreground == 7
    assert transport.default_background == 1
    assert api.active == 12
    assert api.modes[10] == 0x0098
    cells = (LegacyConsoleCell(),) * 36
    assert transport.write_frame(Size(9, 4), cells, None, "active title")
    assert api.frames[-1].title == "active title"

    transport.release()
    transport.release()
    assert not transport.acquired
    assert api.active == 11
    assert api.title == "original title"
    assert api.closed == [12]
    assert api.modes[10] == 0x0067
    assert api.operations[-4:] == [
        ("set_mode", 10, 0x0067),
        ("activate", 11),
        ("set_title", "original title"),
        ("close", 12),
    ]


def test_native_transport_rolls_back_partial_acquisition_and_reservation() -> None:
    failed_api = FakeLegacyConsoleApi()
    failed_api.fail_activation = True
    with pytest.raises(WindowsApiError, match="injected activation"):
        _make_windows_legacy_transport(failed_api).acquire()
    assert failed_api.active == 11
    assert failed_api.title == "original title"
    assert failed_api.closed == [12]

    replacement = _make_windows_legacy_transport(FakeLegacyConsoleApi())
    replacement.acquire()
    replacement.release()


def test_production_tier_factory_maps_config_to_legacy_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import avui.backend.windows_legacy as legacy_module
    import avui.backend.windows_terminal as terminal_module

    captured: list[LegacyWindowsConsoleConfig] = []

    class VtUnavailableBackend(HeadlessBackend):
        def initialize(self):  # type: ignore[no-untyped-def]
            raise WindowsVtUnavailableError("injected VT rejection")

    def preferred(*args: object, **kwargs: object) -> HeadlessBackend:
        return VtUnavailableBackend()

    def fallback(
        config: LegacyWindowsConsoleConfig,
        **kwargs: object,
    ) -> HeadlessBackend:
        captured.append(config)
        return HeadlessBackend()

    monkeypatch.setattr(terminal_module, "make_windows_vt_backend", preferred)
    monkeypatch.setattr(legacy_module, "make_windows_legacy_backend", fallback)
    config = AnsiVtConfig(
        backend_version="mapped",
        initial_size=Size(91, 27),
        environment={"TERM": ""},
        max_transaction_bytes=123456,
    )
    backend = make_windows_terminal_backend(config)
    assert backend.initialize().backend.name == "headless"
    assert backend.selected_tier is WindowsTerminalTier.LEGACY
    assert captured == [
        LegacyWindowsConsoleConfig(
            backend_version="mapped",
            initial_size=Size(91, 27),
            environment={"TERM": ""},
            max_transaction_bytes=123456,
        )
    ]
    backend.shutdown()


def test_native_color_and_structure_mapping_matches_win32_contract() -> None:
    assert _win32_console._console_color_index(0x0004, background=False) == 1
    assert _win32_console._console_color_index(0x0040, background=True) == 1
    assert _win32_console._console_color_bits(15, background=False) == 0x000F
    assert _win32_console._console_color_bits(15, background=True) == 0x00F0
    if os.name == "nt":
        assert ctypes.sizeof(_win32_console._CHAR_INFO) == 4
        assert ctypes.sizeof(_win32_console._CONSOLE_CURSOR_INFO) == 8
