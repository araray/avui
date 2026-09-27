"""AC-03 acceptance scenarios: resize storm and too-small recovery.

Two scenarios on the B06 F0 framework runner with canonical
``avui.acceptance-result/v1`` records:

* ``AC-03-RESIZE-STORM-PTY`` drives a recorded storm of real SIGWINCH
  notifications over a pseudo-terminal against the real ANSI/VT backend
  under virtual time: no intermediate resize events before the 120 ms
  debounce elapses, exactly one coalesced ``view.resized`` with the final
  geometry, geometry-epoch bump with full damage promotion, and one full
  correct committed frame after settle (AVUI-BCK-011).
* ``AC-03-TOO-SMALL-RECOVERY`` drives the real runtime assembly (RuntimeSession
  + WidgetTree + FocusManager + EventRouter over the headless backend, the
  pipeline configured with the spec-default ``layout.min_size`` 20x5) below
  the minimum and back: normal painting suspends with the centered
  too-small message, input routing, emergency bindings, and shutdown stay
  functional while too-small, and recovery resumes with a full correct
  frame (AVUI-LAY-007).
"""

from __future__ import annotations

import signal
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

from ac01_recovery.pty_support import PtyPair
from avui._bootstrap import bootstrap_builtins
from avui.backend import AnsiVtBackend, AnsiVtConfig, HeadlessBackend, HeadlessConfig
from avui.backend.capabilities import CapabilityProfile
from avui.backend.posix_terminal import (
    PosixTerminalConfig,
    _make_posix_terminal_transport_for_fds,
)
from avui.commands import CommandRegistry, CommandResult, HandlerTier
from avui.core import Size
from avui.events.router import EventRouter
from avui.focus.manager import FocusManager, ScopeConfig
from avui.input import parse_key_chord
from avui.layout import LayoutEngine, LayoutEngineConfig
from avui.render import FramePipeline, PipelineConfig
from avui.runtime import VirtualClock
from avui.runtime.application import Application, AppState
from avui.runtime.event import Event, EventEmitter, EventEmitterOrigin
from avui.runtime.session import RuntimeSession, RuntimeSessionConfig
from avui.style import StyleEngine
from avui.tags import TagIndex
from avui.widget.tree import WidgetTree, WidgetTreeConfig
from avui.widget.widget import WidgetConfig
from avui.widgets import Label, Stack, TextInput
from framework.adapters import capture_frame, capture_input
from framework.registry import ScenarioDefinition, ScenarioRegistry, Step
from framework.runner import ScenarioContext

RESIZE_REQUIREMENTS = ("AVUI-BCK-011", "AVUI-LAY-007")
TOO_SMALL_REQUIREMENTS = ("AVUI-LAY-007",)
PTY_PROFILE = "TP-PTY-ANSI-VT-40x12"
HEADLESS_PROFILE = "TP-HEADLESS-80x24"
RESIZE_SETTLE_MS = 120
TOO_SMALL_TEXT = "terminal too small"


@dataclass(frozen=True)
class ScenarioScript:
    """Setup/steps/cleanup triple handed to the framework registry."""

    setup: Callable[[ScenarioContext], None]
    steps: tuple[Step, ...]
    cleanup: Callable[[ScenarioContext], None]


@dataclass
class Assembly:
    """The real single-writer runtime assembly used by both scenarios."""

    app: Application
    session: RuntimeSession
    backend: Any
    pipeline: FramePipeline
    tree: WidgetTree
    focus: FocusManager
    router: EventRouter
    commands: CommandRegistry
    editor: TextInput
    clock: VirtualClock
    pair: PtyPair | None = None
    recorder: Any = None
    started: bool = False
    closed: bool = field(default=False, init=False)

    def dispatch(self, event: Event) -> Any:
        """Route one normalized input event and record it (B02 envelope).

        Events are stamped with the application sequence domain and virtual
        clock exactly as ``RuntimeSession._post_event`` stamps real backend
        events, so the recorded input sequence is strictly increasing.
        """

        from dataclasses import replace

        stamped = replace(
            event,
            seq=self.app.next_sequence(),
            ts_ms=self.clock.now_ms,
        )
        if self.recorder is not None:
            capture_input(self.recorder, stamped)
        return self.router.dispatch_input(stamped)

    def render(self) -> Any:
        """Advance virtual time past the FPS gate and render one frame."""

        self.clock.advance(50)
        self.pipeline.invalidate_all()
        frame = self.pipeline.render_frame()
        self.app.drain(4096)
        snapshot = getattr(self.backend, "snapshot", None)
        if (
            frame is not None
            and frame.commit_succeeded
            and self.recorder is not None
            and callable(snapshot)
        ):
            capture_frame(self.recorder, self.clock.now_ms, snapshot())
        return frame

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        with suppress(Exception):  # defensive teardown only
            if self.started and not self.session.closed:
                self.session.close("scenario cleanup")
        with suppress(Exception):
            self.tree.close()
        if self.pair is not None:
            self.pair.close()


def _build_assembly(
    *,
    app_id: str,
    backend: Any,
    clock: VirtualClock,
    min_size: Size | None,
    recorder: Any = None,
) -> Assembly:
    bootstrap = bootstrap_builtins()
    app = Application(app_id, clock)
    app.views.add("main")
    styles = StyleEngine(bootstrap.default_theme, CapabilityProfile())
    pipeline = FramePipeline(backend, clock, PipelineConfig(min_size=min_size))
    layout = LayoutEngine(LayoutEngineConfig(min_size=None))
    emitter = EventEmitter(
        app.next_sequence, clock, app_id, EventEmitterOrigin.APPLICATION
    )
    commands = CommandRegistry(emitter)
    focus = FocusManager(emitter)
    router = EventRouter(emitter, commands)
    editor = TextInput(WidgetConfig("editor"))
    root = Stack(Label("AC03 HEADLINE"), editor, id="ac03-root")
    view_scope = app.views.lifecycle_scope("main")
    prefix = f"avui://app/{quote(app_id, safe='-._~')}/view/main/widget/"
    tree = WidgetTree(
        WidgetTreeConfig(
            app.queue,
            tag_index=TagIndex(),
            style_engine=styles,
            pipeline=pipeline,
            layout_engine=layout,
            parent_scope=view_scope,
            address_prefix=prefix,
            scheduler=app.scheduler,
            command_registry=commands,
            focus_manager=focus,
            router=router,
            writer_guard=app.writer_context.assert_current,
        )
    )
    session = RuntimeSession(app, backend, pipeline, RuntimeSessionConfig())
    session.set_event_handler(router.dispatch_input)

    def resolve_theme(_application: Application) -> None:
        capabilities = session.capabilities
        if capabilities is None:
            raise RuntimeError("backend capabilities unavailable")
        styles.set_capabilities(capabilities)

    def mount_tree(_application: Application) -> None:
        tree.mount_view_root(root, view_scope, prefix, active=True)
        app.views.activate("main", "scenario startup")
        app.drain(4096)

    def establish_focus(_application: Application) -> None:
        focus.push_scope(ScopeConfig("main", root), "scenario startup")
        focus.request_focus(editor, "scenario initial focus")

    def unmount_tree(_application: Application) -> None:
        while focus.scope_depth:
            if not focus.pop_scope("scenario shutdown"):
                break
        tree.shutdown_unmount_all()

    for name, callback in (
        ("resolve_theme", resolve_theme),
        ("mount_tree", mount_tree),
        ("establish_initial_focus", establish_focus),
        ("unmount_tree", unmount_tree),
    ):
        app.set_step_hook(name, callback)

    return Assembly(
        app=app,
        session=session,
        backend=backend,
        pipeline=pipeline,
        tree=tree,
        focus=focus,
        router=router,
        commands=commands,
        editor=editor,
        clock=clock,
        recorder=recorder,
    )


def _key_event(chord_text: str) -> Event:
    parsed = parse_key_chord(chord_text)
    return Event(
        "input.key.pressed",
        payload={"key": parsed.canonical, "text": None, "repeat": False},
        modifiers=parsed.modifiers,
    )


def _text_event(text: str) -> Event:
    return Event("input.text", payload={"text": text})


# --------------------------------------------------------------------------
# AC-03-RESIZE-STORM-PTY
# --------------------------------------------------------------------------

_STORM_GEOMETRIES = (
    (44, 13),
    (48, 14),
    (52, 15),
    (56, 16),
    (60, 17),
    (64, 18),
    (68, 19),
    (72, 20),
    (76, 21),
    (80, 22),
    (84, 23),
    (88, 24),
)


def _resize_storm_script() -> ScenarioScript:
    state: dict[str, Any] = {}

    def setup(context: ScenarioContext) -> None:
        pair = PtyPair(40, 12)
        clock = VirtualClock()
        transport = _make_posix_terminal_transport_for_fds(
            pair.slave, pair.slave, PosixTerminalConfig(enable_signal_resize=True)
        )
        backend = AnsiVtBackend(
            transport,
            AnsiVtConfig(environment={"TERM": "xterm-256color", "LANG": "C.UTF-8"}),
            clock=clock,
        )
        assembly = _build_assembly(
            app_id="ac03-resize-storm",
            backend=backend,
            clock=clock,
            min_size=None,
            recorder=context.adapters("recorder"),
        )
        assembly.pair = pair
        state["assembly"] = assembly

    def settled_frame(context: ScenarioContext) -> None:
        assembly: Assembly = state["assembly"]
        assembly.session.start()
        assembly.started = True
        first = assembly.render()
        context.assert_equal(
            "ac03.storm.first-frame-committed",
            True,
            first is not None and first.commit_succeeded,
        )

    def storm(context: ScenarioContext) -> None:
        assembly: Assembly = state["assembly"]
        pair: PtyPair = assembly.pair
        backend: AnsiVtBackend = assembly.backend
        # The recorded storm: twelve geometry changes, each followed by the
        # real SIGWINCH the kernel would deliver, all inside the debounce
        # window of virtual time (which never advances on its own).
        for index, (columns, rows) in enumerate(_STORM_GEOMETRIES):
            pair.set_size(columns, rows)
            signal.raise_signal(signal.SIGWINCH)
            if index % 3 == 0:
                # Duplicate notifications inside one storm: the curses
                # KEY_RESIZE path and the signal path are idempotent.
                signal.raise_signal(signal.SIGWINCH)
            interim = backend.poll_event()
            context.assert_equal(
                f"ac03.storm.no-intermediate-resize-{index}",
                None,
                interim,
            )

    def coalesced(context: ScenarioContext) -> None:
        assembly: Assembly = state["assembly"]
        backend: AnsiVtBackend = assembly.backend
        assembly.clock.advance(RESIZE_SETTLE_MS)
        events = []
        while True:
            event = backend.poll_event()
            if event is None:
                break
            events.append(event)
        # The coalesced storm outcome is recorded into the B02 envelope so
        # the scenario replay reproduces it (AVUI-TEST-029).
        for event in events:
            assembly.dispatch(event)
        resized = [event for event in events if event.type == "view.resized"]
        context.assert_equal("ac03.storm.exactly-one-resized-event", 1, len(resized))
        payload = resized[0].payload
        context.assert_equal(
            "ac03.storm.final-geometry",
            {"old": {"width": 40, "height": 12}, "new": {"width": 88, "height": 24}},
            {"old": dict(payload["old"]), "new": dict(payload["new"])},
        )
        context.assert_equal(
            "ac03.storm.backend-full-damage-promoted",
            True,
            backend.take_full_damage_request(),
        )
        context.assert_equal(
            "ac03.storm.backend-size",
            "88x24",
            f"{backend.size.width}x{backend.size.height}",
        )

    def full_frame_after_settle(context: ScenarioContext) -> None:
        assembly: Assembly = state["assembly"]
        assembly.app.drain(4096)
        frame = assembly.pipeline.render_frame()
        context.assert_equal(
            "ac03.storm.settle-frame-committed",
            True,
            frame is not None and frame.commit_succeeded,
        )
        context.assert_equal(
            "ac03.storm.settle-frame-full-damage",
            True,
            frame is not None and frame.damaged_area == 88 * 24,
        )
        context.assert_equal(
            "ac03.storm.settle-frame-not-too-small",
            False,
            bool(frame.too_small) if frame is not None else True,
        )
        context.assert_equal(
            "ac03.storm.settle-frame-painted-content",
            True,
            frame is not None and frame.cells_written > 0,
        )

    def cleanup(context: ScenarioContext) -> None:
        assembly: Assembly | None = state.pop("assembly", None)
        if assembly is not None:
            assembly.close()

    return ScenarioScript(
        setup=setup,
        steps=(
            Step(id="settled-frame", run=settled_frame),
            Step(id="storm", run=storm),
            Step(id="coalesced", run=coalesced),
            Step(id="full-frame-after-settle", run=full_frame_after_settle),
        ),
        cleanup=cleanup,
    )


# --------------------------------------------------------------------------
# AC-03-TOO-SMALL-RECOVERY
# --------------------------------------------------------------------------


def _too_small_script() -> ScenarioScript:
    state: dict[str, Any] = {}
    quit_requests: list[str] = []
    diagnostics_dumps: list[str] = []

    def setup(context: ScenarioContext) -> None:
        backend = HeadlessBackend(HeadlessConfig(size=Size(40, 12)))
        clock = VirtualClock()
        assembly = _build_assembly(
            app_id="ac03-too-small",
            backend=backend,
            clock=clock,
            min_size=Size(20, 5),
            recorder=context.adapters("recorder"),
        )
        state["assembly"] = assembly

        def quit_handler(_args: Any) -> CommandResult:
            quit_requests.append("app.quit")
            assembly.session.request_shutdown("app.quit while too-small")
            return CommandResult.completed()

        def diagnostics_handler(_args: Any) -> CommandResult:
            diagnostics_dumps.append("app.diagnostics_dump")
            return CommandResult.completed()

        assembly.commands.register_command("app.quit", "Quit application")
        assembly.commands.add_handler(
            "app.quit",
            HandlerTier.APPLICATION,
            assembly.app.app_id,
            None,
            quit_handler,
        )
        assembly.commands.register_command("app.diagnostics_dump", "Dump diagnostics")
        assembly.commands.add_handler(
            "app.diagnostics_dump",
            HandlerTier.APPLICATION,
            assembly.app.app_id,
            None,
            diagnostics_handler,
        )

    def normal_frame(context: ScenarioContext) -> None:
        assembly: Assembly = state["assembly"]
        assembly.session.start()
        assembly.started = True
        frame = assembly.render()
        context.assert_equal(
            "ac03.small.normal-frame-committed",
            True,
            frame is not None and frame.commit_succeeded and not frame.too_small,
        )
        context.assert_equal(
            "ac03.small.editor-focused",
            True,
            assembly.focus.focused is assembly.editor,
        )

    def too_small(context: ScenarioContext) -> None:
        assembly: Assembly = state["assembly"]
        backend: HeadlessBackend = assembly.backend
        backend.resize(Size(18, 4))
        frame = assembly.render()
        context.assert_equal("ac03.small.too-small-flag", True, bool(frame.too_small))
        context.assert_equal(
            "ac03.small.too-small-message-present",
            True,
            TOO_SMALL_TEXT in backend.plain_text(),
        )
        context.assert_equal(
            "ac03.small.normal-painting-suspended",
            False,
            "AC03 HEADLINE" in backend.plain_text(),
        )

    def input_still_routed(context: ScenarioContext) -> None:
        assembly: Assembly = state["assembly"]
        assembly.dispatch(_text_event("A"))
        assembly.dispatch(_text_event("z"))
        assembly.app.drain(4096)
        context.assert_equal(
            "ac03.small.input-routed-while-too-small",
            True,
            "Az" in assembly.editor.value,
        )

    def emergency_bindings_live(context: ScenarioContext) -> None:
        assembly: Assembly = state["assembly"]
        # Ctrl-\ is the framework-default diagnostics dump binding; it must
        # fire while painting is suspended (AVUI-LAY-007 keeps emergency
        # bindings functional below the minimum).
        assembly.dispatch(_key_event("Ctrl+\\"))
        assembly.app.drain(4096)
        context.assert_equal(
            "ac03.small.emergency-diagnostics-fired",
            1,
            len(diagnostics_dumps),
        )

    def recovery(context: ScenarioContext) -> None:
        assembly: Assembly = state["assembly"]
        backend: HeadlessBackend = assembly.backend
        backend.resize(Size(40, 12))
        frame = assembly.render()
        context.assert_equal(
            "ac03.small.recovery-frame-committed",
            True,
            frame is not None and frame.commit_succeeded and not frame.too_small,
        )
        context.assert_equal(
            "ac03.small.recovery-full-frame",
            True,
            frame is not None and frame.damaged_area == 40 * 12,
        )
        context.assert_equal(
            "ac03.small.recovery-message-gone",
            False,
            TOO_SMALL_TEXT in backend.plain_text(),
        )

    def shutdown_while_small(context: ScenarioContext) -> None:
        assembly: Assembly = state["assembly"]
        backend: HeadlessBackend = assembly.backend
        backend.resize(Size(10, 3))
        frame = assembly.render()
        context.assert_equal(
            "ac03.small.small-again",
            True,
            frame is not None
            and frame.too_small
            and backend.plain_text().strip().startswith("terminal"),
        )
        # F10 is the reserved emergency quit binding: it must fire even
        # while painting is suspended.
        assembly.dispatch(_key_event("F10"))
        for _ in range(50):
            if assembly.app.state is not AppState.RUNNING:
                break
            assembly.session.run_cycle()
        context.assert_equal("ac03.small.emergency-quit-fired", 1, len(quit_requests))
        context.assert_equal(
            "ac03.small.shutdown-functional-while-small",
            "TERMINATED",
            assembly.app.state.value,
        )
        assembly.session.close("scenario complete")

    def cleanup(context: ScenarioContext) -> None:
        assembly: Assembly | None = state.pop("assembly", None)
        if assembly is not None:
            assembly.close()

    return ScenarioScript(
        setup=setup,
        steps=(
            Step(id="normal-frame", run=normal_frame),
            Step(id="too-small", run=too_small),
            Step(id="input-still-routed", run=input_still_routed),
            Step(id="emergency-bindings-live", run=emergency_bindings_live),
            Step(id="recovery", run=recovery),
            Step(id="shutdown-while-small", run=shutdown_while_small),
        ),
        cleanup=cleanup,
    )


# --------------------------------------------------------------------------
# Registry
# --------------------------------------------------------------------------


def build_registry() -> ScenarioRegistry:
    registry = ScenarioRegistry()
    storm = _resize_storm_script()
    registry.register(
        ScenarioDefinition(
            id="AC-03-RESIZE-STORM-PTY",
            title="Recorded resize storm coalesces and settles to one full frame",
            family="AC-LAYOUT",
            requirements=RESIZE_REQUIREMENTS,
            profile=PTY_PROFILE,
            implementation="python",
            setup=storm.setup,
            steps=storm.steps,
            cleanup=storm.cleanup,
        )
    )
    small = _too_small_script()
    registry.register(
        ScenarioDefinition(
            id="AC-03-TOO-SMALL-RECOVERY",
            title="Too-small fallback keeps control and recovers with a full frame",
            family="AC-LAYOUT",
            requirements=TOO_SMALL_REQUIREMENTS,
            profile=HEADLESS_PROFILE,
            implementation="python",
            capabilities=("headless", "virtual-time"),
            setup=small.setup,
            steps=small.steps,
            cleanup=small.cleanup,
        )
    )
    return registry


__all__ = [
    "HEADLESS_PROFILE",
    "PTY_PROFILE",
    "build_registry",
]
