"""Common widget, tree, and presentation truth tables (AVUI-WID-001...010).

Public state stays on orthogonal dimension enums (AVUI-STA-001).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import cast

import pytest

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.core import Availability, Lifecycle, Point, Rect, Size, Visibility
from avui.layout import (
    BoxModel,
    EdgeSizes,
    LayoutContext,
    LayoutEngine,
    LayoutEngineConfig,
    StackLayout,
)
from avui.render import (
    Canvas,
    FramePipeline,
    PaintError,
    Painter,
    PainterMode,
    RunOp,
)
from avui.runtime import (
    Event,
    Lane,
    Message,
    PostResult,
    RuntimeQueue,
    Scheduler,
    VirtualClock,
    lane_capacity,
)
from avui.tags import Provenance, Tag, TagError, TagErrorReason, TagIndex
from avui.widget import (
    DEGRADED_MARKER,
    DENIED_MARKER,
    EMPTY_PLACEHOLDER,
    ERROR_MARKER,
    LOADING_PLACEHOLDER,
    STALE_MARKER,
    UNAVAILABLE_MARKER,
    WIDGET_HOOK_RECOVERY_MS,
    DataWidget,
    DuplicateIdError,
    Freshness,
    InvalidationClass,
    PersistenceField,
    Property,
    PropertyDeclaration,
    PresentationState,
    Sensitivity,
    Widget,
    WidgetConfig,
    WidgetError,
    WidgetTree,
    WidgetTreeConfig,
    presentation_for_freshness,
)
from avui.widget.property import JsonValue


class RecordingWidget(Widget):
    def __init__(
        self,
        identifier: str,
        log: list[str],
        type_name: str = "Label",
        *,
        focusable: bool = False,
        provenance: Provenance = Provenance.CODE,
        source_location: str = "",
    ) -> None:
        super().__init__(
            WidgetConfig(
                identifier,
                id_provenance=provenance,
                type_name=type_name,
                focusable=focusable,
                source_location=source_location,
            )
        )
        self.log = log

    def _record(self, name: str) -> None:
        self.log.append(f"{name}:{self.identifier}")

    def on_create(self) -> None:
        self._record("create")

    def on_mount(self) -> None:
        self._record("mount")

    def on_ready(self) -> None:
        self._record("ready")

    def on_show(self) -> None:
        self._record("show")

    def on_hide(self) -> None:
        self._record("hide")

    def on_suspend(self) -> None:
        self._record("suspend")

    def on_resume(self) -> None:
        self._record("resume")

    def on_unmount(self) -> None:
        self._record("unmount")

    def on_dispose(self) -> None:
        self._record("dispose")


class StackWidget(Widget):
    def __init__(self, identifier: str) -> None:
        super().__init__(WidgetConfig(identifier, type_name="View"))
        self.policy = StackLayout()

    def on_measure(self, context: LayoutContext, available: Size) -> Size:
        return self.policy.measure(context, self.layout_node(), available)

    def on_arrange(self, context: LayoutContext, content: Rect) -> None:
        self.policy.arrange(context, self.layout_node(), self.arranged_rect)


class TextWidget(RecordingWidget):
    def __init__(self, identifier: str, text: str, log: list[str]) -> None:
        super().__init__(identifier, log)
        self.text = text

    def on_measure(self, context: LayoutContext, available: Size) -> Size:
        return Size(min(len(self.text), available.width), min(1, available.height))

    def on_paint(self, painter: Painter) -> None:
        painter.write_text(self.content_rect.origin, self.text, self.resolved_style())


class FootprintWidget(Widget):
    def __init__(
        self,
        identifier: str,
        glyph: str,
        points: tuple[Point, ...],
    ) -> None:
        super().__init__(WidgetConfig(identifier, type_name="Footprint"))
        self.glyph = glyph
        self.points = points

    def on_paint(self, painter: Painter) -> None:
        for point in self.points:
            painter.put(point, self.glyph, 1)


class DerivedTagWidget(Widget):
    def __init__(self, identifier: str) -> None:
        super().__init__(WidgetConfig(identifier, type_name="View"))
        self.load = Property(
            self.properties,
            "load",
            PropertyDeclaration(int, 0),
        )
        self.unrelated = Property(
            self.properties,
            "unrelated",
            PropertyDeclaration(int, 0),
        )
        self.register_derived_tag(
            "health:hot",
            Provenance.CODE,
            ("load",),
            self._derive_hot,
        )

    @staticmethod
    def _derive_hot(values: dict[str, JsonValue]) -> bool:
        load = cast(int, values["load"])
        if load == 99:
            raise RuntimeError("derivation failed")
        return load >= 80


class TextDataWidget(DataWidget):
    def __init__(self, identifier: str, text: str, *, focusable: bool = False) -> None:
        super().__init__(
            WidgetConfig(
                identifier,
                type_name="ListView",
                style_role="list",
                focusable=focusable,
            )
        )
        self.text = text
        self.entered: list[PresentationState] = []

    def on_measure(self, context: LayoutContext, available: Size) -> Size:
        return Size(min(len(self.text), available.width), min(1, available.height))

    def paint_content(self, painter: Painter) -> None:
        painter.write_text(self.content_rect.origin, self.text, self.resolved_style())

    def on_enter_presentation_state(self, state: PresentationState) -> None:
        self.entered.append(state)


def tree(
    queue: RuntimeQueue,
    *,
    tag_index: TagIndex | None = None,
    address_prefix: str = "avui://app/avui/view/main/widget/",
    event_factory: Callable[[str, JsonValue, str], Event] | None = None,
    event_sink: Callable[[Event], None] | None = None,
    focused_widget: Callable[[], Widget | None] | None = None,
    focus_reevaluate: Callable[[str], None] | None = None,
    router_roots_sink: Callable[[tuple[Widget, ...]], None] | None = None,
) -> WidgetTree:
    return WidgetTree(
        WidgetTreeConfig(
            queue,
            tag_index=tag_index,
            address_prefix=address_prefix,
            event_factory=event_factory,
            event_sink=event_sink,
            focused_widget=focused_widget,
            focus_reevaluate=focus_reevaluate,
            router_roots_sink=router_roots_sink,
        )
    )


def paint_row0(widget: Widget, width: int = 40, height: int = 3) -> str:
    widget.measure(Size(width, height))
    widget.arrange(Rect.from_xywh(0, 0, width, height))
    canvas = Canvas(Size(width, height))
    widget.paint(Painter(canvas, canvas.bounds))
    return "".join(canvas.cell(Point(x, 0)).grapheme for x in range(width)).rstrip()


def test_lifecycle_runs_all_hooks_in_exact_queue_order() -> None:
    queue = RuntimeQueue()
    log: list[str] = []
    owner = tree(queue)
    widget = owner.mount_root(RecordingWidget("root", log, "View"))
    assert widget.lifecycle is Lifecycle.MOUNTED
    assert log == ["create:root"]

    queue.drain()
    assert log == ["create:root", "mount:root", "show:root"]
    owner.note_frame_committed()
    queue.drain()
    owner.note_frame_committed()
    queue.drain()
    assert log.count("ready:root") == 1

    widget.set_visibility(Visibility.HIDDEN)
    queue.drain()
    widget.set_visibility(Visibility.VISIBLE)
    queue.drain()
    owner.suspend_all()
    queue.drain()
    owner.resume_all()
    queue.drain()

    detached = owner.unmount("root")
    assert detached is widget and widget.lifecycle.value == "DISPOSING"
    assert widget.widget_scope is not None
    queue.drain()
    assert widget.widget_scope.cancel_requested
    assert owner.dispose(widget)
    assert widget.lifecycle.value == "DISPOSED"
    assert widget.widget_scope is None
    assert log == [
        "create:root",
        "mount:root",
        "show:root",
        "ready:root",
        "hide:root",
        "show:root",
        "suspend:root",
        "resume:root",
        "unmount:root",
        "dispose:root",
    ]


def test_subtree_hooks_are_preorder_and_large_batches_are_lossless() -> None:
    queue = RuntimeQueue()
    log: list[str] = []
    owner = tree(queue)
    root = StackWidget("root")
    for index in range(600):
        root.add_child(RecordingWidget(f"child-{index}", log))
    owner.mount_root(root)
    assert queue.depth(Lane.INTERNAL) <= 1
    queue.drain(4096)
    assert sum(item.startswith("mount:") for item in log) == 600
    assert sum(item.startswith("show:") for item in log) == 600
    assert all(widget.dropped_hooks == 0 for widget in owner.preorder())


def test_rejected_hook_batch_recovers_without_dropping_hooks() -> None:
    queue = RuntimeQueue()
    clock = VirtualClock()
    scheduler = Scheduler(clock, queue)
    owner = WidgetTree(WidgetTreeConfig(queue, scheduler=scheduler))
    for _index in range(lane_capacity(Lane.INTERNAL)):
        assert queue.post(Message(Lane.INTERNAL, lambda: None)) is PostResult.ACCEPTED

    log: list[str] = []
    mounted = owner.mount_root(RecordingWidget("root", log))
    assert owner.hook_queue_rejected == 1
    assert log == ["create:root"]

    while queue.depth(Lane.INTERNAL):
        queue.drain(4096)
    clock.advance_ms(WIDGET_HOOK_RECOVERY_MS)
    assert scheduler.run_due() == 1
    queue.drain(4096)

    assert log == ["create:root", "mount:root", "show:root"]
    assert owner.hook_batches_recovered == 1
    assert mounted.dropped_hooks == 0


def test_mount_validation_duplicate_ids_and_construction_failure_are_atomic() -> None:
    queue = RuntimeQueue()
    log: list[str] = []
    owner = tree(queue)
    owner.mount_root(RecordingWidget("dup", log))
    with pytest.raises(DuplicateIdError) as duplicate:
        owner.mount_root(
            RecordingWidget("dup", log, provenance=Provenance.CONFIG)
        )
    assert duplicate.value.duplicate_id == "dup"
    assert duplicate.value.existing_provenance is Provenance.CODE
    assert duplicate.value.incoming_provenance is Provenance.CONFIG
    assert owner.mounted_count == 1

    incoming = StackWidget("incoming")
    incoming.add_child(RecordingWidget("same", log))
    incoming.add_child(RecordingWidget("same", log))
    with pytest.raises(DuplicateIdError):
        owner.mount_root(incoming)
    assert owner.find("incoming") is None
    assert "create:same" not in log

    class Failing(RecordingWidget):
        def on_create(self) -> None:
            raise RuntimeError("boom")

    failed = Failing(
        "bad", log, "Sparkline", source_location="app.yaml:12:5"
    )
    with pytest.raises(WidgetError, match="Sparkline.*boom.*app.yaml:12:5"):
        owner.mount_root(failed)
    assert failed.lifecycle is Lifecycle.DISPOSED
    assert owner.find("bad") is None

    partial = StackWidget("partial")
    completed = partial.add_child(RecordingWidget("completed", log))
    broken = partial.add_child(
        Failing("broken", log, "Chart", source_location="view.yaml:8")
    )
    with pytest.raises(WidgetError, match="Chart.*boom.*view.yaml:8"):
        owner.mount_root(partial)
    assert all(
        candidate.lifecycle is Lifecycle.DISPOSED
        for candidate in (partial, completed, broken)
    )
    assert "dispose:completed" in log


def test_unmount_remount_dispose_and_queued_hook_gates() -> None:
    queue = RuntimeQueue()
    log: list[str] = []
    owner = tree(queue)
    widget = owner.mount_root(RecordingWidget("root", log))
    detached = owner.unmount("root")
    assert detached is widget
    with pytest.raises(WidgetError):
        owner.mount_root(widget)
    owner.dispose(widget)
    queue.drain()
    assert widget.dropped_hooks == 1
    assert "unmount:root" not in log
    assert log.count("dispose:root") == 1

    loose = RecordingWidget("loose", log)
    assert owner.dispose(loose)
    assert loose.lifecycle is Lifecycle.DISPOSED
    assert "dispose:loose" not in log
    with pytest.raises(WidgetError):
        owner.mount_root(loose)
    assert "create:loose" not in log
    assert not owner.dispose(loose)


def test_subtree_disposal_is_child_first_and_releases_every_scope() -> None:
    queue = RuntimeQueue()
    log: list[str] = []
    owner = tree(queue)
    root = StackWidget("root")
    first = root.add_child(RecordingWidget("first", log))
    second = root.add_child(RecordingWidget("second", log))
    owner.mount_root(root)
    queue.drain()
    assert owner.unmount("root") is root
    queue.drain()
    assert owner.dispose(root)
    assert first.lifecycle is Lifecycle.DISPOSED
    assert second.lifecycle is Lifecycle.DISPOSED
    assert first.widget_scope is None and second.widget_scope is None
    assert log[-2:] == ["dispose:second", "dispose:first"]


def test_throwing_unmount_hook_still_cancels_widget_scope() -> None:
    class HostileUnmount(RecordingWidget):
        def on_unmount(self) -> None:
            super().on_unmount()
            raise RuntimeError("unmount failed")

    queue = RuntimeQueue()
    log: list[str] = []
    owner = tree(queue)
    widget = owner.mount_root(HostileUnmount("root", log))
    queue.drain()
    scope = widget.widget_scope
    assert scope is not None
    assert owner.unmount("root") is widget

    with pytest.raises(RuntimeError, match="unmount failed"):
        queue.drain()
    assert scope.cancel_requested
    owner.dispose(widget)
    assert scope.torn_down


def test_owner_unmount_retains_dependent_overlay_through_queued_cleanup() -> None:
    class HostileOverlay(RecordingWidget):
        def on_unmount(self) -> None:
            super().on_unmount()
            raise RuntimeError("overlay unmount failed")

        def on_dispose(self) -> None:
            super().on_dispose()
            raise RuntimeError("overlay dispose failed")

    queue = RuntimeQueue()
    log: list[str] = []
    tree_owner = tree(queue)
    owner = tree_owner.mount_root(RecordingWidget("owner", log, "View"))
    overlay = HostileOverlay("overlay", log, "Dialog")
    overlay_child = overlay.add_child(RecordingWidget("overlay-child", log))
    tree_owner.mount_owned_overlay_root(owner, overlay)
    overlay_scope = overlay.widget_scope
    child_scope = overlay_child.widget_scope
    assert overlay_scope is not None and child_scope is not None
    queue.drain()
    log.clear()

    assert tree_owner.unmount("owner") is owner
    assert tree_owner.mounted_count == 0
    assert not overlay_scope.cancel_requested

    with pytest.raises(BaseExceptionGroup) as caught:
        queue.drain()
    assert len(caught.value.exceptions) == 2
    assert log == [
        "unmount:overlay",
        "unmount:overlay-child",
        "dispose:overlay-child",
        "dispose:overlay",
    ]
    assert overlay_scope.cancel_requested and overlay_scope.torn_down
    assert child_scope.cancel_requested and child_scope.torn_down

    queue.drain()
    assert log[-1] == "unmount:owner"
    tree_owner.dispose(owner)
    assert log[-1] == "dispose:owner"


def test_owner_unmount_closes_dependent_overlays_topmost_first() -> None:
    queue = RuntimeQueue()
    log: list[str] = []
    tree_owner = tree(queue)
    owner = tree_owner.mount_root(RecordingWidget("owner", log, "View"))
    tree_owner.mount_owned_overlay_root(
        owner, RecordingWidget("lower", log, "Dialog")
    )
    tree_owner.mount_owned_overlay_root(
        owner, RecordingWidget("upper", log, "Dialog")
    )
    queue.drain()
    log.clear()

    assert tree_owner.unmount("owner") is owner
    queue.drain()
    assert log == [
        "unmount:upper",
        "dispose:upper",
        "unmount:lower",
        "dispose:lower",
        "unmount:owner",
    ]
    tree_owner.dispose(owner)


def test_shutdown_drains_accepted_overlay_cleanup_after_internal_queue_discard() -> None:
    class HostileOverlay(RecordingWidget):
        def on_unmount(self) -> None:
            super().on_unmount()
            raise RuntimeError("overlay unmount failed")

        def on_dispose(self) -> None:
            super().on_dispose()
            raise RuntimeError("overlay dispose failed")

    queue = RuntimeQueue()
    log: list[str] = []
    tree_owner = tree(queue)
    owner = tree_owner.mount_root(RecordingWidget("owner", log, "View"))
    overlay = HostileOverlay("overlay", log, "Dialog")
    overlay.add_child(RecordingWidget("overlay-child", log))
    tree_owner.mount_owned_overlay_root(owner, overlay)
    queue.drain()
    log.clear()

    assert tree_owner.unmount("owner") is owner
    queue.set_shutdown_admission(True)
    assert queue.discard_non_lifecycle() == 2

    with pytest.raises(BaseExceptionGroup) as caught:
        tree_owner.shutdown_unmount_all()
    assert len(caught.value.exceptions) == 2
    assert log == [
        "unmount:overlay",
        "unmount:overlay-child",
        "dispose:overlay-child",
        "dispose:overlay",
        "unmount:owner",
    ]
    tree_owner.dispose(owner)
    assert log[-1] == "dispose:owner"
    tree_owner.shutdown_unmount_all()


def test_shutdown_drains_recovery_pending_overlay_cleanup_and_cancels_retry() -> None:
    queue = RuntimeQueue()
    clock = VirtualClock()
    scheduler = Scheduler(clock, queue)
    tree_owner = WidgetTree(WidgetTreeConfig(queue, scheduler=scheduler))
    log: list[str] = []
    owner = tree_owner.mount_root(RecordingWidget("owner", log, "View"))
    tree_owner.mount_owned_overlay_root(
        owner, RecordingWidget("overlay", log, "Dialog")
    )
    queue.drain()
    log.clear()
    for _index in range(lane_capacity(Lane.INTERNAL)):
        assert queue.post(Message(Lane.INTERNAL, lambda: None)) is PostResult.ACCEPTED

    assert tree_owner.unmount("owner") is owner
    assert scheduler.pending_count == 1
    queue.set_shutdown_admission(True)
    assert queue.discard_non_lifecycle() == lane_capacity(Lane.INTERNAL)

    tree_owner.shutdown_unmount_all()
    assert scheduler.pending_count == 0
    assert log == ["unmount:overlay", "dispose:overlay", "unmount:owner"]
    tree_owner.dispose(owner)


def test_shutdown_admission_drops_rejected_overlay_cleanup_without_retry() -> None:
    queue = RuntimeQueue()
    clock = VirtualClock()
    scheduler = Scheduler(clock, queue)
    tree_owner = WidgetTree(WidgetTreeConfig(queue, scheduler=scheduler))
    log: list[str] = []
    owner = tree_owner.mount_root(RecordingWidget("owner", log, "View"))
    overlay = tree_owner.mount_owned_overlay_root(
        owner, RecordingWidget("overlay", log, "Dialog")
    )
    queue.drain()
    overlay_scope = overlay.widget_scope
    assert overlay_scope is not None
    log.clear()
    queue.set_shutdown_admission(True)

    assert tree_owner.unmount("owner") is owner
    assert scheduler.pending_count == 0
    assert log == ["dispose:overlay"]
    assert overlay.lifecycle is Lifecycle.DISPOSED
    assert overlay_scope.cancel_requested and overlay_scope.torn_down
    tree_owner.dispose(owner)


def test_recovery_backlog_overflow_finalizes_retired_overlay_immediately() -> None:
    queue = RuntimeQueue()
    clock = VirtualClock()
    scheduler = Scheduler(clock, queue)
    tree_owner = WidgetTree(WidgetTreeConfig(queue, scheduler=scheduler))
    for _index in range(lane_capacity(Lane.INTERNAL)):
        assert queue.post(Message(Lane.INTERNAL, lambda: None)) is PostResult.ACCEPTED

    log: list[str] = []
    for index in range(512):
        tree_owner.mount_root(RecordingWidget(f"pending-{index}", log))
    owner = tree_owner.mount_root(RecordingWidget("owner", log, "View"))
    overlay = tree_owner.mount_owned_overlay_root(
        owner, RecordingWidget("overlay", log, "Dialog")
    )
    overlay_scope = overlay.widget_scope
    assert overlay_scope is not None
    log.clear()

    assert tree_owner.unmount("owner") is owner
    assert log == ["dispose:overlay"]
    assert overlay.lifecycle is Lifecycle.DISPOSED
    assert overlay_scope.cancel_requested and overlay_scope.torn_down
    assert scheduler.pending_count == 1

    queue.set_shutdown_admission(True)
    assert queue.discard_non_lifecycle() == lane_capacity(Lane.INTERNAL)
    tree_owner.shutdown_unmount_all()
    assert scheduler.pending_count == 0
    tree_owner.dispose(owner)


def test_framework_owned_retirement_finalizes_when_hook_queue_is_full() -> None:
    queue = RuntimeQueue()
    tree_owner = WidgetTree(WidgetTreeConfig(queue))
    log: list[str] = []
    owner = RecordingWidget("owner", log, "View")
    retired = owner.add_child(RecordingWidget("retired", log))
    tree_owner.mount_root(owner)
    queue.drain()
    retired_scope = retired.widget_scope
    assert retired_scope is not None
    log.clear()
    for _index in range(lane_capacity(Lane.INTERNAL)):
        assert queue.post(Message(Lane.INTERNAL, lambda: None)) is PostResult.ACCEPTED

    assert tree_owner._retire_framework_owned("retired")
    assert tree_owner.find("retired") is None
    assert retired.lifecycle is Lifecycle.DISPOSED
    assert retired_scope.cancel_requested and retired_scope.torn_down
    assert log == ["dispose:retired"]

    queue.set_shutdown_admission(True)
    assert queue.discard_non_lifecycle() == lane_capacity(Lane.INTERNAL)
    tree_owner.shutdown_unmount_all()
    assert owner.lifecycle is Lifecycle.DISPOSED


def test_shutdown_unmounts_and_disposes_every_widget_before_scope_teardown() -> None:
    class HostileCleanup(RecordingWidget):
        def on_unmount(self) -> None:
            super().on_unmount()
            raise RuntimeError("unmount failed")

        def on_dispose(self) -> None:
            super().on_dispose()
            raise RuntimeError("dispose failed")

    queue = RuntimeQueue()
    log: list[str] = []
    owner = tree(queue)
    root = HostileCleanup("root", log, "View")
    child = root.add_child(RecordingWidget("child", log))
    owner.mount_root(root)
    queue.drain()
    root_scope = root.widget_scope
    child_scope = child.widget_scope
    assert root_scope is not None and child_scope is not None
    log.clear()
    queue.set_shutdown_admission(True)

    with pytest.raises(BaseExceptionGroup) as caught:
        owner.shutdown_unmount_all()

    assert len(caught.value.exceptions) == 2
    assert log == [
        "unmount:root",
        "unmount:child",
        "dispose:child",
        "dispose:root",
    ]
    assert owner.mounted_count == 0
    assert owner.roots == ()
    assert root_scope.cancel_requested and root_scope.torn_down
    assert child_scope.cancel_requested and child_scope.torn_down
    owner.shutdown_unmount_all()


# Covers AVUI-REN-001: reparenting is an explicit operation that
# keeps the mounted tree rooted, acyclic, and single-parented.
def test_reparent_preserves_lifecycle_indexes_paths_visibility_and_order() -> None:
    queue = RuntimeQueue()
    tags = TagIndex()
    log: list[str] = []
    owner = tree(queue, tag_index=tags)
    root = StackWidget("root")
    root.add_child(RecordingWidget("a", log))
    child = root.add_child(RecordingWidget("b", log))
    owner.mount_root(root)
    queue.drain()
    assert child.structural_path() == "root/child[1]"
    assert tags.find("b") is child

    assert owner.reparent(child, None)
    assert child.parent is None
    assert child.lifecycle is Lifecycle.MOUNTED
    assert child.structural_path() == "b"
    assert owner.roots == (root, child)
    assert tags.find("b") is child
    assert owner.reparent(child, root)
    assert tuple(widget.identifier for widget in owner.roots) == ("root",)
    assert not owner.reparent(child, root)
    with pytest.raises(WidgetError):
        owner.reparent(root, child)

    view_address = child.address
    overlay = owner.mount_overlay_root(RecordingWidget("palette", log))
    assert overlay.address == "avui://app/avui/overlay/palette/widget/palette"
    assert owner.reparent(child, overlay)
    assert child.address == view_address
    assert owner.reparent(child, root)
    assert child.address == view_address
    with pytest.raises(WidgetError, match="overlay-owned subtree"):
        owner.reparent(overlay, root)

    root.set_visibility(Visibility.HIDDEN)
    queue.drain()
    assert log[-2:] == ["hide:a", "hide:b"]
    owner.reparent(child, None)
    queue.drain()
    assert log[-1] == "show:b"


def test_tags_state_interactions_inspection_persistence_and_address() -> None:
    queue = RuntimeQueue()
    tags = TagIndex()
    owner = tree(
        queue,
        tag_index=tags,
        address_prefix="avui://app/myapp/view/main/widget/",
    )
    widget = owner.mount_root(
        RecordingWidget("title space", [], "Label", focusable=True)
    )
    assert widget.assign_tag(Tag.parse("User.Item"), Provenance.CONFIG)
    assert not widget.assign_tag(Tag.parse("user.item"), Provenance.CONFIG)
    assert tags.tag_cardinality("user.item") == 1
    assert widget.unassign_tag("user.item", Provenance.CONFIG)
    assert tags.tag_cardinality("user.item") == 0

    widget.declare_interaction_dimension("press", ("idle", "pressed"), "idle")
    assert widget.set_interaction("press", "pressed")
    assert widget.pseudo_state("pressed")
    assert not widget.set_interaction("press", "pressed")
    with pytest.raises(WidgetError):
        widget.set_interaction("press", "exploded")
    with pytest.raises(WidgetError):
        widget.set_interaction("unknown", "x")

    widget.declare_persistence_field(
        PersistenceField(
            "text", "string", "", Sensitivity.PUBLIC, "v1: unchanged"
        )
    )
    with pytest.raises(WidgetError):
        widget.declare_persistence_field(PersistenceField("text", "string", ""))
    inspected = widget.inspect()
    assert inspected == widget.inspect()
    assert inspected["id"] == "title space"
    assert inspected["style_role"] == "label"
    assert inspected["interaction"] == {"press": "pressed"}
    assert inspected["persistence_fields"] == [
        {
            "key": "text",
            "type": "string",
            "default": "",
            "sensitivity": "public",
            "migration": "v1: unchanged",
        }
    ]
    assert tuple(item.value for item in Sensitivity) == (
        "public",
        "internal",
        "sensitive",
        "secret",
    )
    assert widget.address == "avui://app/myapp/view/main/widget/title%20space"


# Covers AVUI-TAG-006: registered named derivations over declared property
# dependencies, read-only, recomputed only on dependency invalidation.
def test_derived_tags_follow_only_declared_dependencies_and_are_read_only() -> None:
    queue = RuntimeQueue()
    tags = TagIndex()
    owner = tree(queue, tag_index=tags)
    widget = cast(DerivedTagWidget, owner.mount_root(DerivedTagWidget("health")))
    hot = Tag.parse("health:hot")

    assert widget.is_derived_tag(hot)
    assert tags.tag_cardinality(hot.text) == 0
    assert widget.inspect()["derived_tags"] == [
        {
            "tag": "health:hot",
            "provenance": "code",
            "dependencies": ["load"],
            "active": False,
            "evaluations": 1,
            "failures": 0,
            "last_error": "",
        }
    ]
    with pytest.raises(WidgetError, match="duplicate derivation"):
        widget.register_derived_tag(
            hot,
            Provenance.CODE,
            ("load",),
            lambda _values: False,
        )
    with pytest.raises(WidgetError, match="unknown property dependency"):
        widget.register_derived_tag(
            "health:missing",
            Provenance.CODE,
            ("missing",),
            lambda _values: False,
        )
    with pytest.raises(WidgetError, match="at least one property dependency"):
        widget.register_derived_tag(
            "health:empty",
            Provenance.CODE,
            (),
            lambda _values: False,
        )
    with pytest.raises(TypeError, match="must return a boolean"):
        widget.register_derived_tag(
            "health:invalid",
            Provenance.CODE,
            ("load",),
            lambda _values: cast(bool, "yes"),
        )

    initial_generation = tags.generation
    assert widget.unrelated.set(1)
    assert not widget.load.set(0)
    assert widget.inspect()["derived_tags"][0]["evaluations"] == 1
    assert tags.generation == initial_generation

    def fail_observer(_old: int, _new: int) -> None:
        raise RuntimeError("downstream observer failed")

    failing_observer = widget.load.add_observer(fail_observer)
    with pytest.raises(RuntimeError, match="downstream observer failed"):
        widget.load.set(90)
    assert widget.load.get() == 0
    assert widget.inspect()["derived_tags"][0]["evaluations"] == 1
    assert tags.generation == initial_generation
    assert widget.load.remove_observer(failing_observer)

    assert widget.load.set(90)
    assert widget.inspect()["derived_tags"][0]["evaluations"] == 2
    assert widget.inspect()["derived_tags"][0]["active"] is True
    assert tags.tag_cardinality(hot.text) == 1
    active_generation = tags.generation

    assert widget.load.set(95)
    assert widget.inspect()["derived_tags"][0]["evaluations"] == 3
    assert tags.generation == active_generation

    assert widget.load.set(99)
    assert widget.inspect()["derived_tags"][0]["evaluations"] == 4
    assert widget.inspect()["derived_tags"][0]["failures"] == 1
    assert (
        widget.inspect()["derived_tags"][0]["last_error"]
        == "derived-tag.derivation-failed"
    )
    assert widget.inspect()["derived_tags"][0]["active"] is False
    assert tags.tag_cardinality(hot.text) == 0

    assert widget.load.set(90)
    assert widget.inspect()["derived_tags"][0]["evaluations"] == 5
    assert widget.inspect()["derived_tags"][0]["failures"] == 1
    assert widget.inspect()["derived_tags"][0]["last_error"] == ""
    assert widget.inspect()["derived_tags"][0]["active"] is True
    assert tags.tag_cardinality(hot.text) == 1

    with pytest.raises(TagError) as assignment:
        widget.assign_tag(hot, Provenance.PLUGIN)
    assert assignment.value.reason is TagErrorReason.DERIVED_TAG_READ_ONLY
    with pytest.raises(TagError) as removal:
        widget.unassign_tag(hot, Provenance.CODE)
    assert removal.value.reason is TagErrorReason.DERIVED_TAG_READ_ONLY

    assert widget.load.set(10)
    assert widget.inspect()["derived_tags"][0]["evaluations"] == 6
    assert widget.inspect()["derived_tags"][0]["active"] is False
    assert tags.tag_cardinality(hot.text) == 0


def test_layout_adapter_measure_arrange_paint_and_collapse() -> None:
    log: list[str] = []
    root = StackWidget("root")
    first = root.add_child(TextWidget("first", "abc", log))
    second = root.add_child(TextWidget("second", "xy", log))
    context = LayoutContext()
    assert root.layout_node().measure(context, Size(10, 4)) == Size(10, 2)
    root.layout_node().arrange(context, Rect.from_xywh(0, 0, 10, 4))
    assert first.arranged_rect == Rect.from_xywh(0, 0, 10, 1)
    assert second.arranged_rect == Rect.from_xywh(0, 1, 10, 1)
    assert paint_row0(root, 10, 4) == "abc"

    first.arrange(Rect.from_xywh(0, 0, 1, 1))
    assert not first.collapsed
    first.set_box_model(BoxModel(border=EdgeSizes.uniform(1)))
    first.arrange(Rect.from_xywh(0, 0, 1, 1))
    assert first.collapsed
    assert first.inspect()["too_small"] is True


def test_typed_widget_events_are_stamped_by_the_configured_factory() -> None:
    queue = RuntimeQueue()
    emitted: list[Event] = []

    def factory(type: str, payload: JsonValue, address: str) -> Event:
        return Event(type, seq=7, ts_ms=11, source="widget", target=address, payload=payload)

    owner = tree(queue, event_factory=factory, event_sink=emitted.append)
    widget = owner.mount_root(Widget(WidgetConfig("button", type_name="Button")))
    assert widget.emit_event("widget.activated", {"source": "keyboard"})
    assert emitted[0].seq == 7
    assert emitted[0].target == widget.address
    detached = owner.unmount("button")
    assert detached is widget
    assert not widget.emit_event("widget.activated")
    assert widget.dropped_events == 1


def test_presentation_markers_projections_freshness_and_focus_containment() -> None:
    expected = {
        PresentationState.EMPTY: EMPTY_PLACEHOLDER,
        PresentationState.LOADING: LOADING_PLACEHOLDER,
        PresentationState.STALE: STALE_MARKER,
        PresentationState.DEGRADED: DEGRADED_MARKER,
        PresentationState.ERROR: ERROR_MARKER,
        PresentationState.UNAVAILABLE: UNAVAILABLE_MARKER,
        PresentationState.PERMISSION_DENIED: DENIED_MARKER,
    }
    assert paint_row0(TextDataWidget("normal", "rows")) == "rows"
    rendered: set[str] = set()
    for state, marker in expected.items():
        widget = TextDataWidget(state.value, "rows")
        widget.set_presentation_state(state)
        assert widget.presentation.placeholder_text() == marker
        rendered.add(paint_row0(widget))
    assert rendered == set(expected.values())

    widget = TextDataWidget("data", "rows", focusable=True)
    transitions: list[tuple[PresentationState, PresentationState]] = []
    widget.presentation.on_transition = lambda old, new: transitions.append((old, new))
    assert widget.set_presentation_state(PresentationState.LOADING)
    assert widget.availability is Availability.LOADING
    assert widget.pseudo_state("loading")
    assert widget.set_presentation_state(PresentationState.STALE)
    assert widget.availability.value == "AVAILABLE" and widget.stale
    assert widget.set_presentation_state(PresentationState.ERROR, "timeout")
    assert paint_row0(widget) == "(error) timeout"
    assert widget.availability.value == "ERROR" and not widget.stale
    assert not widget.set_presentation_state(PresentationState.ERROR, "timeout")
    assert widget.focusable
    assert widget.inspect()["presentation_state"] == "error"
    assert widget.inspect()["presentation_message"] == "timeout"
    assert len(transitions) == 3

    assert presentation_for_freshness(Freshness.GOOD) is PresentationState.NORMAL
    assert presentation_for_freshness(Freshness.STALE) is PresentationState.STALE
    assert (
        presentation_for_freshness(Freshness.DEGRADED)
        is PresentationState.DEGRADED
    )
    assert presentation_for_freshness(Freshness.ERROR) is PresentationState.ERROR
    assert widget.apply_freshness(Freshness.DEGRADED)
    assert paint_row0(widget) == DEGRADED_MARKER


def test_tree_focus_and_router_service_seams_track_state_and_overlay_order() -> None:
    queue = RuntimeQueue()
    focus_reasons: list[str] = []
    router_roots: list[tuple[str, ...]] = []
    focused: Widget | None = None

    def focused_provider() -> Widget | None:
        return focused

    owner = tree(
        queue,
        focused_widget=focused_provider,
        focus_reevaluate=focus_reasons.append,
        router_roots_sink=lambda roots: router_roots.append(
            tuple(widget.identifier for widget in roots)
        ),
    )
    root = owner.mount_root(Widget(WidgetConfig("root", type_name="View")))
    child = owner.mount(
        root, Widget(WidgetConfig("child", type_name="Button", focusable=True))
    )
    focused = child
    overlay = owner.mount_owned_overlay_root(
        child, Widget(WidgetConfig("dialog", type_name="Dialog"))
    )
    assert router_roots[-1] == ("root", "dialog")
    child.set_focusable(False)
    assert focus_reasons[-1] == "focusability-changed"
    assert owner.unmount("child") is child
    assert owner.find(overlay.identifier) is None
    assert focus_reasons[-1] == "widget-unmounted"


def test_close_returns_live_owned_overlays_with_their_owner() -> None:
    queue = RuntimeQueue()
    log: list[str] = []
    owner = tree(queue)
    base = owner.mount_root(RecordingWidget("base", log, "View"))
    overlay = owner.mount_owned_overlay_root(
        base, RecordingWidget("overlay", log, "Dialog")
    )
    queue.drain()

    assert owner.close() == (base, overlay)
    assert base.lifecycle is Lifecycle.DISPOSING
    assert overlay.lifecycle is Lifecycle.DISPOSING
    owner.dispose(overlay)
    owner.dispose(base)
    queue.drain()


def test_tree_drives_real_pipeline_layout_mount_damage_and_unmount() -> None:
    backend = HeadlessBackend(HeadlessConfig(Size(12, 4)))
    backend.initialize()
    clock = VirtualClock()
    pipeline = FramePipeline(backend, clock)
    engine = LayoutEngine(LayoutEngineConfig(min_size=None))
    queue = RuntimeQueue()
    owner = WidgetTree(
        WidgetTreeConfig(
            queue,
            pipeline=pipeline,
            layout_engine=engine,
        )
    )
    root = StackWidget("root")
    child = root.add_child(TextWidget("label", "hello", []))
    owner.mount_root(root)
    metrics = pipeline.render_frame()
    assert metrics is not None and metrics.commit_succeeded
    assert metrics.layout_passes == 2
    assert root.arranged_rect == Rect.from_xywh(0, 0, 12, 4)
    assert child.arranged_rect == Rect.from_xywh(0, 0, 12, 1)
    first_op = backend.recorded_frames[-1].ops[0]
    assert isinstance(first_op, RunOp)
    assert first_op.cells[0].grapheme == "h"

    child.mark_invalidated(InvalidationClass.PAINT)
    assert pipeline.damage_pending
    assert owner.unmount("root") is root
    clock.advance(34)
    assert pipeline.render_frame() is not None
    assert owner.mounted_count == 0


def test_paint_is_bounded_by_margin_widget_and_ancestor_content() -> None:
    parent = FootprintWidget("parent", "p", (Point(0, 2), Point(2, 2)))
    child = parent.add_child(
        FootprintWidget(
            "child",
            "c",
            (
                Point(1, 1),
                Point(2, 1),
                Point(3, 1),
                Point(4, 1),
                Point(5, 1),
            ),
        )
    )
    parent.set_box_model(
        BoxModel(
            margin=EdgeSizes(left=1),
            padding=EdgeSizes(left=1, right=1),
        )
    )
    parent.arrange(Rect.from_xywh(0, 1, 6, 2))
    child.arrange(Rect.from_xywh(1, 1, 5, 1))

    clipped_canvas = Canvas(Size(7, 4))
    clipped = Painter(clipped_canvas, clipped_canvas.bounds)
    parent.paint(clipped)
    assert clipped.dropped_writes == 3
    assert clipped_canvas.cell(Point(0, 1)).grapheme == " "
    assert clipped_canvas.cell(Point(1, 1)).grapheme == " "
    assert clipped_canvas.cell(Point(2, 1)).grapheme == "c"
    assert clipped_canvas.cell(Point(3, 1)).grapheme == "c"
    assert clipped_canvas.cell(Point(4, 1)).grapheme == "c"
    assert clipped_canvas.cell(Point(5, 1)).grapheme == " "
    assert clipped_canvas.cell(Point(2, 2)).grapheme == "p"
    assert parent.inspect()["clips_children"] is True
    assert parent.inspect()["content"] == {
        "x": 2,
        "y": 1,
        "width": 3,
        "height": 2,
    }

    # Overflow can be selected explicitly, but it relaxes only the ancestor
    # content clip. The margin and each widget's own bordered rect remain hard.
    assert parent.set_clips_children(False)
    assert not parent.set_clips_children(False)
    overflow_canvas = Canvas(Size(7, 4))
    overflow = Painter(overflow_canvas, overflow_canvas.bounds)
    parent.paint(overflow)
    assert overflow.dropped_writes == 1
    assert overflow_canvas.cell(Point(1, 1)).grapheme == "c"
    assert overflow_canvas.cell(Point(5, 1)).grapheme == "c"


def test_strict_paint_rejects_ancestor_clip_violation() -> None:
    parent = FootprintWidget("strict-parent", "p", (Point(2, 1),))
    child = parent.add_child(
        FootprintWidget("strict-child", "c", (Point(1, 1),))
    )
    parent.set_box_model(BoxModel(padding=EdgeSizes(left=1)))
    parent.arrange(Rect.from_xywh(1, 1, 4, 2))
    child.arrange(Rect.from_xywh(1, 1, 4, 1))
    canvas = Canvas(Size(7, 4))
    strict = Painter(canvas, canvas.bounds, PainterMode.STRICT)
    with pytest.raises(PaintError, match="outside bounded clip"):
        parent.paint(strict)
