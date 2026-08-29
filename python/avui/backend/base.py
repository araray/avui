"""Backend interface contract for AVUI/Python (AVUI-BCK-004/013)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum
from typing import Sequence

from avui.core import Point, Rect, Size
from avui.render import Cell, Cursor, Style
from avui.runtime import Event

from .capabilities import CapabilityProfile, MouseMode


class BackendErrorKind(str, Enum):
    RECOVERABLE = "recoverable"
    FATAL = "fatal"


class BackendError(RuntimeError):
    """Typed backend failure with safe operation context."""

    def __init__(
        self, kind: BackendErrorKind, operation: str, detail: str
    ) -> None:
        super().__init__(f"{operation}: {detail}")
        self.kind = kind
        self.operation = operation


@dataclass(frozen=True, slots=True)
class InputModes:
    bracketed_paste: bool = False
    focus_events: bool = False
    mouse: MouseMode = MouseMode.NONE
    keyboard_enhancement: bool = False


class Backend(ABC):
    @abstractmethod
    def initialize(self) -> CapabilityProfile: ...

    @abstractmethod
    def shutdown(self) -> None: ...

    @property
    @abstractmethod
    def size(self) -> Size: ...

    @abstractmethod
    def poll_event(self) -> Event | None: ...

    @property
    @abstractmethod
    def pending_events(self) -> int: ...

    @abstractmethod
    def wait_for_event(self, timeout_ms: int) -> bool: ...

    @abstractmethod
    def take_shutdown_request(self) -> bool: ...

    @abstractmethod
    def begin_transaction(self) -> None: ...

    @abstractmethod
    def write_run(
        self, at: Point, style: Style, cells: Sequence[Cell]
    ) -> None: ...

    @abstractmethod
    def clear_region(self, rect: Rect, style: Style) -> None: ...

    @abstractmethod
    def set_cursor(self, cursor: Cursor) -> None: ...

    @abstractmethod
    def hide_cursor(self) -> None: ...

    @abstractmethod
    def commit(self) -> bool: ...

    @abstractmethod
    def set_title(self, title: str) -> None: ...

    @abstractmethod
    def set_input_modes(self, requested: InputModes) -> InputModes: ...

    @property
    @abstractmethod
    def capabilities(self) -> CapabilityProfile: ...
