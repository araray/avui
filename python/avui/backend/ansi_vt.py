"""Transport-independent direct ANSI/VT Backend (AVUI-BCK-004/014)."""

from __future__ import annotations

import base64
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import Enum
import os
from typing import Literal, Protocol, TypeAlias

from avui.core import Point, Rect, Size
from avui.input import InputNormalizer, NormalizerConfig
from avui.render import (
    Attr,
    Cell,
    Color,
    ColorKind,
    Cursor,
    CursorShape,
    Style,
    degrade_style,
)
from avui.runtime.clock import Clock, SystemClock
from avui.runtime.event import Event, EventEmitter, EventPhase
from avui.text import sanitize

from .base import Backend, BackendError, BackendErrorKind, InputModes
from .capabilities import (
    CapabilityProfile,
    ClipboardMode,
    KeyboardProtocol,
    MouseMode,
)
from .discovery import DiscoveryOptions
from .headless import TrailingSpacePolicy


RESIZE_SETTLE_MS = 120
INPUT_CHUNK_BYTES = 4096
INPUT_EVENT_CAPACITY = 4096
TRANSACTION_CAPACITY_BYTES = 8 * 1024 * 1024
MAX_HYPERLINK_BYTES = 2048
MAX_TITLE_BYTES = 1024
MAX_CLIPBOARD_BYTES = 131_072
MAX_RECOVERABLE_COMMITS = 3

_CSI = b"\x1b["
_OSC = b"\x1b]"
_ST = b"\x1b\\"
_STARTUP = b"\x1b[?1049h\x1b[?7l\x1b[?25l\x1b[0m"
_MOUSE_DISABLE = (
    b"\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l\x1b[?1016l"
)
_MODE_REPORT_DISABLE = b"\x1b[?2026l\x1b[?2048l"
_ROLLBACK = (
    b"\x1b[?1049l\x1b[?2004l\x1b[?1004l"
    + _MOUSE_DISABLE
    + b"\x1b[<u"
    + _MODE_REPORT_DISABLE
    + b"\x1b[?7h\x1b[0m"
)
_CURSOR_SHOW = b"\x1b[?25h"

# One pending frame op for the plain-text mirror: a clipped clear rect, or one
# row's (row, placements) replay payload. The literal tag carries the
# tag-to-payload relationship the replay loop narrows on.
_FrameOp: TypeAlias = (
    tuple[Literal["blank"], Rect]
    | tuple[Literal["paint"], tuple[int, tuple[tuple[int, str, int], ...]]]
)

# Kitty progressive-enhancement flag bits (AVUI-BCK-016): 1 disambiguate
# escape codes, 8 report all keys as escape codes, 16 report associated text.
KITTY_FLAG_DISAMBIGUATE = 1
KITTY_FLAG_REPORT_EVENT_TYPES = 2
KITTY_FLAG_REPORT_ALTERNATE_KEYS = 4
KITTY_FLAG_REPORT_ALL_KEYS = 8
KITTY_FLAG_ASSOCIATED_TEXT = 16
_KITTY_FLAG_MASK = (
    KITTY_FLAG_DISAMBIGUATE
    | KITTY_FLAG_REPORT_EVENT_TYPES
    | KITTY_FLAG_REPORT_ALTERNATE_KEYS
    | KITTY_FLAG_REPORT_ALL_KEYS
    | KITTY_FLAG_ASSOCIATED_TEXT
)


class ReadStatus(str, Enum):
    DATA = "data"
    WOULD_BLOCK = "would-block"
    END_OF_INPUT = "end-of-input"


class TerminalControl(str, Enum):
    NONE = "none"
    INTERRUPT = "interrupt"
    QUIT = "quit"


class TerminalSuspension(str, Enum):
    """Signal-posed job-control observations (AVUI-PORT-012)."""

    NONE = "none"
    STOP = "stop"
    CONTINUE = "continue"


@dataclass(frozen=True, slots=True)
class ReadResult:
    status: ReadStatus = ReadStatus.WOULD_BLOCK
    data: bytes = b""

    def __post_init__(self) -> None:
        if not isinstance(self.status, ReadStatus):
            raise ValueError("read status must be a ReadStatus")
        if not isinstance(self.data, bytes):
            raise TypeError("terminal read data must be bytes")
        if self.status is ReadStatus.DATA and not self.data:
            raise ValueError("a data read must contain at least one byte")
        if self.status is not ReadStatus.DATA and self.data:
            raise ValueError("non-data reads must not contain bytes")


class TerminalTransport(Protocol):
    """Platform adapter with no native handles or constants in its API."""

    @property
    def acquired(self) -> bool: ...

    @property
    def backend_name(self) -> str: ...

    def acquire(self) -> None: ...

    def restore_input(self) -> None: ...

    def release(self) -> None: ...

    def query_size(self) -> Size: ...

    def discover_profile(
        self,
        environment: Mapping[str, str],
        size: Size,
        backend_version: str,
        options: DiscoveryOptions,
    ) -> CapabilityProfile: ...

    def read(self, max_bytes: int) -> ReadResult: ...

    def wait_readable(self, timeout_ms: int) -> bool: ...

    def wait_for_activity(self, timeout_ms: int) -> bool: ...

    async def wait_for_activity_async(self, timeout_ms: int) -> bool: ...

    def write_all(self, data: bytes) -> bool: ...

    def consume_resize_notification(self) -> bool: ...

    def consume_control_notification(self) -> TerminalControl: ...

    def input_modes_changed(self, focus_events: bool, mouse: MouseMode) -> None: ...


@dataclass(frozen=True, slots=True)
class KeyboardEnhancementPolicy:
    """Config-scoped kitty progressive-enhancement depth (AVUI-BCK-016).

    ``flags`` is the kitty push bitmask: the default requests
    disambiguate | report-all | associated text. A downgrade to
    ``flags=1`` keeps disambiguation only; ``flags=0`` selects LEGACY —
    no push is ever written. Flags beyond 1 stay gated on the probe-affirmed
    KeyboardProtocol.KITTY profile.
    """

    flags: int = (
        KITTY_FLAG_DISAMBIGUATE
        | KITTY_FLAG_REPORT_ALL_KEYS
        | KITTY_FLAG_ASSOCIATED_TEXT
    )
    # False drops flag 16 from the push only; the CSI u decoder then ignores
    # associated-text parameters.
    allow_associated_text: bool = True

    def __post_init__(self) -> None:
        if type(self.flags) is not int or not 0 <= self.flags <= _KITTY_FLAG_MASK:
            raise ValueError(
                "flags must be a bitmask of the kitty enhancement bits"
            )
        if type(self.allow_associated_text) is not bool:
            raise TypeError("allow_associated_text must be a boolean")

    @property
    def push_flags(self) -> int:
        """The flags actually pushed; flag 16 drops when text is disallowed."""

        flags = self.flags
        if not self.allow_associated_text:
            flags &= ~KITTY_FLAG_ASSOCIATED_TEXT
        return flags

    @property
    def enabled(self) -> bool:
        """False selects the LEGACY downgrade: enhancement never negotiates on."""

        return self.push_flags != 0


@dataclass(frozen=True, slots=True)
class AnsiVtConfig:
    backend_version: str = "1.0"
    initial_size: Size = Size(80, 24)
    environment: Mapping[str, str] | None = None
    discovery: DiscoveryOptions = DiscoveryOptions()
    normalizer: NormalizerConfig = NormalizerConfig()
    keyboard_enhancement_policy: KeyboardEnhancementPolicy = (
        KeyboardEnhancementPolicy()
    )
    input_chunk_bytes: int = INPUT_CHUNK_BYTES
    max_pending_events: int = INPUT_EVENT_CAPACITY
    max_transaction_bytes: int = TRANSACTION_CAPACITY_BYTES
    max_hyperlink_bytes: int = MAX_HYPERLINK_BYTES
    max_title_bytes: int = MAX_TITLE_BYTES
    max_recoverable_commits: int = MAX_RECOVERABLE_COMMITS
    resize_settle_ms: int = RESIZE_SETTLE_MS
    clipboard_write: str = "off"
    max_clipboard_bytes: int = MAX_CLIPBOARD_BYTES

    def __post_init__(self) -> None:
        if not isinstance(self.backend_version, str) or not self.backend_version:
            raise ValueError("backend_version must be a non-empty string")
        if not isinstance(self.initial_size, Size):
            raise TypeError("initial_size must be a Size")
        if not isinstance(self.discovery, DiscoveryOptions):
            raise TypeError("discovery must be DiscoveryOptions")
        if not isinstance(self.normalizer, NormalizerConfig):
            raise TypeError("normalizer must be a NormalizerConfig")
        if not isinstance(
            self.keyboard_enhancement_policy, KeyboardEnhancementPolicy
        ):
            raise TypeError(
                "keyboard_enhancement_policy must be KeyboardEnhancementPolicy"
            )
        for name, value in (
            ("input_chunk_bytes", self.input_chunk_bytes),
            ("max_pending_events", self.max_pending_events),
            ("max_transaction_bytes", self.max_transaction_bytes),
            ("max_hyperlink_bytes", self.max_hyperlink_bytes),
            ("max_title_bytes", self.max_title_bytes),
            ("max_recoverable_commits", self.max_recoverable_commits),
            ("resize_settle_ms", self.resize_settle_ms),
            ("max_clipboard_bytes", self.max_clipboard_bytes),
        ):
            if type(value) is not int or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        if not isinstance(self.clipboard_write, str) or (
            self.clipboard_write not in ("off", "bounded")
        ):
            raise ValueError('clipboard_write must be "off" or "bounded"')
        if self.environment is not None and (
            not isinstance(self.environment, Mapping)
            or any(
                not isinstance(key, str) or not isinstance(value, str)
                for key, value in self.environment.items()
            )
        ):
            raise TypeError("environment must map strings to strings or be None")


def _mouse_disable() -> bytes:
    return _MOUSE_DISABLE


_MOUSE_MODE_RANK = {
    MouseMode.NONE: 0,
    MouseMode.X10: 1,
    MouseMode.SGR_1006: 2,
    MouseMode.BUTTON_EVENT_1002: 3,
    MouseMode.ANY_MOTION_1003: 4,
    MouseMode.PIXEL_1016: 5,
}


def _pixel_mouse_affirmed(profile: CapabilityProfile) -> bool:
    """BCK-019: pixel mouse needs BCK-018's affirmed capabilities."""

    caps = profile.size_capabilities
    return caps.in_band_resize and caps.pixel_size is not None


def _negotiated_mouse(
    requested: MouseMode,
    affirmed: MouseMode,
    profile: CapabilityProfile,
) -> MouseMode:
    """Clamp mouse requests to affirmed terminal support (BCK-015/019)."""

    if requested is MouseMode.NONE or affirmed is MouseMode.NONE:
        return MouseMode.NONE
    if requested is affirmed:
        if (
            requested is MouseMode.PIXEL_1016
            and not _pixel_mouse_affirmed(profile)
        ):
            return MouseMode.SGR_1006
        return requested
    if requested is MouseMode.PIXEL_1016:
        # Unaffirmed pixel request degrades to the D19.1 chain below it.
        return affirmed
    if requested in (MouseMode.BUTTON_EVENT_1002, MouseMode.ANY_MOTION_1003):
        if _MOUSE_MODE_RANK[requested] > _MOUSE_MODE_RANK[affirmed]:
            # BCK-015: unaffirmed motion requests clamp to SGR_1006 on
            # SGR-capable terminals and never exceed a weaker affirmed mode.
            if (
                _MOUSE_MODE_RANK[affirmed]
                >= _MOUSE_MODE_RANK[MouseMode.SGR_1006]
            ):
                return MouseMode.SGR_1006
            return affirmed
        return requested
    return affirmed


def _safe_osc_payload(value: str) -> bool:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return not any(
        ord(character) < 0x20
        or ord(character) == 0x7F
        or 0x80 <= ord(character) <= 0x9F
        for character in value
    )


def _truncate_utf8(value: str, limit: int) -> str:
    encoded = value.encode("utf-8")
    if len(encoded) <= limit:
        return value
    return encoded[:limit].decode("utf-8", "ignore")


def _effective_modes(
    requested: InputModes,
    profile: CapabilityProfile,
    policy: KeyboardEnhancementPolicy,
) -> InputModes:
    return InputModes(
        bracketed_paste=(requested.bracketed_paste and profile.input.bracketed_paste),
        focus_events=requested.focus_events and profile.input.focus_events,
        mouse=_negotiated_mouse(
            requested.mouse,
            profile.input.mouse,
            profile,
        ),
        keyboard_enhancement=(
            requested.keyboard_enhancement
            and policy.enabled
            and profile.input.keyboard_protocol is KeyboardProtocol.KITTY
        ),
    )


class AnsiVtBackend(Backend):
    """Bounded direct ANSI/VT engine over an injected platform transport."""

    def __init__(
        self,
        transport: TerminalTransport,
        config: AnsiVtConfig | None = None,
        *,
        clock: Clock | None = None,
        seq_source: Callable[[], int] | None = None,
    ) -> None:
        if transport is None:
            raise TypeError("terminal transport must not be None")
        self._transport = transport
        self._config = config or AnsiVtConfig()
        self._clock = clock or SystemClock()
        self._local_sequence = 0
        selected_sequence = seq_source or self._next_sequence
        backend_name = transport.backend_name
        if not isinstance(backend_name, str) or not backend_name:
            raise ValueError("terminal transport backend_name must be non-empty")
        self._emitter = EventEmitter(
            selected_sequence,
            self._clock,
            f"backend:{backend_name}",
        )
        policy = self._config.keyboard_enhancement_policy
        normalizer_config = self._config.normalizer
        effective_associated_text = (
            normalizer_config.kitty_associated_text
            and policy.allow_associated_text
            and bool(policy.flags & KITTY_FLAG_ASSOCIATED_TEXT)
        )
        if effective_associated_text is not normalizer_config.kitty_associated_text:
            normalizer_config = replace(
                normalizer_config,
                kitty_associated_text=effective_associated_text,
            )
        self._normalizer = InputNormalizer(
            self._clock,
            self._emitter,
            normalizer_config,
        )
        self._size = self._config.initial_size
        self._profile: CapabilityProfile | None = None
        self._initialized = False
        self._shutdown = False
        self._in_transaction = False
        self._overflow = False
        self._transaction = bytearray()
        self._staged_cursor: Cursor | None = None
        self._requested_title: str | None = None
        self._title_dirty = False
        self._input_modes = InputModes()
        self._events: deque[Event] = deque()
        self._resize_deadline_ms: int | None = None
        self._end_of_input_seen = False
        self._shutdown_requested = False
        self._full_damage_requested = False
        self._consecutive_commit_failures = 0
        self._commits_attempted = 0
        self._commits_succeeded = 0
        self._titles_dropped = 0
        self._hyperlinks_dropped = 0
        self._clipboard_dropped = 0
        self._input_events_dropped = 0
        self._cleanup_errors = 0
        # Plain-text frame mirror (AVUI-BCK-004 parity with the headless
        # backend): graphemes of the last successfully flushed frame.
        # Placements accumulate per transaction and replay only on a
        # successful commit, so a failed or overflowing transaction
        # never advances the mirror. The grid starts empty — there is no
        # frame before initialize() — and is rebuilt blank at the real
        # size there and at every resize settle.
        self._frame_grid: list[list[str]] = []
        self._frame_ops: list[_FrameOp] = []

    def _next_sequence(self) -> int:
        self._local_sequence += 1
        return self._local_sequence

    @staticmethod
    def _blank_frame_grid(size: Size) -> list[list[str]]:
        return [[" "] * size.width for _ in range(size.height)]

    def _apply_frame_ops(self) -> None:
        """Replay one transaction's placements into the plain-text mirror."""

        grid = self._frame_grid
        for kind, payload in self._frame_ops:
            if kind == "blank":
                if not isinstance(payload, Rect):
                    continue
                clipped = payload  # clipped at record time
                for row in range(clipped.top, clipped.bottom):
                    if not 0 <= row < len(grid):
                        continue
                    line = grid[row]
                    for column in range(clipped.left, clipped.right):
                        if column < len(line):
                            line[column] = " "
            else:  # "paint": (row, placements)
                if not isinstance(payload, tuple):
                    continue
                row_index, placements = payload
                if not 0 <= row_index < len(grid):
                    continue
                line = grid[row_index]
                for column, grapheme, width in placements:
                    if not 0 <= column < len(line):
                        continue
                    line[column] = grapheme
                    if width == 2 and column + 1 < len(line):
                        line[column + 1] = ""
        self._frame_ops = []

    def _environment(self) -> dict[str, str]:
        return dict(
            self._config.environment
            if self._config.environment is not None
            else os.environ
        )

    def initialize(self) -> CapabilityProfile:
        if self._initialized:
            assert self._profile is not None
            return self._profile
        reacquiring = self._shutdown
        self._shutdown = False
        if reacquiring:
            self._normalizer.reset()
            self._events.clear()
            self._resize_deadline_ms = None
            self._end_of_input_seen = False
            self._shutdown_requested = False
        environment = self._environment()
        try:
            self._transport.acquire()
            size = self._transport.query_size()
            if size.width <= 0 or size.height <= 0:
                raise BackendError(
                    BackendErrorKind.FATAL,
                    "initialize",
                    "terminal reported an impossible size",
                )
            profile = self._transport.discover_profile(
                environment,
                size,
                self._config.backend_version,
                self._config.discovery,
            )
            if not isinstance(profile, CapabilityProfile):
                raise TypeError("transport discovery must return CapabilityProfile")
            profile = replace(profile, size=size)
            if self._config.clipboard_write != "bounded":
                # BCK-020: the OSC52 producer stays off unless the
                # application config opts in; the profile then never
                # advertises a clipboard writer.
                if profile.output.clipboard is not ClipboardMode.NONE:
                    profile = replace(
                        profile,
                        output=replace(
                            profile.output,
                            clipboard=ClipboardMode.NONE,
                        ),
                    )
            if environment.get("TERM") == "dumb" or not profile.output.cursor_control:
                raise BackendError(
                    BackendErrorKind.FATAL,
                    "initialize",
                    "interactive mode requires cursor addressing",
                )
            if not self._transport.write_all(_STARTUP):
                raise BackendError(
                    BackendErrorKind.FATAL,
                    "initialize",
                    "terminal setup flush would block",
                )
            if profile.size_capabilities.in_band_resize:
                # BCK-018: the in-band resize enable is one write, only
                # on probe/profile affirmation. SIGWINCH stays primary.
                if not self._transport.write_all(b"\x1b[?2048h"):
                    raise BackendError(
                        BackendErrorKind.FATAL,
                        "initialize",
                        "in-band resize enable would block",
                    )
            self._profile = profile
            self._size = size
            self._frame_grid = self._blank_frame_grid(size)
            self._frame_ops = []
            self._initialized = True
            return profile
        except BaseException as error:
            self._startup_rollback()
            self._shutdown = True
            if isinstance(error, BackendError):
                raise
            raise BackendError(
                BackendErrorKind.FATAL,
                "initialize",
                f"terminal acquisition failed: {type(error).__name__}",
            ) from error

    def _startup_rollback(self) -> None:
        if not self._transport.acquired:
            return
        try:
            self._transport.write_all(_ROLLBACK)
        except BaseException:
            self._cleanup_errors += 1
        try:
            self._transport.restore_input()
        except BaseException:
            self._cleanup_errors += 1
        try:
            if not self._transport.write_all(_CURSOR_SHOW):
                self._cleanup_errors += 1
        except BaseException:
            self._cleanup_errors += 1
        try:
            self._transport.release()
        except BaseException:
            self._cleanup_errors += 1

    def shutdown(self) -> None:
        if self._shutdown:
            return
        self._in_transaction = False
        self._transaction.clear()
        self._frame_ops = []
        if self._transport.acquired:
            leave = bytearray(b"\x1b[?1049l\x1b[?2004l\x1b[?1004l")
            leave.extend(_mouse_disable())
            if self._input_modes.keyboard_enhancement:
                leave.extend(b"\x1b[<u")
            leave.extend(b"\x1b]8;;\x1b\\")
            leave.extend(_MODE_REPORT_DISABLE)
            leave.extend(b"\x1b[?7h\x1b[0m")
            orderly = True
            try:
                orderly = self._transport.write_all(bytes(leave))
            except BaseException:
                orderly = False
            if not orderly:
                self._cleanup_errors += 1
            try:
                self._transport.restore_input()
            except BaseException:
                orderly = False
                self._cleanup_errors += 1
            try:
                if not self._transport.write_all(_CURSOR_SHOW):
                    orderly = False
                    self._cleanup_errors += 1
            except BaseException:
                orderly = False
                self._cleanup_errors += 1
            if not orderly:
                try:
                    self._transport.write_all(_ROLLBACK + _CURSOR_SHOW)
                except BaseException:
                    self._cleanup_errors += 1
            try:
                self._transport.release()
            except BaseException:
                self._cleanup_errors += 1
        self._input_modes = InputModes()
        self._initialized = False
        self._shutdown = True

    def _require_initialized(self, operation: str) -> CapabilityProfile:
        if not self._initialized or self._shutdown or self._profile is None:
            raise BackendError(
                BackendErrorKind.FATAL,
                operation,
                "ANSI/VT backend is not initialized",
            )
        return self._profile

    def _require_transaction(self, operation: str) -> CapabilityProfile:
        profile = self._require_initialized(operation)
        if not self._in_transaction:
            raise BackendError(
                BackendErrorKind.FATAL,
                operation,
                "called outside a begin_transaction()/commit() pair",
            )
        return profile

    @property
    def size(self) -> Size:
        return self._profile.size if self._profile is not None else self._size

    @property
    def capabilities(self) -> CapabilityProfile:
        return self._require_initialized("capabilities")

    def _enqueue(self, events: Sequence[Event]) -> None:
        for event in events:
            if len(self._events) >= self._config.max_pending_events:
                self._input_events_dropped += 1
                continue
            self._events.append(event)

    def _enqueue_priority(self, event: Event) -> None:
        if len(self._events) >= self._config.max_pending_events:
            self._events.pop()
            self._input_events_dropped += 1
        self._events.appendleft(event)

    def _settle_resize(self) -> None:
        profile = self._require_initialized("poll_event")
        if self._transport.consume_resize_notification():
            self._resize_deadline_ms = (
                self._clock.now_ms + self._config.resize_settle_ms
            )
        if (
            self._resize_deadline_ms is None
            or self._clock.now_ms < self._resize_deadline_ms
        ):
            return
        self._resize_deadline_ms = None
        new_size = self._transport.query_size()
        if new_size.width <= 0 or new_size.height <= 0:
            raise BackendError(
                BackendErrorKind.FATAL,
                "resize",
                "terminal reported an impossible size",
            )
        old_size = profile.size
        if new_size == old_size:
            return
        self._profile = replace(profile, size=new_size)
        self._size = new_size
        self._frame_grid = self._blank_frame_grid(new_size)
        self._full_damage_requested = True
        self._enqueue_priority(
            self._emitter.emit(
                "view.resized",
                {
                    "old": {"width": old_size.width, "height": old_size.height},
                    "new": {"width": new_size.width, "height": new_size.height},
                },
                phase=EventPhase.DIRECT,
            )
        )

    def _pump_input(self) -> None:
        consume_control = getattr(
            self._transport,
            "consume_control_notification",
            None,
        )
        control = (
            consume_control()
            if callable(consume_control)
            else TerminalControl.NONE
        )
        if not isinstance(control, TerminalControl):
            raise BackendError(
                BackendErrorKind.FATAL,
                "read",
                "transport returned an invalid control notification",
            )
        if control is not TerminalControl.NONE:
            signalled = self._normalizer.feed(
                b"\x03" if control is TerminalControl.INTERRUPT else b"\x1c"
            )
            for event in reversed(signalled.events):
                self._enqueue_priority(event)
        consume_suspension = getattr(
            self._transport,
            "consume_suspend_notification",
            None,
        )
        suspension = (
            consume_suspension()
            if callable(consume_suspension)
            else TerminalSuspension.NONE
        )
        if not isinstance(suspension, TerminalSuspension):
            raise BackendError(
                BackendErrorKind.FATAL,
                "read",
                "transport returned an invalid suspension notification",
            )
        if suspension is TerminalSuspension.STOP:
            # Signal-posed stop (AVUI-PORT-012): restore cooked modes on
            # this thread, hand the process back to the default stop
            # disposition, and let the continue notification drive the
            # renegotiation below on the next pump.
            self._transport.restore_input()
            complete_background_stop = getattr(
                self._transport,
                "complete_background_stop",
                None,
            )
            if callable(complete_background_stop):
                complete_background_stop()
            return
        if suspension is TerminalSuspension.CONTINUE:
            self._resume_after_terminal_suspension()
        self._settle_resize()
        self._enqueue(self._normalizer.poll_timeouts().events)
        if self._end_of_input_seen or self._events:
            return
        result = self._transport.read(self._config.input_chunk_bytes)
        if not isinstance(result, ReadResult):
            raise BackendError(
                BackendErrorKind.FATAL,
                "read",
                "transport returned an invalid read result",
            )
        if result.status is ReadStatus.DATA:
            if len(result.data) > self._config.input_chunk_bytes:
                raise BackendError(
                    BackendErrorKind.FATAL,
                    "read",
                    "transport exceeded the configured input chunk bound",
                )
            self._enqueue(self._normalizer.feed(result.data).events)
        elif result.status is ReadStatus.END_OF_INPUT:
            self._end_of_input_seen = True
            ended = self._normalizer.end_of_input()
            self._enqueue(ended.events)
            self._shutdown_requested = ended.shutdown_requested

    def _resume_after_terminal_suspension(self) -> None:
        """Re-enter negotiated modes and request full damage (AVUI-PORT-012)."""

        reenter = getattr(self._transport, "reenter_negotiated_input", None)
        if callable(reenter):
            reenter()
        self._normalizer.reset()
        previous_modes = self._input_modes
        self._input_modes = InputModes()
        if previous_modes != InputModes():
            self.set_input_modes(previous_modes)
        self._full_damage_requested = True

    def poll_event(self) -> Event | None:
        self._require_initialized("poll_event")
        self._pump_input()
        return self._events.popleft() if self._events else None

    @property
    def pending_events(self) -> int:
        return len(self._events)

    def _bounded_wait_ms(self, timeout_ms: int, operation: str) -> int:
        if type(timeout_ms) is not int or timeout_ms < 0:
            raise BackendError(
                BackendErrorKind.FATAL,
                operation,
                "timeout must be non-negative",
            )
        bounded = timeout_ms
        deadlines = [
            deadline
            for deadline in (
                self._resize_deadline_ms,
                self._normalizer.esc_deadline_ms,
            )
            if deadline is not None
        ]
        if deadlines:
            bounded = min(bounded, max(min(deadlines) - self._clock.now_ms, 0))
        return bounded

    def wait_for_event(self, timeout_ms: int) -> bool:
        self._require_initialized("wait_for_event")
        bounded = self._bounded_wait_ms(timeout_ms, "wait_for_event")
        if self._events or self._shutdown_requested:
            return True
        ready = self._transport.wait_for_activity(bounded)
        self._pump_input()
        return ready or bool(self._events) or self._shutdown_requested

    async def wait_for_event_async(self, timeout_ms: int) -> bool:
        self._require_initialized("wait_for_event_async")
        bounded = self._bounded_wait_ms(timeout_ms, "wait_for_event_async")
        if self._events or self._shutdown_requested:
            return True
        ready = await self._transport.wait_for_activity_async(bounded)
        self._pump_input()
        return ready or bool(self._events) or self._shutdown_requested

    def take_shutdown_request(self) -> bool:
        requested = self._shutdown_requested
        self._shutdown_requested = False
        return requested

    @property
    def full_damage_requested(self) -> bool:
        return self._full_damage_requested

    def take_full_damage_request(self) -> bool:
        requested = self._full_damage_requested
        self._full_damage_requested = False
        return requested

    def plain_text(self, policy: TrailingSpacePolicy = TrailingSpacePolicy.TRIM) -> str:
        """The last successfully flushed frame as SGR-stripped plain text.

        Mirrors :meth:`HeadlessBackend.plain_text`: one line per row,
        ``'\\n'``-joined with no trailing newline, continuation cells of
        wide graphemes skipped, trailing spaces trimmed under the TRIM
        policy. The mirror advances only on a successful commit; a failed
        or overflowing transaction leaves the previous frame, and a resize
        resettles the mirror to blanks until the next full frame.
        """

        grid = self._frame_grid
        lines: list[str] = []
        for row in grid:
            line = "".join(grapheme for grapheme in row if grapheme)
            lines.append(
                line.rstrip(" ") if policy is TrailingSpacePolicy.TRIM else line
            )
        return "\n".join(lines)

    def begin_transaction(self) -> None:
        self._require_initialized("begin_transaction")
        if self._in_transaction:
            raise BackendError(
                BackendErrorKind.FATAL,
                "begin_transaction",
                "nested output transactions are forbidden",
            )
        self._transaction.clear()
        self._overflow = False
        self._staged_cursor = None
        self._frame_ops = []
        self._in_transaction = True

    def _append(self, data: bytes) -> None:
        if self._overflow:
            return
        if len(data) > self._config.max_transaction_bytes - len(self._transaction):
            self._overflow = True
            self._transaction.clear()
            return
        self._transaction.extend(data)

    def _move(self, point: Point) -> None:
        self._append(_CSI + f"{point.y + 1};{point.x + 1}H".encode("ascii"))

    @staticmethod
    def _color_codes(color: Color, *, foreground: bool) -> list[int]:
        base = 30 if foreground else 40
        bright = 90 if foreground else 100
        if color.kind is ColorKind.DEFAULT:
            return [39 if foreground else 49]
        if color.kind is ColorKind.NAMED:
            return [base + color.index if color.index < 8 else bright + color.index - 8]
        if color.kind is ColorKind.INDEXED:
            return [38 if foreground else 48, 5, color.index]
        return [
            38 if foreground else 48,
            2,
            color.red,
            color.green,
            color.blue,
        ]

    def _style(self, original: Style, profile: CapabilityProfile) -> None:
        style = degrade_style(original, profile.color.level)
        codes = [0]
        for attribute, enabled, code in (
            (Attr.BOLD, profile.attributes.bold, 1),
            (Attr.DIM, profile.attributes.dim, 2),
            (Attr.ITALIC, profile.attributes.italic, 3),
            (Attr.UNDERLINE, profile.attributes.underline, 4),
            (Attr.BLINK, profile.attributes.blink, 5),
            (Attr.REVERSE, profile.attributes.reverse, 7),
            (Attr.STRIKE, profile.attributes.strike, 9),
        ):
            if enabled and style.attrs & attribute:
                codes.append(code)
        if style.fg is not None:
            codes.extend(self._color_codes(style.fg, foreground=True))
        if style.bg is not None:
            codes.extend(self._color_codes(style.bg, foreground=False))
        self._append(
            _CSI + b";".join(str(code).encode("ascii") for code in codes) + b"m"
        )

    def _safe_link(self, link: str | None, profile: CapabilityProfile) -> str | None:
        if link is None:
            return None
        try:
            encoded = link.encode("utf-8")
        except UnicodeEncodeError:
            encoded = b""
        if (
            not profile.output.hyperlinks
            or len(encoded) > self._config.max_hyperlink_bytes
            or not _safe_osc_payload(link)
        ):
            self._hyperlinks_dropped += 1
            return None
        return link

    def _safe_link_id(self, style: Style, profile: CapabilityProfile) -> str | None:
        """Validate the run-level OSC 8 id; an unusable id drops alone (AVUI-REN-002).

        The URI itself stays live: only the terminal-side deduplication id
        is lost, and one drop is counted.
        """

        hyperlink = style.link
        if hyperlink is None or hyperlink.id is None:
            return None
        identifier = hyperlink.id
        try:
            encoded = identifier.encode("utf-8")
        except UnicodeEncodeError:
            encoded = b""
        if (
            not profile.output.hyperlinks
            or len(encoded) > self._config.max_hyperlink_bytes
            or not _safe_osc_payload(identifier)
        ):
            self._hyperlinks_dropped += 1
            return None
        return identifier

    @staticmethod
    def _hyperlink_open(uri: str, link_id: str | None) -> bytes:
        """OSC 8 open; the id param rides only when a safe id is present."""

        params = f"id={link_id};" if link_id is not None else ";"
        return (
            _OSC
            + b"8;"
            + params.encode("utf-8")
            + uri.encode("utf-8")
            + _ST
        )

    def write_run(self, at: Point, style: Style, cells: Sequence[Cell]) -> None:
        profile = self._require_transaction("write_run")
        if not isinstance(at, Point) or not isinstance(style, Style):
            raise TypeError("write_run requires Point and Style values")
        copied = tuple(cells)
        for index, cell in enumerate(copied):
            if not isinstance(cell, Cell) or not cell.well_formed:
                raise BackendError(
                    BackendErrorKind.FATAL,
                    "write_run",
                    "malformed cell in output run",
                )
            if cell.width == 2 and (
                index + 1 >= len(copied) or not copied[index + 1].continuation
            ):
                raise BackendError(
                    BackendErrorKind.FATAL,
                    "write_run",
                    "wide cell is missing its continuation",
                )
            if cell.continuation and (index == 0 or copied[index - 1].width != 2):
                raise BackendError(
                    BackendErrorKind.FATAL,
                    "write_run",
                    "orphan continuation cell in output run",
                )
            try:
                cell.grapheme.encode("utf-8")
            except UnicodeEncodeError as error:
                raise BackendError(
                    BackendErrorKind.FATAL,
                    "write_run",
                    "cell grapheme is not valid Unicode scalar text",
                ) from error
        if at.y < 0 or at.y >= profile.size.height or not copied:
            return
        started = False
        current_link: str | None = None
        link_id = self._safe_link_id(style, profile)
        placements: list[tuple[int, str, int]] = []
        for index, cell in enumerate(copied):
            if cell.continuation:
                continue
            column = at.x + index
            fits = 0 <= column < profile.size.width and (
                cell.width != 2 or column + 1 < profile.size.width
            )
            if not fits:
                continue
            if not started:
                self._move(Point(column, at.y))
                self._style(style, profile)
                started = True
            link = self._safe_link(cell.link, profile)
            if link != current_link:
                if current_link is not None:
                    self._append(_OSC + b"8;;" + _ST)
                if link is not None:
                    self._append(self._hyperlink_open(link, link_id))
                current_link = link
            self._append(cell.grapheme.encode("utf-8"))
            placements.append((column, cell.grapheme, cell.width))
        if current_link is not None:
            self._append(_OSC + b"8;;" + _ST)
        if placements:
            self._frame_ops.append(("paint", (at.y, tuple(placements))))

    def clear_region(self, rect: Rect, style: Style) -> None:
        profile = self._require_transaction("clear_region")
        if not isinstance(rect, Rect) or not isinstance(style, Style):
            raise TypeError("clear_region requires Rect and Style values")
        clipped = rect.intersection(Rect(Point(), profile.size))
        if clipped.empty:
            return
        blanks = b" " * clipped.size.width
        for row in range(clipped.top, clipped.bottom):
            self._move(Point(clipped.left, row))
            self._style(style, profile)
            self._append(blanks)
        self._frame_ops.append(("blank", clipped))

    def set_cursor(self, cursor: Cursor) -> None:
        self._require_transaction("set_cursor")
        if not isinstance(cursor, Cursor):
            raise TypeError("cursor must be a Cursor")
        self._staged_cursor = cursor

    def hide_cursor(self) -> None:
        self._require_transaction("hide_cursor")
        self._staged_cursor = None

    def _append_cursor(self, profile: CapabilityProfile) -> None:
        bounds = Rect(Point(), profile.size)
        cursor = self._staged_cursor
        if cursor is None or not cursor.visible or not bounds.contains_point(cursor.at):
            self._append(b"\x1b[?25l")
            return
        self._move(cursor.at)
        if profile.output.cursor_shape:
            shapes = {
                CursorShape.BLOCK: (1, 2),
                CursorShape.UNDERLINE: (3, 4),
                CursorShape.BAR: (5, 6),
            }
            blink, steady = shapes[cursor.shape]
            self._append(
                _CSI + f"{blink if cursor.blink else steady} q".encode("ascii")
            )
        self._append(_CURSOR_SHOW)

    def set_title(self, title: str) -> None:
        profile = self._require_initialized("set_title")
        if not isinstance(title, str):
            raise TypeError("title must be a string")
        if not profile.output.title:
            self._titles_dropped += 1
            return
        safe = sanitize(title).replace("\n", " ")
        self._requested_title = _truncate_utf8(safe, self._config.max_title_bytes)
        self._title_dirty = True

    def _append_title(self) -> None:
        if self._title_dirty and self._requested_title is not None:
            self._append(_OSC + b"2;" + self._requested_title.encode("utf-8") + _ST)

    def write_clipboard(self, text: str) -> bool:
        """Bounded fire-and-forget OSC52 write (BCK-020, D19.6).

        The payload is base64 and never larger than the configured byte
        bound; truncation counts one drop and still writes the bounded
        prefix. Non-affirming or disabled targets count one drop and
        return False with zero bytes on the wire. Never fatal, and no
        read-back query is ever issued.
        """

        profile = self._require_initialized("write_clipboard")
        if not isinstance(text, str):
            raise TypeError("clipboard text must be a string")
        if profile.output.clipboard is not ClipboardMode.OSC52:
            self._clipboard_dropped += 1
            return False
        try:
            encoded = text.encode("utf-8")
        except UnicodeEncodeError:
            self._clipboard_dropped += 1
            return False
        bounded = encoded
        if len(encoded) > self._config.max_clipboard_bytes:
            bounded = _truncate_utf8(
                text,
                self._config.max_clipboard_bytes,
            ).encode("utf-8")
            self._clipboard_dropped += 1
        payload = base64.b64encode(bounded)
        if not self._transport.write_all(_OSC + b"52;c;" + payload + _ST):
            self._clipboard_dropped += 1
            return False
        return True

    def _recoverable_failure(self, profile: CapabilityProfile) -> None:
        self._full_damage_requested = True
        self._consecutive_commit_failures += 1
        if self._consecutive_commit_failures >= self._config.max_recoverable_commits:
            raise BackendError(
                BackendErrorKind.FATAL,
                "commit",
                "repeated output failure for backend "
                f"{profile.backend.name} profile {profile.terminal.profile}",
            )

    def commit(self) -> bool:
        profile = self._require_transaction("commit")
        self._append_title()
        self._append_cursor(profile)
        self._in_transaction = False
        self._commits_attempted += 1
        if self._overflow:
            self._transaction.clear()
            self._frame_ops = []
            self._recoverable_failure(profile)
            return False
        if profile.output.synchronized_output:
            prefix = b"\x1b[?2026h"
            suffix = b"\x1b[?2026l"
            if len(self._transaction) > self._config.max_transaction_bytes - len(
                prefix
            ) - len(suffix):
                self._transaction.clear()
                self._frame_ops = []
                self._recoverable_failure(profile)
                return False
            output = prefix + bytes(self._transaction) + suffix
        else:
            output = bytes(self._transaction)
        self._transaction.clear()
        try:
            succeeded = self._transport.write_all(output)
        except BaseException:
            self._consecutive_commit_failures = 0
            raise
        if not succeeded:
            self._frame_ops = []
            self._recoverable_failure(profile)
            return False
        self._consecutive_commit_failures = 0
        self._commits_succeeded += 1
        self._title_dirty = False
        self._apply_frame_ops()
        return True

    def _sync_pixel_mouse(
        self,
        effective: InputModes,
        profile: CapabilityProfile,
    ) -> None:
        """Keep SGR pixel decoding aligned with the negotiated mode (BCK-019)."""

        pixel_size = profile.size_capabilities.pixel_size
        if effective.mouse is MouseMode.PIXEL_1016 and pixel_size is not None:
            self._normalizer.configure_pixel_mouse(
                pixel_size.width,
                pixel_size.height,
                profile.size.width,
                profile.size.height,
            )
        else:
            self._normalizer.clear_pixel_mouse()

    def set_input_modes(self, requested: InputModes) -> InputModes:
        profile = self._require_initialized("set_input_modes")
        if not isinstance(requested, InputModes):
            raise TypeError("requested input modes must be InputModes")
        effective = _effective_modes(requested, profile, self._config.keyboard_enhancement_policy)
        self._sync_pixel_mouse(effective, profile)
        if effective == self._input_modes:
            return effective
        output = bytearray()
        if effective.bracketed_paste != self._input_modes.bracketed_paste:
            output.extend(
                b"\x1b[?2004h" if effective.bracketed_paste else b"\x1b[?2004l"
            )
        if effective.focus_events != self._input_modes.focus_events:
            output.extend(b"\x1b[?1004h" if effective.focus_events else b"\x1b[?1004l")
        if effective.mouse is not self._input_modes.mouse:
            output.extend(_mouse_disable())
            if effective.mouse is MouseMode.X10:
                output.extend(b"\x1b[?1000h")
            elif effective.mouse is MouseMode.SGR_1006:
                output.extend(b"\x1b[?1000h\x1b[?1006h")
            elif effective.mouse is MouseMode.BUTTON_EVENT_1002:
                # BCK-015: the button-event chain.
                output.extend(b"\x1b[?1000h\x1b[?1002h\x1b[?1006h")
            elif effective.mouse is MouseMode.ANY_MOTION_1003:
                # BCK-015: the any-motion chain.
                output.extend(b"\x1b[?1000h\x1b[?1002h\x1b[?1003h\x1b[?1006h")
            elif effective.mouse is MouseMode.PIXEL_1016:
                # BCK-019: pixel encoding rides the full D19.1 motion
                # chain; 1016-ignoring terminals degrade to it silently.
                output.extend(
                    b"\x1b[?1000h\x1b[?1002h\x1b[?1003h"
                    b"\x1b[?1006h\x1b[?1016h"
                )
        if effective.keyboard_enhancement != self._input_modes.keyboard_enhancement:
            # Probe-gated kitty push (AVUI-BCK-016): flags 1|8|16 by
            # default, the policy's downgrade selects flags 1 or LEGACY
            # (no push), and the pop stays the protocol's ordered pop.
            output.extend(
                f"\x1b[>{self._config.keyboard_enhancement_policy.push_flags}u"
                .encode("ascii")
                if effective.keyboard_enhancement
                else b"\x1b[<u"
            )
        if output and not self._transport.write_all(bytes(output)):
            return self._input_modes
        self._input_modes = effective
        self._transport.input_modes_changed(
            effective.focus_events,
            effective.mouse,
        )
        return effective

    @property
    def initialized(self) -> bool:
        return self._initialized

    @property
    def shutdown_called(self) -> bool:
        return self._shutdown

    @property
    def input_modes(self) -> InputModes:
        return self._input_modes

    @property
    def commits_attempted(self) -> int:
        return self._commits_attempted

    @property
    def commits_succeeded(self) -> int:
        return self._commits_succeeded

    @property
    def titles_dropped(self) -> int:
        return self._titles_dropped

    @property
    def hyperlinks_dropped(self) -> int:
        return self._hyperlinks_dropped

    @property
    def clipboard_dropped(self) -> int:
        return self._clipboard_dropped

    @property
    def input_events_dropped(self) -> int:
        return self._input_events_dropped

    @property
    def cleanup_errors(self) -> int:
        return self._cleanup_errors
