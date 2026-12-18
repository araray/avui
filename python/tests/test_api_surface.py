"""Generated classified Python API surface and compatibility contract.

Covers AVUI-OBS-039: regeneration zero-drift against the committed
manifest, exact curated coverage, and the staged provisional
classifications.

The manifest keeps state enums orthogonal per Table 3.7 (AVUI-STA-001).
"""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
from dataclasses import replace
import importlib
import importlib.resources
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from types import ModuleType
from typing import Any

import pytest

import avui


ROOT = Path(__file__).resolve().parents[2]
GENERATOR_PATH = ROOT / "scripts" / "generate_python_api_surface.py"
MANIFEST_PATH = ROOT / "python" / "avui" / "api_surface.json"


def _load_generator() -> ModuleType:
    specification = importlib.util.spec_from_file_location(
        "_avui_api_surface_generator",
        GENERATOR_PATH,
    )
    assert specification is not None and specification.loader is not None
    module = importlib.util.module_from_spec(specification)
    sys.modules[specification.name] = module
    specification.loader.exec_module(module)
    return module


GENERATOR = _load_generator()


def _manifest() -> dict[str, Any]:
    value = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    assert isinstance(value, dict)
    return value


def _recount(document: dict[str, Any]) -> None:
    counts = Counter(
        symbol["classification"] for symbol in document["symbols"]
    )
    document["summary"] = {
        "symbols": len(document["symbols"]),
        "internal": counts["internal"],
        "provisional": counts["provisional"],
        "stable": counts["stable"],
    }


def _without_symbol(document: dict[str, Any], name: str) -> dict[str, Any]:
    changed = deepcopy(document)
    changed["symbols"] = [
        symbol for symbol in changed["symbols"] if symbol["name"] != name
    ]
    _recount(changed)
    return changed


def test_generated_api_surface_has_no_drift_and_compares_to_itself() -> None:
    subprocess.run(
        [sys.executable, str(GENERATOR_PATH), "--check"],
        check=True,
    )
    subprocess.run(
        [
            sys.executable,
            str(GENERATOR_PATH),
            "--compare",
            str(MANIFEST_PATH),
        ],
        check=True,
    )
    completed = subprocess.run(
        [sys.executable, str(GENERATOR_PATH), "--stdout"],
        check=True,
        capture_output=True,
        text=True,
    )
    assert completed.stdout == MANIFEST_PATH.read_text(encoding="utf-8")


def test_manifest_covers_exactly_every_curated_export() -> None:
    document = _manifest()
    assert document["$schema"] == "avui.python-api-surface/v1"
    assert document["version"] == avui.__version__
    expected: set[str] = set()
    for module_name in document["curated_modules"]:
        module = importlib.import_module(module_name)
        expected.update(f"{module_name}.{name}" for name in module.__all__)
    symbols = document["symbols"]
    assert {symbol["name"] for symbol in symbols} == expected
    assert len(symbols) == len(expected)
    assert not GENERATOR.validate_manifest(document)
    counts = Counter(symbol["classification"] for symbol in symbols)
    assert document["summary"] == {
        "internal": counts["internal"],
        "provisional": counts["provisional"],
        "stable": counts["stable"],
        "symbols": len(symbols),
    }
    assert counts["internal"] == 0


def test_classifications_follow_core_and_staged_spec_boundaries() -> None:
    classifications = {
        symbol["name"]: symbol["classification"]
        for symbol in _manifest()["symbols"]
    }
    assert classifications["avui.Application"] == "stable"
    assert classifications["avui.widgets.Table"] == "stable"
    assert classifications["avui.widgets.Stack"] == "stable"
    assert classifications["avui.layout.StackLayout"] == "stable"
    assert classifications["avui.widgets.TreeView"] == "provisional"
    assert classifications["avui.widgets.AgentComposer"] == "provisional"
    assert classifications["avui.layout.FlexLayout"] == "provisional"
    assert classifications["avui.data.Provider"] == "stable"
    assert classifications["avui.style.Theme"] == "stable"
    # AVUI-TEST-058: every public testing symbol is provisional until the
    # stable-1.0 promotion (R7 §G policy flip, mirrors the C++ rule).
    assert classifications["avui.testing.HeadlessHarness"] == "provisional"


def test_manifest_is_installed_as_package_data() -> None:
    packaged = (
        importlib.resources.files("avui")
        .joinpath("api_surface.json")
        .read_text(encoding="utf-8")
    )
    assert packaged == MANIFEST_PATH.read_text(encoding="utf-8")


def test_compatibility_gate_requires_major_release_for_stable_breaks() -> None:
    previous = _manifest()

    removed = _without_symbol(previous, "avui.Application")
    removed["version"] = "0.1.0"
    assert any(
        "stable symbol removed without a major release: avui.Application" in issue
        for issue in GENERATOR.compatibility_issues(previous, removed)
    )

    signature_changed = deepcopy(previous)
    signature_changed["version"] = "0.1.0"
    application = next(
        symbol
        for symbol in signature_changed["symbols"]
        if symbol["name"] == "avui.Application"
    )
    application["signature"]["return"] = "int"
    assert any(
        "stable symbol signature changed without a major release" in issue
        for issue in GENERATOR.compatibility_issues(previous, signature_changed)
    )

    removed["version"] = "1.0.0"
    assert not GENERATOR.compatibility_issues(previous, removed)


def test_compatibility_gate_allows_appended_optional_parameters_only() -> None:
    previous = _manifest()
    extended = deepcopy(previous)
    application = next(
        symbol
        for symbol in extended["symbols"]
        if symbol["name"] == "avui.Application"
    )
    application["signature"]["parameters"].append(
        {
            "annotation": "int",
            "default": 1,
            "kind": "keyword-only",
            "name": "bounded_limit",
        }
    )
    assert not GENERATOR.compatibility_issues(previous, extended)

    del application["signature"]["parameters"][-1]["default"]
    assert any(
        "stable symbol signature changed without a major release" in issue
        for issue in GENERATOR.compatibility_issues(previous, extended)
    )


def test_compatibility_gate_allows_provisional_change_in_minor_release() -> None:
    previous = _manifest()
    current = _without_symbol(previous, "avui.widgets.TreeView")
    current["version"] = "0.1.0"
    assert not GENERATOR.compatibility_issues(previous, current)


def test_deprecations_require_warning_replacement_release_and_diagnostic() -> None:
    targeted = _manifest()
    targeted["deprecations"] = [
        {
            "diagnostic_code": "AVUI-W-API-RENAMED",
            "name": "avui.Application",
            "removal_release": "1.0.0",
            "replacement": "avui.View",
            "warning": "DeprecationWarning",
        }
    ]
    assert not GENERATOR.validate_manifest(targeted)

    untargeted = deepcopy(targeted)
    untargeted["deprecations"][0]["replacement"] = "avui.Missing"
    issues = GENERATOR.validate_manifest(untargeted)
    assert any("needs a distinct stable replacement" in issue for issue in issues)

    untargeted = deepcopy(targeted)
    untargeted["deprecations"][0]["warning"] = "FutureWarning"
    issues = GENERATOR.validate_manifest(untargeted)
    assert any("must use DeprecationWarning" in issue for issue in issues)


def test_semver_gate_orders_prereleases_and_rejects_leading_zero_identifiers() -> None:
    alpha = GENERATOR._semver("1.0.0-alpha.2")
    beta = GENERATOR._semver("1.0.0-beta.1")
    stable = GENERATOR._semver("1.0.0")
    assert alpha is not None and beta is not None and stable is not None
    assert alpha < beta < stable
    assert GENERATOR._semver("1.0.0-alpha.01") is None


def test_curated_surface_rejects_internal_classification() -> None:
    # AVUI-PLG-022: curated facades carry stable and provisional APIs only.
    policy = GENERATOR.load_policy(ROOT / "python" / "api_surface_policy.toml")
    internalized = replace(
        policy, defaults={**policy.defaults, "avui": "internal"}
    )
    with pytest.raises(GENERATOR.SurfaceError, match="internal symbol"):
        GENERATOR.generate_manifest(internalized)


def test_manifest_validation_rejects_internal_symbols() -> None:
    document = _manifest()
    assert not GENERATOR.validate_manifest(document)
    tampered = deepcopy(document)
    tampered["symbols"][0]["classification"] = "internal"
    tampered["summary"]["internal"] = 1
    tampered["summary"]["stable"] -= 1
    issues = GENERATOR.validate_manifest(tampered)
    assert any(
        "curated facades carry stable and provisional APIs only" in issue
        for issue in issues
    )
