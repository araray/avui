"""Configurable staged interrupt policy (AVUI-RUN-032, AVUI-AGT-016/017)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from threading import RLock
import weakref

from .application import Application
from .scope import Scope


@dataclass(frozen=True, slots=True)
class InterruptPolicyConfig:
    enabled: bool = True
    double_press_window_ms: int = 1000
    idle_hint: str = (
        "nothing to interrupt; press again within 1 s to force-quit"
    )
    confirmation_prompt: str = (
        "Force-quit AVUI? The current session will be shut down."
    )
    last_resort_shutdown_when_confirmation_unavailable: bool = True

    def __post_init__(self) -> None:
        if type(self.enabled) is not bool or type(
            self.last_resort_shutdown_when_confirmation_unavailable
        ) is not bool:
            raise TypeError("interrupt policy flags must be booleans")
        if (
            type(self.double_press_window_ms) is not int
            or not 1 <= self.double_press_window_ms <= 60_000
        ):
            raise ValueError(
                "interrupt double-press window must be in [1, 60000] ms"
            )
        for name in ("idle_hint", "confirmation_prompt"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value or len(value.encode()) > 4096:
                raise ValueError(
                    "interrupt status and confirmation text must be 1..4096 bytes"
                )


class InterruptOutcome(str, Enum):
    DISABLED = "disabled"
    FOREGROUND_CANCELLED = "foreground-cancelled"
    IDLE_HINT = "idle-hint"
    CONFIRMATION_REQUESTED = "confirmation-requested"
    CONFIRMATION_PENDING = "confirmation-pending"
    CONFIRMATION_UNAVAILABLE = "confirmation-unavailable"
    SHUTDOWN_REQUESTED = "shutdown-requested"
    SHUTDOWN_REJECTED = "shutdown-rejected"


@dataclass(frozen=True, slots=True)
class InterruptCounters:
    interrupt_requests: int = 0
    foreground_scopes_cancelled: int = 0
    idle_hints: int = 0
    confirmations_requested: int = 0
    confirmations_unavailable: int = 0
    shutdown_requests: int = 0
    callback_failures: int = 0


ConfirmationResolution = Callable[[bool], None]


@dataclass(frozen=True, slots=True)
class InterruptHooks:
    status_hint: Callable[[str], None] | None = None
    request_confirmation: (
        Callable[[str, ConfirmationResolution], bool] | None
    ) = None
    request_shutdown: Callable[[str], bool] | None = None
    diagnostic: Callable[[str], None] | None = None

    def __post_init__(self) -> None:
        for name in (
            "status_hint",
            "request_confirmation",
            "request_shutdown",
            "diagnostic",
        ):
            selected = getattr(self, name)
            if selected is not None and not callable(selected):
                raise TypeError(f"interrupt {name} hook must be callable or None")


@dataclass(slots=True)
class _Foreground:
    identifier: int
    scope: weakref.ReferenceType[Scope]
    label: str
    cancelled: Callable[[], None] | None


class _State:
    def __init__(self, hooks: InterruptHooks) -> None:
        self.lock = RLock()
        self.closed = False
        self.hooks = hooks
        self.foreground: list[_Foreground] = []
        self.next_foreground_id = 1
        self.last_interrupt_ms = -1
        self.window_armed = False
        self.confirmation_pending = False
        self.interrupt_requests = 0
        self.foreground_scopes_cancelled = 0
        self.idle_hints = 0
        self.confirmations_requested = 0
        self.confirmations_unavailable = 0
        self.shutdown_requests = 0
        self.callback_failures = 0


class InterruptController:
    """Cancel foreground scopes before escalating to confirmed shutdown."""

    def __init__(
        self,
        application: Application,
        config: InterruptPolicyConfig | None = None,
        hooks: InterruptHooks | None = None,
    ) -> None:
        if not isinstance(application, Application):
            raise TypeError("interrupt controller requires an Application")
        self._application: Application | None = application
        self._config = config or InterruptPolicyConfig()
        if not isinstance(self._config, InterruptPolicyConfig):
            raise TypeError("interrupt config must be an InterruptPolicyConfig")
        selected_hooks = hooks or InterruptHooks()
        if not isinstance(selected_hooks, InterruptHooks):
            raise TypeError("interrupt hooks must be InterruptHooks")
        self._state = _State(selected_hooks)

    @property
    def config(self) -> InterruptPolicyConfig:
        return self._config

    @property
    def closed(self) -> bool:
        with self._state.lock:
            return self._state.closed

    def close(self) -> None:
        with self._state.lock:
            if self._state.closed:
                return
            self._state.closed = True
            self._state.hooks = InterruptHooks()
            self._state.foreground.clear()
            self._state.window_armed = False
            self._state.last_interrupt_ms = -1
            self._state.confirmation_pending = False
            self._application = None

    def _require_open_application_locked(self) -> Application:
        application = self._application
        if self._state.closed or application is None:
            raise RuntimeError("interrupt controller is closed")
        return application

    def register_foreground(
        self,
        scope: Scope,
        label: str,
        cancelled: Callable[[], None] | None = None,
    ) -> int:
        if not isinstance(scope, Scope):
            raise TypeError("interrupt foreground scope must be a Scope")
        with self._state.lock:
            application = self._require_open_application_locked()
        if scope.torn_down or scope.cancel_requested:
            raise ValueError("interrupt foreground scope must be live and uncancelled")
        root = scope
        while root.parent is not None:
            root = root.parent
        if root is not application.root_scope:
            raise ValueError(
                "interrupt foreground scope belongs to another application"
            )
        if not isinstance(label, str) or not label or len(label.encode()) > 256:
            raise ValueError("interrupt foreground label must be 1..256 bytes")
        if cancelled is not None and not callable(cancelled):
            raise TypeError("interrupt cancellation callback must be callable or None")
        with self._state.lock:
            if self._require_open_application_locked() is not application:
                raise RuntimeError("interrupt controller application changed")
            identifier = self._state.next_foreground_id
            if identifier >= (1 << 64):
                raise OverflowError("interrupt foreground ID space exhausted")
            self._state.next_foreground_id += 1
            self._state.foreground.append(
                _Foreground(identifier, weakref.ref(scope), label, cancelled)
            )
            return identifier

    def unregister_foreground(self, identifier: int) -> bool:
        if type(identifier) is not int:
            raise TypeError("interrupt foreground ID must be an int")
        with self._state.lock:
            if self._state.closed:
                return False
            for index, selected in enumerate(self._state.foreground):
                if selected.identifier == identifier:
                    del self._state.foreground[index]
                    return True
        return False

    def _active_foreground_locked(self) -> list[tuple[_Foreground, Scope]]:
        if self._state.closed:
            self._state.foreground.clear()
            return []
        self._state.foreground[:] = [
            selected
            for selected in self._state.foreground
            if selected.scope() is not None
        ]
        active: list[tuple[_Foreground, Scope]] = []
        for selected in self._state.foreground:
            scope = selected.scope()
            if (
                scope is not None
                and not scope.torn_down
                and not scope.cancel_requested
            ):
                active.append((selected, scope))
        return active

    @property
    def foreground_count(self) -> int:
        with self._state.lock:
            return len(self._active_foreground_locked())

    def _diagnose(self, message: str) -> None:
        with self._state.lock:
            if self._state.closed:
                return
            self._state.callback_failures += 1
            sink = self._state.hooks.diagnostic
        if sink is not None:
            try:
                sink(message)
            except Exception:
                pass

    @staticmethod
    def _request_shutdown_state(state: _State, reason: str) -> bool:
        with state.lock:
            if state.closed:
                return False
            state.shutdown_requests += 1
            callback = state.hooks.request_shutdown
        if callback is None:
            return False
        try:
            result = callback(reason)
        except Exception:
            with state.lock:
                state.callback_failures += 1
                diagnostic = state.hooks.diagnostic
            if diagnostic is not None:
                try:
                    diagnostic("interrupt shutdown callback failed")
                except Exception:
                    pass
            return False
        return result is True

    def interrupt(self) -> InterruptOutcome:
        with self._state.lock:
            application = self._require_open_application_locked()
            if not self._config.enabled:
                return InterruptOutcome.DISABLED
            now = application.clock.now_ms
            self._state.interrupt_requests += 1
            if self._state.confirmation_pending:
                return InterruptOutcome.CONFIRMATION_PENDING
            second_press = (
                self._state.window_armed
                and now >= self._state.last_interrupt_ms
                and now - self._state.last_interrupt_ms
                <= self._config.double_press_window_ms
            )
            if second_press:
                self._state.window_armed = False
                active: list[tuple[_Foreground, Scope]] = []
                status = None
            else:
                self._state.window_armed = True
                self._state.last_interrupt_ms = now
                active = self._active_foreground_locked()
                if active:
                    self._state.foreground_scopes_cancelled += len(active)
                    status = None
                else:
                    self._state.idle_hints += 1
                    status = self._state.hooks.status_hint

        if second_press:
            return self.request_force_quit()
        if not active:
            if status is not None:
                try:
                    status(self._config.idle_hint)
                except Exception:
                    self._diagnose("interrupt status callback failed")
            return InterruptOutcome.IDLE_HINT
        for selected, scope in active:
            scope.cancel()
            if selected.cancelled is not None:
                try:
                    selected.cancelled()
                except Exception:
                    self._diagnose(
                        f"interrupt cancellation callback failed for {selected.label!r}"
                    )
        return InterruptOutcome.FOREGROUND_CANCELLED

    def request_force_quit(self, last_resort: bool = False) -> InterruptOutcome:
        if type(last_resort) is not bool:
            raise TypeError("interrupt last-resort flag must be a boolean")
        with self._state.lock:
            self._require_open_application_locked()
            if not self._config.enabled:
                return InterruptOutcome.DISABLED
            if self._state.confirmation_pending:
                return InterruptOutcome.CONFIRMATION_PENDING
            self._state.window_armed = False
            self._state.confirmation_pending = True
            self._state.confirmations_requested += 1
            confirmation = self._state.hooks.request_confirmation

        state_ref = weakref.ref(self._state)

        def resolved(confirmed: bool) -> None:
            if type(confirmed) is not bool:
                return
            state = state_ref()
            if state is None:
                return
            with state.lock:
                if state.closed or not state.confirmation_pending:
                    return
                state.confirmation_pending = False
                state.window_armed = False
            if confirmed:
                InterruptController._request_shutdown_state(
                    state,
                    "force-quit confirmed",
                )

        presented = False
        if confirmation is not None:
            try:
                presented = confirmation(
                    self._config.confirmation_prompt,
                    resolved,
                ) is True
            except Exception:
                self._diagnose("interrupt confirmation callback failed")
        if presented:
            return InterruptOutcome.CONFIRMATION_REQUESTED
        with self._state.lock:
            if self._state.closed:
                return InterruptOutcome.CONFIRMATION_UNAVAILABLE
            self._state.confirmation_pending = False
            self._state.confirmations_unavailable += 1
        if (
            last_resort
            and self._config.last_resort_shutdown_when_confirmation_unavailable
        ):
            return (
                InterruptOutcome.SHUTDOWN_REQUESTED
                if self._request_shutdown_state(
                    self._state,
                    "last-resort force-quit confirmation unavailable",
                )
                else InterruptOutcome.SHUTDOWN_REJECTED
            )
        return InterruptOutcome.CONFIRMATION_UNAVAILABLE

    def reset_window(self) -> None:
        with self._state.lock:
            self._require_open_application_locked()
            self._state.window_armed = False
            self._state.last_interrupt_ms = -1

    @property
    def confirmation_pending(self) -> bool:
        with self._state.lock:
            return self._state.confirmation_pending

    @property
    def counters(self) -> InterruptCounters:
        with self._state.lock:
            return InterruptCounters(
                self._state.interrupt_requests,
                self._state.foreground_scopes_cancelled,
                self._state.idle_hints,
                self._state.confirmations_requested,
                self._state.confirmations_unavailable,
                self._state.shutdown_requests,
                self._state.callback_failures,
            )


__all__ = [
    "ConfirmationResolution",
    "InterruptController",
    "InterruptCounters",
    "InterruptHooks",
    "InterruptOutcome",
    "InterruptPolicyConfig",
]
