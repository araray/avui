"""Public container base with positional child ownership."""

from __future__ import annotations

from typing import TYPE_CHECKING

from avui.errors import ArgumentError, WidgetError
from avui.widget.widget import Widget, WidgetConfig

if TYPE_CHECKING:
    from collections.abc import Iterable


MAX_CONTAINER_CHILDREN = 4096


class Container(Widget):
    """A Widget that owns positional children before mount.

    Concrete containers provide layout policy; this base owns the uniform
    constructor and exact-one-parent validation used by every container type.
    """

    def __init__(
        self,
        *children: Widget,
        id: str | None = None,
        _config: WidgetConfig | None = None,
        _type_name: str | None = None,
    ) -> None:
        if len(children) > MAX_CONTAINER_CHILDREN:
            raise WidgetError(
                f"container.children: at most {MAX_CONTAINER_CHILDREN} children "
                "may be constructed at once"
            )
        if any(not isinstance(child, Widget) for child in children):
            raise ArgumentError(
                "container children must be Widget instances",
                parameter="children",
                source="avui.Container",
            )
        if _config is not None:
            if id is not None or _type_name is not None:
                raise WidgetError(
                    "container.construction: _config cannot be combined with "
                    "id or _type_name"
                )
            super().__init__(_config)
        else:
            super().__init__(id=id, type_name=_type_name or type(self).__name__)
        for child in children:
            self.add_child(child)

    def extend(self, children: Iterable[Widget]) -> None:
        """Attach a bounded batch through normal ownership checks."""

        selected = tuple(children)
        if len(self.children) + len(selected) > MAX_CONTAINER_CHILDREN:
            raise WidgetError(
                f"container.children: total children exceed {MAX_CONTAINER_CHILDREN}"
            )
        for child in selected:
            self.add_child(child)
