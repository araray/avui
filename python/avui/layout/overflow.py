"""Pure overflow-policy decisions (AVUI-LAY-008)."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from avui.core import Size
from avui.errors import ArgumentError


class OverflowPolicy(str, Enum):
    CLIP = "clip"
    WRAP = "wrap"
    ELLIPSIS = "ellipsis"
    SCROLL = "scroll"
    MARQUEE = "marquee"
    STRICT_ERROR = "strict-error"


class EllipsisPlacement(str, Enum):
    END = "end"
    START = "start"
    MIDDLE = "middle"


@dataclass(frozen=True, slots=True)
class OverflowDecision:
    policy_x: OverflowPolicy = OverflowPolicy.CLIP
    policy_y: OverflowPolicy = OverflowPolicy.CLIP
    overflow_x: bool = False
    overflow_y: bool = False
    clipped_x: bool = False
    clipped_y: bool = False
    reflowed: bool = False
    ellipsis: bool = False
    ellipsis_placement: EllipsisPlacement = EllipsisPlacement.END
    scrolled: bool = False
    marquee_static: bool = False
    error: bool = False
    detail: str = ""

    @property
    def overflowed(self) -> bool:
        return self.overflow_x or self.overflow_y


@dataclass(frozen=True, slots=True)
class _AxisOutcome:
    clipped: bool = False
    reflowed: bool = False
    ellipsis: bool = False
    scrolled: bool = False
    marquee_static: bool = False


def _apply(
    policy: OverflowPolicy, overflowed: bool, reduced_motion: bool
) -> _AxisOutcome:
    if not overflowed:
        return _AxisOutcome()
    if policy is OverflowPolicy.CLIP:
        return _AxisOutcome(clipped=True)
    if policy is OverflowPolicy.WRAP:
        return _AxisOutcome(reflowed=True)
    if policy is OverflowPolicy.ELLIPSIS:
        return _AxisOutcome(ellipsis=True)
    if policy is OverflowPolicy.SCROLL:
        return _AxisOutcome(scrolled=True)
    if policy is OverflowPolicy.MARQUEE:
        return _AxisOutcome(ellipsis=reduced_motion, marquee_static=reduced_motion)
    return _AxisOutcome(clipped=True)


def resolve_overflow(
    policy_x: OverflowPolicy,
    policy_y: OverflowPolicy,
    measured: Size,
    arranged: Size,
    placement: EllipsisPlacement = EllipsisPlacement.END,
    reduced_motion: bool = False,
) -> OverflowDecision:
    if not isinstance(policy_x, OverflowPolicy) or not isinstance(
        policy_y, OverflowPolicy
    ):
        raise ArgumentError(
            "overflow policies must be OverflowPolicy values",
            parameter="policy_x/policy_y",
            source="avui.layout.resolve_overflow",
        )
    if not isinstance(measured, Size) or not isinstance(arranged, Size):
        raise ArgumentError(
            "overflow resolution requires measured and arranged Size",
            parameter="measured/arranged",
            source="avui.layout.resolve_overflow",
        )
    if not isinstance(placement, EllipsisPlacement):
        raise ArgumentError(
            "ellipsis placement must be an EllipsisPlacement",
            parameter="placement",
            source="avui.layout.resolve_overflow",
        )
    if type(reduced_motion) is not bool:
        raise ArgumentError(
            "reduced_motion must be a boolean",
            parameter="reduced_motion",
            source="avui.layout.resolve_overflow",
        )
    overflow_x = measured.width > arranged.width
    overflow_y = measured.height > arranged.height
    x = _apply(policy_x, overflow_x, reduced_motion)
    y = _apply(policy_y, overflow_y, reduced_motion)
    reflowed = (
        x.reflowed
        or y.reflowed
        or (policy_x in {OverflowPolicy.WRAP} or policy_y in {OverflowPolicy.WRAP})
        and overflow_x
    )
    clipped_y = y.clipped
    if policy_y is OverflowPolicy.WRAP and overflow_y:
        clipped_y = True
        reflowed = True
    strict = (policy_x is OverflowPolicy.STRICT_ERROR and overflow_x) or (
        policy_y is OverflowPolicy.STRICT_ERROR and overflow_y
    )
    detail = (
        f"strict-error: measured {measured.width}x{measured.height} exceeds "
        f"arranged {arranged.width}x{arranged.height}"
        if strict
        else ""
    )
    return OverflowDecision(
        policy_x,
        policy_y,
        overflow_x,
        overflow_y,
        x.clipped,
        clipped_y,
        reflowed,
        x.ellipsis or y.ellipsis,
        placement,
        x.scrolled or y.scrolled,
        x.marquee_static or y.marquee_static,
        strict,
        detail,
    )
