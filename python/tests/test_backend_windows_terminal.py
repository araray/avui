"""Tiered Windows Console/VT backend tests (AVUI-PY-017).

Console API with VT processing, typed-VT-unavailability fallback, polling,
and windows-console capability reporting in the backend profile.
"""

from __future__ import annotations

import asyncio
from collections import deque
import ctypes
import os

import pytest

from avui.backend import (
    AnsiVtBackend,
    AnsiVtConfig,
    BackendError,
    BackendErrorKind,
    CapabilityProfile,
    HeadlessBackend,
    InputModes,
    MouseMode,
    ReadStatus,
)
from avui.backend._windows_input import (
    WindowsKey,
    WindowsModifier,
    WindowsMouseButton,
    WindowsMouseEvent,
)
from avui.backend import _win32_console
from avui.backend.windows_terminal import (
    ConsoleFocusRecord,
    ConsoleHandles,
    ConsoleInputRecord,
    ConsoleKeyRecord,
    ConsoleMouseRecord,
    ConsoleResizeRecord,
    ConsoleScreenInfo,
    WindowsApiError,
    _make_windows_vt_transport,
)
from avui.backend.windows_tiered import (
    TieredWindowsBackend,
    WindowsTerminalTier,
    WindowsVtUnavailableError,
)
from avui.core import Size


class FakeConsoleApi:
    def __init__(self) -> None:
        self.handles = ConsoleHandles(10, 11)
        self.modes = {10: 0x0067, 11: 0x0002}
        self.input_code_page = 437
        self.output_code_page = 850
        self.info = ConsoleScreenInfo(97, 31, 10, 5)
        self.records: deque[ConsoleInputRecord] = deque()
        self.operations: list[tuple[object, ...]] = []
        self.failed_mode_updates: dict[tuple[object, int], int] = {}
        self.failed_mode_queries: dict[object, int] = {}
        self.fail_input_code_page = False
        self.fail_output_code_page = False
        self.write_actions: deque[int | None | WindowsApiError] = deque()
        self.writes: list[bytes] = []

    def standard_handles(self) -> ConsoleHandles:
        self.operations.append(("standard_handles",))
        return self.handles

    def get_console_mode(self, handle: object) -> int:
        self.operations.append(("get_mode", handle))
        if handle in self.failed_mode_queries:
            raise WindowsApiError(
                "injected mode query",
                self.failed_mode_queries[handle],
            )
        if type(handle) is not int:
            raise WindowsApiError("injected invalid handle", 6)
        return self.modes[handle]

    def set_console_mode(self, handle: object, mode: int) -> None:
        self.operations.append(("set_mode", handle, mode))
        code = self.failed_mode_updates.get((handle, mode))
        if code is not None:
            raise WindowsApiError("injected mode update", code)
        if type(handle) is not int:
            raise WindowsApiError("injected invalid handle", 6)
        self.modes[handle] = mode

    def get_input_code_page(self) -> int:
        self.operations.append(("get_input_cp",))
        return self.input_code_page

    def set_input_code_page(self, code_page: int) -> None:
        self.operations.append(("set_input_cp", code_page))
        if self.fail_input_code_page:
            raise WindowsApiError("injected input code page", 87)
        self.input_code_page = code_page

    def get_output_code_page(self) -> int:
        self.operations.append(("get_output_cp",))
        return self.output_code_page

    def set_output_code_page(self, code_page: int) -> None:
        self.operations.append(("set_output_cp", code_page))
        if self.fail_output_code_page:
            raise WindowsApiError("injected output code page", 87)
        self.output_code_page = code_page

    def screen_info(self, output: object) -> ConsoleScreenInfo:
        self.operations.append(("screen_info", output))
        return self.info

    def pending_input_count(self, input_handle: object) -> int:
        self.operations.append(("pending_input", input_handle))
        return len(self.records)

    def read_input(
        self,
        input_handle: object,
        max_records: int,
    ) -> tuple[ConsoleInputRecord, ...]:
        self.operations.append(("read_input", input_handle, max_records))
        selected: list[ConsoleInputRecord] = []
        while self.records and len(selected) < max_records:
            selected.append(self.records.popleft())
        return tuple(selected)

    def wait_input(self, input_handle: object, timeout_ms: int) -> bool:
        self.operations.append(("wait_input", input_handle, timeout_ms))
        return bool(self.records)

    def write(self, output: object, data: bytes) -> int | None:
        self.operations.append(("write", output, len(data)))
        self.writes.append(data)
        if self.write_actions:
            selected = self.write_actions.popleft()
            if isinstance(selected, WindowsApiError):
                raise selected
            return selected
        return len(data)


def test_transport_is_inert_acquires_in_order_and_restores_exactly() -> None:
    api = FakeConsoleApi()
    transport = _make_windows_vt_transport(api)
    assert not transport.acquired
    assert api.operations == []

    transport.acquire()
    try:
        assert transport.acquired
        assert transport.query_size() == Size(97, 31)
        assert api.modes == {10: 0x0298, 11: 0x000F}
        assert api.input_code_page == 65001
        assert api.output_code_page == 65001
        assert api.operations[:9] == [
            ("standard_handles",),
            ("get_mode", 11),
            ("get_output_cp",),
            ("set_mode", 11, 0x000F),
            ("set_output_cp", 65001),
            ("get_mode", 10),
            ("get_input_cp",),
            ("set_input_cp", 65001),
            ("set_mode", 10, 0x0298),
        ]
    finally:
        transport.release()
    transport.release()
    assert not transport.acquired
    assert api.modes == {10: 0x0067, 11: 0x0002}
    assert api.input_code_page == 437
    assert api.output_code_page == 850
    assert api.operations[-4:] == [
        ("set_mode", 10, 0x0067),
        ("set_input_cp", 437),
        ("set_output_cp", 850),
        ("set_mode", 11, 0x0002),
    ]


def test_newline_retry_typed_unavailability_and_unrelated_faults() -> None:
    api = FakeConsoleApi()
    api.failed_mode_updates[(11, 0x000F)] = 87
    transport = _make_windows_vt_transport(api)
    transport.acquire()
    try:
        assert api.modes[11] == 0x0007
    finally:
        transport.release()

    unavailable_api = FakeConsoleApi()
    unavailable_api.failed_mode_updates.update({(11, 0x000F): 87, (11, 0x0007): 87})
    unavailable = _make_windows_vt_transport(unavailable_api)
    with pytest.raises(WindowsVtUnavailableError):
        unavailable.acquire()
    assert unavailable_api.modes == {10: 0x0067, 11: 0x0002}
    assert unavailable_api.input_code_page == 437
    assert unavailable_api.output_code_page == 850

    invalid_api = FakeConsoleApi()
    invalid_api.failed_mode_queries[11] = 6
    invalid = _make_windows_vt_transport(invalid_api)
    with pytest.raises(BackendError) as captured:
        invalid.acquire()
    assert not isinstance(captured.value, WindowsVtUnavailableError)
    assert "must be Windows Console handles" in str(captured.value)


def test_partial_acquisition_rolls_back_and_console_reservation_is_exclusive() -> None:
    failed_api = FakeConsoleApi()
    failed_api.failed_mode_queries[10] = 6
    failed = _make_windows_vt_transport(failed_api)
    with pytest.raises(BackendError) as captured:
        failed.acquire()
    assert not isinstance(captured.value, WindowsVtUnavailableError)
    assert failed_api.modes == {10: 0x0067, 11: 0x0002}
    assert failed_api.output_code_page == 850

    first = _make_windows_vt_transport(FakeConsoleApi())
    second = _make_windows_vt_transport(FakeConsoleApi())
    first.acquire()
    try:
        with pytest.raises(BackendError, match="already acquired"):
            second.acquire()
    finally:
        first.release()
    second.acquire()
    second.release()


def test_console_records_translate_with_window_relative_mouse_and_resize() -> None:
    api = FakeConsoleApi()
    api.records.extend(
        (
            ConsoleKeyRecord(
                True,
                1,
                WindowsKey.OTHER,
                ord("a"),
                WindowsModifier.NONE,
            ),
            ConsoleKeyRecord(
                False,
                1,
                WindowsKey.OTHER,
                ord("z"),
                WindowsModifier.NONE,
            ),
            ConsoleMouseRecord(
                WindowsMouseEvent.BUTTON,
                14,
                7,
                WindowsMouseButton.LEFT,
                0,
                WindowsModifier.CONTROL,
            ),
            ConsoleFocusRecord(True),
            ConsoleResizeRecord(),
        )
    )
    transport = _make_windows_vt_transport(api)
    transport.acquire()
    try:
        transport.input_modes_changed(True, MouseMode.SGR_1006)
        assert transport.wait_for_activity(0)
        first = transport.read(2)
        assert first.status is ReadStatus.DATA and first.data == b"a\x1b"
        assert transport.read(4096).data == b"[<16;5;3M\x1b[I"
        assert transport.wait_for_activity(0)
        assert not transport.wait_readable(0)
        assert transport.consume_resize_notification()
        assert not transport.consume_resize_notification()
    finally:
        transport.release()


def test_output_is_chunked_partial_safe_and_typed() -> None:
    api = FakeConsoleApi()
    transport = _make_windows_vt_transport(api)
    transport.acquire()
    try:
        data = b"x" * (64 * 1024 + 17)
        api.write_actions.extend((10, 64 * 1024 - 10, 17))
        assert transport.write_all(data)
        assert [len(value) for value in api.writes] == [64 * 1024, 64 * 1024, 17]

        api.writes.clear()
        api.write_actions.append(None)
        assert not transport.write_all(b"busy")
        api.write_actions.append(WindowsApiError("injected output", 6))
        with pytest.raises(BackendError, match="injected output"):
            transport.write_all(b"fatal")
    finally:
        transport.release()


def test_backend_publishes_windows_profile_and_async_waits_off_thread() -> None:
    api = FakeConsoleApi()
    transport = _make_windows_vt_transport(api)
    backend = AnsiVtBackend(
        transport,
        AnsiVtConfig(environment={"TERM": "", "LANG": "C.UTF-8"}),
    )
    profile = backend.initialize()
    try:
        assert profile.backend.name == "windows-console"
        assert profile.terminal.cache_key == "windows-console-vt"
        assert profile.size == Size(97, 31)
        assert profile.color.level.value == "truecolor"
        assert profile.unicode.utf8
        assert profile.output.cursor_control
        assert profile.output.cursor_shape
        assert profile.output.title
        assert not profile.output.hyperlinks
        assert profile.input.mouse is MouseMode.SGR_1006
        assert profile.input.focus_events
        assert profile.discovery.sources == ("windows-console", "env")

        api.records.append(
            ConsoleKeyRecord(
                True,
                1,
                WindowsKey.OTHER,
                ord("q"),
                WindowsModifier.NONE,
            )
        )

        async def wait() -> None:
            assert await backend.wait_for_event_async(20)

        asyncio.run(wait())
        event = backend.poll_event()
        assert event is not None and event.payload["text"] == "q"
    finally:
        backend.shutdown()
    assert api.modes == {10: 0x0067, 11: 0x0002}
    assert api.input_code_page == 437
    assert api.output_code_page == 850


class VtUnavailableBackend(HeadlessBackend):
    def initialize(self) -> CapabilityProfile:
        raise WindowsVtUnavailableError("injected VT rejection")


class OtherInitializationFailureBackend(HeadlessBackend):
    def initialize(self) -> CapabilityProfile:
        raise BackendError(
            BackendErrorKind.FATAL,
            "initialize",
            "injected unrelated failure",
        )


# Covers AVUI-BCK-009: the Windows tier selector prefers VT and
# falls back to the legacy console API only on typed VT failure.
def test_tier_selector_falls_back_only_for_typed_vt_unavailability() -> None:
    fallbacks = 0

    def fallback() -> HeadlessBackend:
        nonlocal fallbacks
        fallbacks += 1
        return HeadlessBackend()

    preferred = TieredWindowsBackend(HeadlessBackend, fallback)
    assert preferred.initialize().backend.name == "headless"
    assert preferred.selected_tier is WindowsTerminalTier.VT
    assert fallbacks == 0
    assert preferred.size == Size(80, 24)
    preferred.shutdown()
    assert preferred.selected_tier is WindowsTerminalTier.UNSELECTED
    assert preferred.initialize().backend.name == "headless"
    assert preferred.selected_tier is WindowsTerminalTier.VT
    preferred.shutdown()

    selected = TieredWindowsBackend(VtUnavailableBackend, fallback)
    assert selected.initialize().backend.name == "headless"
    assert selected.selected_tier is WindowsTerminalTier.LEGACY
    assert fallbacks == 1
    selected.shutdown()

    rejected = TieredWindowsBackend(OtherInitializationFailureBackend, fallback)
    with pytest.raises(BackendError):
        rejected.initialize()
    assert rejected.selected_tier is WindowsTerminalTier.UNSELECTED
    assert fallbacks == 1


def test_native_record_mapping_is_closed_and_matches_win32_constants() -> None:
    assert len(_win32_console._VIRTUAL_KEYS) == 39
    assert _win32_console._VIRTUAL_KEYS[0x70] is WindowsKey.F1
    assert _win32_console._VIRTUAL_KEYS[0x87] is WindowsKey.F24
    assert _win32_console._VIRTUAL_KEYS[0x26] is WindowsKey.UP
    assert _win32_console._modifiers(0x0010) is WindowsModifier.SHIFT
    assert _win32_console._modifiers(0x0001 | 0x0008) == (
        WindowsModifier.ALT | WindowsModifier.CONTROL | WindowsModifier.ALT_GR
    )
    assert _win32_console._buttons(0x0007) == (
        WindowsMouseButton.LEFT | WindowsMouseButton.MIDDLE | WindowsMouseButton.RIGHT
    )
    assert _win32_console._mouse_event(0x0004 | 0x0001) is (
        WindowsMouseEvent.WHEEL_VERTICAL
    )
    assert _win32_console._signed_high_word(0x00780000) == 120
    assert _win32_console._signed_high_word(0xFF880000) == -120
    if os.name == "nt":
        assert ctypes.sizeof(_win32_console._INPUT_RECORD) == 20


class RecordingTierBackend(HeadlessBackend):
    """PORT-011: stands in for a tier's active backend and records ops."""

    def __init__(self) -> None:
        super().__init__()
        self.operations: list[str] = []
        self.commit_results: deque[bool] = deque()
        self.damage_flags: deque[bool] = deque()
        self.fatal_operation: str | None = None

    def _record(self, name: str) -> None:
        self.operations.append(name)
        if self.fatal_operation == name:
            raise WindowsVtUnavailableError(f"injected {name} failure")

    def initialize(self) -> CapabilityProfile:
        self._record("initialize")
        return super().initialize()

    def shutdown(self) -> None:
        self._record("shutdown")
        super().shutdown()

    @property
    def size(self) -> Size:
        self._record("size")
        return super().size

    def poll_event(self) -> object:
        self._record("poll_event")
        return super().poll_event()

    @property
    def pending_events(self) -> int:
        self._record("pending_events")
        return super().pending_events

    def wait_for_event(self, timeout_ms: int) -> bool:
        self._record("wait_for_event")
        return super().wait_for_event(timeout_ms)

    def take_shutdown_request(self) -> bool:
        self._record("take_shutdown_request")
        return super().take_shutdown_request()

    def set_theme_epoch(self, epoch: int) -> None:
        self._record("set_theme_epoch")
        super().set_theme_epoch(epoch)

    def begin_transaction(self) -> None:
        self._record("begin_transaction")
        super().begin_transaction()

    def write_run(self, at: object, style: object, cells: object) -> None:
        self._record("write_run")
        super().write_run(at, style, cells)

    def clear_region(self, rect: object, style: object) -> None:
        self._record("clear_region")
        super().clear_region(rect, style)

    def set_cursor(self, cursor: object) -> None:
        self._record("set_cursor")
        super().set_cursor(cursor)

    def hide_cursor(self) -> None:
        self._record("hide_cursor")
        super().hide_cursor()

    def commit(self) -> bool:
        self._record("commit")
        if self.commit_results:
            return self.commit_results.popleft()
        return super().commit()

    def set_title(self, title: str) -> None:
        self._record("set_title")
        super().set_title(title)

    def set_input_modes(self, requested: object) -> object:
        self._record("set_input_modes")
        return super().set_input_modes(requested)

    def write_clipboard(self, text: str) -> bool:
        self._record("write_clipboard")
        return super().write_clipboard(text)

    @property
    def capabilities(self) -> CapabilityProfile:
        self._record("capabilities")
        return super().capabilities

    @property
    def full_damage_requested(self) -> bool:
        self._record("full_damage_requested")
        return self.damage_flags.popleft() if self.damage_flags else False

    def take_full_damage_request(self) -> bool:
        self._record("take_full_damage_request")
        return self.damage_flags.popleft() if self.damage_flags else False


def _drive_full_contract(backend: object) -> None:
    from avui.core import Point, Rect
    from avui.render import Cell, Cursor, CursorShape, Style

    backend.size
    backend.pending_events
    backend.capabilities
    backend.full_damage_requested
    backend.poll_event()
    backend.wait_for_event(0)
    backend.take_shutdown_request()
    backend.set_theme_epoch(1)
    backend.take_full_damage_request()
    backend.begin_transaction()
    backend.write_run(Point(), Style(), (Cell("A"),))
    backend.clear_region(Rect.from_xywh(0, 0, 1, 1), Style())
    backend.set_cursor(Cursor(Point(), CursorShape.BLOCK))
    backend.hide_cursor()
    backend.commit()
    backend.set_title("tier")
    backend.set_input_modes(InputModes())
    assert backend.write_clipboard("hash") is False


_DRIVEN_OPERATIONS = (
    "size",
    "pending_events",
    "capabilities",
    "full_damage_requested",
    "poll_event",
    "wait_for_event",
    "take_shutdown_request",
    "set_theme_epoch",
    "take_full_damage_request",
    "begin_transaction",
    "write_run",
    "clear_region",
    "set_cursor",
    "hide_cursor",
    "commit",
    "set_title",
    "set_input_modes",
    "write_clipboard",
)


def test_each_tier_upholds_the_full_backend_contract_with_delegation() -> None:
    """PORT-011: every Backend op, write_clipboard included, reaches the
    selected tier; tier selection happens only at initialize."""

    vt_active = RecordingTierBackend()
    legacy_active = RecordingTierBackend()
    tier = TieredWindowsBackend(
        lambda: vt_active,
        lambda: legacy_active,
    )
    assert tier.initialize().backend.name == "headless"
    assert tier.selected_tier is WindowsTerminalTier.VT
    _drive_full_contract(tier)
    assert vt_active.operations == ["initialize", *_DRIVEN_OPERATIONS]
    assert legacy_active.operations == []
    tier.shutdown()

    unavailable = TieredWindowsBackend(
        VtUnavailableBackend,
        lambda: legacy_active,
    )
    assert unavailable.initialize().backend.name == "headless"
    assert unavailable.selected_tier is WindowsTerminalTier.LEGACY
    _drive_full_contract(unavailable)
    assert legacy_active.operations == ["initialize", *_DRIVEN_OPERATIONS]
    unavailable.shutdown()


def test_mid_session_recoverable_failure_keeps_tier_and_requests_damage() -> None:
    """PORT-011: commit() -> False is a recoverable degradation: the
    full-damage request propagates, the tier stays selected, and no
    re-initialization or re-tier happens."""

    active = RecordingTierBackend()
    active.commit_results.append(False)
    active.damage_flags.extend((True, True))
    tier = TieredWindowsBackend(lambda: active, HeadlessBackend)
    tier.initialize()
    assert tier.selected_tier is WindowsTerminalTier.VT
    initial_initialize_calls = active.operations.count("initialize")

    assert tier.commit() is False
    assert tier.full_damage_requested is True
    assert tier.take_full_damage_request() is True
    assert tier.selected_tier is WindowsTerminalTier.VT
    assert active.operations.count("initialize") == initial_initialize_calls
    tier.shutdown()


def test_mid_session_typed_failure_propagates_without_fallback() -> None:
    """PORT-011: a WindowsVtUnavailableError raised mid-session by the
    active tier propagates; the selector never silently re-tiers."""

    fallbacks = 0

    def legacy_factory() -> HeadlessBackend:
        nonlocal fallbacks
        fallbacks += 1
        return HeadlessBackend()

    active = RecordingTierBackend()
    active.fatal_operation = "poll_event"
    tier = TieredWindowsBackend(lambda: active, legacy_factory)
    tier.initialize()
    assert tier.selected_tier is WindowsTerminalTier.VT

    with pytest.raises(WindowsVtUnavailableError):
        tier.poll_event()
    assert fallbacks == 0
    assert tier.selected_tier is WindowsTerminalTier.VT
    tier.shutdown()
