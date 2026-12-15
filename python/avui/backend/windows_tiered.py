"""Strict typed selection between Windows terminal tiers (AVUI-BCK-014)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from enum import Enum

from avui.core import Point, Rect, Size
from avui.render import Cell, Cursor, Style
from avui.runtime.event import Event

from .base import Backend, BackendError, BackendErrorKind, InputModes
from .capabilities import CapabilityProfile


class WindowsVtUnavailableError(BackendError):
    """The Console is valid, but its VT mode cannot be enabled."""

    def __init__(self, detail: str) -> None:
        if not isinstance(detail, str) or not detail:
            raise ValueError("Windows VT unavailability detail must be non-empty")
        super().__init__(BackendErrorKind.FATAL, "initialize", detail)


class WindowsTerminalTier(str, Enum):
    UNSELECTED = "unselected"
    VT = "vt"
    LEGACY = "legacy"


class TieredWindowsBackend(Backend):
    """Delegate to VT unless and only unless VT is typed unavailable."""

    def __init__(
        self,
        preferred_vt: Callable[[], Backend],
        legacy: Callable[[], Backend],
    ) -> None:
        if not callable(preferred_vt) or not callable(legacy):
            raise TypeError("both Windows terminal factories must be callable")
        self._preferred_vt = preferred_vt
        self._legacy = legacy
        self._active: Backend | None = None
        self._tier = WindowsTerminalTier.UNSELECTED
        self._shutdown = False

    @property
    def selected_tier(self) -> WindowsTerminalTier:
        return self._tier

    def initialize(self) -> CapabilityProfile:
        if self._active is not None:
            return self._active.capabilities
        self._shutdown = False

        preferred = self._make(self._preferred_vt, "preferred Windows VT")
        try:
            profile = preferred.initialize()
        except WindowsVtUnavailableError:
            self._cleanup_failed(preferred)
        except BaseException:
            self._cleanup_failed(preferred)
            raise
        else:
            self._active = preferred
            self._tier = WindowsTerminalTier.VT
            return profile

        fallback = self._make(self._legacy, "legacy Windows Console")
        try:
            profile = fallback.initialize()
        except BaseException:
            self._cleanup_failed(fallback)
            raise
        self._active = fallback
        self._tier = WindowsTerminalTier.LEGACY
        return profile

    @staticmethod
    def _make(factory: Callable[[], Backend], name: str) -> Backend:
        selected = factory()
        if not isinstance(selected, Backend):
            raise BackendError(
                BackendErrorKind.FATAL,
                "initialize",
                f"{name} factory returned a non-Backend value",
            )
        return selected

    @staticmethod
    def _cleanup_failed(backend: Backend) -> None:
        try:
            backend.shutdown()
        except BaseException:
            return

    def shutdown(self) -> None:
        if self._shutdown:
            return
        if self._active is not None:
            self._active.shutdown()
            self._active = None
        self._tier = WindowsTerminalTier.UNSELECTED
        self._shutdown = True

    def _selected(self, operation: str) -> Backend:
        if self._active is None or self._shutdown:
            raise BackendError(
                BackendErrorKind.FATAL,
                operation,
                "Windows terminal tier is not initialized",
            )
        return self._active

    @property
    def size(self) -> Size:
        return self._selected("size").size

    def poll_event(self) -> Event | None:
        return self._selected("poll_event").poll_event()

    @property
    def pending_events(self) -> int:
        return self._selected("pending_events").pending_events

    def wait_for_event(self, timeout_ms: int) -> bool:
        return self._selected("wait_for_event").wait_for_event(timeout_ms)

    async def wait_for_event_async(self, timeout_ms: int) -> bool:
        return await self._selected("wait_for_event_async").wait_for_event_async(
            timeout_ms
        )

    @property
    def full_damage_requested(self) -> bool:
        return self._selected("full_damage_requested").full_damage_requested

    def take_full_damage_request(self) -> bool:
        return self._selected("take_full_damage_request").take_full_damage_request()

    def set_theme_epoch(self, epoch: int) -> None:
        self._selected("set_theme_epoch").set_theme_epoch(epoch)

    def take_shutdown_request(self) -> bool:
        return self._selected("take_shutdown_request").take_shutdown_request()

    def begin_transaction(self) -> None:
        self._selected("begin_transaction").begin_transaction()

    def write_run(self, at: Point, style: Style, cells: Sequence[Cell]) -> None:
        self._selected("write_run").write_run(at, style, cells)

    def clear_region(self, rect: Rect, style: Style) -> None:
        self._selected("clear_region").clear_region(rect, style)

    def set_cursor(self, cursor: Cursor) -> None:
        self._selected("set_cursor").set_cursor(cursor)

    def hide_cursor(self) -> None:
        self._selected("hide_cursor").hide_cursor()

    def commit(self) -> bool:
        return self._selected("commit").commit()

    def set_title(self, title: str) -> None:
        self._selected("set_title").set_title(title)

    def set_input_modes(self, requested: InputModes) -> InputModes:
        return self._selected("set_input_modes").set_input_modes(requested)

    def write_clipboard(self, text: str) -> bool:
        return self._selected("write_clipboard").write_clipboard(text)

    @property
    def capabilities(self) -> CapabilityProfile:
        return self._selected("capabilities").capabilities


__all__ = [
    "TieredWindowsBackend",
    "WindowsTerminalTier",
    "WindowsVtUnavailableError",
]
