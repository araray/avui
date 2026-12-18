"""View lifecycle registry conformance (AVUI-RUN-027/028/043, DOM-010/011, RUN-047)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from avui.core import Availability
from avui.errors import validate_error_record
from avui.focus import FocusManager, ScopeConfig
from avui.runtime import (
    Application,
    Event,
    EventEmitter,
    ViewLifecycleError,
    ViewLifecycleMode,
    ViewModeError,
    ViewRegistry,
    ViewRegistryError,
    ViewState,
    VirtualClock,
)

_CORPUS_PATH = (
    Path(__file__).resolve().parents[2] / "tests" / "events" / "event_conformance.json"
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


# Covers AVUI-RUN-043: an atomic switch publishes after both states
# commit and damages once, and retained focus, scroll, selection, and
# filters survive the switch (and a failed worker reap).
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


# Covers AVUI-RUN-028: the in-process profile uses only the three
# in-process states — AVAILABLE never enters play (can_transition
# rejects it) and view removal stays frame-bound.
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


def _assert_typed_mode_error(error: ViewModeError) -> None:
    record = error.to_error_record()
    validate_error_record(record)
    assert record["code"] == "runtime.view_mode_error"
    assert record["category"] == "view"


def test_named_modes_register_enumerate_and_reject_bad_declarations() -> None:
    app = Application("modes", VirtualClock())
    views = app.views
    views.set_mode(ViewLifecycleMode.ISOLATION_WARMTH)
    for name in ("alpha", "beta"):
        views.add(name)
        views.transition(name, ViewState.AVAILABLE, f"warm {name}")

    views.add_mode("main", ("alpha", "beta"), "alpha")
    assert views.contains_mode("main")
    assert not views.contains_mode("missing")
    assert not views.contains_mode(42)
    assert views.mode_views("main") == ("alpha", "beta")
    assert views.mode_default("main") == "alpha"
    assert views.active_mode is None
    assert views.mode_overflow == 0
    inspected = views.inspect()
    assert inspected["active_mode"] is None
    assert inspected["mode_overflow"] == 0
    assert inspected["modes"] == [
        {"name": "main", "views": ["alpha", "beta"], "default": "alpha"}
    ]

    views.declare_modes(
        {
            "aux": {"views": ("beta",), "default": "beta"},
            "solo": {"views": ["alpha"], "default": "alpha"},
        }
    )
    assert set(views.mode_names) == {"main", "aux", "solo"}
    assert views.mode_views("aux") == ("beta",)
    assert views.mode_default("solo") == "alpha"

    with pytest.raises(TypeError, match="declaration must be a mapping"):
        views.declare_modes({"bad": ["alpha"]})
    with pytest.raises(TypeError, match="requires exactly 'views' and 'default'"):
        views.declare_modes({"bad": {"views": ["alpha"]}})
    with pytest.raises(
        TypeError, match="requires exactly 'views' and 'default'"
    ):
        views.declare_modes(
            {
                "bad": {
                    "views": ["alpha"],
                    "default": "alpha",
                    "extra": True,
                }
            }
        )
    with pytest.raises(TypeError, match="must be a mapping of mode declarations"):
        views.declare_modes(["main"])
    assert set(views.mode_names) == {"main", "aux", "solo"}

    with pytest.raises(ViewModeError, match="references unknown View") as caught:
        views.declare_modes(
            {
                "good": {"views": ["alpha"], "default": "alpha"},
                "bad": {"views": ["ghost"], "default": "ghost"},
            }
        )
    _assert_typed_mode_error(caught.value)
    assert not views.contains_mode("good")


def test_mode_registration_failures_are_typed_error_records() -> None:
    app = Application("mode-errors", VirtualClock())
    views = app.views
    views.add("alpha")
    views.add("beta")

    with pytest.raises(ViewModeError, match="name must contain 1..128") as caught:
        views.add_mode(42, ("alpha",), "alpha")
    _assert_typed_mode_error(caught.value)
    with pytest.raises(ViewModeError, match="name must contain 1..128"):
        views.add_mode("", ("alpha",), "alpha")
    with pytest.raises(ViewModeError, match="name must contain 1..128"):
        views.add_mode("a\x00b", ("alpha",), "alpha")
    with pytest.raises(ViewModeError, match="name must contain 1..128"):
        views.add_mode("x" * 129, ("alpha",), "alpha")

    with pytest.raises(TypeError, match="default must be a string"):
        views.add_mode("m", ("alpha",), 42)
    with pytest.raises(TypeError, match="group must be an iterable"):
        views.add_mode("m", 42, "alpha")
    with pytest.raises(TypeError, match="group must be an iterable"):
        views.add_mode("m", "alpha", "alpha")
    with pytest.raises(TypeError, match="group must be an iterable"):
        views.add_mode("m", {"views": ["alpha"]}, "alpha")

    with pytest.raises(ViewModeError, match="requires at least one View") as caught:
        views.add_mode("m", (), "alpha")
    _assert_typed_mode_error(caught.value)
    with pytest.raises(ViewModeError, match="contains duplicate View IDs") as caught:
        views.add_mode("m", ("alpha", "alpha"), "alpha")
    _assert_typed_mode_error(caught.value)
    with pytest.raises(
        ViewModeError, match="references unknown View 'ghost'"
    ) as caught:
        views.add_mode("m", ("alpha", "ghost"), "alpha")
    _assert_typed_mode_error(caught.value)
    assert caught.value.context["view_mode"] == "m"
    with pytest.raises(ViewModeError, match="is not a member") as caught:
        views.add_mode("m", ("alpha",), "beta")
    _assert_typed_mode_error(caught.value)

    views.add_mode("dup", ("alpha",), "alpha")
    with pytest.raises(ViewModeError, match="duplicate view mode 'dup'") as caught:
        views.add_mode("dup", ("beta",), "beta")
    _assert_typed_mode_error(caught.value)
    assert views.mode_views("dup") == ("alpha",)

    with pytest.raises(ViewModeError, match="unknown view mode 'nope'") as caught:
        views.mode_views("nope")
    _assert_typed_mode_error(caught.value)
    with pytest.raises(ViewModeError, match="unknown view mode 'nope'"):
        views.mode_default("nope")
    with pytest.raises(TypeError, match="name must be a string"):
        views.mode_views(42)
    assert views.mode_names == ("dup",)


def test_mode_bounds_are_visible_in_the_overflow_counter() -> None:
    app = Application("mode-bounds", VirtualClock())
    views = app.views
    views.add("alpha")
    for index in range(ViewRegistry.MAX_VIEWS_PER_MODE + 1):
        views.add(f"v{index}")

    with pytest.raises(
        ViewModeError, match="exceeds the 32-View group bound"
    ) as caught:
        views.add_mode(
            "wide",
            tuple(f"v{index}" for index in range(ViewRegistry.MAX_VIEWS_PER_MODE + 1)),
            "v0",
        )
    _assert_typed_mode_error(caught.value)
    assert caught.value.context["group_size"] == ViewRegistry.MAX_VIEWS_PER_MODE + 1
    assert caught.value.context["bound"] == ViewRegistry.MAX_VIEWS_PER_MODE
    assert views.mode_overflow == 1
    assert views.inspect()["mode_overflow"] == 1

    for index in range(ViewRegistry.MAX_MODES):
        views.add_mode(f"m{index:02d}", ("alpha",), "alpha")
    with pytest.raises(ViewModeError, match="table is full") as caught:
        views.add_mode("m16", ("alpha",), "alpha")
    _assert_typed_mode_error(caught.value)
    assert caught.value.context["mode_count"] == ViewRegistry.MAX_MODES
    assert caught.value.context["bound"] == ViewRegistry.MAX_MODES
    assert views.mode_overflow == 2
    inspected = views.inspect()
    assert inspected["mode_overflow"] == 2
    assert len(inspected["modes"]) == ViewRegistry.MAX_MODES


def test_unknown_mode_activation_is_typed_and_inert() -> None:
    app = Application("unknown-mode", VirtualClock())
    views = app.views
    views.add("solo")
    views.add_mode("only", ("solo",), "solo")

    damage = 0

    def invalidate() -> None:
        nonlocal damage
        damage += 1

    views.set_full_damage_sink(invalidate)
    seen: list[str] = []
    views.add_event_observer(lambda event: seen.append(event.type))

    with pytest.raises(ViewModeError, match="unknown view mode") as caught:
        views.activate_mode("nope", "navigate")
    _assert_typed_mode_error(caught.value)
    assert caught.value.context["view_mode"] == "nope"
    assert damage == 0
    assert seen == []
    assert views.active_view is None
    assert views.active_mode is None
    assert views.state("solo") is ViewState.INACTIVE

    with pytest.raises(TypeError, match="name must be a string"):
        views.activate_mode(42, "navigate")
    with pytest.raises(TypeError, match="reason must be a string"):
        views.activate_mode("only", 42)
    assert damage == 0
    assert seen == []


def test_mode_activation_rejects_removed_default_view() -> None:
    app = Application("removed-default", VirtualClock())
    views = app.views
    views.add("gone")
    views.add_mode("stale", ("gone",), "gone")
    assert views.activate_mode("stale", "first look")
    views.terminate("gone", "closed")
    views.end_frame()
    assert not views.contains("gone")
    with pytest.raises(
        ViewModeError, match="references unknown View 'gone'"
    ) as caught:
        views.activate_mode("stale", "second look")
    _assert_typed_mode_error(caught.value)


def test_mode_activation_is_one_transaction_under_fake_clock() -> None:
    clock = VirtualClock()
    app = Application("golden", clock)
    views = app.views
    views.set_mode(ViewLifecycleMode.ISOLATION_WARMTH)
    for name in ("alpha", "beta", "gamma", "delta"):
        views.add(name)
        views.transition(name, ViewState.AVAILABLE, f"warm {name}")
    views.declare_modes(
        {
            "main": {"views": ["alpha", "beta"], "default": "alpha"},
            "aux": {"views": ["gamma"], "default": "gamma"},
            "broken": {"views": ["delta"], "default": "delta"},
        }
    )
    views.mark_unavailable("delta", "worker died")

    damage = 0

    def invalidate() -> None:
        nonlocal damage
        damage += 1

    views.set_full_damage_sink(invalidate)

    log: list[str] = []

    def suspend() -> object:
        log.append("suspend")
        return object()

    def restore(token: object) -> None:
        log.append("restore")

    views.set_focus_suspension(suspend, restore)
    views.add_event_observer(lambda event: log.append(f"event:{event.type}"))

    assert views.activate_mode("main", "show main") is True
    assert damage == 1
    assert views.active_view == "alpha"
    assert views.active_mode == "main"
    assert views.state("alpha") is ViewState.ACTIVE
    assert log == [
        "suspend",
        "event:view.state.changed",
        "event:view.activated",
        "restore",
    ]

    log.clear()
    assert views.activate_mode("aux", "switch to aux") is True
    assert damage == 2
    assert log == [
        "suspend",
        "event:view.state.changed",
        "event:view.deactivated",
        "event:view.state.changed",
        "event:view.activated",
        "restore",
    ]
    assert views.active_view == "gamma"
    assert views.active_mode == "aux"
    assert sum(
        1
        for name in ("alpha", "beta", "gamma", "delta")
        if views.state(name) is ViewState.ACTIVE
    ) == 1
    recent = views.event_history[-4:]
    assert len({event.ts_ms for event in recent}) == 1
    assert all(
        recent[index].seq < recent[index + 1].seq
        for index in range(len(recent) - 1)
    )

    assert views.activate_mode("aux", "already there") is False
    assert damage == 2
    assert len(log) == 6
    assert log.count("suspend") == 1 and log.count("restore") == 1
    assert views.active_view == "gamma"
    assert views.active_mode == "aux"

    with pytest.raises(ViewLifecycleError) as caught:
        views.activate_mode("broken", "try the broken mode")
    assert caught.value.current_state is ViewState.UNAVAILABLE
    assert caught.value.target_state is ViewState.ACTIVE
    assert damage == 2
    assert views.active_mode == "aux"
    assert views.active_view == "gamma"
    assert len(log) == 6
    assert log.count("suspend") == 1


def test_in_process_mode_switch_emits_canonical_events_only() -> None:
    app = Application("inproc-modes", VirtualClock())
    views = app.views
    for name in ("one", "two", "three"):
        views.add(name)
    views.declare_modes(
        {
            "first": {"views": ["one", "two"], "default": "one"},
            "second": {"views": ["three"], "default": "three"},
        }
    )

    damage = 0

    def invalidate() -> None:
        nonlocal damage
        damage += 1

    views.set_full_damage_sink(invalidate)
    observed: list[str] = []
    views.add_event_observer(lambda event: observed.append(f"event:{event.type}"))

    assert views.activate_mode("first", "start") is True
    assert damage == 1
    assert views.state("one") is ViewState.ACTIVE
    assert views.active_mode == "first"
    assert observed == ["event:view.state.changed", "event:view.activated"]

    observed.clear()
    assert views.activate_mode("second", "switch") is True
    assert damage == 2
    assert observed == [
        "event:view.state.changed",
        "event:view.state.changed",
        "event:view.activated",
    ]
    assert views.state("one") is ViewState.INACTIVE
    assert views.state("three") is ViewState.ACTIVE
    assert sum(
        1
        for name in ("one", "two", "three")
        if views.state(name) is ViewState.ACTIVE
    ) == 1


def test_focus_scope_stack_survives_mode_switches() -> None:
    clock = VirtualClock()
    app = Application("focus-seam", clock)
    views = app.views
    views.set_mode(ViewLifecycleMode.ISOLATION_WARMTH)
    for name in ("left", "right", "other"):
        views.add(name)
        views.transition(name, ViewState.AVAILABLE, f"warm {name}")
    views.declare_modes(
        {
            "home": {"views": ["left", "right"], "default": "left"},
            "away": {"views": ["other"], "default": "other"},
        }
    )
    focus = FocusManager(EventEmitter(app.next_sequence, clock, "test:focus"))
    focus.push_scope(ScopeConfig(id="base", root=None), "boot")
    focus.push_scope(ScopeConfig(id="sheet", root=None), "overlay")
    assert focus.scope_depth == 2

    views.set_focus_suspension(focus.suspend_scopes, focus.restore_scopes)
    depths: list[int] = []
    views.add_event_observer(lambda _event: depths.append(focus.scope_depth))

    assert views.activate_mode("home", "show home") is True
    assert depths == [0, 0]
    assert focus.scope_depth == 2

    depths.clear()
    assert views.activate_mode("away", "switch away") is True
    assert depths == [0, 0, 0, 0]
    assert focus.scope_depth == 2

    depths.clear()
    assert views.activate_mode("home", "switch back") is True
    assert depths == [0, 0, 0, 0]
    assert focus.scope_depth == 2
    assert views.active_view == "left"
    assert views.active_mode == "home"


def test_every_legal_edge_emits_only_corpus_event_types() -> None:
    corpus = json.loads(_CORPUS_PATH.read_text(encoding="utf-8"))
    valid_types = set(corpus["valid_types"])

    warm_edges = {
        (ViewState.ACTIVE, ViewState.AVAILABLE): [
            "view.state.changed",
            "view.deactivated",
        ],
        (ViewState.ACTIVE, ViewState.UNAVAILABLE): [
            "view.state.changed",
            "view.unavailable",
        ],
        (ViewState.ACTIVE, ViewState.INACTIVE): ["view.state.changed"],
        (ViewState.ACTIVE, ViewState.WIP): ["view.state.changed"],
        (ViewState.ACTIVE, ViewState.TERMINATED): [
            "view.state.changed",
            "view.terminated",
        ],
        (ViewState.AVAILABLE, ViewState.ACTIVE): [
            "view.state.changed",
            "view.activated",
        ],
        (ViewState.AVAILABLE, ViewState.UNAVAILABLE): [
            "view.state.changed",
            "view.unavailable",
        ],
        (ViewState.AVAILABLE, ViewState.INACTIVE): ["view.state.changed"],
        (ViewState.AVAILABLE, ViewState.WIP): ["view.state.changed"],
        (ViewState.AVAILABLE, ViewState.TERMINATED): [
            "view.state.changed",
            "view.terminated",
        ],
        (ViewState.UNAVAILABLE, ViewState.AVAILABLE): [
            "view.state.changed",
            "view.available",
        ],
        (ViewState.UNAVAILABLE, ViewState.INACTIVE): ["view.state.changed"],
        (ViewState.UNAVAILABLE, ViewState.WIP): ["view.state.changed"],
        (ViewState.UNAVAILABLE, ViewState.TERMINATED): [
            "view.state.changed",
            "view.terminated",
        ],
        (ViewState.INACTIVE, ViewState.AVAILABLE): [
            "view.state.changed",
            "view.revived",
        ],
        (ViewState.INACTIVE, ViewState.UNAVAILABLE): [
            "view.state.changed",
            "view.unavailable",
        ],
        (ViewState.INACTIVE, ViewState.WIP): ["view.state.changed"],
        (ViewState.INACTIVE, ViewState.TERMINATED): [
            "view.state.changed",
            "view.terminated",
        ],
        (ViewState.WIP, ViewState.AVAILABLE): [
            "view.state.changed",
            "view.available",
        ],
        (ViewState.WIP, ViewState.UNAVAILABLE): [
            "view.state.changed",
            "view.unavailable",
        ],
        (ViewState.WIP, ViewState.TERMINATED): [
            "view.state.changed",
            "view.terminated",
        ],
    }
    for (source, target), expected in warm_edges.items():
        app = Application("warm-edge", VirtualClock())
        views = app.views
        views.set_mode(ViewLifecycleMode.ISOLATION_WARMTH)
        views.add("view")
        _reach(views, source)
        assert views.state("view") is source
        seen: list[str] = []
        views.add_event_observer(lambda event: seen.append(event.type))
        views.transition("view", target, "edge")
        assert seen == expected
        assert set(seen) <= valid_types

    in_process_edges = {
        (ViewState.ACTIVE, ViewState.INACTIVE): ["view.state.changed"],
        (ViewState.ACTIVE, ViewState.TERMINATED): [
            "view.state.changed",
            "view.terminated",
        ],
        (ViewState.INACTIVE, ViewState.ACTIVE): [
            "view.state.changed",
            "view.activated",
        ],
        (ViewState.INACTIVE, ViewState.TERMINATED): [
            "view.state.changed",
            "view.terminated",
        ],
    }
    for (source, target), expected in in_process_edges.items():
        app = Application("in-process-edge", VirtualClock())
        views = app.views
        views.add("view")
        if source is ViewState.ACTIVE:
            views.activate("view", "show")
        assert views.state("view") is source
        seen = []
        views.add_event_observer(lambda event: seen.append(event.type))
        views.transition("view", target, "edge")
        assert seen == expected
        assert set(seen) <= valid_types
