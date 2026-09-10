"""Persistence declaration value types shared across AVUI subsystems."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from enum import Enum
import math
from typing import cast

from avui.messages import translate

JsonScalar = None | bool | int | float | str
JsonValue = JsonScalar | list["JsonValue"] | dict[str, "JsonValue"]


class Sensitivity(str, Enum):
    """Exact file-13 Table 14.1 persistence sensitivity lattice."""

    PUBLIC = "public"
    INTERNAL = "internal"
    SENSITIVE = "sensitive"
    SECRET = "secret"


_MAX_JSON_DEPTH = 64
_MAX_JSON_NODES = 100_000
_MAX_INT64 = 2**63 - 1
_MAX_UINT64 = 2**64 - 1


def exact_json_value(
    value: object,
    *,
    context: str = "persistence value",
    _depth: int = 0,
    _nodes: list[int] | None = None,
) -> JsonValue:
    """Validate and detach one exact finite JSON value."""

    nodes = [0] if _nodes is None else _nodes
    nodes[0] += 1
    if _depth > _MAX_JSON_DEPTH or nodes[0] > _MAX_JSON_NODES:
        raise ValueError(translate("core.persistence.bounds", context=context))
    if value is None or type(value) is bool:
        return cast(JsonScalar, value)
    if type(value) is int:
        if not -_MAX_INT64 - 1 <= value <= _MAX_UINT64:
            raise ValueError(translate("core.persistence.integer_range", context=context))
        return value
    if type(value) is str:
        try:
            value.encode("utf-8")
        except UnicodeError as error:
            raise ValueError(
            translate("core.persistence.unicode", context=context)
        ) from error
        return value
    if type(value) is float:
        if not math.isfinite(value):
            raise ValueError(translate("core.persistence.finite", context=context))
        return value
    if isinstance(value, Mapping):
        result: dict[str, JsonValue] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError(translate("core.persistence.keys_type", context=context))
            try:
                key.encode("utf-8")
            except UnicodeError as error:
                raise ValueError(
                    translate("core.persistence.keys_unicode", context=context)
                ) from error
            result[key] = exact_json_value(
                item,
                context=f"{context}.{key}",
                _depth=_depth + 1,
                _nodes=nodes,
            )
        return result
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [
            exact_json_value(
                item,
                context=f"{context}[{index}]",
                _depth=_depth + 1,
                _nodes=nodes,
            )
            for index, item in enumerate(value)
        ]
    raise ValueError(translate("core.persistence.json_type", context=context))


@dataclass(frozen=True, slots=True)
class PersistenceField:
    """One opt-in persistence declaration (AVUI-WID-006/SER-002/004)."""

    key: str
    type: str
    default: JsonValue
    sensitivity: Sensitivity = Sensitivity.PUBLIC
    migration: str = ""

    def __post_init__(self) -> None:
        if (
            not isinstance(self.key, str)
            or not self.key
            or "\x00" in self.key
            or len(self.key.encode("utf-8")) > 256
        ):
            raise ValueError("persistence field key must be non-empty bounded text")
        if (
            not isinstance(self.type, str)
            or not self.type
            or "\x00" in self.type
            or len(self.type.encode("utf-8")) > 128
        ):
            raise ValueError("persistence field type must be non-empty bounded text")
        if not isinstance(self.sensitivity, Sensitivity):
            raise TypeError("persistence sensitivity must be a Sensitivity")
        if not isinstance(self.migration, str):
            raise TypeError("persistence migration must be a string")
        selected = exact_json_value(
            self.default, context=f"persistence field {self.key!r} default"
        )
        object.__setattr__(self, "default", deepcopy(selected))


WIDGET_STATE_PHASES = ("builder", "mounted")

_PYTHON_TYPE_DOMAINS: dict[type, str] = {
    str: "string",
    int: "integer",
    float: "float",
    bool: "boolean",
    dict: "object",
    list: "array",
}


def normalize_persistence_type(type_spelling: object) -> str:
    """Map the §6.5.2 registration spellings onto PersistenceField domains."""

    if isinstance(type_spelling, type):
        selected = _PYTHON_TYPE_DOMAINS.get(type_spelling)
        if selected is None:
            raise ValueError("persistence field type is not a supported domain")
        return selected
    if not isinstance(type_spelling, str):
        raise TypeError("persistence field type must be a string")
    return type_spelling


@dataclass(frozen=True, slots=True)
class WidgetPersistedField:
    """One registration-declared persisted field (file 05 §6.5.1 item 7).

    ``key`` is widget-local; ``phase`` selects the two-phase restore slot
    (``builder`` or ``mounted``). The declaration carries the value domain
    and sensitivity class consumed verbatim by snapshot capture/restore.
    """

    key: str
    type: str
    default: JsonValue
    sensitivity: Sensitivity = Sensitivity.PUBLIC
    phase: str = "mounted"

    def __post_init__(self) -> None:
        if (
            not isinstance(self.key, str)
            or not self.key
            or "\x00" in self.key
            or len(self.key.encode("utf-8")) > 256
        ):
            raise ValueError("persistence field key must be non-empty bounded text")
        selected_type = normalize_persistence_type(self.type)
        if self.phase not in WIDGET_STATE_PHASES:
            raise ValueError("persistence field phase must be builder or mounted")
        object.__setattr__(self, "type", selected_type)
        if not isinstance(self.sensitivity, Sensitivity):
            raise TypeError("persistence sensitivity must be a Sensitivity")
        object.__setattr__(
            self,
            "sensitivity",
            Sensitivity(self.sensitivity),
        )


__all__ = [
    "JsonScalar",
    "JsonValue",
    "PersistenceField",
    "Sensitivity",
    "WidgetPersistedField",
    "exact_json_value",
    "normalize_persistence_type",
]
