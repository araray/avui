"""Corpus validation for the shared registry-entry contract (Table 14.9).

The corpus under ``tests/plugins/`` is implementation-neutral: both the C++ and
Python realizations consume it at integration (P2/P3). These tests freeze the
corpus itself — canonical byte form, manifest indexing, schema validity of every
case, nine-kind coverage, and the duplicate/override registration outcomes of
AVUI-PLG-005/006 — so a conformance run against a corrupt corpus cannot pass.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[2]
CORPUS = ROOT / "tests/plugins"
SCHEMA_PATH = ROOT / "schemas/avui.registry-entry.v1.schema.json"

NINE_KINDS = frozenset(
    {
        "widgets",
        "providers",
        "commands",
        "transforms",
        "themes",
        "backends",
        "serializers",
        "config-extensions",
        "dev-tools",
    }
)
OUTCOMES = frozenset({"registered", "duplicate-rejected", "overridden"})


def _canonical_bytes(value: object) -> str:
    return (
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        + "\n"
    )


def _read(relative: str) -> tuple[Path, Any]:
    path = CORPUS / relative
    return path, json.loads(path.read_text(encoding="utf-8"))


def test_registry_entry_schema_is_valid_and_self_describing() -> None:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    assert schema["$id"] == "avui.registry-entry/v1"
    assert schema["properties"]["schema"]["const"] == "avui.registry-entry/v1"
    assert set(schema["properties"]["kind"]["enum"]) == NINE_KINDS


def test_corpus_files_are_canonical_json() -> None:
    for path in sorted(CORPUS.rglob("*.json")):
        text = path.read_text(encoding="utf-8")
        assert text.endswith("\n") and not text.endswith("\n\n"), path
        assert text == _canonical_bytes(json.loads(text)), path


def test_manifest_is_closed_and_fully_indexed() -> None:
    manifest_path, manifest = _read("manifest.json")
    assert manifest["schema"] == "avui.plugin-corpus/v1"
    assert manifest["registryEntrySchema"] == "avui.registry-entry/v1"
    assert (
        manifest["registryEntrySchemaPath"]
        == "schemas/avui.registry-entry.v1.schema.json"
    )
    assert manifest["ruleIds"] == sorted(manifest["ruleIds"])
    case_paths = []
    for case in manifest["cases"]:
        assert set(case) == {"id", "path", "expect", "kinds", "ruleIds"}, case
        assert case["expect"] in {"valid", "invalid"}
        assert case["ruleIds"] == [] or set(case["ruleIds"]) <= set(manifest["ruleIds"])
        case_paths.append(case["path"])
    scenario_paths = []
    scenario_step_paths = []
    for scenario in manifest["scenarios"]:
        assert set(scenario) == {"id", "path", "ruleIds"}
        scenario_paths.append(scenario["path"])
        _, scenario_doc = _read(scenario["path"])
        for step in scenario_doc["steps"]:
            scenario_step_paths.append(step["case"])
    on_disk = sorted(
        path.relative_to(CORPUS).as_posix()  # manifest paths are posix-spelled
        for path in CORPUS.rglob("*.json")
        if path != manifest_path
    )
    assert sorted(case_paths + scenario_paths + scenario_step_paths) == on_disk
    assert case_paths == sorted(case_paths)


def test_valid_cases_validate_and_cover_all_nine_kinds() -> None:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    validator = Draft202012Validator(schema)
    _, manifest = _read("manifest.json")
    valid = [case for case in manifest["cases"] if case["expect"] == "valid"]
    kinds: set[str] = set()
    for case in valid:
        _, entry = _read(case["path"])
        assert not tuple(validator.iter_errors(entry)), case["path"]
        kinds.update(case["kinds"])
        assert entry["kind"] in NINE_KINDS
    assert kinds == NINE_KINDS


def test_invalid_cases_are_rejected() -> None:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    validator = Draft202012Validator(schema)
    _, manifest = _read("manifest.json")
    invalid = [case for case in manifest["cases"] if case["expect"] == "invalid"]
    assert invalid, "corpus must carry hostile fixtures"
    for case in invalid:
        _, entry = _read(case["path"])
        errors = tuple(validator.iter_errors(entry))
        assert errors, f"{case['path']} unexpectedly validates"


def test_schema_freezes_a_keyword_for_every_declared_rule() -> None:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    props = schema["properties"]
    assert props["name"]["maxLength"] == 512 and "pattern" in props["name"]
    assert "pattern" in schema["$defs"]["semver"]
    assert "pattern" in props["framework"]
    assert "anyOf" in props["configSchema"]
    assert (
        "pattern" in props["capabilities"]["items"]
        and props["capabilities"]["maxItems"] == 32
    )
    assert props["kind"]["enum"] and set(props["kind"]["enum"]) == NINE_KINDS
    assert props["status"]["enum"] == ["active", "deprecated", "withdrawn"]
    assert props["priority"]["minimum"] == 0 and props["priority"]["maximum"] == 65535
    assert props["origin"]["$ref"] == "#/$defs/origin"
    assert schema["$defs"]["origin"]["additionalProperties"] is False
    assert schema["$defs"]["origin"]["oneOf"] == [
        {"required": ["path"]},
        {"required": ["uri"]},
    ]
    assert props["summary"]["maxLength"] == 256
    assert schema["additionalProperties"] is False
    deprec = next(
        a
        for a in schema["allOf"]
        if "then" in a and "deprecation" in json.dumps(a["then"])
    )
    assert deprec["if"]["properties"]["status"]["enum"] == ["deprecated", "withdrawn"]


def test_no_factory_reference_is_serializable_anywhere() -> None:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    assert schema["additionalProperties"] is False
    assert not (
        {"factory", "factoryRef", "factoryModule", "factoryFunction"}
        & set(schema["properties"])
    )
    _, manifest = _read("manifest.json")
    valid = next(case for case in manifest["cases"] if case["expect"] == "valid")
    _, entry = _read(valid["path"])
    for member in ("factory", "factoryRef", "factoryModule", "factoryFunction"):
        smuggled = {**entry, member: "avui_plugins.evil:hook"}
        assert tuple(Draft202012Validator(schema).iter_errors(smuggled)), member


def test_scenarios_freeze_duplicate_and_override_outcomes() -> None:
    _, manifest = _read("manifest.json")
    for scenario_ref in manifest["scenarios"]:
        _, scenario = _read(scenario_ref["path"])
        assert scenario["schema"] == "avui.plugin-scenario/v1"
        assert scenario_ref["id"] == scenario["id"]
        assert scenario["steps"], scenario["id"]
        seen_names: dict[str, Any] = {}
        for step in scenario["steps"]:
            assert step["outcome"] in OUTCOMES
            path, entry = _read(step["case"])
            schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
            assert not tuple(Draft202012Validator(schema).iter_errors(entry)), str(path)
            name = entry["name"]
            if step["outcome"] == "registered":
                assert name not in seen_names
                assert entry.get("overrideAcknowledged", False) is False
            elif step["outcome"] == "duplicate-rejected":
                assert name in seen_names
                assert entry.get("overrideAcknowledged", False) is False
                assert step["errorMustNameBothOrigins"] is True
                # The failure names both origins, so they must be distinguishable.
                assert seen_names[name]["origin"] != entry["origin"]
            elif step["outcome"] == "overridden":
                assert name in seen_names
                assert entry["overrideAcknowledged"] is True
                assert step["diagnosticMustNameReplacedAndReplacing"] is True
                assert seen_names[name]["origin"] != entry["origin"]
            if step["outcome"] != "duplicate-rejected":
                # A rejected registration leaves the registry unchanged.
                seen_names[name] = entry


def test_trust_isolation_classification_is_truthful_metadata() -> None:
    _, manifest = _read("manifest.json")
    isolated = [
        case
        for case in manifest["cases"]
        if case["expect"] == "valid" and "trust-isolation" in case["ruleIds"]
    ]
    assert isolated
    for case in isolated:
        _, entry = _read(case["path"])
        assert entry["trustIsolation"] == "out-of-process-isolated"
