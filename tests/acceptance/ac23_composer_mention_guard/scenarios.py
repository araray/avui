"""AC-23 acceptance scenario: composer mention addressing via the recorded
fallback.

Table 16.7 scenario AC-23 — the mention-by-ID user story of [part 20, D2]
through the ``AgentCompletionRegistry`` fallback that hosts keep until the
composer migrates to the shared completion service (WID-060; the AGT-025
sign-off requires these goldens first). The scenario drives the real runtime
assembly — WidgetTree + FocusManager + EventRouter + CommandRegistry on
a virtual clock — with the composer focused:

* typed characters route as ``input.text`` events through the router;
* ``Ctrl+Space`` and ``Enter`` route as real key events through the
  router into the composer's default key handler (composer.complete /
  composer.submit), and ``Ctrl+A`` selects all;
* the mention candidate is applied through the semantic command seam the
  key handler itself uses (``composer.completion.apply``; no default key
  binding exists for it today);
* submission emits ``text.submitted`` whose value embeds the stable-ID
  mention token ``@[ada:p-7f3a]``, records history, and clears the draft.

Every timestamp is virtual, so two runs of the scenario emit
byte-identical canonical result records.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from avui.commands import CommandContext, CommandRegistry, CommandStatus
from avui.events import EventRouter
from avui.focus import FocusManager, ScopeConfig
from avui.runtime import RuntimeQueue, Scheduler, VirtualClock
from avui.runtime.event import Event, EventEmitter
from avui.widget import WidgetConfig, WidgetTree, WidgetTreeConfig
from avui.widgets import (
    AgentCompletionCandidate,
    AgentCompletionRegistration,
    AgentCompletionRegistry,
    AgentCompletionResult,
    AgentComposer,
    AgentComposerConfig,
)
from framework.registry import ScenarioDefinition, ScenarioRegistry, Step
from framework.runner import ScenarioContext

SCENARIO_ID = "AC-23-MENTION-BY-ID-FALLBACK"
FAMILY = "AC-AGENT"
TERMINAL_PROFILE = "TP-HEADLESS-80x24"
REQUIREMENTS = ("AVUI-WID-069",)

MENTION_TOKEN = "@[ada:p-7f3a]"
MENTION_QUERY = "@ad"
MENTION_SUFFIX = " please run the suite"
SUBMITTED_VALUE = MENTION_TOKEN + " " + MENTION_SUFFIX


def mention_candidates() -> tuple[AgentCompletionCandidate, ...]:
    """Mention candidates whose insert_text embeds the stable agent ID."""

    return (
        AgentCompletionCandidate(MENTION_TOKEN + " ", "Ada", "persona p-7f3a"),
        AgentCompletionCandidate(
            "@[grace:p-9c21] ", "Grace (review)", "persona p-9c21"
        ),
        AgentCompletionCandidate(
            "@[tools.lint:p-0042] ", "lint tool", "tool p-0042"
        ),
    )


@dataclass(slots=True)
class ComposerMentionHarness:
    """The real single-writer runtime assembly with the composer focused."""

    queue: RuntimeQueue
    clock: VirtualClock
    scheduler: Scheduler
    emitter: EventEmitter
    commands: CommandRegistry
    focus: FocusManager
    router: EventRouter
    tree: WidgetTree
    completions: AgentCompletionRegistry
    composer: AgentComposer
    widget_events: list[Event] = field(default_factory=list)
    diagnostics: list[str] = field(default_factory=list)

    def drain(self) -> None:
        self.queue.drain()

    def dispatch(self, event: Event) -> Event:
        return self.router.dispatch_input(event)

    def key(self, name: str) -> Event:
        return self.dispatch(
            self.emitter.emit(
                "input.key.pressed", {"key": name, "repeat": False}
            )
        )

    def type(self, text: str) -> None:
        for cluster in text:
            self.dispatch(self.emitter.emit("input.text", {"text": cluster}))

    def apply(self, index: int) -> bool:
        context = CommandContext(target=self.composer)
        return (
            self.commands.invoke(
                "composer.completion.apply", {"index": index}, context
            ).status
            is CommandStatus.COMPLETED
        )

    def composer_state(self) -> dict[str, Any]:
        return self.composer.inspect()["agent_composer"]

    def submitted_values(self) -> list[str]:
        return [
            str(event.payload.get("value"))
            for event in self.widget_events
            if event.type == "text.submitted"
        ]

    def close(self) -> None:
        self.tree.shutdown_unmount_all()
        self.drain()
        self.tree.close()


def make_mention_harness() -> ComposerMentionHarness:
    queue = RuntimeQueue()
    clock = VirtualClock()
    scheduler = Scheduler(clock, queue)
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    emitter = EventEmitter(next_sequence, clock, "ac23-acceptance")
    commands = CommandRegistry(emitter)
    focus = FocusManager(emitter)
    router = EventRouter(emitter, commands)
    router.set_focus_manager(focus)
    router.set_view_id_provider(lambda: "main")

    completions = AgentCompletionRegistry()
    candidates = mention_candidates()

    def directory_adapter(
        request: Any, sink: Any
    ) -> None:
        sink(AgentCompletionResult.success(candidates))
        return None

    completions.add(
        AgentCompletionRegistration(
            "mention.directory", "mention", directory_adapter
        )
    )

    widget_events: list[Event] = []
    diagnostics: list[str] = []
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            scheduler=scheduler,
            command_registry=commands,
            focus_manager=focus,
            router=router,
            agent_completion_registry=completions,
            event_sink=widget_events.append,
            diagnostic_sink=diagnostics.append,
        )
    )
    composer = AgentComposer(
        WidgetConfig("composer"),
        AgentComposerConfig(
            completion_adapter="mention.directory",
            completion_budget_ms=25,
            completion_candidates=2,
        ),
    )
    tree.mount_root(composer)
    queue.drain()
    focus.push_scope(ScopeConfig("main", composer, composer), "scenario")
    focus.request_focus(composer, "scenario")
    return ComposerMentionHarness(
        queue=queue,
        clock=clock,
        scheduler=scheduler,
        emitter=emitter,
        commands=commands,
        focus=focus,
        router=router,
        tree=tree,
        completions=completions,
        composer=composer,
        widget_events=widget_events,
        diagnostics=diagnostics,
    )


def _mention_fallback_script() -> tuple[Any, tuple[Step, ...], Any]:
    state: dict[str, Any] = {}

    def setup(context: ScenarioContext) -> None:
        state["harness"] = make_mention_harness()

    def focused_composer(context: ScenarioContext) -> None:
        harness: ComposerMentionHarness = state["harness"]
        context.assert_equal(
            "ac23.mention.composer-focused",
            "composer",
            harness.focus.focused.identifier,
        )

    def type_mention_prefix(context: ScenarioContext) -> None:
        harness: ComposerMentionHarness = state["harness"]
        harness.type(MENTION_QUERY)
        context.assert_equal(
            "ac23.mention.prefix-typed", MENTION_QUERY, harness.composer.value
        )

    def request_mention_completion(context: ScenarioContext) -> None:
        harness: ComposerMentionHarness = state["harness"]
        harness.key("Ctrl+Space")
        harness.drain()
        completion = harness.composer_state()
        context.assert_equal(
            "ac23.mention.completion-settled", False, completion["completion_pending"]
        )
        context.assert_equal(
            "ac23.mention.candidates-truncated",
            ["Ada", "Grace (review)"],
            [entry["display"] for entry in completion["completion_results"]],
        )

    def apply_mention_candidate(context: ScenarioContext) -> None:
        harness: ComposerMentionHarness = state["harness"]
        harness.key("Ctrl+A")
        context.assert_equal(
            "ac23.mention.select-all", True, harness.composer.has_selection
        )
        context.assert_equal(
            "ac23.mention.candidate-applied", True, harness.apply(0)
        )
        context.assert_equal(
            "ac23.mention.mention-id-embedded",
            MENTION_TOKEN + " ",
            harness.composer.value,
        )
        context.assert_equal(
            "ac23.mention.candidates-cleared",
            [],
            harness.composer_state()["completion_results"],
        )

    def submit_mention_prompt(context: ScenarioContext) -> None:
        harness: ComposerMentionHarness = state["harness"]
        harness.type(MENTION_SUFFIX)
        harness.key("Enter")
        harness.drain()
        context.assert_equal(
            "ac23.mention.submitted-value",
            [SUBMITTED_VALUE],
            harness.submitted_values(),
        )
        context.assert_equal(
            "ac23.mention.history-recorded",
            (SUBMITTED_VALUE,),
            harness.composer.history,
        )
        context.assert_equal(
            "ac23.mention.draft-cleared", "", harness.composer.value
        )

    def cleanup(context: ScenarioContext) -> None:
        harness = state.pop("harness", None)
        if harness is not None:
            harness.close()

    return (
        setup,
        (
            Step(id="focused-composer", run=focused_composer),
            Step(id="type-mention-prefix", run=type_mention_prefix),
            Step(id="request-mention-completion", run=request_mention_completion),
            Step(id="apply-mention-candidate", run=apply_mention_candidate),
            Step(id="submit-mention-prompt", run=submit_mention_prompt),
        ),
        cleanup,
    )


def build_registry() -> ScenarioRegistry:
    registry = ScenarioRegistry()
    setup, steps, cleanup = _mention_fallback_script()
    registry.register(
        ScenarioDefinition(
            id=SCENARIO_ID,
            title="Mention-by-ID addressing works through the recorded fallback",
            family=FAMILY,
            requirements=REQUIREMENTS,
            profile=TERMINAL_PROFILE,
            implementation="python",
            capabilities=("headless", "virtual-time"),
            setup=setup,
            steps=steps,
            cleanup=cleanup,
        )
    )
    return registry


__all__ = [
    "FAMILY",
    "REQUIREMENTS",
    "SCENARIO_ID",
    "SUBMITTED_VALUE",
    "TERMINAL_PROFILE",
    "build_registry",
]
