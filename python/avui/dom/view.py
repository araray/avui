"""Public View owner for one widget root."""

from __future__ import annotations

from uuid import uuid4

from avui.errors import ArgumentError, LifecycleError, WidgetError
from avui.widget.widget import Widget


class View:
    """One presentation identity and its exactly-one widget root."""

    def __init__(
        self,
        root: Widget,
        *,
        id: str | None = None,
        title: str = "",
    ) -> None:
        if not isinstance(root, Widget):
            raise ArgumentError(
                "View root must be a Widget",
                parameter="root",
                source="avui.View",
            )
        if root.parent is not None or root.tree is not None:
            raise WidgetError("view.root: root must be an unowned, unmounted Widget")
        if id is not None and (not isinstance(id, str) or not id):
            raise LifecycleError("view.identity: id must be non-empty text")
        if not isinstance(title, str):
            raise ArgumentError(
                "View title must be text",
                parameter="title",
                source="avui.View",
            )
        self._id = id or f"view-{uuid4().hex}"
        self._id_generated = id is None
        self._title = title
        self._root = root
        self._owner: object | None = None

    @property
    def id(self) -> str:
        return self._id

    @property
    def id_is_generated(self) -> bool:
        return self._id_generated

    @property
    def title(self) -> str:
        return self._title

    @property
    def root(self) -> Widget:
        return self._root

    @property
    def owned(self) -> bool:
        return self._owner is not None

    def _claim(self, owner: object) -> None:
        if self._owner is not None and self._owner is not owner:
            raise LifecycleError(
                f"view.ownership: View {self._id!r} already belongs to an Application"
            )
        self._owner = owner
