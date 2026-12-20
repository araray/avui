"""Promotion acceptance gates for provisional API (AVUI-TEST-058).

Synthetic fixtures prove every finding mode of the classification and
bundle checkers; live tests prove the real facade, manifests, and generated
reference agree — the provisional classification itself is a cross-file
need recorded by the parent, never asserted here.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from avui.acceptance.promotion import (
    BUNDLE_SCHEMA,
    CPP_MANIFEST,
    EXIT_FINDINGS,
    EXIT_OK,
    EXIT_USAGE,
    PY_MANIFEST,
    PY_REFERENCE,
    classification_issues,
    cpp_testing_symbols,
    facade_symbols,
    main,
    promotion_issues,
    python_testing_symbols,
    reference_classifications,
    reference_issues,
    validate_promotion_bundle,
)
from avui.errors import ValidationError


def _py_manifest(entries: dict[str, str]) -> dict[str, Any]:
    return {
        "symbols": [
            {"name": name, "classification": cls, "kind": "class"}
            for name, cls in entries.items()
        ]
    }


def _cpp_manifest(entries: dict[str, str]) -> dict[str, Any]:
    return {
        "symbols": [
            {"name": name, "apiStability": cls, "kind": "class", "header": "h"}
            for name, cls in entries.items()
        ]
    }


def _reference(lines: dict[str, str]) -> str:
    return "".join(
        f"- `{name}` — class ({cls})(payload: Any)\n"
        for name, cls in lines.items()
    )


def _bundle(
    *,
    present_python: bool = True,
    present_cpp: bool = False,
    symbols: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "schema": BUNDLE_SCHEMA,
        "symbols": symbols or ["avui.testing.Event"],
        "from_class": "provisional",
        "to_class": "stable",
        "runtimes": {
            "python": {
                "manifest": "python/avui/api_surface.json",
                "references": "docs/reference/api-python.md",
                "present": present_python,
                "evidence": ["python/tests/test_headless_harness.py"]
                if present_python
                else [],
                "scope_note": "" if present_python else "absent by scope",
            },
            "cpp": {
                "manifest": "cpp/api_surface.json",
                "references": "docs/reference/api-cpp.md",
                "present": present_cpp,
                "evidence": ["cpp/tests/test_harness.cpp"] if present_cpp else [],
                "scope_note": "" if present_cpp else "no testing headers yet",
            },
        },
    }


def test_python_extraction_keys_on_name_not_source() -> None:
    manifest = _py_manifest(
        {
            "avui.testing.Event": "provisional",
            "avui.runtime.Event": "stable",
            "avui.testing.VtScreen": "stable",
        }
    )
    assert python_testing_symbols(manifest) == {
        "avui.testing.Event": "provisional",
        "avui.testing.VtScreen": "stable",
    }


def test_cpp_extraction_allows_the_empty_documented_set() -> None:
    assert cpp_testing_symbols(_cpp_manifest({})) == {}
    manifest = _cpp_manifest(
        {
            "avui::ui::Widget": "stable",
            "avui::testing::Probe": "provisional",
        }
    )
    assert cpp_testing_symbols(manifest) == {
        "avui::testing::Probe": "provisional"
    }


def test_malformed_manifests_raise_loudly() -> None:
    with pytest.raises(ValidationError, match="symbols array"):
        python_testing_symbols({})
    with pytest.raises(ValidationError, match="symbols array"):
        cpp_testing_symbols(["not", "a", "manifest"])
    with pytest.raises(ValidationError, match="non-object symbol entry"):
        python_testing_symbols({"symbols": ["bare"]})


def test_classification_issues_name_every_defect(tmp_path: Any) -> None:
    facade = ["Event", "VtScreen"]
    manifest = _py_manifest(
        {
            "avui.testing.Event": "provisional",
            "avui.testing.Zombie": "stable",
        }
    )
    findings = classification_issues(facade, manifest, _cpp_manifest({}))
    assert findings == [
        "missing: avui.testing.VtScreen is absent from the Python API "
        "manifest",
        "stale: avui.testing.Zombie is classified in the manifest but not "
        "exported by the facade",
    ]
    stable = _py_manifest(
        {"avui.testing.Event": "stable", "avui.testing.VtScreen": "stable"}
    )
    findings = classification_issues(
        ["Event", "VtScreen"], stable, _cpp_manifest({})
    )
    assert findings == [
        "classification: avui.testing.Event is 'stable', expected "
        "'provisional' (AVUI-API-006)",
        "classification: avui.testing.VtScreen is 'stable', expected "
        "'provisional' (AVUI-API-006)",
    ]


def test_classification_issues_pass_when_provisional(tmp_path: Any) -> None:
    facade = ["Event", "VtScreen"]
    manifest = _py_manifest(
        {"avui.testing.Event": "provisional", "avui.testing.VtScreen": "provisional"}
    )
    cpp = _cpp_manifest({"avui::testing::Event": "provisional"})
    assert classification_issues(facade, manifest, cpp) == []


def test_cpp_wrong_classification_is_a_finding() -> None:
    facade = ["Event"]
    manifest = _py_manifest({"avui.testing.Event": "provisional"})
    stable_cpp = _cpp_manifest({"avui::testing::Event": "stable"})
    assert classification_issues(facade, manifest, stable_cpp) == [
        "classification: avui::testing::Event is 'stable', expected "
        "'provisional' (AVUI-API-006)"
    ]


def test_reference_consistency_checks_both_directions() -> None:
    manifest = _py_manifest(
        {"avui.testing.Event": "provisional", "avui.testing.VtScreen": "stable"}
    )
    text = _reference(
        {
            "avui.testing.Event": "provisional",
            "avui.testing.Ghost": "stable",
            "avui.runtime.Event": "stable",
        }
    )
    assert reference_issues(manifest, text) == [
        "reference: avui.testing.VtScreen has no line in the generated "
        "Python API reference",
        "reference: avui.testing.Ghost is documented but absent from the "
        "manifest",
    ]
    agreeing = _reference(
        {
            "avui.testing.Event": "provisional",
            "avui.testing.VtScreen": "stable",
        }
    )
    assert reference_issues(manifest, agreeing) == []


def test_reference_parser_reads_generated_lines() -> None:
    text = _reference(
        {
            "avui.testing.Event": "stable",
            "avui.runtime.Clock": "provisional",
        }
    )
    assert reference_classifications(text) == {
        "avui.testing.Event": "stable",
        "avui.runtime.Clock": "provisional",
    }
    assert reference_classifications(
        "- `avui.testing.Event(modifiers: tuple[str, ...] = ()) -> None` — class (stable)"
    ) == {"avui.testing.Event": "stable"}


def test_valid_bundle_passes_validation() -> None:
    assert validate_promotion_bundle(_bundle()) == []


def test_bundle_structural_failures_are_exact() -> None:
    bad_schema = dict(_bundle(), schema="avui.other/v1")
    assert "schema: expected 'avui.api-promotion/v1'" in (
        validate_promotion_bundle(bad_schema)
    )
    unknown = dict(_bundle(), extra=1)
    assert "bundle: unknown fields ['extra']" in (
        validate_promotion_bundle(unknown)
    )
    missing = {
        key: value for key, value in _bundle().items() if key != "to_class"
    }
    assert "bundle: missing fields ['to_class']" in (
        validate_promotion_bundle(missing)
    )
    assert validate_promotion_bundle(None) == ["bundle: expected object"]
    empty_symbols = dict(_bundle(), symbols=[])
    assert "symbols: expected non-empty string array" in (
        validate_promotion_bundle(empty_symbols)
    )
    unsorted = dict(_bundle(), symbols=["avui.testing.Z", "avui.testing.A"])
    assert "symbols: expected sorted unique names" in (
        validate_promotion_bundle(unsorted)
    )
    duplicated = dict(
        _bundle(), symbols=["avui.testing.A", "avui.testing.A"]
    )
    assert "symbols: expected sorted unique names" in (
        validate_promotion_bundle(duplicated)
    )
    wrong_from = dict(_bundle(), from_class="stable")
    assert "from_class: promotion starts from 'provisional'" in (
        validate_promotion_bundle(wrong_from)
    )
    wrong_to = dict(_bundle(), to_class="internal")
    assert "to_class: promotion lands on 'stable'" in (
        validate_promotion_bundle(wrong_to)
    )
    no_cpp = _bundle()
    del no_cpp["runtimes"]["cpp"]
    assert "runtimes: expected exactly ['cpp', 'python'] blocks" in (
        validate_promotion_bundle(no_cpp)
    )
    extra_runtime = _bundle()
    extra_runtime["runtimes"]["node"] = extra_runtime["runtimes"]["cpp"]
    assert "runtimes: expected exactly ['cpp', 'python'] blocks" in (
        validate_promotion_bundle(extra_runtime)
    )
    silent_absence = _bundle(present_python=False)
    silent_absence["runtimes"]["python"]["scope_note"] = ""
    assert (
        "runtimes.python.scope_note: an absent runtime must record why "
        "(never silent)" in validate_promotion_bundle(silent_absence)
    )
    silent_evidence = _bundle()
    silent_evidence["runtimes"]["python"]["evidence"] = []
    assert (
        "runtimes.python.evidence: a presenting runtime must cite "
        "evidence" in validate_promotion_bundle(silent_evidence)
    )
    bad_present = _bundle()
    bad_present["runtimes"]["python"]["present"] = "yes"
    assert "runtimes.python.present: expected boolean" in (
        validate_promotion_bundle(bad_present)
    )
    bad_manifest_field = _bundle()
    bad_manifest_field["runtimes"]["python"]["manifest"] = ""
    assert (
        "runtimes.python.manifest: expected non-empty string" in (
            validate_promotion_bundle(bad_manifest_field)
        )
    )


def test_promotion_issues_require_provisional_where_present() -> None:
    py = _py_manifest({"avui.testing.Event": "stable"})
    findings = promotion_issues(_bundle(), py, _cpp_manifest({}))
    assert findings == [
        "python: avui.testing.Event is 'stable', not 'provisional'; "
        "cannot promote avui.testing.Event"
    ]
    absent = _py_manifest({"avui.testing.Other": "provisional"})
    findings = promotion_issues(_bundle(), absent, _cpp_manifest({}))
    assert findings == [
        "python: avui.testing.Event is not in the API manifest; cannot "
        "promote avui.testing.Event"
    ]
    provisional = _py_manifest({"avui.testing.Event": "provisional"})
    cpp_present = _cpp_manifest({"avui::testing::Event": "stable"})
    bundle = _bundle(present_cpp=True)
    findings = promotion_issues(bundle, provisional, cpp_present)
    assert findings == [
        "cpp: avui::testing::Event is 'stable', not 'provisional'; "
        "cannot promote avui.testing.Event"
    ]
    clean_cpp = _cpp_manifest({"avui::testing::Event": "provisional"})
    assert promotion_issues(bundle, provisional, clean_cpp) == []


def test_promotion_issues_absent_runtime_needs_no_evidence() -> None:
    py = _py_manifest({"avui.testing.Event": "provisional"})
    bundle = _bundle(present_cpp=False)
    assert promotion_issues(bundle, py, _cpp_manifest({})) == []


def test_promotion_issues_accepts_bare_facade_names() -> None:
    py = _py_manifest({"avui.testing.Event": "provisional"})
    bundle = _bundle(symbols=["Event"], present_cpp=True)
    cpp = _cpp_manifest({"avui::testing::Event": "provisional"})
    assert promotion_issues(bundle, py, cpp) == []


def _live_inputs() -> tuple[dict[str, Any], dict[str, Any], str]:
    py = json.loads(PY_MANIFEST.read_text(encoding="utf-8"))
    cpp = json.loads(CPP_MANIFEST.read_text(encoding="utf-8"))
    reference = PY_REFERENCE.read_text(encoding="utf-8")
    return py, cpp, reference


def test_live_facade_matches_the_python_manifest_exactly() -> None:
    facade = facade_symbols()
    py, _, _ = _live_inputs()
    manifest_names = set(python_testing_symbols(py))
    assert manifest_names == {f"avui.testing.{name}" for name in facade}
    assert len(facade) == 13


def test_live_manifest_and_reference_agree() -> None:
    py, _, reference = _live_inputs()
    assert reference_issues(py, reference) == []


def test_live_cpp_testing_set_is_fully_provisional() -> None:
    _, cpp, _ = _live_inputs()
    symbols = cpp_testing_symbols(cpp)
    # TEST-041 (AVUI-API-006): the C++ avui::testing headers entered the
    # surface at the R7 §G regen, every symbol provisional; TEST-058
    # keeps the facade provisional until stable-1.0.
    assert symbols
    assert set(symbols.values()) == {"provisional"}


def test_live_findings_are_classification_findings_only() -> None:
    facade = facade_symbols()
    py, cpp, _ = _live_inputs()
    findings = classification_issues(facade, py, cpp)
    qualified = {f"avui.testing.{name}" for name in facade}
    for finding in findings:
        assert finding.startswith("classification: ")
        assert any(finding.startswith(f"classification: {name} ") for name in qualified)
    assert not any(
        finding.startswith(("missing: ", "stale: ")) for finding in findings
    )


def test_live_check_exit_tracks_findings(tmp_path: Any) -> None:
    facade = facade_symbols()
    py, cpp, reference = _live_inputs()
    findings = classification_issues(facade, py, cpp)
    findings += reference_issues(py, reference)
    exit_code = main(["--check"])
    assert exit_code in (EXIT_OK, EXIT_FINDINGS)
    assert (exit_code == EXIT_FINDINGS) == bool(findings)


def test_cli_validate_bundle_exit_codes(tmp_path: Any) -> None:
    py = tmp_path / "py.json"
    cpp = tmp_path / "cpp.json"
    reference = tmp_path / "reference.md"
    py.write_text(
        json.dumps(_py_manifest({"avui.testing.Event": "provisional"})),
        encoding="utf-8",
    )
    cpp.write_text(json.dumps(_cpp_manifest({})), encoding="utf-8")
    reference.write_text(
        _reference({"avui.testing.Event": "provisional"}), encoding="utf-8"
    )
    good = tmp_path / "bundle.json"
    good.write_text(json.dumps(_bundle()), encoding="utf-8")
    assert (
        main(
            [
                "--validate-bundle",
                str(good),
                "--python-manifest",
                str(py),
                "--cpp-manifest",
                str(cpp),
                "--reference",
                str(reference),
            ]
        )
        == EXIT_OK
    )
    stable = tmp_path / "stable-py.json"
    stable.write_text(
        json.dumps(_py_manifest({"avui.testing.Event": "stable"})),
        encoding="utf-8",
    )
    assert (
        main(
            [
                "--validate-bundle",
                str(good),
                "--python-manifest",
                str(stable),
                "--cpp-manifest",
                str(cpp),
                "--reference",
                str(reference),
            ]
        )
        == EXIT_FINDINGS
    )
    broken = tmp_path / "broken.json"
    broken.write_text(json.dumps({"schema": BUNDLE_SCHEMA}), encoding="utf-8")
    assert (
        main(
            [
                "--validate-bundle",
                str(broken),
                "--python-manifest",
                str(py),
                "--cpp-manifest",
                str(cpp),
                "--reference",
                str(reference),
            ]
        )
        == EXIT_FINDINGS
    )
    assert (
        main(
            [
                "--validate-bundle",
                str(tmp_path / "absent.json"),
                "--python-manifest",
                str(py),
                "--cpp-manifest",
                str(cpp),
                "--reference",
                str(reference),
            ]
        )
        == EXIT_USAGE
    )


def test_cli_requires_a_mode() -> None:
    with pytest.raises(SystemExit) as excinfo:
        main([])
    assert excinfo.value.code == EXIT_USAGE


def test_unreadable_manifests_exit_usage(tmp_path: Any) -> None:
    assert main(["--check", "--python-manifest", str(tmp_path / "no.json")]) == (
        EXIT_USAGE
    )
