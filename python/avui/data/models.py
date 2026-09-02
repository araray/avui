"""Observable application models and stable keyed collections.

This is the native Python realization of the model foundation from file 06,
Table 7.18 (AVUI-DAT-024/030/031).  Models are independent of providers and
widgets.  Registry-attached notifications travel through the provider/data
runtime lane and coalesce by model; standalone models notify synchronously.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
import builtins
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from enum import Enum
import math
from typing import Protocol, TypeAlias, cast, runtime_checkable
from urllib.parse import quote
import weakref

from avui.errors import ArgumentError, ValidationError
from avui.runtime import (
    Application,
    Lane,
    Message,
    PostResult,
    RuntimeQueue,
    Scheduler,
)

from .buffers import (
    BufferedRecord,
    EvictionPolicy,
    IngestResult,
    MAX_RECORD_CAPACITY,
    RecordBuffer,
    RecordBufferView,
)


JsonScalar: TypeAlias = None | bool | int | float | str
JsonValue: TypeAlias = JsonScalar | list["JsonValue"] | dict[str, "JsonValue"]
JsonObject: TypeAlias = dict[str, JsonValue]
StableKey: TypeAlias = bool | int | float | str
ModelObserver: TypeAlias = Callable[["Model"], None]
ScalarValidator: TypeAlias = Callable[[JsonValue], str | None]
ValidationValidator: TypeAlias = Callable[[JsonValue], str | None]
RecordComparator: TypeAlias = Callable[[JsonObject, JsonObject], bool]
MODEL_NOTIFICATION_RECOVERY_MS = 50


def _model_argument(
    message: str,
    parameter: str,
    source: str,
    *,
    address: str | None = None,
    context: Mapping[str, object] | None = None,
) -> ArgumentError:
    return ArgumentError(
        message,
        parameter=parameter,
        source=source,
        address=address,
        context=context,
    )


@dataclass(frozen=True, slots=True)
class ModelNotificationCounters:
    queue_rejected: int = 0
    recovered: int = 0

    def to_json(self) -> dict[str, int]:
        return {
            "queue_rejected": self.queue_rejected,
            "recovered": self.recovered,
        }


class ModelError(ValidationError):
    """A rejected model declaration, mutation, or registry operation."""


class ModelKind(str, Enum):
    SCALAR = "scalar"
    OBJECT = "object"
    KEYED_LIST = "keyed-list"
    SELECTION = "selection"
    TREE = "tree"
    TABLE = "table"
    VALIDATION = "validation"
    STREAM = "stream"


class MergePolicy(str, Enum):
    REPLACE = "replace"
    APPEND = "append"
    UPSERT = "upsert"


@dataclass(frozen=True, slots=True)
class MergeOutcome:
    applied: int = 0
    malformed: int = 0
    key_collisions: int = 0
    error: str = ""

    def __post_init__(self) -> None:
        for name in ("applied", "malformed", "key_collisions"):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise _model_argument(
                    f"merge outcome {name} must be non-negative",
                    name,
                    "avui.data.MergeOutcome",
                    context={"minimum": 0},
                )
        if not isinstance(self.error, str):
            raise _model_argument(
                "merge outcome error must be a string",
                "error",
                "avui.data.MergeOutcome",
            )

    @property
    def ok(self) -> bool:
        return not self.error


def _is_exact_json(value: object) -> bool:
    if value is None or type(value) in {bool, int, str}:
        return True
    if type(value) is float:
        return math.isfinite(value)
    if type(value) is list:
        return all(_is_exact_json(item) for item in cast(list[object], value))
    if type(value) is dict:
        mapping = cast(dict[object, object], value)
        return all(
            isinstance(key, str) and _is_exact_json(item)
            for key, item in mapping.items()
        )
    return False


def _json(value: object, *, context: str) -> JsonValue:
    if not _is_exact_json(value):
        raise ModelError(f"{context} must be exact finite JSON")
    return cast(JsonValue, deepcopy(value))


def _json_equal(first: JsonValue, second: JsonValue) -> bool:
    if type(first) in {int, float} and type(second) in {int, float}:
        return cast(int | float, first) == cast(int | float, second)
    if type(first) is not type(second):
        return False
    if isinstance(first, list) and isinstance(second, list):
        return len(first) == len(second) and all(
            _json_equal(left, right) for left, right in zip(first, second)
        )
    if isinstance(first, dict) and isinstance(second, dict):
        return first.keys() == second.keys() and all(
            _json_equal(first[key], second[key]) for key in first
        )
    return first == second


def _json_object(value: object, *, context: str) -> JsonObject:
    copied = _json(value, context=context)
    if not isinstance(copied, dict):
        raise ModelError(f"{context} must be an object")
    return copied


def _stable_key(value: object, *, context: str) -> StableKey:
    if type(value) not in {bool, int, float, str}:
        raise ModelError(f"{context} must be a non-null JSON scalar")
    if type(value) is float and not math.isfinite(value):
        raise ModelError(f"{context} must be a finite JSON number")
    return cast(StableKey, deepcopy(value))


def _stable_key_or_none(value: object) -> StableKey | None:
    try:
        return _stable_key(value, context="stable key")
    except ModelError:
        return None


def _key_token(key: StableKey) -> tuple[str, bool | int | float | str]:
    # JSON booleans are not numbers, while Python bool subclasses int.
    if type(key) is bool:
        return ("boolean", key)
    if type(key) in {int, float}:
        # JSON numeric equality intentionally makes 1 and 1.0 one key.
        return ("number", key)
    return ("string", key)


def json_type_matches(value: object, type_name: str) -> bool:
    """Return whether an exact JSON value matches a Schema 7.2 type name."""

    if not isinstance(type_name, str):
        raise _model_argument(
            "JSON type name must be a string",
            "type_name",
            "avui.data.json_type_matches",
        )
    if not _is_exact_json(value):
        return False
    if not type_name or type_name == "any":
        return True
    if type_name == "string":
        return isinstance(value, str)
    if type_name == "int":
        return type(value) is int
    if type_name in {"float", "number"}:
        return type(value) in {int, float}
    if type_name in {"bool", "boolean"}:
        return type(value) is bool
    if type_name == "object":
        return type(value) is dict
    if type_name == "array":
        return type(value) is list
    if type_name == "null":
        return value is None
    return False


def json_type_name(value: object) -> str:
    """Return the diagnostic type spelling for an exact JSON value."""

    if not _is_exact_json(value):
        return "non-json"
    if value is None:
        return "null"
    if type(value) is bool:
        return "bool"
    if type(value) is int:
        return "int"
    if type(value) is float:
        return "float"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    return "object"


@dataclass(frozen=True, slots=True)
class JsonPointerSegment:
    """One decoded RFC 6901 token, resolved against its JSON container."""

    token: str


ModelPathSegment: TypeAlias = str | int | JsonPointerSegment


def split_model_path(path: str) -> tuple[ModelPathSegment, ...]:
    """Parse a dotted/bracket model path or an RFC 6901 JSON Pointer."""

    if not isinstance(path, str):
        raise _model_argument(
            "model path must be a string",
            "path",
            "avui.data.split_model_path",
        )
    if not path:
        return ()
    if path.startswith("/"):
        pointer: list[ModelPathSegment] = []
        for raw in path[1:].split("/"):
            decoded: list[str] = []
            index = 0
            while index < len(raw):
                if raw[index] != "~":
                    decoded.append(raw[index])
                    index += 1
                    continue
                if index + 1 >= len(raw) or raw[index + 1] not in "01":
                    raise ModelError(f"JSON Pointer path: invalid escape in {path!r}")
                decoded.append("~" if raw[index + 1] == "0" else "/")
                index += 2
            pointer.append(JsonPointerSegment("".join(decoded)))
        return tuple(pointer)
    output: list[ModelPathSegment] = []
    index = 0
    expect_segment = True
    while index < len(path):
        if path[index] == ".":
            raise ModelError(f"model path: empty segment in {path!r}")
        if path[index] != "[":
            start = index
            while index < len(path) and path[index] not in ".[":
                index += 1
            field = path[start:index]
            if not field:
                raise ModelError(f"model path: empty segment in {path!r}")
            output.append(field)
            expect_segment = False
        while index < len(path) and path[index] == "[":
            close = path.find("]", index + 1)
            if close < 0:
                raise ModelError(f"model path: unterminated index in {path!r}")
            digits = path[index + 1 : close]
            if not digits or not digits.isascii() or not digits.isdigit():
                raise ModelError(f"model path: non-numeric or empty index in {path!r}")
            output.append(int(digits))
            index = close + 1
            expect_segment = False
        if index == len(path):
            break
        if path[index] != ".":
            raise ModelError(f"model path: malformed separator in {path!r}")
        index += 1
        expect_segment = True
    if expect_segment:
        raise ModelError(f"model path: trailing separator in {path!r}")
    return tuple(output)


_MISSING = object()


def _pointer_index(token: str) -> int | None:
    if (
        not token
        or (len(token) > 1 and token.startswith("0"))
        or not token.isascii()
        or not token.isdigit()
    ):
        return None
    return int(token)


def _path_get(
    root: JsonValue, path: tuple[ModelPathSegment, ...]
) -> JsonValue | object:
    current: JsonValue = root
    for segment in path:
        if isinstance(segment, JsonPointerSegment):
            if isinstance(current, dict):
                if segment.token not in current:
                    return _MISSING
                current = current[segment.token]
                continue
            if isinstance(current, list):
                index = _pointer_index(segment.token)
                if index is None or index >= len(current):
                    return _MISSING
                current = current[index]
                continue
            return _MISSING
        if isinstance(segment, int):
            if not isinstance(current, list) or segment >= len(current):
                return _MISSING
            current = current[segment]
        else:
            if not isinstance(current, dict) or segment not in current:
                return _MISSING
            current = current[segment]
    return current


def _path_set(
    root: JsonValue, path: tuple[ModelPathSegment, ...], value: JsonValue
) -> tuple[bool, JsonValue]:
    if not path:
        return (True, deepcopy(value))
    next_root = deepcopy(root)
    current: JsonValue = next_root
    for offset, segment in enumerate(path[:-1]):
        following = path[offset + 1]
        if isinstance(segment, JsonPointerSegment):
            if isinstance(current, dict):
                if segment.token not in current:
                    return (False, root)
                current = current[segment.token]
                continue
            if isinstance(current, list):
                index = _pointer_index(segment.token)
                if index is None or index >= len(current):
                    return (False, root)
                current = current[index]
                continue
            return (False, root)
        if isinstance(segment, int):
            if not isinstance(current, list) or segment >= len(current):
                return (False, root)
            current = current[segment]
            continue
        if not isinstance(current, dict):
            return (False, root)
        if segment not in current or current[segment] is None:
            current[segment] = [] if isinstance(following, int) else {}
        current = current[segment]
    final = path[-1]
    if isinstance(final, JsonPointerSegment):
        if isinstance(current, dict):
            current[final.token] = deepcopy(value)
            return (True, next_root)
        if isinstance(current, list):
            index = _pointer_index(final.token)
            if index is None or index >= len(current):
                return (False, root)
            current[index] = deepcopy(value)
            return (True, next_root)
        return (False, root)
    if isinstance(final, int):
        if not isinstance(current, list) or final >= len(current):
            return (False, root)
        current[final] = deepcopy(value)
    else:
        if not isinstance(current, dict):
            return (False, root)
        current[final] = deepcopy(value)
    return (True, next_root)


class Model(ABC):
    """Observable, addressable application-owned state."""

    def __init__(self, kind: ModelKind, identifier: str) -> None:
        if not isinstance(kind, ModelKind):
            raise _model_argument(
                "model kind must be a ModelKind",
                "kind",
                "avui.data.Model",
            )
        if not isinstance(identifier, str):
            raise _model_argument(
                "model id must be a string",
                "identifier",
                "avui.data.Model",
            )
        if not identifier:
            raise ModelError("model: empty id")
        self._kind = kind
        self._identifier = identifier
        self._address = ""
        self._queue: RuntimeQueue | None = None
        self._scheduler: Scheduler | None = None
        self._version = 0
        self._observers: list[tuple[int, ModelObserver]] = []
        self._next_observer_id = 1
        self._notification_pending = False
        self._notification_posted = False
        self._notification_timer: int | None = None
        self._notification_counters = ModelNotificationCounters()

    def _argument_failure(
        self,
        operation: str,
        parameter: str,
        message: str,
        *,
        context: Mapping[str, object] | None = None,
    ) -> ArgumentError:
        selected_context = {"model_id": self.id, **dict(context or {})}
        owner_type = type(self)
        return _model_argument(
            message,
            parameter,
            f"{owner_type.__module__}.{owner_type.__qualname__}.{operation}",
            address=self.address or None,
            context=selected_context,
        )

    @property
    def kind(self) -> ModelKind:
        return self._kind

    @property
    def identifier(self) -> str:
        return self._identifier

    @property
    def id(self) -> str:
        return self._identifier

    @property
    def address(self) -> str:
        return self._address

    @property
    def version(self) -> int:
        return self._version

    @property
    def notification_counters(self) -> ModelNotificationCounters:
        return self._notification_counters

    def _bump_notification_counter(self, name: str) -> None:
        self._notification_counters = replace(
            self._notification_counters,
            **{name: getattr(self._notification_counters, name) + 1},
        )

    def subscribe(self, observer: ModelObserver) -> int:
        if not callable(observer):
            raise self._argument_failure(
                "subscribe", "observer", "model observer must be callable"
            )
        observer_id = self._next_observer_id
        self._next_observer_id += 1
        self._observers.append((observer_id, observer))
        return observer_id

    def unsubscribe(self, observer_id: int) -> bool:
        if type(observer_id) is not int:
            raise self._argument_failure(
                "unsubscribe",
                "observer_id",
                "model observer id must be an integer",
            )
        for offset, (candidate, _observer) in enumerate(self._observers):
            if candidate == observer_id:
                del self._observers[offset]
                return True
        return False

    @abstractmethod
    def to_json(self) -> JsonValue:
        """Return an isolated exact-JSON projection."""

    def value_at(self, path: str) -> JsonValue:
        projection = self.to_json()
        found = _path_get(projection, split_model_path(path))
        return None if found is _MISSING else deepcopy(cast(JsonValue, found))

    def set_value_at(self, path: str, value: object) -> bool:
        del path, value
        raise ModelError(f"model {self.id!r} is read-only to bindings")

    def _attach(
        self,
        address: str,
        queue: RuntimeQueue | None,
        scheduler: Scheduler | None,
    ) -> None:
        if self._address:
            raise ModelError(f"model {self.id!r} is already registered")
        self._address = address
        self._queue = queue
        self._scheduler = scheduler

    def _detach_runtime(self) -> None:
        """Release registry-owned delivery services and observer callbacks."""

        scheduler, self._scheduler = self._scheduler, None
        timer, self._notification_timer = self._notification_timer, None
        self._queue = None
        self._notification_pending = False
        self._notification_posted = False
        self._observers.clear()
        if scheduler is not None and timer is not None:
            scheduler.cancel(timer)

    def _notify_change(self) -> None:
        self._version += 1
        if not self._observers:
            return
        if self._queue is None:
            self._deliver_change()
            return
        self._notification_pending = True
        self._post_notification()
        self._arm_notification_recovery()

    def _post_notification(self) -> None:
        if self._queue is None:
            return
        if self._notification_posted:
            return
        self._notification_posted = True
        owner = weakref.ref(self)

        def deliver() -> None:
            model = owner()
            if model is not None:
                model._deliver_notification(recovered=False)

        result = self._queue.post(
            Message(
                Lane.PROVIDER,
                deliver,
                coalesce_key=f"model-change:{self.id}",
            )
        )
        if result is PostResult.REJECTED:
            self._notification_posted = False
            self._bump_notification_counter("queue_rejected")

    def _deliver_notification(self, *, recovered: bool) -> None:
        self._notification_posted = False
        if not self._notification_pending:
            self._maybe_cancel_notification_recovery()
            return
        self._notification_pending = False
        if recovered:
            self._bump_notification_counter("recovered")
        self._maybe_cancel_notification_recovery()
        self._deliver_change()

    def _arm_notification_recovery(self) -> None:
        if (
            self._scheduler is None
            or self._notification_timer is not None
            or not self._notification_pending
        ):
            return
        owner = weakref.ref(self)

        def recover() -> None:
            model = owner()
            if model is not None:
                model._recover_notification()

        self._notification_timer = self._scheduler.call_later(
            MODEL_NOTIFICATION_RECOVERY_MS, recover
        )

    def _maybe_cancel_notification_recovery(self) -> None:
        if (
            self._scheduler is None
            or self._notification_timer is None
            or self._notification_pending
        ):
            return
        if self._scheduler.cancel(self._notification_timer):
            self._notification_timer = None

    def _recover_notification(self) -> None:
        self._notification_timer = None
        if self._notification_pending:
            self._deliver_notification(recovered=True)

    def _deliver_change(self) -> None:
        for _observer_id, observer in tuple(self._observers):
            observer(self)


class RecordModel(Model, ABC):
    @property
    @abstractmethod
    def declared_key(self) -> str:
        """The stable key field, or an empty string where inapplicable."""

    @abstractmethod
    def apply_merge(self, batch: object, policy: MergePolicy) -> MergeOutcome:
        """Apply a whole record batch as one observable transaction."""

    @property
    @abstractmethod
    def malformed_count(self) -> int:
        """Cumulative malformed record count."""

    @property
    @abstractmethod
    def key_collisions(self) -> int:
        """Cumulative in-batch duplicate collapse count."""


@runtime_checkable
class KeySource(Protocol):
    def contains_key(self, key: object) -> bool: ...


class ScalarModel(Model):
    """One typed JSON value with optional validation."""

    def __init__(
        self,
        identifier: str,
        type_name: str,
        initial: object = None,
        validator: ScalarValidator | None = None,
    ) -> None:
        super().__init__(ModelKind.SCALAR, identifier)
        if not isinstance(type_name, str):
            raise self._argument_failure(
                "__init__", "type_name", "scalar model type must be a string"
            )
        if validator is not None and not callable(validator):
            raise self._argument_failure(
                "__init__",
                "validator",
                "scalar model validator must be callable or None",
            )
        candidate = _json(initial, context=f"scalar model {identifier!r} value")
        if not json_type_matches(candidate, type_name):
            raise ModelError(
                f"scalar model {identifier!r}: initial value type "
                f"{json_type_name(candidate)} does not match declared "
                f"{type_name!r}"
            )
        self._type_name = type_name
        self._value = candidate
        self._validator = validator

    @property
    def type_name(self) -> str:
        return self._type_name

    @property
    def value(self) -> JsonValue:
        return deepcopy(self._value)

    def set(self, value: object) -> bool:
        candidate = _json(value, context=f"scalar model {self.id!r} value")
        if not json_type_matches(candidate, self._type_name):
            raise ModelError(
                f"scalar model {self.id!r}: type mismatch (expected "
                f"{self._type_name!r}, got {json_type_name(candidate)})"
            )
        if self._validator is not None:
            error = self._validator(deepcopy(candidate))
            if error is not None:
                if not isinstance(error, str):
                    raise ModelError("scalar validator must return str or None")
                raise ModelError(error)
        if _json_equal(self._value, candidate):
            return False
        self._value = candidate
        self._notify_change()
        return True

    def to_json(self) -> JsonValue:
        return deepcopy(self._value)

    def value_at(self, path: str) -> JsonValue:
        found = _path_get(self._value, split_model_path(path))
        return None if found is _MISSING else deepcopy(cast(JsonValue, found))

    def set_value_at(self, path: str, value: object) -> bool:
        candidate = _json(value, context=f"scalar model {self.id!r} assignment")
        success, updated = _path_set(self._value, split_model_path(path), candidate)
        if not success:
            raise ModelError(f"scalar model {self.id!r}: cannot set path {path!r}")
        return self.set(updated)


class ObjectModel(Model):
    """An observable mapping of named exact-JSON properties."""

    def __init__(self, identifier: str, initial: object | None = None) -> None:
        super().__init__(ModelKind.OBJECT, identifier)
        self._object = _json_object(
            {} if initial is None else initial,
            context=f"object model {identifier!r} value",
        )

    @property
    def object(self) -> JsonObject:
        return deepcopy(self._object)

    def field(self, name: str) -> JsonValue | None:
        if not isinstance(name, str):
            raise self._argument_failure(
                "field", "name", "object model field name must be a string"
            )
        value = self._object.get(name, _MISSING)
        return None if value is _MISSING else deepcopy(cast(JsonValue, value))

    def set_field(self, name: str, value: builtins.object) -> bool:
        if not isinstance(name, str):
            raise self._argument_failure(
                "set_field", "name", "object model field name must be a string"
            )
        candidate = _json(value, context=f"object model {self.id!r} field")
        if name in self._object and _json_equal(self._object[name], candidate):
            return False
        self._object[name] = candidate
        self._notify_change()
        return True

    def remove_field(self, name: str) -> bool:
        if not isinstance(name, str):
            raise self._argument_failure(
                "remove_field", "name", "object model field name must be a string"
            )
        if name not in self._object:
            return False
        del self._object[name]
        self._notify_change()
        return True

    @property
    def field_names(self) -> tuple[str, ...]:
        return tuple(sorted(self._object))

    def to_json(self) -> JsonValue:
        return deepcopy(self._object)

    def value_at(self, path: str) -> JsonValue:
        found = _path_get(self._object, split_model_path(path))
        return None if found is _MISSING else deepcopy(cast(JsonValue, found))

    def set_value_at(self, path: str, value: builtins.object) -> bool:
        candidate = _json(value, context=f"object model {self.id!r} assignment")
        segments = split_model_path(path)
        if not segments:
            if not isinstance(candidate, dict):
                raise ModelError(
                    f"object model {self.id!r}: whole-object assignment "
                    "must be an object"
                )
            if _json_equal(self._object, candidate):
                return False
            self._object = candidate
            self._notify_change()
            return True
        success, updated = _path_set(self._object, segments, candidate)
        if not success or not isinstance(updated, dict):
            raise ModelError(f"object model {self.id!r}: cannot set path {path!r}")
        if _json_equal(self._object, updated):
            return False
        self._object = updated
        self._notify_change()
        return True


class KeyedListModel(RecordModel):
    """Ordered records with a declared, unique, stable scalar key."""

    def __init__(
        self,
        identifier: str,
        key_field: str,
        buffer_capacity: int = 10_000,
        eviction: EvictionPolicy = EvictionPolicy.DROP_OLDEST,
    ) -> None:
        super().__init__(ModelKind.KEYED_LIST, identifier)
        if not isinstance(key_field, str):
            raise self._argument_failure(
                "__init__", "key_field", "keyed-list key field must be a string"
            )
        if not key_field:
            raise ModelError(
                f"keyed list {identifier!r}: a declared key field is required"
            )
        if (
            type(buffer_capacity) is not int
            or not 1 <= buffer_capacity <= MAX_RECORD_CAPACITY
        ):
            raise self._argument_failure(
                "__init__",
                "buffer_capacity",
                f"keyed-list buffer capacity must be in [1,{MAX_RECORD_CAPACITY}]",
            )
        if not isinstance(eviction, EvictionPolicy):
            raise self._argument_failure(
                "__init__",
                "eviction",
                "keyed-list eviction must be an EvictionPolicy",
            )
        if eviction is EvictionPolicy.SUMMARIZE and key_field in {
            "_summary",
            "count",
            "text",
        }:
            raise ModelError(
                f"keyed list {identifier!r}: summarize eviction reserves "
                "_summary, count, and text marker fields"
            )
        self._key_field = key_field
        self._buffer = RecordBuffer(buffer_capacity, eviction)
        self._buffer_view = RecordBufferView(self._buffer)
        self._index: dict[tuple[str, bool | int | float | str], int] = {}
        self._malformed = 0
        self._key_collisions = 0

    @property
    def declared_key(self) -> str:
        return self._key_field

    @property
    def malformed_count(self) -> int:
        return self._malformed

    @property
    def key_collisions(self) -> int:
        return self._key_collisions

    @property
    def buffer(self) -> RecordBufferView:
        return self._buffer_view

    @property
    def size(self) -> int:
        return self._buffer.size

    def __len__(self) -> int:
        return self._buffer.size

    @property
    def records(self) -> tuple[JsonObject, ...]:
        return tuple(
            cast(JsonObject, deepcopy(item.record))
            for item in self._buffer.records
        )

    def _record_ref(self, index: int) -> JsonObject:
        return cast(JsonObject, self._buffer._at_ref(index).record)

    def _record_key(self, value: object) -> StableKey | None:
        if not isinstance(value, dict) or self._key_field not in value:
            return None
        return _stable_key_or_none(value[self._key_field])

    def _reindex(self) -> None:
        self._index = {}
        for offset in range(self._buffer.size):
            record = self._record_ref(offset)
            key = self._record_key(record)
            if key is None:
                raise ModelError(
                    "keyed-list contains a stored record without its stable key",
                    code="runtime.model_invariant",
                    context={"model_id": self.id, "invariant": "stored-key"},
                    remediation="Rebuild the model from validated keyed records.",
                )
            token = _key_token(key)
            if token in self._index:
                raise ModelError(
                    "keyed-list contains duplicate stored stable keys",
                    code="runtime.model_invariant",
                    context={"model_id": self.id, "invariant": "duplicate-key"},
                    remediation="Rebuild the model from records with unique stable keys.",
                )
            self._index[token] = offset

    def _normalize_summary_marker(self) -> None:
        if (
            self._buffer.policy is not EvictionPolicy.SUMMARIZE
            or self._buffer.empty
            or not self._buffer._at_ref(0).synthetic_summary
        ):
            return
        marker = cast(JsonObject, deepcopy(self._buffer._at_ref(0).record))
        key = f"avui.summary.{self._buffer._at_ref(0).seq}"
        retained = {
            _key_token(found)
            for index in range(1, self._buffer.size)
            if (found := self._record_key(self._record_ref(index))) is not None
        }
        while _key_token(key) in retained:
            key += "_"
        marker[self._key_field] = key
        self._buffer.replace_at(0, marker)

    def upsert(self, record: object) -> bool:
        try:
            candidate = _json_object(record, context=f"keyed list {self.id!r} record")
        except ModelError:
            self._malformed += 1
            self._notify_change()
            return False
        key = self._record_key(candidate)
        if key is None:
            self._malformed += 1
            self._notify_change()
            return False
        token = _key_token(key)
        offset = self._index.get(token)
        if offset is None:
            result = self._buffer.ingest(candidate)
            if result.accepted:
                self._normalize_summary_marker()
                self._reindex()
            self._notify_change()
            return result.accepted
        else:
            self._buffer.replace_at(offset, candidate)
        self._notify_change()
        return True

    def remove(self, key: object) -> bool:
        stable = _stable_key_or_none(key)
        if stable is None:
            return False
        offset = self._index.get(_key_token(stable))
        if offset is None:
            return False
        self._buffer._erase_at(offset)
        self._reindex()
        self._notify_change()
        return True

    def replace_all(self, records: Sequence[object]) -> None:
        if not isinstance(records, Sequence) or isinstance(records, (str, bytes)):
            raise self._argument_failure(
                "replace_all",
                "records",
                "keyed-list replacement must be a record sequence",
            )
        if len(records) > MAX_RECORD_CAPACITY:
            raise ModelError(
                f"keyed list {self.id!r}: replacement batch exceeds "
                f"{MAX_RECORD_CAPACITY} records"
            )
        collapsed, malformed, collisions = self._collapse(records)
        if (
            self._buffer.policy is EvictionPolicy.BLOCK
            and len(collapsed) > self._buffer.capacity
        ):
            raise ModelError(
                f"keyed list {self.id!r}: replacement exceeds blocking buffer capacity"
            )
        self._buffer.clear()
        for record in collapsed:
            self._buffer.ingest(record)
            self._normalize_summary_marker()
        self._malformed += malformed
        self._key_collisions += collisions
        self._reindex()
        self._notify_change()

    def clear(self) -> bool:
        if self._buffer.empty:
            return False
        self._buffer.clear()
        self._index.clear()
        self._notify_change()
        return True

    def at(self, index: int) -> JsonObject:
        if type(index) is not int:
            raise self._argument_failure(
                "at", "index", "keyed-list index must be an integer"
            )
        return deepcopy(self._record_ref(index))

    def get(self, key: object) -> JsonObject | None:
        offset = self.find(key)
        return None if offset is None else deepcopy(self._record_ref(offset))

    def find(self, key: object) -> int | None:
        stable = _stable_key_or_none(key)
        if stable is None:
            return None
        return self._index.get(_key_token(stable))

    def contains_key(self, key: object) -> bool:
        return self.find(key) is not None

    @property
    def keys(self) -> tuple[StableKey, ...]:
        output: list[StableKey] = []
        for index in range(self._buffer.size):
            record = self._record_ref(index)
            key = self._record_key(record)
            if key is None:
                raise ModelError(
                    "keyed-list contains a stored record without its stable key",
                    code="runtime.model_invariant",
                    context={"model_id": self.id, "invariant": "keys-projection"},
                    remediation="Rebuild the model from validated keyed records.",
                )
            output.append(deepcopy(key))
        return tuple(output)

    def sort_by(self, less: RecordComparator) -> None:
        if not callable(less):
            raise self._argument_failure(
                "sort_by", "less", "keyed-list comparator must be callable"
            )

        self._buffer._stable_sort(
            lambda first, second: less(
                deepcopy(cast(JsonObject, first)),
                deepcopy(cast(JsonObject, second)),
            )
        )
        self._reindex()
        self._notify_change()

    def _collapse(self, records: Sequence[object]) -> tuple[list[JsonObject], int, int]:
        collapsed: list[JsonObject] = []
        offsets: dict[tuple[str, bool | int | float | str], int] = {}
        malformed = 0
        collisions = 0
        for record in records:
            try:
                candidate = _json_object(
                    record, context=f"keyed list {self.id!r} merge record"
                )
            except ModelError:
                malformed += 1
                continue
            key = self._record_key(candidate)
            if key is None:
                malformed += 1
                continue
            token = _key_token(key)
            offset = offsets.get(token)
            if offset is None:
                offsets[token] = len(collapsed)
                collapsed.append(candidate)
            else:
                collapsed[offset] = candidate
                collisions += 1
        return (collapsed, malformed, collisions)

    def apply_merge(self, batch: object, policy: MergePolicy) -> MergeOutcome:
        if not isinstance(policy, MergePolicy):
            raise self._argument_failure(
                "apply_merge",
                "policy",
                "keyed-list merge policy must be a MergePolicy",
            )
        if not isinstance(batch, list):
            return MergeOutcome(
                error=f"keyed list {self.id!r}: merge batch is not an array"
            )
        if len(batch) > MAX_RECORD_CAPACITY:
            return MergeOutcome(
                error=(
                    f"keyed list {self.id!r}: merge batch exceeds "
                    f"{MAX_RECORD_CAPACITY} records"
                )
            )
        if policy is MergePolicy.APPEND:
            return MergeOutcome(
                error=(
                    f"keyed list {self.id!r}: append merge is inapplicable "
                    "to unique keys"
                )
            )
        collapsed, malformed, collisions = self._collapse(batch)
        applied = 0
        if policy is MergePolicy.REPLACE:
            if (
                self._buffer.policy is EvictionPolicy.BLOCK
                and len(collapsed) > self._buffer.capacity
            ):
                return MergeOutcome(
                    malformed=malformed,
                    key_collisions=collisions,
                    error=(
                        f"keyed list {self.id!r}: replacement exceeds "
                        "blocking buffer capacity"
                    ),
                )
            self._buffer.clear()
            for record in collapsed:
                result = self._buffer.ingest(record)
                if result.accepted:
                    applied += 1
                    self._normalize_summary_marker()
            self._reindex()
        else:
            for record in collapsed:
                key = self._record_key(record)
                if key is None:
                    raise ModelError(
                        "keyed-list merge produced a record without its stable key",
                        code="runtime.model_invariant",
                        context={"model_id": self.id, "invariant": "merge-key"},
                        remediation="Reject the malformed merge batch and rebuild from validated records.",
                    )
                token = _key_token(key)
                offset = self._index.get(token)
                if offset is None:
                    result = self._buffer.ingest(record)
                    if result.accepted:
                        applied += 1
                        self._normalize_summary_marker()
                        self._reindex()
                else:
                    self._buffer.replace_at(offset, record)
                    applied += 1
        self._malformed += malformed
        self._key_collisions += collisions
        self._reindex()
        self._notify_change()
        return MergeOutcome(applied, malformed, collisions)

    def to_json(self) -> JsonValue:
        buffered = self._buffer.records
        return {
            "rows": [deepcopy(item.record) for item in buffered],
            "buffer_records": [
                {"seq": item.seq, "record": deepcopy(item.record)}
                for item in buffered
            ],
            "key": self._key_field,
            "capacity": self._buffer.capacity,
            "eviction": self._buffer.policy.value,
            "dropped": self._buffer.dropped,
            "ingested": self._buffer.ingested,
            "summarized": self._buffer.summarized,
            "malformed": self._malformed,
            "key_collisions": self._key_collisions,
        }

    def value_at(self, path: str) -> JsonValue:
        if path == "rows":
            return [deepcopy(item.record) for item in self._buffer.records]
        return super().value_at(path)


@dataclass(slots=True)
class _TreeNode:
    key: StableKey
    parent: StableKey | None
    value: JsonObject
    children: list[StableKey]


class TreeModel(Model):
    """Bounded indexed tree with stable scalar node identities."""

    MAX_NODES = 1_000_000

    def __init__(self, identifier: str, node_key_field: str) -> None:
        super().__init__(ModelKind.TREE, identifier)
        if not isinstance(node_key_field, str):
            raise self._argument_failure(
                "__init__",
                "node_key_field",
                "tree node key field must be a string",
            )
        if not node_key_field:
            raise ModelError(
                f"tree {identifier!r}: a declared node key field is required"
            )
        self._node_key_field = node_key_field
        self._nodes: dict[tuple[str, bool | int | float | str], _TreeNode] = {}
        self._roots: list[StableKey] = []

    @property
    def node_key_field(self) -> str:
        return self._node_key_field

    @property
    def size(self) -> int:
        return len(self._nodes)

    def __len__(self) -> int:
        return len(self._nodes)

    def _node_value(
        self, value: object, *, child: bool = False
    ) -> tuple[JsonObject, StableKey]:
        kind = "child value" if child else "node value"
        try:
            candidate = _json_object(value, context=f"tree {self.id!r} {kind}")
        except ModelError as error:
            raise ModelError(
                f"tree {self.id!r}: {kind} lacks a usable {self._node_key_field!r} key"
            ) from error
        if self._node_key_field not in candidate:
            raise ModelError(
                f"tree {self.id!r}: {kind} lacks a usable {self._node_key_field!r} key"
            )
        try:
            key = _stable_key(
                candidate[self._node_key_field],
                context=f"tree {self.id!r} node key",
            )
        except ModelError as error:
            raise ModelError(
                f"tree {self.id!r}: {kind} lacks a usable {self._node_key_field!r} key"
            ) from error
        return (candidate, key)

    def _required_key(self, key: object, *, role: str) -> StableKey:
        try:
            return _stable_key(key, context=f"tree {self.id!r} {role}")
        except ModelError as error:
            raise ModelError(
                f"tree {self.id!r}: {role} must be a usable stable key"
            ) from error

    def _node_ref(self, key: object) -> _TreeNode | None:
        stable = _stable_key_or_none(key)
        if stable is None:
            return None
        return self._nodes.get(_key_token(stable))

    def _detach(self, node: _TreeNode) -> None:
        siblings: list[StableKey]
        if node.parent is None:
            siblings = self._roots
        else:
            parent = self._nodes.get(_key_token(node.parent))
            if parent is None:
                raise ModelError(
                    "tree node references a missing stored parent",
                    code="runtime.model_invariant",
                    context={"model_id": self.id, "invariant": "missing-parent"},
                    remediation="Rebuild the tree from a validated parent/child graph.",
                )
            siblings = parent.children
        token = _key_token(node.key)
        for offset, key in enumerate(siblings):
            if _key_token(key) == token:
                del siblings[offset]
                return
        raise ModelError(
            "tree node is missing from its stored sibling list",
            code="runtime.model_invariant",
            context={"model_id": self.id, "invariant": "missing-sibling"},
            remediation="Rebuild the tree from a validated parent/child graph.",
        )

    def _in_subtree(self, root: StableKey, key: StableKey) -> bool:
        target = _key_token(key)
        stack = [root]
        while stack:
            current = stack.pop()
            node = self._nodes.get(_key_token(current))
            if node is None:
                continue
            if _key_token(node.key) == target:
                return True
            stack.extend(node.children)
        return False

    def add_node(self, value: object, parent: object = None) -> bool:
        candidate, key = self._node_value(value)
        token = _key_token(key)
        if token in self._nodes:
            raise ModelError(f"tree {self.id!r}: duplicate node key")
        if len(self._nodes) >= self.MAX_NODES:
            raise ModelError(f"tree {self.id!r}: node bound reached")

        parent_key: StableKey | None = None
        parent_node: _TreeNode | None = None
        if parent is not None:
            parent_key = self._required_key(parent, role="parent key")
            parent_node = self._nodes.get(_key_token(parent_key))
            if parent_node is None:
                raise ModelError(f"tree {self.id!r}: parent key not found")

        node = _TreeNode(key, parent_key, candidate, [])
        self._nodes[token] = node
        if parent_node is None:
            self._roots.append(key)
        else:
            parent_node.children.append(key)
        self._notify_change()
        return True

    def add_children(self, parent: object, values: Sequence[object]) -> bool:
        parent_key = self._required_key(parent, role="parent key")
        parent_node = self._nodes.get(_key_token(parent_key))
        if parent_node is None:
            raise ModelError(f"tree {self.id!r}: parent key not found")
        if not isinstance(values, Sequence) or isinstance(values, (str, bytes)):
            raise self._argument_failure(
                "add_children",
                "values",
                "tree child batch must be a node-value sequence",
            )
        if len(values) > self.MAX_NODES - len(self._nodes):
            raise ModelError(f"tree {self.id!r}: node bound reached")

        candidates: list[tuple[JsonObject, StableKey]] = []
        batch_keys: set[tuple[str, bool | int | float | str]] = set()
        for value in values:
            candidate, key = self._node_value(value, child=True)
            token = _key_token(key)
            if token in self._nodes or token in batch_keys:
                raise ModelError(f"tree {self.id!r}: duplicate child node key")
            batch_keys.add(token)
            candidates.append((candidate, key))
        if not candidates:
            return True

        for candidate, key in candidates:
            self._nodes[_key_token(key)] = _TreeNode(key, parent_key, candidate, [])
            parent_node.children.append(key)
        self._notify_change()
        return True

    def update_node(self, key: object, value: object) -> bool:
        """Replace a value while preserving stable tree identity and shape."""
        stable = self._required_key(key, role="node key")
        node = self._nodes.get(_key_token(stable))
        if node is None:
            raise ModelError(f"tree {self.id!r}: node key not found")
        candidate, candidate_key = self._node_value(value)
        if _key_token(candidate_key) != _key_token(stable):
            raise ModelError(
                f"tree {self.id!r}: replacement value must preserve the "
                f"{self._node_key_field!r} key"
            )
        if node.value == candidate:
            return False
        node.value = candidate
        self._notify_change()
        return True

    def remove_node(self, key: object) -> int:
        node = self._node_ref(key)
        if node is None:
            return 0
        self._detach(node)
        doomed: list[StableKey] = []
        stack = [node.key]
        while stack:
            current = stack.pop()
            current_node = self._nodes.get(_key_token(current))
            if current_node is None:
                continue
            doomed.append(current_node.key)
            stack.extend(current_node.children)
        for doomed_key in doomed:
            del self._nodes[_key_token(doomed_key)]
        self._notify_change()
        return len(doomed)

    def move_node(self, key: object, new_parent: object = None) -> bool:
        stable = self._required_key(key, role="node key")
        node = self._nodes.get(_key_token(stable))
        if node is None:
            raise ModelError(f"tree {self.id!r}: node key not found")

        parent_key: StableKey | None = None
        parent_node: _TreeNode | None = None
        if new_parent is not None:
            parent_key = self._required_key(new_parent, role="new parent key")
            parent_node = self._nodes.get(_key_token(parent_key))
            if parent_node is None:
                raise ModelError(f"tree {self.id!r}: new parent key not found")
            if self._in_subtree(node.key, parent_key):
                raise ModelError(f"tree {self.id!r}: move would create a cycle")

        self._detach(node)
        node.parent = parent_key
        if parent_node is None:
            self._roots.append(node.key)
        else:
            parent_node.children.append(node.key)
        self._notify_change()
        return True

    def contains(self, key: object) -> bool:
        return self._node_ref(key) is not None

    def contains_key(self, key: object) -> bool:
        return self.contains(key)

    def get(self, key: object) -> JsonObject | None:
        node = self._node_ref(key)
        return None if node is None else deepcopy(node.value)

    def parent_of(self, key: object) -> StableKey | None:
        node = self._node_ref(key)
        return None if node is None else deepcopy(node.parent)

    def children_of(self, key: object) -> tuple[StableKey, ...]:
        node = self._node_ref(key)
        if node is None:
            return ()
        return tuple(deepcopy(child) for child in node.children)

    @property
    def roots(self) -> tuple[StableKey, ...]:
        return tuple(deepcopy(root) for root in self._roots)

    def to_json(self) -> JsonValue:
        nodes: list[JsonValue] = []
        for node in self._nodes.values():
            children: list[JsonValue] = [deepcopy(child) for child in node.children]
            nodes.append(
                {
                    "key": deepcopy(node.key),
                    "parent": deepcopy(node.parent),
                    "value": deepcopy(node.value),
                    "children": children,
                }
            )
        roots: list[JsonValue] = [deepcopy(root) for root in self._roots]
        return {
            "key": self._node_key_field,
            "nodes": nodes,
            "roots": roots,
        }


_COLUMN_TYPES = {
    "any",
    "string",
    "int",
    "float",
    "number",
    "bool",
    "boolean",
    "object",
    "array",
    "null",
}


@dataclass(frozen=True, slots=True)
class ColumnMeta:
    """Stable table-model column metadata from Table 7.18."""

    name: str
    type: str = "any"
    width_policy: str = ""
    sortable: bool = True
    filterable: bool = True
    header: str = ""
    hidden: bool = False

    def __post_init__(self) -> None:
        for field in ("name", "type", "width_policy", "header"):
            if not isinstance(getattr(self, field), str):
                raise _model_argument(
                    f"column metadata {field} must be a string",
                    field,
                    "avui.data.ColumnMeta",
                )
        if not self.name:
            raise ModelError("column metadata name cannot be empty")
        if self.type not in _COLUMN_TYPES:
            raise ModelError(f"column {self.name!r}: unknown JSON type {self.type!r}")
        for field in ("sortable", "filterable", "hidden"):
            if type(getattr(self, field)) is not bool:
                raise _model_argument(
                    f"column metadata {field} must be a boolean",
                    field,
                    "avui.data.ColumnMeta",
                )

    def to_json(self) -> JsonObject:
        output: JsonObject = {
            "name": self.name,
            "type": self.type,
            "width_policy": self.width_policy,
            "sortable": self.sortable,
            "filterable": self.filterable,
        }
        if self.header:
            output["header"] = self.header
        if self.hidden:
            output["hidden"] = True
        return output

    @classmethod
    def from_json(cls, value: object) -> ColumnMeta:
        candidate = _json_object(value, context="column metadata")
        name = candidate.get("name")
        if not isinstance(name, str):
            raise ModelError("column metadata: 'name' (string) is required")

        def string(field: str, default: str) -> str:
            selected = candidate.get(field, default)
            if not isinstance(selected, str):
                raise ModelError(f"column metadata: {field!r} must be a string")
            return selected

        def boolean(field: str, default: bool) -> bool:
            selected = candidate.get(field, default)
            if type(selected) is not bool:
                raise ModelError(f"column metadata: {field!r} must be a boolean")
            return selected

        return cls(
            name,
            string("type", "any"),
            string("width_policy", ""),
            boolean("sortable", True),
            boolean("filterable", True),
            string("header", ""),
            boolean("hidden", False),
        )


class TableModel(RecordModel):
    """Bounded rows plus typed column metadata and a declared row key."""

    MAX_COLUMNS = 256

    def __init__(
        self,
        identifier: str,
        row_key: str,
        columns: Sequence[ColumnMeta],
        buffer_capacity: int = 10_000,
        eviction: EvictionPolicy = EvictionPolicy.DROP_OLDEST,
    ) -> None:
        super().__init__(ModelKind.TABLE, identifier)
        if not isinstance(row_key, str):
            raise self._argument_failure(
                "__init__", "row_key", "table row key must be a string"
            )
        if not row_key:
            raise ModelError(f"table {identifier!r}: a declared row key is required")
        if not isinstance(columns, Sequence) or isinstance(columns, (str, bytes)):
            raise self._argument_failure(
                "__init__",
                "columns",
                "table columns must be a ColumnMeta sequence",
            )
        if not columns or len(columns) > self.MAX_COLUMNS:
            raise ModelError(
                f"table {identifier!r}: expected 1..{self.MAX_COLUMNS} columns"
            )
        copied: list[ColumnMeta] = []
        names: set[str] = set()
        for column in columns:
            if not isinstance(column, ColumnMeta):
                raise self._argument_failure(
                    "__init__",
                    "columns",
                    "table columns must contain ColumnMeta values",
                )
            if column.name in names:
                raise ModelError(
                    f"table {identifier!r}: duplicate column {column.name!r}"
                )
            names.add(column.name)
            copied.append(column)
        if row_key not in names:
            raise ModelError(
                f"table {identifier!r}: row key {row_key!r} has no matching "
                "column declaration"
            )
        self._row_key = row_key
        self._columns = tuple(copied)
        self._columns_by_name = {column.name: column for column in copied}
        self._buffer = RecordBuffer(buffer_capacity, eviction)
        self._buffer_view = RecordBufferView(self._buffer)
        self._index: dict[tuple[str, bool | int | float | str], int] = {}
        self._malformed = 0
        self._key_collisions = 0

    @property
    def declared_key(self) -> str:
        return self._row_key

    @property
    def columns(self) -> tuple[ColumnMeta, ...]:
        return self._columns

    def column(self, name: str) -> ColumnMeta | None:
        if not isinstance(name, str):
            raise self._argument_failure(
                "column", "name", "table column name must be a string"
            )
        return self._columns_by_name.get(name)

    @property
    def buffer(self) -> RecordBufferView:
        return self._buffer_view

    @property
    def row_count(self) -> int:
        return self._buffer.size

    @property
    def rows(self) -> tuple[BufferedRecord, ...]:
        return self._buffer.records

    @property
    def malformed_count(self) -> int:
        return self._malformed

    @property
    def key_collisions(self) -> int:
        return self._key_collisions

    def _buffered_ref(self, index: int) -> BufferedRecord:
        return self._buffer._at_ref(index)

    def _record_ref(self, index: int) -> JsonValue:
        return self._buffered_ref(index).record

    def row_at(self, index: int) -> BufferedRecord:
        return self._buffer.at(index)

    def _record_key(self, value: object) -> StableKey | None:
        if not isinstance(value, dict) or self._row_key not in value:
            return None
        return _stable_key_or_none(value[self._row_key])

    def _reindex(self) -> None:
        self._index.clear()
        for offset in range(self._buffer.size):
            key = self._record_key(self._buffered_ref(offset).record)
            if key is not None:
                self._index.setdefault(_key_token(key), offset)

    def find(self, key: object) -> int | None:
        stable = _stable_key_or_none(key)
        if stable is None:
            return None
        return self._index.get(_key_token(stable))

    def find_by_key(self, key: object) -> BufferedRecord | None:
        offset = self.find(key)
        return None if offset is None else self._buffer.at(offset)

    def contains_key(self, key: object) -> bool:
        return self.find(key) is not None

    @staticmethod
    def _normalize_record(value: object) -> JsonValue | None:
        try:
            return _json(value, context="table merge record")
        except ModelError:
            return None

    def _replace_or_append(self, records: list[JsonValue]) -> int:
        applied = 0
        for record in records:
            result = self._buffer.ingest(record)
            if result.accepted:
                applied += 1
            if result is IngestResult.WOULD_BLOCK:
                break
        return applied

    def apply_merge(self, batch: object, policy: MergePolicy) -> MergeOutcome:
        if not isinstance(policy, MergePolicy):
            raise self._argument_failure(
                "apply_merge",
                "policy",
                "table merge policy must be a MergePolicy",
            )
        if not isinstance(batch, list):
            return MergeOutcome(error=f"table {self.id!r}: merge batch is not an array")

        if policy in {MergePolicy.REPLACE, MergePolicy.APPEND}:
            normalized: list[JsonValue] = []
            malformed = 0
            for record in batch:
                candidate = self._normalize_record(record)
                if candidate is None:
                    malformed += 1
                else:
                    normalized.append(candidate)
            if policy is MergePolicy.REPLACE:
                self._buffer.clear()
            applied = self._replace_or_append(normalized)
            self._malformed += malformed
            self._reindex()
            self._notify_change()
            return MergeOutcome(applied, malformed)

        collapsed: list[JsonObject] = []
        offsets: dict[tuple[str, bool | int | float | str], int] = {}
        malformed = 0
        collisions = 0
        for record in batch:
            try:
                candidate = _json_object(
                    record, context=f"table {self.id!r} upsert record"
                )
            except ModelError:
                malformed += 1
                continue
            key = self._record_key(candidate)
            if key is None:
                malformed += 1
                continue
            token = _key_token(key)
            offset = offsets.get(token)
            if offset is None:
                offsets[token] = len(collapsed)
                collapsed.append(candidate)
            else:
                collapsed[offset] = candidate
                collisions += 1

        applied = 0
        for record in collapsed:
            key = self._record_key(record)
            if key is None:
                raise ModelError(
                    "table upsert produced a row without its stable key",
                    code="runtime.model_invariant",
                    context={"model_id": self.id, "invariant": "upsert-key"},
                    remediation="Reject the malformed upsert batch and rebuild from validated rows.",
                )
            existing = None
            for offset in range(self._buffer.size):
                candidate_key = self._record_key(self._buffered_ref(offset).record)
                if candidate_key is not None and _key_token(
                    candidate_key
                ) == _key_token(key):
                    existing = offset
                    break
            if existing is not None:
                self._buffer.replace_at(existing, record)
                applied += 1
                continue
            if self._buffer.ingest(record).accepted:
                applied += 1

        self._malformed += malformed
        self._key_collisions += collisions
        self._reindex()
        self._notify_change()
        return MergeOutcome(applied, malformed, collisions)

    def to_json(self) -> JsonValue:
        rows: list[JsonValue] = [
            {
                "seq": buffered.seq,
                "record": deepcopy(buffered.record),
            }
            for buffered in self._buffer.records
        ]
        return {
            "key": self._row_key,
            "columns": [column.to_json() for column in self._columns],
            "rows": rows,
            "dropped": self._buffer.dropped,
            "malformed": self._malformed,
            "key_collisions": self._key_collisions,
        }

    def value_at(self, path: str) -> JsonValue:
        if path == "rows":
            return [deepcopy(buffered.record) for buffered in self._buffer.records]
        return super().value_at(path)


class ValidationModel(Model):
    """Per-field validation projection over an observable object model."""

    def __init__(self, identifier: str, host: ObjectModel) -> None:
        super().__init__(ModelKind.VALIDATION, identifier)
        if not isinstance(host, ObjectModel):
            raise self._argument_failure(
                "__init__", "host", "validation host must be an ObjectModel"
            )
        self._host = host
        self._validators: list[tuple[str, ValidationValidator]] = []
        self._errors: dict[str, str] = {}
        self._closed = False
        owner = weakref.ref(self)

        def host_changed(_model: Model) -> None:
            validation = owner()
            if validation is not None and not validation._closed:
                validation._revalidate()

        self._host_subscription = host.subscribe(host_changed)
        self._revalidate()

    @property
    def host(self) -> ObjectModel:
        return self._host

    def add_validator(self, field: str, validator: ValidationValidator) -> None:
        if not isinstance(field, str) or not field:
            raise ModelError("validation field must be a non-empty string")
        if not callable(validator):
            raise self._argument_failure(
                "add_validator",
                "validator",
                "validation callback must be callable",
            )
        self._validators.append((field, validator))
        self._revalidate()
        self._notify_change()

    def set_field(self, name: str, value: object) -> bool:
        return self._host.set_field(name, value)

    @property
    def valid(self) -> bool:
        return not self._errors

    @property
    def errors(self) -> dict[str, str]:
        return dict(sorted(self._errors.items()))

    def field_error(self, field: str) -> str | None:
        if not isinstance(field, str):
            raise self._argument_failure(
                "field_error",
                "field",
                "validation field name must be a string",
            )
        return self._errors.get(field)

    def _revalidate(self) -> None:
        next_errors: dict[str, str] = {}
        for field, validator in self._validators:
            error = validator(self._host.field(field))
            if error is not None:
                if not isinstance(error, str):
                    raise ModelError("validation callback must return str or None")
                next_errors[field] = error
        if next_errors != self._errors:
            self._errors = next_errors
            self._notify_change()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._host.unsubscribe(self._host_subscription)

    def to_json(self) -> JsonValue:
        return {
            "values": self._host.object,
            "errors": dict(sorted(self._errors.items())),
            "valid": not self._errors,
        }


class StreamModel(RecordModel):
    """Append-oriented records in a bounded buffer with stable sequences."""

    def __init__(
        self,
        identifier: str,
        key_field: str = "",
        capacity: int = 10_000,
        eviction: EvictionPolicy = EvictionPolicy.DROP_OLDEST,
    ) -> None:
        super().__init__(ModelKind.STREAM, identifier)
        if not isinstance(key_field, str):
            raise self._argument_failure(
                "__init__", "key_field", "stream key field must be a string"
            )
        self._key_field = key_field
        self._buffer = RecordBuffer(capacity, eviction)
        self._buffer_view = RecordBufferView(self._buffer)
        self._malformed = 0
        self._key_collisions = 0

    @property
    def declared_key(self) -> str:
        return self._key_field

    @property
    def buffer(self) -> RecordBufferView:
        return self._buffer_view

    @property
    def size(self) -> int:
        return self._buffer.size

    def __len__(self) -> int:
        return self._buffer.size

    @property
    def malformed_count(self) -> int:
        return self._malformed

    @property
    def key_collisions(self) -> int:
        return self._key_collisions

    def append(self, record: object) -> IngestResult:
        result = self._buffer.ingest(record)
        if result is not IngestResult.WOULD_BLOCK:
            self._notify_change()
        return result

    def apply_merge(self, batch: object, policy: MergePolicy) -> MergeOutcome:
        if not isinstance(policy, MergePolicy):
            raise self._argument_failure(
                "apply_merge",
                "policy",
                "stream merge policy must be a MergePolicy",
            )
        if not isinstance(batch, list):
            return MergeOutcome(
                error=f"stream {self.id!r}: merge batch is not an array"
            )
        if policy is MergePolicy.UPSERT and not self._key_field:
            return MergeOutcome(
                error=f"stream {self.id!r}: upsert requires a declared key"
            )
        if policy is MergePolicy.REPLACE:
            self._buffer.clear()
        applied = 0
        malformed = 0
        for record in batch:
            if policy is MergePolicy.UPSERT:
                if (
                    not isinstance(record, dict)
                    or self._key_field not in record
                    or record[self._key_field] is None
                ):
                    malformed += 1
                    continue
                key = cast(JsonValue, record[self._key_field])
                replaced = False
                for index in range(self._buffer.size):
                    existing = self._buffer._at_ref(index).record
                    if (
                        isinstance(existing, dict)
                        and self._key_field in existing
                        and _json_equal(existing[self._key_field], key)
                    ):
                        self._buffer.replace_at(index, record)
                        replaced = True
                        break
                if replaced:
                    applied += 1
                    continue
            if self._buffer.ingest(record) is not IngestResult.WOULD_BLOCK:
                applied += 1
        self._malformed += malformed
        self._notify_change()
        return MergeOutcome(applied=applied, malformed=malformed)

    def to_json(self) -> JsonValue:
        return {
            "key": self._key_field,
            "records": [
                {"seq": item.seq, "record": deepcopy(item.record)}
                for item in self._buffer.records
            ],
            "dropped": self._buffer.dropped,
            "malformed": self._malformed,
        }

    def value_at(self, path: str) -> JsonValue:
        if path in {"records", "rows"}:
            return [deepcopy(item.record) for item in self._buffer.records]
        return super().value_at(path)


class SelectionModel(Model):
    """Cursor and insertion-ordered selected keys over a host collection."""

    MAX_SELECTIONS = 4096

    def __init__(
        self, identifier: str, host: Model, keys: KeySource | None = None
    ) -> None:
        super().__init__(ModelKind.SELECTION, identifier)
        if not isinstance(host, Model):
            raise self._argument_failure(
                "__init__", "host", "selection host must be a Model"
            )
        source: object = host if keys is None else keys
        if not isinstance(source, KeySource):
            raise self._argument_failure(
                "__init__",
                "keys",
                "selection key source must implement contains_key",
            )
        self._host = host
        self._keys = source
        self._cursor: StableKey | None = None
        self._selected: list[StableKey] = []
        self._selected_tokens: set[tuple[str, bool | int | float | str]] = set()
        self._closed = False
        owner = weakref.ref(self)

        def host_changed(_model: Model) -> None:
            selection = owner()
            if selection is not None and not selection._closed:
                selection._prune()

        self._host_subscription = host.subscribe(host_changed)

    @property
    def host(self) -> Model:
        return self._host

    @property
    def cursor(self) -> StableKey | None:
        return deepcopy(self._cursor)

    @property
    def selected(self) -> tuple[StableKey, ...]:
        return tuple(deepcopy(key) for key in self._selected)

    def set_cursor(self, key: object) -> bool:
        stable = _stable_key_or_none(key)
        if stable is None or not self._keys.contains_key(stable):
            return False
        if self._cursor is not None and _key_token(self._cursor) == _key_token(stable):
            return False
        self._cursor = stable
        self._notify_change()
        return True

    def clear_cursor(self) -> bool:
        if self._cursor is None:
            return False
        self._cursor = None
        self._notify_change()
        return True

    def select(self, key: object) -> bool:
        stable = _stable_key_or_none(key)
        if stable is None or not self._keys.contains_key(stable):
            return False
        token = _key_token(stable)
        if token in self._selected_tokens or len(self._selected) >= self.MAX_SELECTIONS:
            return False
        self._selected.append(stable)
        self._selected_tokens.add(token)
        self._notify_change()
        return True

    def deselect(self, key: object) -> bool:
        stable = _stable_key_or_none(key)
        if stable is None:
            return False
        token = _key_token(stable)
        if token not in self._selected_tokens:
            return False
        self._selected = [
            candidate for candidate in self._selected if _key_token(candidate) != token
        ]
        self._selected_tokens.remove(token)
        self._notify_change()
        return True

    def toggle(self, key: object) -> bool:
        return self.deselect(key) if self.is_selected(key) else self.select(key)

    def clear(self) -> bool:
        if not self._selected:
            return False
        self._selected.clear()
        self._selected_tokens.clear()
        self._notify_change()
        return True

    def is_selected(self, key: object) -> bool:
        stable = _stable_key_or_none(key)
        return stable is not None and _key_token(stable) in self._selected_tokens

    def _prune(self) -> None:
        changed = False
        if self._cursor is not None and not self._keys.contains_key(self._cursor):
            self._cursor = None
            changed = True
        surviving = [key for key in self._selected if self._keys.contains_key(key)]
        if len(surviving) != len(self._selected):
            self._selected = surviving
            self._selected_tokens = {_key_token(key) for key in surviving}
            changed = True
        if changed:
            self._notify_change()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._host.unsubscribe(self._host_subscription)

    def to_json(self) -> JsonValue:
        return {
            "cursor": deepcopy(self._cursor),
            "selected": [deepcopy(key) for key in self._selected],
        }


def _encode_address_segment(
    value: str,
    *,
    context: str,
    source: str = "avui.data.models._encode_address_segment",
    parameter: str = "value",
    address: str | None = None,
) -> str:
    if not isinstance(value, str):
        raise _model_argument(
            f"{context} must be a string", parameter, source, address=address
        )
    if not value or value in {".", ".."}:
        raise ModelError(f"{context} cannot form an address segment")
    try:
        return quote(value, safe="-._~", encoding="utf-8", errors="strict")
    except UnicodeError as error:
        raise ModelError(f"{context} is not valid Unicode") from error


class ModelRegistry:
    """Application model owner, address assigner, and queue attachment point."""

    def __init__(self, application: Application | str) -> None:
        if isinstance(application, Application):
            self._application_id = application.app_id
            self._queue: RuntimeQueue | None = application.queue
            self._scheduler: Scheduler | None = application.scheduler
        elif isinstance(application, str):
            self._application_id = application
            self._queue = None
            self._scheduler = None
        else:
            raise _model_argument(
                "model registry requires an Application or app id",
                "application",
                "avui.data.ModelRegistry",
            )
        self._application_segment = _encode_address_segment(
            self._application_id,
            context="application id",
            source="avui.data.ModelRegistry",
            parameter="application",
        )
        self._models: dict[str, Model] = {}
        self._closed_model_ids: tuple[str, ...] = ()
        self._closed = False

    def add(self, model: Model) -> Model:
        if not isinstance(model, Model):
            raise _model_argument(
                "model registry requires a Model",
                "model",
                "avui.data.ModelRegistry.add",
                address=f"avui://app/{self._application_segment}",
            )
        if self._closed:
            raise ModelError("model registry: add after close")
        if model.id in self._models:
            raise ModelError(f"model registry: duplicate id {model.id!r}")
        model_segment = _encode_address_segment(
            model.id,
            context="model id",
            source="avui.data.ModelRegistry.add",
            parameter="model",
            address=f"avui://app/{self._application_segment}",
        )
        address = f"avui://app/{self._application_segment}/model/{model_segment}"
        model._attach(address, self._queue, self._scheduler)
        self._models[model.id] = model
        return model

    def lookup(self, identifier: str) -> Model | None:
        if not isinstance(identifier, str):
            raise _model_argument(
                "model lookup id must be a string",
                "identifier",
                "avui.data.ModelRegistry.lookup",
                address=f"avui://app/{self._application_segment}",
            )
        return self._models.get(identifier)

    def address_of(self, identifier: str) -> str:
        model = self.lookup(identifier)
        if model is None:
            raise ModelError(f"model registry: unknown model {identifier!r}")
        return model.address

    @property
    def model_ids(self) -> tuple[str, ...]:
        return (
            tuple(sorted(self._models)) if not self._closed else self._closed_model_ids
        )

    @property
    def closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        models = tuple(self._models.values())
        self._closed_model_ids = tuple(sorted(self._models))
        self._models.clear()
        self._queue = None
        self._scheduler = None
        errors: list[BaseException] = []
        for model in models:
            try:
                model._detach_runtime()
            except BaseException as error:
                errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("model registry close failed", errors)

    def __len__(self) -> int:
        return len(self._models) if not self._closed else len(self._closed_model_ids)
