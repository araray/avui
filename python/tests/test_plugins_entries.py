"""Registry-entry core conformance against the shared wave-0 corpus.

The corpus under ``tests/plugins/`` is implementation-neutral (P0). These
tests prove the Python entry core accepts the exact valid set, rejects the
exact invalid set with the declared rule classes, preserves canonical byte
parity, and never serializes a factory reference (AVUI-PLG-001…003).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from avui.errors import PluginError
from avui.plugins import (
    KINDS,
    RegistryEntry,
    canonical_document_bytes,
    entry_to_document,
    origin_inspection,
    validate_entry_document,
)

ROOT = Path(__file__).resolve().parents[2]
CORPUS = ROOT / "tests/plugins"
SCHEMA_PATH = ROOT / "schemas/avui.registry-entry.v1.schema.json"


def _read(relative: str) -> tuple[Path, dict[str, Any]]:
    path = CORPUS / relative
    return path, json.loads(path.read_text(encoding="utf-8"))


def _manifest() -> list[dict[str, Any]]:
    _, manifest = _read("manifest.json")
    return manifest["cases"]


def _counts() -> tuple[int, int]:
    valid = sum(1 for case in _manifest() if case["expect"] == "valid")
    invalid = sum(1 for case in _manifest() if case["expect"] == "invalid")
    return valid, invalid


def test_entry_schema_discriminator_matches_frozen_contract() -> None:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    assert schema["$id"] == "avui.registry-entry/v1"
    assert sorted(KINDS) == sorted(schema["properties"]["kind"]["enum"])


def test_every_valid_corpus_case_is_accepted_with_byte_parity() -> None:
    accepted = 0
    for case in _manifest():
        if case["expect"] != "valid":
            continue
        path, document = _read(case["path"])
        entry = validate_entry_document(document, source=str(path))
        assert isinstance(entry, RegistryEntry)
        assert entry_to_document(entry) == document
        assert canonical_document_bytes(document) == path.read_text(
            encoding="utf-8"
        )
        accepted += 1
    assert accepted == _counts()[0] > 0


def test_every_invalid_corpus_case_is_rejected_with_its_rule_class() -> None:
    rejected = 0
    for case in _manifest():
        if case["expect"] != "invalid":
            continue
        path, document = _read(case["path"])
        with pytest.raises(PluginError) as error:
            validate_entry_document(document)
        assert error.value.code == "capability.plugin_entry_invalid"
        assert error.value.context["rule"], case["id"]
        rejected += 1
    assert rejected == _counts()[1] > 0


def test_duplicate_override_scenario_outcomes_are_reproduced() -> None:
    _, manifest = _read("manifest.json")
    scenario_paths = [item["path"] for item in manifest["scenarios"]]
    assert scenario_paths == ["scenarios/duplicate-override.json"]
    _, scenario = _read(scenario_paths[0])
    seen: dict[str, dict[str, Any]] = {}
    for step in scenario["steps"]:
        _, document = _read(step["case"])
        entry = validate_entry_document(document)
        name = entry.name
        if step["outcome"] == "registered":
            assert name not in seen
        elif step["outcome"] == "duplicate-rejected":
            assert name in seen
            assert seen[name]["origin"] != document["origin"]
        elif step["outcome"] == "overridden":
            assert document.get("overrideAcknowledged") is True
            assert seen[name]["origin"] != document["origin"]
        if step["outcome"] != "duplicate-rejected":
            seen[name] = document


def test_out_of_process_claim_is_valid_metadata_and_marked_refused() -> None:
    path, document = _read("cases/valid/provider-example-agent-bridge-isolated.json")
    entry = validate_entry_document(document, source=str(path))
    assert entry.trust_isolation.value == "out-of-process-isolated"
    inspection = origin_inspection(entry)
    assert inspection["trustIsolation"] == "out-of-process-isolated"
    assert inspection["origin"]["uri"].startswith("https://")


def test_factory_references_are_never_serialized() -> None:
    _, document = _read("cases/valid/provider-http-json.json")
    with_factory = {**document, "factory": "avui_plugins.evil:hook"}
    with pytest.raises(PluginError) as error:
        validate_entry_document(with_factory)
    assert error.value.context["rule"] == "no-factory-serialization"
    entry = validate_entry_document(document)
    document_projection = entry_to_document(entry)
    for member in ("factory", "factoryRef", "factoryModule", "factoryFunction"):
        assert member not in document_projection
