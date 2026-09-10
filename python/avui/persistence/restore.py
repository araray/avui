"""Two-phase snapshot restore planning and stale-ID accounting."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType

from avui.core import PersistenceField, Sensitivity
from avui.core.persistence import JsonValue
from avui.errors import PersistenceError
from avui.messages import translate

from .capture import CaptureError, validate_declared_value
from .snapshot import SnapshotSection


class RestorePhase(str, Enum):
    BUILDER = "builder"
    MOUNTED = "mounted"


class RestoreErrorCode(str, Enum):
    INVALID_DECLARATION = "invalid-declaration"


class RestoreError(PersistenceError):
    def __init__(self, code: RestoreErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class RestoreField:
    declaration: PersistenceField
    phase: RestorePhase = RestorePhase.MOUNTED

    def __post_init__(self) -> None:
        if not isinstance(self.declaration, PersistenceField):
            raise TypeError("restore declaration must be a PersistenceField")
        if not isinstance(self.phase, RestorePhase):
            raise TypeError("restore phase must be a RestorePhase")


@dataclass(frozen=True, slots=True)
class RestoreObject:
    stable_id: str
    fields: tuple[RestoreField, ...]

    def __post_init__(self) -> None:
        if (
            not isinstance(self.stable_id, str)
            or not self.stable_id
            or "\x00" in self.stable_id
            or len(self.stable_id.encode("utf-8")) > 256
        ):
            raise RestoreError(
                RestoreErrorCode.INVALID_DECLARATION,
                translate("persistence.restore.stable_id"),
            )
        if not isinstance(self.fields, tuple) or any(
            not isinstance(field, RestoreField) for field in self.fields
        ):
            raise TypeError("restore fields must be a tuple of RestoreField values")


class RestoreDiagnosticCode(str, Enum):
    STALE_ID = "stale-id"
    INVALID_SECTION = "invalid-section"
    INVALID_OBJECT = "invalid-object"
    UNDECLARED_FIELD = "undeclared-field"
    INVALID_FIELD = "invalid-field"
    SECRET_FIELD = "secret-field"


@dataclass(frozen=True, slots=True)
class RestoreDiagnostic:
    code: RestoreDiagnosticCode
    section: str
    stable_id: str
    field: str
    message: str


def _freeze_values(
    values: Mapping[str, Mapping[str, JsonValue]],
) -> Mapping[str, Mapping[str, JsonValue]]:
    return MappingProxyType(
        {
            stable_id: MappingProxyType(deepcopy(dict(fields)))
            for stable_id, fields in values.items()
        }
    )


@dataclass(frozen=True, slots=True)
class RestorePlan:
    builder_values: Mapping[str, Mapping[str, JsonValue]]
    mounted_values: Mapping[str, Mapping[str, JsonValue]]
    diagnostics: tuple[RestoreDiagnostic, ...]
    stale_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "builder_values", _freeze_values(self.builder_values))
        object.__setattr__(self, "mounted_values", _freeze_values(self.mounted_values))

    @property
    def stale_count(self) -> int:
        return len(self.stale_ids)

    def inspect(self) -> dict[str, object]:
        return {
            "stale_count": self.stale_count,
            "stale_ids": list(self.stale_ids),
            "diagnostics": [
                {
                    "code": diagnostic.code.value,
                    "section": diagnostic.section,
                    "stable_id": diagnostic.stable_id,
                    "field": diagnostic.field,
                    "message": diagnostic.message,
                }
                for diagnostic in self.diagnostics
            ],
        }


def _default(field: RestoreField) -> JsonValue:
    try:
        return validate_declared_value(field.declaration, field.declaration.default)
    except CaptureError as error:
        raise RestoreError(
            RestoreErrorCode.INVALID_DECLARATION,
            translate("persistence.restore.declaration_default"),
        ) from error


def plan_restore(
    section_name: str,
    section: SnapshotSection,
    objects: Sequence[RestoreObject],
) -> RestorePlan:
    """Create builder/mounted value maps without applying runtime state."""

    if (
        not isinstance(section_name, str)
        or not section_name
        or "\x00" in section_name
        or len(section_name.encode("utf-8")) > 256
    ):
        raise RestoreError(
            RestoreErrorCode.INVALID_DECLARATION,
            translate("persistence.restore.section_name"),
        )
    if not isinstance(section, SnapshotSection):
        raise TypeError("restore planning requires a SnapshotSection")

    declarations: dict[str, RestoreObject] = {}
    for restore_object in objects:
        if not isinstance(restore_object, RestoreObject):
            raise TypeError("restore objects must be RestoreObject values")
        if restore_object.stable_id in declarations:
            raise RestoreError(
                RestoreErrorCode.INVALID_DECLARATION,
                translate("persistence.restore.unique_stable_ids"),
            )
        keys: set[str] = set()
        for field in restore_object.fields:
            if field.declaration.key in keys:
                raise RestoreError(
                    RestoreErrorCode.INVALID_DECLARATION,
                    translate("persistence.restore.unique_keys"),
                )
            keys.add(field.declaration.key)
            _default(field)
        declarations[restore_object.stable_id] = restore_object

    builder: dict[str, dict[str, JsonValue]] = {}
    mounted: dict[str, dict[str, JsonValue]] = {}
    diagnostics: list[RestoreDiagnostic] = []
    raw_section = section.fields
    if not isinstance(raw_section, Mapping):
        diagnostics.append(
            RestoreDiagnostic(
                RestoreDiagnosticCode.INVALID_SECTION,
                section_name,
                "",
                "",
                "snapshot section fields are not an object; defaults used",
            )
        )
        snapshot_objects: Mapping[str, object] = {}
    else:
        snapshot_objects = raw_section

    stale_ids = tuple(sorted(set(snapshot_objects) - set(declarations)))
    diagnostics.extend(
        RestoreDiagnostic(
            RestoreDiagnosticCode.STALE_ID,
            section_name,
            stable_id,
            "",
            f"stale snapshot id {stable_id!r} in section {section_name!r}",
        )
        for stable_id in stale_ids
    )

    for stable_id in sorted(declarations):
        restore_object = declarations[stable_id]
        raw_values = snapshot_objects.get(stable_id, {})
        if not isinstance(raw_values, Mapping):
            diagnostics.append(
                RestoreDiagnostic(
                    RestoreDiagnosticCode.INVALID_OBJECT,
                    section_name,
                    stable_id,
                    "",
                    "snapshot object is not a field object; defaults used",
                )
            )
            values: Mapping[str, object] = {}
        else:
            values = raw_values

        declared_keys = {field.declaration.key for field in restore_object.fields}
        diagnostics.extend(
            RestoreDiagnostic(
                RestoreDiagnosticCode.UNDECLARED_FIELD,
                section_name,
                stable_id,
                key,
                "undeclared snapshot field ignored",
            )
            for key in sorted(set(values) - declared_keys)
        )

        for field in restore_object.fields:
            declaration = field.declaration
            present = declaration.key in values
            if declaration.sensitivity is Sensitivity.SECRET:
                if present:
                    diagnostics.append(
                        RestoreDiagnostic(
                            RestoreDiagnosticCode.SECRET_FIELD,
                            section_name,
                            stable_id,
                            declaration.key,
                            "secret-classified snapshot field ignored",
                        )
                    )
                continue
            if present:
                try:
                    selected = validate_declared_value(
                        declaration, values[declaration.key]
                    )
                except CaptureError:
                    selected = _default(field)
                    diagnostics.append(
                        RestoreDiagnostic(
                            RestoreDiagnosticCode.INVALID_FIELD,
                            section_name,
                            stable_id,
                            declaration.key,
                            "invalid snapshot field; declared default used",
                        )
                    )
            else:
                selected = _default(field)
            phase = builder if field.phase is RestorePhase.BUILDER else mounted
            phase.setdefault(stable_id, {})[declaration.key] = selected

    return RestorePlan(builder, mounted, tuple(diagnostics), stale_ids)


__all__ = [
    "RestoreDiagnostic",
    "RestoreDiagnosticCode",
    "RestoreError",
    "RestoreErrorCode",
    "RestoreField",
    "RestoreObject",
    "RestorePhase",
    "RestorePlan",
    "plan_restore",
]
