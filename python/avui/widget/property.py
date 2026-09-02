"""Typed reactive properties with bounded notification (AVUI-STA-003/006)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from enum import Enum
import math
from typing import Generic, Literal, TypeVar, cast

from avui.errors import WidgetError

T = TypeVar("T")

JsonScalar = None | bool | int | float | str
JsonValue = JsonScalar | list["JsonValue"] | dict[str, "JsonValue"]


class InvalidationClass(str, Enum):
    SEMANTICS = "SEMANTICS"
    PAINT = "PAINT"
    STYLE = "STYLE"
    ARRANGE = "ARRANGE"
    MEASURE = "MEASURE"
    TREE = "TREE"
    FULL = "FULL"


class PropertyAssignStatus(str, Enum):
    CHANGED = "changed"
    UNCHANGED = "unchanged"
    REJECTED = "rejected"


class PropertyError(WidgetError, ValueError):
    """A typed conversion, validation, or property-lifecycle failure."""


MAX_OBSERVER_CHAIN_DEPTH = 16


def _clone(value: T) -> T:
    try:
        return deepcopy(value)
    except Exception as error:
        raise PropertyError("property.value: value cannot be safely copied") from error


def _json_value(value: object, path: str = "$") -> JsonValue:
    if value is None or type(value) in {bool, int, str}:
        return cast(JsonScalar, value)
    if type(value) is float:
        if not math.isfinite(value):
            raise PropertyError(f"property.serialize: non-finite number at {path}")
        return value
    if isinstance(value, Mapping):
        output: dict[str, JsonValue] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise PropertyError(
                    f"property.serialize: object key at {path} is not a string"
                )
            output[key] = _json_value(item, f"{path}.{key}")
        return output
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [
            _json_value(item, f"{path}[{index}]") for index, item in enumerate(value)
        ]
    raise PropertyError(
        f"property.serialize: value at {path} has unsupported type "
        f"{type(value).__name__!r}"
    )


def _default_decode(value_type: type[T], value: JsonValue, name: str) -> T:
    valid = False
    decoded: object = value
    if value_type is int:
        valid = type(value) is int
    elif value_type is float:
        valid = type(value) in {int, float} and type(value) is not bool
        if valid:
            decoded = float(cast(int | float, value))
    elif value_type is bool:
        valid = type(value) is bool
    elif value_type is str:
        valid = type(value) is str
    elif value_type is list:
        valid = type(value) is list
    elif value_type is dict:
        valid = type(value) is dict
    else:
        valid = isinstance(value, value_type)
    if not valid:
        raise PropertyError(
            f"property.assign: invalid value for {name!r}: expected "
            f"{value_type.__name__}, got {type(value).__name__}"
        )
    return cast(T, _clone(decoded))


@dataclass(frozen=True, slots=True)
class PropertyDeclaration(Generic[T]):
    value_type: type[T]
    initial: T
    normalize: Callable[[T], T] | None = None
    equals: Callable[[T, T], bool] | None = None
    invalidation: InvalidationClass = InvalidationClass.PAINT
    serializable: bool = False
    config_eligible: bool = False
    decode: Callable[[JsonValue], T] | None = None
    encode: Callable[[T], JsonValue] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.value_type, type):
            raise TypeError("property value_type must be a type")
        if not isinstance(self.initial, self.value_type) or (
            self.value_type is int and type(self.initial) is not int
        ):
            raise TypeError("property initial value does not match value_type")
        for name, callback in (
            ("normalize", self.normalize),
            ("equals", self.equals),
            ("decode", self.decode),
            ("encode", self.encode),
        ):
            if callback is not None and not callable(callback):
                raise TypeError(f"property {name} must be callable or None")
        if not isinstance(self.invalidation, InvalidationClass):
            raise TypeError("property invalidation must be an InvalidationClass")
        if (
            type(self.serializable) is not bool
            or type(self.config_eligible) is not bool
        ):
            raise TypeError("property eligibility flags must be booleans")


InvalidationSink = Callable[[InvalidationClass, "PropertyBase"], None]
DiagnosticSink = Callable[[str], None]
MutationGuard = Callable[[str], None]


class PropertyCoordinator:
    """One widget's property registry, invalidation router, and transaction host."""

    def __init__(self) -> None:
        self._invalidation_sink: InvalidationSink | None = None
        self._diagnostic_sink: DiagnosticSink | None = None
        self._mutation_guard: MutationGuard | None = None
        self._transaction_depth = 0
        self._deferred: list[PropertyBase] = []
        self._invalidations = 0
        self._cycle_rejections = 0
        self._depth_rejections = 0
        self._transactions_committed = 0
        self._properties: dict[str, PropertyBase] = {}

    def set_invalidation_sink(self, sink: InvalidationSink | None) -> None:
        if sink is not None and not callable(sink):
            raise TypeError("property invalidation sink must be callable or None")
        self._invalidation_sink = sink

    def set_diagnostic_sink(self, sink: DiagnosticSink | None) -> None:
        if sink is not None and not callable(sink):
            raise TypeError("property diagnostic sink must be callable or None")
        self._diagnostic_sink = sink

    def set_mutation_guard(self, guard: MutationGuard | None) -> None:
        if guard is not None and not callable(guard):
            raise TypeError("property mutation guard must be callable or None")
        self._mutation_guard = guard

    def assert_mutation(self, operation: str) -> None:
        guard = self._mutation_guard
        if guard is not None:
            guard(operation)

    @property
    def transaction_active(self) -> bool:
        return self._transaction_depth > 0

    @property
    def invalidation_count(self) -> int:
        return self._invalidations

    @property
    def cycle_rejections(self) -> int:
        return self._cycle_rejections

    @property
    def depth_rejections(self) -> int:
        return self._depth_rejections

    @property
    def transactions_committed(self) -> int:
        return self._transactions_committed

    def mark_invalidated(
        self, invalidation: InvalidationClass, property: PropertyBase
    ) -> None:
        if not isinstance(invalidation, InvalidationClass):
            raise TypeError("property invalidation must be an InvalidationClass")
        if property.host is not self:
            raise PropertyError("property.host: invalidation came from another host")
        self._invalidations += 1
        sink = self._invalidation_sink
        if sink is not None:
            sink(invalidation, property)

    def begin_transaction(self) -> None:
        self.assert_mutation("begin property transaction")
        self._transaction_depth += 1

    def commit_transaction(self) -> None:
        self.assert_mutation("commit property transaction")
        if self._transaction_depth == 0:
            return
        self._transaction_depth -= 1
        if self._transaction_depth > 0:
            return
        self._transactions_committed += 1
        batch, self._deferred = self._deferred, []
        for property in batch:
            if not property.closed:
                property._flush_transaction()

    def defer(self, property: PropertyBase) -> None:
        if not self.transaction_active:
            raise PropertyError("property.transaction: no transaction is active")
        if property.host is not self or property.closed:
            raise PropertyError(
                "property.transaction: property belongs to another host"
            )
        if all(candidate is not property for candidate in self._deferred):
            property._capture_pre_transaction()
            self._deferred.append(property)

    def find(self, name: str) -> PropertyBase | None:
        if not isinstance(name, str):
            raise TypeError("property name must be a string")
        return self._properties.get(name)

    def assign_config(self, name: str, value: JsonValue) -> bool:
        property = self.find(name)
        if property is None:
            raise PropertyError(f"property.config: unknown property {name!r}")
        if not property.config_eligible:
            raise PropertyError(
                f"property.config: property {name!r} is not declaratively configurable"
            )
        return property.assign_config(value)

    def config_values(self) -> dict[str, JsonValue]:
        return {
            name: property.value_json()
            for name, property in sorted(self._properties.items())
            if property.config_eligible
        }

    @property
    def property_names(self) -> tuple[str, ...]:
        return tuple(sorted(self._properties))

    def _register(self, property: PropertyBase) -> None:
        if property.name in self._properties:
            raise PropertyError(
                f"property.duplicate: property {property.name!r} is already registered"
            )
        self._properties[property.name] = property

    def _unregister(self, property: PropertyBase) -> None:
        if self._properties.get(property.name) is property:
            del self._properties[property.name]
        self._deferred = [item for item in self._deferred if item is not property]

    def _note_cycle(self, message: str) -> None:
        self._cycle_rejections += 1
        sink = self._diagnostic_sink
        if sink is not None:
            sink(message)

    def _note_depth(self, message: str) -> None:
        self._depth_rejections += 1
        sink = self._diagnostic_sink
        if sink is not None:
            sink(message)


class PropertyTransaction:
    """Nested notification-batching scope; values apply immediately."""

    def __init__(self, host: PropertyCoordinator) -> None:
        if not isinstance(host, PropertyCoordinator):
            raise TypeError("property transaction host must be a PropertyCoordinator")
        self._host: PropertyCoordinator | None = host
        host.begin_transaction()

    def commit(self) -> None:
        if self._host is None:
            return
        host, self._host = self._host, None
        host.commit_transaction()

    def __enter__(self) -> PropertyTransaction:
        return self

    def __exit__(
        self, _type: object, _value: object, _traceback: object
    ) -> Literal[False]:
        self.commit()
        return False

    def __del__(self) -> None:
        try:
            self.commit()
        except Exception:
            return


class PropertyBase(ABC):
    _notification_stack: list[PropertyBase] = []

    def __init__(
        self,
        host: PropertyCoordinator | None,
        name: str,
        invalidation: InvalidationClass,
        serializable: bool,
        config_eligible: bool,
    ) -> None:
        if host is not None and not isinstance(host, PropertyCoordinator):
            raise TypeError("property host must be a PropertyCoordinator or None")
        if not isinstance(name, str) or not name:
            raise ValueError("property name must be a non-empty string")
        self._host = host
        self._name = name
        self._invalidation = invalidation
        self._serializable = serializable
        self._config_eligible = config_eligible
        self._closed = False
        if host is not None:
            host._register(self)

    @property
    def host(self) -> PropertyCoordinator | None:
        return self._host

    @property
    def name(self) -> str:
        return self._name

    @property
    def invalidation(self) -> InvalidationClass:
        return self._invalidation

    @property
    def serializable(self) -> bool:
        return self._serializable

    @property
    def config_eligible(self) -> bool:
        return self._config_eligible

    @property
    def closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        if self._closed:
            return
        if self._host is not None:
            self._host.assert_mutation(f"close property {self._name!r}")
        self._closed = True
        if self._host is not None:
            self._host._unregister(self)
        self._host = None

    def _require_open(self) -> None:
        if self._closed:
            raise PropertyError(f"property.closed: property {self._name!r} is closed")

    @abstractmethod
    def assign_json(self, value: JsonValue) -> PropertyAssignStatus: ...

    @abstractmethod
    def assign_config(self, value: JsonValue) -> bool: ...

    @abstractmethod
    def value_json(self) -> JsonValue: ...

    @abstractmethod
    def add_erased_observer(self, observer: Callable[[], None]) -> int: ...

    @abstractmethod
    def remove_erased_observer(self, observer_id: int) -> bool: ...

    @abstractmethod
    def _capture_pre_transaction(self) -> None: ...

    @abstractmethod
    def _flush_transaction(self) -> None: ...

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            return


Observer = Callable[[T, T], None]


class Property(PropertyBase, Generic[T]):
    def __init__(
        self,
        host: PropertyCoordinator | None,
        name: str,
        declaration: PropertyDeclaration[T],
    ) -> None:
        if not isinstance(declaration, PropertyDeclaration):
            raise TypeError("property declaration must be a PropertyDeclaration")
        self._declaration = declaration
        self._value = _clone(declaration.initial)
        self._pre_transaction: T | None = None
        self._has_pre_transaction = False
        self._observers: list[tuple[int, Observer[T]]] = []
        self._next_observer_id = 1
        super().__init__(
            host,
            name,
            declaration.invalidation,
            declaration.serializable,
            declaration.config_eligible,
        )

    def get(self) -> T:
        self._require_open()
        return _clone(self._value)

    def set(self, value: T) -> bool:
        return self._assign(value) is PropertyAssignStatus.CHANGED

    def assign_json(self, value: JsonValue) -> PropertyAssignStatus:
        self._require_open()
        try:
            decoded = (
                self._declaration.decode(value)
                if self._declaration.decode is not None
                else _default_decode(self._declaration.value_type, value, self.name)
            )
        except PropertyError:
            raise
        except Exception as error:
            raise PropertyError(
                f"property.assign: invalid value for {self.name!r}: {error}"
            ) from error
        return self._assign(decoded)

    def assign_config(self, value: JsonValue) -> bool:
        self._require_open()
        if not self.config_eligible:
            raise PropertyError(
                f"property.config: property {self.name!r} is not declaratively configurable"
            )
        try:
            return self.assign_json(value) is PropertyAssignStatus.CHANGED
        except PropertyError as error:
            message = str(error).replace("property.assign:", "property.config:", 1)
            raise PropertyError(message) from error

    def value_json(self) -> JsonValue:
        self._require_open()
        encoded: object = (
            self._declaration.encode(_clone(self._value))
            if self._declaration.encode is not None
            else self._value
        )
        return _json_value(encoded)

    def add_observer(self, observer: Observer[T]) -> int:
        self._require_open()
        if not callable(observer):
            raise TypeError("property observer must be callable")
        observer_id = self._next_observer_id
        self._next_observer_id += 1
        self._observers.append((observer_id, observer))
        return observer_id

    def remove_observer(self, observer_id: int) -> bool:
        self._require_open()
        if type(observer_id) is not int:
            raise TypeError("property observer id must be an integer")
        for index, (candidate, _observer) in enumerate(self._observers):
            if candidate == observer_id:
                del self._observers[index]
                return True
        return False

    @property
    def observer_count(self) -> int:
        return len(self._observers)

    def add_erased_observer(self, observer: Callable[[], None]) -> int:
        if not callable(observer):
            raise TypeError("property observer must be callable")
        return self.add_observer(lambda _old, _new: observer())

    def remove_erased_observer(self, observer_id: int) -> bool:
        return self.remove_observer(observer_id)

    def _ensure_type(self, value: object) -> T:
        expected = self._declaration.value_type
        valid = isinstance(value, expected)
        if expected is int:
            valid = type(value) is int
        elif expected is float:
            valid = type(value) is float
        if not valid:
            raise PropertyError(
                f"property.normalize: {self.name!r} returned "
                f"{type(value).__name__}, expected {expected.__name__}"
            )
        return cast(T, value)

    def _equal(self, first: T, second: T) -> bool:
        if self._declaration.equals is not None:
            result = self._declaration.equals(_clone(first), _clone(second))
            if type(result) is not bool:
                raise PropertyError("property.equals: policy must return a boolean")
            return result
        return first == second

    def _assign(self, value: T) -> PropertyAssignStatus:
        self._require_open()
        if self.host is not None:
            self.host.assert_mutation(f"assign property {self.name!r}")
        candidate = self._ensure_type(_clone(value))
        if self._declaration.normalize is not None:
            candidate = self._ensure_type(self._declaration.normalize(candidate))
        candidate = _clone(candidate)
        if self._equal(self._value, candidate):
            return PropertyAssignStatus.UNCHANGED
        if self.host is not None and self.host.transaction_active:
            self.host.defer(self)
            self._value = candidate
            return PropertyAssignStatus.CHANGED
        old = _clone(self._value)
        self._value = candidate
        try:
            if not self._notify(old, self._value):
                self._value = old
                return PropertyAssignStatus.REJECTED
        except Exception:
            self._value = old
            raise
        if self.host is not None:
            self.host.mark_invalidated(self.invalidation, self)
        return PropertyAssignStatus.CHANGED

    def _capture_pre_transaction(self) -> None:
        self._pre_transaction = _clone(self._value)
        self._has_pre_transaction = True

    def _flush_transaction(self) -> None:
        if not self._has_pre_transaction:
            return
        old = cast(T, self._pre_transaction)
        self._pre_transaction = None
        self._has_pre_transaction = False
        if self._equal(old, self._value):
            return
        try:
            self._notify(old, self._value)
        except Exception:
            # Transactions do not roll back committed values. Route the
            # invalidation before propagating an observer fault so rendering
            # and derived dependencies cannot retain the old projection.
            if self.host is not None:
                self.host.mark_invalidated(self.invalidation, self)
            raise
        if self.host is not None:
            self.host.mark_invalidated(self.invalidation, self)

    def _notify(self, old: T, new: T) -> bool:
        if not self._observers:
            return True
        stack = PropertyBase._notification_stack
        on_stack = any(property is self for property in stack)
        if on_stack or len(stack) >= MAX_OBSERVER_CHAIN_DEPTH:
            if self.host is None:
                return False
            chain = " -> ".join(property.name for property in stack) or "<root>"
            if on_stack:
                message = (
                    f"property.cycle: observer cycle rejected at {self.name!r} "
                    f"(chain: {chain} -> {self.name}) (AVUI-STA-006)"
                )
                self.host._note_cycle(message)
            else:
                message = (
                    "property.reentrancy-depth: observer chain over depth bound "
                    f"rejected at {self.name!r} (chain: {chain} -> {self.name}) "
                    "(AVUI-STA-006)"
                )
                self.host._note_depth(message)
            return False
        stack.append(self)
        try:
            snapshot = tuple(self._observers)
            for _observer_id, observer in snapshot:
                observer(_clone(old), _clone(new))
        finally:
            popped = stack.pop()
            if popped is not self:
                stack.clear()
                raise RuntimeError("property notification stack corruption")
        return True
