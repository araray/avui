"""Semantic legacy Windows Console backend (AVUI-BCK-009/014).

The backend is platform-neutral and renders immutable AVUI cells into a
bounded 16-color UTF-16 frame.  A small injected transport owns alternate
Console screen buffers and every native handle or Win32 constant.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
import os
from typing import Protocol

from avui.core import Point, Rect, Size
from avui.input import InputNormalizer, NormalizerConfig
from avui.render import (
    Attr,
    Cell,
    Color,
    ColorKind,
    Cursor,
    Style,
    degrade_color,
    degrade_style,
)
from avui.runtime.clock import Clock, SystemClock
from avui.runtime.event import Event, EventEmitter, EventPhase
from avui.text import sanitize

from .ansi_vt import (
    INPUT_CHUNK_BYTES,
    INPUT_EVENT_CAPACITY,
    MAX_RECOVERABLE_COMMITS,
    MAX_TITLE_BYTES,
    RESIZE_SETTLE_MS,
    TRANSACTION_CAPACITY_BYTES,
    ReadResult,
    ReadStatus,
    TerminalControl,
)
from .base import Backend, BackendError, BackendErrorKind, InputModes
from .capabilities import (
    AttributeCapabilities,
    CapabilityProfile,
    ClipboardMode,
    ColorLevel,
    InputCapabilities,
    KeyboardProtocol,
    MouseMode,
    OutputCapabilities,
    UnicodeCapabilities,
)
from .discovery import (
    ActiveProbeResults,
    DiscoveryOptions,
    TerminfoHints,
    discover_profile,
)
from .windows_terminal import (
    WindowsApiError,
    WindowsLegacyConsoleApi,
    _WindowsConsoleInput,
    _backend_error,
    _release_console,
    _reserve_console,
)


_LEGACY_CELL_BYTES = 4
_MAX_COLOR_INDEX = 15
_MAX_U64 = 2**64 - 1


@dataclass(frozen=True, slots=True)
class LegacyConsoleCell:
    """One Win32 Console-compatible semantic cell without native types."""

    glyph: str = " "
    foreground: int = 7
    background: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.glyph, str) or len(self.glyph) != 1:
            raise ValueError("legacy Console glyph must be one Unicode scalar")
        code_point = ord(self.glyph)
        if code_point > 0xFFFF or 0xD800 <= code_point <= 0xDFFF:
            raise ValueError("legacy Console glyph must fit one UTF-16 code unit")
        for name, value in (
            ("foreground", self.foreground),
            ("background", self.background),
        ):
            if type(value) is not int or not 0 <= value <= _MAX_COLOR_INDEX:
                raise ValueError(f"legacy Console {name} must be in range 0..15")


class LegacyConsoleTransport(Protocol):
    """Backend-private legacy Console transport with no native handle types."""

    @property
    def acquired(self) -> bool: ...

    @property
    def default_foreground(self) -> int: ...

    @property
    def default_background(self) -> int: ...

    @property
    def input_bytes_dropped(self) -> int: ...

    @property
    def cleanup_errors(self) -> int: ...

    def acquire(self) -> None: ...

    def restore_input(self) -> None: ...

    def release(self) -> None: ...

    def query_size(self) -> Size: ...

    def read(self, max_bytes: int) -> ReadResult: ...

    def wait_for_activity(self, timeout_ms: int) -> bool: ...

    def consume_resize_notification(self) -> bool: ...

    def consume_control_notification(self) -> TerminalControl: ...

    def input_modes_changed(self, focus_events: bool, mouse: MouseMode) -> None: ...

    def write_frame(
        self,
        size: Size,
        cells: Sequence[LegacyConsoleCell],
        cursor: Cursor | None,
        title: str | None,
    ) -> bool: ...


@dataclass(frozen=True, slots=True)
class LegacyWindowsConsoleConfig:
    backend_version: str = "1.0"
    initial_size: Size = Size(80, 24)
    environment: Mapping[str, str] | None = None
    color_level_override: ColorLevel | None = None
    normalizer: NormalizerConfig = NormalizerConfig()
    input_chunk_bytes: int = INPUT_CHUNK_BYTES
    max_pending_events: int = INPUT_EVENT_CAPACITY
    max_transaction_bytes: int = TRANSACTION_CAPACITY_BYTES
    max_title_bytes: int = MAX_TITLE_BYTES
    max_recoverable_commits: int = MAX_RECOVERABLE_COMMITS
    resize_settle_ms: int = RESIZE_SETTLE_MS

    def __post_init__(self) -> None:
        if not isinstance(self.backend_version, str) or not self.backend_version:
            raise ValueError("backend_version must be a non-empty string")
        if not isinstance(self.initial_size, Size):
            raise TypeError("initial_size must be a Size")
        if self.color_level_override is not None and not isinstance(
            self.color_level_override,
            ColorLevel,
        ):
            raise TypeError("color_level_override must be a ColorLevel or None")
        if not isinstance(self.normalizer, NormalizerConfig):
            raise TypeError("normalizer must be a NormalizerConfig")
        for name, value in (
            ("input_chunk_bytes", self.input_chunk_bytes),
            ("max_pending_events", self.max_pending_events),
            ("max_transaction_bytes", self.max_transaction_bytes),
            ("max_title_bytes", self.max_title_bytes),
            ("max_recoverable_commits", self.max_recoverable_commits),
            ("resize_settle_ms", self.resize_settle_ms),
        ):
            if type(value) is not int or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        if self.environment is not None and (
            not isinstance(self.environment, Mapping)
            or any(
                not isinstance(key, str) or not isinstance(value, str)
                for key, value in self.environment.items()
            )
        ):
            raise TypeError("environment must map strings to strings or be None")


def _legacy_color_override(requested: ColorLevel | None) -> ColorLevel | None:
    if requested in (ColorLevel.COLORS_256, ColorLevel.TRUECOLOR):
        return ColorLevel.COLORS_16
    return requested


def _color_index(color: Color | None, fallback: int) -> int:
    if color is None or color.kind is ColorKind.DEFAULT:
        return fallback
    reduced = degrade_color(color, ColorLevel.COLORS_16)
    return reduced.index if reduced.kind is ColorKind.NAMED else fallback


def _legacy_scalar(value: str) -> bool:
    if len(value) != 1:
        return False
    code_point = ord(value)
    return (
        code_point >= 0x20
        and code_point != 0x7F
        and code_point <= 0xFFFF
        and not 0xD800 <= code_point <= 0xDFFF
    )


def _truncate_utf8(value: str, limit: int) -> str:
    encoded = value.encode("utf-8")
    return value if len(encoded) <= limit else encoded[:limit].decode("utf-8", "ignore")


def _saturating_add(left: int, right: int) -> int:
    return min(_MAX_U64, left + right)


class LegacyWindowsConsoleBackend(Backend):
    """Bounded full-frame renderer for the non-VT Windows Console tier."""

    def __init__(
        self,
        transport: LegacyConsoleTransport,
        config: LegacyWindowsConsoleConfig | None = None,
        *,
        clock: Clock | None = None,
        seq_source: Callable[[], int] | None = None,
    ) -> None:
        if transport is None:
            raise TypeError("legacy Console transport must not be None")
        self._transport = transport
        self._config = config or LegacyWindowsConsoleConfig()
        self._clock = clock or SystemClock()
        self._local_sequence = 0
        self._emitter = EventEmitter(
            seq_source or self._next_sequence,
            self._clock,
            "backend:windows-console-legacy",
        )
        self._normalizer = InputNormalizer(
            self._clock,
            self._emitter,
            self._config.normalizer,
        )
        self._size = self._config.initial_size
        self._profile: CapabilityProfile | None = None
        self._default_foreground = 7
        self._default_background = 0
        self._committed: list[LegacyConsoleCell] = []
        self._staged: list[LegacyConsoleCell] | None = None
        self._staged_cursor: Cursor | None = None
        self._requested_title: str | None = None
        self._title_dirty = False
        self._input_modes = InputModes()
        self._events: deque[Event] = deque()
        self._resize_deadline_ms: int | None = None
        self._end_of_input_seen = False
        self._shutdown_requested = False
        self._full_damage_requested = False
        self._initialized = False
        self._shutdown = False
        self._in_transaction = False
        self._consecutive_commit_failures = 0
        self._commits_attempted = 0
        self._commits_succeeded = 0
        self._titles_dropped = 0
        self._hyperlinks_dropped = 0
        self._glyphs_replaced = 0
        self._input_events_dropped = 0
        self._cleanup_errors = 0

    def _next_sequence(self) -> int:
        self._local_sequence += 1
        return self._local_sequence

    def _environment(self) -> dict[str, str]:
        return dict(
            self._config.environment
            if self._config.environment is not None
            else os.environ
        )

    @staticmethod
    def _platform_hints() -> TerminfoHints:
        return TerminfoHints(
            available=True,
            colors=16,
            truecolor=False,
            cursor_control=True,
            cursor_shape=False,
            bold=True,
            dim=False,
            italic=False,
            underline=False,
            reverse=True,
            blink=False,
            strike=False,
            title=True,
            mouse=True,
            mouse_mode=MouseMode.SGR_1006,
            focus_events=False,
            bracketed_paste=False,
            keyboard_protocol=KeyboardProtocol.LEGACY,
            hyperlinks=False,
            synchronized_output=False,
            utf8=False,
            emoji_wide=False,
        )

    def _reset_buffers(self, size: Size) -> None:
        if size.width <= 0 or size.height <= 0:
            raise BackendError(
                BackendErrorKind.FATAL,
                "size",
                "Windows Console reported an impossible size",
            )
        count = size.width * size.height
        if count > self._config.max_transaction_bytes // _LEGACY_CELL_BYTES:
            raise BackendError(
                BackendErrorKind.FATAL,
                "size",
                "Windows Console frame exceeds transaction bound",
            )
        blank = LegacyConsoleCell(
            " ",
            self._default_foreground,
            self._default_background,
        )
        try:
            self._committed = [blank] * count
        except MemoryError as error:
            raise BackendError(
                BackendErrorKind.FATAL,
                "size",
                "Windows Console frame allocation failed",
            ) from error
        self._staged = None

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
            self._default_foreground = self._transport.default_foreground
            self._default_background = self._transport.default_background
            if not (
                0 <= self._default_foreground <= _MAX_COLOR_INDEX
                and 0 <= self._default_background <= _MAX_COLOR_INDEX
            ):
                raise BackendError(
                    BackendErrorKind.FATAL,
                    "initialize",
                    "legacy Console default color is invalid",
                )
            size = self._transport.query_size()
            options = DiscoveryOptions(
                color_level_override=_legacy_color_override(
                    self._config.color_level_override
                ),
                probe_results=ActiveProbeResults(),
                enable_active_probes=False,
                enable_probe_cache=False,
            )
            profile = discover_profile(
                environment=environment,
                terminfo=self._platform_hints(),
                probes=ActiveProbeResults(),
                size=size,
                backend_name="windows-console-legacy",
                backend_version=self._config.backend_version,
                platform_source="windows-console",
                terminal_cache_key="windows-console-legacy",
                options=options,
            )
            if environment.get("TERM") == "dumb" or not profile.output.cursor_control:
                raise BackendError(
                    BackendErrorKind.FATAL,
                    "initialize",
                    "interactive mode requires cursor addressing",
                )
            profile = replace(
                profile,
                color=replace(
                    profile.color,
                    level=(
                        profile.color.level
                        if profile.color.level
                        in (
                            ColorLevel.MONO,
                            ColorLevel.COLORS_8,
                            ColorLevel.COLORS_16,
                        )
                        else ColorLevel.COLORS_16
                    ),
                ),
                attributes=AttributeCapabilities(
                    bold=True,
                    dim=False,
                    italic=False,
                    underline=False,
                    reverse=True,
                    blink=False,
                    strike=False,
                ),
                unicode=UnicodeCapabilities(
                    utf8=False,
                    emoji_wide=False,
                    ambiguous_width=profile.unicode.ambiguous_width,
                ),
                input=InputCapabilities(
                    mouse=MouseMode.SGR_1006,
                    focus_events=False,
                    bracketed_paste=False,
                    keyboard_protocol=KeyboardProtocol.LEGACY,
                ),
                output=OutputCapabilities(
                    cursor_control=True,
                    cursor_shape=False,
                    title=True,
                    hyperlinks=False,
                    clipboard=ClipboardMode.NONE,
                    synchronized_output=False,
                ),
            )
            self._reset_buffers(size)
            self._profile = profile
            self._size = size
            self._initialized = True
            return profile
        except BaseException as error:
            if self._transport.acquired:
                self._restore_and_release()
            self._shutdown = True
            if isinstance(error, (BackendError, TypeError, ValueError)):
                raise
            raise BackendError(
                BackendErrorKind.FATAL,
                "initialize",
                f"legacy Console acquisition failed: {type(error).__name__}",
            ) from error

    def _restore_and_release(self) -> None:
        try:
            self._transport.restore_input()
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
        self._staged = None
        if self._transport.acquired:
            self._restore_and_release()
        self._input_modes = InputModes()
        self._initialized = False
        self._shutdown = True

    def _require_initialized(self, operation: str) -> CapabilityProfile:
        if not self._initialized or self._shutdown or self._profile is None:
            raise BackendError(
                BackendErrorKind.FATAL,
                operation,
                "legacy Windows Console backend is not initialized",
            )
        return self._profile

    def _require_transaction(
        self, operation: str
    ) -> tuple[CapabilityProfile, list[LegacyConsoleCell]]:
        profile = self._require_initialized(operation)
        if not self._in_transaction or self._staged is None:
            raise BackendError(
                BackendErrorKind.FATAL,
                operation,
                "called outside a begin_transaction()/commit() pair",
            )
        return profile, self._staged

    @property
    def size(self) -> Size:
        return self._profile.size if self._profile is not None else self._size

    @property
    def capabilities(self) -> CapabilityProfile:
        return self._require_initialized("capabilities")

    def _make_cell(self, grapheme: str, original: Style) -> LegacyConsoleCell:
        if _legacy_scalar(grapheme):
            glyph = grapheme
        else:
            glyph = "\ufffd"
            self._glyphs_replaced = _saturating_add(self._glyphs_replaced, 1)
        style = degrade_style(original, ColorLevel.COLORS_16)
        foreground = _color_index(style.fg, self._default_foreground)
        background = _color_index(style.bg, self._default_background)
        if style.attrs & Attr.BOLD:
            foreground |= 8
        if style.attrs & Attr.REVERSE:
            foreground, background = background, foreground
        return LegacyConsoleCell(glyph, foreground, background)

    def _make_blank(self, style: Style) -> LegacyConsoleCell:
        return self._make_cell(" ", style)

    def begin_transaction(self) -> None:
        self._require_initialized("begin_transaction")
        if self._in_transaction:
            raise BackendError(
                BackendErrorKind.FATAL,
                "begin_transaction",
                "nested output transactions are forbidden",
            )
        try:
            self._staged = self._committed.copy()
        except MemoryError as error:
            raise BackendError(
                BackendErrorKind.FATAL,
                "begin_transaction",
                "legacy Console transaction allocation failed",
            ) from error
        self._staged_cursor = None
        self._in_transaction = True

    def write_run(self, at: Point, style: Style, cells: Sequence[Cell]) -> None:
        profile, staged = self._require_transaction("write_run")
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
        width = profile.size.width
        for index, cell in enumerate(copied):
            if cell.continuation:
                continue
            column = at.x + index
            fits = 0 <= column < width and (cell.width != 2 or column + 1 < width)
            if not fits:
                continue
            if cell.link is not None:
                self._hyperlinks_dropped = _saturating_add(
                    self._hyperlinks_dropped,
                    1,
                )
            offset = at.y * width + column
            staged[offset] = self._make_cell(cell.grapheme, style)
            if cell.width == 2:
                staged[offset + 1] = self._make_blank(style)

    def clear_region(self, rect: Rect, style: Style) -> None:
        profile, staged = self._require_transaction("clear_region")
        if not isinstance(rect, Rect) or not isinstance(style, Style):
            raise TypeError("clear_region requires Rect and Style values")
        clip = rect.intersection(Rect(Point(), profile.size))
        blank = self._make_blank(style)
        width = profile.size.width
        for y in range(clip.top, clip.bottom):
            for x in range(clip.left, clip.right):
                staged[y * width + x] = blank

    def set_cursor(self, cursor: Cursor) -> None:
        self._require_transaction("set_cursor")
        if not isinstance(cursor, Cursor):
            raise TypeError("cursor must be a Cursor")
        self._staged_cursor = cursor

    def hide_cursor(self) -> None:
        self._require_transaction("hide_cursor")
        self._staged_cursor = None

    def _note_recoverable_commit_failure(self) -> None:
        self._full_damage_requested = True
        self._consecutive_commit_failures += 1
        if self._consecutive_commit_failures >= self._config.max_recoverable_commits:
            raise BackendError(
                BackendErrorKind.FATAL,
                "commit",
                "repeated output failure for backend windows-console-legacy",
            )

    def commit(self) -> bool:
        profile, staged = self._require_transaction("commit")
        self._in_transaction = False
        self._commits_attempted = _saturating_add(self._commits_attempted, 1)
        bounds = Rect(Point(), profile.size)
        cursor = (
            self._staged_cursor
            if self._staged_cursor is not None
            and self._staged_cursor.visible
            and bounds.contains_point(self._staged_cursor.at)
            else None
        )
        title = self._requested_title if self._title_dirty else None
        try:
            succeeded = self._transport.write_frame(
                profile.size,
                staged,
                cursor,
                title,
            )
        except BaseException:
            self._consecutive_commit_failures = 0
            self._staged = None
            raise
        if type(succeeded) is not bool:
            self._staged = None
            raise BackendError(
                BackendErrorKind.FATAL,
                "commit",
                "legacy Console transport returned a non-boolean result",
            )
        if not succeeded:
            self._staged = None
            self._note_recoverable_commit_failure()
            return False
        self._committed = staged
        self._staged = None
        self._staged_cursor = None
        self._consecutive_commit_failures = 0
        self._commits_succeeded = _saturating_add(self._commits_succeeded, 1)
        if title is not None:
            self._title_dirty = False
        return True

    def set_title(self, title: str) -> None:
        profile = self._require_initialized("set_title")
        if not isinstance(title, str):
            raise TypeError("title must be a string")
        if not profile.output.title:
            self._titles_dropped = _saturating_add(self._titles_dropped, 1)
            return
        safe = sanitize(title).replace("\n", " ")
        self._requested_title = _truncate_utf8(safe, self._config.max_title_bytes)
        self._title_dirty = True

    def set_input_modes(self, requested: InputModes) -> InputModes:
        profile = self._require_initialized("set_input_modes")
        if not isinstance(requested, InputModes):
            raise TypeError("requested input modes must be InputModes")
        mouse = MouseMode.NONE
        if (
            requested.mouse is not MouseMode.NONE
            and profile.input.mouse is not MouseMode.NONE
        ):
            mouse = profile.input.mouse
        self._input_modes = InputModes(
            bracketed_paste=False,
            focus_events=False,
            mouse=mouse,
            keyboard_enhancement=False,
        )
        self._transport.input_modes_changed(False, mouse)
        return self._input_modes

    def _enqueue(self, events: Sequence[Event]) -> None:
        for event in events:
            if len(self._events) >= self._config.max_pending_events:
                self._input_events_dropped = _saturating_add(
                    self._input_events_dropped,
                    1,
                )
                continue
            self._events.append(event)

    def _enqueue_priority(self, event: Event) -> None:
        if len(self._events) >= self._config.max_pending_events:
            self._events.pop()
            self._input_events_dropped = _saturating_add(
                self._input_events_dropped,
                1,
            )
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
        old_size = profile.size
        if new_size == old_size:
            return
        self._reset_buffers(new_size)
        self._profile = replace(profile, size=new_size)
        self._size = new_size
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
        self._settle_resize()
        self._enqueue(self._normalizer.poll_timeouts().events)
        if self._end_of_input_seen or self._events:
            return
        result = self._transport.read(self._config.input_chunk_bytes)
        if not isinstance(result, ReadResult):
            raise BackendError(
                BackendErrorKind.FATAL,
                "read",
                "legacy Console transport returned an invalid read result",
            )
        if result.status is ReadStatus.DATA:
            if len(result.data) > self._config.input_chunk_bytes:
                raise BackendError(
                    BackendErrorKind.FATAL,
                    "read",
                    "legacy Console transport exceeded its input chunk bound",
                )
            self._enqueue(self._normalizer.feed(result.data).events)
        elif result.status is ReadStatus.END_OF_INPUT:
            self._end_of_input_seen = True
            ended = self._normalizer.end_of_input()
            self._enqueue(ended.events)
            self._shutdown_requested = ended.shutdown_requested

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
        deadlines = tuple(
            deadline
            for deadline in (
                self._resize_deadline_ms,
                self._normalizer.esc_deadline_ms,
            )
            if deadline is not None
        )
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
        ready = await asyncio.to_thread(self._transport.wait_for_activity, bounded)
        self._pump_input()
        return ready or bool(self._events) or self._shutdown_requested

    def take_shutdown_request(self) -> bool:
        selected = self._shutdown_requested
        self._shutdown_requested = False
        return selected

    @property
    def full_damage_requested(self) -> bool:
        return self._full_damage_requested

    def take_full_damage_request(self) -> bool:
        selected = self._full_damage_requested
        self._full_damage_requested = False
        return selected

    @property
    def initialized(self) -> bool:
        return self._initialized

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
    def glyphs_replaced(self) -> int:
        return self._glyphs_replaced

    @property
    def input_events_dropped(self) -> int:
        return self._input_events_dropped

    @property
    def input_bytes_dropped(self) -> int:
        return self._transport.input_bytes_dropped

    @property
    def cleanup_errors(self) -> int:
        return _saturating_add(self._cleanup_errors, self._transport.cleanup_errors)


class _WindowsLegacyConsoleTransport:
    def __init__(self, api: WindowsLegacyConsoleApi) -> None:
        self._api = api
        self._input = _WindowsConsoleInput(api)
        self._input_handle: object | None = None
        self._original_output: object | None = None
        self._alternate_output: object | None = None
        self._saved_title = ""
        self._title_saved = False
        self._alternate_active = False
        self._reserved = False
        self._acquired = False
        self._default_foreground = 7
        self._default_background = 0
        self._cleanup_errors = 0

    @property
    def acquired(self) -> bool:
        return self._acquired

    @property
    def default_foreground(self) -> int:
        return self._default_foreground

    @property
    def default_background(self) -> int:
        return self._default_background

    @property
    def input_bytes_dropped(self) -> int:
        return self._input.input_bytes_dropped

    @property
    def cleanup_errors(self) -> int:
        return _saturating_add(self._cleanup_errors, self._input.cleanup_errors)

    def _require(self, operation: str) -> tuple[object, object, object]:
        if (
            not self._acquired
            or self._input_handle is None
            or self._original_output is None
            or self._alternate_output is None
        ):
            raise BackendError(
                BackendErrorKind.FATAL,
                operation,
                "legacy Windows Console transport is not acquired",
            )
        return self._input_handle, self._original_output, self._alternate_output

    def acquire(self) -> None:
        if self._acquired:
            return
        try:
            handles = self._api.standard_handles()
            self._api.get_console_mode(handles.input)
            self._api.get_console_mode(handles.output)
            initial_info = self._api.screen_info(handles.output)
            foreground, background = self._api.legacy_default_colors(handles.output)
        except WindowsApiError as error:
            raise BackendError(
                BackendErrorKind.FATAL,
                "initialize",
                "standard input and output must be Windows Console handles",
            ) from error
        self._input_handle = handles.input
        self._original_output = handles.output
        self._default_foreground = foreground
        self._default_background = background
        _reserve_console()
        self._reserved = True
        try:
            self._saved_title = self._api.get_console_title()
            self._title_saved = True
            self._alternate_output = self._api.create_legacy_screen_buffer(
                Size(initial_info.width, initial_info.height),
                foreground,
                background,
            )
            self._api.set_active_screen_buffer(self._alternate_output)
            self._alternate_active = True
            self._input.acquire(
                self._input_handle,
                self._alternate_output,
                virtual_terminal=False,
            )
            self._acquired = True
        except BaseException:
            self._rollback_all()
            raise

    def restore_input(self) -> None:
        self._input.restore()

    def _cleanup(self, action: Callable[[], None]) -> None:
        try:
            action()
        except WindowsApiError:
            self._cleanup_errors = _saturating_add(self._cleanup_errors, 1)

    def _rollback_all(self) -> None:
        self._input.release()
        if self._alternate_active and self._original_output is not None:
            self._cleanup(
                lambda: self._api.set_active_screen_buffer(self._original_output)
            )
            self._alternate_active = False
        if self._title_saved:
            self._cleanup(lambda: self._api.set_console_title(self._saved_title))
            self._title_saved = False
            self._saved_title = ""
        if self._alternate_output is not None:
            selected = self._alternate_output
            self._cleanup(lambda: self._api.close_handle(selected))
            self._alternate_output = None
        self._acquired = False
        self._input_handle = None
        self._original_output = None
        if self._reserved:
            _release_console()
            self._reserved = False

    def release(self) -> None:
        self._rollback_all()

    def query_size(self) -> Size:
        _input, _original, alternate = self._require("size")
        try:
            info = self._api.screen_info(alternate)
        except WindowsApiError as error:
            raise _backend_error("size", error) from error
        return Size(info.width, info.height)

    def read(self, max_bytes: int) -> ReadResult:
        self._require("read")
        return self._input.read(max_bytes)

    def wait_for_activity(self, timeout_ms: int) -> bool:
        self._require("wait_for_event")
        return self._input.wait(timeout_ms, include_resize=True)

    def consume_resize_notification(self) -> bool:
        self._require("resize")
        return self._input.consume_resize_notification()

    def consume_control_notification(self) -> TerminalControl:
        self._require("control signal")
        return self._input.consume_control_notification()

    def input_modes_changed(self, focus_events: bool, mouse: MouseMode) -> None:
        self._input.input_modes_changed(focus_events, mouse)

    def write_frame(
        self,
        size: Size,
        cells: Sequence[LegacyConsoleCell],
        cursor: Cursor | None,
        title: str | None,
    ) -> bool:
        _input, _original, alternate = self._require("commit")
        if len(cells) != size.width * size.height:
            raise BackendError(
                BackendErrorKind.FATAL,
                "commit",
                "legacy Console frame shape is invalid",
            )
        try:
            return self._api.write_legacy_frame(
                alternate,
                size,
                cells,
                cursor,
                title,
            )
        except WindowsApiError as error:
            raise _backend_error("commit", error) from error


def _make_windows_legacy_transport(
    api: WindowsLegacyConsoleApi,
) -> _WindowsLegacyConsoleTransport:
    return _WindowsLegacyConsoleTransport(api)


def make_windows_legacy_transport() -> LegacyConsoleTransport:
    """Create the inert native alternate-buffer transport on Windows."""

    if os.name != "nt":
        raise BackendError(
            BackendErrorKind.FATAL,
            "initialize",
            "legacy Windows Console transport is available only on Windows",
        )
    from ._win32_console import make_native_console_api

    return _WindowsLegacyConsoleTransport(make_native_console_api())


def make_windows_legacy_backend(
    config: LegacyWindowsConsoleConfig | None = None,
    *,
    clock: Clock | None = None,
    seq_source: Callable[[], int] | None = None,
) -> LegacyWindowsConsoleBackend:
    """Create an inert semantic fallback Backend for the Windows Console."""

    return LegacyWindowsConsoleBackend(
        make_windows_legacy_transport(),
        config,
        clock=clock,
        seq_source=seq_source,
    )


__all__ = [
    "LegacyConsoleCell",
    "LegacyConsoleTransport",
    "LegacyWindowsConsoleBackend",
    "LegacyWindowsConsoleConfig",
    "make_windows_legacy_backend",
    "make_windows_legacy_transport",
]
