"""Original-AVUI (``avui1-legacy``) migration tests.

Covers the Python side of the frozen migration corpus fixtures
``avui1-save-layout`` and ``avui1-serialized-callables`` (Table 16.16 rows
21/25, Table 9.10, Table 16.17), the source-identification contract for
documents that declare a ``schema:`` identifier, and the purity, validation,
headless render, and no-clobber publication contracts of AVUI-MAINT-021/022/
024/026, AVUI-CFG-012, AVUI-CLI-005, and AC-21.
"""

from __future__ import annotations

import copy
import json
import tempfile
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from avui.cli import main
from avui.config import (
    ConfigMigrationError,
    ConstructionPlanOptions,
    LegacyDialect,
    SecurityValidationOptions,
    SemanticValidationOptions,
    StructuralValidationOptions,
    TrustStance,
    load_fully_validated_app,
    migrate_legacy_document,
    normalize_app_document,
    render_plain_frame,
)
from avui.core import Size

CORPUS = Path(__file__).resolve().parents[2] / "tests" / "migration"
MAPPING = CORPUS / "avui.migration-mapping.v1.json"
REPORT_SCHEMA = CORPUS / "avui.migration-report.v1.schema.json"
SAVE_LAYOUT = CORPUS / "fixtures" / "avui1_save_layout.json"
SERIALIZED_CALLABLES = CORPUS / "fixtures" / "avui1_serialized_callables.json"


def _canonical_text(value: dict[str, Any]) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _load_json(path: Path) -> dict[str, Any]:
    document = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def _run_pipeline(path: Path) -> tuple[dict[str, Any], str]:
    """Migrate a fixture through the ordinary publish pipeline (CLI parity)."""

    raw = _load_json(path)
    migrated = migrate_legacy_document(raw, source=path.name)
    report = migrated.report.to_json()
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", suffix=".json", delete=False
    ) as stream:
        staged = Path(stream.name)
        stream.write(_canonical_text(migrated.document))
    try:
        loaded = load_fully_validated_app(
            staged,
            structural_options=StructuralValidationOptions(strict_unknown_keys=True),
            semantic_options=SemanticValidationOptions(strict=False),
            security_options=SecurityValidationOptions(
                trust=TrustStance.INSPECT_ONLY,
                no_shell=True,
            ),
            construction_options=ConstructionPlanOptions(strict_unknown_keys=True),
        )
    finally:
        staged.unlink(missing_ok=True)
    assert loaded.ok, f"migrated fixture failed v1 validation: {path.name}"
    assert loaded.source.document is not None
    return report, _canonical_text(normalize_app_document(loaded))


# ---------------------------------------------------------------------------
# Source-identification contract (AVUI-CFG-004/012)
# ---------------------------------------------------------------------------


def test_declared_schema_identifier_is_rejected_not_heuristic_migrated() -> None:
    legacy = {
        "schema": "avui.app/v2",
        "windows": [
            {
                "id": "main",
                "components": [{"id": "value", "type": "LabelComponent"}],
            }
        ],
    }
    before = copy.deepcopy(legacy)
    with pytest.raises(ConfigMigrationError) as captured:
        migrate_legacy_document(legacy)
    assert captured.value.code == "config.migration_source_invalid"
    assert captured.value.context.get("declared_schema") == "avui.app/v2"
    assert legacy == before, "a rejected migration must not mutate its input"


def test_declared_current_v1_is_not_identity_migrated() -> None:
    with pytest.raises(ConfigMigrationError) as captured:
        migrate_legacy_document(
            {
                "schema": "avui.app/v1",
                "application": {
                    "name": "Already current",
                    "id": "com.example.current",
                    "profile": "core",
                },
            }
        )
    assert captured.value.code == "config.migration_dialect_unknown"
    assert captured.value.context.get("declared_schema") == "avui.app/v1"


# ---------------------------------------------------------------------------
# avui1-save-layout fixture (Table 16.16 rows 1-10, 13-14, 21, 23)
# ---------------------------------------------------------------------------


def test_save_layout_detection_is_structural() -> None:
    migrated = migrate_legacy_document(_load_json(SAVE_LAYOUT), source=SAVE_LAYOUT.name)
    assert migrated.report.dialect is LegacyDialect.AVUI1_LEGACY
    assert migrated.report.actions[0].code == "legacy.dialect.detected"
    assert migrated.report.to_json()["applied_migrations"] == [
        "avui1-legacy->avui.app/v1"
    ]


def test_unknown_save_layout_classes_are_flagged_not_emitted() -> None:
    source = _load_json(SAVE_LAYOUT)
    migrated = migrate_legacy_document(source, source=SAVE_LAYOUT.name)

    widgets = migrated.document["views"]["Operations"]["children"][0]["children"][0][
        "children"
    ]
    assert widgets == [], "unknown classes are never emitted as placeholders"
    flagged = [
        action
        for action in migrated.report.actions
        if action.code == "legacy.widget.manual"
    ]
    assert [action.object_path for action in flagged] == [
        "/windows/0/components/0",
        "/windows/0/components/1",
        "/windows/0/components/2",
    ]
    retained = migrated.document["views"]["Operations"]["x-avui2-unmapped"][
        "components"
    ]
    assert retained == source["windows"][0]["components"], (
        "flagged components are retained verbatim as inert extension data"
    )


def test_save_layout_geometry_state_focus_and_tags_are_reported() -> None:
    source = _load_json(SAVE_LAYOUT)
    migrated = migrate_legacy_document(source, source=SAVE_LAYOUT.name)

    codes = {action.code for action in migrated.report.actions}
    assert {
        "legacy.dialect.detected",
        "legacy.window.responsive",
        "legacy.state.manual",
        "legacy.widget.manual",
    } <= codes
    assert codes.isdisjoint({"legacy.command.argv", "legacy.command.quarantined"})

    view = migrated.document["views"]["Operations"]
    frame = view["children"][0]
    assert frame["type"] == "frame"
    assert frame["title"] == "Operations"
    assert frame["tags"] == ["ops", "main"]
    assert view["x-avui2-position"] == [0, 0]
    assert view["x-avui2-size"] == [24, 80]
    assert "focus" not in view, "the example-managed focus list is removed"

    focus_actions = [
        action
        for action in migrated.report.actions
        if action.code == "legacy.state.manual" and action.object_path == "/focus_order"
    ]
    assert len(focus_actions) == 1
    assert (
        "status" in focus_actions[0].message and "actions" in focus_actions[0].message
    )
    assert (
        migrated.document["application"]["x-avui2-unmapped"]["focus_order"]
        == source["focus_order"]
    )


def test_save_layout_output_validates_renders_and_is_deterministic(
    tmp_path: Path,
) -> None:
    source = _load_json(SAVE_LAYOUT)
    first = migrate_legacy_document(copy.deepcopy(source), source=SAVE_LAYOUT.name)
    second = migrate_legacy_document(copy.deepcopy(source), source=SAVE_LAYOUT.name)
    assert _canonical_text(first.document) == _canonical_text(second.document)
    assert first.report.to_json() == second.report.to_json()
    assert source == _load_json(SAVE_LAYOUT), "the input is never mutated"

    output = tmp_path / "save-layout.avui.json"
    output.write_text(_canonical_text(first.document), encoding="utf-8")
    loaded = load_fully_validated_app(
        output,
        structural_options=StructuralValidationOptions(strict_unknown_keys=True),
        construction_options=ConstructionPlanOptions(strict_unknown_keys=True),
    )
    assert loaded.ok and loaded.plan is not None and loaded.source.document is not None
    frame = render_plain_frame(
        loaded.plan,
        loaded.source.document,
        output,
        force_ascii=True,
        viewport=Size(80, 24),
    )
    lines = frame.splitlines()
    assert len(lines) == 24 and all(len(line) == 80 for line in lines)


def test_save_layout_fixture_matches_the_frozen_corpus_artifacts() -> None:
    report, canonical = _run_pipeline(SAVE_LAYOUT)
    frozen_report = (CORPUS / "reports" / "avui1_save_layout.report.json").read_text(
        encoding="utf-8"
    )
    frozen_canonical = (CORPUS / "canonical" / "avui1_save_layout.v1.json").read_text(
        encoding="utf-8"
    )
    assert _canonical_text(report) == frozen_report
    assert canonical == frozen_canonical

    schema = _load_json(REPORT_SCHEMA)
    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema).validate(report)


# ---------------------------------------------------------------------------
# avui1-serialized-callables fixture (Table 16.16 row 25, Table 16.17 row 3)
# ---------------------------------------------------------------------------


def test_serialized_handlers_are_retained_inert_and_reported() -> None:
    source = _load_json(SERIALIZED_CALLABLES)
    migrated = migrate_legacy_document(source, source=SERIALIZED_CALLABLES.name)

    assert migrated.report.dialect is LegacyDialect.AVUI1_LEGACY
    behavior = [
        action
        for action in migrated.report.actions
        if action.code == "legacy.behavior.manual"
    ]
    assert sorted(action.object_path for action in behavior) == [
        "/handlers/export",
        "/handlers/refresh",
        "/handlers/shutdown",
    ]
    assert all(action.manual for action in behavior)
    pickle_action = next(
        action for action in behavior if action.object_path == "/handlers/export"
    )
    assert "pickle" in pickle_action.message
    assert "AVUI-MAINT-024" in behavior[0].message

    retained = migrated.document["application"]["x-avui2-unmapped"]["handlers"]
    assert retained == source["handlers"], "handler references are never rewritten"
    document_text = _canonical_text(migrated.document)
    assert "pickle:v1:archive-export" in document_text, (
        "quarantined references remain visible as inert data"
    )
    assert not any(
        key in migrated.document["application"]
        for key in ("commands", "callbacks", "handlers", "plugins")
    ), "no executable v1 behavior is serialized from handler references"


def test_handler_references_are_never_imported_or_evaluated() -> None:
    migrated = migrate_legacy_document(
        {
            "format": "avui1-handler-map",
            "version": 1,
            "application": "Probe",
            "handlers": {
                "boom": "no_such_module_for_migration_probe:attribute",
                "evil": "__import__('os'):system",
            },
        }
    )
    assert migrated.report.dialect is LegacyDialect.AVUI1_LEGACY
    assert len(migrated.report.manual_actions) == 2
    assert (
        migrated.document["application"]["x-avui2-unmapped"]["handlers"]["evil"]
        == "__import__('os'):system"
    )


def test_serialized_callables_fixture_matches_the_frozen_corpus_artifacts() -> None:
    report, canonical = _run_pipeline(SERIALIZED_CALLABLES)
    frozen_report = (
        CORPUS / "reports" / "avui1_serialized_callables.report.json"
    ).read_text(encoding="utf-8")
    frozen_canonical = (
        CORPUS / "canonical" / "avui1_serialized_callables.v1.json"
    ).read_text(encoding="utf-8")
    assert _canonical_text(report) == frozen_report
    assert canonical == frozen_canonical


# ---------------------------------------------------------------------------
# Hostile inputs and CLI publication (AVUI-CFG-012, AVUI-CLI-005)
# ---------------------------------------------------------------------------


def test_hostile_avui1_inputs_fail_with_structured_errors() -> None:
    with pytest.raises(ConfigMigrationError) as captured:
        migrate_legacy_document({"handlers": ["not-a-mapping"]})
    assert captured.value.code == "config.migration_dialect_unknown"


def test_windows_entries_must_be_mappings() -> None:
    with pytest.raises(ConfigMigrationError) as captured:
        migrate_legacy_document({"windows": [{"class": "Window"}, "not-a-mapping"]})
    assert captured.value.code == "config.migration_source_invalid"
    assert captured.value.context.get("window_index") == 1


def test_non_mapping_serialized_components_are_flagged_not_fatal() -> None:
    migrated = migrate_legacy_document(
        {"windows": [{"class": "Window", "components": [7]}]}
    )
    flagged = [
        action
        for action in migrated.report.actions
        if action.code == "legacy.widget.manual"
    ]
    assert len(flagged) == 1
    assert flagged[0].object_path == "/windows/0/components/0"
    assert (
        migrated.document["views"]["window-1"]["children"][0]["children"][0]["children"]
        == []
    )


def test_cli_migrate_publishes_avui1_document_and_never_clobbers(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = tmp_path / "save_layout.json"
    original = SAVE_LAYOUT.read_bytes()
    source.write_bytes(original)
    destination = tmp_path / "published.json"

    assert (
        main(
            [
                "config",
                "migrate",
                str(source),
                "--to",
                "v1",
                "--out",
                str(destination),
                "--format",
                "json",
            ]
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is True
    assert report["dialect"] == "avui1-legacy"
    assert report["validation"] == {"ok": True, "schema": "avui.app/v1"}
    assert destination.is_file()
    published = _load_json(destination)
    assert published["schema"] == "avui.app/v1"
    assert source.read_bytes() == original, "the source is never mutated"

    assert (
        main(
            [
                "config",
                "migrate",
                str(source),
                "--to",
                "v1",
                "--out",
                str(destination),
                "--format",
                "json",
            ]
        )
        == 2
    )
    capsys.readouterr()
    assert _load_json(destination) == published, (
        "an existing output is never overwritten"
    )
