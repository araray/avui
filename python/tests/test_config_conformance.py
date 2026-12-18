"""Shared C++/Python declarative conformance corpus (AVUI-CFG-006).

The ten-stage shared corpus replays with identical verdicts and codes —
the Python loader-parity leg (AVUI-PY-022). Stage 1-5 cases pin the
closed top-level section set (AVUI-CFG-007): schema and application
required, every other section optional.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest

from avui.config import (
    CompositionOptions,
    ConstructionPlanOptions,
    RegistryValidationOptions,
    SecurityValidationOptions,
    SemanticValidationOptions,
    TrustStance,
    build_app_construction_plan,
    classify_app_security,
    core_declarative_catalog,
    load_composed_app,
    parse_app_source,
    validate_app_references,
    validate_app_registry,
    validate_app_semantics,
    validate_app_security,
    validate_app_structure,
)

ROOT = Path(__file__).resolve().parents[2]
CORPUS = json.loads(
    (ROOT / "tests/config/conformance/stages_1_5.json").read_text(encoding="utf-8")
)
COMPOSITION_CORPUS = json.loads(
    (ROOT / "tests/config/conformance/stages_3_4.json").read_text(encoding="utf-8")
)
RESOLUTION_CORPUS = json.loads(
    (ROOT / "tests/config/conformance/stages_6_7.json").read_text(encoding="utf-8")
)
SEMANTIC_CORPUS = json.loads(
    (ROOT / "tests/config/conformance/stage_8.json").read_text(encoding="utf-8")
)
SECURITY_CORPUS = json.loads(
    (ROOT / "tests/config/conformance/stage_9.json").read_text(encoding="utf-8")
)
CONSTRUCTION_CORPUS = json.loads(
    (ROOT / "tests/config/conformance/stage_10.json").read_text(encoding="utf-8")
)


def pointer(value: Any, object_path: str) -> Any:
    for raw in object_path.removeprefix("/").split("/"):
        segment = raw.replace("~1", "/").replace("~0", "~")
        value = value[int(segment)] if isinstance(value, list) else value[segment]
    return value


@pytest.mark.parametrize("case", CORPUS["cases"], ids=lambda case: case["name"])
def test_stages_1_5_diagnostic_code_parity(case: dict[str, Any]) -> None:
    parsed = parse_app_source(case["source"], f"{case['name']}.yaml")
    diagnostics = list(parsed.diagnostics)
    if parsed.document is not None:
        structural = validate_app_structure(parsed.document)
        diagnostics.extend(structural.diagnostics)
    assert sorted(item.code for item in diagnostics) == sorted(case["codes"])


@pytest.mark.parametrize(
    "case", COMPOSITION_CORPUS["cases"], ids=lambda case: case["name"]
)
def test_stages_3_4_composition_parity(case: dict[str, Any], tmp_path: Path) -> None:
    for relative, contents in case["files"].items():
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents, encoding="utf-8")
    environment = case.get("environment", {})
    result = load_composed_app(
        tmp_path / case["root"],
        CompositionOptions(
            arguments=case.get("arguments", {}),
            environment=environment.get,
        ),
    )

    assert sorted(item.code for item in result.diagnostics) == sorted(case["codes"])
    if "values" in case:
        assert result.document is not None
        for object_path, expected in case["values"].items():
            assert pointer(result.document.value, object_path) == expected
        assert sorted(result.document.secret_paths) == sorted(
            case.get("secret_paths", [])
        )


@pytest.mark.parametrize(
    "case", RESOLUTION_CORPUS["cases"], ids=lambda case: case["name"]
)
def test_stages_6_7_registry_reference_parity(case: dict[str, Any]) -> None:
    parsed = parse_app_source(case["source"], f"{case['name']}.yaml")
    assert parsed.document is not None
    catalog = core_declarative_catalog()
    slots = dict(catalog.widget_slots)
    widget_types = catalog.widget_types
    for name, names in case.get("widget_slots", {}).items():
        slots[name] = frozenset(names)
        widget_types |= {name}
    catalog = replace(
        catalog,
        widget_types=widget_types,
        plugin_names=catalog.plugin_names | frozenset(case.get("plugin_names", [])),
        widget_slots=MappingProxyType(slots),
    )
    options = RegistryValidationOptions(
        catalog=catalog,
        profile_override=case.get("profile_override"),
        max_diagnostics=case.get("max_diagnostics", 256),
    )
    registry = validate_app_registry(parsed.document, options)
    assert registry.document is not None
    references = validate_app_references(registry.document, options)
    actual = [item.code for item in registry.diagnostics]
    actual.extend(item.code for item in references.diagnostics)
    assert sorted(actual) == sorted(case["codes"])


@pytest.mark.parametrize(
    "case", SEMANTIC_CORPUS["cases"], ids=lambda case: case["name"]
)
def test_stage_8_semantic_parity(case: dict[str, Any]) -> None:
    parsed = parse_app_source(case["source"], f"{case['name']}.yaml")
    assert parsed.document is not None
    result = validate_app_semantics(
        parsed.document,
        SemanticValidationOptions(
            strict=case.get("strict", False),
            max_diagnostics=case.get("max_diagnostics", 256),
        ),
    )
    assert sorted(item.code for item in result.diagnostics) == sorted(case["codes"])


@pytest.mark.parametrize(
    "case", SECURITY_CORPUS["cases"], ids=lambda case: case["name"]
)
def test_stage_9_security_parity(case: dict[str, Any]) -> None:
    parsed = parse_app_source(case["source"], f"{case['name']}.yaml")
    assert parsed.document is not None
    parsed.document.secret_paths.update(case.get("secret_paths", []))
    if "classification" in case:
        assert (
            classify_app_security(parsed.document).to_json() == case["classification"]
        )
    result = validate_app_security(
        parsed.document,
        SecurityValidationOptions(
            trust=TrustStance(case.get("trust", "inspect-only")),
            profile_override=case.get("profile_override"),
            granted_capabilities=frozenset(case.get("granted_capabilities", [])),
            no_shell=case.get("no_shell", False),
            check_file_permissions=False,
            max_diagnostics=case.get("max_diagnostics", 256),
        ),
    )
    assert sorted(item.code for item in result.diagnostics) == sorted(case["codes"])


@pytest.mark.parametrize(
    "case", CONSTRUCTION_CORPUS["cases"], ids=lambda case: case["name"]
)
def test_stage_10_construction_parity(case: dict[str, Any]) -> None:
    parsed = parse_app_source(case["source"], f"{case['name']}.yaml")
    assert parsed.document is not None
    catalog = core_declarative_catalog()
    schemas = {
        name: schema
        for name, schema in catalog.widget_config_schemas.items()
        if name not in case.get("remove_widget_schemas", [])
    }
    catalog = replace(
        catalog,
        widget_types=catalog.widget_types | frozenset(case.get("add_widget_types", [])),
        widget_config_schemas=MappingProxyType(schemas),
    )
    result = build_app_construction_plan(
        parsed.document,
        ConstructionPlanOptions(
            catalog=catalog,
            profile_override=case.get("profile_override"),
            strict_unknown_keys=case.get("strict_unknown_keys", False),
            max_diagnostics=case.get("max_diagnostics", 256),
        ),
    )
    assert sorted(item.code for item in result.source.diagnostics) == sorted(
        case["codes"]
    )
    assert result.plan is not None
    for object_path, expected in case.get("plan_values", {}).items():
        assert pointer(result.plan.value, object_path) == expected
