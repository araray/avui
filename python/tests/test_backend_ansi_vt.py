"""Deterministic direct ANSI/VT backend conformance (AVUI-BCK-014)."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field, replace
from typing import Any, Mapping

import pytest

from avui.backend import (
    AnsiVtBackend,
    AnsiVtConfig,
    AttributeCapabilities,
    BackendError,
    BackendErrorKind,
    BackendInfo,
    CapabilityProfile,
    ClipboardMode,
    ColorCapabilities,
    ColorLevel,
    DiscoveryOptions,
    DiscoveryInfo,
    INPUT_CHUNK_BYTES,
    InputCapabilities,
    InputModes,
    KeyboardEnhancementPolicy,
    KeyboardProtocol,
    MemoryTransport,
    MemoryTransportConfig,
    MouseMode,
    OutputCapabilities,
    PixelSize,
    ReadResult,
    ReadStatus,
    SizeCapabilities,
    TerminalInfo,
    TerminalControl,
    TrailingSpacePolicy,
    UnicodeCapabilities,
    make_memory_transport,
)
from avui.core import Point, Rect, Size
from avui.render import (
    Attr,
    Cell,
    Color,
    Cursor,
    CursorShape,
    FramePipeline,
    Hyperlink,
    Paintable,
    Painter,
    Style,
)
from avui.runtime import AppState, Application, RuntimeSession, VirtualClock


STARTUP = b"\x1b[?1049h\x1b[?7l\x1b[?25l\x1b[0m"
CURSOR_SHOW = b"\x1b[?25h"


def profile(
    size: Size = Size(20, 5),
    *,
    color: ColorLevel = ColorLevel.TRUECOLOR,
    mouse: MouseMode = MouseMode.SGR_1006,
    paste: bool = True,
    focus: bool = True,
    keyboard: KeyboardProtocol = KeyboardProtocol.KITTY,
    cursor: bool = True,
    cursor_shape: bool = True,
    title: bool = True,
    links: bool = True,
    synchronized: bool = True,
    size_caps: SizeCapabilities | None = None,
) -> CapabilityProfile:
    return CapabilityProfile(
        backend=BackendInfo("ansi-vt", "test"),
        terminal=TerminalInfo(
            term="xterm-256color",
            program="fixture",
            profile="fixture-profile",
            cache_key="fixture",
        ),
        size=size,
        color=ColorCapabilities(color, False, True),
        attributes=AttributeCapabilities(
            bold=True,
            dim=True,
            italic=True,
            underline=True,
            reverse=True,
            blink=True,
            strike=True,
        ),
        unicode=UnicodeCapabilities(utf8=True, emoji_wide=True),
        input=InputCapabilities(mouse, focus, paste, keyboard),
        output=OutputCapabilities(
            cursor_control=cursor,
            cursor_shape=cursor_shape,
            title=title,
            hyperlinks=links,
            clipboard=ClipboardMode.NONE,
            synchronized_output=synchronized,
        ),
        size_capabilities=(
            size_caps if size_caps is not None else SizeCapabilities()
        ),
        discovery=DiscoveryInfo(("fixture",), (), 100),
    )


@dataclass(slots=True)
class FakeTransport:
    selected_profile: CapabilityProfile = field(default_factory=profile)
    current_size: Size = Size(20, 5)
    reads: deque[ReadResult] = field(default_factory=deque)
    write_results: deque[bool | BaseException] = field(default_factory=deque)
    activity: bool = False
    resize_pending: bool = False
    control_notifications: deque[TerminalControl] = field(default_factory=deque)
    fail_discovery: BaseException | None = None
    _acquired: bool = False
    actions: list[tuple[Any, ...]] = field(default_factory=list)
    writes: list[bytes] = field(default_factory=list)
    modes: list[tuple[bool, MouseMode]] = field(default_factory=list)
    waits: list[int] = field(default_factory=list)

    @property
    def acquired(self) -> bool:
        return self._acquired

    @property
    def backend_name(self) -> str:
        return "ansi-vt-test"

    def acquire(self) -> None:
        self.actions.append(("acquire",))
        self._acquired = True

    def restore_input(self) -> None:
        self.actions.append(("restore_input",))

    def release(self) -> None:
        self.actions.append(("release",))
        self._acquired = False

    def query_size(self) -> Size:
        self.actions.append(("query_size", self.current_size))
        return self.current_size

    def discover_profile(
        self,
        environment: Mapping[str, str],
        size: Size,
        backend_version: str,
        options: DiscoveryOptions,
    ) -> CapabilityProfile:
        self.actions.append(
            (
                "discover_profile",
                dict(environment),
                size,
                backend_version,
                options,
            )
        )
        if self.fail_discovery is not None:
            raise self.fail_discovery
        return replace(self.selected_profile, size=size)

    def read(self, max_bytes: int) -> ReadResult:
        self.actions.append(("read", max_bytes))
        return self.reads.popleft() if self.reads else ReadResult()

    def wait_for_activity(self, timeout_ms: int) -> bool:
        self.waits.append(timeout_ms)
        return self.activity

    def wait_readable(self, timeout_ms: int) -> bool:
        self.waits.append(timeout_ms)
        return self.activity

    async def wait_for_activity_async(self, timeout_ms: int) -> bool:
        self.waits.append(timeout_ms)
        return self.activity

    def write_all(self, data: bytes) -> bool:
        self.actions.append(("write_all", data))
        self.writes.append(data)
        if self.write_results:
            result = self.write_results.popleft()
            if isinstance(result, BaseException):
                raise result
            return result
        return True

    def consume_resize_notification(self) -> bool:
        pending = self.resize_pending
        self.resize_pending = False
        return pending

    def consume_control_notification(self) -> TerminalControl:
        return (
            self.control_notifications.popleft()
            if self.control_notifications
            else TerminalControl.NONE
        )

    def input_modes_changed(self, focus_events: bool, mouse: MouseMode) -> None:
        self.modes.append((focus_events, mouse))


class TextRoot(Paintable):
    def __init__(self) -> None:
        self.rect = Rect()

    def measure(self, available: Size) -> Size:
        return available

    def arrange(self, final_rect: Rect) -> None:
        self.rect = final_rect

    def paint(self, painter: Painter) -> None:
        painter.write_text(self.rect.origin, "ready")


def application_state(application: Application) -> AppState:
    return application.state


def initialized(
    transport: FakeTransport | None = None,
    config: AnsiVtConfig | None = None,
    *,
    clock: VirtualClock | None = None,
) -> tuple[AnsiVtBackend, FakeTransport]:
    selected = transport or FakeTransport()
    selected_config = config or AnsiVtConfig()
    if selected_config.environment is None:
        selected_config = replace(
            selected_config,
            environment={"TERM": "xterm-256color", "LANG": "C.UTF-8"},
        )
    backend = AnsiVtBackend(selected, selected_config, clock=clock)
    backend.initialize()
    return backend, selected


def test_read_result_and_config_validate_closed_bounds() -> None:
    with pytest.raises(ValueError):
        ReadResult(ReadStatus.DATA)
    with pytest.raises(ValueError):
        ReadResult(ReadStatus.WOULD_BLOCK, b"x")
    with pytest.raises(TypeError):
        ReadResult(ReadStatus.DATA, "x")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        AnsiVtConfig(max_pending_events=0)
    with pytest.raises(TypeError):
        AnsiVtConfig(environment={"TERM": 1})  # type: ignore[dict-item]


def test_initialize_discovers_once_and_shutdown_restores_fixed_order() -> None:
    backend, transport = initialized(
        config=AnsiVtConfig(
            environment={"TERM": "xterm-256color", "LANG": "en_US.UTF-8"}
        )
    )
    assert backend.initialized
    assert backend.size == Size(20, 5)
    assert backend.capabilities.backend.name == "ansi-vt"
    assert transport.writes == [STARTUP]
    assert backend.initialize() is backend.capabilities
    backend.shutdown()
    assert not backend.initialized
    assert backend.shutdown_called
    assert transport.actions[-3:] == [
        ("restore_input",),
        ("write_all", CURSOR_SHOW),
        ("release",),
    ]
    write_count = len(transport.writes)
    backend.shutdown()
    assert len(transport.writes) == write_count


def test_dumb_or_cursorless_terminal_refuses_and_rolls_back() -> None:
    for environment, selected_profile in (
        ({"TERM": "dumb"}, profile()),
        ({"TERM": "unknown"}, profile(cursor=False)),
    ):
        transport = FakeTransport(selected_profile=selected_profile)
        backend = AnsiVtBackend(
            transport,
            AnsiVtConfig(environment=environment),
        )
        with pytest.raises(BackendError) as caught:
            backend.initialize()
        assert caught.value.kind is BackendErrorKind.FATAL
        assert not transport.acquired
        assert ("restore_input",) in transport.actions
        assert transport.writes[-1] == CURSOR_SHOW


def test_initialization_contains_transport_details_and_rolls_back() -> None:
    transport = FakeTransport(fail_discovery=RuntimeError("secret raw detail"))
    backend = AnsiVtBackend(transport)
    with pytest.raises(BackendError) as caught:
        backend.initialize()
    assert "RuntimeError" in str(caught.value)
    assert "secret raw detail" not in str(caught.value)
    assert not transport.acquired


# Covers AVUI-BCK-012 and AVUI-REN-015: the synchronized
# transaction emits the exact catalog bytes (truecolor SGR, ?2026
# brackets, OSC 8 link, title, cursor) only under affirmed caps;
# the tests just below degrade when the profile withholds them.
def test_exact_truecolor_synchronized_transaction_title_link_and_cursor() -> None:
    backend, transport = initialized()
    backend.set_title("hello\nworld")
    backend.begin_transaction()
    backend.write_run(
        Point(2, 1),
        Style(
            Color.rgb(1, 2, 3),
            Color.named(4),
            Attr.BOLD | Attr.ITALIC,
        ),
        (
            Cell("A", link="https://example"),
            Cell.wide_lead("界"),
            Cell.wide_continuation(),
        ),
    )
    backend.set_cursor(Cursor(Point(4, 2), CursorShape.BAR))
    assert backend.commit()
    assert transport.writes[-1] == (
        b"\x1b[?2026h"
        b"\x1b[2;3H\x1b[0;1;3;38;2;1;2;3;44m"
        b"\x1b]8;;https://example\x1b\\A\x1b]8;;\x1b\\"
        + "界".encode()
        + b"\x1b]2;hello world\x1b\\"
        b"\x1b[3;5H\x1b[6 q\x1b[?25h"
        b"\x1b[?2026l"
    )
    assert backend.commits_attempted == 1
    assert backend.commits_succeeded == 1


def test_clear_clips_uses_absolute_moves_and_degrades_color() -> None:
    transport = FakeTransport(
        selected_profile=profile(color=ColorLevel.COLORS_8, synchronized=False)
    )
    backend, transport = initialized(transport)
    backend.begin_transaction()
    backend.clear_region(
        Rect.from_xywh(-2, 3, 5, 4),
        Style(fg=Color.rgb(255, 0, 0)),
    )
    backend.hide_cursor()
    assert backend.commit()
    output = transport.writes[-1]
    assert output.count(b"\x1b[4;1H") == 1
    assert output.count(b"\x1b[5;1H") == 1
    assert output.count(b"   ") == 2
    assert b"38;2;255;0;0" not in output
    assert output.endswith(b"\x1b[?25l")


def test_unsafe_or_unsupported_osc_payloads_never_reach_transport() -> None:
    transport = FakeTransport(
        selected_profile=profile(title=False, links=True, synchronized=False)
    )
    backend, transport = initialized(
        transport,
        AnsiVtConfig(max_hyperlink_bytes=5),
    )
    backend.set_title("never-emitted")
    backend.begin_transaction()
    backend.write_run(
        Point(),
        Style(),
        (
            Cell("A", link="bad\nlink"),
            Cell("B", link="https://too-long"),
            Cell("C", link="ok"),
        ),
    )
    assert backend.commit()
    output = transport.writes[-1]
    assert b"bad" not in output
    assert b"too-long" not in output
    assert b"\x1b]8;;ok\x1b\\C\x1b]8;;\x1b\\" in output
    assert backend.titles_dropped == 1
    assert backend.hyperlinks_dropped == 2


def test_input_modes_are_capability_negotiated_reversible_and_atomic() -> None:
    backend, transport = initialized()
    effective = backend.set_input_modes(InputModes(True, True, MouseMode.X10, True))
    assert effective == InputModes(True, True, MouseMode.SGR_1006, True)
    assert transport.writes[-1] == (
        b"\x1b[?2004h\x1b[?1004h"
        b"\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l\x1b[?1016l"
        b"\x1b[?1000h\x1b[?1006h\x1b[>25u"
    )
    assert transport.modes[-1] == (True, MouseMode.SGR_1006)
    transport.write_results.append(False)
    assert backend.set_input_modes(InputModes()) == effective
    assert backend.input_modes == effective
    assert transport.modes == [(True, MouseMode.SGR_1006)]


def test_raw_input_normalizes_and_eof_requests_lifecycle_shutdown() -> None:
    transport = FakeTransport()
    transport.reads.extend(
        (
            ReadResult(ReadStatus.DATA, b"x\x1b[A"),
            ReadResult(ReadStatus.END_OF_INPUT),
        )
    )
    backend, _transport = initialized(transport)
    first = backend.poll_event()
    second = backend.poll_event()
    assert first is not None and first.payload["text"] == "x"
    assert second is not None and second.payload["key"] == "Up"
    assert backend.poll_event() is None
    assert backend.take_shutdown_request()
    assert not backend.take_shutdown_request()


def test_native_controls_enter_normalized_queue_and_cannot_tear_paint() -> None:
    transport = FakeTransport()
    transport.reads.append(ReadResult(ReadStatus.DATA, b"x"))
    transport.control_notifications.append(TerminalControl.INTERRUPT)
    backend, _transport = initialized(transport)

    backend.begin_transaction()
    backend.write_run(Point(), Style(), (Cell("A"),))
    interrupted = backend.poll_event()
    assert interrupted is not None
    assert interrupted.type == "input.key.pressed"
    assert interrupted.payload["key"] == "Ctrl+C"
    backend.hide_cursor()
    assert backend.commit()

    text = backend.poll_event()
    assert text is not None and text.payload["text"] == "x"
    transport.control_notifications.append(TerminalControl.QUIT)
    quit_event = backend.poll_event()
    assert quit_event is not None
    assert quit_event.type == "input.key.pressed"
    assert quit_event.payload["key"] == "Ctrl+\\"
    assert backend.commits_attempted == 1
    assert backend.commits_succeeded == 1


def test_reacquisition_drops_stale_decoder_and_lifecycle_state() -> None:
    transport = FakeTransport()
    backend, _transport = initialized(transport)
    transport.reads.append(ReadResult(ReadStatus.DATA, b"\x1b"))
    assert backend.poll_event() is None

    backend.shutdown()
    transport.current_size = Size(30, 8)
    assert backend.initialize().size == Size(30, 8)
    assert not backend.take_shutdown_request()
    transport.reads.append(ReadResult(ReadStatus.DATA, b"x"))
    event = backend.poll_event()
    assert event is not None
    assert event.type == "input.text" and event.payload["text"] == "x"
    transport.reads.append(ReadResult(ReadStatus.END_OF_INPUT))
    assert backend.poll_event() is None
    assert backend.wait_for_event(0)
    backend.shutdown()
    backend.initialize()
    assert not backend.take_shutdown_request()
    assert transport.actions.count(("acquire",)) == 3


def test_resize_is_coalesced_settled_prioritized_and_requests_full_damage() -> None:
    clock = VirtualClock()
    backend, transport = initialized(clock=clock)
    transport.resize_pending = True
    transport.current_size = Size(30, 8)
    assert backend.poll_event() is None
    clock.advance_ms(119)
    assert backend.poll_event() is None
    assert backend.size == Size(20, 5)
    clock.advance_ms(1)
    event = backend.poll_event()
    assert event is not None and event.type == "view.resized"
    assert event.phase is not None and event.payload["new"] == {
        "width": 30,
        "height": 8,
    }
    assert backend.size == Size(30, 8)
    assert backend.take_full_damage_request()
    assert not backend.take_full_damage_request()


def test_wait_is_bounded_by_escape_and_resize_deadlines() -> None:
    clock = VirtualClock()
    backend, transport = initialized(clock=clock)
    transport.reads.append(ReadResult(ReadStatus.DATA, b"\x1b"))
    assert backend.poll_event() is None
    assert not backend.wait_for_event(1000)
    assert transport.waits[-1] == 25
    clock.advance_ms(25)
    event = backend.poll_event()
    assert event is not None and event.payload["key"] == "Esc"


def test_input_queue_bound_is_enforced_and_counted() -> None:
    transport = FakeTransport()
    transport.reads.append(ReadResult(ReadStatus.DATA, b"abc"))
    backend, _transport = initialized(
        transport,
        AnsiVtConfig(max_pending_events=2),
    )
    assert backend.poll_event().payload["text"] == "a"  # type: ignore[union-attr]
    assert backend.poll_event().payload["text"] == "b"  # type: ignore[union-attr]
    assert backend.poll_event() is None
    assert backend.input_events_dropped == 1


def test_transport_cannot_exceed_the_raw_input_chunk_bound() -> None:
    transport = FakeTransport()
    transport.reads.append(ReadResult(ReadStatus.DATA, b"ab"))
    backend, _transport = initialized(
        transport,
        AnsiVtConfig(input_chunk_bytes=1),
    )
    with pytest.raises(BackendError) as caught:
        backend.poll_event()
    assert caught.value.kind is BackendErrorKind.FATAL
    assert caught.value.operation == "read"


def test_malformed_wide_or_scalar_run_fails_before_commit_write() -> None:
    backend, transport = initialized()
    backend.begin_transaction()
    with pytest.raises(BackendError):
        backend.write_run(Point(), Style(), (Cell.wide_lead("界"),))
    assert transport.writes == [STARTUP]
    with pytest.raises(BackendError):
        backend.write_run(Point(), Style(), (Cell("\ud800"),))


def test_recoverable_output_requests_damage_and_repeated_failure_is_fatal() -> None:
    transport = FakeTransport()
    backend, transport = initialized(
        transport,
        AnsiVtConfig(
            max_transaction_bytes=12,
            max_recoverable_commits=2,
        ),
    )
    backend.begin_transaction()
    backend.write_run(Point(), Style(), (Cell("overflow"),))
    assert not backend.commit()
    assert backend.take_full_damage_request()
    backend.begin_transaction()
    backend.write_run(Point(), Style(), (Cell("overflow"),))
    with pytest.raises(BackendError) as caught:
        backend.commit()
    assert caught.value.kind is BackendErrorKind.FATAL
    assert caught.value.operation == "commit"


def test_transport_would_block_does_not_advance_success_accounting() -> None:
    backend, transport = initialized()
    transport.write_results.append(False)
    backend.begin_transaction()
    backend.hide_cursor()
    assert not backend.commit()
    assert backend.commits_attempted == 1
    assert backend.commits_succeeded == 0
    assert backend.full_damage_requested


def test_runtime_session_owns_frame_input_and_ordered_restoration() -> None:
    clock = VirtualClock()
    transport = FakeTransport()
    transport.reads.append(ReadResult(ReadStatus.DATA, b"q"))
    backend = AnsiVtBackend(
        transport,
        AnsiVtConfig(environment={"TERM": "xterm-256color", "LANG": "C.UTF-8"}),
        clock=clock,
    )
    application = Application("ansi-runtime", clock)
    pipeline = FramePipeline(backend, clock)
    pipeline.mount("root", TextRoot())
    session = RuntimeSession(application, backend, pipeline)
    delivered: list[object] = []

    def handle(event: object) -> None:
        delivered.append(event)
        session.request_shutdown("input complete")

    session.set_event_handler(handle)
    session.start()
    assert application_state(application) is AppState.RUNNING
    assert backend.commits_succeeded == 1
    assert any(b"ready" in output for output in transport.writes)
    session.run_cycle()
    session.run_cycle()
    assert len(delivered) == 1
    assert application_state(application) is AppState.TERMINATED
    assert transport.actions[-1] == ("release",)
    session.close()


MOUSE_DISABLE_ALL = (
    b"\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l\x1b[?1016l"
)


_MOUSE_RANK = {
    MouseMode.NONE: 0,
    MouseMode.X10: 1,
    MouseMode.SGR_1006: 2,
    MouseMode.BUTTON_EVENT_1002: 3,
    MouseMode.ANY_MOTION_1003: 4,
    MouseMode.PIXEL_1016: 5,
}


def test_mouse_ladder_negotiation_clamps_to_affirmed_support() -> None:
    # AVUI-BCK-015/AVUI-BCK-019 negotiation table: exact affirmations
    # hold; requests above the affirmed rank clamp to SGR_1006 (or the
    # weaker affirmed mode); requests below it are affirmed by implication;
    # pixel needs BCK-018's affirmed geometry whatever the mouse mode.
    pixel_caps = SizeCapabilities(True, PixelSize(800, 600))
    cases = (
        # requested, affirmed, size_caps, expected
        (MouseMode.NONE, MouseMode.SGR_1006, None, MouseMode.NONE),
        (MouseMode.SGR_1006, MouseMode.NONE, None, MouseMode.NONE),
        (MouseMode.BUTTON_EVENT_1002, MouseMode.BUTTON_EVENT_1002, None,
         MouseMode.BUTTON_EVENT_1002),
        (MouseMode.ANY_MOTION_1003, MouseMode.ANY_MOTION_1003, None,
         MouseMode.ANY_MOTION_1003),
        (MouseMode.PIXEL_1016, MouseMode.PIXEL_1016, pixel_caps,
         MouseMode.PIXEL_1016),
        (MouseMode.BUTTON_EVENT_1002, MouseMode.SGR_1006, None,
         MouseMode.SGR_1006),
        (MouseMode.ANY_MOTION_1003, MouseMode.SGR_1006, None,
         MouseMode.SGR_1006),
        (MouseMode.ANY_MOTION_1003, MouseMode.BUTTON_EVENT_1002, None,
         MouseMode.SGR_1006),
        (MouseMode.ANY_MOTION_1003, MouseMode.X10, None, MouseMode.X10),
        (MouseMode.BUTTON_EVENT_1002, MouseMode.ANY_MOTION_1003, None,
         MouseMode.BUTTON_EVENT_1002),
        (MouseMode.PIXEL_1016, MouseMode.SGR_1006, None,
         MouseMode.SGR_1006),
        (MouseMode.PIXEL_1016, MouseMode.ANY_MOTION_1003, None,
         MouseMode.ANY_MOTION_1003),
        (MouseMode.PIXEL_1016, MouseMode.PIXEL_1016, None,
         MouseMode.SGR_1006),
        (MouseMode.PIXEL_1016, MouseMode.PIXEL_1016,
         SizeCapabilities(in_band_resize=True), MouseMode.SGR_1006),
        (MouseMode.X10, MouseMode.SGR_1006, None, MouseMode.SGR_1006),
        (MouseMode.SGR_1006, MouseMode.X10, None, MouseMode.X10),
    )
    for requested, affirmed, size_caps, expected in cases:
        backend, _transport = initialized(
            FakeTransport(
                selected_profile=profile(mouse=affirmed, size_caps=size_caps)
            )
        )
        effective = backend.set_input_modes(
            replace(backend.input_modes, mouse=requested)
        )
        assert effective.mouse is expected, (requested, affirmed, size_caps)


def test_new_mouse_mode_enable_chains_are_exact_and_ordered() -> None:
    # AVUI-BCK-015: each new mode writes its exact enable chain after the
    # ordered full-disable prefix, and the disable chain carries ?1016l.
    for mode, chain in (
        (
            MouseMode.BUTTON_EVENT_1002,
            b"\x1b[?1000h\x1b[?1002h\x1b[?1006h",
        ),
        (
            MouseMode.ANY_MOTION_1003,
            b"\x1b[?1000h\x1b[?1002h\x1b[?1003h\x1b[?1006h",
        ),
        (
            MouseMode.PIXEL_1016,
            b"\x1b[?1000h\x1b[?1002h\x1b[?1003h\x1b[?1006h\x1b[?1016h",
        ),
    ):
        backend, transport = initialized(
            FakeTransport(
                selected_profile=profile(
                    mouse=mode,
                    size_caps=SizeCapabilities(True, PixelSize(800, 600)),
                )
            )
        )
        assert backend.set_input_modes(
            replace(backend.input_modes, mouse=mode)
        ).mouse is mode
        assert transport.writes[-1] == MOUSE_DISABLE_ALL + chain
        assert transport.modes[-1] == (False, mode)


def test_teardown_disables_1016_and_mode_reports_idempotently() -> None:
    # AVUI-BCK-018/AVUI-BCK-019: ?1016l and ?2048l ride the ordered
    # teardown; a second shutdown writes nothing new (idempotent).
    backend, transport = initialized()
    backend.shutdown()
    leave = b"".join(transport.writes[1:])
    assert b"\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l\x1b[?1016l" in leave
    assert b"\x1b[?2026l\x1b[?2048l" in leave
    assert leave.index(b"\x1b[?1016l") < leave.index(b"\x1b[?2026l")
    writes = len(transport.writes)
    backend.shutdown()
    assert len(transport.writes) == writes


def test_pixel_mouse_decodes_clamped_coordinates_over_poll() -> None:
    # AVUI-BCK-019 acceptance: pixel coordinates decode on poll with the
    # payload carrying sub-cell geometry clamped to the reported size.
    backend, transport = initialized(
        FakeTransport(
            current_size=Size(80, 24),
            selected_profile=profile(
                size=Size(80, 24),
                mouse=MouseMode.PIXEL_1016,
                size_caps=SizeCapabilities(True, PixelSize(800, 600)),
            ),
        )
    )
    assert backend.set_input_modes(
        replace(backend.input_modes, mouse=MouseMode.PIXEL_1016)
    ).mouse is MouseMode.PIXEL_1016
    transport.reads.append(
        ReadResult(
            ReadStatus.DATA,
            b"\x1b[<0;400;300M\x1b[<0;801;601M\x1b[<35;1;1M",
        )
    )
    pressed = backend.poll_event()
    assert pressed is not None and pressed.type == "input.mouse.pressed"
    assert pressed.payload["x"] == 39
    assert pressed.payload["y"] == 11
    assert pressed.payload["pixel"] == {"x": 399, "y": 299}
    clamped = backend.poll_event()
    assert clamped is not None and clamped.type == "input.mouse.pressed"
    assert clamped.payload["x"] == 79
    assert clamped.payload["y"] == 23
    assert clamped.payload["pixel"] == {"x": 799, "y": 599}
    moved = backend.poll_event()
    assert moved is not None and moved.type == "input.mouse.moved"
    assert moved.payload["pixel"] == {"x": 0, "y": 0}
    # A pixel-ignoring downgrade: on a terminal that never affirmed pixel
    # geometry the same bytes decode as plain cell coordinates and the
    # payload carries no pixel key (AVUI-BCK-019 degradation, no error).
    sgr_backend, sgr_transport = initialized(
        FakeTransport(
            current_size=Size(80, 24),
            selected_profile=profile(size=Size(80, 24), mouse=MouseMode.SGR_1006),
        )
    )
    assert sgr_backend.set_input_modes(
        replace(sgr_backend.input_modes, mouse=MouseMode.SGR_1006)
    ).mouse is MouseMode.SGR_1006
    sgr_transport.reads.append(
        ReadResult(ReadStatus.DATA, b"\x1b[<0;400;300M")
    )
    cell_only = sgr_backend.poll_event()
    assert cell_only is not None and cell_only.type == "input.mouse.pressed"
    assert cell_only.payload["x"] == 399
    assert cell_only.payload["y"] == 299
    assert "pixel" not in cell_only.payload


def test_motion_flood_coalesces_under_input_event_capacity() -> None:
    # AVUI-BCK-015 acceptance: a motion flood coalesces to one moved event
    # per contiguous run and never exceeds INPUT_EVENT_CAPACITY.
    backend, transport = initialized()
    assert backend.set_input_modes(
        replace(backend.input_modes, mouse=MouseMode.ANY_MOTION_1003)
    ).mouse is MouseMode.SGR_1006  # unaffirmed: clamped (AVUI-BCK-015)
    flood = b"".join(
        b"\x1b[<35;%d;%dM" % (index % 80 + 1, index % 24 + 1)
        for index in range(200)
    )
    assert len(flood) <= INPUT_CHUNK_BYTES
    transport.reads.append(ReadResult(ReadStatus.DATA, flood))
    first = backend.poll_event()
    assert first is not None and first.type == "input.mouse.moved"
    assert backend.poll_event() is None
    assert backend.pending_events == 0

    # Alternating press/release events do not coalesce; the bounded
    # queue drops past the configured capacity instead of growing.
    bounded, bounded_transport = initialized(
        FakeTransport(), AnsiVtConfig(max_pending_events=8)
    )
    bounded.set_input_modes(
        replace(bounded.input_modes, mouse=MouseMode.ANY_MOTION_1003)
    )
    pairs = b"".join(
        b"\x1b[<0;%d;%dM\x1b[<0;%d;%dm" % (n, n, n, n) for n in range(1, 41)
    )
    bounded_transport.reads.append(ReadResult(ReadStatus.DATA, pairs))
    bounded.poll_event()
    assert bounded.pending_events == 7
    assert bounded.input_events_dropped == 72


def test_keyboard_policy_validates_flags_and_derives_the_text_gate() -> None:
    # AVUI-BCK-016: flags are a bounded kitty bitmask; the config-scoped
    # policy and the normalizer's own flag both feed the derived
    # associated-text gate.
    assert KeyboardEnhancementPolicy().flags == 25
    assert KeyboardEnhancementPolicy().push_flags == 25
    assert KeyboardEnhancementPolicy(flags=1).push_flags == 1
    assert KeyboardEnhancementPolicy(allow_associated_text=False).push_flags == 9
    assert KeyboardEnhancementPolicy(flags=0).enabled is False
    with pytest.raises(ValueError):
        KeyboardEnhancementPolicy(flags=32)
    with pytest.raises(ValueError):
        KeyboardEnhancementPolicy(flags=-1)
    with pytest.raises(ValueError):
        KeyboardEnhancementPolicy(flags=True)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        KeyboardEnhancementPolicy(allow_associated_text=1)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        AnsiVtConfig(keyboard_enhancement_policy=object())  # type: ignore[arg-type]

    # The backend derives the effective gate: policy text disallowed or
    # flag 16 absent both drop the CSI u text parameter.
    for policy in (
        KeyboardEnhancementPolicy(allow_associated_text=False),
        KeyboardEnhancementPolicy(flags=9),
        KeyboardEnhancementPolicy(flags=1),
    ):
        transport = FakeTransport()
        backend, _transport = initialized(
            transport,
            AnsiVtConfig(keyboard_enhancement_policy=policy),
        )
        transport.reads.append(ReadResult(ReadStatus.DATA, b"\x1b[97;5;97u"))
        event = backend.poll_event()
        assert event is not None
        assert event.type == "input.key.pressed"
        assert event.payload["key"] == "Ctrl+A", policy

    transport = FakeTransport()
    backend, _transport = initialized(transport)
    transport.reads.append(ReadResult(ReadStatus.DATA, b"\x1b[97;5;97u"))
    event = backend.poll_event()
    assert event is not None
    assert event.type == "input.text" and event.payload["text"] == "a"


def test_kitty_push_bytes_follow_policy_and_probe_gate() -> None:
    # AVUI-BCK-016 acceptance: the push is probe-gated and carries the
    # policy flags; a LEGACY downgrade never pushes and a non-kitty
    # profile receives no kitty writes at all.
    for policy, pushed in (
        (KeyboardEnhancementPolicy(), b"\x1b[>25u"),
        (KeyboardEnhancementPolicy(flags=1), b"\x1b[>1u"),
        (KeyboardEnhancementPolicy(allow_associated_text=False), b"\x1b[>9u"),
    ):
        backend, transport = initialized(
            config=AnsiVtConfig(keyboard_enhancement_policy=policy)
        )
        effective = backend.set_input_modes(
            InputModes(True, True, MouseMode.NONE, True)
        )
        assert effective.keyboard_enhancement
        assert transport.writes[-1].endswith(pushed)

        # Reversible: dropping the request pops with the protocol's pop.
        assert backend.set_input_modes(InputModes()).keyboard_enhancement is False
        assert transport.writes[-1].endswith(b"\x1b[<u")

    # flags=0 selects LEGACY: enhancement never negotiates on, so the
    # request degrades to no push and no kitty bytes are written.
    backend, transport = initialized(
        config=AnsiVtConfig(
            keyboard_enhancement_policy=KeyboardEnhancementPolicy(flags=0)
        )
    )
    writes = len(transport.writes)
    effective = backend.set_input_modes(
        InputModes(True, True, MouseMode.NONE, True)
    )
    assert effective.keyboard_enhancement is False
    assert effective == InputModes(True, True, MouseMode.NONE, False)
    assert len(transport.writes) == writes + 1
    assert b"\x1b[>" not in transport.writes[-1]
    assert b"\x1b[<u" not in transport.writes[-1]

    # Non-kitty profile: zero kitty writes even with the default policy.
    backend, transport = initialized(
        FakeTransport(selected_profile=profile(keyboard=KeyboardProtocol.LEGACY))
    )
    writes = len(transport.writes)
    effective = backend.set_input_modes(
        InputModes(True, True, MouseMode.NONE, True)
    )
    assert effective.keyboard_enhancement is False
    assert len(transport.writes) == writes + 1
    assert not any(b"\x1b[>" in write or b"\x1b[<u" in write
                   for write in transport.writes)


# Covers AVUI-BCK-004: AnsiVtBackend.plain_text mirrors the last
# successfully flushed frame with HeadlessBackend.plain_text semantics.
def test_plain_text_mirrors_last_flushed_frame() -> None:
    backend, transport = initialized()
    assert backend.plain_text() == "\n" * 4  # five blank rows trim to empty

    backend.begin_transaction()
    backend.write_run(Point(1, 0), Style(), (Cell("a"), Cell("b"), Cell("c")))
    backend.write_run(
        Point(0, 1),
        Style(),
        (Cell.wide_lead("漢"), Cell.wide_continuation(), Cell("x")),
    )
    assert backend.commit()
    rows = backend.plain_text().split("\n")
    assert rows[0] == " abc"  # leading spaces stay, trailing spaces trim
    assert rows[1] == "漢x"  # the continuation cell vanishes
    preserved = backend.plain_text(TrailingSpacePolicy.PRESERVE).split("\n")
    assert preserved[0] == " abc" + " " * 16
    assert preserved[1] == "漢x" + " " * 17
    assert preserved[2] == " " * 20  # untouched rows keep their blanks

    # A refused flush leaves the mirror on the last good frame.
    transport.write_results.append(False)
    backend.begin_transaction()
    backend.write_run(Point(0, 2), Style(), (Cell("z"), Cell("z")))
    assert backend.commit() is False
    assert backend.plain_text().split("\n")[2] == ""
    backend.begin_transaction()
    backend.write_run(Point(0, 2), Style(), (Cell("z"), Cell("z")))
    assert backend.commit()
    assert backend.plain_text().split("\n")[2] == "zz"

    # A resize settle blanks the mirror until the next full frame.
    clock = VirtualClock()
    backend, transport = initialized(clock=clock)
    backend.begin_transaction()
    backend.write_run(Point(0, 0), Style(), (Cell("k"),))
    assert backend.commit()
    transport.resize_pending = True
    transport.current_size = Size(30, 8)
    assert backend.poll_event() is None
    clock.advance_ms(120)
    event = backend.poll_event()
    assert event is not None and event.type == "view.resized"
    assert backend.plain_text() == "\n" * 7


def test_plain_text_starts_empty_before_initialize() -> None:
    backend = AnsiVtBackend(
        FakeTransport(),
        AnsiVtConfig(environment={"TERM": "xterm-256color"}),
    )
    assert backend.plain_text() == ""


# Covers AVUI-REN-002: the OSC 8 id rides the run style; an unusable id
# drops alone and the URI stays live.
def test_hyperlink_id_rides_style_span_and_invalid_ids_drop_alone() -> None:
    backend, transport = initialized(
        FakeTransport(selected_profile=profile(synchronized=False))
    )
    backend.begin_transaction()
    linked = Style(link=Hyperlink("https://example/target", "id-42"))
    backend.write_run(
        Point(0, 0), linked, (Cell("X", link="https://example/target"),)
    )
    assert backend.commit()
    assert transport.writes[-1] == (
        b"\x1b[1;1H\x1b[0m"
        b"\x1b]8;id=id-42;https://example/target\x1b\\X\x1b]8;;\x1b\\"
        b"\x1b[?25l"
    )
    assert backend.hyperlinks_dropped == 0

    backend.begin_transaction()
    backend.write_run(
        Point(0, 1),
        Style(link=Hyperlink("https://example/bad", "bad\x7f id")),
        (Cell("W", link="https://example/bad"),),
    )
    assert backend.commit()
    assert transport.writes[-1] == (
        b"\x1b[2;1H\x1b[0m"
        b"\x1b]8;;https://example/bad\x1b\\W\x1b]8;;\x1b\\"
        b"\x1b[?25l"
    )
    assert backend.hyperlinks_dropped == 1

    # A style-span link without a per-cell URI never opens OSC 8.
    backend.begin_transaction()
    backend.write_run(
        Point(0, 2), Style(link=Hyperlink("https://example/nope")), (Cell("N"),)
    )
    assert backend.commit()
    assert b"\x1b]8;" not in transport.writes[-1]


# Covers AVUI-BCK-004: the public in-memory transport captures bytes,
# enforces its bound all-or-nothing, and drives the backend end to end.
def test_memory_transport_captures_bounds_and_drives_the_backend() -> None:
    transport = make_memory_transport(
        MemoryTransportConfig(
            size=Size(10, 2),
            capacity_bytes=8,
            backend_name="memory-test",
        )
    )
    assert transport.query_size() == Size(10, 2)
    assert transport.backend_name == "memory-test"
    assert transport.read(16).status is ReadStatus.END_OF_INPUT
    assert transport.write_all(b"12345") is True
    assert transport.write_all(b"678") is True  # exactly at the bound
    assert transport.write_all(b"9") is False  # refused whole
    assert transport.captured == b"12345678"
    assert transport.writes_refused == 1
    assert transport.take() == b"12345678"
    assert transport.captured == b""

    with pytest.raises(ValueError):
        MemoryTransportConfig(capacity_bytes=0)
    with pytest.raises(TypeError):
        MemoryTransport("not a config")

    memory = make_memory_transport()
    backend = AnsiVtBackend(
        memory,
        AnsiVtConfig(
            initial_size=Size(80, 24),
            environment={"TERM": "xterm-256color", "COLORTERM": "truecolor"},
        ),
    )
    discovered = backend.initialize()
    assert discovered.output.cursor_control
    assert discovered.output.hyperlinks
    backend.begin_transaction()
    backend.write_run(Point(0, 0), Style(), (Cell("h"), Cell("i")))
    assert backend.commit()
    assert b"hi" in memory.take()
    backend.shutdown()
    assert memory.take() != b""
