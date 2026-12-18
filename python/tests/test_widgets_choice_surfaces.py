"""Select/Menu/CommandPalette overlay and command conformance tests
(AVUI-WID-036)."""

from __future__ import annotations

from dataclasses import dataclass
import gc
from typing import Any
import weakref

import pytest

from avui import ArgumentError
from avui.backend import HeadlessBackend, HeadlessConfig
from avui.commands import (
    ArgField,
    ArgKind,
    CommandContext,
    CommandExposure,
    CommandRegistry,
    CommandResult,
    CommandStatus,
    HandlerTier,
)
from avui.core import Lifecycle, Point, Rect, Size, Visibility
from avui.data import (
    KeyedListModel,
    WidgetBindingRegistry,
    make_property_adapter,
)
from avui.events import EventRouter
from avui.focus import FocusManager, ScopeConfig, TrapState
from avui.layout import LayoutEngine, LayoutEngineConfig
from avui.render import Canvas, FramePipeline, Painter
from avui.runtime import (
    Event,
    EventEmitter,
    Lane,
    Message,
    PostResult,
    RuntimeQueue,
    Scheduler,
    VirtualClock,
    lane_capacity,
)
from avui.widget import (
    PropertyAssignStatus,
    PresentationState,
    WidgetConfig,
    WidgetRegistry,
    WidgetTree,
    WidgetTreeConfig,
)
from avui.widgets import (
    BASELINE_WIDGET_NAMES,
    CHOICE_SURFACE_WIDGET_NAMES,
    CommandPalette,
    Menu,
    OperationsPaletteBinding,
    OperationsPaletteCatalog,
    Select,
    choice_surface_widget_registrations,
    register_baseline_widgets,
    register_choice_surface_widgets,
)


def item(identifier: object, label: str, command: str = "") -> dict[str, object]:
    output: dict[str, object] = {"id": identifier, "label": label}
    if command:
        output["command"] = command
    return output


@dataclass(slots=True)
class Harness:
    surface: Select | Menu | CommandPalette
    tree: WidgetTree
    queue: RuntimeQueue
    clock: VirtualClock
    scheduler: Scheduler
    emitter: EventEmitter
    commands: CommandRegistry
    focus: FocusManager
    router: EventRouter
    widget_events: list[Event]
    diagnostics: list[str]
    viewport: Size = Size(48, 14)

    def key(self, value: str, *, repeat: bool = False) -> Event:
        return self.emitter.emit("input.key.pressed", {"key": value, "repeat": repeat})

    def text(self, value: str) -> Event:
        return self.emitter.emit("input.text", {"text": value})

    def mouse(self, event_type: str, x: int, y: int) -> Event:
        return self.emitter.emit(
            event_type,
            {
                "x": x,
                "y": y,
                "button": "left",
                "delta_x": 0,
                "delta_y": 0,
                "capture": False,
            },
        )

    def drain_and_arrange(self) -> None:
        self.queue.drain()
        self.queue.drain()
        for root in self.tree.roots:
            if root is self.surface:
                continue
            root.measure(self.viewport)
            root.arrange(Rect(Point(), self.viewport))

    def open_with_keyboard(self) -> None:
        self.router.dispatch_input(self.key("Enter"))
        assert not self.surface.popup_open
        self.drain_and_arrange()
        assert self.surface.popup_open
        assert len(self.tree.roots) == 2
        assert self.focus.trap_state is TrapState.TRAPPED

    def paint_rows(self) -> tuple[str, ...]:
        canvas = Canvas(self.viewport)
        painter = Painter(canvas, canvas.bounds)
        for root in self.tree.roots:
            root.paint(painter)
        return tuple(
            "".join(
                canvas.cell(Point(x, y)).grapheme for x in range(self.viewport.width)
            )
            for y in range(self.viewport.height)
        )


def mounted(
    surface: Select | Menu | CommandPalette,
    *,
    configure_commands: Any = None,
) -> Harness:
    queue = RuntimeQueue()
    clock = VirtualClock()
    scheduler = Scheduler(clock, queue)
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    emitter = EventEmitter(next_sequence, clock, "choice-test")
    commands = CommandRegistry(emitter)
    if configure_commands is not None:
        configure_commands(commands)
    focus = FocusManager(emitter)
    router = EventRouter(emitter, commands)
    router.set_focus_manager(focus)
    widget_events: list[Event] = []
    diagnostics: list[str] = []
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            scheduler=scheduler,
            command_registry=commands,
            focus_manager=focus,
            router=router,
            event_sink=widget_events.append,
            diagnostic_sink=diagnostics.append,
        )
    )
    tree.mount_root(surface)
    surface.measure(Size(20, 1))
    surface.arrange(Rect.from_xywh(1, 1, 20, 1))
    queue.drain()
    focus.push_scope(ScopeConfig("main", surface))
    assert focus.request_focus(surface, "test") or focus.focused is surface
    return Harness(
        surface,
        tree,
        queue,
        clock,
        scheduler,
        emitter,
        commands,
        focus,
        router,
        widget_events,
        diagnostics,
    )


def keyed_model(identifier: str, records: list[dict[str, object]]) -> KeyedListModel:
    model = KeyedListModel(identifier, "id")
    model.replace_all(records)
    return model


def test_shutdown_exhausts_popup_trigger_timer_and_model_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = keyed_model(
        "menus",
        [item("alpha", "Alpha"), item("beta", "Beta")],
    )
    menu = Menu(WidgetConfig("menu"), source)
    runtime = mounted(menu)
    runtime.open_with_keyboard()
    event = runtime.router.dispatch_input(runtime.text("a"))
    assert event.handled
    timer = menu._typeahead_timer
    panel = runtime.tree.find(f"{menu.popup_root_id}/panel")
    assert panel is not None
    popup_handlers = tuple(panel._handlers)
    command_handlers = tuple(menu._command_handlers)
    router_handlers = tuple(menu._router_handlers)
    assert timer is not None
    assert popup_handlers and command_handlers and router_handlers
    cancel = runtime.scheduler.cancel
    remove_command = runtime.commands.remove_handler
    remove_router = runtime.router.remove_handler
    clear_argument = menu._clear_argument_entry
    set_interaction = menu.set_interaction
    calls: list[str] = []

    def hostile_cancel(identifier: int) -> bool:
        calls.append(f"timer:{identifier}")
        cancel(identifier)
        raise RuntimeError(f"timer {identifier} cleanup failed")

    def hostile_command(identifier: int) -> bool:
        calls.append(f"command:{identifier}")
        remove_command(identifier)
        raise ValueError(f"command {identifier} cleanup failed")

    def hostile_router(identifier: int) -> bool:
        calls.append(f"router:{identifier}")
        remove_router(identifier)
        raise LookupError(f"router {identifier} cleanup failed")

    def hostile_clear_argument() -> None:
        calls.append("argument-state")
        clear_argument()
        raise OSError("argument state cleanup failed")

    def hostile_set_interaction(dimension: str, value: str) -> bool:
        calls.append(f"interaction:{dimension}:{value}")
        set_interaction(dimension, value)
        raise ArithmeticError("interaction cleanup failed")

    monkeypatch.setattr(runtime.scheduler, "cancel", hostile_cancel)
    monkeypatch.setattr(runtime.commands, "remove_handler", hostile_command)
    monkeypatch.setattr(runtime.router, "remove_handler", hostile_router)
    monkeypatch.setattr(menu, "_clear_argument_entry", hostile_clear_argument)
    monkeypatch.setattr(menu, "set_interaction", hostile_set_interaction)
    with pytest.raises(BaseExceptionGroup, match="widget shutdown cleanup failed"):
        runtime.tree.shutdown_unmount_all()

    assert calls == [
        *(f"router:{identifier}" for identifier in popup_handlers),
        "argument-state",
        "interaction:open:closed",
        f"timer:{timer}",
        *(f"command:{identifier}" for identifier in command_handlers),
        *(f"router:{identifier}" for identifier in router_handlers),
    ]
    assert timer not in runtime.scheduler._timers
    assert runtime.commands._handlers == []
    assert runtime.router._handlers == []
    assert panel._handlers == []
    assert panel._router is None
    assert panel.lifecycle is Lifecycle.DISPOSED
    assert menu._typeahead_timer is None
    assert menu._typeahead == ""
    assert menu._command_handlers == []
    assert menu._router_handlers == []
    assert menu._scheduler is None
    assert menu._commands is None
    assert menu._router is None
    assert menu._focus is None
    assert menu._mounted_tree is None
    assert menu._model_subscription == 0
    assert source._observers == []
    assert not menu.popup_open
    assert not menu._opening_pending
    assert menu._argument_item is None
    assert menu.lifecycle is Lifecycle.DISPOSED
    assert runtime.tree.roots == ()


def test_select_filters_chooses_and_restores_invoker_focus() -> None:
    model = keyed_model("choices", [item("alpha", "Alpha"), item("beta", "Beta")])
    select = Select(WidgetConfig("choice"), model)
    select.set_placeholder("Pick one")
    harness = mounted(select)

    harness.open_with_keyboard()
    layer = harness.tree.roots[1]
    panel = harness.tree.find(f"{select.popup_root_id}/panel")
    assert panel is not None
    harness.router.dispatch_input(harness.text("be"))
    assert select.filter == "be"
    assert select.cursor_key == "beta"
    assert select.visible_item_count == 1

    harness.router.dispatch_input(harness.key("Enter"))
    assert not select.popup_open
    assert select.selected_key == "beta"
    assert len(harness.widget_events) == 1
    assert harness.widget_events[0].type == "select.chosen"
    assert harness.widget_events[0].payload == {
        "key": "beta",
        "command": None,
        "previous": None,
        "correlation": "",
    }
    assert harness.focus.focused is select
    harness.drain_and_arrange()
    assert len(harness.tree.roots) == 1
    assert layer.lifecycle is Lifecycle.DISPOSED
    assert panel.lifecycle is Lifecycle.DISPOSED
    assert harness.paint_rows()[1][1:9] == "Beta v  "
    assert not select.persistence_fields
    assert select.inspect()["accessibility"]["role"] == "combobox"


def test_saturated_close_queue_hides_overlay_and_reopen_recovers() -> None:
    select = Select(
        WidgetConfig("choice"),
        keyed_model("choices", [item("alpha", "Alpha")]),
    )
    harness = mounted(select)
    harness.open_with_keyboard()

    for index in range(lane_capacity(Lane.INTERNAL)):
        assert (
            harness.queue.post(
                Message(
                    Lane.INTERNAL,
                    lambda: None,
                    coalesce_key=f"fill-{index}",
                )
            )
            is PostResult.ACCEPTED
        )

    harness.router.dispatch_input(harness.key("Esc"))
    assert not select.popup_open
    assert len(harness.tree.roots) == 2
    stale = harness.tree.roots[1]
    assert stale.visibility is Visibility.HIDDEN
    assert "next open or owner unmount" in harness.diagnostics[-1]

    while harness.queue.depth(Lane.INTERNAL):
        harness.queue.drain()
    harness.router.dispatch_input(harness.key("Enter"))
    harness.drain_and_arrange()
    assert select.popup_open
    assert len(harness.tree.roots) == 2
    assert stale.lifecycle is Lifecycle.DISPOSED
    assert harness.tree.roots[1] is not stale
    assert harness.tree.roots[1].visibility is Visibility.VISIBLE


def test_menu_predicate_disablement_skips_without_executing() -> None:
    calls = {"predicate": 0, "blocked": 0, "ready": 0}

    def configure(commands: CommandRegistry) -> None:
        assert commands.register_command("app.blocked", "Blocked")
        assert commands.register_command("app.ready", "Ready")

        def blocked_enabled(_context: CommandContext) -> bool:
            calls["predicate"] += 1
            return False

        def blocked(_context: CommandContext) -> CommandResult:
            calls["blocked"] += 1
            return CommandResult.completed()

        def ready(_context: CommandContext) -> CommandResult:
            calls["ready"] += 1
            return CommandResult.completed()

        commands.add_handler(
            "app.blocked",
            HandlerTier.APPLICATION,
            "",
            blocked_enabled,
            blocked,
            lambda _context: "needs a session",
        )
        commands.add_handler("app.ready", HandlerTier.VIEW_SCOPE, "main", None, ready)

    model = keyed_model(
        "actions",
        [
            item("blocked", "Blocked action", "app.blocked"),
            item("divider", "divider"),
            item("ready", "Ready action", "app.ready"),
        ],
    )
    menu = Menu(WidgetConfig("actions"), model)
    assert menu.set_separators(["divider"])
    menu.set_placeholder("Actions")
    harness = mounted(menu, configure_commands=configure)

    harness.open_with_keyboard()
    rows = harness.paint_rows()
    assert "needs a session" in rows[2]
    assert "----------" in rows[3]
    assert calls["predicate"] > 0
    assert calls["blocked"] == 0
    assert menu.cursor_key == "ready"
    accessibility = menu.inspect()["accessibility"]
    assert accessibility["items"][0]["enabled"] is False
    assert accessibility["items"][1]["role"] == "separator"

    harness.router.dispatch_input(harness.key("Enter"))
    assert calls["ready"] == 1
    assert calls["blocked"] == 0
    assert harness.widget_events[-1].type == "menu.invoked"
    assert harness.widget_events[-1].payload["command"] == "app.ready"


def test_nested_menu_keyboard_hover_typeahead_and_outside_dismissal() -> None:
    model = keyed_model("menus", [item("file", "File"), item("help", "Help")])
    menu = Menu(WidgetConfig("main-menu"), model)
    assert menu.set_submenus(
        [
            {
                "parent": "file",
                "items": [item("open", "Open"), item("recent", "Recent")],
            },
            {"parent": "recent", "items": [item("project", "Project")]},
        ]
    )
    harness = mounted(menu)

    harness.open_with_keyboard()
    harness.router.dispatch_input(harness.key("Right"))
    assert menu.submenu_depth == 1
    assert menu.cursor_key == "open"
    harness.router.dispatch_input(harness.text("r"))
    assert menu.cursor_key == "recent"
    harness.router.dispatch_input(harness.key("Right"))
    assert menu.submenu_depth == 2
    assert menu.cursor_key == "project"
    harness.drain_and_arrange()
    rows = harness.paint_rows()
    assert "File >" in rows[2]
    assert "Project" in rows[2]

    harness.router.dispatch_input(harness.key("Left"))
    assert menu.submenu_depth == 1
    harness.router.dispatch_input(harness.key("Esc"))
    assert menu.submenu_depth == 0

    harness.drain_and_arrange()
    panel = harness.tree.find(f"{menu.popup_root_id}/panel")
    assert panel is not None
    harness.router.dispatch_input(
        harness.mouse(
            "input.mouse.moved",
            panel.content_rect.origin.x,
            panel.content_rect.origin.y,
        )
    )
    assert menu.submenu_depth == 1

    harness.router.dispatch_input(harness.mouse("input.mouse.pressed", 47, 13))
    assert not menu.popup_open
    assert harness.focus.trap_state is TrapState.UNTRAPPED
    harness.drain_and_arrange()
    assert len(harness.tree.roots) == 1


def test_palette_invokes_command_and_owner_bound_overlay_cannot_leak() -> None:
    calls = 0

    def configure(commands: CommandRegistry) -> None:
        assert commands.register_command("app.run", "Run")

        def run(_context: CommandContext) -> CommandResult:
            nonlocal calls
            calls += 1
            return CommandResult.completed()

        commands.add_handler("app.run", HandlerTier.APPLICATION, "", None, run)

    palette = CommandPalette(
        WidgetConfig("palette"),
        keyed_model("commands", [item("run", "Run command", "app.run")]),
    )
    harness = mounted(palette, configure_commands=configure)

    harness.open_with_keyboard()
    accessibility = palette.inspect()["accessibility"]
    assert accessibility["role"] == "dialog"
    assert accessibility["outside_press"] == "dismiss"
    harness.router.dispatch_input(harness.key("Enter"))
    assert calls == 1
    assert harness.widget_events[-1].type == "palette.invoked"
    harness.drain_and_arrange()

    assert palette.open_popup()
    harness.drain_and_arrange()
    assert len(harness.tree.roots) == 2
    removed = harness.tree.unmount("palette")
    assert removed is palette
    assert not harness.tree.roots
    assert harness.focus.trap_state is TrapState.UNTRAPPED


def test_palette_validates_typed_arguments_and_redacts_sensitive_input() -> None:
    received: dict[str, Any] | None = None

    def configure(commands: CommandRegistry) -> None:
        assert commands.register_command(
            "app.run",
            "Run",
            (
                ArgField("count", ArgKind.INTEGER, required=True),
                ArgField("verbose", ArgKind.BOOLEAN),
                ArgField("token", ArgKind.STRING, sensitive=True),
            ),
        )

        def run(context: CommandContext) -> CommandResult:
            nonlocal received
            received = dict(context.args)
            return CommandResult.completed()

        commands.add_handler("app.run", HandlerTier.APPLICATION, "", None, run)

    model = keyed_model(
        "typed-commands",
        [
            {
                "id": "run",
                "label": "Run command",
                "command": "app.run",
                "command_args": {},
                "argument_schema": [
                    {
                        "name": "count",
                        "kind": "integer",
                        "required": True,
                        "sensitive": False,
                    },
                    {
                        "name": "verbose",
                        "kind": "boolean",
                        "required": False,
                        "sensitive": False,
                    },
                    {
                        "name": "token",
                        "kind": "string",
                        "required": False,
                        "sensitive": True,
                    },
                ],
            }
        ],
    )
    palette = CommandPalette(WidgetConfig("typed"), model)
    harness = mounted(palette, configure_commands=configure)
    journal: list[Event] = []
    harness.router.set_journal(journal.append)

    harness.open_with_keyboard()
    harness.router.dispatch_input(harness.key("Enter"))
    assert palette.argument_entry_open
    assert received is None
    assert not palette.submit_arguments()
    assert "required" in palette.argument_error

    harness.router.dispatch_input(harness.text("oops"))
    assert not palette.submit_arguments()
    assert "integer" in palette.argument_error
    assert palette.set_argument_value("count", "3")
    harness.router.dispatch_input(harness.key("Tab"))
    harness.router.dispatch_input(harness.key("Space"))
    harness.router.dispatch_input(harness.key("Tab"))
    harness.router.dispatch_input(harness.text("secret-value"))
    assert journal[-1].payload["text"] == "[REDACTED]"

    inspected = palette.inspect()
    fields = inspected["choice"]["argument_entry"]["fields"]
    assert fields[2]["value"] == "[REDACTED]"
    assert "secret-value" not in repr(inspected)
    harness.drain_and_arrange()
    assert "[REDACTED]" in "\n".join(harness.paint_rows())

    harness.router.dispatch_input(harness.key("Enter"))
    assert not palette.popup_open
    assert not palette.argument_entry_open
    assert received == {
        "count": 3,
        "verbose": True,
        "token": "secret-value",
    }


def test_bound_operations_palette_refreshes_recent_state_before_open() -> None:
    def configure(commands: CommandRegistry) -> None:
        assert commands.register_command(
            "app.run", "Run", exposure=CommandExposure.safe()
        )
        commands.add_handler(
            "app.run",
            HandlerTier.APPLICATION,
            "",
            None,
            lambda _context: CommandResult.completed(),
        )

    palette = CommandPalette(WidgetConfig("operations"))
    harness = mounted(palette, configure_commands=configure)
    catalog = OperationsPaletteCatalog(
        harness.commands,
        widgets=harness.tree,
    )
    binding = OperationsPaletteBinding(
        catalog,
        palette,
        lambda: CommandContext(
            target=palette,
            view_id="main",
            scope_id="main",
        ),
    )

    assert harness.commands.invoke("app.run").status is CommandStatus.COMPLETED
    harness.open_with_keyboard()
    run = next(
        row
        for row in (palette.model.at(index) for index in range(palette.model.size))
        if row["id"] == "command:app.run"
    )
    assert run["recent"] is True

    binding.close()
    catalog.close()


def test_palette_model_refresh_may_remove_itself_during_delivery() -> None:
    palette = CommandPalette(WidgetConfig("self-refresh"))
    harness = mounted(palette)
    calls = 0

    def refresh() -> None:
        nonlocal calls
        calls += 1
        palette.set_model_refresh(None)

    palette.set_model_refresh(refresh)
    assert palette.open_popup()
    assert calls == 1
    assert palette.popup_open
    harness.router.dispatch_input(harness.key("Esc"))


def test_overlay_dismiss_command_closes_active_popup() -> None:
    select = Select(
        WidgetConfig("overlay-select"),
        keyed_model("overlay-command", [item("one", "One"), item("two", "Two")]),
    )
    harness = mounted(select)
    harness.open_with_keyboard()
    context = CommandContext(target=select, scope_id=select.popup_root_id)

    assert harness.commands.is_enabled("overlay.dismiss", context)
    result = harness.commands.invoke("overlay.dismiss", None, context)
    assert result.status is CommandStatus.COMPLETED
    assert not select.popup_open
    assert harness.focus.active_scope is not None
    assert harness.focus.active_scope.id == "main"
    assert not harness.commands.is_enabled("overlay.dismiss", context)


def test_palette_terminal_teardown_releases_model_refresh_owner() -> None:
    class Refresh:
        def __call__(self) -> None:
            return None

    refresh = Refresh()
    owner = weakref.ref(refresh)
    palette = CommandPalette(WidgetConfig("refresh-owner"))
    palette.set_model_refresh(refresh)
    harness = mounted(palette)
    del refresh
    gc.collect()
    assert owner() is not None

    harness.tree.shutdown_unmount_all()
    gc.collect()
    assert owner() is None
    assert palette._model_refresh is None
    assert palette.lifecycle is Lifecycle.DISPOSED


def test_failed_item_command_keeps_popup_open_with_bounded_diagnostic() -> None:
    def configure(commands: CommandRegistry) -> None:
        assert commands.register_command("app.fail", "Fail")
        commands.add_handler(
            "app.fail",
            HandlerTier.APPLICATION,
            "",
            None,
            lambda _context: CommandResult(
                CommandStatus.FAILED, error="intentional failure"
            ),
        )

    menu = Menu(
        WidgetConfig("failure-menu"),
        keyed_model("failures", [item("fail", "Fail", "app.fail")]),
    )
    harness = mounted(menu, configure_commands=configure)
    harness.open_with_keyboard()
    harness.router.dispatch_input(harness.key("Enter"))
    assert menu.popup_open
    assert "kept its popup open: intentional failure" in harness.diagnostics[-1]
    assert not harness.widget_events


def test_submenu_validation_is_atomic_bounded_and_type_exact() -> None:
    menu = Menu(
        WidgetConfig("guarded"),
        keyed_model("menu", [item("root", "Root"), item(True, "Boolean")]),
    )
    missing = [{"parent": "missing", "items": [item("child", "Child")]}]
    assert not menu.set_submenus(missing)
    assert "not reachable" in menu.structure_error
    assert menu.submenus == []

    too_many = [
        {
            "parent": "root",
            "items": [item(f"item-{index}", "Item") for index in range(4097)],
        }
    ]
    assert not menu.set_submenus(too_many)
    assert "exceeds 4096" in menu.structure_error
    assert menu.submenus == []

    assert menu.set_separators([True, 1])
    assert menu.separators == (True, 1)
    assert not menu.set_separators([True, True])
    assert menu.separators == (True, 1)
    assert not menu.set_separators([1, 1.0])
    assert menu.separators == (True, 1)

    previous = menu.submenus
    assert not menu.set_submenus(
        [{"parent": "root", "items": [item("bad", "Bad")], "extra": object()}]
    )
    assert "exact JSON" in menu.structure_error
    assert menu.submenus == previous


def test_choice_surface_arguments_are_structured_before_state_changes() -> None:
    select = Select(WidgetConfig("choice-arguments"))
    with pytest.raises(ArgumentError) as cursor_failure:
        select.move_cursor("next")  # type: ignore[arg-type]
    assert cursor_failure.value.context == {
        "address": "avui://app/avui/view/main/widget/choice-arguments",
        "parameter": "delta",
        "source": "avui.widgets.choice_surfaces.Select.move_cursor",
    }
    with pytest.raises(ArgumentError) as filter_failure:
        select.set_filter("\ud800")
    assert filter_failure.value.context == {
        "address": "avui://app/avui/view/main/widget/choice-arguments",
        "parameter": "value",
        "source": "avui.widgets.choice_surfaces.Select.set_filter",
    }
    assert select.filter == "" and select.cursor_key is None

    palette = CommandPalette(WidgetConfig("palette-arguments"))
    with pytest.raises(ArgumentError) as callback_failure:
        palette.set_command_invoker(object())  # type: ignore[arg-type]
    assert callback_failure.value.context == {
        "address": "avui://app/avui/view/main/widget/palette-arguments",
        "parameter": "invoker",
        "source": "avui.widgets.choice_surfaces.CommandPalette.set_command_invoker",
    }


def test_palette_invoker_and_refresh_contract_failures_degrade_in_place() -> None:
    class HostileFailure(Exception):
        def __str__(self) -> str:
            raise AssertionError("diagnostic conversion failed")

    def configure(commands: CommandRegistry) -> None:
        assert commands.register_command("app.run", "Run")
        commands.add_handler(
            "app.run",
            HandlerTier.APPLICATION,
            "",
            None,
            lambda _context: CommandResult.completed(),
        )

    palette = CommandPalette(
        WidgetConfig("callback-contracts"),
        keyed_model("callback-items", [item("run", "Run", "app.run")]),
    )
    harness = mounted(palette, configure_commands=configure)
    palette.set_command_invoker(lambda _command, _args, _context: object())  # type: ignore[arg-type,return-value]
    harness.open_with_keyboard()
    harness.router.dispatch_input(harness.key("Enter"))
    assert palette.popup_open
    assert "returned a non-result" in harness.diagnostics[-1]
    assert not harness.widget_events

    def hostile_invoker(
        _command: str, _args: dict[str, Any], _context: CommandContext
    ) -> CommandResult:
        raise HostileFailure()

    palette.set_command_invoker(hostile_invoker)
    harness.router.dispatch_input(harness.key("Enter"))
    assert palette.popup_open
    assert "choice-surface callback failed: internal" in harness.diagnostics[-1]

    palette.dismiss_popup()

    def hostile_refresh() -> None:
        raise HostileFailure()

    palette.set_model_refresh(hostile_refresh)
    assert not palette.open_popup()
    assert not palette.popup_open
    assert "choice-surface callback failed: internal" in harness.diagnostics[-1]


def test_model_changes_preserve_stable_cursor_and_filter_is_bounded() -> None:
    model = keyed_model(
        "changing",
        [item("first", "First"), item("second", "Second")],
    )
    select = Select(WidgetConfig("changing-select"), model)
    assert select.move_cursor(1)
    assert select.cursor_key == "second"
    model.replace_all([item("second", "Second renamed"), item("third", "Third")])
    assert select.cursor_key == "second"

    select.set_filter("x" * 2000)
    assert len(select.filter.encode("utf-8")) == 1024
    assert select.visible_item_count == 0
    assert select.cursor_key is None


def test_empty_projection_and_empty_model_are_distinct_accessible_states() -> None:
    model = keyed_model("empty-filter", [item("one", "One")])
    select = Select(WidgetConfig("empty-select"), model)
    select.set_filter("missing")
    assert select.presentation_state is PresentationState.NORMAL
    assert select.inspect()["accessibility"]["set_size"] == 0
    assert select.inspect()["choice"]["visible_items"] == 0

    model.clear()
    assert select.presentation_state.value == PresentationState.EMPTY.value


def test_staged_factories_schemas_conflicts_and_baseline_are_independent() -> None:
    assert CHOICE_SURFACE_WIDGET_NAMES == ("command-palette", "menu", "select")
    registrations = choice_surface_widget_registrations()
    assert tuple(item.name for item in registrations) == CHOICE_SURFACE_WIDGET_NAMES
    assert all(
        item.focusable
        and not item.child_container
        and item.origin == "core"
        and item.state_version == 1
        and item.config_schema_document is not None
        and "items" in item.config_schema_document["properties"]
        for item in registrations
    )

    registry = WidgetRegistry()
    assert register_choice_surface_widgets(registry).ok
    assert isinstance(
        registry.create("command-palette", WidgetConfig("created-palette")),
        CommandPalette,
    )
    assert isinstance(registry.create("menu", WidgetConfig("created-menu")), Menu)
    created = registry.create("select", WidgetConfig("created-select"))
    assert isinstance(created, Select) and created.owns_model
    refused = register_choice_surface_widgets(registry)
    assert not refused.ok and registry.names == CHOICE_SURFACE_WIDGET_NAMES

    baseline = WidgetRegistry()
    assert register_baseline_widgets(baseline).ok
    assert baseline.names == BASELINE_WIDGET_NAMES
    assert not set(CHOICE_SURFACE_WIDGET_NAMES).intersection(baseline.names)


@pytest.mark.parametrize(
    ("surface", "property_name", "assigned"),
    [
        (Select(WidgetConfig("bound-select")), "filter", "query"),
        (Menu(WidgetConfig("bound-menu")), "placeholder", "Actions"),
        (
            CommandPalette(WidgetConfig("bound-palette")),
            "filter",
            "command",
        ),
    ],
)
def test_choice_properties_use_live_widget_binding_adapters(
    surface: Select | Menu | CommandPalette,
    property_name: str,
    assigned: str,
) -> None:
    property = surface.properties.find(property_name)
    assert property is not None and property.config_eligible
    adapter = make_property_adapter(property)
    widgets = WidgetBindingRegistry()
    widgets.register_widget(surface.identifier, surface)
    widgets.expose(surface.identifier, property_name, adapter)
    resolved = widgets.property(surface.identifier, property_name)
    assert resolved is not None and resolved.type == "string"
    assert resolved.assign(assigned) is PropertyAssignStatus.CHANGED
    assert resolved.current() == assigned


def test_choice_factory_opens_real_overlay_in_headless_pipeline() -> None:
    registry = WidgetRegistry()
    assert register_choice_surface_widgets(registry).ok
    created = registry.create("select", WidgetConfig("pipeline-select"))
    assert isinstance(created, Select)
    created.model.replace_all([item("alpha", "Alpha"), item("beta", "Beta")])
    created.set_placeholder("Pick")

    size = Size(20, 6)
    backend = HeadlessBackend(HeadlessConfig(size))
    backend.initialize()
    clock = VirtualClock()
    pipeline = FramePipeline(backend, clock)
    queue = RuntimeQueue()
    scheduler = Scheduler(clock, queue)
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    emitter = EventEmitter(next_sequence, clock, "choice-pipeline")
    commands = CommandRegistry(emitter)
    focus = FocusManager(emitter)
    router = EventRouter(emitter, commands)
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            pipeline=pipeline,
            layout_engine=LayoutEngine(LayoutEngineConfig(min_size=None)),
            scheduler=scheduler,
            command_registry=commands,
            focus_manager=focus,
            router=router,
        )
    )
    tree.mount_root(created)
    queue.drain()
    first = pipeline.render_frame()
    assert first is not None and first.commit_succeeded
    focus.push_scope(ScopeConfig("main", created))
    assert focus.request_focus(created, "test") or focus.focused is created

    assert created.open_popup()
    queue.drain()
    clock.advance(50)
    composed = pipeline.render_frame()
    assert composed is not None and composed.commit_succeeded
    rows = tuple(
        "".join(
            backend.committed_canvas.cell(Point(x, y)).grapheme
            for x in range(size.width)
        )
        for y in range(size.height)
    )
    assert rows == (
        "/ Pick              ",
        "> Alpha             ",
        "  Beta              ",
        "                    ",
        "                    ",
        "                    ",
    )
    assert pipeline.overlay_count == 1
    assert created.dismiss_popup()
    queue.drain()
    clock.advance(50)
    closed = pipeline.render_frame()
    assert closed is not None and closed.commit_succeeded
    assert pipeline.overlay_count == 0
    assert tree.unmount(created.identifier) is created
    assert tree.dispose(created)
