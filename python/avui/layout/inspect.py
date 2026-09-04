"""Deterministic layout derivation records (AVUI-LAY-010)."""

from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any

from avui.core import Point, Rect, Size
from avui.errors import ArgumentError

from .box import BoxModel, EdgeSizes
from .node import InvalidationCause
from .overflow import OverflowDecision


def _size(value: Size) -> dict[str, int]:
    return {"width": value.width, "height": value.height}


def _point(value: Point) -> dict[str, int]:
    return {"x": value.x, "y": value.y}


def _rect(value: Rect) -> dict[str, Any]:
    return {"origin": _point(value.origin), "size": _size(value.size)}


def _edges(value: EdgeSizes) -> dict[str, int]:
    return {
        "top": value.top,
        "right": value.right,
        "bottom": value.bottom,
        "left": value.left,
    }


def _overflow(value: OverflowDecision) -> dict[str, Any]:
    return {
        "policy_x": value.policy_x.value,
        "policy_y": value.policy_y.value,
        "overflow_x": value.overflow_x,
        "overflow_y": value.overflow_y,
        "clipped_x": value.clipped_x,
        "clipped_y": value.clipped_y,
        "reflowed": value.reflowed,
        "ellipsis": value.ellipsis,
        "ellipsis_placement": value.ellipsis_placement.value,
        "scrolled": value.scrolled,
        "marquee_static": value.marquee_static,
        "error": value.error,
        "detail": value.detail,
    }


@dataclass(frozen=True, slots=True)
class LayoutRecord:
    node_id: str
    arranged_by: str
    requested_unit: str | None
    constraint: Size
    measured: Size
    arranged: Rect
    content: Rect
    box: BoxModel = BoxModel()
    too_small: bool = False
    clipped: bool = False
    overflow: OverflowDecision = OverflowDecision()
    cause: InvalidationCause = InvalidationCause.INITIAL
    source_location: str = ""
    epoch: int = 0
    pass_number: int = 0

    def __post_init__(self) -> None:
        if not self.node_id or not self.arranged_by:
            raise ArgumentError(
                "layout records require node and arranger names",
                parameter="node_id/arranged_by",
                source="avui.layout.LayoutRecord",
            )
        if self.requested_unit is not None and not isinstance(self.requested_unit, str):
            raise ArgumentError(
                "requested layout unit must be a string or None",
                parameter="requested_unit",
                source="avui.layout.LayoutRecord",
            )
        if not isinstance(self.cause, InvalidationCause):
            raise ArgumentError(
                "layout record cause must be an InvalidationCause",
                parameter="cause",
                source="avui.layout.LayoutRecord",
            )
        if type(self.epoch) is not int or self.epoch < 0:
            raise ArgumentError(
                "layout record epoch must be non-negative",
                parameter="epoch",
                source="avui.layout.LayoutRecord",
                context={"minimum": 0},
            )
        if type(self.pass_number) is not int or self.pass_number < 0:
            raise ArgumentError(
                "layout record pass must be non-negative",
                parameter="pass_number",
                source="avui.layout.LayoutRecord",
                context={"minimum": 0},
            )

    def to_json(self) -> dict[str, Any]:
        return {
            "node": self.node_id,
            "arranged_by": self.arranged_by,
            "requested_unit": self.requested_unit,
            "constraint": _size(self.constraint),
            "measured": _size(self.measured),
            "arranged": _rect(self.arranged),
            "content": _rect(self.content),
            "box": {
                "margin": _edges(self.box.margin),
                "border": _edges(self.box.border),
                "padding": _edges(self.box.padding),
            },
            "too_small": self.too_small,
            "clipped": self.clipped,
            "overflow": _overflow(self.overflow),
            "cause": self.cause.value,
            "source_location": self.source_location or None,
            "epoch": self.epoch,
            "pass": self.pass_number,
        }


class LayoutRecorder:
    def __init__(self) -> None:
        self._records: list[LayoutRecord] = []

    @property
    def records(self) -> tuple[LayoutRecord, ...]:
        return tuple(self._records)

    def record(self, record: LayoutRecord) -> None:
        if not isinstance(record, LayoutRecord):
            raise ArgumentError(
                "layout recorder accepts LayoutRecord values",
                parameter="record",
                source="avui.layout.LayoutRecorder.record",
            )
        self._records.append(record)

    def clear(self) -> None:
        self._records.clear()

    def to_json(self, epoch: int, pass_number: int) -> dict[str, Any]:
        if type(epoch) is not int or epoch < 0:
            raise ArgumentError(
                "inspection epoch must be non-negative",
                parameter="epoch",
                source="avui.layout.LayoutRecorder.to_json",
                context={"minimum": 0},
            )
        if type(pass_number) is not int or pass_number < 0:
            raise ArgumentError(
                "inspection pass must be non-negative",
                parameter="pass_number",
                source="avui.layout.LayoutRecorder.to_json",
                context={"minimum": 0},
            )
        return {
            "epoch": epoch,
            "pass": pass_number,
            "records": [record.to_json() for record in self._records],
        }

    def serialize(self, epoch: int, pass_number: int) -> str:
        return json.dumps(
            self.to_json(epoch, pass_number),
            sort_keys=True,
            separators=(",", ":"),
        )

    def __len__(self) -> int:
        return len(self._records)
