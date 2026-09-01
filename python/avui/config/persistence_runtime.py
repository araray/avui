"""Declarative persistence-field resolution for runtime construction plans."""

from __future__ import annotations

from dataclasses import dataclass

from avui.core import PersistenceField, Sensitivity
from avui.persistence import (
    RestoreField,
    RestoreObject,
    RestorePhase,
    validate_declared_value,
)

from .construction import ConstructionPlan


class RuntimePersistenceError(ValueError):
    """A validated persistence declaration cannot bind to runtime state."""

    def __init__(self, key: str, detail: str) -> None:
        message = "config.persistence"
        if key:
            message += f" at {key!r}"
        super().__init__(f"{message}: {detail}")
        self.key = key


@dataclass(frozen=True, slots=True)
class ResolvedPersistenceField:
    configured_key: str
    stable_id: str
    declaration: PersistenceField
    phase: RestorePhase


@dataclass(frozen=True, slots=True)
class RuntimePersistenceDeclarations:
    fields: tuple[ResolvedPersistenceField, ...] = ()

    @property
    def empty(self) -> bool:
        return not self.fields

    def restore_objects(self) -> tuple[RestoreObject, ...]:
        grouped: dict[str, list[RestoreField]] = {}
        for field in self.fields:
            grouped.setdefault(field.stable_id, []).append(
                RestoreField(field.declaration, field.phase)
            )
        return tuple(
            RestoreObject(stable_id, tuple(fields))
            for stable_id, fields in sorted(grouped.items())
        )


def _text(value: object, member: str, key: str) -> str:
    if not isinstance(value, str) or not value:
        raise RuntimePersistenceError(
            key, f"persistence field {member} must be non-empty text"
        )
    return value


def _planned_widget_ids(plan: ConstructionPlan) -> tuple[str, ...]:
    raw = plan.value.get("widgets", [])
    if not isinstance(raw, list):
        raise RuntimePersistenceError("", "construction plan widgets must be an array")
    identifiers: list[str] = []
    for widget in raw:
        if not isinstance(widget, dict):
            raise RuntimePersistenceError(
                "", "construction plan widget must be an object"
            )
        identifiers.append(_text(widget.get("id"), "ID", ""))
    return tuple(sorted(identifiers, key=lambda item: (-len(item), item)))


def _split_key(key: str, widget_ids: tuple[str, ...]) -> tuple[str, str]:
    for identifier in widget_ids:
        prefix = f"{identifier}."
        if key.startswith(prefix) and len(key) > len(prefix):
            return identifier, key[len(prefix) :]
    stable_id, separator, field_key = key.rpartition(".")
    if not separator or not stable_id or not field_key:
        raise RuntimePersistenceError(
            key, "persistence key must be <stable-id>.<field-key>"
        )
    return stable_id, field_key


def _phase_for(declaration: PersistenceField) -> RestorePhase:
    if declaration.type in {"column-widths", "session-id"}:
        return RestorePhase.BUILDER
    return RestorePhase.MOUNTED


def resolve_persistence_declarations(
    plan: ConstructionPlan,
) -> RuntimePersistenceDeclarations:
    """Resolve dotted config keys without losing dots in planned widget IDs."""

    if not isinstance(plan, ConstructionPlan):
        raise TypeError("persistence resolution requires a ConstructionPlan")
    raw_persistence = plan.value.get("persistence")
    if raw_persistence is None:
        return RuntimePersistenceDeclarations()
    if not isinstance(raw_persistence, dict):
        raise RuntimePersistenceError("", "persistence section must be an object")
    raw_fields = raw_persistence.get("fields", [])
    if not isinstance(raw_fields, list):
        raise RuntimePersistenceError("", "persistence fields must be an array")

    widget_ids = _planned_widget_ids(plan)
    seen: set[tuple[str, str]] = set()
    result: list[ResolvedPersistenceField] = []
    for raw in raw_fields:
        if not isinstance(raw, dict):
            raise RuntimePersistenceError(
                "", "persistence field declaration must be an object"
            )
        configured_key = _text(raw.get("key"), "key", "")
        stable_id, field_key = _split_key(configured_key, widget_ids)
        resolved_key = (stable_id, field_key)
        if resolved_key in seen:
            raise RuntimePersistenceError(
                configured_key,
                "duplicate persistence declaration for resolved object field",
            )
        seen.add(resolved_key)
        field_type = _text(raw.get("type"), "type", configured_key)
        sensitivity_text = _text(raw.get("sensitivity"), "sensitivity", configured_key)
        try:
            sensitivity = Sensitivity(sensitivity_text)
        except ValueError as error:
            raise RuntimePersistenceError(
                configured_key,
                "persistence sensitivity must be public, internal, sensitive, "
                "or secret",
            ) from error
        if "default" not in raw:
            raise RuntimePersistenceError(
                configured_key,
                "persistence field default must be explicitly declared",
            )
        try:
            declaration = PersistenceField(
                field_key, field_type, raw["default"], sensitivity
            )
            validate_declared_value(declaration, declaration.default)
        except (TypeError, ValueError) as error:
            raise RuntimePersistenceError(configured_key, str(error)) from error
        result.append(
            ResolvedPersistenceField(
                configured_key,
                stable_id,
                declaration,
                _phase_for(declaration),
            )
        )
    return RuntimePersistenceDeclarations(tuple(result))


__all__ = [
    "ResolvedPersistenceField",
    "RuntimePersistenceDeclarations",
    "RuntimePersistenceError",
    "resolve_persistence_declarations",
]
