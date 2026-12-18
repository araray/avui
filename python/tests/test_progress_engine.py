"""Progress sample ring, detail composition, and progress.* transform contracts.

Mirrors cpp/tests/widgets/test_progress_engine.cpp step for step over the
shared fixture corpus tests/golden/progress/progress_fixtures.jsonl
(AVUI-OBS-025, AVUI-OBS-026, AVUI-OBS-027, AVUI-OBS-028).
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import pytest

from avui.config import build_app_construction_plan, core_declarative_catalog, parse_app_source
from avui.core import Point, Rect, Size
from avui.data import TransformRegistry
from avui.render import Canvas, Painter
from avui.runtime import RuntimeQueue, Scheduler, VirtualClock
from avui.widget import (
    PropertyError,
    WidgetConfig,
    WidgetTree,
    WidgetTreeConfig,
)
from avui.widgets import ProgressBar
from avui.widgets.progress_bar import _eta_ms_from, _speed_from_samples
from avui.widgets.text import EllipsisPlacement, display_width, ellipsize

SIX = (
    "progress.count",
    "progress.ratio",
    "progress.elapsed",
    "progress.eta",
    "progress.speed",
    "progress.size",
)

PREEXISTING_TRANSFORMS = (
    "to_number",
    "round",
    "scale",
    "clamp",
    "format_fixed",
    "percent",
    "format_bytes",
    "format_time",
    "path",
    "coalesce",
    "map",
    "filter",
    "project",
    "not",
)

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES = REPO_ROOT / "tests/golden/progress/progress_fixtures.jsonl"

RECORD_KEYS = {
    "value",
    "minimum",
    "maximum",
    "indeterminate",
    "elapsed_ms",
    "speed",
    "eta_ms",
}


def mounted_bar(
    bar: ProgressBar,
) -> tuple[ProgressBar, WidgetTree, RuntimeQueue, VirtualClock, Scheduler]:
    queue = RuntimeQueue()
    clock = VirtualClock()
    scheduler = Scheduler(clock, queue)
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            scheduler=scheduler,
            transform_registry=TransformRegistry.with_builtins(),
        )
    )
    tree.mount_root(bar)
    queue.drain()
    return bar, tree, queue, clock, scheduler


def paint_row(bar: ProgressBar, width: int) -> str:
    bar.measure(Size(width, 1))
    bar.arrange(Rect.from_xywh(0, 0, width, 1))
    canvas = Canvas(Size(width, 1))
    bar.paint(Painter(canvas, canvas.bounds))
    return "".join(canvas.cell(Point(x, 0)).grapheme for x in range(width))


def expected_row(line: str, filled: int, width: int) -> str:
    cells = ["-"] * width
    for index in range(min(filled, width)):
        cells[index] = "#"
    text = ellipsize(line, width, EllipsisPlacement.END)
    start = max(0, (width - display_width(text)) // 2)
    for index, glyph in enumerate(text):
        cells[start + index] = glyph
    return "".join(cells)


def replay(
    ops: list[Any],
) -> tuple[ProgressBar, WidgetTree, RuntimeQueue, VirtualClock, Scheduler]:
    bar, tree, queue, clock, scheduler = mounted_bar(ProgressBar(WidgetConfig("replay")))
    for op in ops:
        kind = op[0]
        if kind == "set_value":
            bar.set_value(float(op[1]))
        elif kind == "set_range":
            bar.set_range(float(op[1]), float(op[2]))
        elif kind == "set_min":
            bar.set_min(float(op[1]))
        elif kind == "set_max":
            bar.set_max(float(op[1]))
        elif kind == "set_indeterminate":
            bar.set_indeterminate(bool(op[1]))
        elif kind == "set_detail_fields":
            bar.set_detail_fields([str(item) for item in op[1]])
        elif kind == "advance":
            clock.advance(int(op[1]))
            scheduler.run_due()
            queue.drain()
        else:
            raise AssertionError(kind)
    return bar, tree, queue, clock, scheduler


def test_sample_ring_is_bounded_and_eviction_is_visible() -> None:
    bar, _tree, _queue, clock, _scheduler = mounted_bar(
        ProgressBar(WidgetConfig("ring"))
    )
    for step in range(70):
        clock.advance(1)
        bar.set_value(float(step + 1))
    detail = bar.inspect()["progress_bar"]
    assert isinstance(detail, dict)
    assert detail["sample_count"] == 64
    assert detail["samples_evicted"] == 6
    assert len(bar._sample_ring) == 64
    assert bar._sample_ring[0] == (7, 7.0)

    clock.advance(1)
    bar.set_value(80.0)
    assert bar.inspect()["progress_bar"]["sample_count"] == 64
    assert bar.inspect()["progress_bar"]["samples_evicted"] == 7
    record = bar.progress_record()
    assert set(record) == RECORD_KEYS
    assert record["value"] == 80.0


def test_premount_sets_never_sample_without_a_clock() -> None:
    bar = ProgressBar(WidgetConfig("cold"))
    bar.set_value(30.0)
    bar.set_value(60.0)
    detail = bar.inspect()["progress_bar"]
    assert isinstance(detail, dict)
    assert detail["sample_count"] == 0
    assert detail["samples_evicted"] == 0
    record = bar.progress_record()
    assert record["elapsed_ms"] == 0.0
    assert record["speed"] == 0.0
    assert record["eta_ms"] is None

    bar, _tree, _queue, _clock, _scheduler = mounted_bar(bar)
    bar.set_value(70.0)
    assert bar.inspect()["progress_bar"]["sample_count"] == 1


def test_bounds_change_resets_ring_and_start_but_not_evictions() -> None:
    bar, _tree, _queue, clock, _scheduler = mounted_bar(
        ProgressBar(WidgetConfig("bounds"))
    )
    for step in range(70):
        clock.advance(1)
        bar.set_value(float(step + 1))
    assert bar.inspect()["progress_bar"]["samples_evicted"] == 6

    clock.advance(1000)
    bar.set_range(0.0, 200.0)
    detail = bar.inspect()["progress_bar"]
    assert isinstance(detail, dict)
    assert detail["sample_count"] == 0
    assert detail["samples_evicted"] == 6
    assert bar.progress_record()["elapsed_ms"] == 0.0

    clock.advance(1000)
    assert bar.progress_record()["elapsed_ms"] == 1000.0
    for step in range(65):
        clock.advance(1)
        bar.set_value(150.0 - step)
    detail = bar.inspect()["progress_bar"]
    assert detail["sample_count"] == 64
    assert detail["samples_evicted"] == 7


def test_speed_and_eta_pure_functions_cover_the_edge_corpus() -> None:
    assert _speed_from_samples([]) == 0.0
    assert _speed_from_samples([(0, 5.0)]) == 0.0
    assert _speed_from_samples([(500, 5.0), (500, 9.0)]) == 0.0
    assert _speed_from_samples([(0, 50.0), (1024, 60.0), (2048, 50.0)]) == 0.0
    assert _speed_from_samples([(0, 10.0), (1024, 12.0)]) == 2.0 / 1024.0
    assert _speed_from_samples([(0, 12.0), (1024, 10.0)]) == -(2.0 / 1024.0)

    assert _eta_ms_from(50.0, 100.0, 0.001, False) == pytest.approx(50000.0)
    assert _eta_ms_from(50.0, 100.0, 0.001, True) is None
    assert _eta_ms_from(100.0, 100.0, 0.001, False) is None
    assert _eta_ms_from(120.0, 100.0, 0.001, False) is None
    assert _eta_ms_from(50.0, 100.0, 0.0, False) is None
    assert _eta_ms_from(50.0, 100.0, -0.001, False) is None


def test_progress_record_shape_is_exact_and_clock_derives_elapsed() -> None:
    bar, _tree, _queue, clock, _scheduler = mounted_bar(
        ProgressBar(WidgetConfig("shape"))
    )
    bar.set_value(10.0)
    clock.advance(1024)
    bar.set_value(12.0)
    clock.advance(1024)
    bar.set_value(14.0)
    record = bar.progress_record()
    assert set(record) == RECORD_KEYS
    assert record["value"] == 14.0
    assert record["minimum"] == 0.0
    assert record["maximum"] == 100.0
    assert record["indeterminate"] is False
    assert record["elapsed_ms"] == 2048.0
    assert record["speed"] == 4.0 / 2048.0
    assert record["eta_ms"] == pytest.approx(44032.0)
    assert json.loads(json.dumps(record)) == record

    bar.set_value(100.0)
    assert bar.progress_record()["eta_ms"] is None
    bar.set_indeterminate(True)
    indeterminate = bar.progress_record()
    assert indeterminate["indeterminate"] is True
    assert indeterminate["eta_ms"] is None


def test_transform_registration_conformance_and_scalar_names_untouched() -> None:
    registry = TransformRegistry.with_builtins()
    for name in SIX:
        assert name in registry.names
    catalog = core_declarative_catalog()
    for name in SIX:
        assert name in catalog.transform_types
    for name in PREEXISTING_TRANSFORMS:
        assert name in catalog.transform_types


def test_transform_failures_are_typed_never_exceptions() -> None:
    registry = TransformRegistry.with_builtins()
    record = dict.fromkeys(RECORD_KEYS, 0.0)
    record["indeterminate"] = False
    record["eta_ms"] = None

    result = registry.apply("progress.count", 5)
    assert not result.ok
    assert "transform.type: progress.count expects a progress record" in result.error

    partial = dict(record)
    del partial["eta_ms"]
    result = registry.apply("progress.ratio", partial)
    assert not result.ok
    assert "expects a progress record with eta_ms" in result.error

    bad_type = dict(record)
    bad_type["indeterminate"] = 1
    result = registry.apply("progress.speed", bad_type)
    assert not result.ok
    assert "boolean at progress record key 'indeterminate'" in result.error

    result = registry.apply("progress.eta", record)
    assert result.ok and result.value == "--"

    result = registry.apply("nope.progress", record)
    assert not result.ok
    assert "transform.unknown" in result.error


def test_fixture_corpus_replays_with_parity_and_determinism() -> None:
    lines = FIXTURES.read_text(encoding="utf-8").splitlines()
    assert lines
    for line in lines:
        entry = json.loads(line)
        record, expect = entry["record"], entry["expect"]

        registry = TransformRegistry.with_builtins()
        for name in SIX:
            result = registry.apply(name, record)
            assert result.ok, (entry["name"], name, result.error)
            assert result.value == expect[name], entry["name"]

        bar, _tree, _queue, _clock, _scheduler = replay(entry["scenario"])
        derived = bar.progress_record()
        assert derived == record, entry["name"]
        if "detail_fields" in entry:
            segments = []
            for name in entry["detail_fields"]:
                result = registry.apply(name, derived)
                segments.append(result.value if result.ok else "(format error)")
            assert " ".join(segments) == entry["expect_line"], entry["name"]

    first = json.loads(lines[0])
    bar, _tree, _queue, _clock, _scheduler = replay(first["scenario"])
    once = bar.progress_record()
    bar2, _tree2, _queue2, _clock2, _scheduler2 = replay(first["scenario"])
    assert once == bar2.progress_record()


def test_empty_detail_fields_reproduce_todays_rendering_byte_for_byte() -> None:
    bar = ProgressBar(WidgetConfig("plain"))
    bar.set_value(25.0)
    bar.set_formatter("percent")
    bar, _tree, _queue, _clock, _scheduler = mounted_bar(bar)
    assert bar.detail_fields == []
    assert paint_row(bar, 10) == "##-25%----"
    assert bar.accessible_value_text() == "25% (range 0 to 100)"
    assert bar.inspect()["progress_bar"]["detail_errors"] is None


def test_detail_composition_replaces_value_text_and_keeps_label_prefix() -> None:
    bar = ProgressBar(WidgetConfig("detailed"))
    bar.set_label("Copying")
    bar.set_formatter("percent")
    bar.set_detail_fields(["progress.count"])
    bar, _tree, _queue, clock, _scheduler = mounted_bar(bar)
    bar.set_value(40.0)
    clock.advance(1024)
    bar.set_value(46.0)
    row = paint_row(bar, 24)
    assert "Copying 46 of 100" in row
    assert "46%" not in row
    assert row == expected_row("Copying 46 of 100", 11, 24)
    assert bar.accessible_value_text() == "Copying: 46% (range 0 to 100)"

    inspected = bar.inspect()["progress_bar"]
    assert isinstance(inspected, dict)
    assert inspected["detail_fields"] == ["progress.count"]
    assert inspected["detail_errors"] is None


def test_detail_segments_use_the_format_error_fallback() -> None:
    bar = ProgressBar(WidgetConfig("fallback"))
    bar.set_detail_fields(["progress.count", "bogus.name"])
    bar, _tree, _queue, clock, _scheduler = mounted_bar(bar)
    bar.set_value(14.0)
    clock.advance(1024)
    bar.set_value(16.0)
    assert paint_row(bar, 24) == expected_row("16 of 100 (format error)", 3, 24)
    inspected = bar.inspect()["progress_bar"]
    assert isinstance(inspected, dict)
    errors = inspected["detail_errors"]
    assert isinstance(errors, list)
    assert len(errors) == 1
    assert "transform.unknown" in errors[0]


def test_indeterminate_detail_fields_render_todays_pulse_line() -> None:
    bar = ProgressBar(WidgetConfig("busy"))
    bar.set_detail_fields(["progress.count", "progress.eta"])
    bar.set_indeterminate(True)
    bar, _tree, _queue, _clock, _scheduler = mounted_bar(bar)
    assert paint_row(bar, 12) == "*-----------"
    assert bar.accessible_value_text() == "working"
    assert bar.inspect()["progress_bar"]["detail_errors"] is None


def test_detail_line_ellipsizes_to_the_available_width() -> None:
    bar = ProgressBar(WidgetConfig("narrow"))
    bar.set_detail_fields(["progress.count", "progress.eta"])
    bar, _tree, _queue, clock, _scheduler = mounted_bar(bar)
    bar.set_value(10.0)
    clock.advance(1024)
    bar.set_value(12.0)
    clock.advance(1024)
    bar.set_value(14.0)
    assert paint_row(bar, 8) == expected_row("14 of 100 0:44", 1, 8)


def test_detail_fields_validation_is_typed_and_bounded() -> None:
    bar = ProgressBar(WidgetConfig("policy"))
    with pytest.raises(PropertyError, match="at most 4"):
        bar.set_detail_fields(["a", "b", "c", "d", "e"])
    with pytest.raises(PropertyError, match="expected list"):
        bar.set_detail_fields("progress.count")
    with pytest.raises(PropertyError, match="non-empty"):
        bar.set_detail_fields(["progress.count", ""])
    assert bar.set_detail_fields(["progress.count", "progress.count"])
    assert bar.detail_fields == ["progress.count", "progress.count"]

    bar.set_detail_fields([])
    assert not bar.detail_fields
    assert bar.properties.assign_config("detail_fields", ["progress.ratio"])
    assert bar.detail_fields == ["progress.ratio"]


DECLARATIVE_SOURCE = """
schema: avui.app/v1
application: {{name: Demo, id: com.example.demo, profile: core}}
models:
  progress: {{type: scalar}}
views:
  main:
    children:
      - id: bar
        type: progress-bar
        model: model:progress
        detail_fields: {fields}
"""


def construct(fields: str) -> Any:
    source = DECLARATIVE_SOURCE.format(fields=fields)
    parsed = parse_app_source(source, "progress-engine-test.yaml")
    assert parsed.document is not None
    result = build_app_construction_plan(parsed.document)
    result.source.diagnostics[0:0] = parsed.diagnostics
    return result


def test_declarative_detail_fields_validate_through_the_plan() -> None:
    ok = construct("[progress.count, progress.eta]")
    assert ok.ok, [d.message for d in ok.source.diagnostics]

    over_limit = construct(
        "[a-one, b-two, c-three, d-four, e-five]"
    )
    assert over_limit.source.has_errors
    assert any(
        "detail_fields" in item.message
        for item in over_limit.source.diagnostics
    )

    unregistered = construct("[progress.count, bogus.name]")
    assert unregistered.source.has_errors
    assert any(
        "progress-bar detail_fields names an unregistered "
        "transform 'bogus.name'" in item.message
        for item in unregistered.source.diagnostics
    )
