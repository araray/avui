"""Descriptor facade over the native bounded reactive-property system."""

from __future__ import annotations

from collections.abc import Callable
from typing import Generic, TypeVar, cast

from avui.widget.property import (
    InvalidationClass,
    Property,
    PropertyDeclaration,
)
from avui.widget.widget import Widget


T = TypeVar("T")


class Reactive(Generic[T]):
    """Typed descriptor backed by one native :class:`Property` per widget."""

    def __init__(
        self,
        initial: T,
        *,
        invalidation: InvalidationClass = InvalidationClass.PAINT,
        normalize: Callable[[T], T] | None = None,
        serializable: bool = False,
        config_eligible: bool = False,
    ) -> None:
        if initial is None:
            raise TypeError("reactive initial value must have a concrete type")
        self._declaration = PropertyDeclaration(
            type(initial),
            initial,
            normalize=normalize,
            invalidation=invalidation,
            serializable=serializable,
            config_eligible=config_eligible,
        )
        self._name = ""
        self._storage_name = ""

    def __set_name__(self, owner: type[object], name: str) -> None:
        if not isinstance(name, str) or not name:
            raise TypeError("reactive attribute name must be non-empty")
        self._name = name
        self._storage_name = f"__avui_reactive_{name}"

    def _property(self, instance: Widget) -> Property[T]:
        if not isinstance(instance, Widget):
            raise TypeError("reactive attributes require a Widget instance")
        existing = instance.__dict__.get(self._storage_name)
        if existing is None:
            existing = Property(instance.properties, self._name, self._declaration)
            instance.__dict__[self._storage_name] = existing
        if not isinstance(existing, Property):
            raise RuntimeError("reactive descriptor storage was corrupted")
        return cast(Property[T], existing)

    def __get__(self, instance: Widget | None, owner: type[object]) -> T | Reactive[T]:
        del owner
        if instance is None:
            return self
        return self._property(instance).get()

    def __set__(self, instance: Widget, value: T) -> None:
        self._property(instance).set(value)

    def observe(self, instance: Widget, observer: Callable[[T, T], None]) -> int:
        """Observe one instance without exposing descriptor storage."""

        return self._property(instance).add_observer(observer)

    def unobserve(self, instance: Widget, observer_id: int) -> bool:
        return self._property(instance).remove_observer(observer_id)


def reactive(
    initial: T,
    *,
    invalidation: InvalidationClass = InvalidationClass.PAINT,
    normalize: Callable[[T], T] | None = None,
    serializable: bool = False,
    config_eligible: bool = False,
) -> Reactive[T]:
    """Declare a typed widget attribute with native invalidation semantics."""

    return Reactive(
        initial,
        invalidation=invalidation,
        normalize=normalize,
        serializable=serializable,
        config_eligible=config_eligible,
    )
