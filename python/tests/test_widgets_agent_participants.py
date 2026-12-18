from __future__ import annotations

import pytest

import avui.widgets.agent_participants as participants_module
from avui.commands import CommandContext, CommandRegistry, CommandStatus
from avui.core import Lifecycle, Rect, Size
from avui.errors import ArgumentError, LifecycleError, ValidationError
from avui.events import EventRouter
from avui.focus import FocusManager, ScopeConfig
from avui.runtime import EventEmitter, RuntimeQueue, Scheduler, VirtualClock
from avui.widget import (
    PresentationState,
    UNAVAILABLE_MARKER,
    WidgetConfig,
    WidgetRegistry,
    WidgetTree,
    WidgetTreeConfig,
)
from avui.widgets import KeyedCursor
from avui.widgets.agent_graph import AgentTaskState
from avui.widgets.agent_participants import (
    DEFAULT_PARTICIPANT_CAPACITY,
    MAX_PARTICIPANT_CAPACITY,
    ParticipantDirectory,
    ParticipantEntry,
    ParticipantPane,
)
from avui.widgets.agent_transcript import SpeakerKind
from avui.widgets.builtins import (
    AGENT_PROFILE_WIDGET_NAMES,
    register_agent_profile_widgets,
)


def participant(
    speaker_id: str,
    label: str,
    *,
    kind: SpeakerKind = SpeakerKind.PERSONA,
    generation: int = 1,
    state: str = "running",
    speech_mode: str = "voice",
    authority_label: str = "session-owner",
    memory_scope_label: str = "session",
    engine: str = "",
    model_route: str = "",
    budget_note: str = "",
    context_note: str = "",
) -> ParticipantEntry:
    return ParticipantEntry(
        speaker_id,
        label,
        kind=kind,
        generation=generation,
        state=state,
        speech_mode=speech_mode,
        authority_label=authority_label,
        memory_scope_label=memory_scope_label,
        engine=engine,
        model_route=model_route,
        budget_note=budget_note,
        context_note=context_note,
    )


def next_emitter(clock: VirtualClock, source: str) -> EventEmitter:
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    return EventEmitter(next_sequence, clock, source)


def test_participant_entries_are_sanitized_bounded_and_frozen() -> None:
    entry = participant(
        "spk\x1b]52;c;evil\x07-alpha",
        "Ada\x1b]0;hidden\x07 Bell",
        kind=SpeakerKind.OWNER,
        state="run\x1b[31mning\x1b[0m",
        context_note="first\nsecond",
    )
    assert entry.speaker_id == "spk-alpha"
    assert entry.label == "Ada Bell"
    assert entry.state == "running"
    assert entry.context_note == "first second"
    assert participant("s", "Multi\nLine").label == "Multi Line"
    assert not hasattr(entry, "__dict__")
    with pytest.raises(AttributeError):
        entry.label = "mutated"  # type: ignore[misc]

    for field, factory in (
        ("speaker_id", lambda: participant(b"spk", "L")),
        ("speaker_id", lambda: participant("", "L")),
        ("speaker_id", lambda: participant("x" * 257, "L")),
        ("label", lambda: participant("spk", "")),
        ("label", lambda: participant("spk", "x" * 129)),
        (
            "kind",
            lambda: participant("spk", "L", kind="persona"),  # type: ignore[arg-type]
        ),
        ("generation", lambda: participant("spk", "L", generation=True)),
        ("generation", lambda: participant("spk", "L", generation=-1)),
        ("generation", lambda: participant("spk", "L", generation=2**64)),
        ("state", lambda: participant("spk", "L", state="")),
        ("state", lambda: participant("spk", "L", state="x" * 65)),
        ("speech_mode", lambda: participant("spk", "L", speech_mode="")),
        (
            "speech_mode",
            lambda: participant("spk", "L", speech_mode="x" * 65),
        ),
        (
            "authority_label",
            lambda: participant("spk", "L", authority_label=""),
        ),
        (
            "authority_label",
            lambda: participant("spk", "L", authority_label="x" * 65),
        ),
        (
            "memory_scope_label",
            lambda: participant("spk", "L", memory_scope_label=""),
        ),
        (
            "memory_scope_label",
            lambda: participant("spk", "L", memory_scope_label="x" * 65),
        ),
        ("engine", lambda: participant("spk", "L", engine="x" * 65)),
        ("model_route", lambda: participant("spk", "L", model_route="x" * 65)),
        ("budget_note", lambda: participant("spk", "L", budget_note="x" * 65)),
        (
            "context_note",
            lambda: participant("spk", "L", context_note="x" * 257),
        ),
    ):
        with pytest.raises(ValidationError) as error:
            factory()
        assert error.value.code == "validation.participant_field"
        assert error.value.context["field"] == field
        assert error.value.context["source"] == "avui.widgets.ParticipantEntry"
    assert participant("s", "L", context_note="x" * 256)


def test_directory_capacity_and_lookup_boundaries() -> None:
    assert DEFAULT_PARTICIPANT_CAPACITY == 256
    assert MAX_PARTICIPANT_CAPACITY == 1024
    for bad_capacity in (0, MAX_PARTICIPANT_CAPACITY + 1, "256", True, None):
        with pytest.raises(ArgumentError) as error:
            ParticipantDirectory(bad_capacity)  # type: ignore[arg-type]
        assert error.value.context["parameter"] == "capacity"

    directory = ParticipantDirectory(MAX_PARTICIPANT_CAPACITY)
    assert directory.capacity == MAX_PARTICIPANT_CAPACITY
    assert directory.size == 0
    assert len(directory) == 0
    assert directory.entries == ()
    assert directory.cursor is None
    assert directory.dropped_entries == 0
    assert directory.revision == 0

    with pytest.raises(ArgumentError) as invalid_id:
        directory.entry([])
    assert invalid_id.value.context["parameter"] == "speaker_id"
    with pytest.raises(ArgumentError):
        directory.generation_of(b"spk")  # type: ignore[arg-type]
    assert directory.entry("missing") is None
    assert directory.generation_of("missing") is None

    with pytest.raises(ArgumentError) as invalid_snapshot:
        directory.apply_snapshot("nope", None)  # type: ignore[arg-type]
    assert invalid_snapshot.value.context["parameter"] == "entries"
    with pytest.raises(ArgumentError):
        directory.apply_snapshot([object()], None)  # type: ignore[list-item]
    with pytest.raises(ArgumentError) as invalid_cursor:
        directory.apply_snapshot([], 5)  # type: ignore[arg-type]
    assert invalid_cursor.value.context["parameter"] == "cursor"
    assert directory.revision == 0
    assert directory.entries == ()


def test_snapshot_last_wins_keeps_order_and_clamps_cursor() -> None:
    directory = ParticipantDirectory()
    alpha = participant("a1", "Alpha", state="running")
    beta = participant("a2", "Beta", state="pending")
    assert directory.apply_snapshot([alpha, beta], "a2")
    assert directory.entries == (alpha, beta)
    assert directory.cursor == "a2"
    assert directory.revision == 1

    assert directory.apply_snapshot([alpha, beta], "a2") is False
    assert directory.revision == 1

    beta_done = participant("a2", "Beta", state="succeeded")
    gamma = participant("a3", "Gamma", state="failed")
    assert directory.apply_snapshot([alpha, beta_done, gamma], "a3")
    assert directory.entries[0] is alpha
    assert directory.entries[1] is beta_done
    assert directory.entries[2] is gamma
    assert directory.entries[1].state == "succeeded"
    assert directory.cursor == "a3"

    assert directory.apply_snapshot([alpha], "a3")
    assert directory.cursor is None
    assert [item.speaker_id for item in directory.entries] == ["a1"]

    fresh = ParticipantDirectory()
    first = participant("dup", "Duplicate", state="pending")
    second = participant("dup", "Duplicate", state="running")
    assert fresh.apply_snapshot([first, second], "dup")
    assert fresh.entries == (second,)
    assert fresh.size == 1
    assert fresh.cursor == "dup"


def test_drop_oldest_evicts_and_counts() -> None:
    directory = ParticipantDirectory(3)
    entries = [participant(f"p{index}", f"P{index}") for index in range(3)]
    assert directory.apply_snapshot(entries, None)
    assert directory.size == 3
    assert directory.dropped_entries == 0

    overflow = [participant(f"p{index}", f"P{index}") for index in range(4)]
    assert directory.apply_snapshot(overflow, None)
    assert directory.size == 3
    assert directory.dropped_entries == 1
    assert directory.entry("p0") is None
    assert directory.generation_of("p0") is None
    assert [item.speaker_id for item in directory.entries] == [
        "p1",
        "p2",
        "p3",
    ]

    single = ParticipantDirectory(1)
    assert single.apply_snapshot([participant("x1", "X1")], "x1")
    assert single.apply_snapshot(
        [participant("x1", "X1"), participant("x2", "X2")], "x1"
    )
    assert single.size == 1
    assert single.cursor is None
    assert single.dropped_entries == 1
    assert single.entry("x2") is not None
    assert single.entry("x2") is not None


def test_directory_observers_and_revision_exhaustion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    directory = ParticipantDirectory()
    seen: list[int] = []
    observer = directory.add_observer(lambda: seen.append(1))
    assert directory.apply_snapshot([participant("z", "Z")], "z")
    assert seen == [1]
    assert directory.remove_observer(observer)
    assert not directory.remove_observer(42)
    with pytest.raises(ArgumentError):
        directory.add_observer("nope")  # type: ignore[arg-type]
    with pytest.raises(ArgumentError):
        directory.remove_observer("1")  # type: ignore[arg-type]

    monkeypatch.setattr(participants_module, "_MAX_DIRECTORY_OBSERVERS", 1)
    bounded = ParticipantDirectory()
    first = bounded.add_observer(lambda: None)
    with pytest.raises(LifecycleError) as capacity:
        bounded.add_observer(lambda: None)
    assert capacity.value.code == "runtime.agent_participants_observer_capacity"
    assert bounded.remove_observer(first)

    exhausted = ParticipantDirectory()
    exhausted._revision = participants_module._MAX_UINT64
    with pytest.raises(LifecycleError) as error:
        exhausted.apply_snapshot([participant("late", "Late")], None)
    assert error.value.code == "runtime.agent_participants_counter_exhausted"
    assert exhausted.entries == ()
    assert exhausted.revision == participants_module._MAX_UINT64


def test_directory_inspect_reports_entries_and_bounds() -> None:
    directory = ParticipantDirectory()
    entry = participant(
        "spk-1",
        "Ada",
        kind=SpeakerKind.TOOL,
        generation=4,
        engine="local-engine",
    )
    assert directory.apply_snapshot([entry], "spk-1")
    inspected = directory.inspect()
    assert inspected["participant_count"] == 1
    assert inspected["capacity"] == DEFAULT_PARTICIPANT_CAPACITY
    assert inspected["cursor"] == "spk-1"
    assert inspected["dropped_entries"] == 0
    assert inspected["revision"] == 1
    assert inspected["observer_count"] == 0
    record = inspected["participants"][0]
    assert record["speaker_id"] == "spk-1"
    assert record["label"] == "Ada"
    assert record["kind"] == "tool"
    assert record["generation"] == 4
    assert record["engine"] == "local-engine"
    bounds = inspected["bounds"]
    assert bounds["max_capacity"] == MAX_PARTICIPANT_CAPACITY
    assert bounds["max_speaker_id_bytes"] == 256
    assert bounds["max_label_bytes"] == 128
    assert bounds["max_field_bytes"] == 64
    assert bounds["max_context_note_bytes"] == 256
    assert bounds["max_observers"] == participants_module._MAX_DIRECTORY_OBSERVERS


# Covers AVUI-AGT-028: the roster/detail panes compose from existing
# widgets and register no new widget type.
def test_pane_boundary_and_non_registration() -> None:
    with pytest.raises(ArgumentError) as invalid_config:
        ParticipantPane(object())  # type: ignore[arg-type]
    assert invalid_config.value.context["parameter"] == "config"
    with pytest.raises(ArgumentError) as invalid_directory:
        ParticipantPane(WidgetConfig("p"), object())  # type: ignore[arg-type]
    assert invalid_directory.value.context["parameter"] == "directory"

    registry = WidgetRegistry()
    assert register_agent_profile_widgets(registry).ok
    assert registry.lookup("agent-participants") is None
    assert "agent-participants" not in AGENT_PROFILE_WIDGET_NAMES


def test_pane_presentation_roster_lines_and_removal() -> None:
    pane = ParticipantPane(WidgetConfig("participants"))
    assert pane.owns_directory
    assert pane.presentation_state is PresentationState.EMPTY
    assert pane.inspect()["presentation_message"] == "No participants"
    assert pane.detail_view.export_text == "No participant selected"

    owner = participant(
        "spk-alpha", "Ada", kind=SpeakerKind.OWNER, state="running"
    )
    delegated = participant(
        "spk-beta",
        "Bob",
        kind=SpeakerKind.DELEGATED,
        state="waiting-approval",
    )
    tool = participant(
        "spk-gamma", "Ada", kind=SpeakerKind.TOOL, state="drifting"
    )
    assert pane.directory.apply_snapshot([owner, delegated, tool], None)
    assert pane.presentation_state is PresentationState.NORMAL
    labels = [record["label"] for record in pane.roster_model.records]
    assert labels == [
        "[*] Ada#lpha · [>] running",
        "[d] Bob · [?] waiting-approval",
        "[t] Ada#amma · drifting",
    ]
    parts = pane.style_parts
    assert "roster" in parts
    assert "detail" in parts
    assert "speaker-owner" in parts
    assert "speaker-persona" in parts
    assert "speaker-delegated" in parts
    assert "speaker-tool" in parts
    assert "waiting-approval" in parts
    assert "cancelled" in parts

    assert pane.directory.apply_snapshot([owner], None)
    records = pane.roster_model.records
    assert len(records) == 1
    assert records[0]["id"] == "spk-alpha"
    assert pane.directory.size == 1


def test_pane_detail_fields_unavailable_and_cursor_fallback() -> None:
    full = participant(
        "spk-1",
        "Ada",
        kind=SpeakerKind.PERSONA,
        generation=9,
        state="running",
        speech_mode="voice",
        authority_label="session-owner",
        memory_scope_label="session",
        engine="local-engine",
        model_route="route-7",
        budget_note="80k tokens",
        context_note="repo map",
    )
    pane = ParticipantPane(WidgetConfig("participants"))
    pane.directory.apply_snapshot([full], "spk-1")
    lines = pane.detail_view.export_text.splitlines()
    assert lines[0] == "[p] Ada"
    assert "Kind: persona" in lines
    assert "Generation: 9" in lines
    assert "State: [>] running" in lines
    assert "Speech mode: voice" in lines
    assert "Authority: session-owner" in lines
    assert "Memory scope: session" in lines
    assert "Engine: local-engine" in lines
    assert "Model route: route-7" in lines
    assert "Budget: 80k tokens" in lines
    assert "Context: repo map" in lines

    bare = ParticipantPane(WidgetConfig("bare"))
    bare.directory.apply_snapshot([participant("spk-2", "Bare")], None)
    bare_lines = bare.detail_view.export_text.splitlines()
    assert f"Engine: {UNAVAILABLE_MARKER}" in bare_lines
    assert f"Model route: {UNAVAILABLE_MARKER}" in bare_lines
    assert f"Budget: {UNAVAILABLE_MARKER}" in bare_lines
    assert f"Context: {UNAVAILABLE_MARKER}" in bare_lines

    fallback = ParticipantPane(WidgetConfig("fallback"))
    fallback.directory.apply_snapshot(
        [participant("one", "One"), participant("two", "Two")], None
    )
    fallback.roster_view._cursor = KeyedCursor()
    fallback.directory._cursor = "two"
    fallback._rebuild_detail()
    assert fallback.selected_entry is not None
    assert fallback.selected_entry.speaker_id == "two"
    assert "Two" in fallback.detail_view.export_text
    assert fallback.inspect()["selected_participant"] == "two"


def test_participant_commands_and_keyboard_drive_the_pane() -> None:
    clock = VirtualClock()
    queue = RuntimeQueue()
    emitter = next_emitter(clock, "agent-participants-test")
    commands = CommandRegistry(emitter)
    focus = FocusManager(emitter)
    router = EventRouter(emitter, commands)
    router.set_focus_manager(focus)
    scheduler = Scheduler(clock, queue)
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            scheduler=scheduler,
            command_registry=commands,
            focus_manager=focus,
            router=router,
        )
    )
    pane = ParticipantPane(WidgetConfig("participants"))
    pane.directory.apply_snapshot(
        [
            participant("spk-1", "Ada", state="running"),
            participant("spk-2", "Bob", state="pending"),
            participant("spk-3", "Cal", state="failed"),
        ],
        None,
    )
    tree.mount_root(pane)
    pane.measure(Size(90, 18))
    pane.arrange(Rect.from_xywh(0, 0, 90, 18))
    focus.push_scope(ScopeConfig("main", pane))
    queue.drain()
    assert focus.request_focus(pane, "test") or focus.focused is pane
    assert pane.selected_entry is not None
    assert pane.selected_entry.speaker_id == "spk-1"
    assert commands.is_registered("participant.cursor.move")

    context = CommandContext(target=pane)
    result = commands.invoke(
        "participant.cursor.move", {"delta": 1}, context
    )
    assert result.status is CommandStatus.COMPLETED
    assert pane.selected_entry.speaker_id == "spk-2"
    assert "Bob" in pane.detail_view.export_text

    router.dispatch_input(
        emitter.emit("input.key.pressed", {"key": "Down", "repeat": False})
    )
    assert pane.selected_entry.speaker_id == "spk-3"
    router.dispatch_input(
        emitter.emit("input.key.pressed", {"key": "Up", "repeat": False})
    )
    assert pane.selected_entry.speaker_id == "spk-2"
    router.dispatch_input(
        emitter.emit("input.key.pressed", {"key": "PageUp", "repeat": False})
    )
    assert pane.selected_entry.speaker_id == "spk-1"
    router.dispatch_input(
        emitter.emit(
            "input.key.pressed", {"key": "PageDown", "repeat": False}
        )
    )
    assert pane.selected_entry.speaker_id == "spk-3"

    router.dispatch_input(
        emitter.emit("input.key.pressed", {"key": "Enter", "repeat": False})
    )
    assert pane.detail_focused
    assert focus.focused is pane.detail_view
    assert "Cal" in pane.detail_view.export_text
    router.dispatch_input(
        emitter.emit("input.key.pressed", {"key": "Down", "repeat": False})
    )
    assert pane.selected_entry.speaker_id == "spk-3"
    router.dispatch_input(
        emitter.emit("input.key.pressed", {"key": "Esc", "repeat": False})
    )
    assert not pane.detail_focused
    assert focus.focused is pane

    router.dispatch_input(emitter.emit("input.text", {"text": " "}))
    assert pane.roster_view.selection.size == 1
    assert pane.selected_speaker_ids == ("spk-3",)
    router.dispatch_input(emitter.emit("input.text", {"text": "x"}))
    assert pane.roster_view.selection.size == 1
    assert (
        commands.invoke("participant.selection.clear", {}, context).status
        is CommandStatus.COMPLETED
    )
    assert pane.roster_view.selection.size == 0
    assert (
        commands.invoke("participant.selection.toggle", {}, context).status
        is CommandStatus.COMPLETED
    )
    assert pane.roster_view.selection.size == 1

    assert (
        commands.invoke("participant.detail.open", {}, context).status
        is CommandStatus.COMPLETED
    )
    assert pane.detail_focused
    assert (
        commands.invoke("participant.detail.close", {}, context).status
        is CommandStatus.COMPLETED
    )
    assert not pane.detail_focused
    assert pane.interaction("detail") == "inactive"

    inspected = pane.inspect()
    accessibility = inspected["accessibility"]
    assert accessibility["role"] == "list"
    assert accessibility["label"] == "Agent participant roster"
    assert accessibility["entry_count"] == 3
    assert accessibility["selected_count"] == 1
    assert accessibility["detail_role"] == "document"
    assert inspected["directory"]["participant_count"] == 3
    assert inspected["selected_participant"] == "spk-3"
    assert inspected["selected_participants"] == ["spk-3"]


def test_pane_unmount_detaches_handlers_and_observer() -> None:
    clock = VirtualClock()
    queue = RuntimeQueue()
    emitter = next_emitter(clock, "agent-participants-cleanup")
    commands = CommandRegistry(emitter)
    focus = FocusManager(emitter)
    router = EventRouter(emitter, commands)
    router.set_focus_manager(focus)
    scheduler = Scheduler(clock, queue)
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            scheduler=scheduler,
            command_registry=commands,
            focus_manager=focus,
            router=router,
        )
    )
    pane = ParticipantPane(WidgetConfig("participants"))
    pane.directory.apply_snapshot([participant("spk-1", "Ada")], None)
    tree.mount_root(pane)
    focus.push_scope(ScopeConfig("main", pane))
    queue.drain()
    assert focus.request_focus(pane, "test") or focus.focused is pane
    assert pane._command_handlers
    assert pane._router_handlers
    assert pane._directory_observer
    assert pane.focus_detail()
    directory = pane.directory

    tree.shutdown_unmount_all()
    assert pane._command_handlers == []
    assert pane._router_handlers == []
    assert pane._directory_observer == 0
    assert pane._commands is None
    assert pane._router is None
    assert pane._focus is None
    assert not pane._detail_focused
    assert not pane.detail_view.focusable
    assert pane.interaction("detail") == "inactive"
    assert directory._observers == {}
    assert pane.lifecycle is Lifecycle.DISPOSED
    assert pane.roster_view.lifecycle is Lifecycle.DISPOSED
    assert pane.detail_view.lifecycle is Lifecycle.DISPOSED
    assert tree.preorder() == ()
