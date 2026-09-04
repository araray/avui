"""Structured-error boundary tests for the eight B00-P4 layout modules.

Every public layout boundary that previously raised bare ``TypeError`` or
``ValueError`` now raises the structured ``ArgumentError`` (type/argument
rejections) or ``LayoutError``/``UnitError`` (layout-value rejections) from
``avui.errors`` while preserving the original catch compatibility: the
structured classes still satisfy ``except TypeError`` / ``except ValueError``
at every converted site.
"""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from avui.core import Point, Rect, Size, Visibility
from avui.errors import ArgumentError, LayoutError
from avui.layout import (
    MAX_CELLS_VALUE,
    Bound,
    BoxModel,
    CollapseTracker,
    EdgeSizes,
    EllipsisPlacement,
    InvalidationCause,
    LayoutContext,
    LayoutEngine,
    LayoutEngineConfig,
    LayoutNode,
    LayoutRecord,
    LayoutRecorder,
    Length,
    LengthKind,
    OverflowPolicy,
    Track,
    UnitError,
    below_min_size,
    centered_message_rect,
    cross_axis,
    distribute,
    extent_on,
    inset,
    length_to_json,
    parse_length,
    resolve_absolute,
    resolve_bound,
    resolve_box,
    resolve_overflow,
)


class _Leaf(LayoutNode):
    def __init__(self, identifier: str, intrinsic: Size) -> None:
        self._identifier = identifier
        self._intrinsic = intrinsic
        self._measured = Size()
        self._arranged = Rect()

    @property
    def identifier(self) -> str:
        return self._identifier

    @property
    def visibility(self) -> Visibility:
        return Visibility.VISIBLE

    def measure(self, context: LayoutContext, available: Size) -> Size:
        del context
        self._measured = Size(
            min(self._intrinsic.width, available.width),
            min(self._intrinsic.height, available.height),
        )
        return self._measured

    def arrange(self, context: LayoutContext, frame: Rect) -> None:
        del context
        self._arranged = frame

    @property
    def measured_size(self) -> Size:
        return self._measured

    @property
    def arranged_rect(self) -> Rect:
        return self._arranged

    @property
    def children(self) -> Sequence[LayoutNode]:
        return ()


def _leaf(identifier: str = "leaf", intrinsic: Size = Size(4, 2)) -> _Leaf:
    return _Leaf(identifier, intrinsic)


def _assert_structured(error: BaseException, *, parameter: str, source: str) -> None:
    assert isinstance(error, ArgumentError)
    # Catch compatibility of every converted site: the structured failure
    # still satisfies the historical ``except TypeError``/``ValueError``.
    assert isinstance(error, TypeError)
    assert isinstance(error, ValueError)
    assert error.context["parameter"] == parameter
    assert error.context["source"] == source
    assert error.code == "validation.failed"


def test_invalid_units_raise_structured_argument_errors() -> None:
    with pytest.raises(ArgumentError) as spelling:
        parse_length(42)  # type: ignore[arg-type]
    _assert_structured(
        spelling.value, parameter="text", source="avui.layout.parse_length"
    )

    with pytest.raises(ArgumentError) as bound_unit:
        Bound(unit="cells")  # type: ignore[arg-type]
    _assert_structured(bound_unit.value, parameter="unit", source="avui.layout.Bound")

    with pytest.raises(ArgumentError) as length_kind:
        Length(kind="cells")  # type: ignore[arg-type]
    _assert_structured(
        length_kind.value, parameter="kind/inner_kind", source="avui.layout.Length"
    )

    with pytest.raises(ArgumentError) as minmax_bounds:
        Length(LengthKind.CELLS, minimum="cells(1)")  # type: ignore[arg-type]
    _assert_structured(
        minmax_bounds.value,
        parameter="minimum/maximum",
        source="avui.layout.Length",
    )

    with pytest.raises(ArgumentError) as minmax_inner:
        Length.minmax(42, Bound(), Bound())  # type: ignore[arg-type]
    _assert_structured(
        minmax_inner.value,
        parameter="inner",
        source="avui.layout.Length.minmax",
    )

    with pytest.raises(ArgumentError) as resolve_bound_types:
        resolve_bound(42, 10)  # type: ignore[arg-type]
    _assert_structured(
        resolve_bound_types.value,
        parameter="bound/available",
        source="avui.layout.resolve_bound",
    )

    with pytest.raises(ArgumentError) as resolve_absolute_types:
        resolve_absolute(42, 10)  # type: ignore[arg-type]
    _assert_structured(
        resolve_absolute_types.value,
        parameter="length/available",
        source="avui.layout.resolve_absolute",
    )

    with pytest.raises(ArgumentError) as json_types:
        length_to_json("cells(2)")  # type: ignore[arg-type]
    _assert_structured(
        json_types.value,
        parameter="length",
        source="avui.layout.length_to_json",
    )


def test_invalid_layout_constraints_raise_structured_argument_errors() -> None:
    with pytest.raises(ArgumentError) as negative_passes:
        LayoutEngineConfig(max_passes=-1)
    assert negative_passes.value.context == {
        "minimum": 0,
        "parameter": "max_passes",
        "source": "avui.layout.LayoutEngineConfig",
    }

    with pytest.raises(ArgumentError) as boolean_passes:
        LayoutEngineConfig(max_passes=True)  # type: ignore[arg-type]
    _assert_structured(
        boolean_passes.value,
        parameter="max_passes",
        source="avui.layout.LayoutEngineConfig",
    )

    with pytest.raises(ArgumentError) as min_size:
        LayoutEngineConfig(min_size=object())  # type: ignore[arg-type]
    _assert_structured(
        min_size.value,
        parameter="min_size",
        source="avui.layout.LayoutEngineConfig",
    )

    for invalid in (
        {"epoch": -1},
        {"pass_number": -1},
        {"cause": "initial"},
        {"reduced_motion": 1},
    ):
        with pytest.raises(ArgumentError) as context_failure:
            LayoutContext(**invalid)  # type: ignore[arg-type]
        assert isinstance(context_failure.value, (TypeError, ValueError))
        assert context_failure.value.context["source"] == "avui.layout.LayoutContext"

    with pytest.raises(ArgumentError) as track_types:
        Track(42, 0)  # type: ignore[arg-type]
    _assert_structured(
        track_types.value, parameter="length/intrinsic", source="avui.layout.Track"
    )

    with pytest.raises(ArgumentError) as distribute_extent:
        distribute([], "10")  # type: ignore[arg-type]
    _assert_structured(
        distribute_extent.value,
        parameter="available/gap",
        source="avui.layout.distribute",
    )

    with pytest.raises(ArgumentError) as distribute_tracks:
        distribute((42,), 10)  # type: ignore[arg-type]
    _assert_structured(
        distribute_tracks.value,
        parameter="tracks",
        source="avui.layout.distribute",
    )

    with pytest.raises(ArgumentError) as cross_axis_types:
        cross_axis("horizontal")  # type: ignore[arg-type]
    _assert_structured(
        cross_axis_types.value, parameter="axis", source="avui.layout.cross_axis"
    )

    with pytest.raises(ArgumentError) as extent_types:
        extent_on(Size(1, 1), "horizontal")  # type: ignore[arg-type]
    _assert_structured(
        extent_types.value,
        parameter="size/axis",
        source="avui.layout.extent_on",
    )


def test_invalid_trees_raise_structured_failures_and_leave_state_unchanged() -> None:
    engine = LayoutEngine()
    with pytest.raises(ArgumentError) as context_types:
        engine.run("context", _leaf(), Size(10, 5))  # type: ignore[arg-type]
    _assert_structured(
        context_types.value,
        parameter="context",
        source="avui.layout.LayoutEngine.run",
    )

    with pytest.raises(ArgumentError) as root_types:
        engine.run(LayoutContext(epoch=1), object(), Size(10, 5))  # type: ignore[arg-type]
    _assert_structured(
        root_types.value, parameter="root", source="avui.layout.LayoutEngine.run"
    )

    with pytest.raises(ArgumentError) as viewport_types:
        engine.run(LayoutContext(epoch=1), _leaf(), (10, 5))  # type: ignore[arg-type]
    _assert_structured(
        viewport_types.value,
        parameter="viewport",
        source="avui.layout.LayoutEngine.run",
    )
    assert engine.last_stable == {}

    duplicate_children = (_Leaf("dup", Size(4, 2)), _Leaf("dup", Size(2, 1)))

    class _Composite(_Leaf):
        def __init__(self, children: tuple[LayoutNode, ...]) -> None:
            super().__init__("composite", Size(8, 4))
            self._children = children

        @property
        def children(self) -> Sequence[LayoutNode]:
            return self._children

    with pytest.raises(LayoutError) as duplicate:
        engine.run(LayoutContext(epoch=1), _Composite(duplicate_children), Size(20, 5))
    assert isinstance(duplicate.value, ValueError)
    assert duplicate.value.code == "runtime.layout_error"
    assert duplicate.value.context["identifier"] == "dup"
    assert duplicate.value.context["source"] == "avui.layout.LayoutEngine.run"
    assert engine.last_stable == {}


def test_extreme_integers_remain_bounded_and_structured() -> None:
    with pytest.raises(ArgumentError) as overflow_edge:
        EdgeSizes(top=2**31)
    assert overflow_edge.value.context == {
        "maximum": 2**31 - 1,
        "minimum": 0,
        "parameter": "edge.top",
        "source": "avui.layout.EdgeSizes",
    }

    with pytest.raises(ArgumentError) as negative_edge:
        EdgeSizes(left=-1)
    assert negative_edge.value.context["minimum"] == 0
    assert negative_edge.value.context["parameter"] == "edge.left"

    assert Bound.cells(MAX_CELLS_VALUE).value == MAX_CELLS_VALUE
    with pytest.raises(UnitError) as over_bound:
        Bound.cells(MAX_CELLS_VALUE + 1)
    assert isinstance(over_bound.value, LayoutError)

    assert resolve_bound(Bound.cells(MAX_CELLS_VALUE), 2**62) == MAX_CELLS_VALUE
    assert resolve_absolute(Length.cells(MAX_CELLS_VALUE), 2**62) == MAX_CELLS_VALUE
    huge = distribute((Track(Length.cells(MAX_CELLS_VALUE)),), 2**62)
    assert huge.extents == (MAX_CELLS_VALUE,)
    assert huge.trailing_slack == 2**62 - MAX_CELLS_VALUE

    tracker = CollapseTracker()
    with pytest.raises(ArgumentError) as epoch_type:
        tracker.note("node", "1", True)  # type: ignore[arg-type]
    _assert_structured(
        epoch_type.value,
        parameter="epoch",
        source="avui.layout.CollapseTracker.note",
    )
    # Geometry epochs are unbounded non-negative integers.
    assert tracker.note("node", 2**70, True) is True


def test_cycle_in_the_node_graph_is_rejected_as_a_duplicate() -> None:
    class _Cyclic(_Leaf):
        def __init__(self, identifier: str) -> None:
            super().__init__(identifier, Size(4, 2))
            self._children: list[LayoutNode] = []

        @property
        def children(self) -> Sequence[LayoutNode]:
            return self._children

    first = _Cyclic("cycle-first")
    second = _Cyclic("cycle-second")
    first._children.append(second)
    second._children.append(first)
    # The duplicate-identifier snapshot check visits the repeated node and
    # rejects the cyclic graph with the structured failure before the
    # recursion can become unbounded.
    with pytest.raises(LayoutError) as cycle:
        LayoutEngine().run(LayoutContext(epoch=1), first, Size(20, 5))
    assert isinstance(cycle.value, ValueError)
    assert cycle.value.context["identifier"] == "cycle-first"


def test_oscillation_and_collapse_sink_boundaries_are_structured() -> None:
    engine = LayoutEngine()
    with pytest.raises(ArgumentError) as oscillation_sink:
        engine.set_oscillation_sink(42)  # type: ignore[arg-type]
    _assert_structured(
        oscillation_sink.value,
        parameter="sink",
        source="avui.layout.LayoutEngine.set_oscillation_sink",
    )
    assert engine._oscillation_sink is None

    with pytest.raises(ArgumentError) as clear_oscillation:
        engine.clear_oscillation_sink_if(42)  # type: ignore[arg-type]
    _assert_structured(
        clear_oscillation.value,
        parameter="sink",
        source="avui.layout.LayoutEngine.clear_oscillation_sink_if",
    )

    with pytest.raises(ArgumentError) as collapse_sink:
        engine.set_collapse_sink(42)  # type: ignore[arg-type]
    _assert_structured(
        collapse_sink.value,
        parameter="sink",
        source="avui.layout.LayoutEngine.set_collapse_sink",
    )
    assert engine._collapse_sink is None

    with pytest.raises(ArgumentError) as clear_collapse:
        engine.clear_collapse_sink_if(42)  # type: ignore[arg-type]
    _assert_structured(
        clear_collapse.value,
        parameter="sink",
        source="avui.layout.LayoutEngine.clear_collapse_sink_if",
    )

    def sink(_diagnostic: object) -> None:
        return None

    engine.set_oscillation_sink(sink)
    assert engine.clear_oscillation_sink_if(sink) is True
    assert engine.clear_oscillation_sink_if(sink) is False


def test_overflow_boundaries_are_structured_and_decisions_unchanged() -> None:
    with pytest.raises(ArgumentError) as policies:
        resolve_overflow("clip", OverflowPolicy.CLIP, Size(4, 2), Size(2, 2))  # type: ignore[arg-type]
    _assert_structured(
        policies.value,
        parameter="policy_x/policy_y",
        source="avui.layout.resolve_overflow",
    )

    with pytest.raises(ArgumentError) as sizes:
        resolve_overflow(
            OverflowPolicy.CLIP,
            OverflowPolicy.CLIP,
            (4, 2),  # type: ignore[arg-type]
            Size(2, 2),
        )
    _assert_structured(
        sizes.value,
        parameter="measured/arranged",
        source="avui.layout.resolve_overflow",
    )

    with pytest.raises(ArgumentError) as placement:
        resolve_overflow(
            OverflowPolicy.CLIP,
            OverflowPolicy.CLIP,
            Size(4, 2),
            Size(2, 2),
            "end",  # type: ignore[arg-type]
        )
    _assert_structured(
        placement.value,
        parameter="placement",
        source="avui.layout.resolve_overflow",
    )

    with pytest.raises(ArgumentError) as reduced_motion:
        resolve_overflow(
            OverflowPolicy.CLIP,
            OverflowPolicy.CLIP,
            Size(4, 2),
            Size(2, 2),
            EllipsisPlacement.END,
            1,  # type: ignore[arg-type]
        )
    _assert_structured(
        reduced_motion.value,
        parameter="reduced_motion",
        source="avui.layout.resolve_overflow",
    )

    strict = resolve_overflow(
        OverflowPolicy.STRICT_ERROR,
        OverflowPolicy.CLIP,
        Size(4, 2),
        Size(2, 2),
    )
    assert strict.error
    assert strict.detail == ("strict-error: measured 4x2 exceeds arranged 2x2")


def test_inspection_diagnostics_are_bounded_and_structured() -> None:
    recorder = LayoutRecorder()
    with pytest.raises(ArgumentError) as record_types:
        recorder.record("not-a-record")  # type: ignore[arg-type]
    _assert_structured(
        record_types.value,
        parameter="record",
        source="avui.layout.LayoutRecorder.record",
    )
    assert len(recorder) == 0

    for invalid in (
        {"node_id": "", "arranged_by": "arranger"},
        {"node_id": "node", "arranged_by": ""},
        {"node_id": "node", "arranged_by": "a", "requested_unit": 42},
        {"node_id": "node", "arranged_by": "a", "cause": "initial"},
        {"node_id": "node", "arranged_by": "a", "epoch": -1},
        {"node_id": "node", "arranged_by": "a", "pass_number": -1},
    ):
        with pytest.raises(ArgumentError) as record_failure:
            LayoutRecord(
                invalid.get("node_id", "node"),  # type: ignore[arg-type]
                invalid.get("arranged_by", "arranger"),  # type: ignore[arg-type]
                invalid.get("requested_unit"),
                Size(1, 1),
                Size(1, 1),
                Rect(Point(), Size(1, 1)),
                Rect(Point(), Size(1, 1)),
                cause=invalid.get("cause", InvalidationCause.INITIAL),  # type: ignore[arg-type]
                epoch=invalid.get("epoch", 0),  # type: ignore[arg-type]
                pass_number=invalid.get("pass_number", 0),  # type: ignore[arg-type]
            )
        assert isinstance(record_failure.value, (TypeError, ValueError))
        assert record_failure.value.context["source"] == "avui.layout.LayoutRecord"

    valid = LayoutRecord(
        "node",
        "arranger",
        None,
        Size(1, 1),
        Size(1, 1),
        Rect(Point(), Size(1, 1)),
        Rect(Point(), Size(1, 1)),
    )
    recorder.record(valid)
    with pytest.raises(ArgumentError) as negative_epoch:
        recorder.to_json(-1, 0)
    _assert_structured(
        negative_epoch.value,
        parameter="epoch",
        source="avui.layout.LayoutRecorder.to_json",
    )
    with pytest.raises(ArgumentError) as negative_pass:
        recorder.to_json(0, -1)
    _assert_structured(
        negative_pass.value,
        parameter="pass_number",
        source="avui.layout.LayoutRecorder.to_json",
    )
    assert len(recorder) == 1
    assert recorder.records == (valid,)


def test_box_model_boundaries_are_structured() -> None:
    with pytest.raises(ArgumentError) as inset_types:
        inset(Rect(Point(), Size(4, 2)), (1, 1, 1, 1))  # type: ignore[arg-type]
    _assert_structured(
        inset_types.value, parameter="rect/edges", source="avui.layout.inset"
    )

    with pytest.raises(ArgumentError) as box_types:
        resolve_box(Rect(Point(), Size(4, 2)), (1, 1, 1, 1))  # type: ignore[arg-type]
    _assert_structured(
        box_types.value, parameter="frame/box", source="avui.layout.resolve_box"
    )

    with pytest.raises(ArgumentError) as layer_types:
        BoxModel(margin=(1, 1, 1, 1))  # type: ignore[arg-type]
    _assert_structured(
        layer_types.value,
        parameter="margin/border/padding",
        source="avui.layout.BoxModel",
    )

    with pytest.raises(ArgumentError) as identifier:
        CollapseTracker().note("", 1, True)
    _assert_structured(
        identifier.value,
        parameter="node_id",
        source="avui.layout.CollapseTracker.note",
    )

    with pytest.raises(ArgumentError) as projection:
        CollapseTracker().note("node", 1, 1)  # type: ignore[arg-type]
    _assert_structured(
        projection.value,
        parameter="collapsed",
        source="avui.layout.CollapseTracker.note",
    )


def test_fallback_geometry_boundaries_are_structured() -> None:
    with pytest.raises(ArgumentError) as minimum_types:
        below_min_size((10, 10))  # type: ignore[arg-type]
    _assert_structured(
        minimum_types.value,
        parameter="viewport/minimum",
        source="avui.layout.below_min_size",
    )

    with pytest.raises(ArgumentError) as viewport_types:
        centered_message_rect((10, 10), 4)  # type: ignore[arg-type]
    _assert_structured(
        viewport_types.value,
        parameter="viewport",
        source="avui.layout.centered_message_rect",
    )

    with pytest.raises(ArgumentError) as width_types:
        centered_message_rect(Size(10, 10), "4")  # type: ignore[arg-type]
    _assert_structured(
        width_types.value,
        parameter="message_width",
        source="avui.layout.centered_message_rect",
    )


def test_post_failure_layout_state_is_unchanged_and_still_settles() -> None:
    engine = LayoutEngine()
    settled = engine.run(LayoutContext(epoch=1), _leaf(), Size(20, 5))
    assert settled.settled
    baseline = engine.last_stable

    with pytest.raises(ArgumentError):
        engine.run(LayoutContext(epoch=2), _leaf(), "viewport")  # type: ignore[arg-type]
    assert engine.last_stable == baseline

    tracker = CollapseTracker()
    assert tracker.note("node", 1, True) is True
    with pytest.raises(ArgumentError):
        tracker.note("node", -1, True)
    with pytest.raises(ArgumentError):
        tracker.note("other", 1, "yes")  # type: ignore[arg-type]
    assert tracker.note("node", 1, True) is False
    assert tracker.note("node", 2, True) is True

    recorder = LayoutRecorder()
    record = LayoutRecord(
        "node",
        "arranger",
        None,
        Size(1, 1),
        Size(1, 1),
        Rect(Point(), Size(1, 1)),
        Rect(Point(), Size(1, 1)),
    )
    recorder.record(record)
    with pytest.raises(ArgumentError):
        recorder.record("bad")  # type: ignore[arg-type]
    assert recorder.records == (record,)

    recovered = engine.run(LayoutContext(epoch=3), _leaf(), Size(20, 5))
    assert recovered.settled
    assert engine.last_stable == baseline
