"""Agent transcript model, streaming, widget, and interrupt contracts."""

from __future__ import annotations

import pytest

from avui.commands import CommandContext, CommandRegistry, CommandStatus
from avui.core import Lifecycle
from avui.events import EventRouter
from avui.runtime import (
    Application,
    EventEmitter,
    InterruptController,
    InterruptOutcome,
    RuntimeQueue,
    ScopeKind,
    VirtualClock,
)
from avui.widget import WidgetConfig, WidgetRegistry, WidgetTree, WidgetTreeConfig
from avui.widgets import (
    AgentTranscript,
    AgentTranscriptConfig,
    AgentTranscriptModel,
    AgentTranscriptStream,
    TranscriptChangeKind,
    TranscriptRole,
    TranscriptStatus,
    TranscriptTimestampMode,
    register_agent_profile_widgets,
)


def test_model_enforces_metadata_status_retention_and_sanitization() -> None:
    model = AgentTranscriptModel(
        AgentTranscriptConfig(
            capacity=2,
            max_block_bytes=64,
            max_total_bytes=128,
            max_total_lines=10,
        )
    )
    changes = []
    model.add_observer(changes.append)
    first = model.append_block(TranscriptRole.USER, "first\x1b]52;c;secret\x07", 1000)
    second = model.append_block(
        TranscriptRole.ASSISTANT, "", 1010, TranscriptStatus.PENDING
    )
    assert model.set_status(second, TranscriptStatus.STREAMING)
    assert model.append_chunk(second, "answer")
    assert model.set_status(second, TranscriptStatus.COMPLETE)
    third = model.append_block(
        TranscriptRole.TOOL,
        "result",
        1020,
        TranscriptStatus.COMPLETE,
        "shell",
        "call-1",
        trace_id="trace-tool-1",
    )

    assert model.size == 2
    assert model.block(first) is None
    assert model.block(second) is not None
    assert model.block(second).content == "answer"  # type: ignore[union-attr]
    assert model.block(third) is not None
    assert model.block(third).tool_name == "shell"  # type: ignore[union-attr]
    assert model.block(third).trace_id == "trace-tool-1"  # type: ignore[union-attr]
    assert model.inspect()["blocks"][1]["trace_id"] == "trace-tool-1"
    assert model.dropped_blocks == 1
    assert changes[-1].kind is TranscriptChangeKind.BLOCK_APPENDED
    assert changes[-1].evicted_block_ids == (first,)
    with pytest.raises(ValueError, match="role/status"):
        model.append_block(TranscriptRole.USER, "bad", 1, TranscriptStatus.STREAMING)
    with pytest.raises(ValueError, match="tool metadata"):
        model.append_block(
            TranscriptRole.SYSTEM,
            "bad",
            1,
            TranscriptStatus.COMPLETE,
            "tool",
            "call",
        )


def test_stream_coalesces_tokens_and_materializes_ordered_gap_blocks() -> None:
    model = AgentTranscriptModel()
    stream = AgentTranscriptStream(model, TranscriptRole.ASSISTANT, 2000, frame_ms=33)
    stream.feed("hello ", 7, 0)
    assert stream.flush_due(33)
    stream.feed("world", 9, 34)
    stream.finish(67)

    assert [block.status for block in model.blocks] == [
        TranscriptStatus.COMPLETE,
        TranscriptStatus.INTERRUPTED_GAP,
        TranscriptStatus.COMPLETE,
    ]
    assert model.blocks[0].content == "hello "
    assert model.blocks[1].gap_from == model.blocks[1].gap_to == 8
    assert model.blocks[2].content == "world"
    assert model.sequence_gaps == model.missing_sequences == 1


def test_persistence_restores_exact_content_or_honest_metadata_only_state() -> None:
    source = AgentTranscriptModel()
    source.append_block(TranscriptRole.USER, "keep me", 1000)
    source.append_block(
        TranscriptRole.TOOL,
        "tool result",
        1100,
        TranscriptStatus.COMPLETE,
        "shell",
        "call-1",
        trace_id="trace-1",
    )
    source.append_gap(8, 9, 1200)
    metadata = source.persistence_metadata()
    content = source.persistence_content()
    assert metadata["block_count"] == 3
    assert metadata["roles"] == {
        "user": 1,
        "assistant": 0,
        "system": 1,
        "tool": 1,
    }

    exact = AgentTranscriptModel()
    exact.restore_persistence(metadata, content)
    assert [block.id for block in exact.blocks] == [1, 2, 3]
    assert [block.content for block in exact.blocks] == [
        "keep me",
        "tool result",
        "messages lost here (sequence 8..9)",
    ]
    assert all(block.content_available for block in exact.blocks)
    assert exact.sequence_gaps == 1
    assert exact.missing_sequences == 2

    metadata_only = AgentTranscriptModel()
    metadata_only.restore_persistence(metadata)
    assert all(not block.content_available for block in metadata_only.blocks)
    assert all(block.content == "" for block in metadata_only.blocks)
    view = AgentTranscript(WidgetConfig("restored"), metadata_only)
    assert view.export_text.count("[content unavailable]") == 3
    assert view.inspect()["accessibility"]["blocks"][0] == {
        "role": "article",
        "label": "user COMPLETE",
        "block_id": 1,
        "content": "[content unavailable]",
        "content_available": False,
    }

    viewport = AgentTranscript(WidgetConfig("viewport"), exact)
    viewport.restore_viewport_state({"anchor_block": 2, "following": False})
    assert viewport.viewport_state() == {"anchor_block": 2, "following": False}
    viewport.restore_viewport_state({"anchor_block": 999, "following": False})
    assert viewport.viewport_state() == {"anchor_block": 3, "following": False}

    before = exact.inspect()
    broken = dict(metadata)
    broken["block_count"] = 4
    with pytest.raises(ValueError, match="block_count"):
        exact.restore_persistence(broken, content)
    assert exact.inspect() == before


def test_content_persistence_is_default_off_and_audits_each_enable_edge() -> None:
    assert not AgentTranscript(WidgetConfig("default")).persist_content

    app = Application("transcript-persistence-audit")
    tree = WidgetTree(WidgetTreeConfig(app.queue))
    transcript = AgentTranscript(
        WidgetConfig("transcript"),
        model_config=AgentTranscriptConfig(persist_content=True),
    )
    tree.mount_root(transcript)
    app.drain(4096)

    records = tree.operator_audit.records
    assert len(records) == 1
    assert records[0].event == "operation.invoke"
    assert records[0].operation == "transcript.persistence.enable"
    assert records[0].target == transcript.address

    assert transcript.set_persist_content(False)
    assert transcript.set_persist_content(True)
    assert len(tree.operator_audit.records) == 2
    tree.close()
    app.run_shutdown("test complete")


def test_widget_projects_collapse_timestamps_and_accessibility() -> None:
    model = AgentTranscriptModel()
    user = model.append_block(TranscriptRole.USER, "hello", 1000)
    assistant = model.append_block(
        TranscriptRole.ASSISTANT, "answer", 1250, TranscriptStatus.COMPLETE
    )
    model.append_block(
        TranscriptRole.TOOL,
        "done",
        1300,
        TranscriptStatus.COMPLETE,
        "shell",
        "call-9",
        trace_id="trace-9",
    )
    view = AgentTranscript(WidgetConfig("transcript"), model)

    assert view.following
    assert "user [COMPLETE]" in view.export_text
    assert "assistant [COMPLETE]" in view.export_text
    assert "trace=trace-9" in view.export_text
    assert model.toggle_collapsed(assistant)
    assert "collapsed (6 bytes, 1 lines)" in view.export_text
    assert view.set_timestamp_mode(TranscriptTimestampMode.RELATIVE)
    assert "+250ms" in view.export_text
    inspected = view.inspect()
    assert inspected["agent_transcript"]["size"] == 3
    assert inspected["accessibility"]["role"] == "log"
    assert inspected["accessibility"]["blocks"][0]["block_id"] == user
    assert "status-cancelled" in view.style_parts


def test_all_status_markers_are_visible_and_relative_origin_tracks_eviction() -> None:
    model = AgentTranscriptModel(
        AgentTranscriptConfig(
            capacity=2,
            max_block_bytes=256,
            max_total_bytes=512,
            max_total_lines=20,
        )
    )
    model.append_block(TranscriptRole.USER, "waiting", 1000, TranscriptStatus.PENDING)
    model.append_block(
        TranscriptRole.ASSISTANT, "partial", 1100, TranscriptStatus.STREAMING
    )
    view = AgentTranscript(WidgetConfig("status-corpus"), model)
    view.set_timestamp_mode(TranscriptTimestampMode.RELATIVE)
    model.append_block(TranscriptRole.SYSTEM, "ready", 1200)
    assert "+0ms" in view.export_text
    assert "+100ms" in view.export_text
    assert "+200ms" not in view.export_text

    corpus = AgentTranscriptModel()
    corpus.append_block(TranscriptRole.USER, "waiting", 1000, TranscriptStatus.PENDING)
    corpus.append_block(
        TranscriptRole.ASSISTANT, "partial", 1100, TranscriptStatus.STREAMING
    )
    corpus.append_block(TranscriptRole.SYSTEM, "ready", 1200)
    corpus.append_block(
        TranscriptRole.TOOL,
        "exit 1",
        1300,
        TranscriptStatus.FAILED,
        "shell",
        "call-7",
        "permission denied",
    )
    corpus.append_block(
        TranscriptRole.ASSISTANT, "stopped", 1400, TranscriptStatus.CANCELLED
    )
    corpus.append_gap(42, 43, 1500)
    text = AgentTranscript(WidgetConfig("all-statuses"), corpus).export_text
    for status in TranscriptStatus:
        assert f"[{status.value}]" in text


def test_commands_registry_lifecycle_and_real_interrupt_cancelled_projection() -> None:
    clock = VirtualClock()
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    emitter = EventEmitter(next_sequence, clock, "agent-transcript-test")
    commands = CommandRegistry(emitter)
    queue = RuntimeQueue()
    tree = WidgetTree(WidgetTreeConfig(queue, command_registry=commands))
    view = AgentTranscript(WidgetConfig("transcript"))
    block = view.model.append_block(TranscriptRole.USER, "hello", 1000)
    tree.mount_root(view)
    queue.drain()
    context = CommandContext(target=view)

    assert (
        commands.invoke("transcript.block.toggle", {"block_id": block}, context).status
        is CommandStatus.COMPLETED
    )
    assert view.model.block(block) is not None
    assert view.model.block(block).collapsed  # type: ignore[union-attr]
    result = commands.invoke("transcript.timestamps.toggle", {}, context)
    assert result.value["timestamp_mode"] == "relative"

    app = Application("agent-transcript-interrupt", clock)
    interrupts = InterruptController(app)
    turn = app.root_scope.create_child(ScopeKind.COMMAND, "turn")
    active = view.model.append_block(
        TranscriptRole.ASSISTANT, "", 1100, TranscriptStatus.STREAMING
    )
    interrupts.register_foreground(
        turn, "agent turn", lambda: view.model.mark_cancelled(active)
    )
    assert interrupts.interrupt() is InterruptOutcome.FOREGROUND_CANCELLED
    assert view.model.block(active) is not None
    assert view.model.block(active).status is TranscriptStatus.CANCELLED  # type: ignore[union-attr]
    assert "[CANCELLED]" in view.export_text

    detached = tree.unmount("transcript")
    assert detached is view
    queue.drain()
    assert (
        commands.invoke("transcript.block.toggle", {"block_id": block}, context).status
        is CommandStatus.DISABLED
    )
    assert tree.dispose(view)


def test_shutdown_exhausts_transcript_and_inherited_text_view_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = VirtualClock()
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    emitter = EventEmitter(next_sequence, clock, "agent-transcript-cleanup")
    commands = CommandRegistry(emitter)
    router = EventRouter(emitter, commands)
    queue = RuntimeQueue()
    tree = WidgetTree(
        WidgetTreeConfig(queue, command_registry=commands, router=router)
    )
    remove_model_observer = AgentTranscriptModel.remove_observer
    calls: list[str] = []

    def hostile_model_observer(
        model: AgentTranscriptModel, identifier: int
    ) -> bool:
        calls.append(f"model:{identifier}")
        remove_model_observer(model, identifier)
        raise OSError(f"model observer {identifier} cleanup failed")

    monkeypatch.setattr(
        AgentTranscriptModel, "remove_observer", hostile_model_observer
    )
    model = AgentTranscriptModel()
    view = AgentTranscript(WidgetConfig("transcript"), model)
    tree.mount_root(view)
    queue.drain()
    transcript_handlers = tuple(view._transcript_command_handlers)
    text_handlers = tuple(view._command_handlers)
    router_handlers = tuple(view._router_handlers)
    model_observer = view._model_observer
    assert transcript_handlers and text_handlers and router_handlers
    assert model_observer
    remove_command = commands.remove_handler
    remove_router = router.remove_handler

    def hostile_command(identifier: int) -> bool:
        calls.append(f"command:{identifier}")
        remove_command(identifier)
        raise RuntimeError(f"command {identifier} cleanup failed")

    def hostile_router(identifier: int) -> bool:
        calls.append(f"router:{identifier}")
        remove_router(identifier)
        raise ValueError(f"router {identifier} cleanup failed")

    monkeypatch.setattr(commands, "remove_handler", hostile_command)
    monkeypatch.setattr(router, "remove_handler", hostile_router)
    with pytest.raises(BaseExceptionGroup, match="widget shutdown cleanup failed"):
        tree.shutdown_unmount_all()

    assert calls == [
        *(f"command:{identifier}" for identifier in transcript_handlers),
        *(f"command:{identifier}" for identifier in text_handlers),
        *(f"router:{identifier}" for identifier in router_handlers),
        f"model:{model_observer}",
    ]
    assert commands._handlers == []
    assert router._handlers == []
    assert view._transcript_command_handlers == []
    assert view._command_handlers == []
    assert view._router_handlers == []
    assert view._commands is None
    assert view._router is None
    assert view._clipboard is None
    assert view._model_observer == 0
    assert model._observers == []
    assert view._buffer_observer == 0
    assert view.buffer._observers == []
    assert view.lifecycle is Lifecycle.DISPOSED


def test_agent_profile_registration_is_atomic_focusable_and_constructible() -> None:
    registry = WidgetRegistry()
    assert register_agent_profile_widgets(registry).ok
    metadata = registry.lookup("agent-transcript")
    assert metadata is not None and metadata.focusable
    assert isinstance(
        registry.create("agent-transcript", WidgetConfig("created")),
        AgentTranscript,
    )
    assert not register_agent_profile_widgets(registry).ok
