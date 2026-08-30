"""Agent transcript model, streaming, widget, and interrupt contracts."""

from __future__ import annotations

import pytest

from avui.commands import CommandContext, CommandRegistry, CommandStatus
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
