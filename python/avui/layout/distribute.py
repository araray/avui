"""Integer-only deterministic track distribution (AVUI-LAY-003/004)."""

from __future__ import annotations

from dataclasses import dataclass

from avui.errors import ArgumentError

from .units import Length, LengthKind, resolve_bound

FILL_WEIGHT = 1 << 20


@dataclass(frozen=True, slots=True)
class Track:
    length: Length = Length.auto()
    intrinsic: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.length, Length) or type(self.intrinsic) is not int:
            raise ArgumentError(
                "track requires a Length and integer intrinsic extent",
                parameter="length/intrinsic",
                source="avui.layout.Track",
            )


@dataclass(frozen=True, slots=True)
class Distribution:
    extents: tuple[int, ...]
    trailing_slack: int = 0
    shrunk: bool = False
    over_constrained: bool = False


@dataclass(slots=True)
class _Resolved:
    desired: int = 0
    minimum: int = 0
    cap: int = -1
    weight: int = 0
    claim_weight: int = 0
    kind: LengthKind = LengthKind.CELLS
    elastic: bool = False


def _resolve_track(track: Track, available: int) -> _Resolved:
    length = track.length
    kind = length.effective_kind
    resolved = _Resolved(kind=kind)
    extent = max(available, 0)
    if kind is LengthKind.CELLS:
        desired = length.effective_value
        resolved.claim_weight = length.effective_value
    elif kind is LengthKind.PERCENT:
        desired = length.effective_value * extent // 100
        resolved.claim_weight = length.effective_value
    elif kind is LengthKind.AUTO:
        desired = max(track.intrinsic, 0)
        resolved.claim_weight = desired
    elif kind is LengthKind.FR:
        resolved.elastic = True
        resolved.weight = length.effective_value
        desired = 0
    elif kind is LengthKind.FILL:
        resolved.elastic = True
        resolved.weight = FILL_WEIGHT
        desired = 0
    else:
        raise AssertionError("minmax must be unwrapped")
    if length.kind is LengthKind.MINMAX:
        minimum = resolve_bound(length.minimum, available)
        maximum = resolve_bound(length.maximum, available)
        desired = min(max(desired, minimum), maximum)
        resolved.minimum = min(minimum, desired)
        if resolved.elastic:
            resolved.cap = max(maximum, desired)
    resolved.desired = max(desired, 0)
    if resolved.elastic:
        resolved.desired = resolved.minimum
        if resolved.cap >= 0:
            resolved.cap = max(resolved.cap, resolved.minimum)
    return resolved


def _apportion(
    extents: list[int],
    indexes: list[int],
    weights: list[int],
    caps: list[int],
    cells: int,
) -> int:
    counters = [0] * len(indexes)
    capped = [False] * len(indexes)
    total_weight = 0
    for offset, index in enumerate(indexes):
        if weights[offset] <= 0 or (
            caps[offset] >= 0 and extents[index] >= caps[offset]
        ):
            capped[offset] = True
        else:
            total_weight += weights[offset]
    while cells > 0 and total_weight > 0:
        pick = -1
        for offset, weight in enumerate(weights):
            if capped[offset]:
                continue
            counters[offset] += weight
            if pick < 0 or counters[offset] > counters[pick]:
                pick = offset
        if pick < 0:
            break
        counters[pick] -= total_weight
        extents[indexes[pick]] += 1
        cells -= 1
        if caps[pick] >= 0 and extents[indexes[pick]] >= caps[pick]:
            capped[pick] = True
            total_weight -= weights[pick]
    return cells


def distribute(
    tracks: list[Track] | tuple[Track, ...], available: int, gap: int = 0
) -> Distribution:
    if type(available) is not int or type(gap) is not int:
        raise ArgumentError(
            "distribution extent and gap must be integers",
            parameter="available/gap",
            source="avui.layout.distribute",
        )
    if any(not isinstance(track, Track) for track in tracks):
        raise ArgumentError(
            "distribution tracks must be Track values",
            parameter="tracks",
            source="avui.layout.distribute",
        )
    count = len(tracks)
    extents = [0] * count
    available = max(available, 0)
    gap = max(gap, 0)
    gap_total = gap * (count - 1) if count else 0
    track_space = max(available - gap_total, 0)
    resolved = [_resolve_track(track, available) for track in tracks]
    if gap_total > available:
        return Distribution(
            tuple(item.minimum for item in resolved), over_constrained=True
        )

    remaining = track_space
    over = False
    shrunk = False
    over_constrained = False
    for kind in (
        LengthKind.CELLS,
        LengthKind.PERCENT,
        LengthKind.AUTO,
        LengthKind.FR,
    ):
        indexes = [
            index
            for index, item in enumerate(resolved)
            if (item.elastic and kind is LengthKind.FR)
            or (not item.elastic and item.kind is kind)
        ]
        if not indexes:
            continue
        minimum_sum = sum(resolved[index].minimum for index in indexes)
        desired_sum = sum(resolved[index].desired for index in indexes)
        if over or minimum_sum > remaining:
            if minimum_sum > remaining:
                over_constrained = True
            over = True
            for index in indexes:
                extents[index] = resolved[index].minimum
            continue
        if desired_sum <= remaining:
            for index in indexes:
                extents[index] = resolved[index].desired
            remaining -= desired_sum
            continue
        shrunk = True
        weights: list[int] = []
        caps: list[int] = []
        for index in indexes:
            item = resolved[index]
            extents[index] = item.minimum
            weight = item.claim_weight
            if weight <= 0 and item.desired > item.minimum:
                weight = 1
            weights.append(weight)
            caps.append(item.desired)
        _apportion(
            extents,
            indexes,
            weights,
            caps,
            remaining - minimum_sum,
        )
        remaining = 0
        over = True

    trailing_slack = 0
    if not over_constrained and remaining > 0:
        indexes = [
            index
            for index, item in enumerate(resolved)
            if item.elastic and item.weight > 0
        ]
        trailing_slack = _apportion(
            extents,
            indexes,
            [resolved[index].weight for index in indexes],
            [resolved[index].cap for index in indexes],
            remaining,
        )
    return Distribution(tuple(extents), trailing_slack, shrunk, over_constrained)
