"""Validation of the implementation-neutral legacy migration corpus.

The corpus under ``tests/migration/`` (manifest ``avui.migration-corpus/v1``)
freezes the normative legacy migration mapping, fixtures, canonical v1
artifacts, frozen migration reports, and the ``avui.migration-report/v1``
result schema. This module validates the corpus itself: structure,
provenance, requirement IDs, mapping-table coverage, fixture safety,
frozen-artifact determinism against the ordinary migration pipeline, and the
no-clobber contract declarations. It never executes fixture content.
"""

from __future__ import annotations

import copy
import json
import os
import tempfile
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from jsonschema import Draft202012Validator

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
)

CORPUS = Path(__file__).resolve().parents[2] / "tests" / "migration"
MANIFEST = CORPUS / "avui.migration-corpus.v1.json"
MAPPING = CORPUS / "avui.migration-mapping.v1.json"
REPORT_SCHEMA = CORPUS / "avui.migration-report.v1.schema.json"

REQUIRED_REQUIREMENTS = {
    "AVUI-MAINT-021",
    "AVUI-MAINT-022",
    "AVUI-MAINT-023",
    "AVUI-MAINT-024",
    "AVUI-MAINT-026",
    "AVUI-MAINT-027",
    "AVUI-CFG-012",
    "AVUI-CLI-005",
    "AC-21",
}

# Normative legacy surfaces of docs/specs/15-acceptance-roadmap-migration.md
# §16.5.1 Table 16.16 (25 rows), verbatim from the spec table.
TABLE_16_16_SURFACES = {
    "`Avui()`",
    "`ScreenManager` singleton",
    "`Window`",
    "`Component` base",
    "`add_window(dim_y, dim_x, pos_y, pos_x, *tags)`",
    "`get_win_by_tag(tag)`",
    "`wprint(y, x, text, *tags)`",
    "`show_win(tag)` / `hide_win(tag)`",
    "`move_win(tag, y, x)`",
    "`window_title(tag, title)`",
    "Tag lists in AVUI2 YAML state files",
    "Curses panel stacking",
    "`finalize()`",
    "`ComponentState` monolith",
    "`Event` / `EventType`",
    "`Channel` broadcast as routing",
    "`DataSource` / `CommandDataSource`",
    "Component-owned data thread",
    "`DefaultTheme` color pairs",
    "Fixed `(position, size)`",
    "`save_layout` serialized class names",
    "Hard-coded `_get_component_class`",
    "Example-managed focus list",
    "Runner `setattr` binding",
    "Serialized callables (pickle/IPC, arbitrary `module:function` imports)",
}

# Normative legacy operations of docs/specs/08-tags-selectors.md §9.6.2
# Table 9.10 (6 rows), verbatim from the spec table.
TABLE_9_10_OPERATIONS = {
    "get_win_by_tag(tag)",
    "wprint(y, x, text, *tags)",
    "show_win(tag) / hide_win(tag)",
    "move_win(tag, y, x)",
    "window_title(tag, title)",
    "Tag lists in AVUI2 YAML state files",
}

# Unsafe patterns of docs/specs/15-acceptance-roadmap-migration.md §16.5.1
# Table 16.17 (5 rows), verbatim from the spec table.
TABLE_16_17_PATTERNS = {
    "widget-owned rendering threads",
    "broadcast events as routing substitute",
    "serialized callables",
    "shell-by-default execution",
    "direct curses coupling",
}

ARCHIVED_COMPONENT_CLASSES = {
    "LabelComponent",
    "ButtonComponent",
    "ListComponent",
    "ProgressBarComponent",
    "TableComponent",
    "TextBoxComponent",
}


def _load(path: Path) -> dict[str, Any]:
    document = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(document, dict), f"expected a JSON object: {path.name}"
    return document


@pytest.fixture(scope="module")
def manifest() -> dict[str, Any]:
    document = _load(MANIFEST)
    assert document["schema"] == "avui.migration-corpus/v1"
    return document


@pytest.fixture(scope="module")
def mapping() -> dict[str, Any]:
    document = _load(MAPPING)
    assert document["schema"] == "avui.migration-mapping/v1"
    return document


@pytest.fixture(scope="module")
def report_validator() -> Draft202012Validator:
    schema = _load(REPORT_SCHEMA)
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def _fixture_path(entry: dict[str, Any]) -> Path:
    relative = entry["path"]
    assert isinstance(relative, str)
    path = (CORPUS / relative).resolve()
    assert CORPUS.resolve() in path.parents, f"fixture escapes corpus: {relative}"
    return path


def _canonical_text(value: dict[str, Any]) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _run_pipeline(path: Path) -> tuple[dict[str, Any], str]:
    """Migrate a fixture through the ordinary publish pipeline (CLI parity)."""

    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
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
# Manifest structure and fixture metadata
# ---------------------------------------------------------------------------


def test_manifest_declares_sources_safety_and_requirements(
    manifest: dict[str, Any],
) -> None:
    assert manifest["normative_sources"], "corpus must cite its normative sources"
    assert set(manifest["requirement_ids"]) >= REQUIRED_REQUIREMENTS | {
        "AVUI-MAINT-025"
    }
    assert manifest["requirement_ids"]["AVUI-MAINT-025"], (
        "the optional shim requirement must record why no fixture exercises it"
    )
    safety = manifest["safety_contract"]
    assert "no fixture input is executable" in safety["summary"]
    assert len(safety["rules"]) >= 3
    assert manifest["expected_failure_codes"], "failure codes must be closed"


def test_every_fixture_has_provenance_requirements_and_expectation(
    manifest: dict[str, Any], mapping: dict[str, Any]
) -> None:
    ids = [entry["id"] for entry in manifest["fixtures"]]
    assert len(ids) == len(set(ids)), "fixture ids must be unique"
    dialect_ids = {dialect["id"] for dialect in mapping["dialects"]}
    for entry in manifest["fixtures"]:
        assert entry["provenance"], f"{entry['id']}: provenance required"
        assert any("docs/" in citation for citation in entry["provenance"]), (
            f"{entry['id']}: provenance must cite a normative source"
        )
        unknown = set(entry["requirements"]) - set(manifest["requirement_ids"])
        assert not unknown, f"{entry['id']}: unknown requirement ids {unknown}"
        assert entry["safety"], f"{entry['id']}: safety note required"
        expected = entry["expected"]
        if expected["outcome"] == "migrate":
            assert entry["form"] in dialect_ids, f"{entry['id']}: unknown form"
        else:
            assert entry["form"], (
                f"{entry['id']}: rejected inputs must describe their form"
            )
        if expected["outcome"] == "migrate":
            assert expected["dialect"] in dialect_ids
            assert expected["invariants"], f"{entry['id']}: invariants required"
            codes = expected["action_code_expectations"]
            assert codes["must_include"], f"{entry['id']}: expectations required"
        else:
            assert expected["error_code"] in manifest["expected_failure_codes"]
            assert expected["invariants"], f"{entry['id']}: invariants required"
        capability = entry["current_capability"]
        assert capability["python"] in {
            "supported",
            "rejected",
            "reserved",
            "divergent",
        }
        if capability["python"] == "divergent":
            assert capability.get("note"), "divergent capability must be recorded"


def test_fixture_files_exist_match_media_and_are_referenced(
    manifest: dict[str, Any],
) -> None:
    referenced: set[Path] = {MANIFEST, MAPPING, REPORT_SCHEMA}
    for entry in manifest["fixtures"]:
        path = _fixture_path(entry)
        assert path.is_file(), f"missing fixture file {entry['path']}"
        referenced.add(path)
        expected = entry["expected"]
        for key in ("canonical_output", "report"):
            if expected.get(key) is not None:
                artifact = (CORPUS / expected[key]).resolve()
                assert artifact.is_file(), f"{entry['id']}: missing {expected[key]}"
                referenced.add(artifact)
        if entry["expected"].get("render_expectations"):
            golden = (
                CORPUS / entry["expected"]["render_expectations"]["golden"]
            ).resolve()
            assert golden.is_file(), f"{entry['id']}: missing render golden"
            referenced.add(golden)
        if entry["media"] == "json":
            assert path.suffix == ".json" and _load(path) is not None
        else:
            assert path.suffix == ".yaml"
            assert yaml.safe_load(path.read_text(encoding="utf-8")) is not None
        if os.name != "nt":
            # Windows has no exec bit: os.access(X_OK) is true for every
            # readable file there, so the check is POSIX-only.
            assert not os.access(path, os.X_OK), (
                f"{entry['id']}: fixture must not be executable"
            )
        assert not path.read_bytes().startswith(b"#!")
    for path in CORPUS.rglob("*"):
        if path.is_file():
            assert path in referenced, f"orphan corpus file not referenced: {path.name}"


def test_yaml_fixtures_carry_no_custom_tags_or_executable_forms(
    manifest: dict[str, Any],
) -> None:
    for entry in manifest["fixtures"]:
        path = _fixture_path(entry)
        if entry["media"] != "yaml":
            continue
        # yaml.safe_load rejects unknown and python-object tags outright.
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert isinstance(document, (dict, list))
        if isinstance(document, dict):
            assert "schema" not in document or entry["id"] == "avui2-mixed-versions"


def test_result_schema_enumerates_the_mapping_vocabulary(
    report_validator: Draft202012Validator, mapping: dict[str, Any]
) -> None:
    schema = cast(dict[str, Any], report_validator.schema)
    action_enum = set(schema["$defs"]["action"]["properties"]["code"]["enum"])
    mapped_codes = {entry["code"] for entry in mapping["action_codes"]}
    assert action_enum == mapped_codes, "schema and mapping vocabularies must agree"
    confidence_enum = set(schema["$defs"]["action"]["properties"]["confidence"]["enum"])
    assert confidence_enum == {"high", "medium", "low"}
    dialect_enum = set(schema["properties"]["dialect"]["enum"])
    assert dialect_enum == {entry["id"] for entry in mapping["dialects"]}
    for entry in mapping["action_codes"]:
        assert entry["confidence"] in confidence_enum
        assert isinstance(entry["manual"], bool)
        assert entry["description"]
    for code_entry in mapping["action_codes"]:
        manual_confident = code_entry["manual"] is False
        assert manual_confident or code_entry["code"].endswith(
            (".manual", ".quarantined", ".responsive")
        ), f"{code_entry['code']}: manual action codes must be explicit"


def test_result_schema_validates_reports_and_rejects_mutations(
    report_validator: Draft202012Validator,
) -> None:
    for report_path in sorted((CORPUS / "reports").glob("*.report.json")):
        report = _load(report_path)
        report_validator.validate(report)
        mutated = copy.deepcopy(report)
        mutated["actions"][0]["confidence"] = "certain"
        with pytest.raises(Exception):
            report_validator.validate(mutated)
        mutated = copy.deepcopy(report)
        mutated["extra"] = True
        with pytest.raises(Exception):
            report_validator.validate(mutated)
    failure_envelope = {
        "schema": "avui.migration-report/v1",
        "ok": False,
        "source": "legacy.yaml",
        "target": "avui.app/v1",
        "error": {
            "code": "config.migration_dialect_unknown",
            "category": "config",
            "retryable": False,
            "message": "configuration does not match a documented AVUI2 legacy dialect",
            "context": {"top_level_keys": ["something"]},
            "remediation": "Supply a documented legacy document.",
        },
    }
    report_validator.validate(failure_envelope)


def test_mapping_table_covers_the_normative_tables(
    mapping: dict[str, Any],
) -> None:
    surfaces = {entry["legacy_surface"] for entry in mapping["concept_map"]}
    assert surfaces == TABLE_16_16_SURFACES, "Table 16.16 coverage diverged"
    operations = {entry["legacy_operation"] for entry in mapping["tag_operations"]}
    assert operations == TABLE_9_10_OPERATIONS, "Table 9.10 coverage diverged"
    patterns = {entry["pattern"] for entry in mapping["unsafe_patterns"]}
    assert patterns == TABLE_16_17_PATTERNS, "Table 16.17 coverage diverged"
    classes = {entry["legacy_class"] for entry in mapping["component_classes"]}
    assert classes == ARCHIVED_COMPONENT_CLASSES
    for entry in mapping["concept_map"]:
        for key in (
            "replacement",
            "tooling_behavior",
            "confidence",
            "normative_source",
        ):
            assert entry[key], f"{entry['id']}: {key} required"
    known_codes = {code_entry["code"] for code_entry in mapping["action_codes"]}
    for entry in mapping["concept_map"]:
        if "action_codes" in entry:
            assert set(entry["action_codes"]) <= known_codes
    for entry in mapping["component_classes"]:
        assert entry["action_code"] in known_codes
    for code_entry in mapping["action_codes"]:
        assert code_entry["manual"] == (
            not code_entry["code"].endswith((".detected", ".mapped", ".argv"))
        )


def test_source_identification_contract_matches_mixed_version_fixture(
    manifest: dict[str, Any], mapping: dict[str, Any]
) -> None:
    contract = mapping["source_identification_contract"]
    assert contract["rejection_code"] in manifest["expected_failure_codes"]
    mixed = next(
        entry for entry in manifest["fixtures"] if entry["id"] == "avui2-mixed-versions"
    )
    assert mixed["expected"]["error_code"] == contract["rejection_code"]
    assert mixed["expected"]["context_expectations"]["declared_schema"] == "avui.app/v2"


def test_no_clobber_cases_are_fully_specified(manifest: dict[str, Any]) -> None:
    ids = [case["id"] for case in manifest["no_clobber_cases"]]
    assert len(ids) >= 5 and len(ids) == len(set(ids))
    for case in manifest["no_clobber_cases"]:
        unknown = set(case["requirements"]) - set(manifest["requirement_ids"])
        assert not unknown, f"{case['id']}: unknown requirement ids"
        assert case["steps"] and case["title"]
        assert isinstance(case["expected"]["exit"], int)
        assert case["expected"]["observable"], f"{case['id']}: outcomes required"


def test_corpus_covers_the_freeze_requirements(manifest: dict[str, Any]) -> None:
    covered: set[str] = set()
    for entry in manifest["fixtures"]:
        covered |= set(entry["requirements"])
    for case in manifest["no_clobber_cases"]:
        covered |= set(case["requirements"])
    missing = REQUIRED_REQUIREMENTS - covered
    assert not missing, f"corpus does not cover {sorted(missing)}"
    dialects = {entry["form"] for entry in manifest["fixtures"]}
    assert {"avui2-window-layout", "avui2-system-monitor", "avui1-legacy"} <= dialects
    assert {entry["expected"]["outcome"] for entry in manifest["fixtures"]} == {
        "migrate",
        "reject",
    }


# ---------------------------------------------------------------------------
# Behavioral cross-checks against the ordinary migration pipeline
# ---------------------------------------------------------------------------


def _supported_fixtures(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        entry
        for entry in manifest["fixtures"]
        if entry["current_capability"]["python"] == "supported"
    ]


def test_supported_fixtures_reproduce_frozen_artifacts_and_stay_pure(
    manifest: dict[str, Any], report_validator: Draft202012Validator
) -> None:
    supported = _supported_fixtures(manifest)
    assert supported, "corpus must freeze at least one supported fixture"
    for entry in supported:
        path = _fixture_path(entry)
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        before = copy.deepcopy(raw)
        report, canonical = _run_pipeline(path)
        assert raw == before, f"{entry['id']}: the transformation must not mutate input"

        report_validator.validate(report)
        frozen_report = (CORPUS / entry["expected"]["report"]).read_text(
            encoding="utf-8"
        )
        assert _canonical_text(report) == frozen_report, (
            f"{entry['id']}: live report diverged from the frozen report"
        )
        frozen_canonical = (CORPUS / entry["expected"]["canonical_output"]).read_text(
            encoding="utf-8"
        )
        assert canonical == frozen_canonical, (
            f"{entry['id']}: live canonical output diverged from the frozen artifact"
        )


def test_supported_fixture_expectations_hold_against_live_reports(
    manifest: dict[str, Any],
) -> None:
    for entry in _supported_fixtures(manifest):
        path = _fixture_path(entry)
        report, canonical = _run_pipeline(path)
        codes = {action["code"] for action in report["actions"]}
        expectations = entry["expected"]["action_code_expectations"]
        missing = set(expectations["must_include"]) - codes
        assert not missing, f"{entry['id']}: missing actions {sorted(missing)}"
        forbidden = set(expectations["must_exclude"]) & codes
        assert not forbidden, f"{entry['id']}: forbidden actions {sorted(forbidden)}"
        document = json.loads(canonical)
        assert document["schema"] == "avui.app/v1"
        assert (
            document["application"]["metadata"]["legacy_dialect"]
            == (entry["expected"]["dialect"])
        )
        summary = report["summary"]
        manual = sum(1 for action in report["actions"] if action["manual"])
        assert summary["manual"] == manual
        assert summary["automatic"] == len(report["actions"]) - manual


def test_component_type_expectations_are_declared_and_hold(
    manifest: dict[str, Any],
) -> None:
    entry = next(
        item for item in manifest["fixtures"] if item["id"] == "avui2-all-components"
    )
    expected_types = entry["expected"]["component_type_expectation"]
    assert len(expected_types) == len(ARCHIVED_COMPONENT_CLASSES)
    path = _fixture_path(entry)
    _report, canonical = _run_pipeline(path)
    document = json.loads(canonical)
    widgets = document["views"]["full_window"]["children"][0]["children"][0]["children"]
    assert [widget["type"] for widget in widgets] == expected_types


def test_render_expectations_declare_the_ac21_matrix(
    manifest: dict[str, Any],
) -> None:
    entry = next(
        item for item in manifest["fixtures"] if item["id"] == "avui2-all-components"
    )
    render = entry["expected"]["render_expectations"]
    golden = (CORPUS / render["golden"]).resolve()
    assert golden.is_file()
    assert list(render["golden_viewport"]) in [
        list(size) for size in render["terminal_size_matrix"]
    ]
    golden_text = golden.read_text(encoding="utf-8")
    lines = golden_text.splitlines()
    assert len(lines) == render["golden_viewport"][1]
    assert all(len(line) == render["golden_viewport"][0] for line in lines)
    for anchor in render["content_anchors"]:
        assert anchor in golden_text


def test_declared_rejections_are_still_structured_rejections(
    manifest: dict[str, Any],
) -> None:
    rejected = [
        entry
        for entry in manifest["fixtures"]
        if entry["expected"]["outcome"] == "reject"
        and entry["current_capability"]["python"] == "rejected"
    ]
    assert rejected, "corpus must freeze at least one still-rejected input"
    for entry in rejected:
        path = _fixture_path(entry)
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        with pytest.raises(ConfigMigrationError) as captured:
            migrate_legacy_document(raw, source=path.name)
        assert captured.value.code == entry["expected"]["error_code"]
        context = captured.value.context
        for key, value in entry["expected"]["context_expectations"].items():
            assert context.get(key) == value


def test_live_dialect_detection_agrees_with_the_mapping(
    manifest: dict[str, Any],
) -> None:
    for entry in _supported_fixtures(manifest):
        path = _fixture_path(entry)
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        migrated = migrate_legacy_document(raw, source=path.name)
        expected = LegacyDialect(entry["expected"]["dialect"])
        assert migrated.report.dialect is expected


def test_migrate_fixtures_declare_their_python_artifact_freeze(
    manifest: dict[str, Any],
) -> None:
    migrated = [
        entry
        for entry in manifest["fixtures"]
        if entry["expected"]["outcome"] == "migrate"
    ]
    assert migrated, "the corpus must declare migrate expectations"
    reserved = [
        entry
        for entry in migrated
        if entry["current_capability"]["python"] == "reserved"
    ]
    assert not reserved, (
        "every migrate fixture has a Python implementation since B02-M1; "
        "a new reserved fixture must freeze its artifacts before support"
    )
    for entry in migrated:
        if entry["current_capability"]["python"] == "reserved":
            assert entry["expected"]["canonical_output"] is None
            assert entry["expected"]["report"] is None
            assert entry["expected"]["dialect"] == "avui1-legacy"
            continue
        assert entry["expected"]["canonical_output"] is not None
        assert entry["expected"]["report"] is not None
    avui1_supported = [
        entry
        for entry in migrated
        if entry["expected"]["dialect"] == "avui1-legacy"
        and entry["current_capability"]["python"] == "supported"
    ]
    assert avui1_supported, "original-AVUI coverage must stay frozen for Python"
    for entry in avui1_supported:
        assert {"AVUI-MAINT-021", "AVUI-MAINT-024"} & set(entry["requirements"])
