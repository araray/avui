"""View lifecycle registry conformance (AVUI-RUN-027/028/043)."""

from __future__ import annotations

import pytest

from avui.core import Availability
from avui.runtime import (
    Application,
    Event,
    ViewLifecycleError,
    ViewLifecycleMode,
    ViewRegistry,
    ViewRegistryError,
    ViewState,
    VirtualClock,
)


def _reach(views: ViewRegistry, state: ViewState) -> None:
    if state is ViewState.INACTIVE:
        return
    if state is ViewState.AVAILABLE:
        views.transition("view", ViewState.AVAILABLE, "warm")
    elif state is ViewState.ACTIVE:
        views.transition("view", ViewState.AVAILABLE, "warm")
        views.activate("view", "show")
    elif state is ViewState.UNAVAILABLE:
        views.transition("view", ViewState.UNAVAILABLE, "failed")
    elif state is ViewState.WIP:
        views.begin_wip("view", "loading")
    else:
        views.terminate("view", "done")


def test_full_mode_implements_the_exact_six_state_matrix() -> None:
    states = tuple(ViewState)
    expected = {
        ViewState.ACTIVE: {
            ViewState.AVAILABLE,
            ViewState.UNAVAILABLE,
            ViewState.INACTIVE,
            ViewState.WIP,
            ViewState.TERMINATED,
        },
        ViewState.AVAILABLE: {
            ViewState.ACTIVE,
            ViewState.UNAVAILABLE,
            ViewState.INACTIVE,
            ViewState.WIP,
            ViewState.TERMINATED,
        },
        ViewState.UNAVAILABLE: {
            ViewState.AVAILABLE,
            ViewState.INACTIVE,
            ViewState.WIP,
            ViewState.TERMINATED,
        },
        ViewState.INACTIVE: {
            ViewState.AVAILABLE,
            ViewState.UNAVAILABLE,
            ViewState.WIP,
            ViewState.TERMINATED,
        },
        ViewState.WIP: {
            ViewState.AVAILABLE,
            ViewState.UNAVAILABLE,
            ViewState.TERMINATED,
        },
        ViewState.TERMINATED: set(),
    }
    for source in states:
        app = Application("matrix", VirtualClock())
        views = app.views
        views.set_mode(ViewLifecycleMode.ISOLATION_WARMTH)
        views.add("view")
        _reach(views, source)
        assert views.state("view") is source
        for target in states:
            assert views.can_transition("view", target) is (target in expected[source])

    app = Application("guard", VirtualClock())
    app.views.set_mode(ViewLifecycleMode.ISOLATION_WARMTH)
    app.views.add("cold")
    with pytest.raises(ViewLifecycleError) as caught:
        app.views.activate("cold", "illegal direct activation")
    assert caught.value.view_id == "cold"
    assert caught.value.current_state is ViewState.INACTIVE
    assert caught.value.target_state is ViewState.ACTIVE
    assert caught.value.mode is ViewLifecycleMode.ISOLATION_WARMTH


def test_atomic_switch_publishes_after_both_states_and_damages_once() -> None:
    app = Application("switch", VirtualClock())
    views = app.views
    views.set_mode(ViewLifecycleMode.ISOLATION_WARMTH)
    views.add(
        "alpha",
        {
            "focus": "search",
            "scroll": {"results": 17},
            "selection": ["row-4"],
            "filters": {"status": "open"},
        },
    )
    views.add(
        "beta",
        {
            "focus": "log-search",
            "scroll": {"lines": 320},
            "selection": ["line-319"],
            "filters": {"worker": "indexer"},
        },
    )
    views.transition("alpha", ViewState.AVAILABLE, "warm alpha")
    views.transition("beta", ViewState.AVAILABLE, "warm beta")

    damage = 0

    def invalidate() -> None:
        nonlocal damage
        damage += 1

    views.set_full_damage_sink(invalidate)
    assert views.activate("alpha", "initial view")
    assert damage == 1

    observed: list[str] = []
    atomic: list[bool] = []

    def observe(event: Event) -> None:
        observed.append(event.type)
        atomic.append(
            views.state("alpha") is ViewState.AVAILABLE
            and views.state("beta") is ViewState.ACTIVE
        )

    def fail_observer(_event: Event) -> None:
        raise RuntimeError("hostile observer")

    views.add_event_observer(observe)
    views.add_event_observer(fail_observer)
    assert views.activate("beta", "switch tabs")
    assert damage == 2
    assert atomic and all(atomic)
    assert views.active_view == "beta"
    assert views.state("alpha") is ViewState.AVAILABLE
    assert views.state("beta") is ViewState.ACTIVE
    assert observed == [
        "view.state.changed",
        "view.deactivated",
        "view.state.changed",
        "view.activated",
    ]
    assert views.observer_failures == 4

    events = views.event_history
    assert all(
        events[index].seq < events[index + 1].seq
        for index in range(len(events) - 4, len(events) - 1)
    )
    activated = events[-1]
    assert activated.target == "avui://app/switch/view/beta"
    assert activated.payload["state"] == "ACTIVE"
    assert activated.payload["sequence"] == activated.seq

    views.mark_worker_died("beta", "worker exited")
    assert views.state("beta") is ViewState.UNAVAILABLE
    assert views.availability("beta") is Availability.UNAVAILABLE
    assert views.stale("beta")
    assert views.retained_state("beta")["focus"] == "log-search"
    assert views.event_history[-1].type == "view.worker.died"
    views.transition("beta", ViewState.INACTIVE, "reap failed worker")
    assert not views.stale("beta")
    beta_scroll = views.retained_state("beta")["scroll"]
    assert isinstance(beta_scroll, dict) and beta_scroll["lines"] == 320


def test_full_damage_sink_may_remove_itself_during_delivery() -> None:
    app = Application("damage", VirtualClock())
    views = app.views
    views.set_mode(ViewLifecycleMode.ISOLATION_WARMTH)
    views.add("alpha")
    views.transition("alpha", ViewState.AVAILABLE, "warm")
    calls = 0

    def damage() -> None:
        nonlocal calls
        calls += 1
        views.set_full_damage_sink(None)

    views.set_full_damage_sink(damage)
    assert views.activate("alpha", "show")
    assert calls == 1


def test_event_observer_removal_is_idempotent_and_batch_snapshot_owned() -> None:
    app = Application("observer", VirtualClock())
    views = app.views
    views.add("main")
    seen: list[str] = []
    first_id = 0
    second_id = 0
    detached = False

    def first(event: Event) -> None:
        nonlocal detached
        seen.append(f"first:{event.type}")
        if not detached:
            detached = True
            assert views.remove_event_observer(first_id)
            assert views.remove_event_observer(second_id)

    def second(event: Event) -> None:
        seen.append(f"second:{event.type}")

    first_id = views.add_event_observer(first)
    second_id = views.add_event_observer(second)
    assert first_id != second_id

    assert views.activate("main", "show")
    assert seen == [
        "first:view.state.changed",
        "second:view.state.changed",
        "first:view.activated",
        "second:view.activated",
    ]
    views.transition("main", ViewState.INACTIVE, "hide")
    assert len(seen) == 4
    assert not views.remove_event_observer(first_id)
    assert not views.remove_event_observer(second_id)
    with pytest.raises(TypeError, match="id must be an integer"):
        views.remove_event_observer(True)


def test_wip_deadline_is_monotonic_and_fails_retained_state_closed() -> None:
    clock = VirtualClock()
    app = Application("wip", clock)
    views = app.views
    views.set_mode(ViewLifecycleMode.ISOLATION_WARMTH)
    views.set_wip_timeout_ms(100)
    views.add("report", {"last_model": {"rows": 42}})
    views.begin_wip("report", "refreshing model")

    assert views.state("report") is ViewState.WIP
    assert views.availability("report") is Availability.LOADING
    inspected = views.inspect()["views"]
    assert isinstance(inspected, list) and isinstance(inspected[0], dict)
    assert inspected[0]["wip_deadline_ms"] == 100
    clock.advance(99)
    assert app.drain_once() == 0
    assert views.state("report") is ViewState.WIP
    clock.advance(1)
    assert app.drain_once() == 1

    assert views.state("report") is ViewState.UNAVAILABLE
    assert views.stale("report")
    model = views.retained_state("report")["last_model"]
    assert isinstance(model, dict) and model["rows"] == 42
    assert views.event_history[-1].type == "view.wip.timeout"
    inspected = views.inspect()["views"]
    assert isinstance(inspected, list) and isinstance(inspected[0], dict)
    assert inspected[0]["wip_deadline_ms"] is None
    with pytest.raises(ViewLifecycleError):
        views.complete_wip("report", "too late")
    with pytest.raises(ViewLifecycleError):
        views.fail_wip("report", "also too late")


def test_presentation_scope_suppresses_and_removes_owned_timers() -> None:
    clock = VirtualClock()
    app = Application("view-scope", clock)
    views = app.views
    views.add("report")
    scope = views.lifecycle_scope("report")
    fired = 0

    def fire() -> None:
        nonlocal fired
        fired += 1

    app.scheduler.call_later(50, fire, scope)
    app.scheduler.call_later(100, fire, scope)
    views.terminate("report", "closed")
    assert scope.cancel_requested

    clock.advance(50)
    app.drain(64)
    assert fired == 0
    assert app.scheduler.pending_count == 1

    views.end_frame()
    assert scope.torn_down
    assert app.scheduler.pending_count == 0
    assert not views.contains("report")


def test_in_process_profile_uses_only_three_states_and_frame_bound_removal() -> None:
    app = Application("local", VirtualClock())
    views = app.views
    views.add("main")
    views.add("other")

    assert views.activate("main", "startup")
    assert views.activate("other", "navigate")
    assert views.state("main") is ViewState.INACTIVE
    assert views.state("other") is ViewState.ACTIVE
    assert not views.can_transition("main", ViewState.AVAILABLE)

    views.mark_unavailable("main", "data source failed", error=True)
    assert views.state("main") is ViewState.INACTIVE
    assert views.availability("main") is Availability.ERROR
    assert views.stale("main")
    views.begin_wip("main", "retrying")
    assert views.state("main") is ViewState.INACTIVE
    assert views.availability("main") is Availability.LOADING
    views.complete_wip("main", "ready")
    assert views.availability("main") is Availability.AVAILABLE

    views.terminate("main", "closed")
    assert views.contains("main")
    assert views.state("main") is ViewState.TERMINATED
    views.end_frame()
    assert not views.contains("main")
    assert views.contains("other")


def _too_deep() -> dict[str, object]:
    value: object = []
    for _index in range(ViewRegistry.MAX_RETAINED_DEPTH + 1):
        value = [value]
    return {"too_deep": value}


@pytest.mark.parametrize(
    "bad_state",
    [{"number": float("nan")}, _too_deep()],
)
def test_retained_state_is_exact_bounded_json(bad_state: dict[str, object]) -> None:
    app = Application("bounds", VirtualClock())
    with pytest.raises(ViewRegistryError):
        app.views.add("bad", bad_state)


def test_application_shutdown_terminates_registered_views() -> None:
    app = Application("shutdown", VirtualClock())
    app.views.add("main")
    app.views.activate("main", "startup")
    app.run_shutdown("never started")
    assert app.views.size == 0
