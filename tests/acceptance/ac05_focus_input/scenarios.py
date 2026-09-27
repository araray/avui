"""AC-05 acceptance scenarios: focus, activation convergence, emergency bindings.

Four scenarios on the B06 F0 framework runner with canonical
``avui.acceptance-result/v1`` records, driven by recorded input byte streams
decoded by the real ``InputNormalizer`` VT parser (AVUI-EVT-004) over the real
single-writer runtime assembly (RuntimeSession + WidgetTree + FocusManager +
EventRouter on the headless backend under virtual time):

* ``AC-05-FOCUS-UNIQUENESS-TRAVERSAL`` proves exactly one focus target per
  scope with per-scope history and ``focus-within`` on exactly the ancestor
  chain, and deterministic traversal order over the tab-index focus corpus
  (AVUI-FOC-001).
* ``AC-05-RELOCATION-DETERMINISTIC`` drives the relocation corpus through
  every deterministic leg: forward on disable, forward on hide, forward into
  a nested subtree, backward when forward is exhausted, the declared-default
  fallback, exhausted relocation with a diagnostic, and subtree removal that
  never leaves dangling focus (AVUI-FOC-004).
* ``AC-05-MODAL-TRAP-FSM`` drives the real ``Dialog`` overlay plus raw scope
  pushes through the modal focus-trapping state machine: TRAPPING -> TRAPPED,
  outside keyboard and pointer rejection with counted violations, Tab trapped
  inside the modal scope via the recorded byte stream, nested modals unwinding
  in reverse order, RESTORING -> UNTRAPPED with remembered-target restore, the
  empty-modal fallback, and the dismiss outside-press policy (AVUI-FOC-005).
  It also records two truthful observations about gaps the byte stream
  exposes: a plain-view Tab is not framework-wired today, and the dialog
  panel's Esc comparison uses the name "Escape" while the normalizer's
  canonical name is "Esc", so a recorded Esc byte currently falls through
  unhandled (both reported to the owning subsystem in the handoff).
* ``AC-05-ACTIVATION-EMERGENCY-CONVERGENCE`` proves pointer clicks focus
  their target before activation, exactly one semantic activation per
  physical interaction for keyboard and pointer with stray-release and
  drag-off suppressed and key repeat producing none, that a
  misbehaving-widget fixture cannot break dispatch containment
  (``widget.error``, never propagated), and that the reserved emergency
  bindings still fire before any widget handler and cannot be shadowed by a
  keymap layer (AVUI-EVT-009, AVUI-EVT-012).

Byte fixtures are the recorded terminal streams (Tab, Shift+Tab, Enter, Esc,
F10, F12, SGR mouse press/release); every normalized event is captured into
the B02 ``avui.record/v1`` envelope so the pack replays like any other
recording (AVUI-TEST-029).
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

from avui._bootstrap import bootstrap_builtins
from avui.backend import CapabilityProfile, HeadlessBackend, HeadlessConfig
from avui.commands import (
    ArgField,
    ArgKind,
    CommandRegistry,
    CommandResult,
    HandlerTier,
    KeyBinding,
    KeymapLayer,
)
from avui.core import Enablement, Focus, Size, Visibility
from avui.events.router import EventRouter
from avui.focus.manager import FocusManager, ScopeConfig, TrapState
from avui.input import InputNormalizer, make_chord
from avui.layout import LayoutEngine, LayoutEngineConfig
from avui.render import FramePipeline, PipelineConfig
from avui.runtime import VirtualClock
from avui.runtime.application import Application, AppState
from avui.runtime.event import Event, EventEmitter, EventEmitterOrigin
from avui.runtime.session import RuntimeSession, RuntimeSessionConfig
from avui.style import StyleEngine
from avui.tags import TagIndex
from avui.widget.tree import WidgetTree, WidgetTreeConfig
from avui.widget.widget import Widget, WidgetConfig
from avui.widgets import (
    Button,
    Dialog,
    DialogConfirmationService,
    Label,
    Stack,
    TextInput,
)
from framework.adapters import capture_frame, capture_input
from framework.registry import ScenarioDefinition, ScenarioRegistry, Step
from framework.runner import ScenarioContext

HEADLESS_PROFILE = "TP-HEADLESS-80x24"
VIEWPORT = Size(80, 24)

FOCUS_REQUIREMENTS = ("AVUI-FOC-001", "AVUI-EVT-004")
RELOCATION_REQUIREMENTS = ("AVUI-FOC-004",)
MODAL_REQUIREMENTS = ("AVUI-FOC-005", "AVUI-EVT-004")
ACTIVATION_REQUIREMENTS = (
    "AVUI-EVT-012",
    "AVUI-EVT-009",
    "AVUI-EVT-007",
    "AVUI-EVT-011",
    "AVUI-EVT-004",
)

# Recorded terminal byte fixtures (the deterministic input streams).
BYTE_TAB = b"\t"
BYTE_SHIFT_TAB = b"\x1b[Z"
BYTE_ENTER = b"\r"
BYTE_ESC = b"\x1b"
BYTE_F10_QUIT = b"\x1b[21~"
BYTE_F12_DIAGNOSTICS = b"\x1b[24~"
ESC_DELAY_MS = 25


def _sgr_press(x: int, y: int) -> bytes:
    return f"\x1b[<0;{x};{y}M".encode("ascii")


def _sgr_release(x: int, y: int) -> bytes:
    return f"\x1b[<0;{x};{y}m".encode("ascii")


def _identifier(widget: Widget | None) -> str | None:
    return None if widget is None else widget.identifier


@dataclass(frozen=True)
class ScenarioScript:
    """Setup/steps/cleanup triple handed to the framework registry."""

    setup: Callable[[ScenarioContext], None]
    steps: tuple[Step, ...]
    cleanup: Callable[[ScenarioContext], None]


class MisbehavingWidget(Widget):
    """The catalog's misbehaving-widget fixture: every input handler raises."""

    def __init__(self) -> None:
        super().__init__(
            WidgetConfig(
                "hostile",
                type_name="MisbehavingWidget",
                focusable=True,
                tab_index=3,
            )
        )
        self.failures = 0

    def on_measure(self, _context: Any, available: Size) -> Size:
        return Size(min(available.width, 12), 1)

    def on_paint(self, painter: Any) -> None:
        from avui.core import Point

        painter.write_text(
            Point(self.content_rect.origin.x, self.content_rect.origin.y),
            "hostile!",
            self.resolved_style(),
        )

    def handler(self, _context: Any) -> None:
        self.failures += 1
        raise RuntimeError("misbehaving widget handler exploded")


@dataclass
class Assembly:
    """The real single-writer runtime assembly used by every scenario."""

    app: Application
    session: RuntimeSession
    backend: HeadlessBackend
    pipeline: FramePipeline
    tree: WidgetTree
    focus: FocusManager
    router: EventRouter
    commands: CommandRegistry
    emitter: EventEmitter
    normalizer: InputNormalizer
    clock: VirtualClock
    recorder: Any = None
    journal: list[Event] = field(default_factory=list)
    command_events: list[Event] = field(default_factory=list)
    widget_events: list[Event] = field(default_factory=list)
    diagnostics: list[str] = field(default_factory=list)
    started: bool = False
    closed: bool = field(default=False, init=False)

    # -- input driving -----------------------------------------------------

    def feed(self, data: bytes) -> list[Event]:
        """Decode recorded bytes and route every normalized event.

        The returned events are the router's dispatch results, so the
        ``handled`` flag reflects what the runtime actually decided.
        """

        return [self._dispatch(event) for event in self.normalizer.feed(data).events]

    def flush_esc_delay(self) -> list[Event]:
        """Advance virtual time past ESCDELAY and resolve a held lone Esc."""

        self.clock.advance(ESC_DELAY_MS)
        return [
            self._dispatch(event) for event in self.normalizer.poll_timeouts().events
        ]

    def dispatch_key(self, key: str, *, repeat: bool = False) -> Event:
        """Emit one normalized key event outside the byte parser.

        Only kitty-protocol-only shapes (for example the key-repeat flag)
        need this; the parser cannot produce them from legacy bytes. The
        emitter stamps seq/ts exactly as it stamps parser output.
        """

        event = self.emitter.emit(
            "input.key.pressed", {"key": key, "text": None, "repeat": repeat}
        )
        return self._dispatch(event)

    def _dispatch(self, event: Event) -> Event:
        if self.recorder is not None:
            capture_input(self.recorder, event)
        return self.router.dispatch_input(event)

    # -- observation -------------------------------------------------------

    def journal_types(self) -> list[str]:
        return [event.type for event in self.journal]

    def activations(self) -> list[dict[str, Any]]:
        return [
            dict(event.payload)
            for event in self.widget_events
            if event.type == "widget.activated"
        ]

    def invoked_commands(self) -> list[str]:
        return [
            str(event.payload.get("command"))
            for event in self.command_events
            if event.type == "command.invoked"
        ]

    def widget_errors(self) -> int:
        """Contained handler failures observed by the dispatch journal."""

        return self.journal_types().count("widget.error")

    # -- rendering ---------------------------------------------------------

    def render(self) -> Any:
        self.clock.advance(50)
        self.pipeline.invalidate_all()
        frame = self.pipeline.render_frame()
        self.app.drain(4096)
        if frame is not None and frame.commit_succeeded and self.recorder is not None:
            capture_frame(self.recorder, self.clock.now_ms, self.backend.snapshot())
        return frame

    def pointer_center(self, widget: Widget) -> tuple[int, int]:
        """SGR 1-based coordinates of a laid-out widget's center."""

        rect = widget.frame_rect
        return (
            rect.origin.x + rect.size.width // 2 + 1,
            rect.origin.y + rect.size.height // 2 + 1,
        )

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        with suppress(Exception):  # defensive teardown only
            if self.started and not self.session.closed:
                self.session.close("scenario cleanup")
        with suppress(Exception):
            self.tree.close()


def _build_assembly(
    *,
    app_id: str,
    clock: VirtualClock,
    root: Widget,
    scope_id: str,
    initial_focus: Widget,
    default_target: Widget | None = None,
    recorder: Any = None,
) -> Assembly:
    bootstrap = bootstrap_builtins()
    app = Application(app_id, clock)
    app.views.add("main")
    styles = StyleEngine(bootstrap.default_theme, CapabilityProfile())
    backend = HeadlessBackend(HeadlessConfig(size=VIEWPORT))
    pipeline = FramePipeline(backend, clock, PipelineConfig())
    layout = LayoutEngine(LayoutEngineConfig(min_size=None))
    emitter = EventEmitter(
        app.next_sequence, clock, app_id, EventEmitterOrigin.APPLICATION
    )
    commands = CommandRegistry(emitter)
    focus = FocusManager(emitter)
    router = EventRouter(emitter, commands)
    view_scope = app.views.lifecycle_scope("main")
    prefix = f"avui://app/{quote(app_id, safe='-._~')}/view/main/widget/"
    confirmations = DialogConfirmationService()
    widget_events: list[Event] = []
    diagnostics: list[str] = []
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
            confirmation_service=confirmations,
            event_sink=widget_events.append,
            diagnostic_sink=diagnostics.append,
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
        focus.push_scope(
            ScopeConfig(scope_id, root, default_target), "scenario startup"
        )
        focus.request_focus(initial_focus, "scenario initial focus")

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

    assembly = Assembly(
        app=app,
        session=session,
        backend=backend,
        pipeline=pipeline,
        tree=tree,
        focus=focus,
        router=router,
        commands=commands,
        emitter=emitter,
        normalizer=InputNormalizer(clock, emitter),
        clock=clock,
        recorder=recorder,
        widget_events=widget_events,
        diagnostics=diagnostics,
    )
    # Additional observation wiring through public sinks only.
    commands.set_event_sink(assembly.command_events.append)
    router.set_journal(assembly.journal.append)
    router.set_diagnostic_sink(assembly.diagnostics.append)
    focus.set_diagnostic_sink(assembly.diagnostics.append)
    return assembly


# --------------------------------------------------------------------------
# Shared corpora
# --------------------------------------------------------------------------


def _main_corpus() -> dict[str, Widget]:
    search = TextInput(WidgetConfig("search"))
    notes = TextInput(WidgetConfig("notes"))
    run = Button(WidgetConfig("run", tab_index=2))
    run.set_text("Run")
    help_button = Button(WidgetConfig("help", tab_index=1))
    help_button.set_text("Help")
    hostile = MisbehavingWidget()
    confirm = Dialog(WidgetConfig("confirm"))
    confirm.set_title("Confirm")
    confirm.set_actions(
        [{"label": "Cancel", "role": "cancel"}, {"label": "OK", "role": "default"}]
    )
    nested = Dialog(WidgetConfig("nested"))
    nested.set_title("Nested")
    nested.set_actions(
        [
            {"label": "Cancel", "role": "cancel"},
            {"label": "Close", "role": "default"},
        ]
    )
    pop = Dialog(WidgetConfig("pop"))
    pop.set_title("Dismissable")
    pop.set_actions([{"label": "Cancel", "role": "cancel"}])
    pop.set_dismiss_policy("dismiss")
    panel_a = Stack(search, notes, id="panel-a")
    panel_b = Stack(run, help_button, id="panel-b")
    root = Stack(panel_a, panel_b, hostile, confirm, nested, pop, id="ac05-root")
    return {
        "root": root,
        "panel_a": panel_a,
        "panel_b": panel_b,
        "search": search,
        "notes": notes,
        "run": run,
        "help": help_button,
        "hostile": hostile,
        "confirm": confirm,
        "nested": nested,
        "pop": pop,
    }


def _relocation_corpus() -> dict[str, Widget]:
    f1 = TextInput(WidgetConfig("f1"))
    f2 = TextInput(WidgetConfig("f2"))
    f3 = TextInput(WidgetConfig("f3"))
    f4 = TextInput(WidgetConfig("f4"))
    f5 = TextInput(WidgetConfig("f5"))
    branch = Stack(f5, id="branch")
    root = Stack(f1, f2, f3, f4, branch, id="reloc-root")
    return {
        "root": root,
        "f1": f1,
        "f2": f2,
        "f3": f3,
        "f4": f4,
        "f5": f5,
        "branch": branch,
    }


def _register_scoped_commands(assembly: Assembly) -> dict[str, list[Any]]:
    """Register the scenario's semantic commands at application tier."""

    activations: list[dict[str, Any]] = []
    diagnostics: list[str] = []
    quits: list[str] = []

    def activate(_args: Any) -> CommandResult:
        activations.append({"at": assembly.clock.now_ms})
        return CommandResult.completed()

    def dump(_args: Any) -> CommandResult:
        diagnostics.append("app.diagnostics_dump")
        return CommandResult.completed()

    def quit(_args: Any) -> CommandResult:
        quits.append("app.quit")
        assembly.session.request_shutdown("app.quit via emergency binding")
        return CommandResult.completed()

    for command_id, handler, arg_fields in (
        ("scenario.activate", activate, (ArgField("source", ArgKind.STRING),)),
        ("app.diagnostics_dump", dump, ()),
        ("app.quit", quit, ()),
    ):
        assembly.commands.register_command(
            command_id, f"{command_id} scenario", arg_fields
        )
        assembly.commands.add_handler(
            command_id,
            HandlerTier.APPLICATION,
            assembly.app.app_id,
            None,
            handler,
        )
    return {"activations": activations, "diagnostics": diagnostics, "quits": quits}


def _dialog_subtree(assembly: Assembly, dialog: Dialog) -> list[Widget]:
    """Every mounted widget of an open dialog overlay (public tree lookup)."""

    root = assembly.tree.find(dialog.overlay_root_id)
    if root is None:
        return []
    output: list[Widget] = []
    stack = [root]
    while stack:
        current = stack.pop()
        output.append(current)
        stack.extend(current.children)
    return output


# --------------------------------------------------------------------------
# AC-05-FOCUS-UNIQUENESS-TRAVERSAL
# --------------------------------------------------------------------------


def _focus_uniqueness_script() -> ScenarioScript:
    state: dict[str, Any] = {}
    visited: list[str] = []

    def setup(context: ScenarioContext) -> None:
        corpus = _main_corpus()
        assembly = _build_assembly(
            app_id="ac05-focus",
            clock=VirtualClock(),
            root=corpus["root"],
            scope_id="main",
            initial_focus=corpus["search"],
            recorder=context.adapters("recorder"),
        )
        _register_scoped_commands(assembly)
        state["assembly"] = assembly
        state["corpus"] = corpus

    def single_target_per_scope(context: ScenarioContext) -> None:
        assembly: Assembly = state["assembly"]
        corpus = state["corpus"]
        assembly.session.start()
        assembly.started = True
        frame = assembly.render()
        context.assert_equal(
            "ac05.focus.first-frame-committed",
            True,
            frame is not None and frame.commit_succeeded,
        )
        focus = assembly.focus
        context.assert_equal(
            "ac05.focus.exactly-one-target", "search", _identifier(focus.focused)
        )
        for name in ("notes", "run", "help", "hostile"):
            context.assert_equal(
                f"ac05.focus.other-unfocused-{name}",
                Focus.UNFOCUSED.value,
                focus.focus_state(corpus[name]).value,
            )
        context.assert_equal(
            "ac05.focus.ancestor-receives-within",
            Focus.FOCUS_WITHIN.value,
            focus.focus_state(corpus["panel_a"]).value,
        )
        context.assert_equal(
            "ac05.focus.other-branch-not-within",
            Focus.UNFOCUSED.value,
            focus.focus_state(corpus["panel_b"]).value,
        )

    def traversal_forward(context: ScenarioContext) -> None:
        assembly: Assembly = state["assembly"]
        visited.clear()
        # Traversal order: explicit tab_index ascending (help=1, run=2,
        # hostile=3), then declaration order (search, notes).
        expected = ["notes", "help", "run", "hostile", "search", "notes"]
        for _ in range(6):
            assembly.focus.focus_next("traverse-next")
            visited.append(_identifier(assembly.focus.focused))
        context.assert_equal("ac05.focus.tab-order-cycle", expected, visited)

    def traversal_reverse(context: ScenarioContext) -> None:
        assembly: Assembly = state["assembly"]
        visited.clear()
        for _ in range(3):
            assembly.focus.focus_previous("traverse-prev")
            visited.append(_identifier(assembly.focus.focused))
        # From notes backwards: search -> hostile -> run.
        context.assert_equal(
            "ac05.focus.shift-tab-order", ["search", "hostile", "run"], visited
        )

    def shift_tab_byte_stream(context: ScenarioContext) -> None:
        """The recorded Shift+Tab byte decodes to the reverse-traversal key."""

        assembly: Assembly = state["assembly"]
        before = _identifier(assembly.focus.focused)
        routed = assembly.feed(BYTE_SHIFT_TAB)
        context.assert_equal(
            "ac05.focus.shift-tab-byte-decoded",
            [{"key": "Shift+Tab", "text": None, "repeat": False}],
            [dict(event.payload) for event in routed],
        )
        # Nothing at base scope consumes the key today; the corpus-level
        # reverse traversal (previous step) is the implemented behavior.
        context.assert_equal(
            "ac05.focus.shift-tab-byte-unhandled-observed",
            True,
            "input.key.unhandled" in assembly.journal_types(),
        )
        context.assert_equal(
            "ac05.focus.focus-unchanged-by-unhandled-key",
            before,
            _identifier(assembly.focus.focused),
        )

    def per_scope_history(context: ScenarioContext) -> None:
        assembly: Assembly = state["assembly"]
        corpus = state["corpus"]
        menu_item = Button(WidgetConfig("menu-item"))
        menu = Stack(Label("menu"), menu_item, id="menu")
        assembly.tree.mount(corpus["root"], menu)
        assembly.app.drain(4096)
        assembly.focus.push_scope(ScopeConfig("menu", menu, menu_item), "menu-opened")
        context.assert_equal(
            "ac05.focus.scope-switch-target",
            "menu-item",
            _identifier(assembly.focus.focused),
        )
        context.assert_equal(
            "ac05.focus.scope-stack-depth", 2, assembly.focus.scope_depth
        )
        popped = assembly.focus.pop_scope("menu-closed")
        assembly.app.drain(4096)
        context.assert_equal("ac05.focus.scope-popped", True, popped)
        context.assert_equal(
            "ac05.focus.scope-history-restored",
            "run",
            _identifier(assembly.focus.focused),
        )
        context.assert_equal(
            "ac05.focus.scope-restored-event",
            True,
            "focus.scope.restored" in assembly.journal_types(),
        )

    def cleanup(context: ScenarioContext) -> None:
        assembly: Assembly | None = state.pop("assembly", None)
        if assembly is not None:
            assembly.close()
        state.pop("corpus", None)

    return ScenarioScript(
        setup=setup,
        steps=(
            Step(id="single-target-per-scope", run=single_target_per_scope),
            Step(id="traversal-forward", run=traversal_forward),
            Step(id="traversal-reverse", run=traversal_reverse),
            Step(id="shift-tab-byte-stream", run=shift_tab_byte_stream),
            Step(id="per-scope-history", run=per_scope_history),
        ),
        cleanup=cleanup,
    )


# --------------------------------------------------------------------------
# AC-05-RELOCATION-DETERMINISTIC
# --------------------------------------------------------------------------


def _relocation_script() -> ScenarioScript:
    state: dict[str, Any] = {}

    def setup(context: ScenarioContext) -> None:
        corpus = _relocation_corpus()
        assembly = _build_assembly(
            app_id="ac05-reloc",
            clock=VirtualClock(),
            root=corpus["root"],
            scope_id="reloc",
            initial_focus=corpus["f2"],
            default_target=corpus["f4"],
            recorder=context.adapters("recorder"),
        )
        state["assembly"] = assembly
        state["corpus"] = corpus

    def start(context: ScenarioContext) -> None:
        assembly: Assembly = state["assembly"]
        assembly.session.start()
        assembly.started = True
        frame = assembly.render()
        context.assert_equal(
            "ac05.reloc.first-frame-committed",
            True,
            frame is not None and frame.commit_succeeded,
        )
        context.assert_equal(
            "ac05.reloc.initial-focus", "f2", _identifier(assembly.focus.focused)
        )

    def disable_relocates_forward(context: ScenarioContext) -> None:
        assembly: Assembly = state["assembly"]
        corpus = state["corpus"]
        corpus["f2"].set_enablement(Enablement.DISABLED)
        assembly.focus.reevaluate("eligibility-lost")
        context.assert_equal(
            "ac05.reloc.disable-next-eligible",
            "f3",
            _identifier(assembly.focus.focused),
        )

    def hide_relocates_forward(context: ScenarioContext) -> None:
        assembly: Assembly = state["assembly"]
        corpus = state["corpus"]
        corpus["f3"].set_visibility(Visibility.HIDDEN)
        assembly.focus.reevaluate("eligibility-lost")
        context.assert_equal(
            "ac05.reloc.hide-next-eligible",
            "f4",
            _identifier(assembly.focus.focused),
        )

    def forward_reaches_nested_subtree(context: ScenarioContext) -> None:
        assembly: Assembly = state["assembly"]
        corpus = state["corpus"]
        corpus["f4"].set_enablement(Enablement.DISABLED)
        assembly.focus.reevaluate("eligibility-lost")
        context.assert_equal(
            "ac05.reloc.forward-into-subtree",
            "f5",
            _identifier(assembly.focus.focused),
        )

    def backward_when_forward_exhausted(context: ScenarioContext) -> None:
        assembly: Assembly = state["assembly"]
        corpus = state["corpus"]
        corpus["f5"].set_enablement(Enablement.DISABLED)
        assembly.focus.reevaluate("eligibility-lost")
        # Forward from f4 is exhausted; backward skips hidden f3 and
        # disabled f2 and lands on f1.
        context.assert_equal(
            "ac05.reloc.backward-eligible",
            "f1",
            _identifier(assembly.focus.focused),
        )

    def default_then_exhausted(context: ScenarioContext) -> None:
        assembly: Assembly = state["assembly"]
        corpus = state["corpus"]
        # Only the declared default f4 stays eligible.
        corpus["f1"].set_visibility(Visibility.HIDDEN)
        corpus["f4"].set_enablement(Enablement.ENABLED)
        assembly.focus.reevaluate("eligibility-lost")
        context.assert_equal(
            "ac05.reloc.default-target-lands",
            "f4",
            _identifier(assembly.focus.focused),
        )
        corpus["f4"].set_visibility(Visibility.HIDDEN)
        assembly.focus.reevaluate("eligibility-lost")
        context.assert_equal(
            "ac05.reloc.exhausted-focus-cleared",
            None,
            _identifier(assembly.focus.focused),
        )
        context.assert_equal(
            "ac05.reloc.exhaustion-diagnostic",
            True,
            any(
                "focus relocation exhausted" in message
                for message in assembly.diagnostics
            ),
        )

    def subtree_removal_no_dangling(context: ScenarioContext) -> None:
        assembly: Assembly = state["assembly"]
        corpus = state["corpus"]
        corpus["f1"].set_visibility(Visibility.VISIBLE)
        corpus["f5"].set_enablement(Enablement.ENABLED)
        context.assert_equal(
            "ac05.reloc.f5-focus-requested",
            True,
            assembly.focus.request_focus(corpus["f5"], "scenario branch focus"),
        )
        unmounted = assembly.tree.unmount("branch")
        assembly.app.drain(4096)
        context.assert_equal(
            "ac05.reloc.subtree-unmounted",
            "branch",
            None if unmounted is None else unmounted.identifier,
        )
        # Removing the subtree relocated focus deterministically onto the
        # remaining eligible widget: no dangling reference into the detached
        # subtree (D01:FOC-006/FOC-007).
        context.assert_equal(
            "ac05.reloc.focus-relocated-off-removed-subtree",
            "f1",
            _identifier(assembly.focus.focused),
        )
        corpus["f2"].set_enablement(Enablement.ENABLED)
        context.assert_equal(
            "ac05.reloc.scope-still-usable",
            True,
            assembly.focus.request_focus(corpus["f2"], "post-removal focus"),
        )
        context.assert_equal(
            "ac05.reloc.post-removal-focused",
            "f2",
            _identifier(assembly.focus.focused),
        )

    def cleanup(context: ScenarioContext) -> None:
        assembly: Assembly | None = state.pop("assembly", None)
        if assembly is not None:
            assembly.close()
        state.pop("corpus", None)

    return ScenarioScript(
        setup=setup,
        steps=(
            Step(id="initial-frame", run=start),
            Step(id="disable-relocates-forward", run=disable_relocates_forward),
            Step(id="hide-relocates-forward", run=hide_relocates_forward),
            Step(
                id="forward-reaches-nested-subtree", run=forward_reaches_nested_subtree
            ),
            Step(
                id="backward-when-forward-exhausted",
                run=backward_when_forward_exhausted,
            ),
            Step(id="default-then-exhausted", run=default_then_exhausted),
            Step(id="subtree-removal-no-dangling", run=subtree_removal_no_dangling),
        ),
        cleanup=cleanup,
    )


# --------------------------------------------------------------------------
# AC-05-MODAL-TRAP-FSM
# --------------------------------------------------------------------------


def _states(assembly: Assembly) -> list[list[str]]:
    return [
        [transition.from_state.value, transition.to_state.value]
        for transition in assembly.focus.transitions
    ]


def _modal_script() -> ScenarioScript:
    state: dict[str, Any] = {}

    def setup(context: ScenarioContext) -> None:
        corpus = _main_corpus()
        assembly = _build_assembly(
            app_id="ac05-modal",
            clock=VirtualClock(),
            root=corpus["root"],
            scope_id="main",
            initial_focus=corpus["search"],
            recorder=context.adapters("recorder"),
        )
        _register_scoped_commands(assembly)
        state["assembly"] = assembly
        state["corpus"] = corpus

    def start_and_trap(context: ScenarioContext) -> None:
        assembly: Assembly = state["assembly"]
        corpus = state["corpus"]
        assembly.session.start()
        assembly.started = True
        frame = assembly.render()
        context.assert_equal(
            "ac05.modal.first-frame-committed",
            True,
            frame is not None and frame.commit_succeeded,
        )
        dialog: Dialog = corpus["confirm"]
        context.assert_equal("ac05.modal.open", True, dialog.open("scenario"))
        assembly.app.drain(4096)
        # Lay the overlay out so pointer hit testing sees the real backdrop
        # and panel geometry, and record the trapped frame.
        trapped_frame = assembly.render()
        context.assert_equal(
            "ac05.modal.trapped-frame-committed",
            True,
            trapped_frame is not None and trapped_frame.commit_succeeded,
        )
        context.assert_equal(
            "ac05.modal.trap-state-trapped",
            TrapState.TRAPPED.value,
            assembly.focus.trap_state.value,
        )
        context.assert_equal(
            "ac05.modal.trapping-then-trapped",
            [
                [TrapState.UNTRAPPED.value, TrapState.TRAPPING.value],
                [TrapState.TRAPPING.value, TrapState.TRAPPED.value],
            ],
            _states(assembly),
        )
        context.assert_equal(
            "ac05.modal.scope-pushed-event",
            True,
            "focus.scope.pushed" in assembly.journal_types(),
        )
        dialog_widgets = _dialog_subtree(assembly, dialog)
        focused_in_dialog = any(assembly.focus.focused is w for w in dialog_widgets)
        context.assert_equal("ac05.modal.focus-inside-modal", True, focused_in_dialog)

    def outside_keyboard_rejected(context: ScenarioContext) -> None:
        assembly: Assembly = state["assembly"]
        corpus = state["corpus"]
        before = assembly.focus.trap_violations
        accepted = assembly.focus.request_focus(corpus["notes"], "outside-request")
        context.assert_equal("ac05.modal.outside-request-rejected", False, accepted)
        context.assert_equal(
            "ac05.modal.violation-counted",
            before + 1,
            assembly.focus.trap_violations,
        )
        context.assert_equal(
            "ac05.modal.violation-event",
            True,
            "focus.trap.violation" in assembly.journal_types(),
        )
        context.assert_equal(
            "ac05.modal.focus-still-inside",
            TrapState.TRAPPED.value,
            assembly.focus.trap_state.value,
        )

    def outside_pointer_rejected(context: ScenarioContext) -> None:
        assembly: Assembly = state["assembly"]
        corpus = state["corpus"]
        dialog: Dialog = corpus["confirm"]
        violations = assembly.focus.trap_violations
        # A press on the dimmed backdrop far from the centered panel.
        routed = assembly.feed(_sgr_press(2, 23))
        context.assert_equal(
            "ac05.modal.outside-press-routed",
            ["input.mouse.pressed"],
            [event.type for event in routed],
        )
        context.assert_equal(
            "ac05.modal.outside-press-handled",
            [True],
            [event.handled for event in routed],
        )
        context.assert_equal(
            "ac05.modal.outside-press-violation",
            violations + 1,
            assembly.focus.trap_violations,
        )
        context.assert_equal(
            "ac05.modal.reject-keeps-dialog-open", True, dialog.is_open
        )
        release = assembly.feed(_sgr_release(2, 23))
        context.assert_equal(
            "ac05.modal.release-routed",
            ["input.mouse.released"],
            [event.type for event in release],
        )
        context.assert_equal(
            "ac05.modal.outside-release-no-activation",
            [],
            assembly.activations(),
        )

    def nested_modal_and_unwind(context: ScenarioContext) -> None:
        assembly: Assembly = state["assembly"]
        corpus = state["corpus"]
        inner: Dialog = corpus["nested"]
        context.assert_equal("ac05.modal.nested-open", True, inner.open("scenario"))
        assembly.app.drain(4096)
        context.assert_equal(
            "ac05.modal.nested-stacks-trapping",
            [
                [TrapState.UNTRAPPED.value, TrapState.TRAPPING.value],
                [TrapState.TRAPPING.value, TrapState.TRAPPED.value],
                [TrapState.TRAPPED.value, TrapState.TRAPPING.value],
                [TrapState.TRAPPING.value, TrapState.TRAPPED.value],
            ],
            _states(assembly),
        )
        # Recorded Tab byte: traversal stays inside the trapping scope.
        before = _identifier(assembly.focus.focused)
        routed = assembly.feed(BYTE_TAB)
        after = assembly.focus.focused
        inside = _dialog_subtree(assembly, inner) + _dialog_subtree(
            assembly, corpus["confirm"]
        )
        context.assert_equal(
            "ac05.modal.tab-byte-decoded",
            [{"key": "Tab", "text": None, "repeat": False}],
            [dict(event.payload) for event in routed],
        )
        context.assert_equal(
            "ac05.modal.tab-stays-inside-trap",
            True,
            after is not None and any(after is w for w in inside),
        )
        context.assert_equal(
            "ac05.modal.tab-moves-inside-trap",
            True,
            after is not None and after.identifier != before,
        )
        # Recorded lone Esc under virtual time: the parser resolves the
        # held byte to the canonical key name "Esc". Truthful observation:
        # the dialog panel currently compares against "Escape" — a name the
        # normalizer never produces — so the recorded Esc byte falls through
        # to input.key.unhandled instead of dismissing the dialog. The
        # defect is recorded here and in the handoff, not hidden.
        held = assembly.feed(BYTE_ESC)
        context.assert_equal("ac05.modal.esc-held-pending", [], held)
        resolved = assembly.flush_esc_delay()
        context.assert_equal(
            "ac05.modal.esc-resolved",
            [{"key": "Esc", "text": None, "repeat": False}],
            [dict(event.payload) for event in resolved],
        )
        context.assert_equal(
            "ac05.modal.esc-unhandled-by-dialog-observed",
            True,
            "input.key.unhandled" in assembly.journal_types() and inner.is_open,
        )
        # Close the inner modal through the public dismiss API and verify
        # the unwind restores the outer trapping scope.
        inner.dismiss("scenario")
        assembly.app.drain(4096)
        context.assert_equal("ac05.modal.inner-closed", False, inner.is_open)
        context.assert_equal(
            "ac05.modal.unwind-to-outer-trapped",
            [
                [TrapState.UNTRAPPED.value, TrapState.TRAPPING.value],
                [TrapState.TRAPPING.value, TrapState.TRAPPED.value],
                [TrapState.TRAPPED.value, TrapState.TRAPPING.value],
                [TrapState.TRAPPING.value, TrapState.TRAPPED.value],
                [TrapState.TRAPPED.value, TrapState.RESTORING.value],
                [TrapState.RESTORING.value, TrapState.TRAPPED.value],
            ],
            _states(assembly),
        )
        # Closing the outer restores the remembered base target.
        corpus["confirm"].dismiss("scenario")
        assembly.app.drain(4096)
        context.assert_equal(
            "ac05.modal.restore-remembered-target",
            "search",
            _identifier(assembly.focus.focused),
        )
        context.assert_equal(
            "ac05.modal.final-state-untrapped",
            TrapState.UNTRAPPED.value,
            assembly.focus.trap_state.value,
        )

    def empty_modal_fallback(context: ScenarioContext) -> None:
        assembly: Assembly = state["assembly"]
        baseline = len(assembly.focus.transitions)
        empty_root = Widget(WidgetConfig("empty-modal-root"))
        assembly.focus.push_scope(
            ScopeConfig("empty-modal", empty_root, modal=True), "scenario"
        )
        context.assert_equal(
            "ac05.modal.empty-scope-auto-unwound", 1, assembly.focus.scope_depth
        )
        context.assert_equal(
            "ac05.modal.empty-trap-diagnostic-event",
            True,
            "focus.trap.empty" in assembly.journal_types(),
        )
        context.assert_equal(
            "ac05.modal.empty-fsm-path",
            [
                [TrapState.UNTRAPPED.value, TrapState.TRAPPING.value],
                [TrapState.TRAPPING.value, TrapState.RESTORING.value],
                [TrapState.RESTORING.value, TrapState.UNTRAPPED.value],
            ],
            _states(assembly)[baseline:],
        )

    def dismiss_policy(context: ScenarioContext) -> None:
        assembly: Assembly = state["assembly"]
        corpus = state["corpus"]
        dialog: Dialog = corpus["pop"]
        dismissed: list[str] = []
        dialog.set_close_callback(lambda _result: dismissed.append("closed"))
        context.assert_equal("ac05.modal.dismiss-dialog-open", True, dialog.open("s"))
        assembly.app.drain(4096)
        context.assert_equal(
            "ac05.modal.dismiss-policy-trapped",
            TrapState.TRAPPED.value,
            assembly.focus.trap_state.value,
        )
        assembly.feed(_sgr_press(2, 23))
        assembly.app.drain(4096)
        context.assert_equal(
            "ac05.modal.outside-press-dismissed", False, dialog.is_open
        )
        context.assert_equal("ac05.modal.dismiss-callback-ran", ["closed"], dismissed)
        context.assert_equal(
            "ac05.modal.dismiss-restores-untrapped",
            TrapState.UNTRAPPED.value,
            assembly.focus.trap_state.value,
        )

    def cleanup(context: ScenarioContext) -> None:
        assembly: Assembly | None = state.pop("assembly", None)
        if assembly is not None:
            assembly.close()
        state.pop("corpus", None)

    return ScenarioScript(
        setup=setup,
        steps=(
            Step(id="start-and-trap", run=start_and_trap),
            Step(id="outside-keyboard-rejected", run=outside_keyboard_rejected),
            Step(id="outside-pointer-rejected", run=outside_pointer_rejected),
            Step(id="nested-modal-and-unwind", run=nested_modal_and_unwind),
            Step(id="empty-modal-fallback", run=empty_modal_fallback),
            Step(id="dismiss-policy", run=dismiss_policy),
        ),
        cleanup=cleanup,
    )


# --------------------------------------------------------------------------
# AC-05-ACTIVATION-EMERGENCY-CONVERGENCE
# --------------------------------------------------------------------------


def _activation_script() -> ScenarioScript:
    state: dict[str, Any] = {}

    def setup(context: ScenarioContext) -> None:
        corpus = _main_corpus()
        corpus["run"].set_command("scenario.activate", {"source": "pointer"})
        corpus["help"].set_command("scenario.activate", {"source": "keyboard"})
        assembly = _build_assembly(
            app_id="ac05-activation",
            clock=VirtualClock(),
            root=corpus["root"],
            scope_id="main",
            initial_focus=corpus["help"],
            recorder=context.adapters("recorder"),
        )
        observed = _register_scoped_commands(assembly)
        hostile: MisbehavingWidget = corpus["hostile"]
        assembly.router.add_handler(hostile, "input.*", hostile.handler)
        state["assembly"] = assembly
        state["corpus"] = corpus
        state["observed"] = observed

    def start(context: ScenarioContext) -> None:
        assembly: Assembly = state["assembly"]
        assembly.session.start()
        assembly.started = True
        frame = assembly.render()
        context.assert_equal(
            "ac05.activation.first-frame-committed",
            True,
            frame is not None and frame.commit_succeeded,
        )
        context.assert_equal(
            "ac05.activation.initial-focused",
            "help",
            _identifier(assembly.focus.focused),
        )

    def pointer_focuses_before_activation(context: ScenarioContext) -> None:
        assembly: Assembly = state["assembly"]
        corpus = state["corpus"]
        run_x, run_y = assembly.pointer_center(corpus["run"])
        press = assembly.feed(_sgr_press(run_x, run_y))
        context.assert_equal(
            "ac05.activation.press-routed",
            ["input.mouse.pressed"],
            [event.type for event in press],
        )
        context.assert_equal(
            "ac05.activation.press-focuses-target",
            "run",
            _identifier(assembly.focus.focused),
        )
        context.assert_equal(
            "ac05.activation.no-activation-before-release",
            [],
            assembly.activations(),
        )
        release = assembly.feed(_sgr_release(run_x, run_y))
        context.assert_equal(
            "ac05.activation.release-routed",
            ["input.mouse.released"],
            [event.type for event in release],
        )
        assembly.app.drain(4096)
        context.assert_equal(
            "ac05.activation.exactly-one-activation", 1, len(assembly.activations())
        )
        context.assert_equal(
            "ac05.activation.semantic-command-dispatched",
            1,
            assembly.invoked_commands().count("widget.activate"),
        )

    def stray_release_and_drag_off_suppressed(context: ScenarioContext) -> None:
        assembly: Assembly = state["assembly"]
        corpus = state["corpus"]
        run_x, run_y = assembly.pointer_center(corpus["run"])
        # A release without a matching press activates nothing.
        assembly.feed(_sgr_release(run_x, run_y))
        context.assert_equal(
            "ac05.activation.stray-release-zero", 1, len(assembly.activations())
        )
        # Press on run, drag, release over help: the capture holds the press
        # target and the mismatched release activates neither button.
        help_x, help_y = assembly.pointer_center(corpus["help"])
        assembly.feed(_sgr_press(run_x, run_y))
        assembly.feed(_sgr_release(help_x, help_y))
        context.assert_equal(
            "ac05.activation.drag-off-zero", 1, len(assembly.activations())
        )

    def keyboard_activation_converges(context: ScenarioContext) -> None:
        assembly: Assembly = state["assembly"]
        corpus = state["corpus"]
        assembly.focus.request_focus(corpus["help"], "keyboard convergence")
        routed = assembly.feed(BYTE_ENTER)
        context.assert_equal(
            "ac05.activation.enter-decoded",
            [{"key": "Enter", "text": None, "repeat": False}],
            [dict(event.payload) for event in routed],
        )
        assembly.app.drain(4096)
        context.assert_equal(
            "ac05.activation.keyboard-one-activation", 2, len(assembly.activations())
        )
        context.assert_equal(
            "ac05.activation.same-semantic-command",
            2,
            assembly.invoked_commands().count("widget.activate"),
        )
        # A key repeat belongs to one physical interaction: no activation.
        assembly.dispatch_key("Enter", repeat=True)
        context.assert_equal(
            "ac05.activation.repeat-suppressed", 2, len(assembly.activations())
        )

    def misbehaving_widget_contained(context: ScenarioContext) -> None:
        assembly: Assembly = state["assembly"]
        corpus = state["corpus"]
        hostile: MisbehavingWidget = corpus["hostile"]
        assembly.focus.request_focus(hostile, "misbehaving focus")
        errors_before = assembly.widget_errors()
        assembly.feed(BYTE_ENTER)
        context.assert_equal(
            "ac05.activation.misbehaving-raised", True, hostile.failures > 0
        )
        # The handler raised at the target and again on the unhandled-key
        # emission; both were contained as widget.error events.
        context.assert_equal(
            "ac05.activation.widget-errors-emitted",
            errors_before + 2,
            assembly.widget_errors(),
        )
        # The dispatcher stayed alive: traversal still works.
        moved = assembly.focus.focus_next("after-misbehavior")
        context.assert_equal("ac05.activation.dispatcher-survives", True, moved)

    def emergency_before_widget_handlers(context: ScenarioContext) -> None:
        assembly: Assembly = state["assembly"]
        corpus = state["corpus"]
        observed = state["observed"]
        hostile: MisbehavingWidget = corpus["hostile"]
        assembly.focus.request_focus(hostile, "emergency focus")
        failures_before = hostile.failures
        routed = assembly.feed(BYTE_F12_DIAGNOSTICS)
        context.assert_equal(
            "ac05.activation.f12-decoded",
            [{"key": "F12", "text": None, "repeat": False}],
            [dict(event.payload) for event in routed],
        )
        context.assert_equal(
            "ac05.activation.emergency-diagnostics-fired",
            1,
            len(observed["diagnostics"]),
        )
        context.assert_equal(
            "ac05.activation.emergency-handled",
            [True],
            [event.handled for event in routed],
        )
        # The misbehaving handler never ran for the emergency key: the
        # runtime evaluated the reserved binding first (AVUI-EVT-009).
        context.assert_equal(
            "ac05.activation.emergency-ran-before-widget-handlers",
            failures_before,
            hostile.failures,
        )
        # No keymap layer may shadow a reserved emergency chord.
        refused = assembly.router.keymap.add_binding_tracked(
            KeyBinding(
                KeymapLayer.USER_OVERRIDE,
                make_chord("F10"),
                command="user.grab",
                provenance="scenario",
            )
        )
        context.assert_equal("ac05.activation.emergency-shadow-refused", None, refused)
        quit_count = len(observed["quits"])
        assembly.feed(BYTE_F10_QUIT)
        for _ in range(50):
            if assembly.app.state is not AppState.RUNNING:
                break
            assembly.session.run_cycle()
        context.assert_equal(
            "ac05.activation.emergency-quit-fired",
            quit_count + 1,
            len(observed["quits"]),
        )
        context.assert_equal(
            "ac05.activation.shutdown-reached",
            "TERMINATED",
            assembly.app.state.value,
        )
        assembly.session.close("scenario complete")

    def cleanup(context: ScenarioContext) -> None:
        assembly: Assembly | None = state.pop("assembly", None)
        if assembly is not None:
            assembly.close()
        state.pop("corpus", None)
        state.pop("observed", None)

    return ScenarioScript(
        setup=setup,
        steps=(
            Step(id="start", run=start),
            Step(
                id="pointer-focuses-before-activation",
                run=pointer_focuses_before_activation,
            ),
            Step(
                id="stray-release-and-drag-off-suppressed",
                run=stray_release_and_drag_off_suppressed,
            ),
            Step(id="keyboard-activation-converges", run=keyboard_activation_converges),
            Step(id="misbehaving-widget-contained", run=misbehaving_widget_contained),
            Step(
                id="emergency-before-widget-handlers",
                run=emergency_before_widget_handlers,
            ),
        ),
        cleanup=cleanup,
    )


# --------------------------------------------------------------------------
# Registry
# --------------------------------------------------------------------------


def build_registry() -> ScenarioRegistry:
    registry = ScenarioRegistry()
    uniqueness = _focus_uniqueness_script()
    registry.register(
        ScenarioDefinition(
            id="AC-05-FOCUS-UNIQUENESS-TRAVERSAL",
            title="Exactly one focus target per scope with deterministic traversal",
            family="AC-INPUT",
            requirements=FOCUS_REQUIREMENTS,
            profile=HEADLESS_PROFILE,
            implementation="python",
            capabilities=("headless", "virtual-time"),
            setup=uniqueness.setup,
            steps=uniqueness.steps,
            cleanup=uniqueness.cleanup,
        )
    )
    relocation = _relocation_script()
    registry.register(
        ScenarioDefinition(
            id="AC-05-RELOCATION-DETERMINISTIC",
            title="Focus relocation is deterministic and never dangles",
            family="AC-INPUT",
            requirements=RELOCATION_REQUIREMENTS,
            profile=HEADLESS_PROFILE,
            implementation="python",
            capabilities=("headless", "virtual-time"),
            setup=relocation.setup,
            steps=relocation.steps,
            cleanup=relocation.cleanup,
        )
    )
    modal = _modal_script()
    registry.register(
        ScenarioDefinition(
            id="AC-05-MODAL-TRAP-FSM",
            title="Modal focus trapping follows the specified state machine",
            family="AC-INPUT",
            requirements=MODAL_REQUIREMENTS,
            profile=HEADLESS_PROFILE,
            implementation="python",
            capabilities=("headless", "virtual-time"),
            setup=modal.setup,
            steps=modal.steps,
            cleanup=modal.cleanup,
        )
    )
    activation = _activation_script()
    registry.register(
        ScenarioDefinition(
            id="AC-05-ACTIVATION-EMERGENCY-CONVERGENCE",
            title="Activation converges and emergency bindings survive misbehavior",
            family="AC-INPUT",
            requirements=ACTIVATION_REQUIREMENTS,
            profile=HEADLESS_PROFILE,
            implementation="python",
            capabilities=("headless", "virtual-time"),
            setup=activation.setup,
            steps=activation.steps,
            cleanup=activation.cleanup,
        )
    )
    return registry


__all__ = [
    "HEADLESS_PROFILE",
    "build_registry",
]
