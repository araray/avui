"""Property tests for geometry, damage tracking, and track distribution.

Covers AVUI-TEST-003 / PY-030 property portion for geometry/layout/
distribution/damage. Seeds, bounds, and replay instructions: see
``_harness``.
"""

from __future__ import annotations

from _harness import (
    Gen,
    Integers,
    Lists,
    SampledFrom,
    Tuples,
    for_all,
)

from avui.geometry import Point, Rect, Size, viewport_rect
from avui.layout import Bound, Length, LengthKind, Track, distribute
from avui.render import DamageSet

RECT_DIM = Integers(-32, 32)
EXTENT = Integers(0, 32)


class Rects(Gen[Rect]):
    """Half-open rectangles inside a modest coordinate window."""

    _FIELDS = ("x", "y", "width", "height")

    def draw(self, rng) -> Rect:
        return Rect.from_xywh(
            rng.randint(-32, 32),
            rng.randint(-32, 32),
            rng.randint(0, 32),
            rng.randint(0, 32),
        )

    def shrink(self, value: Rect):
        for name in self._FIELDS:
            current = getattr(value.origin if name in {"x", "y"} else value.size, name)
            generator = RECT_DIM if name in {"x", "y"} else EXTENT
            for replacement in generator.shrink(current):
                x = value.origin.x if name != "x" else replacement
                y = value.origin.y if name != "y" else replacement
                width = value.size.width if name != "width" else replacement
                height = value.size.height if name != "height" else replacement
                try:
                    yield Rect.from_xywh(x, y, width, height)
                except ValueError:
                    continue


def test_rect_intersection_and_union_invariants() -> None:
    """Intersection/union obey their lattice laws for half-open rects."""

    def check(pair: tuple[Rect, Rect]) -> None:
        a, b = pair
        intersection = a.intersection(b)
        assert intersection == b.intersection(a)
        assert a.intersects(b) == b.intersects(a)
        assert a.intersects(b) == (not intersection.empty)
        if not intersection.empty:
            assert a.contains_rect(intersection)
            assert b.contains_rect(intersection)
            assert intersection.area <= min(a.area, b.area)
        union = a.bounding_union(b)
        if not a.empty:
            assert union.contains_rect(a)
        if not b.empty:
            assert union.contains_rect(b)
        assert union.area >= max(a.area, b.area)
        assert not a.empty or not a.contains_rect(a)
        if not a.empty:
            assert a.contains_rect(a)
        # transitivity of containment
        if a.contains_rect(b) and b.contains_rect(a):
            assert a == b

    for_all(Tuples(Rects(), Rects()), check, label="geometry/rect lattice")


def test_rect_point_containment_agrees_with_bounds() -> None:
    """contains_point is exactly the half-open interval test."""

    def check(pair: tuple[Rect, Point]) -> None:
        rect, point = pair
        expected = (
            rect.left <= point.x < rect.right and rect.top <= point.y < rect.bottom
        )
        if rect.empty:
            expected = False
        assert rect.contains_point(point) == expected

    gen = Tuples(Rects(), Tuples(RECT_DIM, RECT_DIM).map(lambda t: Point(*t)))
    for_all(gen, check, label="geometry/point containment")


def test_damage_set_covers_every_added_rect() -> None:
    """Every clipped added rectangle stays covered by the damage union."""

    def check(case: tuple[int, int, tuple[Rect, ...]]) -> None:
        width, height, rects = case
        viewport = Size(width, height)
        damage = DamageSet(viewport)
        clipped: list[Rect] = []
        for rect in rects:
            inside = rect.intersection(viewport_rect(viewport))
            if not inside.empty:
                clipped.append(inside)
            damage.add(rect)
            if not damage.full:
                assert len(damage.rects) <= DamageSet.MAX_RECTS
                assert 100 * damage.damaged_area <= 60 * width * height
        for rect in clipped:
            for point in _sample_points(rect):
                assert _covered(damage, point), (rect, point, damage.rects)
        if not damage.full:
            assert damage.damaged_area <= width * height
        copied = damage.copy()
        assert copied.rects == damage.rects and copied.full == damage.full
        damage.reset()
        assert damage.empty

    gen = Tuples(
        Integers(1, 24), Integers(1, 24), Lists(Rects(), 0, 24)
    )
    for_all(gen, check, label="damage/coverage invariant")


def _sample_points(rect: Rect) -> list[Point]:
    return [
        Point(rect.left, rect.top),
        Point(rect.right - 1, rect.top),
        Point(rect.left, rect.bottom - 1),
        Point(rect.right - 1, rect.bottom - 1),
        Point(
            rect.left + rect.size.width // 2,
            rect.top + rect.size.height // 2,
        ),
    ]


def _covered(damage: DamageSet, point: Point) -> bool:
    if damage.full:
        return True
    return any(rect.contains_point(point) for rect in damage.rects)


def test_damage_set_promotes_to_full_when_saturated() -> None:
    """Enough distinct damage pushes the set into full-viewport mode."""

    def check(case: tuple[int, int, int]) -> None:
        width, height, count = case
        damage = DamageSet(Size(width, height))
        area = width * height
        for index in range(count):
            damage.add(
                Rect.from_xywh(
                    (index * 3) % width,
                    (index * 7) % height,
                    max(area // 64, 1),
                    1,
                )
            )
        if damage.full:
            assert damage.rects == (viewport_rect(Size(width, height)),)
            assert damage.damaged_area == area
        else:
            assert 100 * damage.damaged_area <= 60 * area
            assert len(damage.rects) <= DamageSet.MAX_RECTS

    gen = Tuples(Integers(1, 40), Integers(1, 40), Integers(0, 40))
    for_all(gen, check, label="damage/promotion bound")


class _TrackGen(Gen[Track]):
    """Random layout tracks across all length kinds."""

    def draw(self, rng) -> Track:
        kind = rng.randrange(6)
        if kind == 0:
            return Track(Length.cells(rng.randint(0, 32)))
        if kind == 1:
            return Track(Length.percent(rng.randint(0, 200)))
        if kind == 2:
            return Track(Length.fr(rng.randint(1, 8)))
        if kind == 3:
            return Track(Length.auto(), intrinsic=rng.randint(0, 32))
        if kind == 4:
            return Track(Length.fill())
        inner = Length.cells(rng.randint(0, 32))
        low = rng.randint(0, 16)
        high = low + rng.randint(0, 32)
        return Track(
            Length.minmax(inner, Bound.cells(low), Bound.cells(high)),
            intrinsic=rng.randint(0, 16),
        )

    def shrink(self, value: Track):
        for replacement in Integers(0, 32).shrink(value.intrinsic):
            yield Track(value.length, intrinsic=replacement)
        # Shrink fixed-cell, fr, and percent extents toward zero where the
        # length kind exposes a plain integer value.
        kind = value.length.effective_kind
        if kind in {LengthKind.CELLS, LengthKind.FR, LengthKind.PERCENT}:
            for smaller in Integers(0, max(value.length.effective_value, 0)).shrink(
                value.length.effective_value
            ):
                rebuilt = {
                    LengthKind.CELLS: lambda v: Length.cells(v),
                    LengthKind.FR: lambda v: Length.fr(max(v, 1)),
                    LengthKind.PERCENT: lambda v: Length.percent(v),
                }[kind](smaller)
                yield Track(rebuilt, intrinsic=value.intrinsic)


def test_distribution_respects_available_space() -> None:
    """Extents are non-negative and never exceed the available track space."""

    def check(case: tuple[tuple[Track, ...], int, int]) -> None:
        tracks, available, gap = case
        count = len(tracks)
        track_space = max(available - gap * (count - 1), 0)
        result = distribute(tracks, available, gap)
        assert len(result.extents) == count
        assert all(extent >= 0 for extent in result.extents)
        if not result.over_constrained:
            assert sum(result.extents) + result.trailing_slack <= track_space
        assert result.trailing_slack >= 0

    gen = Tuples(Lists(_TrackGen(), 0, 6), Integers(0, 64), Integers(0, 8))
    for_all(gen, check, label="layout/distribution space bound")


def test_single_cell_track_distribution_is_exact() -> None:
    """A lone fixed track takes min(cells, available) with exact slack."""

    def check(case: tuple[int, int]) -> None:
        cells, available = case
        result = distribute([Track(Length.cells(cells))], available)
        assert result.extents == (min(cells, available),)
        assert result.trailing_slack == available - result.extents[0]
        assert not result.over_constrained

    for_all(Tuples(EXTENT, EXTENT), check, label="layout/cells exactness")


def test_single_percent_track_distribution_is_exact() -> None:
    """A lone percent track resolves to floor(value * available / 100), clamped."""

    def check(case: tuple[int, int]) -> None:
        percent, available = case
        result = distribute([Track(Length.percent(percent))], available)
        desired = percent * available // 100
        expected = min(desired, available)
        assert result.extents == (expected,)
        assert result.trailing_slack == available - expected
        assert result.shrunk == (desired > available)

    for_all(Tuples(Integers(0, 200), EXTENT), check, label="layout/percent exactness")


def test_single_elastic_track_absorbs_available_space() -> None:
    """A lone fr/fill track claims all available space; caps hold."""

    def check(case: tuple[str, int, int]) -> None:
        kind, weight, available = case
        if kind == "fr":
            track = Track(Length.fr(max(weight, 1)))
        else:
            track = Track(Length.fill())
        result = distribute([track], available)
        assert result.extents == (available,)
        assert result.trailing_slack == 0
        capped = Track(
            Length.minmax(
                Length.fr(1), Bound.cells(0), Bound.cells(min(weight, available))
            )
        )
        clamped = distribute([capped], available)
        assert clamped.extents == (min(weight, available),)
        assert clamped.trailing_slack == available - clamped.extents[0]

    gen = Tuples(SampledFrom(("fr", "fill")), Integers(0, 32), EXTENT)
    for_all(gen, check, label="layout/elastic absorption")
