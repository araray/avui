"""AC-23 (AC-RUN) acceptance scenario pack: worker controls.

The stop-one-worker-by-ID scenario of spec 17-async-workers (RUN-048/053):
a real headless application admits three scoped blocking workers with distinct
names and groups through one scope context, stops exactly the middle one by
its public handle ID from that same scope, and requires that only that
worker ends while its neighbours are untouched; the application shutdown
then joins every worker thread before exiting clean.
"""

from __future__ import annotations

import asyncio
from threading import Event
from typing import Any

from framework.registry import ScenarioDefinition, ScenarioRegistry, Step
from framework.runner import ScenarioContext

FAMILY = "AC-RUN"
PROFILE = "TP-HEADLESS-80x24"
MILESTONE = "M8"

WORKER_TAGS = ("alpha", "beta", "gamma")
WORKER_GROUPS = ("render", "net", "io")


def build_registry() -> ScenarioRegistry:
    registry = ScenarioRegistry()
    registry.register(_stop_one_worker_scenario())
    return registry


def _stop_one_worker_scenario() -> ScenarioDefinition:
    state: dict[str, Any] = {}

    def setup(context: ScenarioContext) -> None:
        state["loop"] = asyncio.new_event_loop()
        state["release"] = Event()

    async def _await_state(handle: Any, expected: str) -> bool:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 5.0
        while loop.time() < deadline:
            if handle.state.value == expected:
                return True
            await asyncio.sleep(0.001)
        return handle.state.value == expected

    def start_three_workers(context: ScenarioContext) -> None:
        async def flow() -> None:
            from avui import Application
            from avui.backend import HeadlessBackend
            from avui.runtime import AppState, VirtualClock
            from avui.widgets import Label

            app = Application(
                id="ac23-stop-one-worker",
                backend=HeadlessBackend(),
                clock=VirtualClock(),
                blocking_workers=3,
            )
            app.set_root(Label("worker controls"))
            running = asyncio.create_task(app.run_until_stopped())
            while app.state is AppState.CREATED:
                await asyncio.sleep(0)
            if app.state is not AppState.RUNNING:
                raise AssertionError(f"application state is {app.state!r}")
            state["app"] = app
            state["running"] = running

            def blocking_work(tag: str, release: Event) -> str:
                assert release.wait(5.0), f"{tag} release timeout"
                return f"{tag}-result"

            handles = []
            for index, tag in enumerate(WORKER_TAGS):
                handles.append(
                    await app.workers.start_blocking(
                        blocking_work,
                        tag,
                        state["release"],
                        name=tag,
                        group=WORKER_GROUPS[index],
                    )
                )
            state["handles"] = handles
            for handle in handles:
                if not await _await_state(handle, "running"):
                    raise AssertionError(f"worker {handle.name!r} never ran")
            context.assert_equal(
                "run-048-handles-carry-identity",
                {
                    "names": list(WORKER_TAGS),
                    "groups": list(WORKER_GROUPS),
                    "one_scope": True,
                    "distinct_ids": True,
                },
                {
                    "names": [handle.name for handle in handles],
                    "groups": [handle.group for handle in handles],
                    "one_scope": (
                        handles[0].scope is handles[1].scope
                        and handles[1].scope is handles[2].scope
                    ),
                    "distinct_ids": (
                        len({handle.id for handle in handles}) == len(handles)
                        and min(handle.id for handle in handles) > 0
                    ),
                },
            )
            context.assert_equal(
                "run-055-census-projects-the-three-live-workers",
                [
                    {
                        "group": WORKER_GROUPS[index],
                        "id": handles[index].id,
                        "name": tag,
                        "state": "running",
                    }
                    for index, tag in enumerate(WORKER_TAGS)
                ],
                app.workers.worker_census()["entries"],
            )

        state["loop"].run_until_complete(flow())

    def stop_middle_by_handle_id(context: ScenarioContext) -> None:
        async def flow() -> None:
            app = state["app"]
            handles = state["handles"]
            middle = handles[WORKER_TAGS.index("beta")]

            # Same owning scope as the submissions, so this cancel is
            # authorized; a foreign scope would raise the typed refusal.
            first = middle.cancel()
            second = middle.cancel()
            context.assert_equal(
                "run-053-cancel-by-id-claims-exactly-once",
                {"ended": True, "repeat_ended": False},
                {"ended": first, "repeat_ended": second},
            )
            if not await _await_state(middle, "cancelled"):
                raise AssertionError("cancelled worker never reached CANCELLED")
            for handle in (handles[0], handles[2]):
                if not await _await_state(handle, "running"):
                    raise AssertionError("neighbour worker left RUNNING")
            context.assert_equal(
                "run-053-exactly-the-middle-worker-ended",
                {
                    "middle": "cancelled",
                    "neighbours": ["running", "running"],
                    "live": [
                        {
                            "group": handles[index].group,
                            "id": handles[index].id,
                            "name": tag,
                            "state": "running",
                        }
                        for index, tag in enumerate(WORKER_TAGS)
                        if tag != "beta"
                    ],
                },
                {
                    "middle": middle.state.value,
                    "neighbours": [
                        handles[0].state.value,
                        handles[2].state.value,
                    ],
                    "live": app.workers.worker_census()["entries"],
                },
            )

        state["loop"].run_until_complete(flow())

    def join_and_shutdown(context: ScenarioContext) -> None:
        async def flow() -> None:
            app = state["app"]
            handles = state["handles"]
            state["release"].set()
            first_result = await asyncio.wait_for(handles[0], timeout=5.0)
            third_result = await asyncio.wait_for(handles[2], timeout=5.0)
            cancelled_await_seen = False
            try:
                await asyncio.wait_for(handles[1], timeout=5.0)
            except asyncio.CancelledError:
                cancelled_await_seen = True
            context.assert_equal(
                "run-048-awaiting-handles-returns-the-work-results",
                {
                    "first": "alpha-result",
                    "third": "gamma-result",
                    "cancelled_handle_await": True,
                    "middle_state": "cancelled",
                },
                {
                    "first": first_result,
                    "third": third_result,
                    "cancelled_handle_await": cancelled_await_seen,
                    "middle_state": handles[1].state.value,
                },
            )
            context.assert_equal(
                "run-053-counters-account-the-three-calls",
                {"completed": 2, "cancelled": 1},
                {
                    "completed": app.workers.counters.completed,
                    "cancelled": app.workers.counters.cancelled,
                },
            )

            app.stop(reason="scenario complete")
            exit_code = await asyncio.wait_for(state["running"], timeout=5.0)
            context.assert_equal(
                "run-053-shutdown-joins-every-worker",
                {"exit": 0, "workers_closed": True, "live": 0},
                {
                    "exit": exit_code,
                    "workers_closed": app.workers.closed,
                    "live": app.workers.live_worker_count,
                },
            )

        state["loop"].run_until_complete(flow())

    def teardown(context: ScenarioContext) -> None:
        release = state.get("release")
        if release is not None:
            release.set()
        loop = state.pop("loop", None)
        if loop is None or loop.is_closed():
            return
        running = state.get("running")
        app = state.get("app")
        try:
            if running is not None and not running.done():
                if app is not None:
                    app.stop(reason="scenario teardown")
                loop.run_until_complete(running)
        finally:
            loop.close()

    return ScenarioDefinition(
        id="AC-RUN-STOP-ONE-WORKER",
        title="Stop exactly one scoped worker by its public handle ID",
        family=FAMILY,
        requirements=("AVUI-RUN-048", "AVUI-RUN-053"),
        profile=PROFILE,
        implementation="python",
        capabilities=("headless", "virtual-time"),
        setup=setup,
        steps=(
            Step(id="start-three-workers", run=start_three_workers),
            Step(id="stop-middle-by-handle-id", run=stop_middle_by_handle_id),
            Step(id="join-and-shutdown", run=join_and_shutdown),
        ),
        cleanup=teardown,
        timeout_ms=120_000,
    )


__all__ = [
    "FAMILY",
    "MILESTONE",
    "PROFILE",
    "build_registry",
]
