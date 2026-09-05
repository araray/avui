"""Structured cancellation-scope tree (AVUI-RUN-035/036)."""

from __future__ import annotations

from collections.abc import Callable
from enum import Enum

from avui.errors import LifecycleError


class ScopeKind(str, Enum):
    APPLICATION = "application"
    VIEW = "view"
    WIDGET = "widget"
    PROVIDER = "provider"
    COMMAND = "command"
    BINDING = "binding"


class ScopeCleanupError(LifecycleError):
    def __init__(self, errors: tuple[BaseException, ...]) -> None:
        super().__init__(f"{len(errors)} scope cleanup callback(s) failed")
        self.errors = errors


class Scope:
    """Own nested artifacts and unwind them child-first, exactly once."""

    NO_DEADLINE = -1

    def __init__(
        self,
        kind: ScopeKind,
        name: str,
        parent: Scope | None = None,
    ) -> None:
        if not isinstance(kind, ScopeKind):
            raise TypeError("scope kind must be a ScopeKind")
        if not isinstance(name, str):
            raise TypeError("scope name must be a string")
        if parent is not None and not isinstance(parent, Scope):
            raise TypeError("scope parent must be a Scope or None")
        self._kind = kind
        self._name = name
        self._parent = parent
        self._children: list[Scope] = []
        self._cleanups: list[tuple[int, Callable[[], None]]] = []
        self._next_cleanup_id = 0
        self._cancel_callbacks: list[tuple[int, Callable[[], None]]] = []
        self._next_cancel_callback_id = 0
        self._cancel_requested = False
        self._tearing_down = False
        self._torn_down = False

    @property
    def kind(self) -> ScopeKind:
        return self._kind

    @property
    def name(self) -> str:
        return self._name

    @property
    def parent(self) -> Scope | None:
        return self._parent

    @property
    def child_count(self) -> int:
        return len(self._children)

    @property
    def children(self) -> tuple["Scope", ...]:
        """The live child scopes, in creation order (read-only view)."""
        return tuple(self._children)

    def create_child(self, kind: ScopeKind, name: str) -> Scope:
        if self._tearing_down or self._torn_down:
            raise RuntimeError("cannot create a child under a closing scope")
        child = Scope(kind, name, self)
        self._children.append(child)
        if self._cancel_requested:
            child.cancel()
        return child

    def cancel(self) -> None:
        if self._cancel_requested:
            return
        self._cancel_requested = True
        for child in self._children:
            child.cancel()
        for _identifier, callback in tuple(self._cancel_callbacks):
            callback()

    @property
    def cancel_requested(self) -> bool:
        return self._cancel_requested

    def on_cancel(self, callback: Callable[[], None]) -> int:
        if not callable(callback):
            raise TypeError("scope cancellation callback must be callable")
        if self._tearing_down or self._torn_down:
            raise RuntimeError("cannot register cancellation on a closing scope")
        self._next_cancel_callback_id += 1
        identifier = self._next_cancel_callback_id
        self._cancel_callbacks.append((identifier, callback))
        if self._cancel_requested:
            callback()
        return identifier

    def remove_cancel_callback(self, identifier: int) -> bool:
        if type(identifier) is not int or identifier <= 0:
            return False
        for index, (candidate, _callback) in enumerate(self._cancel_callbacks):
            if candidate == identifier:
                del self._cancel_callbacks[index]
                return True
        return False

    def on_cleanup(self, callback: Callable[[], None]) -> int:
        if not callable(callback):
            raise TypeError("scope cleanup must be callable")
        if self._tearing_down or self._torn_down:
            raise RuntimeError("cannot register cleanup on a closing scope")
        self._next_cleanup_id += 1
        self._cleanups.append((self._next_cleanup_id, callback))
        return self._next_cleanup_id

    def remove_cleanup(self, cleanup_id: int) -> bool:
        if self._tearing_down:
            raise RuntimeError("cannot remove cleanup from a closing scope")
        for index, (candidate, _callback) in enumerate(self._cleanups):
            if candidate == cleanup_id:
                del self._cleanups[index]
                return True
        return False

    def teardown(self, grace_deadline_ms: int = NO_DEADLINE) -> None:
        if type(grace_deadline_ms) is not int or grace_deadline_ms < self.NO_DEADLINE:
            raise ValueError("scope grace deadline must be -1 or non-negative")
        if self._tearing_down or self._torn_down:
            return
        self._tearing_down = True
        self.cancel()
        errors: list[BaseException] = []
        for child in self._children:
            try:
                child.teardown(grace_deadline_ms)
            except ScopeCleanupError as error:
                errors.extend(error.errors)
            except BaseException as error:
                errors.append(error)
        self._children.clear()
        for _cleanup_id, callback in reversed(self._cleanups):
            try:
                callback()
            except BaseException as error:
                errors.append(error)
        self._cleanups.clear()
        self._cancel_callbacks.clear()
        self._torn_down = True
        self._tearing_down = False
        if errors:
            raise ScopeCleanupError(tuple(errors))

    @property
    def torn_down(self) -> bool:
        return self._torn_down
