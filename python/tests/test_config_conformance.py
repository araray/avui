"""Shared C++/Python declarative conformance corpus (AVUI-CFG-006)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from avui.config import parse_app_source, validate_app_structure

ROOT = Path(__file__).resolve().parents[2]
CORPUS = json.loads(
    (ROOT / "tests/config/conformance/stages_1_5.json").read_text(encoding="utf-8")
)


@pytest.mark.parametrize("case", CORPUS["cases"], ids=lambda case: case["name"])
def test_stages_1_5_diagnostic_code_parity(case: dict[str, Any]) -> None:
    parsed = parse_app_source(case["source"], f"{case['name']}.yaml")
    diagnostics = list(parsed.diagnostics)
    if parsed.document is not None:
        structural = validate_app_structure(parsed.document)
        diagnostics.extend(structural.diagnostics)
    assert sorted(item.code for item in diagnostics) == sorted(case["codes"])
