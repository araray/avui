"""Bounded agent participant directory and roster pane (AVUI-AGT-028)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, cast
import weakref

from avui.commands import (
    ArgField,
    ArgKind,
    CommandContext,
    CommandRegistry,
    CommandResult,
    HandlerTier,
)
from avui.core import Point, Rect, Size
from avui.data import KeyedListModel
from avui.errors import ArgumentError, LifecycleError, ValidationError
from avui.events import EventContext, EventRouter
from avui.focus import FocusManager
from avui.layout import LayoutContext
from avui.render import Painter
from avui.text import sanitize
from avui.widget import (
    DataWidget,
    InvalidationClass,
    PresentationState,
    UNAVAILABLE_MARKER,
    WidgetConfig,
)

from .agent_graph import AgentTaskState, agent_task_state_marker
from .agent_transcript import SpeakerKind, speaker_kind_marker
from .list_view import ListView
from .text_buffer import TextBuffer, TextBufferConfig
from .text_view import TextView


DEFAULT_PARTICIPANT_CAPACITY = 256
MAX_PARTICIPANT_CAPACITY = 1024
_MAX_DIRECTORY_OBSERVERS = 4096
_MAX_UINT64 = 2**64 - 1
_MAX_SPEAKER_ID_BYTES = 256
_MAX_LABEL_BYTES = 128
_MAX_FIELD_BYTES = 64
_MAX_CONTEXT_NOTE_BYTES = 256
_DETAIL_BUFFER_MAX_LINES = 10_000
_DETAIL_BUFFER_MIN_LINE_BYTES = 64


def _participants_argument(
    message: str,
    parameter: str,
    source: str,
    *,
    context: dict[str, object] | None = None,
    address: str | None = None,
) -> ArgumentError:
    return ArgumentError(
        message,
        parameter=parameter,
        source=source,
        context=context,
        address=address,
    )


def _participant_field_error(
    message: str, field: str, source: str
) -> ValidationError:
    return ValidationError(
        message,
        code="validation.participant_field",
        context={"field": field},
        source=source,
    )


def _participant_text(
    value: str,
    maximum: int,
    name: str,
    source: str,
    *,
    allow_empty: bool,
) -> str:
    if not isinstance(value, str):
        raise _participant_field_error(f"{name} must be a string", name, source)
    safe = sanitize(value).replace("\n", " ")
    size = len(safe.encode())
    if (not allow_empty and not safe) or size > maximum:
        span = "0.." if allow_empty else "1.."
        raise _participant_field_error(
            f"{name} must be {span}{maximum} bytes", name, source
        )
    return safe


def _next_counter(value: int, resource: str, source: str) -> int:
    if value >= _MAX_UINT64:
        raise LifecycleError(
            f"{resource} exhausted its unsigned 64-bit domain",
            code="runtime.agent_participants_counter_exhausted",
            source=source,
            context={"resource": resource, "maximum": _MAX_UINT64},
            remediation="Create a fresh participant directory or pane.",
        )
    return value + 1


def _saturating_counter(value: int) -> int:
    return min(_MAX_UINT64, value + 1)


def _state_display(state: str) -> str:
    try:
        marker_state = AgentTaskState(state)
    except ValueError:
        return state
    return f"{agent_task_state_marker(marker_state)} {state}"


@dataclass(frozen=True, slots=True)
class ParticipantEntry:
    """Frozen, sanitized, display-only participant record (AVUI-AGT-028)."""

    speaker_id: str
    label: str
    kind: SpeakerKind
    generation: int
    state: str
    speech_mode: str
    authority_label: str
    memory_scope_label: str
    engine: str = ""
    model_route: str = ""
    budget_note: str = ""
    context_note: str = ""

    def __post_init__(self) -> None:
        source = "avui.widgets.ParticipantEntry"
        if not isinstance(self.kind, SpeakerKind):
            raise _participant_field_error(
                "participant kind must be SpeakerKind", "kind", source
            )
        if (
            type(self.generation) is not int
            or not 0 <= self.generation <= _MAX_UINT64
        ):
            raise _participant_field_error(
                "participant generation must be an unsigned 64-bit integer",
                "generation",
                source,
            )
        speaker_id = _participant_text(
            self.speaker_id, _MAX_SPEAKER_ID_BYTES, "speaker_id", source,
            allow_empty=False,
        )
        label = _participant_text(
            self.label, _MAX_LABEL_BYTES, "label", source, allow_empty=False,
        )
        state = _participant_text(
            self.state, _MAX_FIELD_BYTES, "state", source, allow_empty=False,
        )
        speech_mode = _participant_text(
            self.speech_mode,
            _MAX_FIELD_BYTES,
            "speech_mode",
            source,
            allow_empty=False,
        )
        authority_label = _participant_text(
            self.authority_label,
            _MAX_FIELD_BYTES,
            "authority_label",
            source,
            allow_empty=False,
        )
        memory_scope_label = _participant_text(
            self.memory_scope_label,
            _MAX_FIELD_BYTES,
            "memory_scope_label",
            source,
            allow_empty=False,
        )
        engine = _participant_text(
            self.engine, _MAX_FIELD_BYTES, "engine", source, allow_empty=True,
        )
        model_route = _participant_text(
            self.model_route,
            _MAX_FIELD_BYTES,
            "model_route",
            source,
            allow_empty=True,
        )
        budget_note = _participant_text(
            self.budget_note,
            _MAX_FIELD_BYTES,
            "budget_note",
            source,
            allow_empty=True,
        )
        context_note = _participant_text(
            self.context_note,
            _MAX_CONTEXT_NOTE_BYTES,
            "context_note",
            source,
            allow_empty=True,
        )
        object.__setattr__(self, "speaker_id", speaker_id)
        object.__setattr__(self, "label", label)
        object.__setattr__(self, "state", state)
        object.__setattr__(self, "speech_mode", speech_mode)
        object.__setattr__(self, "authority_label", authority_label)
        object.__setattr__(self, "memory_scope_label", memory_scope_label)
        object.__setattr__(self, "engine", engine)
        object.__setattr__(self, "model_route", model_route)
        object.__setattr__(self, "budget_note", budget_note)
        object.__setattr__(self, "context_note", context_note)


class ParticipantDirectory:
    """Insertion-ordered, capacity-bounded participant roster (AVUI-AGT-028)."""

    def __init__(self, capacity: int = DEFAULT_PARTICIPANT_CAPACITY) -> None:
        source = "avui.widgets.ParticipantDirectory"
        if (
            type(capacity) is not int
            or not 1 <= capacity <= MAX_PARTICIPANT_CAPACITY
        ):
            raise _participants_argument(
                "participant directory capacity must be in "
                f"[1, {MAX_PARTICIPANT_CAPACITY}]",
                "capacity",
                source,
                context={"minimum": 1, "maximum": MAX_PARTICIPANT_CAPACITY},
            )
        self._capacity = capacity
        self._entries: list[ParticipantEntry] = []
        self._index: dict[str, int] = {}
        self._cursor: str | None = None
        self._dropped_entries = 0
        self._revision = 0
        self._observers: dict[int, Callable[[], None]] = {}
        self._next_observer = 1

    @property
    def capacity(self) -> int:
        return self._capacity

    @property
    def entries(self) -> tuple[ParticipantEntry, ...]:
        return tuple(self._entries)

    @property
    def size(self) -> int:
        return len(self._entries)

    @property
    def cursor(self) -> str | None:
        return self._cursor

    @property
    def dropped_entries(self) -> int:
        return self._dropped_entries

    @property
    def revision(self) -> int:
        return self._revision

    def __len__(self) -> int:
        return len(self._entries)

    def entry(self, speaker_id: str) -> ParticipantEntry | None:
        source = "avui.widgets.ParticipantDirectory.entry"
        if not isinstance(speaker_id, str):
            raise _participants_argument(
                "participant speaker ID must be a string",
                "speaker_id",
                source,
            )
        offset = self._index.get(speaker_id)
        return None if offset is None else self._entries[offset]

    def generation_of(self, speaker_id: str) -> int | None:
        selected = self.entry(speaker_id)
        return None if selected is None else selected.generation

    def _ensure_change_capacity(self, operation: str) -> None:
        _next_counter(
            self._revision,
            "participant directory revision",
            f"avui.widgets.ParticipantDirectory.{operation}",
        )

    def _changed(self) -> None:
        self._revision += 1
        for observer in tuple(self._observers.values()):
            observer()

    def apply_snapshot(
        self, entries: Sequence[ParticipantEntry], cursor: str | None
    ) -> bool:
        source = "avui.widgets.ParticipantDirectory.apply_snapshot"
        if isinstance(entries, (str, bytes)) or not isinstance(
            entries, Sequence
        ):
            raise _participants_argument(
                "participant snapshot must be a sequence of ParticipantEntry",
                "entries",
                source,
            )
        owned: list[ParticipantEntry] = []
        for item in entries:
            if not isinstance(item, ParticipantEntry):
                raise _participants_argument(
                    "participant snapshot requires ParticipantEntry values",
                    "entries",
                    source,
                )
            owned.append(item)
        if cursor is not None and not isinstance(cursor, str):
            raise _participants_argument(
                "participant snapshot cursor must be a string or None",
                "cursor",
                source,
            )

        staged: list[ParticipantEntry] = list(self._entries)
        staged_index: dict[str, int] = dict(self._index)
        changed = False
        for entry in owned:
            offset = staged_index.get(entry.speaker_id)
            if offset is None:
                staged_index[entry.speaker_id] = len(staged)
                staged.append(entry)
                changed = True
            elif staged[offset] != entry:
                staged[offset] = entry
                changed = True
        present = {entry.speaker_id for entry in owned}
        retained = [
            item for item in staged if item.speaker_id in present
        ]
        if len(retained) != len(staged):
            staged = retained
            staged_index = {
                item.speaker_id: offset
                for offset, item in enumerate(staged)
            }
            changed = True
        dropped = 0
        while len(staged) > self._capacity:
            staged.pop(0)
            dropped += 1
        if dropped:
            staged_index = {
                item.speaker_id: offset
                for offset, item in enumerate(staged)
            }
            changed = True
        clamped = None if cursor is not None and cursor not in staged_index \
            else cursor
        if clamped != self._cursor:
            changed = True
        if not changed:
            return False
        self._ensure_change_capacity("apply_snapshot")
        self._entries = staged
        self._index = staged_index
        if dropped:
            self._dropped_entries = min(
                _MAX_UINT64, self._dropped_entries + dropped
            )
        self._cursor = clamped
        self._changed()
        return True

    def add_observer(self, observer: Callable[[], None]) -> int:
        source = "avui.widgets.ParticipantDirectory.add_observer"
        if not callable(observer):
            raise _participants_argument(
                "participant directory observer must be callable",
                "observer",
                source,
            )
        if len(self._observers) >= _MAX_DIRECTORY_OBSERVERS:
            raise LifecycleError(
                "participant directory observer capacity is exhausted",
                code="runtime.agent_participants_observer_capacity",
                source=source,
                context={"maximum": _MAX_DIRECTORY_OBSERVERS},
                remediation="Remove an existing observer before adding another.",
            )
        identifier = self._next_observer
        self._next_observer = _next_counter(
            self._next_observer,
            "participant directory observer ID",
            source,
        )
        self._observers[identifier] = observer
        return identifier

    def remove_observer(self, identifier: int) -> bool:
        source = "avui.widgets.ParticipantDirectory.remove_observer"
        if type(identifier) is not int or not 0 <= identifier <= _MAX_UINT64:
            raise _participants_argument(
                "participant directory observer ID must be an "
                "unsigned 64-bit integer",
                "identifier",
                source,
                context={"minimum": 0, "maximum": _MAX_UINT64},
            )
        return self._observers.pop(identifier, None) is not None

    def inspect(self) -> dict[str, object]:
        participants: list[dict[str, object]] = []
        for entry in self._entries:
            participants.append(
                {
                    "speaker_id": entry.speaker_id,
                    "label": entry.label,
                    "kind": entry.kind.value,
                    "generation": entry.generation,
                    "state": entry.state,
                    "speech_mode": entry.speech_mode,
                    "authority_label": entry.authority_label,
                    "memory_scope_label": entry.memory_scope_label,
                    "engine": entry.engine,
                    "model_route": entry.model_route,
                    "budget_note": entry.budget_note,
                    "context_note": entry.context_note,
                }
            )
        return {
            "participant_count": len(self._entries),
            "capacity": self._capacity,
            "cursor": self._cursor,
            "dropped_entries": self._dropped_entries,
            "revision": self._revision,
            "observer_count": len(self._observers),
            "participants": participants,
            "bounds": {
                "max_capacity": MAX_PARTICIPANT_CAPACITY,
                "max_speaker_id_bytes": _MAX_SPEAKER_ID_BYTES,
                "max_label_bytes": _MAX_LABEL_BYTES,
                "max_field_bytes": _MAX_FIELD_BYTES,
                "max_context_note_bytes": _MAX_CONTEXT_NOTE_BYTES,
                "max_observers": _MAX_DIRECTORY_OBSERVERS,
            },
        }


class _RosterListPane(ListView):
    def on_mount(self) -> None:
        return None

    def on_unmount(self) -> None:
        return None


def _participants_config(config: WidgetConfig) -> WidgetConfig:
    if not isinstance(config, WidgetConfig):
        raise _participants_argument(
            "ParticipantPane requires a WidgetConfig",
            "config",
            "avui.widgets.ParticipantPane",
        )
    return replace(
        config,
        type_name="ParticipantPane"
        if config.type_name == "Widget"
        else config.type_name,
        style_role=config.style_role or "agent-participants",
        focusable=True,
    )


class ParticipantPane(DataWidget):
    """Read-only roster plus detail pane over a participant directory."""

    def __init__(
        self, config: WidgetConfig, directory: ParticipantDirectory | None = None
    ) -> None:
        if directory is not None and not isinstance(
            directory, ParticipantDirectory
        ):
            raise _participants_argument(
                "participant pane directory must be ParticipantDirectory",
                "directory",
                "avui.widgets.ParticipantPane",
            )
        super().__init__(_participants_config(config))
        self._owned_directory = directory is None
        self.directory = (
            directory if directory is not None else ParticipantDirectory()
        )
        self.roster_model = KeyedListModel(f"{self.identifier}.roster", "id")
        self.detail_buffer = TextBuffer(
            TextBufferConfig(
                max_lines=_DETAIL_BUFFER_MAX_LINES,
                max_line_bytes=_DETAIL_BUFFER_MIN_LINE_BYTES,
            )
        )
        self.roster_view = cast(
            _RosterListPane,
            self.add_child(
                _RosterListPane(
                    WidgetConfig(
                        id=f"{self.identifier}.roster",
                        type_name="ListView",
                        style_role="agent-participants-roster",
                        focusable=False,
                    ),
                    self.roster_model,
                )
            ),
        )
        self.detail_view = cast(
            TextView,
            self.add_child(
                TextView(
                    WidgetConfig(
                        id=f"{self.identifier}.detail",
                        type_name="TextView",
                        style_role="agent-participants-detail",
                        focusable=False,
                    ),
                    self.detail_buffer,
                )
            ),
        )
        self.declare_interaction_dimension(
            "detail", ("inactive", "focused"), "inactive"
        )
        self._detail_focused = False
        self._commands: CommandRegistry | None = None
        self._router: EventRouter | None = None
        self._focus: FocusManager | None = None
        self._command_handlers: list[int] = []
        self._router_handlers: list[int] = []
        owner = weakref.ref(self)

        def changed() -> None:
            selected = owner()
            if selected is not None:
                selected._model_changed()

        self._directory_observer = self.directory.add_observer(changed)
        self._directory_finalizer = weakref.finalize(
            self, self.directory.remove_observer, self._directory_observer
        )
        self._model_changed()

    @property
    def owns_directory(self) -> bool:
        return self._owned_directory

    @property
    def detail_focused(self) -> bool:
        return self._detail_focused

    @property
    def selected_entry(self) -> ParticipantEntry | None:
        key = self.roster_view.cursor_key
        if isinstance(key, str):
            selected = self.directory.entry(key)
            if selected is not None:
                return selected
        cursor = self.directory.cursor
        if cursor is not None:
            return self.directory.entry(cursor)
        return None

    @property
    def selected_speaker_ids(self) -> tuple[str, ...]:
        return tuple(
            key
            for key in self.roster_view.selection.keys
            if isinstance(key, str) and self.directory.entry(key) is not None
        )

    def _label_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for item in self.directory.entries:
            counts[item.label] = counts.get(item.label, 0) + 1
        return counts

    def _display_label(
        self, entry: ParticipantEntry, counts: Mapping[str, int]
    ) -> str:
        if counts.get(entry.label, 0) >= 2:
            return f"{entry.label}#{entry.speaker_id[-4:]}"
        return entry.label

    def _reconcile_roster(self) -> None:
        counts = self._label_counts()
        for item in self.directory.entries:
            display = self._display_label(item, counts)
            self.roster_model.upsert(
                {
                    "id": item.speaker_id,
                    "label": (
                        f"{speaker_kind_marker(item.kind)} {display} · "
                        f"{_state_display(item.state)}"
                    ),
                }
            )
        retained = {item.speaker_id for item in self.directory.entries}
        for record in self.roster_model.records:
            key = record.get("id")
            if isinstance(key, str) and key not in retained:
                self.roster_model.remove(key)

    def _model_changed(self) -> None:
        self._reconcile_roster()
        if self.directory.size == 0:
            self.set_presentation_state(
                PresentationState.EMPTY, "No participants"
            )
        elif self.presentation_state is PresentationState.EMPTY:
            self.set_presentation_state(PresentationState.NORMAL)
        self._rebuild_detail()
        self.mark_invalidated(InvalidationClass.PAINT)

    def _rebuild_detail(self) -> None:
        entry = self.selected_entry
        if entry is None:
            self.detail_view.set_text("No participant selected")
            return
        counts = self._label_counts()
        display = self._display_label(entry, counts)
        text = "\n".join(
            (
                f"{speaker_kind_marker(entry.kind)} {display}",
                f"Kind: {entry.kind.value}",
                f"Generation: {entry.generation}",
                f"State: {_state_display(entry.state)}",
                f"Speech mode: {entry.speech_mode}",
                f"Authority: {entry.authority_label}",
                f"Memory scope: {entry.memory_scope_label}",
                f"Engine: {entry.engine or UNAVAILABLE_MARKER}",
                f"Model route: {entry.model_route or UNAVAILABLE_MARKER}",
                f"Budget: {entry.budget_note or UNAVAILABLE_MARKER}",
                f"Context: {entry.context_note or UNAVAILABLE_MARKER}",
            )
        )
        self.detail_view.set_text(text)

    def focus_detail(self) -> bool:
        self._rebuild_detail()
        self.detail_view.set_focusable(True)
        if self._focus is not None and not self._focus.request_focus(
            self.detail_view, "agent-participants-detail"
        ):
            self.detail_view.set_focusable(False)
            return False
        self._detail_focused = True
        self.set_interaction("detail", "focused")
        return True

    def focus_roster(self) -> bool:
        if self._focus is not None and not self._focus.request_focus(
            self, "agent-participants-return"
        ):
            return False
        self.detail_view.set_focusable(False)
        self._detail_focused = False
        self.set_interaction("detail", "inactive")
        return True

    @property
    def style_parts(self) -> Sequence[str]:
        return (
            "roster",
            "detail",
            "speaker-owner",
            "speaker-persona",
            "speaker-delegated",
            "speaker-tool",
            "pending",
            "running",
            "waiting-approval",
            "succeeded",
            "failed",
            "cancelled",
        )

    def on_measure(self, _context: LayoutContext, available: Size) -> Size:
        return available

    def on_arrange(self, _context: LayoutContext, content: Rect) -> None:
        if content.size.width >= 60:
            detail_width = max(20, content.size.width // 3)
            roster_width = content.size.width - detail_width
            self.roster_view.arrange(
                Rect(content.origin, Size(roster_width, content.size.height))
            )
            self.detail_view.arrange(
                Rect(
                    Point(content.origin.x + roster_width, content.origin.y),
                    Size(detail_width, content.size.height),
                )
            )
        else:
            detail_height = (
                max(1, content.size.height // 3) if content.size.height > 3
                else 0
            )
            roster_height = content.size.height - detail_height
            self.roster_view.arrange(
                Rect(content.origin, Size(content.size.width, roster_height))
            )
            self.detail_view.arrange(
                Rect(
                    Point(content.origin.x, content.origin.y + roster_height),
                    Size(content.size.width, detail_height),
                )
            )

    def paint_content(self, _painter: Painter) -> None:
        return None

    def paint_children(self, painter: Painter) -> None:
        if self.presentation_state is PresentationState.NORMAL:
            self.roster_view.paint(painter)
            self.detail_view.paint(painter)

    def _register_commands(self) -> None:
        commands = self._commands
        if commands is None:
            return
        definitions = (
            (
                "participant.cursor.move",
                "Move participant cursor",
                (ArgField("delta", ArgKind.INTEGER, required=True),),
            ),
            (
                "participant.cursor.page",
                "Move participant cursor by page",
                (ArgField("pages", ArgKind.INTEGER, required=True),),
            ),
            ("participant.selection.toggle", "Toggle participant selection", ()),
            ("participant.selection.clear", "Clear participant selection", ()),
            ("participant.detail.open", "Focus participant detail", ()),
            (
                "participant.detail.close",
                "Return focus to participant roster",
                (),
            ),
        )
        for command_id, title, schema in definitions:
            if not commands.is_registered(command_id):
                commands.register_command(command_id, title, schema)
        owner = weakref.ref(self)

        def owns(
            selected: ParticipantPane, context: CommandContext
        ) -> bool:
            return (
                context.target
                in {selected, selected.roster_view, selected.detail_view}
            )

        def add(
            command_id: str,
            handler: Callable[
                [ParticipantPane, CommandContext], CommandResult
            ],
        ) -> None:
            def can_run(context: CommandContext) -> bool:
                selected = owner()
                return selected is not None and owns(selected, context)

            def run(context: CommandContext) -> CommandResult:
                selected = owner()
                return (
                    CommandResult.failed("participant pane destroyed")
                    if selected is None
                    else handler(selected, context)
                )

            self._command_handlers.append(
                commands.add_handler(
                    command_id, HandlerTier.WIDGET_LOCAL, "", can_run, run
                )
            )

        add(
            "participant.cursor.move",
            lambda selected, context: selected._move_cursor(
                int(context.args.get("delta", 0))
            ),
        )
        add(
            "participant.cursor.page",
            lambda selected, context: selected._move_cursor_page(
                int(context.args.get("pages", 0))
            ),
        )
        add(
            "participant.selection.toggle",
            lambda selected, _ctx: selected._toggle_selection(),
        )
        add(
            "participant.selection.clear",
            lambda selected, _ctx: selected._clear_selection(),
        )
        add(
            "participant.detail.open",
            lambda selected, _ctx: CommandResult.completed()
            if selected.focus_detail()
            else CommandResult.failed(
                "agent-participants: detail focus rejected"
            ),
        )
        add(
            "participant.detail.close",
            lambda selected, _ctx: CommandResult.completed()
            if selected.focus_roster()
            else CommandResult.failed(
                "agent-participants: roster focus rejected"
            ),
        )

    def _move_cursor(self, delta: int) -> CommandResult:
        self.roster_view.move_cursor(delta)
        self._rebuild_detail()
        return CommandResult.completed()

    def _move_cursor_page(self, pages: int) -> CommandResult:
        self.roster_view.move_cursor_page(pages)
        self._rebuild_detail()
        return CommandResult.completed()

    def _toggle_selection(self) -> CommandResult:
        self.roster_view.toggle_selection()
        return CommandResult.completed(
            {"selected": list(self.selected_speaker_ids)}
        )

    def _clear_selection(self) -> CommandResult:
        self.roster_view.clear_selection()
        return CommandResult.completed()

    def _register_input_handlers(self) -> None:
        router = self._router
        if router is None:
            return
        owner = weakref.ref(self)

        def roster_key(context: EventContext) -> None:
            selected = owner()
            if selected is None or selected.detail_focused or context.handled:
                return
            event = context.event
            payload = event.payload
            if not isinstance(payload, dict):
                return
            if event.type == "input.text":
                # Terminals deliver printable shortcuts as individual graphemes.
                key = payload.get("text")
                if key == " ":
                    key = "Space"
                else:
                    return
            else:
                key = payload.get("key", "")
            command: tuple[str, dict[str, int] | None] | None = None
            if key == "Up":
                command = ("participant.cursor.move", {"delta": -1})
            elif key == "Down":
                command = ("participant.cursor.move", {"delta": 1})
            elif key == "PageUp":
                command = ("participant.cursor.page", {"pages": -1})
            elif key == "PageDown":
                command = ("participant.cursor.page", {"pages": 1})
            elif key == "Enter":
                command = ("participant.detail.open", None)
            elif key == "Space":
                command = ("participant.selection.toggle", None)
            if command is not None:
                context.dispatch_command(*command)
                context.mark_handled()

        def detail_key(context: EventContext) -> None:
            payload = context.event.payload
            if isinstance(payload, dict) and payload.get("key") == "Esc":
                context.dispatch_command("participant.detail.close")
                context.mark_handled()

        self._router_handlers.append(
            router.add_handler(self, "input.key.pressed", roster_key)
        )
        self._router_handlers.append(
            router.add_handler(self, "input.text", roster_key)
        )
        self._router_handlers.append(
            router.add_handler(self.detail_view, "input.key.pressed", detail_key)
        )

    def on_mount(self) -> None:
        if self.tree is None:
            return
        self._commands = self.tree.command_registry
        self._router = self.tree.router
        self._focus = self.tree.focus_manager
        self._register_commands()
        self._register_input_handlers()
        self._rebuild_detail()

    def _detach_runtime_services(self) -> None:
        commands, self._commands = self._commands, None
        router, self._router = self._router, None
        command_handlers = tuple(self._command_handlers)
        router_handlers = tuple(self._router_handlers)
        owned_runtime = (
            commands is not None
            or router is not None
            or self._focus is not None
            or bool(command_handlers)
            or bool(router_handlers)
            or self._detail_focused
            or self.detail_view.focusable
        )
        self._command_handlers.clear()
        self._router_handlers.clear()
        self._focus = None
        self._detail_focused = False
        errors: list[BaseException] = []
        if commands is not None:
            for handler in command_handlers:
                try:
                    commands.remove_handler(handler)
                except BaseException as error:
                    errors.append(error)
        if router is not None:
            for handler in router_handlers:
                try:
                    router.remove_handler(handler)
                except BaseException as error:
                    errors.append(error)
        if owned_runtime:
            try:
                self.detail_view.set_focusable(False)
            except BaseException as error:
                errors.append(error)
            try:
                self.set_interaction("detail", "inactive")
            except BaseException as error:
                errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup(
                "participant pane runtime detach failed", errors
            )

    def _detach_directory_observer(self) -> None:
        finalizer = self._directory_finalizer
        self._directory_observer = 0
        if finalizer.alive:
            finalizer()

    def on_unmount(self) -> None:
        errors: list[BaseException] = []
        try:
            self._detach_runtime_services()
        except BaseException as error:
            errors.append(error)
        try:
            self._detach_directory_observer()
        except BaseException as error:
            errors.append(error)
        try:
            super().on_unmount()
        except BaseException as error:
            errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("participant pane unmount failed", errors)

    def on_dispose(self) -> None:
        errors: list[BaseException] = []
        try:
            self._detach_runtime_services()
        except BaseException as error:
            errors.append(error)
        try:
            self._detach_directory_observer()
        except BaseException as error:
            errors.append(error)
        try:
            super().on_dispose()
        except BaseException as error:
            errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup(
                "participant pane disposal failed", errors
            )

    def inspect(self) -> dict[str, Any]:
        result = super().inspect()
        result.update(
            {
                "directory": self.directory.inspect(),
                "selected_participant": self.selected_entry.speaker_id
                if self.selected_entry is not None
                else None,
                "selected_participants": list(self.selected_speaker_ids),
                "detail_focused": self._detail_focused,
                "accessibility": {
                    "role": "list",
                    "label": "Agent participant roster",
                    "entry_count": self.directory.size,
                    "selected_count": self.roster_view.selection.size,
                    "detail_role": "document",
                },
            }
        )
        return result


__all__ = [
    "DEFAULT_PARTICIPANT_CAPACITY",
    "MAX_PARTICIPANT_CAPACITY",
    "ParticipantDirectory",
    "ParticipantEntry",
    "ParticipantPane",
]
