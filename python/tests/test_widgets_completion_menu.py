"""Completion menu (AVUI-WID-061): ChoiceSurface popup with bounded height and
scrolling, consuming the shared completion service (WID-060)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest

from avui.commands import CommandRegistry
from avui.core import Point, Rect, Size
from avui.events import EventRouter
from avui.focus import FocusManager, ScopeConfig, TrapState
from avui.input.completion import (
    DEADLINE_CODE,
    PROVIDER_FAILED_CODE,
    CompletionCandidate,
    CompletionRegistration,
    CompletionRegistry,
    CompletionResult,
    CompletionService,
)
from avui.runtime import (
    Event,
    EventEmitter,
    RuntimeQueue,
    Scheduler,
    VirtualClock,
)
from avui.widget import WidgetConfig, WidgetTree, WidgetTreeConfig
from avui.widgets import (
    MAX_POPUP_ROWS,
    CompletionMenu,
    CompletionMenuConfig,
)


def _constant_adapter(candidates: list[str]) -> Any:
    def adapter(request: Any, sink: Any) -> None:
        sink(
            CompletionResult.success(
                [CompletionCandidate(text) for text in candidates]
            )
        )

    return adapter


class _Capture:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, Any]] = []

    def __call__(self, request: Any, sink: Any) -> None:
        self.calls.append((request, sink))


class _Hang:
    def __call__(self, request: Any, sink: Any) -> None:
        return None


class _Raise:
    def __call__(self, request: Any, sink: Any) -> None:
        raise RuntimeError("menu provider exploded")


@dataclass(slots=True)
class MenuHarness:
    menu: CompletionMenu
    tree: WidgetTree
    queue: RuntimeQueue
    clock: VirtualClock
    scheduler: Scheduler
    emitter: EventEmitter
    focus: FocusManager
    router: EventRouter
    widget_events: list[Event]
    diagnostics: list[str]
    capture: _Capture | None = None
    viewport: Size = Size(48, 14)

    def key(self, value: str) -> Event:
        return self.emitter.emit(
            "input.key.pressed", {"key": value, "repeat": False}
        )

    def drain(self) -> None:
        self.queue.drain()
        self.queue.drain()

    def accessible_keys(self) -> tuple[int, list[str]]:
        report = self.menu.inspect()
        choice = report["choice"]
        items = report["accessibility"]["items"]
        return choice["visible_items"], [item["key"] for item in items]


def menu_harness(
    *,
    adapter: Any = None,
    capture: _Capture | None = None,
    service: CompletionService | None = None,
    menu_config: CompletionMenuConfig | None = None,
    adapter_name: str = "corpus.menu",
    extra_adapters: dict[str, Any] | None = None,
) -> MenuHarness:
    queue = RuntimeQueue()
    clock = VirtualClock()
    scheduler = Scheduler(clock, queue)
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    emitter = EventEmitter(next_sequence, clock, "completion-menu-test")
    commands = CommandRegistry(emitter)
    focus = FocusManager(emitter)
    router = EventRouter(emitter, commands)
    router.set_focus_manager(focus)
    widget_events: list[Event] = []
    diagnostics: list[str] = []
    if service is None:
        registry = CompletionRegistry()
        if adapter is None and capture is None:
            capture = _Capture()
        if adapter is None and capture is not None:
            adapter = capture
        if adapter is not None:
            registry.add(
                CompletionRegistration(
                    adapter_name, "menu.provider", adapter
                )
            )
        if capture is not None and capture is not adapter:
            registry.add(
                CompletionRegistration(
                    f"{adapter_name}-capture", "menu.provider", capture
                )
            )
        for extra_name, extra_adapter in (extra_adapters or {}).items():
            registry.add(
                CompletionRegistration(
                    extra_name, "menu.provider", extra_adapter
                )
            )
        service = CompletionService(registry)
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            scheduler=scheduler,
            command_registry=commands,
            focus_manager=focus,
            router=router,
            event_sink=widget_events.append,
            diagnostic_sink=diagnostics.append,
            completion_service=service,
        )
    )
    menu = CompletionMenu(
        WidgetConfig("menu"),
        None,
        menu_config
        if menu_config is not None
        else CompletionMenuConfig(completion_adapter=adapter_name),
    )
    tree.mount_root(menu)
    menu.measure(Size(20, 1))
    menu.arrange(Rect.from_xywh(1, 1, 20, 1))
    queue.drain()
    focus.push_scope(ScopeConfig("main", menu))
    assert focus.request_focus(menu, "test") or focus.focused is menu
    return MenuHarness(
        menu,
        tree,
        queue,
        clock,
        scheduler,
        emitter,
        focus,
        router,
        widget_events,
        diagnostics,
        capture,
    )


def events_of_type(widget_events: list[Event], name: str) -> list[Event]:
    return [event for event in widget_events if event.type == name]


def test_menu_config_and_properties_are_bounded() -> None:
    with pytest.raises(Exception, match="stable name"):
        CompletionMenuConfig(completion_adapter="bad name")
    with pytest.raises(Exception, match="completion_budget_ms"):
        CompletionMenuConfig(completion_budget_ms=0)
    with pytest.raises(Exception, match="completion_candidates"):
        CompletionMenuConfig(completion_candidates=1001)
    harness = menu_harness(adapter=_constant_adapter(["a"]))
    assert harness.menu.completion_budget_ms == 200
    assert harness.menu.completion_candidates == 200
    assert harness.menu.completion_adapter == "corpus.menu"
    # Config-eligible properties mirror the composer's declarative seam.
    assert harness.menu.properties.assign_config(
        "completion_budget_ms", 5000
    )
    assert harness.menu.completion_budget_ms == 5000
    with pytest.raises(Exception, match="completion_budget_ms"):
        harness.menu.properties.assign_config("completion_budget_ms", 5001)
    with pytest.raises(Exception, match="completion_candidates"):
        harness.menu.set_completion_candidates(0)
    assert harness.menu.completion_adapter == "corpus.menu"
    # Setting the same value is an unchanged no-op; a new name lands.
    assert not harness.menu.set_completion_adapter("corpus.menu")
    assert harness.menu.set_completion_adapter("other.name")
    assert harness.menu.completion_adapter == "other.name"
    with pytest.raises(Exception, match="string"):
        harness.menu.set_completion_adapter(1)  # type: ignore[arg-type]
    with pytest.raises(Exception, match="integer"):
        harness.menu.set_completion_budget_ms("x")  # type: ignore[arg-type]


def test_menu_opens_with_candidates_bounded_height_and_scrolling() -> None:
    labels = [f"item-{index:02d}" for index in range(20)]
    harness = menu_harness(adapter=_constant_adapter(labels))
    menu = harness.menu
    assert menu.request_completion("ite")
    harness.drain()
    assert menu.popup_open
    assert harness.focus.trap_state is TrapState.TRAPPED
    # The model holds every candidate, but the popup paints a bounded window.
    visible, accessible = harness.accessible_keys()
    assert visible == 20
    assert len(accessible) == MAX_POPUP_ROWS
    assert accessible[0] == "0"
    # Scrolling: driving the cursor past the bounded window advances it.
    for _ in range(15):
        harness.router.dispatch_input(harness.key("Down"))
        harness.drain()
    visible, accessible = harness.accessible_keys()
    assert visible == 20
    assert len(accessible) == MAX_POPUP_ROWS
    assert accessible[0] == "4", "popup window did not scroll with cursor"
    report = menu.inspect()["choice"]
    assert report["open"] and report["visible_items"] == 20
    assert menu.dismiss_popup()
    assert not menu.popup_open


def test_menu_accept_emits_invoked_and_accepted_events() -> None:
    harness = menu_harness(
        adapter=_constant_adapter(["alpha", "beta", "gamma"])
    )
    menu = harness.menu
    assert menu.request_completion("a")
    harness.drain()
    assert menu.popup_open
    harness.router.dispatch_input(harness.key("Down"))
    harness.drain()
    harness.router.dispatch_input(harness.key("Enter"))
    harness.drain()
    assert not menu.popup_open
    invoked = events_of_type(harness.widget_events, "menu.invoked")
    accepted = events_of_type(harness.widget_events, "completion.accepted")
    assert len(invoked) == 1
    assert invoked[0].payload["key"] == "1"
    assert len(accepted) == 1
    assert accepted[0].payload == {
        "key": "1",
        "text": "beta",
        "detail": "",
        "index": 1,
    }


def test_menu_carries_candidate_detail_records() -> None:
    def adapter(request: Any, sink: Any) -> None:
        sink(
            CompletionResult.success(
                [
                    CompletionCandidate("alpha", "first choice"),
                    CompletionCandidate("beta", "second choice"),
                ]
            )
        )

    harness = menu_harness(adapter=adapter)
    menu = harness.menu
    assert menu.request_completion("a")
    harness.drain()
    assert menu.popup_open
    records = menu.model.records
    assert [record["detail"] for record in records] == [
        "first choice",
        "second choice",
    ]
    harness.router.dispatch_input(harness.key("Enter"))
    harness.drain()
    accepted = events_of_type(harness.widget_events, "completion.accepted")
    assert accepted[0].payload["text"] == "alpha"
    assert accepted[0].payload["detail"] == "first choice"


def test_menu_stays_closed_on_deadline_failure() -> None:
    harness = menu_harness(
        adapter=_Hang(),
        menu_config=CompletionMenuConfig(
            completion_adapter="corpus.menu", completion_budget_ms=50
        ),
    )
    menu = harness.menu
    assert menu.request_completion("slow")
    harness.drain()
    assert not menu.popup_open
    harness.clock.advance_ms(60)
    harness.scheduler.run_due()
    harness.drain()
    assert not menu.popup_open
    failure = menu.completion_failure
    assert failure is not None and failure.code == DEADLINE_CODE
    assert failure.context["provider_id"] == "menu.provider"
    assert failure.context["budget_ms"] == 50
    assert events_of_type(harness.widget_events, "completion.accepted") == []
    assert "completion-deadline" in failure.serialize()


def test_menu_stays_closed_on_provider_failure() -> None:
    harness = menu_harness(adapter=_Raise())
    menu = harness.menu
    assert menu.request_completion("boom") is False
    harness.drain()
    assert not menu.popup_open
    failure = menu.completion_failure
    assert failure is not None and failure.code == PROVIDER_FAILED_CODE
    assert events_of_type(harness.widget_events, "completion.accepted") == []


def test_menu_stays_closed_without_candidates() -> None:
    harness = menu_harness(adapter=_constant_adapter([]))
    menu = harness.menu
    assert menu.request_completion("zzz")
    harness.drain()
    assert not menu.popup_open
    assert menu.model.records == ()


def test_menu_requires_service_and_registered_adapter() -> None:
    # An empty service mounts cleanly but accepts no requests.
    harness = menu_harness(service=CompletionService())
    menu = harness.menu
    assert menu.completion_session is not None
    assert not menu.request_completion("q")
    harness.drain()
    assert any(
        "did not accept the request" in message
        for message in harness.diagnostics
    )
    # A tree without any completion service diagnoses on mount.
    queue = RuntimeQueue()
    clock = VirtualClock()
    scheduler = Scheduler(clock, queue)
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    emitter = EventEmitter(next_sequence, clock, "menu-no-service")
    commands = CommandRegistry(emitter)
    focus = FocusManager(emitter)
    router = EventRouter(emitter, commands)
    router.set_focus_manager(focus)
    diagnostics: list[str] = []
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            scheduler=scheduler,
            command_registry=commands,
            focus_manager=focus,
            router=router,
            diagnostic_sink=diagnostics.append,
        )
    )
    menu = CompletionMenu(WidgetConfig("menu"))
    tree.mount_root(menu)
    queue.drain()
    assert menu.completion_session is None
    assert not menu.request_completion("q")
    assert any(
        "completion service" in message for message in diagnostics
    )


def test_superseded_menu_request_drops_stale_result() -> None:
    capture = _Capture()
    harness = menu_harness(capture=capture)
    menu = harness.menu
    assert menu.request_completion("first")
    assert menu.request_completion("second")
    harness.drain()
    assert not menu.popup_open
    assert len(capture.calls) == 2
    first_request, first_sink = capture.calls[0]
    _second_request, second_sink = capture.calls[1]
    first_sink(CompletionResult.success((CompletionCandidate("stale"),)))
    harness.drain()
    assert not menu.popup_open
    second_sink(
        CompletionResult.success((CompletionCandidate("fresh"),))
    )
    harness.drain()
    assert menu.popup_open
    assert [record["label"] for record in menu.model.records] == ["fresh"]


def test_open_popup_is_dismissed_when_a_new_request_is_issued() -> None:
    capture = _Capture()
    harness = menu_harness(
        adapter=_constant_adapter(["alpha", "beta"]),
        capture=capture,
    )
    menu = harness.menu
    assert menu.request_completion("a")
    harness.drain()
    assert menu.popup_open
    # A new request supersedes: the popup closes and stays closed until a
    # fresh result arrives.
    menu.set_completion_adapter("corpus.menu-capture")
    assert menu.request_completion("al")
    harness.drain()
    assert not menu.popup_open
    _request, sink = capture.calls[-1]
    sink(CompletionResult.success((CompletionCandidate("alpha"),)))
    harness.drain()
    assert menu.popup_open


def test_unmount_and_dispose_close_the_session() -> None:
    capture = _Capture()
    harness = menu_harness(capture=capture)
    menu = harness.menu
    session = menu.completion_session
    assert session is not None
    assert menu.request_completion("q")
    assert session.pending_request_id is not None
    harness.tree.unmount(menu.identifier)
    harness.drain()
    assert session.pending_request_id is None
    assert not session.closed
    menu.on_dispose()
    assert session.closed
