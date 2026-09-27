"""Admin console — B07-R2 reference application (Table 16.14 row 3).

Scenario families (Table 16.6, cited by Table 16.14): **AC-INPUT**
(focus scopes, keyboard activation, modal trapping, emergency bindings —
AC-05 fixtures) and **AC-CONFIG** (typed validation diagnostics with codes
and bounded context — AC-06 fixtures). The console is the specification's
forms/dialogs application: it composes TextInput fields, a Checkbox, a
RadioGroup, a Button, a modal Dialog confirmation, typed semantic commands,
a layered keymap, and explicit focus scopes — never a single backend command
feeding a Table.

States handled visibly: **empty** (no settings loaded), **loading**
(scheduled host probe under virtual time), **stale** (loaded settings past
their freshness deadline, non-color marker), **degraded** (probe command
fails with a bounded structured result), **error** (port outside its typed
domain), and **too-small** (viewport below the 20x5 minimum renders the
shared too-small message while quit stays routed, AVUI-LAY-007 posture at
application level).

Run (Python, from the repository root):

    PYTHONPATH=python python examples/reference/admin_console/admin_console.py

With an installed wheel the same script runs without ``PYTHONPATH``. The
run is fully deterministic: virtual clock, no wall time, no terminal
acquisition; it prints the painted rows of every phase followed by one
canonical JSON summary. Exit codes: 0 success, 1 scenario failure.

The C++ counterpart is ``admin_console.cpp`` in this directory.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from typing import Any

from avui.commands import (
    CommandContext,
    CommandRegistry,
    CommandResult,
    HandlerTier,
    KeyBinding,
    KeymapLayer,
)
from avui.core import Point, Rect, Size
from avui.errors import AvuiError
from avui.events import EventRouter
from avui.focus import FocusManager, ScopeConfig, TrapState
from avui.input import make_chord
from avui.layout import (
    Axis,
    DEFAULT_MIN_SIZE,
    Length,
    TOO_SMALL_MESSAGE,
)
from avui.render import Canvas, Painter
from avui.runtime import Application, Event, EventEmitter, VirtualClock
from avui.widget import WidgetConfig, WidgetTree, WidgetTreeConfig
from avui.widgets import (
    Button,
    Checkbox,
    Dialog,
    DialogConfirmationService,
    Label,
    RadioGroup,
    RadioOption,
    Stack,
    TextInput,
)

APP_ID = "admin-console"
ADDRESS_PREFIX = f"avui://app/{APP_ID}/view/main/widget/"
VIEWPORT = Size(80, 24)
STALENESS_MS = 30_000
JOURNAL_BOUND = 8

_SOURCE = "examples.reference.admin_console"


@dataclass(slots=True)
class Diagnostic:
    """One typed, bounded validation finding (AC-06 diagnostic shape)."""

    code: str
    field: str
    message: str

    def to_json(self) -> dict[str, str]:
        return {"code": self.code, "field": self.field, "message": self.message}


@dataclass(slots=True)
class ConsoleState:
    """Bounded console model: the single source the UI projects."""

    phase: str = "empty"
    loaded_at_ms: int | None = None
    diagnostics: tuple[Diagnostic, ...] = ()
    saved: bool = False
    probe: str = "not-run"
    journal: list[str] = field(default_factory=list)

    def note(self, entry: str) -> None:
        if len(self.journal) >= JOURNAL_BOUND:
            del self.journal[: len(self.journal) - JOURNAL_BOUND + 1]
        self.journal.append(entry)


def validate_form(host: str, port: str) -> tuple[Diagnostic, ...]:
    """Typed validation with stable codes and bounded messages."""

    findings: list[Diagnostic] = []
    if not host:
        findings.append(
            Diagnostic("admin.host_missing", "host", "host must not be empty")
        )
    elif len(host.encode("utf-8")) > 64:
        findings.append(
            Diagnostic("admin.host_too_long", "host", "host exceeds 64 bytes")
        )
    if not port:
        findings.append(
            Diagnostic("admin.port_missing", "port", "port must not be empty")
        )
    elif not port.isdigit() or not 1 <= int(port) <= 65535:
        findings.append(
            Diagnostic(
                "admin.port_range", "port", "port must be an integer in [1,65535]"
            )
        )
    return tuple(findings)


class Console:
    """Owns the widget tree, commands, keymap, and the scripted scenario."""

    def __init__(self) -> None:
        self.clock = VirtualClock()
        self.application = Application(APP_ID, self.clock)
        self.emitter = EventEmitter(
            self.application.next_sequence, self.clock, APP_ID
        )
        self.commands = CommandRegistry(self.emitter)
        self.focus = FocusManager(self.emitter)
        self.router = EventRouter(self.emitter, self.commands)
        self.router.set_focus_manager(self.focus)
        self.router.set_view_id_provider(lambda: "main")
        self.confirmations = DialogConfirmationService()
        self.state = ConsoleState()
        self.quit_invocations = 0

        self.title = Label("Operator admin console")
        self.host = TextInput(WidgetConfig("host", focusable=True))
        self.host.set_placeholder("db-primary.internal")
        self.port = TextInput(WidgetConfig("port", focusable=True))
        self.port.set_placeholder("8443")
        self.verbosity = RadioGroup(WidgetConfig("verbosity", focusable=True))
        self.verbosity.set_label("Verbosity")
        self.verbosity.set_options(
            [
                RadioOption("quiet", "Quiet"),
                RadioOption("normal", "Normal"),
                RadioOption("verbose", "Verbose"),
            ]
        )
        self.autorefresh = Checkbox(WidgetConfig("autorefresh", focusable=True))
        self.autorefresh.set_label("Auto-refresh settings")
        self.save = Button(WidgetConfig("save", focusable=True))
        self.save.set_text("Save [Ctrl+S]")
        self.save.set_command("admin.save")
        self.status = Label("no settings loaded")
        self.findings = Label("-")
        self.dialog = Dialog(WidgetConfig("confirm"))
        self.dialog.set_title("Apply settings")
        self.dialog.set_body("Apply the validated settings to production?")
        self.dialog.set_actions(
            [
                {"label": "Cancel", "role": "cancel"},
                {"label": "Apply", "role": "default"},
            ]
        )
        self.dialog.set_close_callback(self._dialog_closed)

        self.root = Stack(
            self.title,
            self._field_row("Host ", self.host),
            self._field_row("Port ", self.port),
            self.verbosity,
            self.autorefresh,
            self.save,
            Label("Status"),
            self.status,
            Label("Validation"),
            self.findings,
            self.dialog,
        )
        # Deterministic rows: fixed track heights so the projection is stable
        # at the 80x24 viewport (the Dialog measures 0x0 and mounts its own
        # overlay root when opened).
        self.root.set_tracks(
            [
                Length.cells(1),  # title
                Length.cells(1),  # host row
                Length.cells(1),  # port row
                Length.cells(4),  # verbosity group (label + three options)
                Length.cells(1),  # auto-refresh checkbox
                Length.cells(1),  # save button
                Length.cells(1),  # status heading
                Length.cells(1),  # status line
                Length.cells(1),  # validation heading
                Length.cells(2),  # findings (diagnostics can wrap)
                Length.auto(),  # closed dialog overlay owner
            ]
        )
        self.tree = WidgetTree(
            WidgetTreeConfig(
                self.application.queue,
                scheduler=self.application.scheduler,
                command_registry=self.commands,
                focus_manager=self.focus,
                router=self.router,
                confirmation_service=self.confirmations,
                address_prefix=ADDRESS_PREFIX,
            )
        )
        self.confirmations.attach(self.tree)
        self._register_commands()
        self._bind_keys()
        self.tree.mount_root(self.root)
        self.application.drain(4096)
        self.focus.push_scope(
            ScopeConfig("form", self.root, self.host), "startup-view"
        )
        self.focus.request_focus(self.host, "startup")
        self.application.drain(4096)
        self._refresh()

    @staticmethod
    def _field_row(caption: str, field: TextInput) -> Stack:
        row = Stack(Label(caption), field, axis=Axis.HORIZONTAL)
        row.set_tracks([Length.cells(len(caption)), Length.fill()])
        return row

    # --- commands and keymap ---------------------------------------------

    def _register_commands(self) -> None:
        self.commands.register_command("admin.save", "Validate and apply the form")
        self.commands.add_handler(
            "admin.save", HandlerTier.APPLICATION, "", None, self._save
        )
        self.commands.register_command("admin.reset", "Reset every field")
        self.commands.add_handler(
            "admin.reset", HandlerTier.APPLICATION, "", None, self._reset
        )
        self.commands.register_command("admin.probe", "Probe the settings source")
        self.commands.add_handler(
            "admin.probe", HandlerTier.APPLICATION, "", None, self._probe
        )
        # The framework emergency binding routes F10 here (AVUI-CMD layer 0);
        # registering an observable handler proves the routing end to end.
        self.commands.register_command("app.quit", "Quit the console")
        self.commands.add_handler(
            "app.quit", HandlerTier.APPLICATION, "", None, self._quit
        )

    def _bind_keys(self) -> None:
        for base, modifiers, command in (
            ("s", ("ctrl",), "admin.save"),
            ("r", ("ctrl",), "admin.reset"),
            ("F3", (), "admin.probe"),
        ):
            self.router.keymap.add_binding(
                KeyBinding(
                    KeymapLayer.APPLICATION,
                    make_chord(base, modifiers),
                    command=command,
                    provenance=f"{_SOURCE}:{command}",
                )
            )

    # --- command handlers --------------------------------------------------

    def _save(self, _context: CommandContext) -> CommandResult:
        diagnostics = validate_form(self.host.value, self.port.value)
        self.state.diagnostics = diagnostics
        if diagnostics:
            self.state.note("admin.save rejected (validation)")
            self._refresh()
            return CommandResult.failed("validation failed")
        if not self.dialog.open("admin-save"):
            return CommandResult.failed("dialog unavailable")
        self.state.note("admin.save confirmation opened")
        self._refresh()
        return CommandResult.completed({"dialog": "open"})

    def _reset(self, _context: CommandContext) -> CommandResult:
        self.host.set_value("")
        self.port.set_value("")
        self.autorefresh.set_checked(False)
        self.state.phase = "empty"
        self.state.saved = False
        self.state.diagnostics = ()
        self.state.note("admin.reset")
        self._refresh()
        return CommandResult.completed()

    def _probe(self, _context: CommandContext) -> CommandResult:
        self.state.probe = "degraded"
        self.state.note("admin.probe failed")
        self._refresh()
        return CommandResult.failed("settings source unreachable")

    def _quit(self, _context: CommandContext) -> CommandResult:
        self.quit_invocations += 1
        self.state.note("app.quit via emergency binding")
        return CommandResult.completed()

    def _dialog_closed(self, result: Any) -> None:
        role = getattr(result, "role", "")
        if role == "default":
            self.state.saved = True
            self.state.phase = "saved"
            self.state.note("dialog apply")
        else:
            self.state.note(f"dialog {role or 'closed'}")
        self._refresh()

    # --- projection ---------------------------------------------------------

    def _status_text(self) -> str:
        state = self.state
        if state.phase == "empty":
            return "no settings loaded"
        if state.probe == "degraded":
            return "! degraded: settings source unreachable"
        if state.loaded_at_ms is None:
            return "loading..."
        age = self.clock.now_ms - state.loaded_at_ms
        if age > STALENESS_MS:
            return f"\u2205 stale: settings loaded {age // 1000}s ago"
        if state.saved:
            return f"saved (loaded {age // 1000}s ago)"
        return "loaded" if age >= 100 else f"loading... {age}ms elapsed"

    def _refresh(self) -> None:
        self.status.set_text(self._status_text())
        if self.state.diagnostics:
            self.findings.set_text(
                "; ".join(
                    f"{item.code}: {item.message}" for item in self.state.diagnostics
                )
            )
        else:
            self.findings.set_text("-")

    # --- rendering ------------------------------------------------------------

    def arrange(self, viewport: Size) -> None:
        for root in self.tree.roots:
            root.measure(viewport)
            root.arrange(Rect(Point(), viewport))

    def painted_rows(self, viewport: Size) -> list[str]:
        canvas = Canvas(viewport)
        painter = Painter(canvas, canvas.bounds)
        # Paint every mounted root: the form plus any open dialog overlay.
        for root in self.tree.roots:
            root.paint(painter)
        rows = [
            "".join(
                canvas.cell(Point(column, row)).grapheme
                for column in range(viewport.width)
            ).rstrip()
            for row in range(viewport.height)
        ]
        return [row for row in rows if row]

    def render(self, viewport: Size) -> list[str]:
        """Arrange, paint, and return the too-small-gated projection."""

        if (
            viewport.width < DEFAULT_MIN_SIZE.width
            or viewport.height < DEFAULT_MIN_SIZE.height
        ):
            # Too-small posture (AVUI-LAY-007): one centered message; the
            # emergency quit binding (F10) stays routed because keymap and
            # command dispatch are independent of layout.
            return [TOO_SMALL_MESSAGE.center(viewport.width).rstrip()]
        self.arrange(viewport)
        return self.painted_rows(viewport)

    # --- scenario ----------------------------------------------------------

    def key(self, chord: str) -> None:
        self.router.dispatch_input(
            self.emitter.emit("input.key.pressed", {"key": chord})
        )

    def type_text(self, value: str) -> None:
        self.router.dispatch_input(self.emitter.emit("input.text", {"text": value}))

    def run_scenario(self) -> dict[str, Any]:
        frames: dict[str, list[str]] = {}
        frames["empty"] = self.render(VIEWPORT)

        # Loading: the host probe is scheduled on the virtual clock; the
        # frame is captured before it completes.
        self.application.scheduler.call_later(
            100,
            self._settings_loaded,
        )
        self.state.phase = "loading"
        self._refresh()
        frames["loading"] = self.render(VIEWPORT)
        self.clock.advance(100)
        self.application.drain(4096)
        self._refresh()

        # Focus the host field and type into it (AC-05 focus + input).
        self.focus.request_focus(self.host, "scenario")
        self.type_text("db-primary.internal")
        self.application.drain(4096)

        # Error state: port outside its typed domain.
        self.focus.request_focus(self.port, "scenario")
        self.type_text("70000")
        self.application.drain(4096)
        self.state.diagnostics = validate_form(self.host.value, self.port.value)
        self._refresh()
        frames["error"] = self.render(VIEWPORT)

        # Correct the port; select verbosity and toggle the checkbox through
        # keyboard activation (AC-05).
        for _ in range(5):
            self.key("Backspace")
        self.type_text("8443")
        self.application.drain(4096)
        self.focus.request_focus(self.verbosity, "scenario")
        self.key("Down")
        self.key("Space")
        self.application.drain(4096)
        self.focus.request_focus(self.autorefresh, "scenario")
        self.key("Space")
        self.application.drain(4096)
        self.state.diagnostics = validate_form(self.host.value, self.port.value)
        self._refresh()
        frames["valid"] = self.render(VIEWPORT)

        # Degraded probe (bounded failure) and then stale presentation.
        self.commands.invoke("admin.probe", None, CommandContext())
        self.clock.advance(STALENESS_MS + 1)
        self._refresh()
        frames["degraded-stale"] = self.render(VIEWPORT)

        # Modal confirmation through the keymap (Ctrl+S), trapped focus,
        # then the default action applies the form.
        self.key("ctrl+s")
        self.application.drain(4096)
        modal_target = self.focus.focused
        dialog_trap = self.focus.trap_state
        frames["dialog"] = self.render(VIEWPORT)
        self.key("Tab")
        self.application.drain(4096)
        trapped = self.focus.focused
        still_trapped = self.focus.trap_state
        trapped_inside = self._within_dialog(trapped)
        self.key("Shift+Tab")
        self.application.drain(4096)
        self.key("Enter")
        self.application.drain(4096)
        frames["saved"] = self.render(VIEWPORT)

        # Too-small viewport below the 20x5 minimum.
        frames["too-small"] = self.render(Size(12, 4))

        # Emergency binding: F10 reaches app.quit through the framework
        # keymap while a field still holds focus, and again with no focus.
        self.key("F10")
        self.application.drain(4096)
        focused_quits = self.quit_invocations
        while self.focus.scope_depth:
            self.focus.pop_scope("scenario complete")
        quit_events: list[Event] = []
        self.router.set_journal(quit_events.append)
        self.key("F10")
        self.application.drain(4096)

        for name, rows in frames.items():
            print(f"--- {name} ---")
            for row in rows:
                print(row)

        return {
            "application": APP_ID,
            "command_journal": list(self.state.journal),
            "dialog_applied": self.state.saved,
            "dialog_painted": any(
                "Apply settings" in row for row in frames["dialog"]
            ),
            "dialog_was_modal": (
                dialog_trap is TrapState.TRAPPED
                and still_trapped is TrapState.TRAPPED
                and modal_target is not None
                and trapped is not None
                and trapped_inside
            ),
            "diagnostics": [item.to_json() for item in self.state.diagnostics],
            "emergency_focused": focused_quits == 1,
            "emergency_unfocused": any(
                event.payload.get("key") == "F10" and event.handled
                for event in quit_events
            ),
            "frames": frames,
            "host_value": self.host.value,
            "port_value": self.port.value,
            "probe": self.state.probe,
            "verbosity": self.verbosity.selection_model.value,
        }

    def _settings_loaded(self) -> None:
        self.state.phase = "loaded"
        self.state.loaded_at_ms = self.clock.now_ms
        self.state.probe = "ok"
        self._refresh()

    def _within_dialog(self, widget: Any) -> bool:
        # The open dialog mounts its own overlay root; modal containment is
        # ancestry within that overlay, addressed by its stable id.
        overlay = self.tree.find(self.dialog.overlay_root_id)
        current = widget
        while current is not None:
            if current is overlay:
                return True
            current = current.parent
        return False

    def close(self) -> None:
        if self.dialog.is_open:
            self.commands.invoke(
                "dialog.cancel", None, CommandContext(target=self.dialog)
            )
            self.application.drain(4096)
        while self.focus.scope_depth:
            self.focus.pop_scope("console close")
        self.tree.shutdown_unmount_all()
        self.tree.close()
        self.confirmations.detach()
        self.application.run_shutdown("example complete")


def main() -> int:
    console = Console()
    try:
        summary = console.run_scenario()
    except AvuiError as error:
        print(f"admin console scenario failed: {error.code}", file=sys.stderr)
        return 1
    finally:
        console.close()
    print("--- summary ---")
    print(json.dumps(summary, sort_keys=True, ensure_ascii=False, indent=2))
    if not (
        summary["dialog_applied"]
        and summary["dialog_painted"]
        and summary["dialog_was_modal"]
        and summary["emergency_focused"]
        and summary["emergency_unfocused"]
        and summary["host_value"] == "db-primary.internal"
        and summary["port_value"] == "8443"
    ):
        print("admin console scenario outcomes incomplete", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
