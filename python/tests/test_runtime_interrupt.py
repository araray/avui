from __future__ import annotations

from collections.abc import Callable

import pytest

from avui.runtime import (
    Application,
    InterruptController,
    InterruptHooks,
    InterruptOutcome,
    InterruptPolicyConfig,
    ScopeKind,
    VirtualClock,
)


def test_interrupt_policy_validates_config_and_scope_ownership() -> None:
    with pytest.raises(ValueError):
        InterruptPolicyConfig(double_press_window_ms=0)

    clock = VirtualClock()
    app = Application("interrupt", clock)
    controller = InterruptController(app)
    foreign = Application("foreign", clock)
    foreign_scope = foreign.root_scope.create_child(ScopeKind.COMMAND, "foreign")
    with pytest.raises(ValueError, match="another application"):
        controller.register_foreground(foreign_scope, "foreign")

    cancelled = app.root_scope.create_child(ScopeKind.COMMAND, "cancelled")
    cancelled.cancel()
    with pytest.raises(ValueError, match="live and uncancelled"):
        controller.register_foreground(cancelled, "cancelled")


def test_first_interrupt_cancels_all_foreground_scopes_and_marks_callbacks() -> None:
    app = Application("interrupt", VirtualClock())
    diagnostics: list[str] = []
    controller = InterruptController(
        app,
        hooks=InterruptHooks(diagnostic=diagnostics.append),
    )
    first = app.root_scope.create_child(ScopeKind.COMMAND, "first")
    nested = first.create_child(ScopeKind.PROVIDER, "nested")
    second = app.root_scope.create_child(ScopeKind.COMMAND, "second")
    marked: list[str] = []
    controller.register_foreground(first, "agent turn", lambda: marked.append("one"))

    def broken_mark() -> None:
        raise RuntimeError("transcript unavailable")

    controller.register_foreground(second, "foreground command", broken_mark)

    assert controller.interrupt() is InterruptOutcome.FOREGROUND_CANCELLED
    assert first.cancel_requested and nested.cancel_requested
    assert second.cancel_requested
    assert marked == ["one"]
    assert controller.foreground_count == 0
    assert controller.counters.foreground_scopes_cancelled == 2
    assert controller.counters.callback_failures == 1
    assert len(diagnostics) == 1
    assert "foreground command" in diagnostics[0]


def test_idle_double_press_uses_monotonic_window_and_confirmation() -> None:
    clock = VirtualClock()
    app = Application("interrupt", clock)
    hints: list[str] = []
    prompts: list[str] = []
    shutdowns: list[str] = []
    resolutions: list[Callable[[bool], None]] = []

    def confirm(prompt: str, resolve: Callable[[bool], None]) -> bool:
        prompts.append(prompt)
        resolutions.append(resolve)
        return True

    controller = InterruptController(
        app,
        hooks=InterruptHooks(
            status_hint=hints.append,
            request_confirmation=confirm,
            request_shutdown=lambda reason: not shutdowns.append(reason),
        ),
    )

    assert controller.interrupt() is InterruptOutcome.IDLE_HINT
    assert hints == [
        "nothing to interrupt; press again within 1 s to force-quit"
    ]
    clock.advance(1000)
    assert controller.interrupt() is InterruptOutcome.CONFIRMATION_REQUESTED
    assert controller.confirmation_pending
    assert controller.interrupt() is InterruptOutcome.CONFIRMATION_PENDING
    assert len(prompts) == 1

    resolutions[-1](False)
    assert not controller.confirmation_pending
    assert shutdowns == []

    clock.advance(1001)
    assert controller.interrupt() is InterruptOutcome.IDLE_HINT
    clock.advance(1)
    assert controller.interrupt() is InterruptOutcome.CONFIRMATION_REQUESTED
    resolutions[-1](True)
    assert shutdowns == ["force-quit confirmed"]
    assert controller.counters.shutdown_requests == 1


def test_last_resort_requests_orderly_shutdown_if_dialog_is_unavailable() -> None:
    app = Application("interrupt", VirtualClock())
    shutdowns: list[str] = []
    controller = InterruptController(
        app,
        hooks=InterruptHooks(
            request_confirmation=lambda _prompt, _resolve: False,
            request_shutdown=lambda reason: not shutdowns.append(reason),
        ),
    )

    assert (
        controller.request_force_quit()
        is InterruptOutcome.CONFIRMATION_UNAVAILABLE
    )
    assert shutdowns == []
    assert (
        controller.request_force_quit(last_resort=True)
        is InterruptOutcome.SHUTDOWN_REQUESTED
    )
    assert len(shutdowns) == 1
    assert "confirmation unavailable" in shutdowns[0]
    assert controller.counters.confirmations_unavailable == 2


def test_disabled_interrupt_policy_is_inert() -> None:
    app = Application("interrupt", VirtualClock())
    calls: list[str] = []
    controller = InterruptController(
        app,
        InterruptPolicyConfig(enabled=False),
        InterruptHooks(
            status_hint=calls.append,
            request_confirmation=lambda _prompt, _resolve: not calls.append(
                "confirm"
            ),
            request_shutdown=lambda reason: not calls.append(reason),
        ),
    )

    assert controller.interrupt() is InterruptOutcome.DISABLED
    assert controller.request_force_quit(last_resort=True) is InterruptOutcome.DISABLED
    assert calls == []


def test_close_releases_callbacks_invalidates_resolution_and_is_terminal() -> None:
    app = Application("interrupt", VirtualClock())
    resolutions: list[Callable[[bool], None]] = []
    shutdowns: list[str] = []

    def confirm(_prompt: str, resolve: Callable[[bool], None]) -> bool:
        resolutions.append(resolve)
        return True

    controller = InterruptController(
        app,
        hooks=InterruptHooks(
            status_hint=lambda _message: None,
            request_confirmation=confirm,
            request_shutdown=lambda reason: not shutdowns.append(reason),
            diagnostic=lambda _message: None,
        ),
    )
    foreground = app.root_scope.create_child(ScopeKind.COMMAND, "foreground")
    registration = controller.register_foreground(
        foreground,
        "foreground",
        lambda: shutdowns.append("cancelled"),
    )
    assert (
        controller.request_force_quit()
        is InterruptOutcome.CONFIRMATION_REQUESTED
    )
    assert controller.confirmation_pending

    controller.close()
    assert controller.closed
    assert controller.foreground_count == 0
    assert not controller.confirmation_pending
    assert controller._state.hooks == InterruptHooks()
    assert controller._state.foreground == []
    assert controller._application is None
    resolutions[0](True)
    assert shutdowns == []
    assert not controller.unregister_foreground(registration)

    with pytest.raises(RuntimeError, match="controller is closed"):
        controller.register_foreground(foreground, "late")
    with pytest.raises(RuntimeError, match="controller is closed"):
        controller.interrupt()
    with pytest.raises(RuntimeError, match="controller is closed"):
        controller.request_force_quit()
    with pytest.raises(RuntimeError, match="controller is closed"):
        controller.reset_window()

    controller.close()
    assert controller.closed
