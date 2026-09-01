"""Versioned snapshot section migration (AVUI-SER-006)."""

from __future__ import annotations

from collections.abc import Mapping

import pytest

from avui.persistence import (
    MigrationDiagnosticCode,
    MigrationError,
    MigrationErrorCode,
    SectionMigrationRegistry,
    SnapshotSection,
)


def _registry(calls: list[str] | None = None) -> SectionMigrationRegistry:
    registry = SectionMigrationRegistry()
    registry.register_section(
        "avui.session/v1",
        minimum_version=1,
        current_version=3,
        validator=lambda fields: (
            isinstance(fields.get("follow"), bool)
            and isinstance(fields.get("history"), list)
        ),
    )

    def one_to_two(fields: Mapping[str, object]) -> Mapping[str, object]:
        if calls is not None:
            calls.append("1->2")
        return {
            "history": [fields["draft"]],
        }

    def two_to_three(fields: Mapping[str, object]) -> Mapping[str, object]:
        if calls is not None:
            calls.append("2->3")
        return {**fields, "follow": True}

    registry.register_migration("avui.session/v1", 1, one_to_two)
    registry.register_migration("avui.session/v1", 2, two_to_three)
    return registry


def test_migration_applies_adjacent_chain_and_validates_current_schema() -> None:
    calls: list[str] = []
    registry = _registry(calls)
    original = SnapshotSection("avui.session/v1", 1, {"draft": "hello"})
    result = registry.migrate("agent-session", original)
    assert result.ready
    assert result.section is not None
    assert result.section.version == 3
    assert result.section.fields == {"history": ["hello"], "follow": True}
    assert result.diagnostics == ()
    assert calls == ["1->2", "2->3"]
    assert original.version == 1
    assert original.fields == {"draft": "hello"}


def test_migration_skips_newer_section_with_named_supported_range() -> None:
    result = _registry().migrate(
        "agent-session",
        SnapshotSection("avui.session/v1", 4, {"history": [], "follow": True}),
    )
    assert not result.ready
    (diagnostic,) = result.diagnostics
    assert diagnostic.code is MigrationDiagnosticCode.UNSUPPORTED_NEWER_VERSION
    assert diagnostic.section == "agent-session"
    assert diagnostic.version == 4
    assert diagnostic.minimum_supported == 1
    assert diagnostic.current_supported == 3
    assert "agent-session" in diagnostic.message
    assert "4" in diagnostic.message
    assert "1..3" in diagnostic.message


def test_missing_failed_and_invalid_migrations_expose_no_state() -> None:
    missing = SectionMigrationRegistry()
    missing.register_section(
        "avui.session/v1",
        minimum_version=1,
        current_version=2,
        validator=lambda _fields: True,
    )
    result = missing.migrate(
        "session", SnapshotSection("avui.session/v1", 1, {"draft": "safe"})
    )
    assert not result.ready
    assert result.diagnostics[0].code is MigrationDiagnosticCode.MISSING_MIGRATION

    failed = SectionMigrationRegistry()
    failed.register_section(
        "avui.session/v1",
        minimum_version=1,
        current_version=2,
        validator=lambda _fields: True,
    )

    def explode(_fields: Mapping[str, object]) -> Mapping[str, object]:
        raise RuntimeError("boom")

    failed.register_migration("avui.session/v1", 1, explode)
    result = failed.migrate(
        "session", SnapshotSection("avui.session/v1", 1, {"draft": "safe"})
    )
    assert not result.ready
    assert result.diagnostics[0].code is MigrationDiagnosticCode.MIGRATION_FAILED

    result = _registry().migrate(
        "session", SnapshotSection("avui.session/v1", 3, {"history": []})
    )
    assert not result.ready
    assert result.diagnostics[0].code is MigrationDiagnosticCode.VALIDATION_FAILED


def test_migration_registration_is_closed_and_adjacent() -> None:
    registry = SectionMigrationRegistry()
    registry.register_section(
        "avui.session/v1",
        minimum_version=1,
        current_version=2,
        validator=lambda _fields: True,
    )
    with pytest.raises(MigrationError) as caught:
        registry.register_section(
            "avui.session/v1",
            minimum_version=1,
            current_version=2,
            validator=lambda _fields: True,
        )
    assert caught.value.code is MigrationErrorCode.DUPLICATE_REGISTRATION

    with pytest.raises(MigrationError) as caught:
        registry.register_migration("avui.session/v1", 2, lambda fields: fields)
    assert caught.value.code is MigrationErrorCode.INVALID_REGISTRATION
