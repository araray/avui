"""Abstract layout-node contract and pass context (AVUI-LAY-005/010)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Sequence

from avui.core import Rect, Size, Visibility

from .box import BoxModel
from .overflow import EllipsisPlacement, OverflowPolicy

if TYPE_CHECKING:
    from .inspect import LayoutRecorder


class Axis(str, Enum):
    HORIZONTAL = "horizontal"
    VERTICAL = "vertical"


def cross_axis(axis: Axis) -> Axis:
    if not isinstance(axis, Axis):
        raise TypeError("layout axis must be an Axis")
    return Axis.VERTICAL if axis is Axis.HORIZONTAL else Axis.HORIZONTAL


def extent_on(size: Size, axis: Axis) -> int:
    if not isinstance(size, Size) or not isinstance(axis, Axis):
        raise TypeError("extent_on requires Size and Axis values")
    return size.width if axis is Axis.HORIZONTAL else size.height


class InvalidationCause(str, Enum):
    INITIAL = "initial"
    MOUNT = "mount"
    UNMOUNT = "unmount"
    RESIZE = "resize"
    STYLE_CHANGE = "style-change"
    CONTENT_CHANGE = "content-change"
    THEME_CHANGE = "theme-change"
    EXPLICIT = "explicit"


@dataclass(slots=True)
class LayoutContext:
    epoch: int = 0
    pass_number: int = 0
    cause: InvalidationCause = InvalidationCause.INITIAL
    reduced_motion: bool = False
    recorder: LayoutRecorder | None = None

    def __post_init__(self) -> None:
        if type(self.epoch) is not int or self.epoch < 0:
            raise ValueError("layout epoch must be non-negative")
        if type(self.pass_number) is not int or self.pass_number < 0:
            raise ValueError("layout pass number must be non-negative")
        if not isinstance(self.cause, InvalidationCause):
            raise TypeError("layout cause must be an InvalidationCause")
        if type(self.reduced_motion) is not bool:
            raise TypeError("reduced_motion must be a boolean")


class LayoutNode(ABC):
    @property
    @abstractmethod
    def identifier(self) -> str: ...

    @property
    @abstractmethod
    def visibility(self) -> Visibility: ...

    @abstractmethod
    def measure(self, context: LayoutContext, available: Size) -> Size: ...

    @abstractmethod
    def arrange(self, context: LayoutContext, frame: Rect) -> None: ...

    @property
    @abstractmethod
    def measured_size(self) -> Size: ...

    @property
    @abstractmethod
    def arranged_rect(self) -> Rect: ...

    @property
    @abstractmethod
    def children(self) -> Sequence[LayoutNode]: ...

    @property
    def box_model(self) -> BoxModel:
        return BoxModel()

    def overflow_policy(self, axis: Axis) -> OverflowPolicy:
        if not isinstance(axis, Axis):
            raise TypeError("layout axis must be an Axis")
        return OverflowPolicy.CLIP

    @property
    def ellipsis_placement(self) -> EllipsisPlacement:
        return EllipsisPlacement.END

    @property
    def collapsed(self) -> bool:
        return False

    @property
    def source_location(self) -> str:
        return ""
