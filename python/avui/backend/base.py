"""Backend interface contract for AVUI/Python (AVUI-BCK-004/013)."""

from __future__ import annotations

from abc import ABC, abstractmethod
import asyncio
from dataclasses import dataclass
from enum import Enum
from functools import update_wrapper
from typing import TYPE_CHECKING, Any, Callable, Sequence, cast

from avui.core import Point, Rect, Size
from avui.errors import BackendError as StructuredBackendError
from avui.render import Cell, Cursor, Style

if TYPE_CHECKING:
    from avui.runtime.event import Event

from .capabilities import CapabilityProfile, MouseMode


class BackendErrorKind(str, Enum):
    RECOVERABLE = "recoverable"
    FATAL = "fatal"


class BackendError(StructuredBackendError):
    """Typed backend failure with safe operation context."""

    def __init__(self, kind: BackendErrorKind, operation: str, detail: str) -> None:
        super().__init__(
            f"{operation}: {detail}",
            code="io.backend_operation_failed",
            retry_safe=kind is BackendErrorKind.RECOVERABLE,
            context={"kind": kind.value, "operation": operation},
        )
        self.kind = kind
        self.operation = operation


@dataclass(frozen=True, slots=True)
class InputModes:
    bracketed_paste: bool = False
    focus_events: bool = False
    mouse: MouseMode = MouseMode.NONE
    keyboard_enhancement: bool = False


class Backend(ABC):
    _WRITER_OPERATIONS = frozenset(
        {
            "initialize",
            "shutdown",
            "set_theme_epoch",
            "begin_transaction",
            "write_run",
            "clear_region",
            "set_cursor",
            "hide_cursor",
            "commit",
            "set_title",
            "set_input_modes",
            "write_clipboard",
        }
    )

    def __init_subclass__(cls, **kwargs: object) -> None:
        """Install one shared writer assertion around concrete output calls."""

        super().__init_subclass__(**kwargs)
        for name in Backend._WRITER_OPERATIONS:
            implementation = cls.__dict__.get(name)
            if implementation is None or getattr(
                implementation, "_avui_writer_checked", False
            ):
                continue

            def checked(
                self: Backend,
                *args: object,
                __operation: str = name,
                __implementation: Callable[..., Any] = implementation,
                **call_kwargs: object,
            ) -> Any:
                self._assert_writer(f"backend.{__operation}")
                return __implementation(self, *args, **call_kwargs)

            wrapped = update_wrapper(
                cast(Any, checked),
                cast(Any, implementation),
            )
            setattr(wrapped, "_avui_writer_checked", True)
            setattr(cls, name, wrapped)

    @property
    def writer_guard(self) -> Callable[[str], None] | None:
        return getattr(self, "_avui_writer_guard", None)

    def set_writer_guard(self, guard: Callable[[str], None] | None) -> None:
        if guard is not None and not callable(guard):
            raise TypeError("backend writer guard must be callable or None")
        self._avui_writer_guard = guard

    def replace_writer_guard_if(
        self,
        expected: Callable[[str], None],
        replacement: Callable[[str], None] | None,
    ) -> bool:
        if not callable(expected):
            raise TypeError("expected backend writer guard must be callable")
        if replacement is not None and not callable(replacement):
            raise TypeError("replacement backend writer guard must be callable or None")
        if self.writer_guard is not expected:
            return False
        self.set_writer_guard(replacement)
        return True

    def _assert_writer(self, operation: str) -> None:
        guard = self.writer_guard
        if guard is not None:
            guard(operation)

    @abstractmethod
    def initialize(self) -> CapabilityProfile: ...

    @abstractmethod
    def shutdown(self) -> None:
        """Release terminal ownership; ``initialize`` may reacquire it."""

        ...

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

    async def wait_for_event_async(self, timeout_ms: int) -> bool:
        """Wait without blocking the asyncio UI-writer thread.

        Interactive backends may override this with a native reader callback.
        The bounded fallback polls immediately, yields to asyncio for the
        requested interval, and then polls once more on the owning thread.
        """

        if type(timeout_ms) is not int or timeout_ms < 0:
            raise ValueError("backend event timeout must be non-negative")
        if self.wait_for_event(0):
            return True
        if timeout_ms:
            await asyncio.sleep(timeout_ms / 1000)
        else:
            await asyncio.sleep(0)
        return self.wait_for_event(0)

    @property
    def full_damage_requested(self) -> bool:
        """Whether backend-local cache invalidation requires a full repaint."""

        return False

    def take_full_damage_request(self) -> bool:
        """Consume a backend-local full-repaint request."""

        return False

    def set_theme_epoch(self, epoch: int) -> None:
        """Notify backend-local style caches about an atomic theme change."""

        self._assert_writer("backend.set_theme_epoch")
        if type(epoch) is not int or epoch < 0:
            raise ValueError("backend theme epoch must be non-negative")

    @abstractmethod
    def take_shutdown_request(self) -> bool: ...

    @abstractmethod
    def begin_transaction(self) -> None: ...

    @abstractmethod
    def write_run(self, at: Point, style: Style, cells: Sequence[Cell]) -> None: ...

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

    def write_clipboard(self, text: str) -> bool:
        """Bounded clipboard write; False (counted by the backend) when
        the profile does not advertise output.clipboard (BCK-020)."""

        self._assert_writer("backend.write_clipboard")
        if not isinstance(text, str):
            raise TypeError("clipboard text must be a string")
        return False

    @property
    @abstractmethod
    def capabilities(self) -> CapabilityProfile: ...
