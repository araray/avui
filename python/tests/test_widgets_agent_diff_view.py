from __future__ import annotations

import pytest

from avui.commands import CommandContext, CommandRegistry, CommandResult, CommandStatus
from avui.core import Lifecycle, Rect, Size, Visibility
from avui.runtime import EventEmitter, RuntimeQueue, VirtualClock
from avui.widget import WidgetConfig, WidgetRegistry, WidgetTree, WidgetTreeConfig
from avui.widgets import (
    AgentDiffModel,
    AgentDiffView,
    AgentDiffViewConfig,
    DiffReviewActionService,
    DiffReviewRequest,
    DiffViewMode,
    register_agent_profile_widgets,
)


def sample_diff() -> str:
    return (
        "--- a/src/main.py\n"
        "+++ b/src/main.py\n"
        "@@ -1,5 +1,5 @@ startup\n"
        " def main():\n"
        "-    return old_value\n"
        "+    return new_value\n"
        " context\n"
        " tail\n"
        "@@ -20,2 +20,3 @@ worker\n"
        " before\n"
        "+inserted\n"
        " after\n"
    )


class Actions(DiffReviewActionService):
    def __init__(self) -> None:
        self.apply_allowed = True
        self.reject_allowed = True
        self.apply_checks = 0
        self.reject_checks = 0
        self.apply_requests = 0
        self.reject_requests = 0
        self.last: DiffReviewRequest | None = None

    def can_apply(self, request: DiffReviewRequest, context: CommandContext) -> bool:
        self.apply_checks += 1
        return self.apply_allowed

    def can_reject(self, request: DiffReviewRequest, context: CommandContext) -> bool:
        self.reject_checks += 1
        return self.reject_allowed

    def request_apply_approval(
        self, request: DiffReviewRequest, context: CommandContext
    ) -> CommandResult:
        self.apply_requests += 1
        self.last = request
        return CommandResult.completed({"approval": "apply"})

    def request_reject_approval(
        self, request: DiffReviewRequest, context: CommandContext
    ) -> CommandResult:
        self.reject_requests += 1
        self.last = request
        return CommandResult.completed({"approval": "reject"})


def test_model_parses_numbering_paths_spans_and_explicit_bounds() -> None:
    model = AgentDiffModel()
    model.load_unified(sample_diff(), "diff-1", "trace-1")
    assert model.total_hunks == model.retained_hunks == 2
    first = model.hunk(0)
    assert first is not None
    assert (first.old_path, first.new_path) == (
        "a/src/main.py",
        "b/src/main.py",
    )
    assert first.lines[1].old_line == 2
    assert first.lines[2].new_line == 2
    assert first.lines[1].changed_span is not None
    assert first.lines[2].changed_span is not None
    assert not model.truncated
    assert "-    return old_value" in model.export_unified

    bounded = AgentDiffModel(
        AgentDiffViewConfig(
            max_hunks=1,
            max_lines=2,
            max_line_bytes=32,
            max_total_bytes=128,
        )
    )
    bounded.load_unified(sample_diff(), "bounded", "trace")
    assert bounded.retained_hunks == 1
    assert bounded.total_hunks == 2
    assert bounded.retained_lines == 2
    assert bounded.dropped_hunks > 0
    assert bounded.dropped_lines > 0
    assert bounded.truncated

    long_path = "p" * 200
    path_model = AgentDiffModel(bounded.config)
    path_model.load_unified(
        f"--- a/{long_path}\n+++ b/{long_path}\n@@ -1 +1 @@\n-old\n+new\n",
        "path-bound",
        "trace",
    )
    assert path_model.truncated
    assert path_model.retained_bytes <= path_model.config.max_total_bytes


def test_projection_is_hunk_virtualized_folded_and_side_rows_stay_aligned() -> None:
    model = AgentDiffModel(
        AgentDiffViewConfig(
            projection_hunks=3, max_projection_lines=24, context_lines=1
        )
    )
    source = ["--- a/x", "+++ b/x"]
    for hunk in range(100):
        start = hunk * 20 + 1
        source.append(f"@@ -{start},10 +{start},10 @@")
        source.extend(f" context-{line}" for line in range(8))
        source.extend((f"-old-{hunk}", f"+new-{hunk}"))
    model.load_unified("\n".join(source), "large", "trace")
    view = AgentDiffView(WidgetConfig("diff"), model)
    assert view.materialized_hunks == 3
    assert view.materialized_rows <= 24
    assert "unchanged lines folded" in view.inline_view.export_text
    assert view.select_hunk(50)
    assert view.inspect()["diff_view"]["hunk_position"] == "hunk 51/100"

    view.set_mode(DiffViewMode.SIDE_BY_SIDE)
    assert view.old_view.buffer.size == view.new_view.buffer.size
    assert view.old_view.visibility is Visibility.VISIBLE
    assert view.inline_view.visibility is Visibility.HIDDEN
    view.measure(Size(80, 8))
    view.arrange(Rect.from_xywh(0, 0, 80, 8))
    assert view.scroll_rows(2)
    assert view.old_view.scroll_line_id == view.new_view.scroll_line_id


def test_commands_recheck_policy_and_only_reach_approval_service() -> None:
    clock = VirtualClock()
    queue = RuntimeQueue()
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    commands = CommandRegistry(EventEmitter(next_sequence, clock, "diff-test"))
    actions = Actions()
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            command_registry=commands,
            diff_review_action_service=actions,
        )
    )
    view = AgentDiffView(WidgetConfig("review"))
    view.model.load_unified(sample_diff(), "diff-approval", "trace-approval")
    tree.mount_root(view)
    queue.drain()
    context = CommandContext(target=view)

    assert commands.is_enabled("diff.apply", context)
    checks = actions.apply_checks
    result = commands.invoke("diff.apply", {}, context)
    assert result.status is CommandStatus.COMPLETED
    assert actions.apply_checks > checks
    assert actions.apply_requests == 1
    assert actions.last is not None
    assert actions.last.preview == view.model.export_unified

    actions.reject_allowed = False
    assert not commands.is_enabled("diff.reject", context)
    assert actions.reject_requests == 0


def test_builtin_registration_is_focusable_and_constructible() -> None:
    registry = WidgetRegistry()
    assert register_agent_profile_widgets(registry).ok
    metadata = registry.lookup("agent-diff-view")
    assert metadata is not None and metadata.focusable
    assert isinstance(
        registry.create("agent-diff-view", WidgetConfig("created")), AgentDiffView
    )


def test_dispose_detaches_caller_owned_diff_model_observer() -> None:
    model = AgentDiffModel()
    view = AgentDiffView(WidgetConfig("review"), model)
    queue = RuntimeQueue()
    tree = WidgetTree(WidgetTreeConfig(queue))
    tree.mount_root(view)
    queue.drain()
    assert view._observer in model._observers

    tree.shutdown_unmount_all()

    assert view._observer == 0
    assert model._observers == {}
    assert view.lifecycle is Lifecycle.DISPOSED
    model.load_unified(sample_diff(), "late", "trace")
    assert model.retained_hunks == 2


def test_unmount_attempts_every_diff_handler_after_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = VirtualClock()
    queue = RuntimeQueue()
    commands = CommandRegistry(EventEmitter(lambda: 1, clock, "diff-cleanup"))
    view = AgentDiffView(WidgetConfig("review"))
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            command_registry=commands,
            diff_review_action_service=Actions(),
        )
    )
    tree.mount_root(view)
    queue.drain()
    handlers = tuple(view._handlers)
    assert handlers
    remove_handler = commands.remove_handler
    calls: list[int] = []

    def hostile_handler(identifier: int) -> bool:
        calls.append(identifier)
        remove_handler(identifier)
        raise RuntimeError(f"diff handler {identifier} cleanup failed")

    monkeypatch.setattr(commands, "remove_handler", hostile_handler)
    with pytest.raises(BaseExceptionGroup, match="widget shutdown cleanup failed"):
        tree.shutdown_unmount_all()

    assert calls == list(handlers)
    assert view._commands is None
    assert view._actions is None
    assert view._handlers == []
    assert all(
        entry.id not in handlers for _command, entry in commands._handlers
    )
    assert view.model._observers == {}
    assert view.lifecycle is Lifecycle.DISPOSED
