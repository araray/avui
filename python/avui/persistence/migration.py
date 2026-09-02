"""Versioned per-section snapshot migrations (AVUI-SER-006)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType

from avui.errors import PersistenceError

from .snapshot import SnapshotError, SnapshotSection

SectionMigrator = Callable[[Mapping[str, object]], Mapping[str, object]]
SectionValidator = Callable[[Mapping[str, object]], bool]


class MigrationErrorCode(str, Enum):
    INVALID_REGISTRATION = "invalid-registration"
    DUPLICATE_REGISTRATION = "duplicate-registration"


class MigrationError(PersistenceError):
    def __init__(self, code: MigrationErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code


class MigrationDiagnosticCode(str, Enum):
    UNKNOWN_SCHEMA = "unknown-schema"
    UNSUPPORTED_OLDER_VERSION = "unsupported-older-version"
    UNSUPPORTED_NEWER_VERSION = "unsupported-newer-version"
    MISSING_MIGRATION = "missing-migration"
    MIGRATION_FAILED = "migration-failed"
    VALIDATION_FAILED = "validation-failed"


@dataclass(frozen=True, slots=True)
class MigrationDiagnostic:
    code: MigrationDiagnosticCode
    section: str
    schema: str
    version: int
    minimum_supported: int
    current_supported: int
    message: str


@dataclass(frozen=True, slots=True)
class MigrationResult:
    section: SnapshotSection | None
    diagnostics: tuple[MigrationDiagnostic, ...] = ()

    @property
    def ready(self) -> bool:
        return self.section is not None


@dataclass(slots=True)
class _Definition:
    minimum_version: int
    current_version: int
    validator: SectionValidator
    migrations: dict[int, SectionMigrator]


class SectionMigrationRegistry:
    """Closed schema registrations with adjacent, in-memory migration steps."""

    def __init__(self) -> None:
        self._definitions: dict[str, _Definition] = {}

    def __len__(self) -> int:
        return len(self._definitions)

    def register_section(
        self,
        schema: str,
        *,
        minimum_version: int,
        current_version: int,
        validator: SectionValidator,
    ) -> None:
        if (
            not isinstance(schema, str)
            or not schema
            or "\x00" in schema
            or len(schema.encode("utf-8")) > 256
            or type(minimum_version) is not int
            or type(current_version) is not int
            or not 1 <= minimum_version <= current_version <= 2**63 - 1
            or not callable(validator)
        ):
            raise MigrationError(
                MigrationErrorCode.INVALID_REGISTRATION,
                "snapshot section registration is invalid",
            )
        if schema in self._definitions:
            raise MigrationError(
                MigrationErrorCode.DUPLICATE_REGISTRATION,
                "snapshot section schema is already registered",
            )
        self._definitions[schema] = _Definition(
            minimum_version, current_version, validator, {}
        )

    def register_migration(
        self,
        schema: str,
        from_version: int,
        migrator: SectionMigrator,
    ) -> None:
        definition = self._definitions.get(schema)
        if (
            definition is None
            or type(from_version) is not int
            or not definition.minimum_version
            <= from_version
            < definition.current_version
            or not callable(migrator)
        ):
            raise MigrationError(
                MigrationErrorCode.INVALID_REGISTRATION,
                "snapshot section migration registration is invalid",
            )
        if from_version in definition.migrations:
            raise MigrationError(
                MigrationErrorCode.DUPLICATE_REGISTRATION,
                "snapshot section migration step is already registered",
            )
        definition.migrations[from_version] = migrator

    def migrate(self, section_name: str, section: SnapshotSection) -> MigrationResult:
        if not isinstance(section, SnapshotSection):
            raise TypeError("migration requires a SnapshotSection")
        if (
            not isinstance(section_name, str)
            or not section_name
            or "\x00" in section_name
            or len(section_name.encode("utf-8")) > 256
        ):
            return self._skip(
                MigrationDiagnosticCode.VALIDATION_FAILED,
                str(section_name),
                section,
                0,
                0,
                "snapshot section name is invalid",
            )
        definition = self._definitions.get(section.schema)
        if definition is None:
            return self._skip(
                MigrationDiagnosticCode.UNKNOWN_SCHEMA,
                section_name,
                section,
                0,
                0,
                f"snapshot section {section_name!r} uses unregistered schema "
                f"{section.schema!r}",
            )
        if section.version > definition.current_version:
            return self._skip(
                MigrationDiagnosticCode.UNSUPPORTED_NEWER_VERSION,
                section_name,
                section,
                definition.minimum_version,
                definition.current_version,
                f"snapshot section {section_name!r} version {section.version} is "
                f"newer than supported {definition.minimum_version}.."
                f"{definition.current_version}",
            )
        if section.version < definition.minimum_version:
            return self._skip(
                MigrationDiagnosticCode.UNSUPPORTED_OLDER_VERSION,
                section_name,
                section,
                definition.minimum_version,
                definition.current_version,
                f"snapshot section {section_name!r} version {section.version} is "
                f"older than supported {definition.minimum_version}.."
                f"{definition.current_version}",
            )

        fields: Mapping[str, object] = deepcopy(dict(section.fields))
        for version in range(section.version, definition.current_version):
            migrator = definition.migrations.get(version)
            if migrator is None:
                return self._skip(
                    MigrationDiagnosticCode.MISSING_MIGRATION,
                    section_name,
                    section,
                    definition.minimum_version,
                    definition.current_version,
                    f"snapshot section {section_name!r} has no migration from "
                    f"version {version} to {version + 1}",
                    version=version,
                )
            try:
                migrated = migrator(MappingProxyType(deepcopy(dict(fields))))
                if not isinstance(migrated, Mapping):
                    raise TypeError("migration result must be an object")
                fields = deepcopy(dict(migrated))
            except Exception:
                return self._skip(
                    MigrationDiagnosticCode.MIGRATION_FAILED,
                    section_name,
                    section,
                    definition.minimum_version,
                    definition.current_version,
                    f"snapshot section {section_name!r} migration failed from "
                    f"version {version} to {version + 1}",
                    version=version,
                )

        try:
            migrated_section = SnapshotSection(
                section.schema, definition.current_version, fields
            )
            valid = definition.validator(
                MappingProxyType(deepcopy(dict(migrated_section.fields)))
            )
        except (Exception, SnapshotError):
            valid = False
        if not valid:
            return self._skip(
                MigrationDiagnosticCode.VALIDATION_FAILED,
                section_name,
                section,
                definition.minimum_version,
                definition.current_version,
                f"snapshot section {section_name!r} failed current-schema "
                "validation after migration",
                version=definition.current_version,
            )
        return MigrationResult(migrated_section)

    @staticmethod
    def _skip(
        code: MigrationDiagnosticCode,
        section_name: str,
        section: SnapshotSection,
        minimum: int,
        current: int,
        message: str,
        *,
        version: int | None = None,
    ) -> MigrationResult:
        diagnostic = MigrationDiagnostic(
            code,
            section_name,
            section.schema,
            section.version if version is None else version,
            minimum,
            current,
            message,
        )
        return MigrationResult(None, (diagnostic,))


__all__ = [
    "MigrationDiagnostic",
    "MigrationDiagnosticCode",
    "MigrationError",
    "MigrationErrorCode",
    "MigrationResult",
    "SectionMigrationRegistry",
    "SectionMigrator",
    "SectionValidator",
]
