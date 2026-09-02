"""Closed, machine-readable file-10 control operation catalog."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from functools import lru_cache
from importlib.resources import files
import json
from types import MappingProxyType
from typing import Final, Mapping, Never

from avui.errors import ProtocolError

from .capabilities import CONTROL_GRANTS, CONTROL_OPERATIONS

OPERATION_CATALOG_SCHEMA: Final = "avui.control.operations/v1"

_TARGET_CLASSES: Final = frozenset(
    {
        "app",
        "session",
        "view",
        "overlay",
        "widget",
        "provider",
        "model",
        "binding",
        "command",
        "selection",
        "tag",
        "snapshot",
        "approval",
        "diagnostic",
        "semantree",
    }
)


class OperationCatalogError(ProtocolError):
    """The closed operation catalog is malformed or inconsistent."""


def _fail(message: str) -> Never:
    raise OperationCatalogError(message)


class SideEffectLevel(str, Enum):
    READ = "S0"
    UI_LOCAL = "S1"
    MUTATING = "S2"
    CRITICAL = "S3"


class CancellationMode(str, Enum):
    IMMEDIATE = "immediate"
    CANCEL_TOKEN = "cancel-token"
    COOPERATIVE = "cooperative"
    PRE_DISPATCH = "pre-dispatch"
    NONE = "none"


class CapabilityMode(str, Enum):
    NONE = "none"
    SINGLE = "single"
    ANY_OF = "any-of"
    BY_TARGET_CLASS = "by-target-class"


@dataclass(frozen=True, slots=True)
class TimeoutPolicy:
    default_ms: int
    minimum_ms: int
    maximum_ms: int

    def __post_init__(self) -> None:
        for name, value in (
            ("defaultMs", self.default_ms),
            ("minMs", self.minimum_ms),
            ("maxMs", self.maximum_ms),
        ):
            if type(value) is not int or not 500 <= value <= 300_000:
                _fail(f"timeout.{name} must be an integer in [500, 300000]")
        if not self.minimum_ms <= self.default_ms <= self.maximum_ms:
            _fail("timeout default must lie inside its minimum/maximum bounds")

    def clamp(self, requested_ms: int) -> int:
        if type(requested_ms) is not int:
            raise TypeError("requested timeout must be an integer")
        return min(max(requested_ms, self.minimum_ms), self.maximum_ms)

    def to_json(self) -> dict[str, int]:
        return {
            "defaultMs": self.default_ms,
            "minMs": self.minimum_ms,
            "maxMs": self.maximum_ms,
        }


@dataclass(frozen=True, slots=True)
class OperationDescriptor:
    name: str
    target_classes: tuple[str, ...]
    side_effect: SideEffectLevel
    required_capabilities: tuple[str, ...]
    capability_mode: CapabilityMode
    capability_by_target_class: tuple[tuple[str, str], ...]
    idempotent: bool
    timeout: TimeoutPolicy
    cancellation: CancellationMode
    result_schema: str

    def __post_init__(self) -> None:
        if self.name not in CONTROL_OPERATIONS:
            _fail(f"unknown operation {self.name!r}")
        if not self.target_classes or len(set(self.target_classes)) != len(
            self.target_classes
        ):
            _fail(f"operation {self.name!r} target classes must be non-empty/unique")
        unknown_targets = [
            value for value in self.target_classes if value not in _TARGET_CLASSES
        ]
        if unknown_targets:
            _fail(
                f"operation {self.name!r} has unknown target class "
                f"{unknown_targets[0]!r}"
            )
        if len(set(self.required_capabilities)) != len(self.required_capabilities):
            _fail(f"operation {self.name!r} capabilities must be unique")
        unknown_grants = [
            value
            for value in self.required_capabilities
            if value not in CONTROL_GRANTS
        ]
        if unknown_grants:
            _fail(
                f"operation {self.name!r} has unknown capability "
                f"{unknown_grants[0]!r}"
            )
        if not isinstance(self.capability_mode, CapabilityMode):
            _fail(f"operation {self.name!r} capability mode is invalid")
        capability_map = dict(self.capability_by_target_class)
        if len(capability_map) != len(self.capability_by_target_class):
            _fail(
                f"operation {self.name!r} capability target classes must be unique"
            )
        if any(
            target != "*" and target not in self.target_classes
            for target in capability_map
        ):
            _fail(f"operation {self.name!r} capability map has an invalid target")
        if any(
            grant not in self.required_capabilities
            for grant in capability_map.values()
        ):
            _fail(f"operation {self.name!r} capability map has an invalid grant")
        if self.capability_mode is CapabilityMode.NONE:
            valid_capability_shape = (
                not self.required_capabilities and not capability_map
            )
        elif self.capability_mode is CapabilityMode.SINGLE:
            valid_capability_shape = (
                len(self.required_capabilities) == 1 and not capability_map
            )
        elif self.capability_mode is CapabilityMode.ANY_OF:
            valid_capability_shape = (
                len(self.required_capabilities) >= 2 and not capability_map
            )
        else:
            valid_capability_shape = (
                bool(self.required_capabilities)
                and "*" in capability_map
                and set(capability_map.values()) == set(self.required_capabilities)
            )
        if not valid_capability_shape:
            _fail(f"operation {self.name!r} capability selection is inconsistent")
        if type(self.idempotent) is not bool:
            _fail(f"operation {self.name!r} idempotent must be a boolean")
        if not isinstance(self.side_effect, SideEffectLevel):
            _fail(f"operation {self.name!r} side effect is invalid")
        if not isinstance(self.timeout, TimeoutPolicy):
            _fail(f"operation {self.name!r} timeout is invalid")
        if not isinstance(self.cancellation, CancellationMode):
            _fail(f"operation {self.name!r} cancellation is invalid")
        if not self.result_schema or "\x00" in self.result_schema:
            _fail(f"operation {self.name!r} result schema must be non-empty text")

    def admits_target(self, object_class: str) -> bool:
        return object_class in self.target_classes

    def capabilities_for_target(self, object_class: str) -> tuple[str, ...]:
        """Return the exact alternative grants that can admit this target."""

        if not self.admits_target(object_class):
            raise OperationCatalogError(
                f"operation {self.name!r} does not admit target {object_class!r}"
            )
        if self.capability_mode is CapabilityMode.NONE:
            return ()
        if self.capability_mode in {CapabilityMode.SINGLE, CapabilityMode.ANY_OF}:
            return self.required_capabilities
        selected = dict(self.capability_by_target_class).get(
            object_class,
            dict(self.capability_by_target_class)["*"],
        )
        return (selected,)

    def to_json(self) -> dict[str, object]:
        return {
            "name": self.name,
            "targetClasses": list(self.target_classes),
            "sideEffect": self.side_effect.value,
            "requiredCapabilities": list(self.required_capabilities),
            "capabilityMode": self.capability_mode.value,
            "capabilityByTargetClass": dict(self.capability_by_target_class),
            "idempotent": self.idempotent,
            "timeout": self.timeout.to_json(),
            "cancellation": self.cancellation.value,
            "resultSchema": self.result_schema,
        }


class OperationCatalog:
    """Immutable closed catalog indexed by operation name."""

    def __init__(self, descriptors: tuple[OperationDescriptor, ...]) -> None:
        names = tuple(value.name for value in descriptors)
        if names != CONTROL_OPERATIONS:
            _fail("operation catalog must contain the complete closed vocabulary in order")
        self._descriptors = descriptors
        self._by_name: Mapping[str, OperationDescriptor] = MappingProxyType(
            {value.name: value for value in descriptors}
        )

    @property
    def descriptors(self) -> tuple[OperationDescriptor, ...]:
        return self._descriptors

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(self._by_name)

    def descriptor(self, name: str) -> OperationDescriptor:
        try:
            return self._by_name[name]
        except KeyError as error:
            raise OperationCatalogError(f"unknown control operation {name!r}") from error

    def to_json(self) -> dict[str, object]:
        return {
            "schema": OPERATION_CATALOG_SCHEMA,
            "operations": [value.to_json() for value in self._descriptors],
        }


def _object(value: object, field: str, expected: frozenset[str]) -> dict[str, object]:
    if not isinstance(value, dict) or frozenset(value) != expected:
        _fail(f"{field} has an invalid object shape")
    return value


def _strings(value: object, field: str) -> tuple[str, ...]:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        _fail(f"{field} must be a string array")
    return tuple(value)


def _integer(value: object, field: str) -> int:
    if type(value) is not int:
        _fail(f"{field} must be an integer")
    return value


def _string_map(value: object, field: str) -> tuple[tuple[str, str], ...]:
    if not isinstance(value, dict) or any(
        not isinstance(key, str) or not isinstance(item, str)
        for key, item in value.items()
    ):
        _fail(f"{field} must be a string-to-string object")
    return tuple((key, item) for key, item in value.items())


def _descriptor(value: object) -> OperationDescriptor:
    item = _object(
        value,
        "operation",
        frozenset(
            {
                "name",
                "targetClasses",
                "sideEffect",
                "requiredCapabilities",
                "capabilityMode",
                "capabilityByTargetClass",
                "idempotent",
                "timeout",
                "cancellation",
                "resultSchema",
            }
        ),
    )
    timeout = _object(
        item["timeout"],
        "operation.timeout",
        frozenset({"defaultMs", "minMs", "maxMs"}),
    )
    try:
        side_effect = SideEffectLevel(item["sideEffect"])
        cancellation = CancellationMode(item["cancellation"])
        capability_mode = CapabilityMode(item["capabilityMode"])
    except (TypeError, ValueError) as error:
        raise OperationCatalogError("operation contains an unknown enum value") from error
    if not isinstance(item["name"], str) or not isinstance(item["resultSchema"], str):
        _fail("operation name and resultSchema must be text")
    if type(item["idempotent"]) is not bool:
        _fail("operation idempotent must be a boolean")
    return OperationDescriptor(
        name=item["name"],
        target_classes=_strings(item["targetClasses"], "operation.targetClasses"),
        side_effect=side_effect,
        required_capabilities=_strings(
            item["requiredCapabilities"], "operation.requiredCapabilities"
        ),
        capability_mode=capability_mode,
        capability_by_target_class=_string_map(
            item["capabilityByTargetClass"],
            "operation.capabilityByTargetClass",
        ),
        idempotent=item["idempotent"],
        timeout=TimeoutPolicy(
            default_ms=_integer(timeout["defaultMs"], "timeout.defaultMs"),
            minimum_ms=_integer(timeout["minMs"], "timeout.minMs"),
            maximum_ms=_integer(timeout["maxMs"], "timeout.maxMs"),
        ),
        cancellation=cancellation,
        result_schema=item["resultSchema"],
    )


@lru_cache(maxsize=1)
def operation_catalog() -> OperationCatalog:
    """Load and validate the packaged shared catalog exactly once."""

    try:
        document = json.loads(
            files("avui.schemas")
            .joinpath("avui.control.operations.v1.json")
            .read_text(encoding="utf-8")
        )
    except (OSError, json.JSONDecodeError) as error:
        raise OperationCatalogError("cannot load the operation catalog") from error
    root = _object(
        document,
        "catalog",
        frozenset({"schema", "operations"}),
    )
    if root["schema"] != OPERATION_CATALOG_SCHEMA:
        _fail("operation catalog has an unsupported schema")
    operations = root["operations"]
    if not isinstance(operations, list):
        _fail("operation catalog operations must be an array")
    catalog = OperationCatalog(tuple(_descriptor(value) for value in operations))
    if catalog.to_json() != document:
        _fail("operation catalog is not canonical")
    return catalog
