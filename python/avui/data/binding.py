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

from avui.errors import ArgumentError, BindingError as BindingError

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
MAX_BINDING_TEXT_BYTES: Final = 4_096
MAX_BINDING_ERROR_TEXT_BYTES: Final = 16_384
MAX_BINDING_TRANSFORMS: Final = 4_096
MAX_BINDING_QUEUE_DEPTH: Final = 1_000_000
MAX_WIDGET_BINDINGS: Final = 65_536
MAX_WIDGET_BINDING_PROPERTIES: Final = 4_096
MAX_BINDING_JSON_BYTES: Final = 16 * 1024 * 1024
_MAX_BINDING_JSON_DEPTH: Final = 64
_MAX_BINDING_JSON_NODES: Final = 100_000
_MAX_UINT32: Final = 2**32 - 1
_MAX_UINT64: Final = 2**64 - 1
_MAX_INT64: Final = 2**63 - 1
_MIN_JSON_INTEGER: Final = -(2**63)
_MAX_JSON_INTEGER: Final = _MAX_UINT64
_MAX_BINDING_SECONDS: Final = _MAX_INT64 / 1000.0


def _binding_argument(
    message: str,
    parameter: str,
    source: str,
    *,
    context: Mapping[str, object] | None = None,
) -> ArgumentError:
    return ArgumentError(
        message,
        parameter=parameter,
        source=source,
        context=context,
    )


def _binding_text(
    value: object,
    parameter: str,
    source: str,
    *,
    allow_empty: bool = True,
    maximum_bytes: int = MAX_BINDING_TEXT_BYTES,
) -> str:
    if not isinstance(value, str) or (not allow_empty and not value):
        qualifier = "text" if allow_empty else "non-empty text"
        raise _binding_argument(
            f"binding {parameter} must be {qualifier}",
            parameter,
            source,
        )
    if "\x00" in value:
        raise _binding_argument(
            f"binding {parameter} must not contain NUL",
            parameter,
            source,
        )
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError as error:
        raise _binding_argument(
            f"binding {parameter} must contain valid Unicode text",
            parameter,
            source,
        ) from error
    if len(encoded) > maximum_bytes:
        raise _binding_argument(
            f"binding {parameter} exceeds its byte bound",
            parameter,
            source,
            context={"maximum_bytes": maximum_bytes},
        )
    return value


def _binding_integer(
    value: object,
    parameter: str,
    source: str,
    *,
    minimum: int = 0,
    maximum: int = _MAX_UINT32,
) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise _binding_argument(
            f"binding {parameter} is outside its integer domain",
            parameter,
            source,
            context={"minimum": minimum, "maximum": maximum},
        )
    return value


def _binding_number(
    value: object,
    parameter: str,
    source: str,
    *,
    maximum: float = _MAX_BINDING_SECONDS,
) -> float:
    if type(value) not in {int, float}:
        raise _binding_argument(
            f"binding {parameter} must be a positive finite number",
            parameter,
            source,
            context={"minimum_exclusive": 0, "maximum": maximum},
        )
    try:
        selected = float(cast(int | float, value))
    except OverflowError as error:
        raise _binding_argument(
            f"binding {parameter} must be a positive finite number",
            parameter,
            source,
            context={"minimum_exclusive": 0, "maximum": maximum},
        ) from error
    if (
        not math.isfinite(selected)
        or not 0 < selected <= maximum
        or math.ceil(selected * 1000.0) > _MAX_INT64
    ):
        raise _binding_argument(
            f"binding {parameter} must be a positive finite number",
            parameter,
            source,
            context={"minimum_exclusive": 0, "maximum": maximum},
        )
    return selected


def _declaration_text(value: object, parameter: str, *, allow_empty: bool) -> str:
    if not isinstance(value, str) or (not allow_empty and not value):
        qualifier = "string" if allow_empty else "non-empty string"
        raise BindingError(f"binding declaration: {parameter!r} must be a {qualifier}")
    if "\x00" in value:
        raise BindingError(f"binding declaration: {parameter!r} must not contain NUL")
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError as error:
        raise BindingError(
            f"binding declaration: {parameter!r} must contain valid Unicode"
        ) from error
    if len(encoded) > MAX_BINDING_TEXT_BYTES:
        raise BindingError(
            f"binding declaration: {parameter!r} exceeds "
            f"{MAX_BINDING_TEXT_BYTES} UTF-8 bytes"
        )
    return value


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
    bytes_used: list[int] | None = None,
    active: set[int] | None = None,
) -> JsonValue:
    if nodes is None:
        nodes = [0]
    if bytes_used is None:
        bytes_used = [0]
    if active is None:
        active = set()
    nodes[0] += 1
    if depth > _MAX_BINDING_JSON_DEPTH or nodes[0] > _MAX_BINDING_JSON_NODES:
        raise BindingError(f"{context} exceeds the bounded JSON complexity limit")
    if value is None:
        bytes_used[0] += 4
        return None
    if type(value) is bool:
        bytes_used[0] += 5
        return value
    if type(value) is int:
        if not _MIN_JSON_INTEGER <= value <= _MAX_JSON_INTEGER:
            raise BindingError(f"{context} integer is outside the JSON domain")
        bytes_used[0] += len(str(value))
        if bytes_used[0] > MAX_BINDING_JSON_BYTES:
            raise BindingError(f"{context} exceeds the bounded JSON byte limit")
        return value
    if type(value) is str:
        try:
            encoded = value.encode("utf-8")
        except UnicodeEncodeError as error:
            raise BindingError(f"{context} must contain valid Unicode text") from error
        bytes_used[0] += len(encoded)
        if bytes_used[0] > MAX_BINDING_JSON_BYTES:
            raise BindingError(f"{context} exceeds the bounded JSON byte limit")
        return cast(JsonValue, value)
    if type(value) is float:
        if not math.isfinite(value):
            raise BindingError(f"{context} must contain only finite JSON numbers")
        bytes_used[0] += 24
        if bytes_used[0] > MAX_BINDING_JSON_BYTES:
            raise BindingError(f"{context} exceeds the bounded JSON byte limit")
        return value
    if type(value) is list:
        bytes_used[0] += 2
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
                    bytes_used=bytes_used,
                    active=active,
                )
                for index, item in enumerate(cast(list[object], value))
            ]
        finally:
            active.remove(identity)
    if type(value) is dict:
        bytes_used[0] += 2
        identity = id(value)
        if identity in active:
            raise BindingError(f"{context} must not contain cyclic containers")
        active.add(identity)
        output: dict[str, JsonValue] = {}
        try:
            for key, item in cast(dict[object, object], value).items():
                if not isinstance(key, str):
                    raise BindingError(f"{context} object keys must be strings")
                try:
                    bytes_used[0] += len(key.encode("utf-8"))
                except UnicodeEncodeError as error:
                    raise BindingError(
                        f"{context} object keys must contain valid Unicode"
                    ) from error
                if bytes_used[0] > MAX_BINDING_JSON_BYTES:
                    raise BindingError(f"{context} exceeds the bounded JSON byte limit")
                output[key] = _json(
                    item,
                    context=f"{context}.{key}",
                    depth=depth + 1,
                    nodes=nodes,
                    bytes_used=bytes_used,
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
    return _declaration_text(result, name, allow_empty=True)


def _optional_string(value: Mapping[str, object], name: str, default: str) -> str:
    result = value.get(name, default)
    if not isinstance(result, str):
        raise BindingError(f"binding declaration: {name!r} must be a string")
    return _declaration_text(result, name, allow_empty=True)


def _positive_integer(
    value: Mapping[str, object],
    name: str,
    default: int,
    *,
    maximum: int = _MAX_UINT32,
) -> int:
    result = value.get(name, default)
    if type(result) is not int or not 1 <= result <= maximum:
        raise BindingError(f"binding declaration: {name!r} must be a positive integer")
    return result


def _positive_number(
    value: Mapping[str, object],
    name: str,
    default: float,
    *,
    maximum: float = _MAX_BINDING_SECONDS,
) -> float:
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
    if (
        not math.isfinite(number)
        or not 0 < number <= maximum
        or math.ceil(number * 1000.0) > _MAX_INT64
    ):
        raise BindingError(
            f"binding declaration: {name!r} must be a positive finite number"
        )
    return number


def _enum_value(enum_type: type[Enum], value: object, *, field_name: str) -> Enum:
    if not isinstance(value, str):
        raise BindingError(f"binding declaration: {field_name!r} must be a string")
    value = _declaration_text(value, field_name, allow_empty=False)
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
        source = "avui.data.SourceLocation"
        _binding_text(self.file, "file", source)
        for name in ("line", "column"):
            _binding_integer(
                getattr(self, name),
                name,
                source,
                maximum=_MAX_UINT32,
            )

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
        _declaration_text(file, "location.file", allow_empty=True)
        if type(line) is not int or not 0 <= line <= _MAX_UINT32:
            raise BindingError(
                "binding declaration: location line must be a non-negative uint32"
            )
        if type(column) is not int or not 0 <= column <= _MAX_UINT32:
            raise BindingError(
                "binding declaration: location column must be a non-negative uint32"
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
        source = "avui.data.BindingDeclaration"
        for name in ("id", "source", "target", "type"):
            _binding_text(getattr(self, name), name, source)
        if not self.id:
            raise BindingError("binding declaration: 'id' must not be empty")
        if not isinstance(self.direction, BindingDirection):
            raise _binding_argument(
                "binding direction must be a BindingDirection",
                "direction",
                source,
            )
        if not isinstance(self.transform, tuple):
            raise _binding_argument(
                "binding transform chain must be a tuple",
                "transform",
                source,
            )
        if len(self.transform) > MAX_BINDING_TRANSFORMS:
            raise _binding_argument(
                "binding transform chain exceeds its item bound",
                "transform",
                source,
                context={"maximum_items": MAX_BINDING_TRANSFORMS},
            )
        selected_transforms: list[str] = []
        for index, item in enumerate(self.transform):
            selected_transforms.append(
                _binding_text(item, f"transform[{index}]", source)
            )
        object.__setattr__(self, "transform", tuple(selected_transforms))
        if not isinstance(self.on_null, NullPolicy):
            raise _binding_argument(
                "binding null policy must be a NullPolicy",
                "on_null",
                source,
            )
        if not isinstance(self.on_error, ErrorPolicy):
            raise _binding_argument(
                "binding error policy must be an ErrorPolicy",
                "on_error",
                source,
            )
        if self.merge is not None and not isinstance(self.merge, MergePolicy):
            raise _binding_argument(
                "binding merge policy must be a MergePolicy or None",
                "merge",
                source,
            )
        if not isinstance(self.update_mode, UpdateMode):
            raise _binding_argument(
                "binding update mode must be an UpdateMode",
                "update_mode",
                source,
            )
        if not isinstance(self.queue_overflow, BindingOverflow):
            raise _binding_argument(
                "binding queue overflow policy must be a BindingOverflow",
                "queue_overflow",
                source,
            )
        _binding_integer(
            self.disable_after,
            "disable_after",
            source,
            minimum=1,
            maximum=_MAX_UINT32,
        )
        _binding_integer(
            self.sample_n,
            "sample_n",
            source,
            minimum=1,
            maximum=_MAX_UINT32,
        )
        _binding_integer(
            self.queue_depth,
            "queue_depth",
            source,
            minimum=1,
            maximum=MAX_BINDING_QUEUE_DEPTH,
        )
        object.__setattr__(
            self,
            "update_window_seconds",
            _binding_number(
                self.update_window_seconds,
                "update_window_seconds",
                source,
            ),
        )
        if self.stale_after is not None:
            object.__setattr__(
                self,
                "stale_after",
                _binding_number(
                    self.stale_after,
                    "stale_after",
                    source,
                ),
            )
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
            raise _binding_argument(
                "binding location must be a SourceLocation or None",
                "location",
                source,
            )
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
        if len(declaration) > 64:
            raise BindingError("binding declaration: exceeds the 64-field object bound")
        schema = declaration.get("$schema", BINDING_SCHEMA)
        if not isinstance(schema, str):
            raise BindingError("binding declaration: '$schema' must be a string")
        schema = _declaration_text(schema, "$schema", allow_empty=False)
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
        if len(transforms) > MAX_BINDING_TRANSFORMS:
            raise BindingError(
                "binding declaration: transform chain exceeds "
                f"{MAX_BINDING_TRANSFORMS} entries"
            )
        for index, item in enumerate(transforms):
            if not isinstance(item, str):
                raise BindingError(
                    "binding declaration: transform entries must be strings"
                )
            _declaration_text(item, f"transform[{index}]", allow_empty=True)
        update = declaration.get("update", {})
        if type(update) is not dict:
            raise BindingError("binding declaration: 'update' must be an object")
        if len(update) > 8:
            raise BindingError("binding declaration: 'update' has too many fields")
        queue = declaration.get("queue", {})
        if type(queue) is not dict:
            raise BindingError("binding declaration: 'queue' must be an object")
        if len(queue) > 8:
            raise BindingError("binding declaration: 'queue' has too many fields")
        validate = declaration.get("validate")
        if validate is not None and type(validate) is not dict:
            raise BindingError("binding declaration: 'validate' must be an object")
        stale_after = (
            _positive_number(declaration, "stale_after", 1.0)
            if "stale_after" in declaration
            else None
        )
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
            stale_after=stale_after,
            update_mode=update_mode,
            sample_n=_positive_integer(update, "n", 1),
            update_window_seconds=_positive_number(
                update,
                "window",
                DEFAULT_BINDING_WINDOW_SECONDS,
            ),
            queue_depth=_positive_integer(
                queue,
                "depth",
                DEFAULT_BINDING_QUEUE_DEPTH,
                maximum=MAX_BINDING_QUEUE_DEPTH,
            ),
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
        source = "avui.data.BindingRef"
        if not isinstance(self.kind, BindingRefKind):
            raise _binding_argument(
                "binding reference kind must be a BindingRefKind",
                "kind",
                source,
            )
        _binding_text(self.id, "id", source)
        if not self.id:
            raise BindingError("binding reference object id must not be empty")
        _binding_text(self.path, "path", source)

    def node(self) -> str:
        suffix = f".{self.path}" if self.path else ""
        return f"{self.kind.value}:{self.id}{suffix}"


def parse_binding_ref(text: str) -> BindingRef:
    text = _binding_text(
        text,
        "text",
        "avui.data.parse_binding_ref",
    )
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
        source = "avui.data.BindingErrorRecord"
        for name in (
            "binding_id",
            "source",
            "target",
            "received_type",
            "expected_type",
            "message",
        ):
            maximum_bytes = (
                MAX_BINDING_ERROR_TEXT_BYTES
                if name == "message"
                else MAX_BINDING_TEXT_BYTES
            )
            _binding_text(
                getattr(self, name),
                name,
                source,
                allow_empty=False,
                maximum_bytes=maximum_bytes,
            )
        if not isinstance(self.policy, ErrorPolicy):
            raise _binding_argument(
                "binding error policy must be an ErrorPolicy",
                "policy",
                source,
            )
        if self.location is not None and not isinstance(self.location, SourceLocation):
            raise _binding_argument(
                "binding error location must be a SourceLocation or None",
                "location",
                source,
            )
        if self.transform_name is not None:
            _binding_text(
                self.transform_name,
                "transform_name",
                source,
                allow_empty=False,
            )
        if self.transform_index is not None:
            _binding_integer(
                self.transform_index,
                "transform_index",
                source,
                maximum=MAX_BINDING_TRANSFORMS - 1,
            )
        if self.sample_sequence is not None:
            _binding_integer(
                self.sample_sequence,
                "sample_sequence",
                source,
                maximum=_MAX_UINT64,
            )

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
        source = "avui.data.PropertyAdapter"
        _binding_text(self.type, "type", source)
        if not self.type:
            raise BindingError("property adapter type must be non-empty")
        for name in ("assign", "current"):
            if not callable(getattr(self, name)):
                raise _binding_argument(
                    f"property adapter {name} must be callable",
                    name,
                    source,
                )
        if (self.observe is None) != (self.unobserve is None):
            raise BindingError(
                "property adapter observe and unobserve must be supplied together"
            )
        if self.observe is not None and not callable(self.observe):
            raise _binding_argument(
                "property adapter observe must be callable",
                "observe",
                source,
            )
        if self.unobserve is not None and not callable(self.unobserve):
            raise _binding_argument(
                "property adapter unobserve must be callable",
                "unobserve",
                source,
            )


def make_property_adapter(property: PropertyBase) -> PropertyAdapter:
    from avui.widget.property import PropertyBase

    if not isinstance(property, PropertyBase):
        raise _binding_argument(
            "property adapter requires a PropertyBase",
            "property",
            "avui.data.make_property_adapter",
        )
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

        source = "avui.data.WidgetBindingRegistry.register_widget"
        _binding_text(identifier, "identifier", source)
        if not identifier:
            raise BindingError("widget binding registry: id must be non-empty")
        if not isinstance(widget, Widget):
            raise _binding_argument(
                "widget binding registry requires a Widget",
                "widget",
                source,
            )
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
        if len(self._widgets) >= MAX_WIDGET_BINDINGS:
            raise BindingError("widget binding registry exceeds its widget capacity")
        self._widgets[identifier] = _WidgetBindingEntry(widget)

    def unregister_widget(self, identifier: str) -> bool:
        _binding_text(
            identifier,
            "identifier",
            "avui.data.WidgetBindingRegistry.unregister_widget",
        )
        return self._widgets.pop(identifier, None) is not None

    def expose(
        self, identifier: str, property_name: str, adapter: PropertyAdapter
    ) -> None:
        source = "avui.data.WidgetBindingRegistry.expose"
        _binding_text(identifier, "identifier", source)
        _binding_text(property_name, "property_name", source)
        if not property_name:
            raise BindingError(
                "widget binding registry: property name must be non-empty"
            )
        if not isinstance(adapter, PropertyAdapter):
            raise _binding_argument(
                "widget binding registry requires a PropertyAdapter",
                "adapter",
                source,
            )
        entry = self._widgets.get(identifier)
        if entry is None:
            raise BindingError(
                f"widget binding registry: unknown widget {identifier!r}"
            )
        if (
            property_name not in entry.properties
            and len(entry.properties) >= MAX_WIDGET_BINDING_PROPERTIES
        ):
            raise BindingError(
                "widget binding registry exceeds its per-widget property capacity"
            )
        entry.properties[property_name] = adapter

    def widget(self, identifier: str) -> Widget | None:
        _binding_text(
            identifier,
            "identifier",
            "avui.data.WidgetBindingRegistry.widget",
        )
        entry = self._widgets.get(identifier)
        return None if entry is None else entry.widget

    def data_widget(self, identifier: str) -> DataWidget | None:
        from avui.widget.presentation import DataWidget

        widget = self.widget(identifier)
        return widget if isinstance(widget, DataWidget) else None

    def property(self, identifier: str, property_name: str) -> PropertyAdapter | None:
        source = "avui.data.WidgetBindingRegistry.property"
        _binding_text(identifier, "identifier", source)
        _binding_text(property_name, "property_name", source)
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
