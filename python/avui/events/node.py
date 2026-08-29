"""Shared structural node and hit-test helpers (AVUI-EVT-010)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Protocol

from avui.core import Availability, Enablement, Point, Rect, Visibility


class PointerPolicy(str, Enum):
    AUTO = "auto"
    NONE = "none"
    CHILDREN_ONLY = "children-only"


class EventNode(Protocol):
    @property
    def identifier(self) -> str: ...

    @property
    def type_name(self) -> str: ...

    @property
    def parent(self) -> EventNode | None: ...

    @property
    def children(self) -> Sequence[EventNode]: ...

    @property
    def mounted(self) -> bool: ...

    @property
    def visibility(self) -> Visibility: ...

    @property
    def enablement(self) -> Enablement: ...

    @property
    def availability(self) -> Availability: ...

    @property
    def focusable(self) -> bool: ...

    @property
    def frame_rect(self) -> Rect: ...

    @property
    def pointer_policy(self) -> PointerPolicy: ...

    @property
    def clips_children(self) -> bool: ...

    @property
    def address(self) -> str: ...

    @property
    def activation_command(self) -> str: ...

    @property
    def redacts_text_input(self) -> bool: ...

    def set_pointer_hovered(self, hovered: bool) -> bool: ...


def chain_to(node: EventNode) -> tuple[EventNode, ...]:
    chain: list[EventNode] = []
    current: EventNode | None = node
    while current is not None:
        chain.append(current)
        current = current.parent
    chain.reverse()
    return tuple(chain)


def effectively_visible(node: EventNode) -> bool:
    current: EventNode | None = node
    while current is not None:
        if current.visibility is not Visibility.VISIBLE:
            return False
        current = current.parent
    return True


def within_subtree(node: EventNode, subtree_root: EventNode) -> bool:
    current: EventNode | None = node
    while current is not None:
        if current is subtree_root:
            return True
        current = current.parent
    return False


def preorder(root: EventNode) -> tuple[EventNode, ...]:
    output = [root]
    for child in root.children:
        output.extend(preorder(child))
    return tuple(output)


@dataclass(frozen=True, slots=True)
class HitResult:
    target: EventNode | None = None
    chain: tuple[EventNode, ...] = ()


def _hit_subtree(node: EventNode, point: Point) -> EventNode | None:
    if node.pointer_policy is PointerPolicy.NONE:
        return None
    if not effectively_visible(node) or not node.mounted:
        return None
    inside = node.frame_rect.contains_point(point)
    if node.clips_children and not inside:
        return None
    for child in reversed(tuple(node.children)):
        hit = _hit_subtree(child, point)
        if hit is not None:
            return hit
    if inside and node.pointer_policy is not PointerPolicy.CHILDREN_ONLY:
        return node
    return None


def hit_test(roots: Sequence[EventNode], point: Point) -> HitResult:
    if not isinstance(point, Point):
        raise TypeError("hit testing requires a Point")
    for root in reversed(tuple(roots)):
        target = _hit_subtree(root, point)
        if target is not None:
            return HitResult(target, chain_to(target))
    return HitResult()
