"""Deterministic AC-04 fixtures: scripted providers, FSM capture, mono paint.

Everything here runs on the real ``ProviderManager``/``Application`` substrate
under a ``VirtualClock``: no wall clock, no terminal, no subprocesses. The
scripted conformance provider (:class:`avui.data.TestProvider`) supplies the
normal/slow/stale/degraded/error/recovering/flooding/crashing fault matrix of
the catalog fixture row; a minimal scripted pull provider covers the retry/
probe arcs that only the polling path exercises. The Table 7.3 transition
table is transcribed from [file 06] so the scenario can prove the implemented
machine matches the normative one instead of comparing it to itself.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from avui.core import Point, Rect, Size
from avui.data import (
    PollResult,
    Provider,
    ProviderConfig,
    ProviderManager,
    ProviderState,
    RetryConfig,
    TestProvider,
    TestStep,
    TestStepKind,
    legal_provider_transition,
)
from avui.render import Canvas, Painter
from avui.runtime import Application, Event, VirtualClock
from avui.widget import PresentationState, WidgetConfig
from avui.widgets import TextView

# Table 7.3 of [file 06, §7.1.2]: the complete legal-transition relation,
# transcribed from the specification (including the "any non-terminal ->
# STOPPING" and "STOPPED -> STARTING" rows).
TABLE_7_3_LEGAL_TRANSITIONS: dict[ProviderState, frozenset[ProviderState]] = {
    ProviderState.CREATED: frozenset(
        {ProviderState.STARTING, ProviderState.STOPPING}
    ),
    ProviderState.STARTING: frozenset(
        {ProviderState.READY, ProviderState.FAILED, ProviderState.STOPPING}
    ),
    ProviderState.READY: frozenset(
        {ProviderState.STALE, ProviderState.DEGRADED, ProviderState.STOPPING}
    ),
    ProviderState.STALE: frozenset(
        {ProviderState.READY, ProviderState.DEGRADED, ProviderState.STOPPING}
    ),
    ProviderState.DEGRADED: frozenset(
        {ProviderState.READY, ProviderState.FAILED, ProviderState.STOPPING}
    ),
    ProviderState.FAILED: frozenset(
        {ProviderState.DEGRADED, ProviderState.READY, ProviderState.STOPPING}
    ),
    ProviderState.STOPPING: frozenset({ProviderState.STOPPED}),
    ProviderState.STOPPED: frozenset({ProviderState.STARTING}),
}


def table_7_3_pairs() -> list[list[str]]:
    """The legal transition pairs of Table 7.3 as canonical JSON rows."""

    return sorted(
        [source.value, target.value]
        for source, targets in TABLE_7_3_LEGAL_TRANSITIONS.items()
        for target in targets
    )


def implemented_legal_pairs() -> list[list[str]]:
    """The transition pairs the implementation actually permits."""

    return sorted(
        [source.value, target.value]
        for source in ProviderState
        for target in ProviderState
        if legal_provider_transition(source, target)
    )


class ScriptedPull(Provider):
    """A pull provider whose ``poll()`` walks a scripted result list."""

    def __init__(self, config: ProviderConfig, script: Sequence[PollResult]) -> None:
        super().__init__(config)
        self._script = list(script)
        self._next = 0

    def poll(self) -> PollResult:
        if self._next < len(self._script):
            selected = self._script[self._next]
            self._next += 1
            return selected
        return PollResult.good("steady")


class TransitionLog:
    """Synchronous capture of the ``provider.state.changed`` stream."""

    def __init__(self, manager: ProviderManager) -> None:
        self.events: list[Event] = []
        manager.set_state_observer(self.events.append)

    def rows(self) -> list[dict[str, Any]]:
        return [
            {
                "provider": event.payload["provider_id"],
                "from": event.payload["from"],
                "to": event.payload["to"],
                "reason": event.payload["reason"],
            }
            for event in self.events
        ]

    def for_provider(self, provider_id: str) -> list[list[str]]:
        return [
            [row["from"], row["to"], row["reason"]]
            for row in self.rows()
            if row["provider"] == provider_id
        ]

    def event_types(self) -> list[str]:
        return [event.type for event in self.events]

    def sequences(self) -> list[int]:
        return [event.seq for event in self.events]


class FsmFixture:
    """One AC-04-FSM run: ten scripted providers under one manager."""

    def __init__(self) -> None:
        self.clock = VirtualClock()
        self.application = Application("ac04-fsm", self.clock)
        self.manager = ProviderManager(self.application)
        self.log = TransitionLog(self.manager)
        self.flood_samples: list[int] = []
        self.subscribed_states: list[Event] = []
        self.providers: dict[str, Provider] = {}
        self._build_providers()
        self.manager.subscribe("flood", self._note_flood_sample)
        self.manager.subscribe_state("normal", self.subscribed_states.append)
        self.manager.start_all()

    def _add(self, provider: Provider) -> None:
        self.manager.add(provider)
        self.providers[provider.id] = provider

    def _build_providers(self) -> None:
        retry_two = RetryConfig(max_failures=2, base_ms=500, cap_ms=1000)
        self._add(
            TestProvider(
                ProviderConfig("normal"),
                (
                    TestStep(0, TestStepKind.EMIT_VALUE, value={"seq": 1}),
                    TestStep(1000, TestStepKind.EMIT_VALUE, value={"seq": 2}),
                    TestStep(1000, TestStepKind.EMIT_VALUE, value={"seq": 3}),
                ),
            )
        )
        self._add(
            TestProvider(
                ProviderConfig("slow"),
                (TestStep(5000, TestStepKind.EMIT_VALUE, value={"seq": 1}),),
            )
        )
        self._add(
            TestProvider(
                ProviderConfig("stale", stale_after_ms=2000),
                (
                    TestStep(0, TestStepKind.EMIT_VALUE, value={"seq": 1}),
                    TestStep(4000, TestStepKind.WAIT),
                    TestStep(0, TestStepKind.EMIT_VALUE, value={"seq": 2}),
                ),
            )
        )
        self._add(
            TestProvider(
                ProviderConfig("degraded-recover", retry=retry_two),
                (
                    TestStep(0, TestStepKind.EMIT_VALUE, value={"seq": 1}),
                    TestStep(
                        1000,
                        TestStepKind.EMIT_DEGRADED,
                        value={"seq": 2},
                        error="partial records",
                        malformed=3,
                    ),
                    TestStep(1000, TestStepKind.EMIT_VALUE, value={"seq": 3}),
                ),
            )
        )
        self._add(
            TestProvider(
                ProviderConfig("retry-failed-recover", retry=retry_two),
                (
                    TestStep(0, TestStepKind.EMIT_VALUE, value={"seq": 1}),
                    TestStep(1000, TestStepKind.EMIT_ERROR, error="exit 1"),
                    TestStep(1000, TestStepKind.EMIT_ERROR, error="exit 1"),
                    TestStep(1000, TestStepKind.EMIT_VALUE, value={"seq": 2}),
                ),
            )
        )
        self._add(
            TestProvider(
                ProviderConfig("crash", retry=retry_two),
                (
                    TestStep(0, TestStepKind.EMIT_VALUE, value={"seq": 1}),
                    TestStep(
                        1000,
                        TestStepKind.MID_STREAM_KILL,
                        value={"seq": 2},
                        error="worker killed",
                    ),
                    TestStep(1000, TestStepKind.EMIT_ERROR, error="spawn failed"),
                ),
            )
        )
        self._add(
            TestProvider(
                ProviderConfig("faults", retry=retry_two),
                (
                    TestStep(0, TestStepKind.EMIT_VALUE, value={"seq": 1}),
                    TestStep(1000, TestStepKind.SPAWN_FAILURE, error="enoent"),
                    TestStep(1000, TestStepKind.EMIT_VALUE, value={"seq": 2}),
                    TestStep(1000, TestStepKind.TIMEOUT, error="timeout"),
                    TestStep(1000, TestStepKind.EMIT_VALUE, value={"seq": 3}),
                    TestStep(1000, TestStepKind.OVERFLOW, error="8MiB cap"),
                    TestStep(1000, TestStepKind.EMIT_VALUE, value={"seq": 4}),
                    TestStep(1000, TestStepKind.SEQUENCE_GAP, count=3),
                    TestStep(0, TestStepKind.EMIT_VALUE, value={"seq": 5}),
                ),
            )
        )
        self._add(
            TestProvider(
                ProviderConfig("flood"),
                (
                    TestStep(1000, TestStepKind.FLOOD, count=60),
                    TestStep(1000, TestStepKind.FLOOD, count=60),
                    TestStep(1000, TestStepKind.FLOOD, count=60),
                    TestStep(1000, TestStepKind.FLOOD, count=60),
                ),
            )
        )
        self._add(
            ScriptedPull(
                ProviderConfig(
                    "pull-probe",
                    retry=retry_two,
                    interval_ms=None,
                    run_on_start=True,
                ),
                (
                    PollResult.failure("poll failed"),
                    PollResult.failure("poll failed"),
                    PollResult.good({"seq": 2}),
                ),
            )
        )
        self._add(
            TestProvider(
                ProviderConfig("restart"),
                (
                    TestStep(0, TestStepKind.EMIT_VALUE, value={"seq": 1}),
                    TestStep(50000, TestStepKind.EMIT_VALUE, value={"seq": 2}),
                ),
            )
        )

    def _note_flood_sample(self, sample: Any) -> None:
        value = sample.value
        if isinstance(value, dict) and "flood" in value:
            self.flood_samples.append(int(value["flood"]))

    def drain(self) -> None:
        self.application.drain(4096)

    def advance(self, milliseconds: int, chunk_ms: int = 250) -> None:
        """Advance virtual time in drained chunks so timers and fan-out run."""

        remaining = milliseconds
        while remaining > 0:
            step = min(chunk_ms, remaining)
            self.clock.advance(step)
            self.application.drain(4096)
            remaining -= step

    def restart_cycle(self, provider_id: str) -> None:
        self.manager.stop(provider_id)
        self.application.drain(4096)
        self.manager.start(provider_id)
        self.application.drain(4096)

    def close(self) -> None:
        self.manager.stop_all()
        self.application.drain(4096)
        self.manager.close()

    def counters(self, provider_id: str) -> dict[str, int]:
        return self.providers[provider_id].counters.to_json()

    def state_of(self, provider_id: str) -> str:
        return self.providers[provider_id].state.value


def placeholder_canvas_rows(state: PresentationState, message: str = "") -> list[str]:
    """Render one data-widget presentation state through the real pipeline.

    The TextView is a real :class:`DataWidget`; setting its presentation state
    and painting it exercises exactly the placeholder rendering path widgets
    use, so the returned text rows are the observable a monochrome user sees.
    """

    view = TextView(WidgetConfig("freshness-probe"))
    if not view.set_presentation_state(state, message):
        raise RuntimeError(f"presentation state {state} was rejected")
    view.measure(Size(40, 3))
    view.arrange(Rect.from_xywh(0, 0, 40, 3))
    canvas = Canvas(Size(40, 3))
    view.paint(Painter(canvas, canvas.bounds))
    rows = [
        "".join(canvas.cell(Point(x, y)).grapheme for x in range(40)).rstrip(" ")
        for y in range(3)
    ]
    return rows


__all__ = [
    "TABLE_7_3_LEGAL_TRANSITIONS",
    "FsmFixture",
    "ScriptedPull",
    "TransitionLog",
    "implemented_legal_pairs",
    "placeholder_canvas_rows",
    "table_7_3_pairs",
]
