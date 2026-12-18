"""Native Python parity for the complete AVUI layout/container layer.

Scroll offset clamps and the box-model fill (AVUI-LAY-017), Visibility
HIDDEN/COLLAPSED extents (AVUI-LAY-019), and the closed sizing-unit
register rejecting viewport/fractional spellings (AVUI-LAY-021)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
import json
import random

import pytest

from avui.core import Point, Rect, Size, Visibility
from avui.errors import ArgumentError
from avui.layout import (
    DEFAULT_MIN_SIZE,
    MAX_CELLS_VALUE,
    Axis,
    Bound,
    BoxModel,
    CollapsePresentation,
    CollapseTracker,
    DockEdge,
    DockLayout,
    EdgeSizes,
    EllipsisPlacement,
    FlexAlign,
    FlexItem,
    FlexJustify,
    FlexLayout,
    FrameLayout,
    GridLayout,
    GridPlacement,
    InvalidationCause,
    LayoutContext,
    LayoutEngine,
    LayoutEngineConfig,
    LayoutNode,
    LayoutRecorder,
    Length,
    OscillationDiagnostic,
    OverflowPolicy,
    OverlayLayout,
    OverlayPlacement,
    ScrollLayout,
    SplitPaneLayout,
    StackLayout,
    Track,
    UnitError,
    ViewStackLayout,
    below_min_size,
    centered_message_rect,
    distribute,
    length_from_json,
    length_to_json,
    parse_length,
    resolve_absolute,
    resolve_box,
    resolve_overflow,
)


class MockLeaf(LayoutNode):
    def __init__(self, identifier: str, intrinsic: Size) -> None:
        self._identifier = identifier
        self.intrinsic = intrinsic
        self.measure_fn: Callable[[Size, MockLeaf], Size] | None = None
        self.visibility_value = Visibility.VISIBLE
        self.box = BoxModel()
        self.policy_x = OverflowPolicy.CLIP
        self.policy_y = OverflowPolicy.CLIP
        self.placement = EllipsisPlacement.END
        self.source = ""
        self.last_constraint = Size()
        self._measured = Size()
        self._arranged = Rect()
        self._content = Rect()
        self._collapsed = False

    @property
    def identifier(self) -> str:
        return self._identifier

    @property
    def visibility(self) -> Visibility:
        return self.visibility_value

    def measure(self, context: LayoutContext, available: Size) -> Size:
        del context
        self.last_constraint = available
        self._measured = (
            self.measure_fn(available, self)
            if self.measure_fn is not None
            else Size(
                min(self.intrinsic.width, available.width),
                min(self.intrinsic.height, available.height),
            )
        )
        return self._measured

    def arrange(self, context: LayoutContext, frame: Rect) -> None:
        del context
        self._arranged = frame
        box = resolve_box(frame, self.box)
        self._content = box.content
        self._collapsed = box.collapsed

    @property
    def measured_size(self) -> Size:
        return self._measured

    @property
    def arranged_rect(self) -> Rect:
        return self._arranged

    @property
    def children(self) -> Sequence[LayoutNode]:
        return ()

    @property
    def box_model(self) -> BoxModel:
        return self.box

    def overflow_policy(self, axis: Axis) -> OverflowPolicy:
        return self.policy_x if axis is Axis.HORIZONTAL else self.policy_y

    @property
    def ellipsis_placement(self) -> EllipsisPlacement:
        return self.placement

    @property
    def collapsed(self) -> bool:
        return self._collapsed

    @property
    def source_location(self) -> str:
        return self.source


class MockContainer(LayoutNode):
    def __init__(self, identifier: str, policy: object) -> None:
        self._identifier = identifier
        self.policy = policy
        self.visibility_value = Visibility.VISIBLE
        self.box = BoxModel()
        self._children: list[LayoutNode] = []
        self._measured = Size()
        self._arranged = Rect()

    def add_leaf(self, identifier: str, intrinsic: Size) -> MockLeaf:
        child = MockLeaf(identifier, intrinsic)
        self._children.append(child)
        return child

    def add_container(self, child: MockContainer) -> MockContainer:
        self._children.append(child)
        return child

    def add(self, child: LayoutNode) -> None:
        self._children.append(child)

    @property
    def identifier(self) -> str:
        return self._identifier

    @property
    def visibility(self) -> Visibility:
        return self.visibility_value

    def measure(self, context: LayoutContext, available: Size) -> Size:
        self._measured = self.policy.measure(context, self, available)
        return self._measured

    def arrange(self, context: LayoutContext, frame: Rect) -> None:
        self._arranged = frame
        self.policy.arrange(context, self, frame)

    @property
    def measured_size(self) -> Size:
        return self._measured

    @property
    def arranged_rect(self) -> Rect:
        return self._arranged

    @property
    def children(self) -> Sequence[LayoutNode]:
        return self._children

    @property
    def box_model(self) -> BoxModel:
        return self.box


def context(recorder: LayoutRecorder | None = None, epoch: int = 1) -> LayoutContext:
    return LayoutContext(epoch=epoch, pass_number=1, recorder=recorder)


def rect(x: int, y: int, width: int, height: int) -> Rect:
    return Rect.from_xywh(x, y, width, height)


def test_layout_unit_parsing_resolution_and_canonical_json() -> None:
    assert parse_length("cells(7)") == Length.cells(7)
    assert parse_length("  cells(3) ") == Length.cells(3)
    assert parse_length("percent(25)") == Length.percent(25)
    assert parse_length("fr(2)") == Length.fr(2)
    assert parse_length("*") == Length.fr(1)
    assert parse_length("auto") == Length.auto()
    assert parse_length("fill") == Length.fill()
    bounded = parse_length("minmax(auto, cells(1), percent(50))")
    assert bounded == Length.minmax(Length.auto(), Bound.cells(1), Bound.percent(50))
    assert str(bounded) == "minmax(auto, cells(1), percent(50))"
    assert length_from_json(length_to_json(bounded)) == bounded
    assert resolve_absolute(Length.cells(7), 40) == 7
    assert resolve_absolute(Length.percent(25), 81) == 20
    assert (
        resolve_absolute(
            Length.minmax(Length.percent(50), Bound.cells(10), Bound.cells(20)), 100
        )
        == 20
    )
    assert (
        resolve_absolute(
            Length.minmax(Length.cells(5), Bound.percent(50), Bound.percent(80)), 40
        )
        == 20
    )


@pytest.mark.parametrize(
    "spelling",
    (
        "",
        "cells(",
        "cells(-1)",
        "cells(3.5)",
        "fr(0)",
        "cells(3)x",
        "window(3)",
        "*2",
        "minmax(minmax(auto, cells(1), cells(2)), cells(1), cells(2))",
        "minmax(auto, fr(1), cells(2))",
    ),
)
def test_layout_unit_parser_rejects_invalid_surface(spelling: str) -> None:
    with pytest.raises(UnitError):
        parse_length(spelling)


def test_layout_unit_range_and_distributive_resolution_errors() -> None:
    with pytest.raises(UnitError):
        Length.minmax(Length.auto(), Bound.cells(5), Bound.cells(2))
    with pytest.raises(UnitError):
        Length.cells(MAX_CELLS_VALUE + 1)
    for length in (Length.auto(), Length.fr(1), Length.fill()):
        with pytest.raises(UnitError):
            resolve_absolute(length, 10)
    with pytest.raises(UnitError):
        length_from_json(42)


def test_distribution_reference_examples() -> None:
    assert distribute(
        (
            Track(Length.cells(10)),
            Track(Length.percent(25)),
            Track(Length.auto(), 20),
            Track(Length.fr(1)),
        ),
        100,
    ).extents == (10, 25, 20, 45)
    thirds = distribute(tuple(Track(Length.percent(33)) for _ in range(3)), 10)
    assert thirds.extents == (3, 3, 3) and thirds.trailing_slack == 1
    assert distribute(tuple(Track(Length.fr(1)) for _ in range(3)), 10).extents == (
        4,
        3,
        3,
    )
    assert distribute((Track(Length.fr(1)), Track(Length.fr(2))), 9).extents == (
        3,
        6,
    )
    assert distribute((Track(Length.cells(10)), Track(Length.fill())), 30).extents == (
        10,
        20,
    )
    assert distribute((Track(Length.fr(1)), Track(Length.fill())), 50).extents == (
        0,
        50,
    )
    assert distribute((Track(Length.fill()), Track(Length.fill())), 9).extents == (
        5,
        4,
    )


def test_distribution_minmax_shrink_gaps_and_degenerate_inputs() -> None:
    auto = Length.minmax(Length.auto(), Bound.cells(5), Bound.cells(15))
    assert distribute((Track(auto, 3), Track(Length.fr(1))), 40).extents == (5, 35)
    assert distribute((Track(auto, 20), Track(Length.fr(1))), 40).extents == (
        15,
        25,
    )
    capped = Length.minmax(Length.fr(1), Bound.cells(0), Bound.cells(4))
    assert distribute((Track(capped), Track(Length.fr(1))), 20).extents == (4, 16)
    shrunk = distribute(
        (
            Track(Length.fr(1)),
            Track(Length.auto(), 10),
            Track(Length.percent(50)),
            Track(Length.cells(10)),
        ),
        30,
    )
    assert shrunk.extents == (0, 5, 15, 10) and shrunk.shrunk
    assert distribute(
        (Track(Length.cells(10)), Track(Length.cells(10))), 12
    ).extents == (
        6,
        6,
    )
    floor = Length.minmax(Length.cells(10), Bound.cells(8), Bound.cells(10))
    hard = distribute((Track(floor), Track(floor)), 10)
    assert hard.over_constrained and hard.extents == (8, 8)
    gaps = distribute(tuple(Track(Length.auto(), 5) for _ in range(3)), 19, 1)
    assert sum(gaps.extents) + 2 + gaps.trailing_slack == 19
    zero = distribute(
        (Track(Length.cells(5)), Track(Length.auto(), 3), Track(Length.fr(1))),
        0,
    )
    assert zero.extents == (0, 0, 0) and zero.shrunk and not zero.over_constrained
    assert distribute((), 10).trailing_slack == 10


def _random_tracks(rng: random.Random, count: int) -> tuple[Track, ...]:
    tracks: list[Track] = []
    for _ in range(count):
        kind = rng.randrange(4)
        if kind == 0:
            tracks.append(Track(Length.cells(rng.randrange(21))))
        elif kind == 1:
            tracks.append(Track(Length.auto(), rng.randrange(21)))
        elif kind == 2:
            tracks.append(Track(Length.fr(rng.randrange(1, 5))))
        else:
            minimum = rng.randrange(6)
            tracks.append(
                Track(
                    Length.minmax(
                        Length.auto(),
                        Bound.cells(minimum),
                        Bound.cells(minimum + rng.randrange(20)),
                    ),
                    rng.randrange(21),
                )
            )
    return tuple(tracks)


def test_distribution_properties_sum_exact_monotone_and_deterministic() -> None:
    rng = random.Random(0xA901)
    for _ in range(300):
        tracks = _random_tracks(rng, rng.randrange(1, 7))
        gap = rng.randrange(3)
        available = rng.randrange(401)
        result = distribute(tracks, available, gap)
        assert all(extent >= 0 for extent in result.extents)
        if not result.over_constrained:
            assert (
                sum(result.extents) + gap * (len(tracks) - 1) + result.trailing_slack
                == available
            )
        assert result == distribute(tracks, available, gap)

    rng = random.Random(0xA902)
    for _ in range(300):
        tracks = _random_tracks(rng, rng.randrange(1, 7))
        gap = rng.randrange(3)
        base = rng.randrange(200)
        small = distribute(tracks, base, gap)
        large = distribute(tracks, base + 1, gap)
        assert all(
            bigger >= smaller for smaller, bigger in zip(small.extents, large.extents)
        )


def test_box_fallback_and_collapse_epoch_contract() -> None:
    box = BoxModel(border=EdgeSizes.uniform(1))
    dot = resolve_box(rect(0, 0, 1, 1), box)
    assert dot.collapsed and dot.presentation is CollapsePresentation.DOT
    border = resolve_box(rect(0, 0, 4, 2), box)
    assert border.collapsed and border.presentation is CollapsePresentation.BORDER_ONLY
    healthy = resolve_box(rect(0, 0, 4, 3), box)
    assert not healthy.collapsed and healthy.content == rect(1, 1, 2, 1)
    margined = resolve_box(
        rect(0, 0, 10, 10),
        BoxModel(EdgeSizes.uniform(2), EdgeSizes.uniform(1), EdgeSizes.uniform(1)),
    )
    assert margined.bordered == rect(2, 2, 6, 6)
    assert margined.content == rect(4, 4, 2, 2)

    assert below_min_size(Size(19, 5)) and below_min_size(Size(20, 4))
    assert not below_min_size(DEFAULT_MIN_SIZE)
    assert centered_message_rect(Size(20, 5), 18) == rect(1, 2, 18, 1)
    assert centered_message_rect(Size(10, 3), 18) == rect(0, 1, 10, 1)
    tracker = CollapseTracker()
    assert tracker.note("w", 7, True)
    assert not tracker.note("w", 7, True)
    assert not tracker.note("w", 7, False)
    assert tracker.note("w", 8, True)


def test_all_overflow_policies_and_reduced_motion() -> None:
    measured, arranged = Size(50, 3), Size(10, 1)
    assert resolve_overflow(
        OverflowPolicy.CLIP, OverflowPolicy.CLIP, measured, arranged
    ).clipped_x
    wrapped = resolve_overflow(
        OverflowPolicy.WRAP, OverflowPolicy.WRAP, measured, arranged
    )
    assert wrapped.reflowed and not wrapped.clipped_x and wrapped.clipped_y
    ellipsis = resolve_overflow(
        OverflowPolicy.ELLIPSIS,
        OverflowPolicy.CLIP,
        measured,
        arranged,
        EllipsisPlacement.MIDDLE,
    )
    assert ellipsis.ellipsis and ellipsis.ellipsis_placement is EllipsisPlacement.MIDDLE
    assert resolve_overflow(
        OverflowPolicy.SCROLL, OverflowPolicy.SCROLL, measured, arranged
    ).scrolled
    moving = resolve_overflow(
        OverflowPolicy.MARQUEE, OverflowPolicy.CLIP, measured, arranged
    )
    assert not moving.ellipsis and not moving.marquee_static
    reduced = resolve_overflow(
        OverflowPolicy.MARQUEE,
        OverflowPolicy.CLIP,
        measured,
        arranged,
        reduced_motion=True,
    )
    assert reduced.ellipsis and reduced.marquee_static
    strict = resolve_overflow(
        OverflowPolicy.STRICT_ERROR, OverflowPolicy.CLIP, measured, arranged
    )
    assert strict.error and strict.detail and strict.clipped_x
    none = resolve_overflow(
        OverflowPolicy.STRICT_ERROR,
        OverflowPolicy.STRICT_ERROR,
        Size(5, 1),
        Size(10, 1),
    )
    assert not none.overflowed and not none.error


def test_stack_policies_visibility_box_and_cross_alignment() -> None:
    policy = StackLayout(tracks=[Length.cells(3), Length.auto(), Length.fr(1)])
    root = MockContainer("root", policy)
    root.add_leaf("header", Size(5, 5))
    root.add_leaf("content", Size(5, 2))
    root.add_leaf("footer", Size(5, 5))
    ctx = context()
    root.measure(ctx, Size(40, 10))
    root.arrange(ctx, rect(0, 0, 40, 10))
    assert [child.arranged_rect for child in root.children] == [
        rect(0, 0, 40, 3),
        rect(0, 3, 40, 2),
        rect(0, 5, 40, 5),
    ]

    policy = StackLayout(
        Axis.HORIZONTAL,
        [Length.cells(5), Length.fr(1), Length.fr(1)],
        gap=1,
    )
    row = MockContainer("row", policy)
    for name in "abc":
        row.add_leaf(name, Size(2, 2))
    row.measure(ctx, Size(21, 4))
    row.arrange(ctx, rect(0, 0, 21, 4))
    assert [child.arranged_rect for child in row.children] == [
        rect(0, 0, 5, 4),
        rect(6, 0, 7, 4),
        rect(14, 0, 7, 4),
    ]

    clamped = MockContainer(
        "clamped", StackLayout(tracks=[Length.fr(1)], cross_fill=False)
    )
    clamped.add_leaf("narrow", Size(4, 2))
    clamped.measure(ctx, Size(40, 10))
    clamped.arrange(ctx, rect(0, 0, 40, 10))
    assert clamped.children[0].arranged_rect == rect(0, 0, 4, 10)

    visible = MockContainer(
        "visible",
        StackLayout(tracks=[Length.fr(1), Length.fr(1), Length.fr(1)], gap=1),
    )
    visible.add_leaf("a", Size(1, 1))
    hidden = visible.add_leaf("b", Size(1, 1))
    hidden.visibility_value = Visibility.HIDDEN
    collapsed = visible.add_leaf("c", Size(1, 1))
    collapsed.visibility_value = Visibility.COLLAPSED
    visible.measure(ctx, Size(30, 8))
    visible.arrange(ctx, rect(0, 0, 30, 8))
    assert [child.arranged_rect for child in visible.children] == [
        rect(0, 0, 30, 4),
        rect(0, 5, 30, 3),
        Rect(),
    ]

    boxed = MockContainer("boxed", StackLayout(tracks=[Length.fill()]))
    boxed.box = BoxModel(
        EdgeSizes.uniform(1), EdgeSizes.uniform(1), EdgeSizes.symmetric(1, 2)
    )
    boxed.add_leaf("only", Size(3, 3))
    boxed.measure(ctx, Size(40, 20))
    boxed.arrange(ctx, rect(0, 0, 40, 20))
    assert boxed.children[0].arranged_rect == rect(4, 3, 32, 14)


def test_dock_overlay_and_scroll_reference_geometry() -> None:
    ctx = context()
    dock = MockContainer("dock", DockLayout([DockEdge.TOP, DockEdge.LEFT]))
    dock.add_leaf("top", Size(9, 2))
    dock.add_leaf("rail", Size(3, 9))
    dock.add_leaf("main", Size(9, 9))
    dock.measure(ctx, Size(40, 10))
    dock.arrange(ctx, rect(0, 0, 40, 10))
    assert [child.arranged_rect for child in dock.children] == [
        rect(0, 0, 40, 2),
        rect(0, 2, 3, 8),
        rect(3, 2, 37, 8),
    ]

    reverse = MockContainer(
        "reverse",
        DockLayout([DockEdge.BOTTOM, DockEdge.RIGHT, DockEdge.FILL]),
    )
    reverse.add_leaf("status", Size(9, 1))
    reverse.add_leaf("gutter", Size(2, 9))
    reverse.add_leaf("body", Size(9, 9))
    reverse.measure(ctx, Size(20, 6))
    reverse.arrange(ctx, rect(0, 0, 20, 6))
    assert [child.arranged_rect for child in reverse.children] == [
        rect(0, 5, 20, 1),
        rect(18, 0, 2, 5),
        rect(0, 0, 18, 5),
    ]

    configured = MockContainer(
        "configured",
        DockLayout(
            [DockEdge.TOP, DockEdge.FILL],
            [Length.percent(25), Length.auto()],
        ),
    )
    configured.add_leaf("band", Size(9, 9))
    configured.add_leaf("body", Size(9, 9))
    configured.measure(ctx, Size(40, 20))
    configured.arrange(ctx, rect(0, 0, 40, 20))
    assert configured.children[0].arranged_rect == rect(0, 0, 40, 5)
    assert configured.children[1].arranged_rect == rect(0, 5, 40, 15)

    overlay = MockContainer(
        "overlay",
        OverlayLayout(
            [
                OverlayPlacement(Point(2, 1), Size(10, 3)),
                OverlayPlacement(Point(35, 8), Size(10, 5)),
            ]
        ),
    )
    overlay.add_leaf("panel", Size(10, 3))
    overlay.add_leaf("corner", Size(10, 5))
    overlay.measure(ctx, Size(40, 10))
    overlay.arrange(ctx, rect(0, 0, 40, 10))
    assert overlay.children[0].arranged_rect == rect(2, 1, 10, 3)
    assert overlay.children[1].arranged_rect == rect(35, 8, 5, 2)

    scroll_policy = ScrollLayout()
    scroll = MockContainer("scroll", scroll_policy)
    scroll.add_leaf("log", Size(60, 100))
    scroll.measure(ctx, Size(40, 10))
    scroll.arrange(ctx, rect(0, 0, 40, 10))
    assert scroll.children[0].arranged_rect == rect(0, 0, 40, 100)
    scroll_policy.set_offsets(0, 25)
    scroll.arrange(ctx, rect(0, 0, 40, 10))
    assert scroll.children[0].arranged_rect == rect(0, -25, 40, 100)
    scroll_policy.set_offsets(0, 9999)
    scroll.arrange(ctx, rect(0, 0, 40, 10))
    assert scroll.children[0].arranged_rect == rect(0, -90, 40, 100)

    horizontal_policy = ScrollLayout(scroll_x=True, scroll_y=False)
    horizontal = MockContainer("horizontal", horizontal_policy)
    wide = horizontal.add_leaf("wide", Size(200, 3))
    horizontal.measure(ctx, Size(40, 10))
    horizontal.arrange(ctx, rect(0, 0, 40, 10))
    assert wide.arranged_rect == rect(0, 0, 200, 10)
    assert wide.last_constraint == Size(ScrollLayout.SCROLLED_AXIS_EXTENT, 10)


def test_flex_grow_shrink_alignment_and_collapsed_children() -> None:
    ctx = context()
    grow = MockContainer(
        "grow",
        FlexLayout(
            gap=1,
            items=[FlexItem(grow=1), FlexItem(grow=2), FlexItem(grow=0)],
        ),
    )
    for identifier in ("one", "two", "fixed"):
        grow.add_leaf(identifier, Size(3, 1))
    assert grow.measure(ctx, Size(20, 4)) == Size(11, 1)
    grow.arrange(ctx, rect(0, 0, 20, 4))
    assert [child.arranged_rect for child in grow.children] == [
        rect(0, 0, 6, 4),
        rect(7, 0, 9, 4),
        rect(17, 0, 3, 4),
    ]

    shrink = MockContainer(
        "shrink",
        FlexLayout(
            items=[
                FlexItem(shrink=1),
                FlexItem(shrink=3),
                FlexItem(shrink=0),
            ]
        ),
    )
    for identifier, basis in (("one", 8), ("two", 8), ("last", 4)):
        shrink.add_leaf(identifier, Size(basis, 1))
    shrink.measure(ctx, Size(12, 2))
    shrink.arrange(ctx, rect(0, 0, 12, 2))
    assert [child.arranged_rect for child in shrink.children] == [
        rect(0, 0, 6, 2),
        rect(6, 0, 2, 2),
        rect(8, 0, 4, 2),
    ]

    aligned = MockContainer(
        "aligned",
        FlexLayout(
            justify=FlexJustify.CENTER,
            align_items=FlexAlign.END,
            items=[FlexItem(align_self=FlexAlign.CENTER), FlexItem(), FlexItem()],
        ),
    )
    aligned.add_leaf("centered", Size(3, 2))
    collapsed = aligned.add_leaf("gone", Size(9, 9))
    collapsed.visibility_value = Visibility.COLLAPSED
    aligned.add_leaf("ended", Size(3, 1))
    aligned.measure(ctx, Size(20, 6))
    aligned.arrange(ctx, rect(0, 0, 20, 6))
    assert [child.arranged_rect for child in aligned.children] == [
        rect(7, 2, 3, 2),
        Rect(),
        rect(10, 5, 3, 1),
    ]


def test_flex_weighted_extents_are_sum_exact_and_monotone() -> None:
    previous = [0, 0, 0]
    for available in range(1, 49):
        policy = FlexLayout(
            items=[
                FlexItem(grow=1, shrink=1),
                FlexItem(grow=3, shrink=3),
                FlexItem(grow=1, shrink=0),
            ]
        )
        root = MockContainer("root", policy)
        for index, basis in enumerate((8, 8, 4)):
            child = root.add_leaf(f"child-{index}", Size(basis, 1))
            child.measure_fn = lambda _available, _self, value=basis: Size(value, 1)
        root.measure(context(), Size(available, 1))
        root.arrange(context(), rect(0, 0, available, 1))
        extents = [child.arranged_rect.size.width for child in root.children]
        assert sum(extents) == available
        assert all(current >= prior for current, prior in zip(extents, previous))
        previous = extents


def test_grid_matrix_spans_inspection_and_bounds() -> None:
    ctx = context()
    matrix = MockContainer(
        "matrix",
        GridLayout(
            columns=[Length.cells(5), Length.fr(1)],
            rows=[Length.cells(2), Length.fr(1)],
            column_gap=1,
            row_gap=1,
        ),
    )
    for identifier in ("a", "b", "c", "d"):
        matrix.add_leaf(identifier, Size(1, 1))
    matrix.measure(ctx, Size(20, 10))
    matrix.arrange(ctx, rect(0, 0, 20, 10))
    assert [child.arranged_rect for child in matrix.children] == [
        rect(0, 0, 5, 2),
        rect(6, 0, 14, 2),
        rect(0, 3, 5, 7),
        rect(6, 3, 14, 7),
    ]

    spanning = MockContainer(
        "spanning",
        GridLayout(
            columns=[Length.auto(), Length.auto(), Length.auto()],
            rows=[Length.auto()],
            placements=[GridPlacement(0, 0, 1, 3)],
        ),
    )
    span = spanning.add_leaf("span", Size(7, 2))
    assert spanning.measure(ctx, Size(7, 2)) == Size(7, 2)
    spanning.arrange(ctx, rect(0, 0, 7, 2))
    assert span.arranged_rect == rect(0, 0, 7, 2)
    assert span.last_constraint == Size(7, 2)

    recorder = LayoutRecorder()
    explicit = MockContainer(
        "explicit",
        GridLayout(
            columns=[Length.cells(3), Length.fr(1), Length.cells(2)],
            rows=[Length.cells(1), Length.fr(1)],
            placements=[GridPlacement(0, 0, 1, 3), GridPlacement(1, 1, 1, 2)],
        ),
    )
    explicit.add_leaf("header", Size(8, 1))
    explicit.add_leaf("body", Size(4, 2))
    explicit.measure(context(recorder), Size(12, 5))
    explicit.arrange(context(recorder), rect(2, 3, 12, 5))
    assert [child.arranged_rect for child in explicit.children] == [
        rect(2, 3, 12, 1),
        rect(5, 4, 9, 4),
    ]
    assert [record.arranged_by for record in recorder.records] == ["grid", "grid"]
    assert recorder.records[1].constraint == Size(9, 4)

    with pytest.raises(ValueError):
        GridPlacement(0, 0, 0, 1)
    with pytest.raises(ValueError):
        GridPlacement(4096, 0)


def test_frame_and_view_stack_contracts() -> None:
    recorder = LayoutRecorder()
    frame = MockContainer("frame", FrameLayout())
    frame.box = BoxModel(border=EdgeSizes.uniform(1), padding=EdgeSizes.symmetric(1, 2))
    content = frame.add_leaf("content", Size(5, 2))
    ctx = context(recorder)
    assert frame.measure(ctx, Size(20, 10)) == Size(11, 6)
    frame.arrange(ctx, rect(3, 4, 20, 10))
    assert content.last_constraint == Size(14, 6)
    assert content.arranged_rect == rect(6, 6, 14, 6)
    assert recorder.records[0].arranged_by == "frame"

    invalid = MockContainer("invalid-frame", FrameLayout())
    invalid.add_leaf("first", Size(1, 1))
    invalid.add_leaf("second", Size(1, 1))
    with pytest.raises(ValueError):
        invalid.measure(context(), Size(10, 5))
    with pytest.raises(ValueError):
        invalid.arrange(context(), rect(0, 0, 10, 5))

    recorder.clear()
    stack = MockContainer("views", ViewStackLayout(active_index=1))
    stack.box = BoxModel(padding=EdgeSizes.uniform(1))
    first = stack.add_leaf("first", Size(3, 2))
    second = stack.add_leaf("second", Size(7, 4))
    assert stack.measure(ctx, Size(12, 8)) == Size(9, 6)
    assert first.last_constraint == Size()
    assert second.last_constraint == Size(10, 6)
    stack.arrange(ctx, rect(2, 3, 12, 8))
    assert first.arranged_rect == rect(3, 4, 0, 0)
    assert second.arranged_rect == rect(3, 4, 10, 6)
    assert [record.arranged_by for record in recorder.records] == [
        "view-stack-inactive",
        "view-stack",
    ]

    out_of_range = MockContainer("bad-view", ViewStackLayout(active_index=1))
    out_of_range.add_leaf("only", Size(1, 1))
    with pytest.raises(ValueError):
        out_of_range.measure(context(), Size(5, 3))
    with pytest.raises(ValueError):
        out_of_range.arrange(context(), rect(0, 0, 5, 3))


def test_split_pane_distribution_resize_and_validation() -> None:
    recorder = LayoutRecorder()
    split_policy = SplitPaneLayout(weights=[1, 2, 1], minima=[2, 3, 1])
    split = MockContainer("split", split_policy)
    for identifier, intrinsic in (
        ("first", Size(2, 1)),
        ("second", Size(3, 2)),
        ("third", Size(1, 1)),
    ):
        split.add_leaf(identifier, intrinsic)
    ctx = context(recorder)
    assert split.measure(ctx, Size(18, 4)) == Size(8, 2)
    split.arrange(ctx, rect(2, 3, 18, 4))
    assert [child.arranged_rect for child in split.children] == [
        rect(2, 3, 4, 4),
        rect(7, 3, 8, 4),
        rect(16, 3, 4, 4),
    ]
    assert split_policy.divider_rects == (rect(6, 3, 1, 4), rect(15, 3, 1, 4))
    assert recorder.records[1].constraint == Size(8, 4)

    vertical_policy = SplitPaneLayout(axis=Axis.VERTICAL, weights=[9, 1], minima=[2, 4])
    vertical = MockContainer("vertical", vertical_policy)
    top = vertical.add_leaf("top", Size(3, 2))
    bottom = vertical.add_leaf("bottom", Size(5, 4))
    vertical.measure(context(), Size(7, 11))
    vertical.arrange(context(), rect(0, 0, 7, 11))
    assert top.arranged_rect == rect(0, 0, 7, 6)
    assert bottom.arranged_rect == rect(0, 7, 7, 4)
    assert vertical_policy.divider_rects == (rect(0, 6, 7, 1),)

    resizing_policy = SplitPaneLayout(weights=[1, 1, 1], minima=[2, 3, 2])
    resizing = MockContainer("resizing", resizing_policy)
    for identifier in ("first", "second", "third"):
        resizing.add_leaf(identifier, Size(1, 1))
    resizing.measure(context(), Size(20, 2))
    resizing.arrange(context(), rect(0, 0, 20, 2))
    assert resizing_policy.arranged_extents == (6, 6, 6)
    assert resizing_policy.resize_divider(0, 3)
    resizing.measure(context(), Size(20, 2))
    resizing.arrange(context(), rect(0, 0, 20, 2))
    assert resizing_policy.arranged_extents == (9, 3, 6)
    assert not resizing_policy.resize_divider(0, 20)
    assert resizing_policy.weights == [9, 3, 6]

    for child_count in (0, 1):
        invalid = MockContainer("invalid-split", SplitPaneLayout())
        if child_count:
            invalid.add_leaf("only", Size(1, 1))
        with pytest.raises(ValueError):
            invalid.measure(context(), Size(8, 2))
        with pytest.raises(ValueError):
            invalid.arrange(context(), rect(0, 0, 8, 2))
    with pytest.raises(ValueError):
        SplitPaneLayout(weights=[0, 1])


def test_container_policy_boundaries_are_bounded_copied_and_atomic() -> None:
    tracks = [Length.cells(2)]
    stack_policy = StackLayout(tracks=tracks)
    tracks[0] = Length.cells(9)
    assert stack_policy.track_for(0) == Length.cells(2)

    weights = [1, 2]
    split_policy = SplitPaneLayout(weights=weights)
    weights[0] = 99
    assert split_policy.weight_for(0) == 1

    with pytest.raises(ArgumentError) as too_many_tracks:
        StackLayout(tracks=[Length.auto()] * 4097)
    assert too_many_tracks.value.context == {
        "maximum_items": 4096,
        "parameter": "tracks",
        "source": "avui.layout.StackLayout",
    }

    with pytest.raises(ArgumentError) as relative_grid_bound:
        GridPlacement(row=4095, row_span=2)
    assert relative_grid_bound.value.context == {
        "maximum_tracks": 4096,
        "parameter": "row_span",
        "source": "avui.layout.GridPlacement",
        "start": 4095,
    }

    root = MockContainer("root", stack_policy)
    root.add_leaf("child", Size(1, 1))
    stack_policy.measure(context(), root, Size(4, 2))
    cached_constraints = tuple(stack_policy._last_constraints)
    with pytest.raises(ArgumentError) as invalid_available:
        stack_policy.measure(context(), root, object())  # type: ignore[arg-type]
    assert invalid_available.value.context == {
        "parameter": "available",
        "source": "avui.layout.StackLayout.measure",
    }
    assert tuple(stack_policy._last_constraints) == cached_constraints

    scroll = ScrollLayout(offset_x=4, offset_y=5)
    with pytest.raises(ArgumentError) as invalid_y:
        scroll.set_offsets(8, object())  # type: ignore[arg-type]
    assert invalid_y.value.context == {
        "maximum": 2**31 - 1,
        "minimum": -(2**31),
        "parameter": "y",
        "source": "avui.layout.ScrollLayout.set_offsets",
    }
    assert (scroll.offset_x, scroll.offset_y) == (4, 5)


def _inspection_fixture() -> MockContainer:
    root = MockContainer("root", StackLayout(tracks=[Length.auto(), Length.fr(1)]))
    root.add_leaf("header", Size(10, 2))
    body = MockContainer("body", DockLayout(edges=[DockEdge.LEFT, DockEdge.FILL]))
    rail = body.add_leaf("rail", Size(6, 9))
    rail.source = "app.avui:14:5"
    body.add_leaf("main", Size(9, 9))
    root.add_container(body)
    return root


def test_layout_engine_inspection_is_complete_and_deterministic() -> None:
    recorder = LayoutRecorder()
    root = _inspection_fixture()
    engine = LayoutEngine(LayoutEngineConfig(min_size=None))
    ctx = LayoutContext(epoch=1, cause=InvalidationCause.INITIAL, recorder=recorder)
    result = engine.run(ctx, root, Size(40, 12))
    assert result.settled
    assert [record.node_id for record in recorder.records] == [
        "root",
        "header",
        "body",
        "rail",
        "main",
    ]
    header, body, rail, main = recorder.records[1:]
    assert header.arranged_by == "stack:vertical"
    assert header.requested_unit == "auto"
    assert header.constraint == Size(40, 12)
    assert header.measured == Size(10, 2)
    assert header.arranged == rect(0, 0, 40, 2)
    assert body.requested_unit == "*"
    assert body.arranged == rect(0, 2, 40, 10)
    assert rail.arranged_by == "dock"
    assert rail.arranged == rect(0, 2, 6, 10)
    assert rail.source_location == "app.avui:14:5"
    assert main.arranged == rect(6, 2, 34, 10)

    serialized = recorder.serialize(1, result.passes)
    second_recorder = LayoutRecorder()
    second = LayoutEngine(LayoutEngineConfig(min_size=None)).run(
        LayoutContext(epoch=1, recorder=second_recorder),
        _inspection_fixture(),
        Size(40, 12),
    )
    assert second.settled
    assert serialized == second_recorder.serialize(1, second.passes)
    payload = json.loads(serialized)
    required = {
        "node",
        "arranged_by",
        "requested_unit",
        "constraint",
        "measured",
        "arranged",
        "content",
        "box",
        "too_small",
        "clipped",
        "overflow",
        "cause",
        "source_location",
        "epoch",
        "pass",
    }
    assert all(required <= record.keys() for record in payload["records"])


class FlipFlop(MockLeaf):
    def __init__(self) -> None:
        super().__init__("flip", Size(0, 1))
        self.measure_fn = self._flip

    @staticmethod
    def _flip(available: Size, self: MockLeaf) -> Size:
        width = self.arranged_rect.size.width
        return Size(
            available.width - 1 if width == available.width else available.width, 1
        )


def _oscillating_root() -> tuple[MockContainer, FlipFlop]:
    root = MockContainer(
        "root", StackLayout(axis=Axis.HORIZONTAL, tracks=[Length.auto()])
    )
    flip = FlipFlop()
    root.add(flip)
    return root, flip


def test_layout_engine_settle_oscillation_fallback_and_gates() -> None:
    stable = MockContainer(
        "stable", StackLayout(tracks=[Length.cells(2), Length.fr(1)])
    )
    stable.add_leaf("a", Size(4, 4))
    stable.add_leaf("b", Size(4, 4))
    result = LayoutEngine(LayoutEngineConfig(min_size=None)).run(
        LayoutContext(epoch=1), stable, Size(30, 10)
    )
    assert result.settled and not result.oscillated and result.passes <= 4
    assert result.geometry["a"] == rect(0, 0, 30, 2)
    assert result.geometry["b"] == rect(0, 2, 30, 8)

    root, _flip = _oscillating_root()
    diagnostics: list[OscillationDiagnostic] = []
    engine = LayoutEngine(LayoutEngineConfig(min_size=None))
    engine.set_oscillation_sink(diagnostics.append)
    oscillated = engine.run(LayoutContext(epoch=9), root, Size(20, 5))
    assert oscillated.oscillated and not oscillated.settled
    assert oscillated.passes == 4
    assert len(diagnostics) == 1
    participant = next(
        item for item in diagnostics[0].participants if item.node_id == "flip"
    )
    assert len(participant.samples) == 4
    assert [sample.pass_number for sample in participant.samples] == [1, 2, 3, 4]
    assert participant.samples[0].measured != participant.samples[1].measured
    assert participant.samples[0].arranged != participant.samples[1].arranged
    assert oscillated.geometry["flip"] == participant.samples[0].arranged
    assert diagnostics[0].to_json() == diagnostics[0].to_json()

    root, flip = _oscillating_root()
    engine = LayoutEngine(LayoutEngineConfig(min_size=None))
    flip.measure_fn = lambda _available, _self: Size(7, 1)
    first = engine.run(LayoutContext(epoch=1), root, Size(20, 5))
    assert first.settled and first.geometry["flip"] == rect(0, 0, 7, 5)
    flip.measure_fn = FlipFlop._flip
    second = engine.run(LayoutContext(epoch=2), root, Size(20, 5))
    assert second.oscillated
    assert second.geometry["flip"] == first.geometry["flip"]

    one_pass = LayoutEngine(LayoutEngineConfig(max_passes=0, min_size=None)).run(
        LayoutContext(epoch=1), stable, Size(20, 5)
    )
    assert one_pass.passes == 1 and one_pass.oscillated and not one_pass.settled
    too_small = LayoutEngine().run(LayoutContext(epoch=3), stable, Size(19, 5))
    assert too_small.too_small and too_small.passes == 0 and too_small.epoch == 3


def test_layout_engine_reports_collapsed_widgets_with_exact_epoch() -> None:
    root = MockContainer("root", StackLayout(tracks=[Length.cells(1)]))
    leaf = root.add_leaf("tiny", Size(5, 5))
    leaf.box = BoxModel(border=EdgeSizes.uniform(1))
    collapsed_events: list[tuple[str, int]] = []
    engine = LayoutEngine(LayoutEngineConfig(min_size=None))
    engine.set_collapse_sink(
        lambda identifier, epoch: collapsed_events.append((identifier, epoch))
    )

    context = LayoutContext(epoch=3)
    first = engine.run(context, root, Size(30, 10))
    assert first.collapsed_nodes == ("tiny",)
    assert collapsed_events == [("tiny", 3)]

    same_epoch = engine.run(context, root, Size(30, 10))
    assert same_epoch.collapsed_nodes == ()
    assert collapsed_events == [("tiny", 3)]

    context.epoch = 4
    next_epoch = engine.run(context, root, Size(30, 10))
    assert next_epoch.collapsed_nodes == ("tiny",)
    assert collapsed_events == [("tiny", 3), ("tiny", 4)]


def test_layout_sinks_can_detach_themselves_safely() -> None:
    oscillating, _flip = _oscillating_root()
    engine = LayoutEngine(LayoutEngineConfig(min_size=None))
    diagnostic_calls = 0

    def diagnosed(_diagnostic: OscillationDiagnostic) -> None:
        nonlocal diagnostic_calls
        engine.set_oscillation_sink(None)
        diagnostic_calls += 1

    engine.set_oscillation_sink(diagnosed)
    assert engine.run(LayoutContext(epoch=1), oscillating, Size(20, 5)).oscillated
    assert engine.run(LayoutContext(epoch=2), oscillating, Size(20, 5)).oscillated
    assert diagnostic_calls == 1

    collapsed = MockContainer("root", StackLayout(tracks=[Length.cells(1)]))
    leaf = collapsed.add_leaf("tiny", Size(5, 5))
    leaf.box = BoxModel(border=EdgeSizes.uniform(1))
    collapse_engine = LayoutEngine(LayoutEngineConfig(min_size=None))
    collapse_calls = 0

    def collapsed_sink(_identifier: str, _epoch: int) -> None:
        nonlocal collapse_calls
        collapse_engine.set_collapse_sink(None)
        collapse_calls += 1

    collapse_engine.set_collapse_sink(collapsed_sink)
    assert collapse_engine.run(
        LayoutContext(epoch=3), collapsed, Size(30, 10)
    ).collapsed_nodes
    assert collapse_engine.run(
        LayoutContext(epoch=4), collapsed, Size(30, 10)
    ).collapsed_nodes
    assert collapse_calls == 1
