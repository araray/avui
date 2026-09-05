"""Custom-widget persisted state: the ``widget-state`` section of
``avui.snapshot/v1`` (AVUI-WID-033; ADR-0004).

One entry per widget instance, keyed by the resolved stable ID, of the closed
shape ``{type, state_version, state}``. The section's own envelope version is
governed by AVUI-SER-006; each entry's payload version is governed here:
adjacent migration chains from registration metadata, higher-version rejection
with a reset to declared defaults, and per-entry containment that never
rejects the section and never blocks other widgets. Registration metadata is
consulted only — no factory executes during capture, migration, or restore
planning.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from enum import Enum
import json
from math import isfinite
from types import MappingProxyType
from typing import Final, Protocol

from avui.core import PersistenceField, Sensitivity, WidgetPersistedField
from avui.core.persistence import JsonValue

from .capture import (
    CaptureContext,
    CaptureError,
    CaptureErrorCode,
    RedactionResult,
    Redactor,
    validate_declared_value,
)
from .restore import RestoreField, RestoreObject, RestorePhase
from .snapshot import SnapshotSection

WIDGET_STATE_SECTION: Final = "widget-state"
WIDGET_STATE_SCHEMA: Final = "avui.widget-state/v1"
WIDGET_STATE_SECTION_VERSION: Final = 1
MAX_WIDGET_STATE_ENTRIES: Final = 4096
MAX_WIDGET_STATE_DEPTH: Final = 32
DEFAULT_MAX_WIDGET_STATE_BYTES: Final = 65536
MINIMUM_MAX_WIDGET_STATE_BYTES: Final = 1024
_MAX_STATE_NODES: Final = 100_000
_ENTRY_KEYS: Final = frozenset({"type", "state_version", "state"})
_MAX_UINT32: Final = 2**32 - 1

WidgetStateMigrator = Callable[[Mapping[str, object]], Mapping[str, object]]


class WidgetStateRegistration(Protocol):
    """The registry metadata the widget-state machinery may consult."""

    @property
    def name(self) -> str: ...

    @property
    def type_name(self) -> str: ...

    @property
    def state_version(self) -> int: ...

    @property
    def minimum_state_version(self) -> int: ...

    @property
    def persisted_fields(self) -> Sequence[WidgetPersistedField]: ...

    @property
    def state_migrations(self) -> Mapping[int, WidgetStateMigrator]: ...


class WidgetStateRegistry(Protocol):
    def lookup(self, name: str) -> WidgetStateRegistration | None: ...


class WidgetStateDiagnosticCode(str, Enum):
    UNKNOWN_TYPE = "unknown-type"
    UNSUPPORTED_NEWER_VERSION = "unsupported-newer-version"
    MISSING_MIGRATION = "missing-migration"
    MIGRATION_FAILED = "migration-failed"
    INVALID_ENTRY = "invalid-entry"
    INVALID_VALUE = "invalid-value"
    OVERSIZE = "oversize"
    SECRET_REFUSED = "secret-refused"
    ENTRY_OVERFLOW = "entry-overflow"
    DECLARATION_CONFLICT = "declaration-conflict"


@dataclass(frozen=True, slots=True)
class WidgetStateDiagnostic:
    code: WidgetStateDiagnosticCode
    section: str
    stable_id: str
    widget_type: str
    message: str


@dataclass(frozen=True, slots=True)
class WidgetStateOutcomes:
    """Bounded per-widget restore outcome counts (ADR-0004 §7)."""

    applied: int = 0
    defaulted: int = 0
    ignored: int = 0


def _bounded_text(value: object) -> bool:
    if not isinstance(value, str) or not value or "\x00" in value:
        return False
    return len(value.encode("utf-8")) <= 256


def _declaration_of(item: WidgetPersistedField) -> PersistenceField:
    return PersistenceField(item.key, item.type, item.default, item.sensitivity)


def _check_state_bounds(
    state: Mapping[str, object],
    *,
    max_depth: int = MAX_WIDGET_STATE_DEPTH,
) -> None:
    nodes = [0]

    def walk(value: object, depth: int) -> None:
        nodes[0] += 1
        if depth > max_depth or nodes[0] > _MAX_STATE_NODES:
            raise ValueError("widget state exceeds structural bounds")
        if value is None or type(value) is bool or type(value) is int:
            return
        if type(value) is float:
            if not isfinite(value):
                raise ValueError("widget state number must be finite")
            return
        if type(value) is str:
            try:
                value.encode("utf-8")
            except UnicodeError as error:
                raise ValueError(
                    "widget state must contain valid Unicode"
                ) from error
            return
        if isinstance(value, list):
            for item in value:
                walk(item, depth + 1)
            return
        if isinstance(value, dict):
            for key, item in value.items():
                if not isinstance(key, str):
                    raise ValueError("widget state keys must be strings")
                walk(item, depth + 1)
            return
        raise ValueError("widget state must contain only exact JSON values")

    walk(state, 1)


def _phase_of(item: WidgetPersistedField) -> RestorePhase:
    return RestorePhase.BUILDER if item.phase == "builder" else RestorePhase.MOUNTED


@dataclass(frozen=True, slots=True)
class WidgetStateCaptureObject:
    """Live declared values for exactly one widget instance."""

    stable_id: str
    widget_type: str
    state_version: int
    fields: tuple[WidgetPersistedField, ...]
    values: Mapping[str, object]

    def __post_init__(self) -> None:
        if not _bounded_text(self.stable_id) or not _bounded_text(self.widget_type):
            raise ValueError(
                "widget state capture requires bounded stable ID and type text"
            )
        if (
            type(self.state_version) is not int
            or not 0 <= self.state_version <= _MAX_UINT32
        ):
            raise ValueError("widget state capture version must be uint32")
        if not isinstance(self.fields, tuple) or any(
            not isinstance(item, WidgetPersistedField) for item in self.fields
        ):
            raise TypeError(
                "widget state capture fields must be WidgetPersistedField values"
            )
        if not isinstance(self.values, Mapping) or any(
            not isinstance(key, str) for key in self.values
        ):
            raise TypeError("widget state capture values must be string-keyed")
        object.__setattr__(self, "values", MappingProxyType(dict(self.values)))


@dataclass(frozen=True, slots=True)
class WidgetStateCaptureResult:
    section: SnapshotSection | None
    diagnostics: tuple[WidgetStateDiagnostic, ...]


def capture_widget_state_section(
    objects: Sequence[WidgetStateCaptureObject],
    *,
    max_state_bytes: int = DEFAULT_MAX_WIDGET_STATE_BYTES,
    redactor: Redactor | None = None,
) -> WidgetStateCaptureResult:
    """Capture registration-declared widget state into the section payload.

    Field-level problems exclude only the affected field or entry; the
    diagnostics name the widget, the field key, and the refusal reason — never
    a retained value. Entries are emitted in ascending stable-ID order.
    """

    if (
        type(max_state_bytes) is not int
        or max_state_bytes < MINIMUM_MAX_WIDGET_STATE_BYTES
    ):
        raise ValueError(
            "widget state byte ceiling must be an integer of at least "
            f"{MINIMUM_MAX_WIDGET_STATE_BYTES}"
        )
    fields: dict[str, object] = {}
    diagnostics: list[WidgetStateDiagnostic] = []
    seen: set[str] = set()
    overflowed = False
    for widget_state in objects:
        if not isinstance(widget_state, WidgetStateCaptureObject):
            raise TypeError(
                "widget state capture requires WidgetStateCaptureObject values"
            )
        if widget_state.stable_id in seen:
            raise CaptureError(
                CaptureErrorCode.DUPLICATE_STABLE_ID,
                f"duplicate widget state stable ID {widget_state.stable_id!r}",
            )
        seen.add(widget_state.stable_id)
        if overflowed:
            continue
        if len(fields) >= MAX_WIDGET_STATE_ENTRIES:
            overflowed = True
            diagnostics.append(
                WidgetStateDiagnostic(
                    WidgetStateDiagnosticCode.ENTRY_OVERFLOW,
                    WIDGET_STATE_SECTION,
                    widget_state.stable_id,
                    widget_state.widget_type,
                    f"widget-state section exceeded {MAX_WIDGET_STATE_ENTRIES} "
                    "entries; further entries were not captured",
                )
            )
            continue
        state: dict[str, JsonValue] = {}
        for item in widget_state.fields:
            if item.sensitivity is Sensitivity.SECRET:
                diagnostics.append(
                    WidgetStateDiagnostic(
                        WidgetStateDiagnosticCode.SECRET_REFUSED,
                        WIDGET_STATE_SECTION,
                        widget_state.stable_id,
                        widget_state.widget_type,
                        f"secret-classified field {item.key!r} is never "
                        "persisted (AVUI-SER-004)",
                    )
                )
                continue
            present = item.key in widget_state.values
            try:
                declaration = _declaration_of(item)
                selected = validate_declared_value(
                    declaration,
                    widget_state.values[item.key] if present else item.default,
                )
            except CaptureError:
                diagnostics.append(
                    WidgetStateDiagnostic(
                        WidgetStateDiagnosticCode.INVALID_VALUE,
                        WIDGET_STATE_SECTION,
                        widget_state.stable_id,
                        widget_state.widget_type,
                        f"field {item.key!r} does not match its declared type "
                        f"{item.type!r} and was excluded",
                    )
                )
                continue
            if item.sensitivity is Sensitivity.SENSITIVE:
                excluded = _redact(
                    widget_state.stable_id, item, selected, redactor
                )
                if excluded is None:
                    continue
                selected = excluded
            state[item.key] = selected
        if not state:
            continue
        try:
            _check_state_bounds(state)
        except ValueError:
            diagnostics.append(
                WidgetStateDiagnostic(
                    WidgetStateDiagnosticCode.OVERSIZE,
                    WIDGET_STATE_SECTION,
                    widget_state.stable_id,
                    widget_state.widget_type,
                    "widget state exceeds the structural bounds and was not "
                    "captured",
                )
            )
            continue
        try:
            encoded = json.dumps(
                state,
                allow_nan=False,
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            ).encode("utf-8")
        except (TypeError, ValueError, UnicodeError):
            diagnostics.append(
                WidgetStateDiagnostic(
                    WidgetStateDiagnosticCode.OVERSIZE,
                    WIDGET_STATE_SECTION,
                    widget_state.stable_id,
                    widget_state.widget_type,
                    "widget state is not canonically serializable and was not "
                    "captured",
                )
            )
            continue
        if len(encoded) > max_state_bytes:
            diagnostics.append(
                WidgetStateDiagnostic(
                    WidgetStateDiagnosticCode.OVERSIZE,
                    WIDGET_STATE_SECTION,
                    widget_state.stable_id,
                    widget_state.widget_type,
                    f"widget state is {len(encoded)} bytes, exceeding the "
                    f"{max_state_bytes}-byte ceiling; previous file untouched",
                )
            )
            continue
        fields[widget_state.stable_id] = {
            "type": widget_state.widget_type,
            "state_version": widget_state.state_version,
            "state": state,
        }
    ordered = {stable_id: fields[stable_id] for stable_id in sorted(fields)}
    section = (
        SnapshotSection(WIDGET_STATE_SCHEMA, WIDGET_STATE_SECTION_VERSION, ordered)
        if ordered
        else None
    )
    return WidgetStateCaptureResult(section, tuple(diagnostics))


def _redact(
    stable_id: str,
    item: WidgetPersistedField,
    value: JsonValue,
    redactor: Redactor | None,
) -> JsonValue | None:
    if redactor is None:
        return None
    result = redactor(CaptureContext(stable_id, _declaration_of(item)), value)
    if not isinstance(result, RedactionResult) or result.excluded:
        return None
    try:
        return validate_declared_value(_declaration_of(item), result.value)
    except CaptureError:
        return None


@dataclass(frozen=True, slots=True)
class WidgetStateRestore:
    """Per-entry restore planning result before two-phase application."""

    objects: tuple[RestoreObject, ...]
    diagnostics: tuple[WidgetStateDiagnostic, ...]
    outcomes: WidgetStateOutcomes
    applied_fields: tuple[str, ...]


def plan_widget_state_restore(
    section: SnapshotSection,
    registry: WidgetStateRegistry,
    planned_types: Mapping[str, str],
) -> tuple[dict[str, object], WidgetStateRestore]:
    """Plan the per-entry outcomes of one migrated ``widget-state`` section.

    Returns the filtered section fields (applied entries only, for two-phase
    ``plan_restore`` input) plus the restore objects, diagnostics, and
    bounded outcome counts. Per-entry failures default or ignore exactly the
    affected widget; the section itself is never rejected here (ADR-0004 §6).
    """

    objects: list[RestoreObject] = []
    diagnostics: list[WidgetStateDiagnostic] = []
    applied_fields: list[str] = []
    applied = defaulted = ignored = 0
    filtered: dict[str, object] = {}
    if not isinstance(section.fields, Mapping):
        return filtered, WidgetStateRestore(
            (), tuple(diagnostics), WidgetStateOutcomes(), ()
        )
    for stable_id in sorted(section.fields):
        raw = section.fields[stable_id]
        if stable_id not in planned_types:
            # Widget ID absent from the current tree: the existing stale-ID
            # policy applies (ignored, counted by the restore planner).
            filtered[stable_id] = raw
            continue
        consumed = _plan_entry(
            stable_id,
            raw,
            registry,
            planned_types,
            diagnostics,
            objects,
        )
        if consumed is None:
            ignored += 1
            continue
        objects_spec, state = consumed
        if state is None:
            defaulted += 1
        else:
            applied += 1
            applied_fields.append(stable_id)
            filtered[stable_id] = state
        objects.append(objects_spec)
    return filtered, WidgetStateRestore(
        tuple(objects),
        tuple(diagnostics),
        WidgetStateOutcomes(applied, defaulted, ignored),
        tuple(applied_fields),
    )


def _plan_entry(
    stable_id: str,
    raw: object,
    registry: WidgetStateRegistry,
    planned_types: Mapping[str, str],
    diagnostics: list[WidgetStateDiagnostic],
    objects: list[RestoreObject],
) -> tuple[RestoreObject, Mapping[str, object] | None] | None:
    """Return ``(restore object, applied state)`` or ``None`` when ignored."""

    def emit(code: WidgetStateDiagnosticCode, widget_type: str, message: str) -> None:
        diagnostics.append(
            WidgetStateDiagnostic(
                code, WIDGET_STATE_SECTION, stable_id, widget_type, message
            )
        )

    def reset_object(
        registration: WidgetStateRegistration,
    ) -> RestoreObject:
        return RestoreObject(
            stable_id,
            tuple(
                RestoreField(_declaration_of(item), _phase_of(item))
                for item in registration.persisted_fields
            ),
        )

    if not isinstance(raw, Mapping) or frozenset(raw) != _ENTRY_KEYS:
        emit(
            WidgetStateDiagnosticCode.INVALID_ENTRY,
            "",
            "widget-state entry is malformed and was ignored",
        )
        return None
    stored_type = raw["type"]
    state_version = raw["state_version"]
    state = raw["state"]
    if (
        not _bounded_text(stored_type)
        or type(state_version) is not int
        or not 0 <= state_version <= _MAX_UINT32
        or not isinstance(state, Mapping)
    ):
        emit(
            WidgetStateDiagnosticCode.INVALID_ENTRY,
            stored_type if isinstance(stored_type, str) else "",
            "widget-state entry is malformed and was ignored",
        )
        return None
    try:
        _check_state_bounds(state)
    except ValueError:
        emit(
            WidgetStateDiagnosticCode.INVALID_ENTRY,
            stored_type,
            "widget-state entry exceeds structural bounds and was ignored",
        )
        return None
    registration = registry.lookup(stored_type)
    if registration is None:
        emit(
            WidgetStateDiagnosticCode.UNKNOWN_TYPE,
            stored_type,
            f"widget type {stored_type!r} is not registered; entry ignored "
            "and defaults used",
        )
        return None
    planned_type = planned_types.get(stable_id)
    planned_registration = (
        registry.lookup(planned_type) if isinstance(planned_type, str) else None
    )
    if (
        planned_registration is None
        or planned_registration.name != registration.name
    ):
        emit(
            WidgetStateDiagnosticCode.UNKNOWN_TYPE,
            stored_type,
            f"stored type {stored_type!r} does not match the current widget "
            f"type at {stable_id!r}; entry ignored and defaults used",
        )
        return None
    if not registration.persisted_fields:
        emit(
            WidgetStateDiagnosticCode.UNKNOWN_TYPE,
            stored_type,
            f"widget type {stored_type!r} declares no persisted fields; "
            "entry ignored",
        )
        return None
    if state_version > registration.state_version:
        emit(
            WidgetStateDiagnosticCode.UNSUPPORTED_NEWER_VERSION,
            stored_type,
            f"stored state version {state_version} is newer than supported "
            f"{registration.minimum_state_version}.."
            f"{registration.state_version}; reset to declared defaults "
            "(AVUI-WID-033)",
        )
        return reset_object(registration), None
    migrated: dict[str, object] = deepcopy(dict(state))
    version = state_version
    while version < registration.state_version:
        step = registration.state_migrations.get(version)
        if step is None:
            emit(
                WidgetStateDiagnosticCode.MISSING_MIGRATION,
                stored_type,
                f"no migration from state version {version} to {version + 1}; "
                "reset to declared defaults",
            )
            return reset_object(registration), None
        try:
            result = step(MappingProxyType(deepcopy(dict(migrated))))
            if not isinstance(result, Mapping):
                raise TypeError("migration result must be an object")
            candidate = deepcopy(dict(result))
            _check_state_bounds(candidate)
            for item in registration.persisted_fields:
                if item.key in candidate:
                    validate_declared_value(
                        _declaration_of(item), candidate[item.key]
                    )
        except Exception:
            emit(
                WidgetStateDiagnosticCode.MIGRATION_FAILED,
                stored_type,
                f"migration from state version {version} to {version + 1} "
                "failed; reset to declared defaults",
            )
            return reset_object(registration), None
        migrated = candidate
        version += 1
    return reset_object(registration), migrated


__all__ = [
    "DEFAULT_MAX_WIDGET_STATE_BYTES",
    "MAX_WIDGET_STATE_DEPTH",
    "MAX_WIDGET_STATE_ENTRIES",
    "MINIMUM_MAX_WIDGET_STATE_BYTES",
    "WIDGET_STATE_SCHEMA",
    "WIDGET_STATE_SECTION",
    "WIDGET_STATE_SECTION_VERSION",
    "WidgetStateCaptureObject",
    "WidgetStateCaptureResult",
    "WidgetStateDiagnostic",
    "WidgetStateDiagnosticCode",
    "WidgetStateMigrator",
    "WidgetStateOutcomes",
    "WidgetStateRegistration",
    "WidgetStateRegistry",
    "capture_widget_state_section",
    "plan_widget_state_restore",
]
