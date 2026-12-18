"""Focused tests for the frozen capability-truth contract (B04-C0).

Contract under test: ``tests/capability/capability_contract.py`` (the
canonical ``avui.capability/v2`` source) with the shared corpus in
``tests/capability/capability_contract_corpus.json`` and the versioned
schema ``schemas/avui.capability.v2.schema.json``.

Normative anchors: AVUI-CTL-008/009, AVUI-MCP-010/015, AVUI-AHP-015,
AVUI-TEST-027/035/036 ([file 10, §11.1.1, §11.8.3]; [file 15, §16.1.2,
§16.2.2]; [file 16, Schema 17.3]).
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

from avui.control import (
    ImplementationCapabilityProfile,
    current_implementation_capability_profile,
)

ROOT = Path(__file__).resolve().parents[2]
CONTRACT_PATH = ROOT / "tests/capability/capability_contract.py"
CORPUS_PATH = ROOT / "tests/capability/capability_contract_corpus.json"
SCHEMA_V2_PATH = ROOT / "schemas/avui.capability.v2.schema.json"


def _load_contract() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "capability_contract", CONTRACT_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["capability_contract"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def contract() -> ModuleType:
    return _load_contract()


@pytest.fixture(scope="module")
def corpus() -> dict[str, object]:
    value = json.loads(CORPUS_PATH.read_text(encoding="utf-8"))
    assert isinstance(value, dict)
    return value


def _documents(corpus: dict[str, object], section: str) -> list[dict[str, object]]:
    value = corpus[section]
    assert isinstance(value, list)
    fixtures = [entry for entry in value if isinstance(entry, dict)]
    return fixtures


def _fixture_document(fixture: dict[str, object]) -> dict[str, object]:
    document = fixture["document"]
    assert isinstance(document, dict)
    return document


def test_v2_schema_is_valid_draft_and_accepts_v2_documents(
    corpus: dict[str, object],
) -> None:
    # Covers AVUI-AHP-012: the v2 profile must declare the AHP
    # version and any degradation (versions, state.degraded,
    # state.degradedReasons) rather than diverge silently.
    schema = json.loads(SCHEMA_V2_PATH.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)
    for fixture in _documents(corpus, "valid"):
        validator.validate(_fixture_document(fixture))
    parity = corpus["parity"]
    assert isinstance(parity, dict)
    validator.validate(parity["python"])
    validator.validate(parity["cpp"])
    for fixture in _documents(corpus, "v1Valid"):
        with pytest.raises(ValidationError):
            validator.validate(_fixture_document(fixture))


def test_corpus_v1_section_matches_the_shared_v1_corpus(
    corpus: dict[str, object], contract: ModuleType
) -> None:
    shared = json.loads(
        (ROOT / "tests/control/capability_profiles.json").read_text(encoding="utf-8")
    )
    assert isinstance(shared, dict)
    assert corpus["v1Valid"] == shared["valid"]
    for fixture in _documents(corpus, "v1Valid"):
        document = _fixture_document(fixture)
        assert document["profile"] == "avui.capability/v1"
        contract.validate_document(document)


def test_valid_fixtures_validate_under_the_contract(
    corpus: dict[str, object], contract: ModuleType
) -> None:
    for fixture in _documents(corpus, "valid"):
        document = _fixture_document(fixture)
        contract.validate_document(document)
        canonical = contract.canonical_serialization(document)
        assert json.loads(canonical) == document, fixture["name"]


def test_invalid_fixtures_fail_with_expected_structured_code(
    corpus: dict[str, object], contract: ModuleType
) -> None:
    for fixture in _documents(corpus, "invalid"):
        document = _fixture_document(fixture)
        expected = fixture["expectedCode"]
        assert isinstance(expected, str)
        with pytest.raises(contract.ContractViolation) as excinfo:
            contract.validate_document(document)
        assert excinfo.value.code == expected, fixture["name"]
        assert excinfo.value.field, fixture["name"]
        assert excinfo.value.message, fixture["name"]


def test_core_fixture_truthfully_lists_absent_adapters_and_exact_requirements(
    corpus: dict[str, object], contract: ModuleType
) -> None:
    fixtures = {
        str(fixture["name"]): _fixture_document(fixture)
        for fixture in _documents(corpus, "valid")
    }
    core = fixtures["core-producer-shaped-absent-adapters"]
    protocols = core["protocols"]
    assert isinstance(protocols, dict)
    for name in ("mcp", "ahp"):
        protocol = protocols[name]
        assert isinstance(protocol, dict)
        assert protocol["present"] is False, name
        assert protocol["enabled"] is False, name
        assert protocol["transports"] == [], name
    listed = core["unimplementedRequirements"]
    assert isinstance(listed, list)
    expected = sorted(list(contract.MCP_FAMILY) + list(contract.AHP_FAMILY))
    assert listed == expected
    assert listed == contract.unimplemented_for_profile(
        mcp_present=False, ahp_present=False
    )
    assert str(contract.OPTIONAL_REQUIREMENT_UNIVERSE[0]).startswith("AVUI-")
    assert set(listed) <= set(contract.OPTIONAL_REQUIREMENT_UNIVERSE)


def test_full_fixture_claims_protocols_only_with_conformance_evidence(
    corpus: dict[str, object], contract: ModuleType
) -> None:
    fixtures = {
        str(fixture["name"]): _fixture_document(fixture)
        for fixture in _documents(corpus, "valid")
    }
    full = fixtures["full-conformant"]
    protocols = full["protocols"]
    assert isinstance(protocols, dict)
    for name, family in (
        ("mcp", contract.MCP_FAMILY),
        ("ahp", contract.AHP_FAMILY),
    ):
        protocol = protocols[name]
        assert isinstance(protocol, dict)
        assert protocol["present"] is True, name
        conformance = protocol["conformance"]
        assert isinstance(conformance, dict), name
        evidence = conformance["evidence"]
        assert isinstance(evidence, list), name
        assert [entry["requirementId"] for entry in evidence] == list(family), name
        assert all(entry["status"] in ("pass", "deviation") for entry in evidence), name
    assert full["unimplementedRequirements"] == []

    claim_without_evidence = json.loads(json.dumps(full))
    protocols = claim_without_evidence["protocols"]
    assert isinstance(protocols, dict)
    mcp = protocols["mcp"]
    assert isinstance(mcp, dict)
    del mcp["conformance"]
    with pytest.raises(contract.ContractViolation) as excinfo:
        contract.validate_document(claim_without_evidence)
    assert excinfo.value.code == "gate.conformance-evidence"


def test_canonical_serialization_is_deterministic_and_order_insensitive(
    corpus: dict[str, object], contract: ModuleType
) -> None:
    fixture = _documents(corpus, "valid")[2]
    document = _fixture_document(fixture)
    first = contract.canonical_serialization(document)
    second = contract.canonical_serialization(document)
    assert first == second
    reshuffled = json.loads(first, object_pairs_hook=lambda pairs: dict(reversed(pairs)))
    third = contract.canonical_serialization(reshuffled)
    assert third == first
    reloaded = json.loads(first)
    assert contract.canonical_serialization(reloaded) == first


def test_v1_upgrade_path_is_truth_preserving(
    corpus: dict[str, object], contract: ModuleType
) -> None:
    v1_documents = [
        _fixture_document(fixture) for fixture in _documents(corpus, "v1Valid")
    ]
    fixtures = {
        str(fixture["name"]): _fixture_document(fixture)
        for fixture in _documents(corpus, "valid")
    }
    upgraded = contract.upgrade_v1_to_v2(v1_documents[0])
    assert upgraded == fixtures["core-minimal-upgraded"]
    assert upgraded["profile"] == "avui.capability/v2"
    assert upgraded["unimplementedRequirements"] == sorted(
        list(contract.MCP_FAMILY) + list(contract.AHP_FAMILY)
    )
    protocols = upgraded["protocols"]
    assert isinstance(protocols, dict)
    for name in ("mcp", "ahp"):
        protocol = protocols[name]
        assert isinstance(protocol, dict)
        assert protocol["present"] is False
        assert protocol["enabled"] is False
    with pytest.raises(contract.ContractViolation) as excinfo:
        contract.upgrade_v1_to_v2(v1_documents[1])
    assert excinfo.value.code == "gate.conformance-evidence"


def test_parity_gate_declared_differences_are_clean(
    corpus: dict[str, object], contract: ModuleType
) -> None:
    parity = corpus["parity"]
    assert isinstance(parity, dict)
    python_document = parity["python"]
    cpp_document = parity["cpp"]
    assert isinstance(python_document, dict) and isinstance(cpp_document, dict)
    differences = contract.parity_diff(python_document, cpp_document)
    assert differences == []
    declared = contract.parity_diff(
        parity["undeclaredExample"]["python"], cpp_document
    )
    assert declared, "undeclared divergence must be reported"
    fields = [difference.field for difference in declared]
    assert any(field.startswith("protocols.") for field in fields)


def test_current_python_producer_matches_the_frozen_v1_contract(
    contract: ModuleType,
) -> None:
    profile = current_implementation_capability_profile()
    assert isinstance(profile, ImplementationCapabilityProfile)
    document = profile.to_json()
    contract.validate_document(document)
    control_plane = document["controlPlane"]
    assert isinstance(control_plane, dict)
    operations = control_plane["operations"]
    assert isinstance(operations, list)
    catalog = list(contract.OPERATION_CATALOG)
    assert operations == [op for op in catalog if op != "config.reload"]
    grants = document["grants"]
    assert isinstance(grants, list)
    assert grants == list(contract.GRANT_CATALOG)
    protocols = document["protocols"]
    assert isinstance(protocols, dict)
    for name in ("mcp", "ahp"):
        protocol = protocols[name]
        assert isinstance(protocol, dict)
        assert protocol["present"] is False
    upgraded = contract.upgrade_v1_to_v2(document)
    assert upgraded["unimplementedRequirements"] == sorted(
        list(contract.MCP_FAMILY) + list(contract.AHP_FAMILY)
    )
