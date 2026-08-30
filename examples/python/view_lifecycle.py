"""Exercise atomic View switching, WIP deadlines, and retained stale state."""

from __future__ import annotations

import json

from avui.runtime import Application, Event, ViewLifecycleMode, ViewState, VirtualClock


def main() -> None:
    clock = VirtualClock()
    application = Application("view-lifecycle-example", clock)
    views = application.views
    views.set_mode(ViewLifecycleMode.ISOLATION_WARMTH)
    views.set_wip_timeout_ms(250)

    views.add(
        "dashboard",
        {
            "focus": "incident-filter",
            "scroll": {"incidents": 18},
            "selection": ["incident-1042"],
            "filters": {"severity": ["critical", "high"]},
        },
    )
    views.add(
        "worker-log",
        {
            "focus": "log-search",
            "scroll": {"lines": 320},
            "selection": [],
            "filters": {"worker": "indexer"},
        },
    )

    events: list[str] = []
    repaint_count = 0

    def observe(event: Event) -> None:
        events.append(f"{event.seq:02} {event.type:20} {event.payload['view']}")

    def repaint() -> None:
        nonlocal repaint_count
        repaint_count += 1

    views.add_event_observer(observe)
    views.set_full_damage_sink(repaint)

    for view_id in ("dashboard", "worker-log"):
        views.transition(view_id, ViewState.AVAILABLE, "worker ready")
    views.activate("dashboard", "initial route")
    views.activate("worker-log", "inspect indexing failure")

    # The inactive dashboard keeps its runtime-owned interaction state while
    # its replacement worker misses the guarded warm-up deadline.
    views.begin_wip("dashboard", "restart dashboard worker")
    clock.advance(250)
    application.drain(4096)

    preserved = views.retained_state("dashboard")
    views.transition("dashboard", ViewState.AVAILABLE, "replacement ready")
    views.mark_worker_died("dashboard", "replacement exited")

    snapshot = views.inspect()
    print(
        json.dumps(
            {
                "active_view": views.active_view,
                "dashboard_state": views.state("dashboard").value,
                "dashboard_stale": views.stale("dashboard"),
                "preserved_focus": preserved["focus"],
                "preserved_selection": preserved["selection"],
                "full_repaints": repaint_count,
                "event_count": len(views.event_history),
                "view_inspection": snapshot["views"],
            },
            indent=2,
            sort_keys=True,
        )
    )
    print("\nLifecycle events:")
    print("\n".join(events))


if __name__ == "__main__":
    main()
