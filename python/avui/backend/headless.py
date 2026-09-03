"""Deterministic in-memory backend for AVUI/Python (AVUI-BCK-008)."""

from __future__ import annotations

from collections import deque
from copy import deepcopy
from dataclasses import dataclass, replace
from enum import Enum
from typing import TYPE_CHECKING, Sequence

from avui.core import Point, Rect, Size
from avui.errors import ArgumentError
from avui.render import (
    Canvas,
    Cell,
    Cursor,
    DiffRun,
    DisplayList,
    Style,
    diff_frames,
    display_list_from_canvas,
)
from .base import Backend, BackendError, BackendErrorKind, InputModes
from .capabilities import (
    BackendInfo,
    CapabilityProfile,
    KeyboardProtocol,
    MouseMode,
    OutputCapabilities,
    UnicodeCapabilities,
)

if TYPE_CHECKING:
    from avui.runtime.event import Event


@dataclass(frozen=True, slots=True)
class HeadlessConfig:
    size: Size = Size(80, 24)
    backend_version: str = "1.0"
    max_recorded_frames: int = 1024

    def __post_init__(self) -> None:
        if self.max_recorded_frames < 0:
            raise ArgumentError(
                "max_recorded_frames must be non-negative",
                parameter="max_recorded_frames",
                source="avui.backend.HeadlessConfig",
            )


class TrailingSpacePolicy(str, Enum):
    TRIM = "trim"
    PRESERVE = "preserve"


def _default_profile(config: HeadlessConfig) -> CapabilityProfile:
    return CapabilityProfile(
        backend=BackendInfo("headless", config.backend_version),
        size=config.size,
        unicode=UnicodeCapabilities(utf8=True, emoji_wide=True),
        output=OutputCapabilities(cursor_shape=True, title=True),
    )


class HeadlessBackend(Backend):
    """Transactional frame recorder with scripted input and failures."""

    def __init__(
        self,
        config: HeadlessConfig | None = None,
        profile: CapabilityProfile | None = None,
    ) -> None:
        self._config = config or HeadlessConfig()
        selected = profile or _default_profile(self._config)
        backend_version = selected.backend.version or self._config.backend_version
        self._profile = replace(
            selected,
            backend=BackendInfo("headless", backend_version),
            size=self._config.size,
        )
        self._initialized = False
        self._shutdown = False
        self._in_transaction = False
        self._input: deque[Event] = deque()
        self._shutdown_requested = False
        self._committed = Canvas(self._config.size)
        self._staged: Canvas | None = None
        self._staged_cursor: Cursor | None = None
        self._staged_cursor_visible = False
        self._staged_title: str | None = None
        self._title: str | None = None
        self._modes = InputModes()
        self._fail_recoverable = 0
        self._fail_fatal = False
        self._commits_attempted = 0
        self._commits_succeeded = 0
        self._titles_dropped = 0
        self._recorded: deque[DisplayList] = deque()
        self._recorded_dropped = 0

    def _require_initialized(self, operation: str) -> None:
        if not self._initialized or self._shutdown:
            raise BackendError(
                BackendErrorKind.FATAL,
                operation,
                "headless backend is not initialized",
            )

    def _require_transaction(self, operation: str) -> Canvas:
        self._require_initialized(operation)
        if not self._in_transaction or self._staged is None:
            raise BackendError(
                BackendErrorKind.FATAL,
                operation,
                "called outside a begin_transaction()/commit() pair",
            )
        return self._staged

    def initialize(self) -> CapabilityProfile:
        reacquiring = self._shutdown
        self._shutdown = False
        if reacquiring:
            self._input.clear()
            self._shutdown_requested = False
        self._initialized = True
        return self._profile

    def shutdown(self) -> None:
        self._shutdown = True
        self._initialized = False
        self._in_transaction = False
        self._staged = None

    @property
    def size(self) -> Size:
        return self._profile.size

    def poll_event(self) -> Event | None:
        self._require_initialized("poll_event")
        return self._input.popleft() if self._input else None

    @property
    def pending_events(self) -> int:
        return len(self._input)

    def wait_for_event(self, timeout_ms: int) -> bool:
        self._require_initialized("wait_for_event")
        if timeout_ms < 0:
            raise BackendError(
                BackendErrorKind.FATAL,
                "wait_for_event",
                "timeout must not be negative",
            )
        return bool(self._input) or self._shutdown_requested

    def take_shutdown_request(self) -> bool:
        requested = self._shutdown_requested
        self._shutdown_requested = False
        return requested

    def begin_transaction(self) -> None:
        self._require_initialized("begin_transaction")
        if self._in_transaction:
            raise BackendError(
                BackendErrorKind.FATAL,
                "begin_transaction",
                "nested output transactions are forbidden",
            )
        self._staged = self._committed.copy()
        self._staged_cursor = None
        self._staged_cursor_visible = False
        self._staged_title = None
        self._in_transaction = True

    def write_run(self, at: Point, style: Style, cells: Sequence[Cell]) -> None:
        staged = self._require_transaction("write_run")
        for offset, original in enumerate(cells):
            if original.continuation:
                continue
            point = Point(at.x + offset, at.y)
            if staged.in_bounds(point):
                staged.set_cell(point, replace(original, style=style))

    def clear_region(self, rect: Rect, style: Style) -> None:
        staged = self._require_transaction("clear_region")
        clip = rect.intersection(staged.bounds)
        for y in range(clip.top, clip.bottom):
            for x in range(clip.left, clip.right):
                staged.set_cell(Point(x, y), Cell.blank(style))

    def set_cursor(self, cursor: Cursor) -> None:
        self._require_transaction("set_cursor")
        self._staged_cursor = cursor
        self._staged_cursor_visible = cursor.visible

    def hide_cursor(self) -> None:
        self._require_transaction("hide_cursor")
        self._staged_cursor = None
        self._staged_cursor_visible = False

    def commit(self) -> bool:
        staged = self._require_transaction("commit")
        self._in_transaction = False
        self._commits_attempted += 1
        if self._fail_fatal:
            self._fail_fatal = False
            self._staged = None
            raise BackendError(
                BackendErrorKind.FATAL,
                "commit",
                "injected fatal terminal loss",
            )
        if self._fail_recoverable:
            self._fail_recoverable -= 1
            self._staged = None
            return False

        self._committed = staged
        self._staged = None
        self._commits_succeeded += 1
        if self._staged_title is not None:
            self._title = self._staged_title
        snapshot = replace(
            display_list_from_canvas(self._committed),
            seq=self._commits_succeeded,
            cursor=(
                self._staged_cursor
                if self._staged_cursor_visible and self._staged_cursor is not None
                else None
            ),
            title=self._title,
        )
        self._recorded.append(snapshot)
        if len(self._recorded) > self._config.max_recorded_frames:
            self._recorded.popleft()
            self._recorded_dropped += 1
        return True

    def set_title(self, title: str) -> None:
        self._require_initialized("set_title")
        if not self._profile.output.title:
            self._titles_dropped += 1
            return
        if self._in_transaction:
            self._staged_title = title
        else:
            self._title = title

    def set_input_modes(self, requested: InputModes) -> InputModes:
        self._require_initialized("set_input_modes")
        input_caps = self._profile.input
        mouse = MouseMode.NONE
        if (
            requested.mouse is not MouseMode.NONE
            and input_caps.mouse is not MouseMode.NONE
        ):
            mouse = (
                requested.mouse
                if requested.mouse is input_caps.mouse
                else input_caps.mouse
            )
        self._modes = InputModes(
            requested.bracketed_paste and input_caps.bracketed_paste,
            requested.focus_events and input_caps.focus_events,
            mouse,
            requested.keyboard_enhancement
            and input_caps.keyboard_protocol is KeyboardProtocol.KITTY,
        )
        return self._modes

    @property
    def capabilities(self) -> CapabilityProfile:
        return self._profile

    def push_event(self, event: Event) -> None:
        from avui.runtime.event import Event

        if not isinstance(event, Event):
            raise ArgumentError(
                "headless input requires an Event",
                parameter="event",
                source="avui.backend.HeadlessBackend.push_event",
            )
        self._input.append(Event.from_json(event.to_json()))

    def request_shutdown(self) -> None:
        self._shutdown_requested = True

    def resize(self, size: Size) -> None:
        self._profile = replace(self._profile, size=size)
        self._committed = Canvas(size)
        self._staged = None
        self._in_transaction = False

    def fail_next_commits(self, count: int) -> None:
        if count < 0:
            raise ArgumentError(
                "failure count must be non-negative",
                parameter="count",
                source="avui.backend.HeadlessBackend.fail_next_commits",
            )
        self._fail_recoverable += count

    def fail_next_commit_fatal(self) -> None:
        self._fail_fatal = True

    @property
    def committed_canvas(self) -> Canvas:
        return self._committed.copy()

    def plain_text(self, policy: TrailingSpacePolicy = TrailingSpacePolicy.TRIM) -> str:
        lines: list[str] = []
        for row in self._committed.rows():
            line = "".join(cell.grapheme for cell in row if not cell.continuation)
            lines.append(
                line.rstrip(" ") if policy is TrailingSpacePolicy.TRIM else line
            )
        return "\n".join(lines)

    def styled_runs(self) -> tuple[DiffRun, ...]:
        return diff_frames(Canvas(self.size), self._committed).runs

    def snapshot(self) -> DisplayList:
        return replace(
            display_list_from_canvas(self._committed),
            seq=self._commits_succeeded,
            title=self._title,
        )

    @property
    def recorded_frames(self) -> tuple[DisplayList, ...]:
        return deepcopy(tuple(self._recorded))

    @property
    def recorded_frames_dropped(self) -> int:
        return self._recorded_dropped

    @property
    def commits_attempted(self) -> int:
        return self._commits_attempted

    @property
    def commits_succeeded(self) -> int:
        return self._commits_succeeded

    @property
    def initialized(self) -> bool:
        return self._initialized

    @property
    def shutdown_called(self) -> bool:
        return self._shutdown

    @property
    def in_transaction(self) -> bool:
        return self._in_transaction

    @property
    def current_title(self) -> str | None:
        return self._title

    @property
    def titles_dropped(self) -> int:
        return self._titles_dropped

    @property
    def input_modes(self) -> InputModes:
        return self._modes
