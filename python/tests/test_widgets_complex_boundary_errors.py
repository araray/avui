"""Structured-error boundary coverage for complex widgets (AVUI-PY-007).

Focused P8 ratchet tests: every manifest-reachable public raise site in
``virtualization.py``, ``tree_view.py``, ``agent_diff_view.py``,
``text_input.py``, ``agent_tool_inspector.py``, and ``agent_approval.py``
surfaces a structured, catch-compatible :class:`ArgumentError` (or a
structured widget error where the failure is a contained callback-contract
violation) with bounded parameter context instead of a bare built-in.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

import pytest

from avui.commands import CommandRegistry
from avui.control import (
    ApprovalOrigin,
    ApprovalOriginKind,
    ApprovalRegistry,
    ApprovalRequest,
    ApprovalRisk,
    ApprovalState,
    RememberedPolicyRegistry,
)
from avui.data import TreeModel
from avui.errors import ArgumentError
from avui.events import EventRouter
from avui.focus import FocusManager, ScopeConfig
from avui.runtime import EventEmitter, RuntimeQueue, Scheduler, VirtualClock
from avui.text import GraphemeIndex
from avui.widget import WidgetConfig, WidgetTree
from avui.widget import WidgetTreeConfig
from avui.widgets import (
    MAX_ROW_COUNT,
    AgentApproval,
    AgentDiffModel,
    AgentDiffView,
    AgentDiffViewConfig,
    AgentToolInspectorConfig,
    AgentToolInspectorModel,
    AgentToolInspectorStream,
    ApprovalPreview,
    ApprovalPreviewKind,
    ApprovalPreviewService,
    Button,
    KeyedScrollAnchor,
    SelectionSet,
    Stack,
    TextInput,
    TreeView,
    VisibleRange,
    compute_visible_range,
    visible_rows,
)


def parameter_of(error: ArgumentError) -> object:
    return error.context.get("parameter")


# ---------------------------------------------------------------------------
# virtualization.py
# ---------------------------------------------------------------------------


def test_virtualization_integer_domains_are_structured_and_catch_compatible() -> None:
    with pytest.raises(ArgumentError, match="must be an integer") as type_error:
        compute_visible_range(2, True, 1)
    assert parameter_of(type_error.value) == "scroll row"
    with pytest.raises(TypeError, match="integer"):
        compute_visible_range("3", 0, 1)  # type: ignore[arg-type]
    with pytest.raises(ArgumentError, match="at least 0") as value_error:
        compute_visible_range(-1, 0, 1)
    assert parameter_of(value_error.value) == "row count"
    with pytest.raises(ValueError, match="32-bit"):
        compute_visible_range(MAX_ROW_COUNT + 1, 0, 1)
    with pytest.raises(ValueError, match="32-bit"):
        VisibleRange(MAX_ROW_COUNT, 2)
    with pytest.raises(ArgumentError, match="at least 0"):
        VisibleRange(0, -1)


def test_visible_rows_and_anchor_callbacks_are_structured() -> None:
    with pytest.raises(ArgumentError, match="VisibleRange"):
        visible_rows(True, 10)  # type: ignore[arg-type]
    anchor = KeyedScrollAnchor()
    with pytest.raises(ArgumentError, match="key_at"):
        anchor.scroll_to(0, 1, "not-callable")  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="key_at"):
        anchor.reanchor(1, "not-callable", None)  # type: ignore[arg-type]
    with pytest.raises(ArgumentError, match="find_key"):
        anchor.reanchor(1, lambda _row: "k", "not-callable")  # type: ignore[arg-type]
    with pytest.raises(ArgumentError, match="callable"):
        SelectionSet().prune("not-callable")  # type: ignore[arg-type]


def test_anchor_rejects_resolved_key_rows_outside_the_model() -> None:
    rows = ["a", "b"]

    def outside(_key: object) -> int:
        return len(rows)

    anchor = KeyedScrollAnchor()
    anchor.scroll_to(0, len(rows), rows.__getitem__)
    with pytest.raises(ValueError, match="outside") as error:
        anchor.reanchor(len(rows), rows.__getitem__, outside)
    assert isinstance(error.value, ArgumentError)
    assert parameter_of(error.value) == "resolved key row"


# ---------------------------------------------------------------------------
# tree_view.py
# ---------------------------------------------------------------------------


def boundary_tree_model() -> TreeModel:
    model = TreeModel("boundary", "id")
    model.add_node({"id": "root", "label": "root"})
    return model


def test_tree_view_construction_rejects_untyped_boundaries() -> None:
    with pytest.raises(TypeError, match="WidgetConfig"):
        TreeView("not-a-config")  # type: ignore[arg-type]
    with pytest.raises(ArgumentError, match="TreeModel"):
        TreeView(WidgetConfig("t"), 123)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="twice"):
        TreeView(WidgetConfig("t"), "id", node_key="key")


def test_tree_view_cursor_and_selection_arguments_are_structured() -> None:
    view = TreeView(WidgetConfig("t"), boundary_tree_model())
    for operation in (
        lambda: view.move_cursor("1"),  # type: ignore[arg-type]
        lambda: view.move_cursor_page("1"),  # type: ignore[arg-type]
        lambda: view.move_cursor_edge("yes"),  # type: ignore[arg-type]
        lambda: view.replace_selection("abc"),  # type: ignore[arg-type]
        lambda: view.scroll_to(-1),
        lambda: view.scroll_to("1"),  # type: ignore[arg-type]
        lambda: view.scroll_rows("1"),  # type: ignore[arg-type]
    ):
        with pytest.raises(ArgumentError) as error:
            operation()
        assert isinstance(error.value, TypeError)
        assert isinstance(error.value.context.get("parameter"), str)
    with pytest.raises(ArgumentError, match="integers"):
        view.click_row("1", 0)  # type: ignore[arg-type]
    with pytest.raises(ArgumentError, match="integers") as error:
        view.click_row(0, "x")  # type: ignore[arg-type]
    assert error.value.context.get("parameter") == "content_x"


# ---------------------------------------------------------------------------
# agent_diff_view.py
# ---------------------------------------------------------------------------


def test_agent_diff_config_bounds_are_structured() -> None:
    with pytest.raises(ArgumentError, match=r"\[1, 100000\]") as error:
        AgentDiffViewConfig(max_hunks=0)
    assert error.value.context.get("minimum") == 1
    with pytest.raises(ValueError, match=r"\[1, 100000\]"):
        AgentDiffViewConfig(max_hunks=True)  # type: ignore[arg-type]


def test_agent_diff_model_and_view_type_boundaries_are_structured() -> None:
    with pytest.raises(ArgumentError, match="typed"):
        AgentDiffModel("not-a-config")  # type: ignore[arg-type]
    with pytest.raises(ArgumentError, match="typed"):
        AgentDiffView(WidgetConfig("dv"), "not-a-model")  # type: ignore[arg-type]
    view = AgentDiffView(WidgetConfig("dv"), AgentDiffModel())
    with pytest.raises(ArgumentError, match="mode"):
        view.set_mode("inline")  # type: ignore[arg-type]
    with pytest.raises(ArgumentError, match="integer"):
        view.select_hunk("0")  # type: ignore[arg-type]


def test_agent_diff_load_unified_identity_bounds_are_structured() -> None:
    model = AgentDiffModel()
    source = "--- a\n+++ b\n@@ -1 +1 @@\n-old\n+new\n"
    for argument in ("source", "diff_id", "trace_id"):
        values: dict[str, object] = {
            "source": source,
            "diff_id": "d",
            "trace_id": "t",
        }
        values[argument] = 7
        with pytest.raises(TypeError, match="strings") as error:
            model.load_unified(
                values["source"],  # type: ignore[arg-type]
                values["diff_id"],  # type: ignore[arg-type]
                values["trace_id"],  # type: ignore[arg-type]
            )
        assert error.value.context.get("parameter") == argument
    with pytest.raises(ValueError, match="one-line"):
        model.load_unified(source, "", "t")
    with pytest.raises(ValueError, match="one-line"):
        model.load_unified(source, "d\n", "t")
    with pytest.raises(ArgumentError, match="4096"):
        model.load_unified(source, "x" * 4097, "t")
    assert model.total_hunks == 0


def test_agent_diff_observers_must_be_callable() -> None:
    model = AgentDiffModel()
    with pytest.raises(ArgumentError, match="callable"):
        model.add_observer("not-callable")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# text_input.py
# ---------------------------------------------------------------------------


def test_text_input_argument_boundaries_are_structured() -> None:
    with pytest.raises(TypeError, match="WidgetConfig"):
        TextInput("not-a-config")  # type: ignore[arg-type]
    widget = TextInput(WidgetConfig("ti"))
    with pytest.raises(ArgumentError, match="TextInputMode"):
        widget.set_mode("controlled")  # type: ignore[arg-type]
    with pytest.raises(ArgumentError, match="GraphemeIndex") as error:
        widget.set_cursor("0")  # type: ignore[arg-type]
    assert error.value.context.get("parameter") == "cursor"
    with pytest.raises(ArgumentError, match="boolean"):
        widget.set_cursor(GraphemeIndex(), "yes")  # type: ignore[arg-type]
    with pytest.raises(ArgumentError, match="string"):
        widget.insert(7)  # type: ignore[arg-type]
    with pytest.raises(ArgumentError, match="integer"):
        widget.move_cursor("1")  # type: ignore[arg-type]
    with pytest.raises(ArgumentError, match="boolean"):
        widget.move_cursor(1, "yes")  # type: ignore[arg-type]
    with pytest.raises(ArgumentError, match="Sensitivity"):
        widget.declare_value_persistence("public")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# agent_tool_inspector.py
# ---------------------------------------------------------------------------


def test_agent_tool_inspector_boundaries_are_structured() -> None:
    with pytest.raises(ArgumentError, match=r"\[1, 100000\]") as error:
        AgentToolInspectorConfig(capacity=0)
    assert error.value.context.get("parameter") == "capacity"
    with pytest.raises(ValueError, match=r"\[1, 100000\]"):
        AgentToolInspectorConfig(capacity=True)  # type: ignore[arg-type]
    with pytest.raises(ArgumentError, match="typed"):
        AgentToolInspectorModel("not-a-config")  # type: ignore[arg-type]
    with pytest.raises(ArgumentError, match="typed model"):
        AgentToolInspectorStream("not-a-model")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# agent_approval.py
# ---------------------------------------------------------------------------


def test_approval_preview_boundaries_are_structured() -> None:
    with pytest.raises(ArgumentError, match="kind"):
        ApprovalPreview("text", "title", "content")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="bounded text"):
        ApprovalPreview(ApprovalPreviewKind.TEXT, "title", "")
    with pytest.raises(ValueError, match="bounded text"):
        ApprovalPreview(ApprovalPreviewKind.TEXT, "title", "a\0b")
    with pytest.raises(ArgumentError, match="valid Unicode"):
        ApprovalPreview(ApprovalPreviewKind.TEXT, "title", "\ud800")
    with pytest.raises(TypeError, match="WidgetConfig"):
        AgentApproval("not-a-config")  # type: ignore[arg-type]


class InvalidPreviewService(ApprovalPreviewService):
    """Resolve to a non-``ApprovalPreview`` value (hostile resolver seam)."""

    def resolve(self, canonical_reference: str) -> ApprovalPreview | None:
        return object()  # type: ignore[return-value]


@dataclass(slots=True)
class _ApprovalHarness:
    queue: RuntimeQueue
    tree: WidgetTree
    approvals: ApprovalRegistry
    approval: AgentApproval
    diagnostics: list[str]

    def drain(self) -> None:
        for _pass in range(10):
            self.queue.drain()


def _mount_with_previews(
    previews: ApprovalPreviewService, diagnostics: list[str]
) -> Iterator[_ApprovalHarness]:
    queue = RuntimeQueue()
    clock = VirtualClock()
    scheduler = Scheduler(clock, queue)
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    emitter = EventEmitter(next_sequence, clock, "p8-approval-test")
    commands = CommandRegistry(emitter)
    focus = FocusManager(emitter)
    router = EventRouter(emitter, commands)
    router.set_focus_manager(focus)
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            scheduler=scheduler,
            command_registry=commands,
            focus_manager=focus,
            router=router,
            diagnostic_sink=diagnostics.append,
        )
    )
    approvals = ApprovalRegistry(
        "avui://app/test",
        scheduler,
        emitter,
        trusted=True,
        remembered_allowed=True,
        remembered_policy=RememberedPolicyRegistry(
            trusted=True, wall_time_ms=lambda: clock.now_ms
        ),
    )
    tree.attach_approval_services(approvals, previews)
    approval = AgentApproval(WidgetConfig("approval"))
    base = Stack(WidgetConfig("base"))
    base.add_child(Button(WidgetConfig("invoke")))
    base.add_child(approval)
    tree.mount_root(base)
    queue.drain()
    focus.push_scope(ScopeConfig("main", base, base.children[0]), "test-view")
    harness = _ApprovalHarness(queue, tree, approvals, approval, diagnostics)
    try:
        yield harness
    finally:
        try:
            tree.shutdown_unmount_all()
        finally:
            approvals.close()


def test_hostile_preview_resolver_is_contained_with_bounded_diagnostics() -> None:
    diagnostics: list[str] = []
    harness_iterator = _mount_with_previews(InvalidPreviewService(), diagnostics)
    harness = next(harness_iterator)
    try:
        harness.approvals.create(
            ApprovalRequest(
                "write",
                "filesystem.write",
                "write-file",
                "avui://app/test/view/main/widget/editor",
                {"path": "/workspace/readme.md"},
                ApprovalOrigin(
                    ApprovalOriginKind.EXTERNAL,
                    "review-agent",
                    "1.2",
                    "stdio",
                    "mcp",
                    "local-process",
                ),
                ApprovalRisk.HIGH,
                "trace-write",
                "Overwrite a workspace file",
                preview_ref="avui://app/test/view/main/widget/proposal",
                data_leaving=False,
            )
        )
        harness.drain()
        record = harness.approvals.find("write")
        assert record is not None and record.state is ApprovalState.PRESENTED
        assert (
            harness.approval.preview_text
            == "Preview unavailable: resolver rejected the referenced proposal."
        )
        assert any(
            message.startswith("approval preview resolution failed: ")
            for message in diagnostics
        )
    finally:
        try:
            harness.tree.shutdown_unmount_all()
        finally:
            harness.approvals.close()
