"""Structured cancellation-scope ownership and cleanup."""

from __future__ import annotations

import pytest

from avui.runtime import Scope, ScopeCleanupError, ScopeKind


def test_cancellation_propagates_down_but_never_up() -> None:
    app = Scope(ScopeKind.APPLICATION, "app")
    view = app.create_child(ScopeKind.VIEW, "view")
    widget = view.create_child(ScopeKind.WIDGET, "widget")
    view.cancel()
    assert not app.cancel_requested
    assert view.cancel_requested
    assert widget.cancel_requested


def test_child_first_reverse_registration_teardown_order() -> None:
    app = Scope(ScopeKind.APPLICATION, "app")
    view = app.create_child(ScopeKind.VIEW, "view")
    widget = view.create_child(ScopeKind.WIDGET, "widget")
    order: list[str] = []
    app.on_cleanup(lambda: order.append("app-first"))
    app.on_cleanup(lambda: order.append("app-last"))
    view.on_cleanup(lambda: order.append("view"))
    widget.on_cleanup(lambda: order.append("widget"))
    app.teardown(3000)
    assert order == ["widget", "view", "app-last", "app-first"]
    assert app.torn_down and app.cancel_requested


def test_cleanup_removal_and_idempotence() -> None:
    scope = Scope(ScopeKind.COMMAND, "command")
    runs = 0

    def cleanup() -> None:
        nonlocal runs
        runs += 1

    identifier = scope.on_cleanup(cleanup)
    assert scope.remove_cleanup(identifier)
    assert not scope.remove_cleanup(identifier)
    scope.on_cleanup(cleanup)
    scope.teardown()
    scope.teardown()
    assert runs == 1


def test_cleanup_errors_are_aggregated_after_all_artifacts_unwind() -> None:
    scope = Scope(ScopeKind.APPLICATION, "app")
    child = scope.create_child(ScopeKind.PROVIDER, "provider")
    ran: list[str] = []

    def fail_child() -> None:
        ran.append("child")
        raise ValueError("child failed")

    def fail_parent() -> None:
        ran.append("parent")
        raise RuntimeError("parent failed")

    child.on_cleanup(fail_child)
    scope.on_cleanup(fail_parent)
    with pytest.raises(ScopeCleanupError) as caught:
        scope.teardown()
    assert ran == ["child", "parent"]
    assert len(caught.value.errors) == 2
    assert scope.torn_down and child.torn_down


def test_new_child_after_cancellation_is_cancelled_and_torn_down_is_closed() -> None:
    scope = Scope(ScopeKind.VIEW, "view")
    scope.cancel()
    child = scope.create_child(ScopeKind.WIDGET, "late")
    assert child.cancel_requested
    scope.teardown()
    with pytest.raises(RuntimeError):
        scope.create_child(ScopeKind.WIDGET, "too-late")
    with pytest.raises(RuntimeError):
        scope.on_cleanup(lambda: None)


def test_cleanup_cannot_create_or_remove_owned_artifacts_during_teardown() -> None:
    scope = Scope(ScopeKind.APPLICATION, "app")
    earlier = scope.on_cleanup(lambda: None)

    def closing_cleanup() -> None:
        with pytest.raises(RuntimeError, match="closing scope"):
            scope.create_child(ScopeKind.COMMAND, "too-late")
        with pytest.raises(RuntimeError, match="closing scope"):
            scope.on_cleanup(lambda: None)
        with pytest.raises(RuntimeError, match="closing scope"):
            scope.remove_cleanup(earlier)
        scope.teardown()

    scope.on_cleanup(closing_cleanup)
    scope.teardown()
    assert scope.torn_down
