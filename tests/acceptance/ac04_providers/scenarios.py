"""AC-04 scenario definitions: provider FSM and freshness presentation.

Two F0 scenarios jointly realize catalog scenario AC-04 (Table 16.7, AC-DATA
family): ``AC-04-FSM`` proves the eight-state machine of [file 06, Tables
7.2/7.3] end to end over the scripted conformance fault matrix — normal,
slow, stale, degraded, error, recovering, flooding, crashing, retry/probe
arcs, and restart — with every observed transition published as a bindable
``provider.state.changed`` event; ``AC-04-FRESHNESS`` proves the Table 7.20
four-state freshness mapping with last-good retention and monochrome-safe,
pairwise-distinct presentation (AVUI-DAT-038) plus the monotonic-window and
binding-override rules (AVUI-DAT-039).

Both scenarios run on the real ``Application``/``ProviderManager`` substrate
under a ``VirtualClock`` injected as the F0 runner clock: recorded inputs,
deterministic virtual time, headless observables, no wall clock.
"""

from __future__ import annotations

from itertools import pairwise
from typing import Any

import avui
from avui.backend import CapabilityProfile, ColorCapabilities, ColorLevel
from avui.data import (
    ProviderConfig,
    ProviderError,
    ProviderManager,
    ProviderState,
    RetryConfig,
    StaticProvider,
    TestProvider,
    TestStep,
    TestStepKind,
    evaluate_freshness,
    evaluate_provider_freshness,
)
from avui.data.freshness import presentation_for_evaluation
from avui.runtime import Application, VirtualClock
from avui.widget import PresentationState
from framework.environment import capture_local_environment
from framework.registry import ScenarioDefinition, ScenarioRegistry, Step
from framework.runner import run_scenario

from .fixtures import (
    TABLE_7_3_LEGAL_TRANSITIONS,
    FsmFixture,
    implemented_legal_pairs,
    placeholder_canvas_rows,
    table_7_3_pairs,
)

PROFILE = "TP-HEADLESS-80x24"
MILESTONE = "M7"
MEMORY_MIB = 64_248

EXPECTED_FSM_TRANSITIONS: dict[str, list[list[str]]] = {
    "normal": [
        ["created", "starting", "start"],
        ["starting", "ready", "ready"],
    ],
    "slow": [
        ["created", "starting", "start"],
        ["starting", "ready", "ready"],
    ],
    "stale": [
        ["created", "starting", "start"],
        ["starting", "ready", "ready"],
        ["ready", "stale", "stale-after"],
        ["stale", "ready", "good-sample"],
        # The post-recovery sample re-arms the stale window; the run keeps
        # advancing past it, so the provider demonstrably goes stale again.
        ["ready", "stale", "stale-after"],
    ],
    "degraded-recover": [
        ["created", "starting", "start"],
        ["starting", "ready", "ready"],
        ["ready", "degraded", "recoverable-failure"],
        ["degraded", "ready", "recovery"],
    ],
    "retry-failed-recover": [
        ["created", "starting", "start"],
        ["starting", "ready", "ready"],
        ["ready", "degraded", "recoverable-failure"],
        ["degraded", "failed", "max-failures"],
        ["failed", "ready", "probe-success"],
    ],
    "crash": [
        ["created", "starting", "start"],
        ["starting", "ready", "ready"],
        ["ready", "degraded", "recoverable-failure"],
        ["degraded", "failed", "max-failures"],
    ],
    "faults": [
        ["created", "starting", "start"],
        ["starting", "ready", "ready"],
        ["ready", "degraded", "recoverable-failure"],
        ["degraded", "ready", "recovery"],
        ["ready", "degraded", "recoverable-failure"],
        ["degraded", "ready", "recovery"],
        ["ready", "degraded", "recoverable-failure"],
        ["degraded", "ready", "recovery"],
    ],
    "flood": [
        ["created", "starting", "start"],
        ["starting", "ready", "ready"],
    ],
    "pull-probe": [
        ["created", "starting", "start"],
        ["starting", "ready", "ready"],
        ["ready", "degraded", "recoverable-failure"],
        ["degraded", "failed", "max-failures"],
        ["failed", "degraded", "probe"],
        ["degraded", "ready", "recovery"],
    ],
    "restart": [
        ["created", "starting", "start"],
        ["starting", "ready", "ready"],
    ],
}

# Raised by the explicit stop/start cycle in the restart step, after the two
# startup transitions above.
RESTART_CYCLE_TRANSITIONS = [
    ["ready", "stopping", "stop-request"],
    ["stopping", "stopped", "teardown-complete"],
    ["stopped", "starting", "restart"],
    ["starting", "ready", "ready"],
]

MARKER_BY_STATE = {
    PresentationState.LOADING: "loading…",
    PresentationState.STALE: "(stale)",
    PresentationState.DEGRADED: "(degraded)",
    PresentationState.ERROR: "(error)",
}

TABLE_7_3_PAIR_SET = {
    (source.value, target.value)
    for source, targets in TABLE_7_3_LEGAL_TRANSITIONS.items()
    for target in targets
}


def ac04_environment() -> dict[str, Any]:
    return capture_local_environment(
        hardware_class="local-workstation",
        memory_mib=MEMORY_MIB,
        terminal_profile=PROFILE,
        limits={"step_timeout_ms": 120_000},
        dependencies=[{"name": "avui", "version": avui.__version__}],
    )


class FreshnessFixture:
    """Providers parked in each Table 7.20 row under virtual time."""

    def __init__(self) -> None:
        self.clock = VirtualClock()
        self.application = Application("ac04-fresh", self.clock)
        self.manager = ProviderManager(self.application)
        self.providers: dict[str, Any] = {}
        self._add(
            TestProvider(
                ProviderConfig("fresh", stale_after_ms=5000),
                (
                    TestStep(0, TestStepKind.EMIT_VALUE, value={"v": 1}),
                    TestStep(1000, TestStepKind.EMIT_VALUE, value={"v": 2}),
                    TestStep(1000, TestStepKind.EMIT_VALUE, value={"v": 3}),
                    TestStep(60000, TestStepKind.WAIT),
                ),
            )
        )
        self._add(
            TestProvider(
                ProviderConfig("no-sample", stale_after_ms=1000),
                (TestStep(60000, TestStepKind.WAIT),),
            )
        )
        self._add(
            TestProvider(
                ProviderConfig("degraded", retry=RetryConfig(max_failures=9)),
                (
                    TestStep(0, TestStepKind.EMIT_VALUE, value={"v": 1}),
                    TestStep(
                        1000,
                        TestStepKind.EMIT_DEGRADED,
                        value={"v": 2},
                        error="partial",
                        malformed=2,
                    ),
                    TestStep(60000, TestStepKind.WAIT),
                ),
            )
        )
        self._add(
            TestProvider(
                ProviderConfig("failed", retry=RetryConfig(max_failures=2)),
                (
                    TestStep(0, TestStepKind.EMIT_VALUE, value={"v": 1}),
                    TestStep(1000, TestStepKind.EMIT_ERROR, error="exit 3"),
                    TestStep(1000, TestStepKind.EMIT_ERROR, error="exit 3"),
                    TestStep(60000, TestStepKind.WAIT),
                ),
            )
        )

    def _add(self, provider: Any) -> None:
        self.manager.add(provider)
        self.providers[provider.id] = provider

    def drain(self) -> None:
        self.application.drain(4096)

    def close(self) -> None:
        self.manager.stop_all()
        self.drain()
        self.manager.close()


def _presentation(provider: Any, now_ms: int) -> str:
    return presentation_for_evaluation(
        evaluate_provider_freshness(provider, now_ms)
    ).value


def build_fsm_scenario(run: FsmFixture) -> ScenarioDefinition:
    fixture: dict[str, Any] = {"run": run}

    def setup(context: Any) -> None:
        del context

    def run_matrix(context: Any) -> None:
        run: FsmFixture = fixture["run"]
        for _ in range(36):
            context.advance(250)
            run.drain()
        fixture["transitions"] = run.log.rows()
        fixture["types"] = run.log.event_types()
        fixture["sequences"] = run.log.sequences()
        fixture["flood_samples"] = list(run.flood_samples)
        fixture["subscribed_states"] = list(run.subscribed_states)
        for name, expected in EXPECTED_FSM_TRANSITIONS.items():
            context.assert_equal(
                f"fsm-transitions-{name}",
                expected,
                run.log.for_provider(name),
            )

    def table_73_legality(context: Any) -> None:
        context.assert_equal(
            "legal-transitions-match-table-7-3",
            table_7_3_pairs(),
            implemented_legal_pairs(),
        )
        observed = {
            (row["from"].upper(), row["to"].upper())
            for row in fixture["transitions"]
        }
        context.assert_equal(
            "observed-transitions-all-legal",
            [],
            sorted(f"{source}->{target}" for source, target in observed - TABLE_7_3_PAIR_SET),
        )
        rejected: list[list[str]] = []
        created = StaticProvider(ProviderConfig("reject-probe"), 0)
        for operation in (created.note_stale, created.mark_ready):
            try:
                operation()
            except ProviderError as error:
                rejected.append(
                    [type(error).__name__, error.current_state, error.code]
                )
        context.assert_equal(
            "illegal-transitions-rejected-with-diagnosis",
            [
                ["ProviderError", "CREATED", "io.provider_invalid_state"],
                ["ProviderError", "CREATED", "io.provider_invalid_state"],
            ],
            rejected,
        )

    def state_events_bindable(context: Any) -> None:
        context.assert_equal(
            "state-event-type",
            ["provider.state.changed"],
            sorted(set(fixture["types"])),
        )
        sequences = fixture["sequences"]
        context.assert_equal(
            "state-event-sequences-strictly-increasing",
            True,
            all(left < right for left, right in pairwise(sequences)),
        )
        context.assert_equal(
            "lane-bound-state-subscription-delivers-stream",
            EXPECTED_FSM_TRANSITIONS["normal"],
            [
                [row["from"], row["to"], row["reason"]]
                for row in (
                    {
                        "provider": event.payload["provider_id"],
                        "from": event.payload["from"],
                        "to": event.payload["to"],
                        "reason": event.payload["reason"],
                    }
                    for event in fixture["subscribed_states"]
                )
                if row["provider"] == "normal"
            ],
        )
        # Table 7.16 stage 3 under flood: each 60-sample burst posts to the
        # provider lane, where same-key coalescing keeps the latest value and
        # counts every folded message — nothing is silently lost.
        from avui.runtime import Lane

        counters = fixture["run"].application.queue.counters(Lane.PROVIDER)
        context.assert_equal(
            "flood-coalesced-to-latest-per-wave",
            {"delivered_values": [59, 59, 59, 59], "posted_samples": 4},
            {
                "delivered_values": fixture["flood_samples"],
                "posted_samples": fixture["run"].counters("flood")["samples"],
            },
        )
        context.assert_equal(
            "flood-lane-coalescing-counted",
            {"coalesced": 236, "dropped": 0},
            {"coalesced": counters.coalesced, "dropped": counters.dropped},
        )
        context.assert_equal(
            "flood-last-good-value",
            {"flood": 59},
            fixture["run"].providers["flood"].last_good_value,
        )

    def restart_and_teardown(context: Any) -> None:
        run: FsmFixture = fixture["run"]
        run.restart_cycle("restart")
        context.assert_equal(
            "restart-cycle-transitions",
            RESTART_CYCLE_TRANSITIONS,
            run.log.for_provider("restart")[2:],
        )
        context.assert_equal(
            "restart-counter-incremented",
            1,
            run.counters("restart")["restarts"],
        )
        context.assert_equal(
            "pull-probe-counters",
            {"failures": 2, "polls": 3, "probes": 1},
            {
                name: run.counters("pull-probe")[name]
                for name in ("failures", "polls", "probes")
            },
        )

    def cleanup(context: Any) -> None:
        del context
        run: FsmFixture = fixture["run"]
        run.close()
        assert run.manager.closed
        assert all(
            run.state_of(identifier) == "STOPPED" for identifier in run.providers
        )
        fixture.clear()

    return ScenarioDefinition(
        id="AC-04-FSM",
        title="Provider lifecycle FSM over the scripted conformance fault matrix",
        family="AC-DATA",
        requirements=(
            "AVUI-DAT-002",
            "AVUI-DAT-006",
            "AVUI-DAT-007",
            "AVUI-DAT-008",
            "AVUI-DAT-011",
            "AVUI-TEST-029",
            "AVUI-TEST-032",
        ),
        profile=PROFILE,
        implementation="python",
        capabilities=("virtual-time",),
        setup=setup,
        steps=(
            Step(id="run-fsm-matrix", run=run_matrix),
            Step(id="table-7-3-legality", run=table_73_legality),
            Step(id="state-events-bindable", run=state_events_bindable),
            Step(id="restart-and-teardown", run=restart_and_teardown),
        ),
        cleanup=cleanup,
        timeout_ms=60_000,
    )


def build_freshness_scenario(run: FreshnessFixture) -> ScenarioDefinition:
    fixture: dict[str, Any] = {"run": run}

    def setup(context: Any) -> None:
        del context

    def drive_states(context: Any) -> None:
        run: FreshnessFixture = fixture["run"]
        context.assert_equal(
            "created-maps-to-loading",
            "loading",
            _presentation(run.providers["fresh"], 0),
        )
        run.manager.start_all()
        for _ in range(10):
            context.advance(250)
            run.drain()
        context.assert_equal(
            "checkpoint-states",
            {
                "degraded": "DEGRADED",
                "failed": "FAILED",
                "fresh": "READY",
                "no-sample": "READY",
            },
            {
                name: provider.state.value
                for name, provider in run.providers.items()
            },
        )

    def table_20_mapping(context: Any) -> None:
        run: FreshnessFixture = fixture["run"]
        context.assert_equal(
            "table-7-20-presentations",
            {
                "degraded": "degraded",
                "failed": "error",
                "fresh": "normal",
                "no-sample": "loading",
            },
            {
                name: _presentation(provider, run.clock.now_ms)
                for name, provider in run.providers.items()
            },
        )
        context.advance(5500)
        run.drain()
        fresh = run.providers["fresh"]
        context.assert_equal(
            "fresh-goes-stale-after-window",
            "STALE",
            fresh.state.value,
        )
        context.assert_equal(
            "stale-presentation-from-state",
            "stale",
            _presentation(fresh, run.clock.now_ms),
        )
        evaluation = evaluate_provider_freshness(fresh, run.clock.now_ms)
        # Sample timers quantize to the 250 ms advance chunks: the third
        # good sample lands at t=2250, so at t=8000 the monotonic age is
        # exactly 5750 ms (AVUI-DAT-039: age is last-good-timestamp based).
        context.assert_equal(
            "stale-age-from-monotonic-timestamp",
            {"age_ms": 5750, "no_sample": False},
            {"age_ms": evaluation.age_ms, "no_sample": evaluation.no_sample},
        )
        context.assert_equal(
            "no-sample-never-stale-before-first-good-sample",
            "loading",
            _presentation(run.providers["no-sample"], run.clock.now_ms),
        )

    def last_good_retention(context: Any) -> None:
        run: FreshnessFixture = fixture["run"]
        for name, value in (("fresh", {"v": 3}), ("degraded", {"v": 1}),
                            ("failed", {"v": 1})):
            provider = run.providers[name]
            context.assert_equal(
                f"last-good-retained-{name}",
                {"has": True, "value": value},
                {
                    "has": provider.has_good_sample,
                    "value": provider.last_good_value,
                },
            )

    def binding_window_precedence(context: Any) -> None:
        provider_window = evaluate_freshness(
            ProviderState.READY, True, 1000, 3000, None, 10000
        )
        binding_window = evaluate_freshness(
            ProviderState.READY, True, 1000, 3000, 1500, 10000
        )
        context.assert_equal(
            "provider-window-not-yet-stale",
            {"effective": 10000, "freshness": "good"},
            {
                "effective": provider_window.effective_stale_after_ms,
                "freshness": provider_window.freshness.value,
            },
        )
        context.assert_equal(
            "binding-window-takes-precedence",
            {"effective": 1500, "freshness": "stale"},
            {
                "effective": binding_window.effective_stale_after_ms,
                "freshness": binding_window.freshness.value,
            },
        )

    def mono_distinctness(context: Any) -> None:
        rows = {
            state.value: "\n".join(placeholder_canvas_rows(state))
            for state in MARKER_BY_STATE
        }
        for state, marker in MARKER_BY_STATE.items():
            context.assert_equal(
                f"mono-marker-present-{state.value}",
                True,
                marker in rows[state.value],
            )
        states = sorted(rows)
        observed_pairs = [
            [left, right, rows[left] != rows[right]]
            for index, left in enumerate(states)
            for right in states[index + 1 :]
        ]
        context.assert_equal(
            "mono-presentation-pairwise-distinct",
            [[left, right, True] for left, right, _ in observed_pairs],
            observed_pairs,
        )
        mono = CapabilityProfile(
            color=ColorCapabilities(ColorLevel.MONO, True, False),
        )
        context.assert_equal(
            "mono-profile-declares-no-color",
            "mono",
            mono.to_json()["color"]["level"],
        )

    def cleanup(context: Any) -> None:
        del context
        run: FreshnessFixture = fixture["run"]
        run.close()
        assert run.manager.closed
        fixture.clear()

    return ScenarioDefinition(
        id="AC-04-FRESHNESS",
        title="Table 7.20 freshness mapping, last-good retention, mono distinctness",
        family="AC-DATA",
        requirements=(
            "AVUI-DAT-008",
            "AVUI-DAT-038",
            "AVUI-DAT-039",
            "AVUI-TEST-029",
            "AVUI-TEST-032",
        ),
        profile=PROFILE,
        implementation="python",
        capabilities=("virtual-time",),
        setup=setup,
        steps=(
            Step(id="drive-fsm-under-virtual-time", run=drive_states),
            Step(id="table-7-20-mapping", run=table_20_mapping),
            Step(id="last-good-retention", run=last_good_retention),
            Step(id="binding-window-precedence", run=binding_window_precedence),
            Step(id="mono-distinctness", run=mono_distinctness),
        ),
        cleanup=cleanup,
        timeout_ms=60_000,
    )


def build_registry(
    *,
    fsm: FsmFixture | None = None,
    freshness: FreshnessFixture | None = None,
) -> ScenarioRegistry:
    registry = ScenarioRegistry()
    registry.register(build_fsm_scenario(fsm or FsmFixture()))
    registry.register(build_freshness_scenario(freshness or FreshnessFixture()))
    return registry


def run_ac04_scenario(scenario_id: str, **kwargs: Any) -> dict[str, Any]:
    """Run one AC-04 scenario with its fixture clock wired as the runner clock.

    The scenario steps advance virtual time through the F0 context; that only
    drives provider timers when the injected clock is the fixture's own
    ``VirtualClock``, so this helper owns fixture construction and clock
    injection instead of each caller.
    """

    fsm: FsmFixture | None = None
    freshness: FreshnessFixture | None = None
    if scenario_id == "AC-04-FSM":
        fsm = FsmFixture()
        clock = fsm.clock
    elif scenario_id == "AC-04-FRESHNESS":
        freshness = FreshnessFixture()
        clock = freshness.clock
    else:
        raise ValueError(f"unknown AC-04 scenario {scenario_id!r}")
    return run_scenario(
        build_registry(fsm=fsm, freshness=freshness),
        scenario_id,
        environment=ac04_environment(),
        current_milestone=MILESTONE,
        supported_capabilities=("headless", "virtual-time"),
        clock=clock,
        **kwargs,
    )


__all__ = [
    "MILESTONE",
    "PROFILE",
    "ac04_environment",
    "build_freshness_scenario",
    "build_fsm_scenario",
    "build_registry",
    "run_ac04_scenario",
]
