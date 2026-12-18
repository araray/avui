"""Native ProgressBar range, formatting, paint, and animation contracts.

Reduced motion renders progress statically (AVUI-A11Y-006)."""

from __future__ import annotations

import math

import pytest

from avui.core import Point, Rect, Size
from avui.data import TransformRegistry
from avui.render import Canvas, Painter
from avui.runtime import RuntimeQueue, Scheduler, VirtualClock
from avui.widget import PresentationState, PropertyError, WidgetConfig, WidgetTree
from avui.widget import WidgetRegistry, WidgetTreeConfig
from avui.widgets import (
    ProgressBar,
    ProgressClampPolicy,
    ProgressOrientation,
    register_baseline_widgets,
)


def paint_row(bar: ProgressBar, width: int) -> str:
    bar.measure(Size(width, 1))
    bar.arrange(Rect.from_xywh(0, 0, width, 1))
    canvas = Canvas(Size(width, 1))
    bar.paint(Painter(canvas, canvas.bounds))
    return "".join(canvas.cell(Point(x, 0)).grapheme for x in range(width))


def mounted_bar(
    bar: ProgressBar,
    *,
    reduced_motion: bool = False,
    transforms: TransformRegistry | None = None,
) -> tuple[ProgressBar, WidgetTree, RuntimeQueue, VirtualClock, Scheduler]:
    queue = RuntimeQueue()
    clock = VirtualClock()
    scheduler = Scheduler(clock, queue)
    scheduler.set_reduced_motion(reduced_motion)
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            scheduler=scheduler,
            transform_registry=transforms,
        )
    )
    tree.mount_root(bar)
    queue.drain()
    return bar, tree, queue, clock, scheduler


def test_range_clamp_error_policy_and_atomic_reconciliation() -> None:
    bar = ProgressBar(WidgetConfig("progress"))
    assert bar.type_name == "ProgressBar"
    assert bar.style_role == "progressbar"
    assert not bar.focusable and bar.activation_command == ""
    assert bar.clamp_policy is ProgressClampPolicy.CLAMP
    assert bar.orientation is ProgressOrientation.HORIZONTAL
    bar.set_value(120.0)
    assert bar.value == 100.0
    bar.set_value(-5.0)
    assert bar.value == 0.0
    bar.set_value(75.0)
    bar.set_range(50.0, 60.0)
    assert (bar.minimum, bar.maximum, bar.value) == (50.0, 60.0, 60.0)

    bar.set_clamp_policy(ProgressClampPolicy.ERROR)
    with pytest.raises(PropertyError, match="outside"):
        bar.set_value(61.0)
    with pytest.raises(PropertyError, match="min must not exceed max"):
        bar.set_range(70.0, 60.0)
    with pytest.raises(PropertyError, match="current value"):
        bar.set_max(55.0)
    with pytest.raises(PropertyError, match="finite"):
        bar.set_value(math.nan)
    assert (bar.minimum, bar.maximum, bar.value) == (50.0, 60.0, 60.0)


def test_zero_span_renders_empty_track_and_accessible_value() -> None:
    bar = ProgressBar(WidgetConfig("zero"))
    bar.set_range(5.0, 5.0)
    assert bar.value == 5.0
    assert paint_row(bar, 8) == "---5----"
    assert bar.accessible_value_text() == "5 (range 5 to 5)"


def test_registered_formatter_drives_visual_accessible_and_inspection_text() -> None:
    bar = ProgressBar(WidgetConfig("formatted"))
    bar.set_value(25.0)
    bar.set_formatter("percent")
    bar, _tree, _queue, _clock, _scheduler = mounted_bar(
        bar, transforms=TransformRegistry.with_builtins()
    )
    assert bar.formatted_value() == "25%"
    assert bar.accessible_value_text() == "25% (range 0 to 100)"
    assert paint_row(bar, 10) == "##-25%----"
    inspected = bar.inspect()
    assert inspected["accessibility"] == {
        "role": "progressbar",
        "value_text": "25% (range 0 to 100)",
    }
    detail = inspected["progress_bar"]
    assert isinstance(detail, dict)
    assert detail["formatter_error"] is None


def test_unknown_formatter_is_visible_and_never_executes_ad_hoc_code() -> None:
    bar = ProgressBar(WidgetConfig("bad-format"))
    bar.set_formatter("app.not_registered")
    bar, _tree, _queue, _clock, _scheduler = mounted_bar(
        bar, transforms=TransformRegistry.with_builtins()
    )
    assert bar.formatted_value() == "(format error)"
    detail = bar.inspect()["progress_bar"]
    assert isinstance(detail, dict)
    assert "transform.unknown" in detail["formatter_error"]
    assert "format error" in paint_row(bar, 20)


def test_indeterminate_animation_is_queue_driven_and_state_gated() -> None:
    bar = ProgressBar(WidgetConfig("working"))
    bar.set_indeterminate(True)
    bar, tree, queue, clock, scheduler = mounted_bar(bar)
    bar.measure(Size(8, 1))
    bar.arrange(Rect.from_xywh(0, 0, 8, 1))
    assert bar.pseudo_state("indeterminate")
    assert bar.animation_armed and bar.animation_phase == 0
    clock.advance(100)
    assert scheduler.run_due() == 1
    assert bar.animation_phase == 0
    queue.drain()
    assert bar.animation_phase == 1

    bar.set_presentation_state(PresentationState.LOADING)
    assert not bar.animation_armed and scheduler.pending_count == 0
    bar.set_presentation_state(PresentationState.NORMAL)
    assert bar.animation_armed
    tree.suspend_all()
    queue.drain()
    assert not bar.animation_armed
    tree.resume_all()
    queue.drain()
    assert bar.animation_armed
    assert tree.unmount("working") is bar
    queue.drain()
    assert scheduler.pending_count == 0


def test_reduced_motion_is_static_and_data_presentation_replaces_content() -> None:
    bar = ProgressBar(WidgetConfig("still"))
    bar.set_indeterminate(True)
    bar, _tree, _queue, _clock, scheduler = mounted_bar(
        bar, reduced_motion=True
    )
    assert not bar.animation_armed and scheduler.pending_count == 0
    assert paint_row(bar, 12) == "*-working…--"
    assert bar.accessible_value_text() == "working"
    scheduler.set_reduced_motion(False)
    assert bar.animation_armed and scheduler.pending_count == 1
    scheduler.set_reduced_motion(True)
    assert not bar.animation_armed and scheduler.pending_count == 0
    bar.set_presentation_state(PresentationState.LOADING)
    assert paint_row(bar, 10) == "loading…  "


def test_progress_bar_properties_and_registry_metadata_are_complete() -> None:
    bar = ProgressBar(WidgetConfig("progress"))
    assert bar.properties.property_names == (
        "animated_loading",
        "clamp_policy",
        "detail_fields",
        "formatter",
        "indeterminate",
        "label",
        "max",
        "min",
        "orientation",
        "spinner",
        "value",
    )
    bar.properties.assign_config("value", 12)
    assert bar.value == 12.0
    with pytest.raises(PropertyError, match="horizontal"):
        bar.properties.assign_config("orientation", "vertical")

    registry = WidgetRegistry()
    assert register_baseline_widgets(registry).ok
    registration = registry.lookup("progress-bar")
    assert registration is not None
    assert registration.type_name == "ProgressBar"
    assert not registration.focusable and not registration.child_container
    created = registry.create("progress-bar", WidgetConfig("created"))
    assert isinstance(created, ProgressBar)
