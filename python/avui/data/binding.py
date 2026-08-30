"""Binding declarations, references, diagnostics, and widget endpoints.

This module owns the inert ``avui.binding/v1`` contract and the type-erased
widget-property seam used by the live binding engine (AVUI-DAT-032/037).
Runtime delivery is intentionally layered on top of these value types.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import Enum
import math
from typing import TYPE_CHECKING, Final, TypeAlias, cast

from .backpressure import (
    DEFAULT_BINDING_QUEUE_DEPTH,
    BindingOverflow,
    UpdateMode,
)
from .models import JsonValue, MergePolicy, json_type_name

if TYPE_CHECKING:
    from avui.widget.presentation import DataWidget
    from avui.widget.property import PropertyAssignStatus, PropertyBase
    from avui.widget.widget import Widget


BINDING_SCHEMA: Final = "avui.binding/v1"
DEFAULT_BINDING_WINDOW_SECONDS: Final = 0.05
_MAX_BINDING_JSON_DEPTH: Final = 64
_MAX_BINDING_JSON_NODES: Final = 100_000


class BindingError(RuntimeError):
    """A malformed declaration, reference, or binding endpoint."""


class BindingDirection(str, Enum):
    ONE_WAY = "one-way"
    ONE_WAY_TO_SOURCE = "one-way-to-source"
    TWO_WAY = "two-way"


class NullPolicy(str, Enum):
    SKIP = "skip"
    FALLBACK = "fallback"
    ERROR = "error"


class ErrorPolicy(str, Enum):
    KEEP_LAST_GOOD = "keep-last-good"
    ASSIGN_FALLBACK = "assign-fallback"
    MARK_TARGET_ERROR = "mark-target-error"
    DISABLE_BINDING = "disable-binding"
    FAIL_APPLICATION = "fail-application"


class BindingRefKind(str, Enum):
    PROVIDER = "provider"
    MODEL = "model"
    WIDGET = "widget"


class _NoFallback(Enum):
    TOKEN = "no-fallback"


NO_FALLBACK: Final = _NoFallback.TOKEN
FallbackValue: TypeAlias = JsonValue | _NoFallback


def _json(
    value: object,
    *,
    context: str,
    depth: int = 0,
    nodes: list[int] | None = None,
    active: set[int] | None = None,
) -> JsonValue:
    if nodes is None:
        nodes = [0]
    if active is None:
        active = set()
    nodes[0] += 1
    if depth > _MAX_BINDING_JSON_DEPTH or nodes[0] > _MAX_BINDING_JSON_NODES:
        raise BindingError(f"{context} exceeds the bounded JSON complexity limit")
    if value is None or type(value) in {bool, int, str}:
        return cast(JsonValue, value)
    if type(value) is float:
        if not math.isfinite(value):
            raise BindingError(f"{context} must contain only finite JSON numbers")
        return value
    if type(value) is list:
        identity = id(value)
        if identity in active:
            raise BindingError(f"{context} must not contain cyclic containers")
        active.add(identity)
        try:
            return [
                _json(
                    item,
                    context=f"{context}[{index}]",
                    depth=depth + 1,
                    nodes=nodes,
                    active=active,
                )
                for index, item in enumerate(cast(list[object], value))
            ]
        finally:
            active.remove(identity)
    if type(value) is dict:
        identity = id(value)
        if identity in active:
            raise BindingError(f"{context} must not contain cyclic containers")
        active.add(identity)
        output: dict[str, JsonValue] = {}
        try:
            for key, item in cast(dict[object, object], value).items():
                if not isinstance(key, str):
                    raise BindingError(f"{context} object keys must be strings")
                output[key] = _json(
                    item,
                    context=f"{context}.{key}",
                    depth=depth + 1,
                    nodes=nodes,
                    active=active,
                )
            return output
        finally:
            active.remove(identity)
    raise BindingError(f"{context} contains unsupported value {type(value).__name__!r}")


def _required_string(value: Mapping[str, object], name: str) -> str:
    result = value.get(name)
    if not isinstance(result, str):
        raise BindingError(f"binding declaration: {name!r} (string) is required")
    return result


def _optional_string(value: Mapping[str, object], name: str, default: str) -> str:
    result = value.get(name, default)
    if not isinstance(result, str):
        raise BindingError(f"binding declaration: {name!r} must be a string")
    return result


def _positive_integer(value: Mapping[str, object], name: str, default: int) -> int:
    result = value.get(name, default)
    if type(result) is not int or result <= 0:
        raise BindingError(f"binding declaration: {name!r} must be a positive integer")
    return result


def _positive_number(value: Mapping[str, object], name: str, default: float) -> float:
    result = value.get(name, default)
    if type(result) not in {int, float}:
        raise BindingError(
            f"binding declaration: {name!r} must be a positive finite number"
        )
    try:
        number = float(cast(int | float, result))
    except OverflowError as error:
        raise BindingError(
            f"binding declaration: {name!r} must be a positive finite number"
        ) from error
    if not math.isfinite(number) or number <= 0:
        raise BindingError(
            f"binding declaration: {name!r} must be a positive finite number"
        )
    return number


def _enum_value(enum_type: type[Enum], value: object, *, field_name: str) -> Enum:
    if not isinstance(value, str):
        raise BindingError(f"binding declaration: {field_name!r} must be a string")
    try:
        return enum_type(value)
    except ValueError as error:
        raise BindingError(
            f"binding declaration: invalid {field_name} {value!r}"
        ) from error


@dataclass(frozen=True, slots=True)
class SourceLocation:
    file: str = ""
    line: int = 0
    column: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.file, str):
            raise TypeError("binding source file must be a string")
        for name in ("line", "column"):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError(f"binding source {name} must be non-negative")

    def to_json(self) -> dict[str, JsonValue]:
        return {"file": self.file, "line": self.line, "column": self.column}

    @classmethod
    def from_json(cls, value: object) -> SourceLocation:
        if type(value) is not dict:
            raise BindingError("binding declaration: 'location' must be an object")
        location = cast(dict[str, object], value)
        file = location.get("file", "")
        line = location.get("line", 0)
        column = location.get("column", 0)
        if not isinstance(file, str):
            raise BindingError("binding declaration: location file must be a string")
        if type(line) is not int or line < 0:
            raise BindingError(
                "binding declaration: location line must be non-negative"
            )
        if type(column) is not int or column < 0:
            raise BindingError(
                "binding declaration: location column must be non-negative"
            )
        return cls(file, line, column)


@dataclass(frozen=True, slots=True)
class BindingDeclaration:
    id: str
    source: str
    target: str
    type: str = ""
    direction: BindingDirection = BindingDirection.ONE_WAY
    transform: tuple[str, ...] = ()
    on_null: NullPolicy = NullPolicy.SKIP
    fallback: FallbackValue = NO_FALLBACK
    on_error: ErrorPolicy = ErrorPolicy.KEEP_LAST_GOOD
    disable_after: int = 1
    merge: MergePolicy | None = None
    stale_after: float | None = None
    update_mode: UpdateMode = UpdateMode.LATEST_VALUE
    sample_n: int = 1
    update_window_seconds: float = DEFAULT_BINDING_WINDOW_SECONDS
    queue_depth: int = DEFAULT_BINDING_QUEUE_DEPTH
    queue_overflow: BindingOverflow = BindingOverflow.COALESCE_LATEST
    validate: dict[str, JsonValue] | None = field(default=None, repr=False)
    location: SourceLocation | None = None

    def __post_init__(self) -> None:
        for name in ("id", "source", "target", "type"):
            if not isinstance(getattr(self, name), str):
                raise TypeError(f"binding declaration {name} must be a string")
        if not self.id:
            raise BindingError("binding declaration: 'id' must not be empty")
        if not isinstance(self.direction, BindingDirection):
            raise TypeError("binding direction must be typed")
        if not isinstance(self.transform, tuple) or any(
            not isinstance(item, str) for item in self.transform
        ):
            raise TypeError("binding transform chain must be a tuple of strings")
        if not isinstance(self.on_null, NullPolicy):
            raise TypeError("binding null policy must be typed")
        if not isinstance(self.on_error, ErrorPolicy):
            raise TypeError("binding error policy must be typed")
        if self.merge is not None and not isinstance(self.merge, MergePolicy):
            raise TypeError("binding merge policy must be typed")
        if not isinstance(self.update_mode, UpdateMode):
            raise TypeError("binding update mode must be typed")
        if not isinstance(self.queue_overflow, BindingOverflow):
            raise TypeError("binding queue overflow policy must be typed")
        for name in ("disable_after", "sample_n", "queue_depth"):
            value = getattr(self, name)
            if type(value) is not int or value <= 0:
                raise BindingError(
                    f"binding declaration: {name} must be a positive integer"
                )
        object.__setattr__(
            self,
            "update_window_seconds",
            _positive_number(
                {"update window": self.update_window_seconds},
                "update window",
                DEFAULT_BINDING_WINDOW_SECONDS,
            ),
        )
        if self.stale_after is not None:
            if type(self.stale_after) not in {int, float}:
                raise BindingError(
                    "binding declaration: stale_after must be a positive "
                    "finite number of seconds"
                )
            try:
                stale_after = float(self.stale_after)
            except OverflowError as error:
                raise BindingError(
                    "binding declaration: stale_after must be a positive "
                    "finite number of seconds"
                ) from error
            if not math.isfinite(stale_after) or stale_after <= 0:
                raise BindingError(
                    "binding declaration: stale_after must be a positive "
                    "finite number of seconds"
                )
            object.__setattr__(self, "stale_after", stale_after)
        if self.fallback is not NO_FALLBACK:
            object.__setattr__(
                self, "fallback", _json(self.fallback, context="binding fallback")
            )
        if self.validate is not None:
            copied = _json(self.validate, context="binding validate")
            if not isinstance(copied, dict):
                raise BindingError("binding declaration: 'validate' must be an object")
            object.__setattr__(self, "validate", copied)
        if self.location is not None and not isinstance(self.location, SourceLocation):
            raise TypeError("binding location must be a SourceLocation")
        if self.on_null is NullPolicy.FALLBACK and not self.has_fallback:
            raise BindingError(
                "binding declaration: on_null fallback requires a declared "
                "'fallback' value"
            )
        if self.on_error is ErrorPolicy.ASSIGN_FALLBACK and not self.has_fallback:
            raise BindingError(
                "binding declaration: on_error assign-fallback requires a "
                "declared 'fallback' value"
            )

    @property
    def has_fallback(self) -> bool:
        return self.fallback is not NO_FALLBACK

    def to_json(self) -> dict[str, JsonValue]:
        output: dict[str, JsonValue] = {
            "$schema": BINDING_SCHEMA,
            "id": self.id,
            "source": self.source,
            "target": self.target,
            "direction": self.direction.value,
            "transform": list(self.transform),
            "on_null": self.on_null.value,
            "on_error": self.on_error.value,
            "disable_after": self.disable_after,
            "update": {
                "mode": self.update_mode.value,
            },
            "queue": {
                "depth": self.queue_depth,
                "overflow": self.queue_overflow.value,
            },
        }
        if self.type:
            output["type"] = self.type
        update = cast(dict[str, JsonValue], output["update"])
        if self.update_mode is UpdateMode.SAMPLE_EVERY_N:
            update["n"] = self.sample_n
        elif self.update_mode is UpdateMode.WINDOW:
            update["window"] = self.update_window_seconds
        if self.has_fallback:
            output["fallback"] = _json(self.fallback, context="binding fallback")
        if self.merge is not None:
            output["merge"] = self.merge.value
        if self.stale_after is not None:
            output["stale_after"] = self.stale_after
        if self.validate is not None:
            output["validate"] = _json(self.validate, context="binding validate")
        if self.location is not None:
            output["location"] = self.location.to_json()
        return output

    @classmethod
    def from_json(cls, value: object) -> BindingDeclaration:
        if type(value) is not dict:
            raise BindingError("binding declaration: must be an object")
        declaration = cast(dict[str, object], value)
        schema = declaration.get("$schema", BINDING_SCHEMA)
        if schema != BINDING_SCHEMA:
            raise BindingError(
                f"binding declaration: unsupported schema {schema!r} "
                f"(expected {BINDING_SCHEMA!r})"
            )
        transforms = declaration.get("transform", [])
        if type(transforms) is not list:
            raise BindingError(
                "binding declaration: 'transform' must be an array of names/expressions"
            )
        if any(not isinstance(item, str) for item in transforms):
            raise BindingError("binding declaration: transform entries must be strings")
        update = declaration.get("update", {})
        if type(update) is not dict:
            raise BindingError("binding declaration: 'update' must be an object")
        queue = declaration.get("queue", {})
        if type(queue) is not dict:
            raise BindingError("binding declaration: 'queue' must be an object")
        validate = declaration.get("validate")
        if validate is not None and type(validate) is not dict:
            raise BindingError("binding declaration: 'validate' must be an object")
        stale_after = declaration.get("stale_after")
        declared_type = _optional_string(declaration, "type", "")
        if "type" in declaration and not declared_type:
            raise BindingError("binding declaration: 'type' must not be empty")
        update_mode = cast(
            UpdateMode,
            _enum_value(
                UpdateMode,
                update.get("mode", UpdateMode.LATEST_VALUE.value),
                field_name="update mode",
            ),
        )
        if update_mode is UpdateMode.SAMPLE_EVERY_N and "n" not in update:
            raise BindingError(
                "binding declaration: sample-every-N update mode requires 'n'"
            )
        if update_mode is UpdateMode.WINDOW and "window" not in update:
            raise BindingError(
                "binding declaration: window update mode requires 'window'"
            )
        source = _required_string(declaration, "source")
        target = _required_string(declaration, "target")
        parse_binding_ref(source)
        parse_binding_ref(target)
        fallback: FallbackValue = (
            _json(declaration["fallback"], context="binding fallback")
            if "fallback" in declaration
            else NO_FALLBACK
        )
        merge: MergePolicy | None = None
        if "merge" in declaration:
            merge = cast(
                MergePolicy,
                _enum_value(MergePolicy, declaration["merge"], field_name="merge"),
            )
        return cls(
            id=_required_string(declaration, "id"),
            source=source,
            target=target,
            type=declared_type,
            direction=cast(
                BindingDirection,
                _enum_value(
                    BindingDirection,
                    declaration.get("direction", BindingDirection.ONE_WAY.value),
                    field_name="direction",
                ),
            ),
            transform=tuple(cast(list[str], transforms)),
            on_null=cast(
                NullPolicy,
                _enum_value(
                    NullPolicy,
                    declaration.get("on_null", NullPolicy.SKIP.value),
                    field_name="on_null",
                ),
            ),
            fallback=fallback,
            on_error=cast(
                ErrorPolicy,
                _enum_value(
                    ErrorPolicy,
                    declaration.get("on_error", ErrorPolicy.KEEP_LAST_GOOD.value),
                    field_name="on_error",
                ),
            ),
            disable_after=_positive_integer(declaration, "disable_after", 1),
            merge=merge,
            stale_after=cast(float | None, stale_after),
            update_mode=update_mode,
            sample_n=_positive_integer(update, "n", 1),
            update_window_seconds=_positive_number(
                update,
                "window",
                DEFAULT_BINDING_WINDOW_SECONDS,
            ),
            queue_depth=_positive_integer(queue, "depth", DEFAULT_BINDING_QUEUE_DEPTH),
            queue_overflow=cast(
                BindingOverflow,
                _enum_value(
                    BindingOverflow,
                    queue.get("overflow", BindingOverflow.COALESCE_LATEST.value),
                    field_name="queue overflow",
                ),
            ),
            validate=cast(dict[str, JsonValue] | None, validate),
            location=(
                SourceLocation.from_json(declaration["location"])
                if "location" in declaration
                else None
            ),
        )


@dataclass(frozen=True, slots=True)
class BindingRef:
    kind: BindingRefKind
    id: str
    path: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.kind, BindingRefKind):
            raise TypeError("binding reference kind must be typed")
        if not isinstance(self.id, str) or not self.id:
            raise BindingError("binding reference object id must not be empty")
        if not isinstance(self.path, str):
            raise TypeError("binding reference path must be a string")

    def node(self) -> str:
        suffix = f".{self.path}" if self.path else ""
        return f"{self.kind.value}:{self.id}{suffix}"


def parse_binding_ref(text: str) -> BindingRef:
    if not isinstance(text, str):
        raise TypeError("binding reference must be a string")
    namespace, separator, remainder = text.partition(":")
    if not separator:
        raise BindingError(
            f"binding reference {text!r}: missing namespace (provider:/model:/widget:)"
        )
    try:
        kind = BindingRefKind(namespace)
    except ValueError as error:
        raise BindingError(
            f"binding reference {text!r}: unknown namespace {namespace!r}"
        ) from error
    identifier, dot, path = remainder.partition(".")
    if not identifier:
        raise BindingError(f"binding reference {text!r}: empty object id")
    if dot and not path:
        raise BindingError(f"binding reference {text!r}: empty property path")
    return BindingRef(kind, identifier, path if dot else "")


@dataclass(frozen=True, slots=True)
class BindingErrorRecord:
    binding_id: str
    source: str
    target: str
    received_type: str
    expected_type: str
    policy: ErrorPolicy
    message: str
    location: SourceLocation | None = None
    transform_name: str | None = None
    transform_index: int | None = None
    sample_sequence: int | None = None

    def __post_init__(self) -> None:
        for name in (
            "binding_id",
            "source",
            "target",
            "received_type",
            "expected_type",
            "message",
        ):
            if not isinstance(getattr(self, name), str):
                raise TypeError(f"binding error {name} must be a string")
        if not isinstance(self.policy, ErrorPolicy):
            raise TypeError("binding error policy must be typed")
        if self.location is not None and not isinstance(self.location, SourceLocation):
            raise TypeError("binding error location must be a SourceLocation")
        if self.transform_name is not None and not isinstance(self.transform_name, str):
            raise TypeError("binding error transform name must be a string")
        for name in ("transform_index", "sample_sequence"):
            value = getattr(self, name)
            if value is not None and (type(value) is not int or value < 0):
                raise ValueError(f"binding error {name} must be non-negative")

    def to_json(self) -> dict[str, JsonValue]:
        output: dict[str, JsonValue] = {
            "binding_id": self.binding_id,
            "source": self.source,
            "target": self.target,
            "received_type": self.received_type,
            "expected_type": self.expected_type,
            "policy": self.policy.value,
            "message": self.message,
        }
        if self.location is not None:
            output["location"] = self.location.to_json()
        if self.transform_name is not None:
            output["transform"] = self.transform_name
        if self.transform_index is not None:
            output["transform_index"] = self.transform_index
        if self.sample_sequence is not None:
            output["sample_sequence"] = self.sample_sequence
        return output


AssignProperty: TypeAlias = Callable[[JsonValue], "PropertyAssignStatus"]
ReadProperty: TypeAlias = Callable[[], JsonValue]
ObserveProperty: TypeAlias = Callable[[Callable[[], None]], int]
UnobserveProperty: TypeAlias = Callable[[int], bool]


@dataclass(frozen=True, slots=True)
class PropertyAdapter:
    type: str
    assign: AssignProperty
    current: ReadProperty
    observe: ObserveProperty | None = None
    unobserve: UnobserveProperty | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.type, str) or not self.type:
            raise BindingError("property adapter type must be non-empty")
        for name in ("assign", "current"):
            if not callable(getattr(self, name)):
                raise TypeError(f"property adapter {name} must be callable")
        if (self.observe is None) != (self.unobserve is None):
            raise BindingError(
                "property adapter observe and unobserve must be supplied together"
            )
        if self.observe is not None and not callable(self.observe):
            raise TypeError("property adapter observe must be callable")
        if self.unobserve is not None and not callable(self.unobserve):
            raise TypeError("property adapter unobserve must be callable")


def make_property_adapter(property: PropertyBase) -> PropertyAdapter:
    from avui.widget.property import PropertyBase

    if not isinstance(property, PropertyBase):
        raise TypeError("property adapter requires a PropertyBase")
    effective_type = json_type_name(property.value_json())
    if effective_type == "null":
        effective_type = "any"
    return PropertyAdapter(
        effective_type,
        property.assign_json,
        property.value_json,
        property.add_erased_observer,
        property.remove_erased_observer,
    )


@dataclass(slots=True)
class _WidgetBindingEntry:
    widget: Widget
    properties: dict[str, PropertyAdapter] = field(default_factory=dict)


class WidgetBindingRegistry:
    """Explicit bindable-property exposure for live widget endpoints."""

    def __init__(self) -> None:
        self._widgets: dict[str, _WidgetBindingEntry] = {}

    def register_widget(self, identifier: str, widget: Widget) -> None:
        from avui.widget.widget import Widget

        if not isinstance(identifier, str) or not identifier:
            raise BindingError("widget binding registry: id must be non-empty")
        if not isinstance(widget, Widget):
            raise TypeError("widget binding registry requires a Widget")
        if identifier != widget.identifier:
            raise BindingError(
                "widget binding registry: id "
                f"{identifier!r} does not match widget id {widget.identifier!r}"
            )
        existing = self._widgets.get(identifier)
        if existing is not None:
            raise BindingError(
                f"widget binding registry: duplicate widget {identifier!r}"
            )
        self._widgets[identifier] = _WidgetBindingEntry(widget)

    def unregister_widget(self, identifier: str) -> bool:
        if not isinstance(identifier, str):
            raise TypeError("widget binding registry id must be a string")
        return self._widgets.pop(identifier, None) is not None

    def expose(
        self, identifier: str, property_name: str, adapter: PropertyAdapter
    ) -> None:
        if not isinstance(identifier, str):
            raise TypeError("widget binding registry id must be a string")
        if not isinstance(property_name, str) or not property_name:
            raise BindingError(
                "widget binding registry: property name must be non-empty"
            )
        if not isinstance(adapter, PropertyAdapter):
            raise TypeError("widget binding registry requires a PropertyAdapter")
        entry = self._widgets.get(identifier)
        if entry is None:
            raise BindingError(
                f"widget binding registry: unknown widget {identifier!r}"
            )
        entry.properties[property_name] = adapter

    def widget(self, identifier: str) -> Widget | None:
        if not isinstance(identifier, str):
            raise TypeError("widget binding registry id must be a string")
        entry = self._widgets.get(identifier)
        return None if entry is None else entry.widget

    def data_widget(self, identifier: str) -> DataWidget | None:
        from avui.widget.presentation import DataWidget

        widget = self.widget(identifier)
        return widget if isinstance(widget, DataWidget) else None

    def property(self, identifier: str, property_name: str) -> PropertyAdapter | None:
        if not isinstance(property_name, str):
            raise TypeError("widget binding registry property must be a string")
        entry = self._widgets.get(identifier)
        return None if entry is None else entry.properties.get(property_name)

    def widget_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._widgets))


__all__ = [
    "BINDING_SCHEMA",
    "NO_FALLBACK",
    "BindingDeclaration",
    "BindingDirection",
    "BindingError",
    "BindingErrorRecord",
    "BindingRef",
    "BindingRefKind",
    "ErrorPolicy",
    "NullPolicy",
    "PropertyAdapter",
    "SourceLocation",
    "WidgetBindingRegistry",
    "make_property_adapter",
    "parse_binding_ref",
]
