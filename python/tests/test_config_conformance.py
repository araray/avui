"""Shared C++/Python declarative conformance corpus (AVUI-CFG-006)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from avui.config import (
    CompositionOptions,
    load_composed_app,
    parse_app_source,
    validate_app_structure,
)

ROOT = Path(__file__).resolve().parents[2]
CORPUS = json.loads(
    (ROOT / "tests/config/conformance/stages_1_5.json").read_text(encoding="utf-8")
)
COMPOSITION_CORPUS = json.loads(
    (ROOT / "tests/config/conformance/stages_3_4.json").read_text(encoding="utf-8")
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
