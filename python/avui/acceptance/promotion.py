"""API-promotion acceptance tooling (AVUI-TEST-058).

Two gates guard promotion out of the provisional classification that
AVUI-API-006 mandates for new public API. First, every public symbol of
the ``avui.testing`` facade must sit in each runtime's classified API
manifest as ``provisional``: a classified-but-stable facade symbol is a
loud defect, and so is an unclassified one. Second, promotion itself
requires a both-runtime evidence bundle (``avui.api-promotion/v1``): the
runtime that presents the symbol must cite evidence, and the runtime that
does not must record why — absence is visible, never silent.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

from avui.errors import AvuiError, ValidationError

BUNDLE_SCHEMA = "avui.api-promotion/v1"
REQUIRED_CLASSIFICATION = "provisional"
PROMOTED_CLASSIFICATION = "stable"
PY_TESTING_PREFIX = "avui.testing."
CPP_TESTING_PREFIX = "avui::testing::"
RUNTIMES = ("python", "cpp")

REPO_ROOT = Path(__file__).resolve().parents[3]
PY_MANIFEST = REPO_ROOT / "python" / "avui" / "api_surface.json"
CPP_MANIFEST = REPO_ROOT / "cpp" / "api_surface.json"
PY_REFERENCE = REPO_ROOT / "docs" / "reference" / "api-python.md"

_BUNDLE_FIELDS = ("from_class", "runtimes", "schema", "symbols", "to_class")
_RUNTIME_FIELDS = (
    "evidence",
    "manifest",
    "present",
    "references",
    "scope_note",
)

EXIT_OK = 0
EXIT_FINDINGS = 1
EXIT_USAGE = 2


class PromotionError(AvuiError, ValueError):
    """Raised for unreadable promotion inputs or malformed manifests."""


def facade_symbols() -> list[str]:
    """Sorted public symbols of the ``avui.testing`` facade."""

    from avui import testing

    return sorted(testing.__all__)


def _manifest_symbols(
    manifest: Any,
    *,
    name_field: str,
    class_field: str,
    prefix: str,
    runtime: str,
) -> dict[str, str]:
    if not isinstance(manifest, dict) or not isinstance(
        manifest.get("symbols"), list
    ):
        raise ValidationError(
            f"the {runtime} API manifest must carry a symbols array",
            code="acceptance.manifest_not_object",
            context={"actual_type": type(manifest).__name__},
        )
    classified: dict[str, str] = {}
    for entry in manifest["symbols"]:
        if not isinstance(entry, dict):
            raise ValidationError(
                f"the {runtime} API manifest has a non-object symbol entry",
                code="acceptance.manifest_symbol_not_object",
                context={"actual_type": type(entry).__name__},
            )
        name = entry.get(name_field)
        classification = entry.get(class_field)
        if isinstance(name, str) and name.startswith(prefix):
            classified[name] = (
                classification if isinstance(classification, str) else ""
            )
    return classified


def python_testing_symbols(manifest: Any) -> dict[str, str]:
    """Map ``avui.testing.*`` manifest names to their classifications."""

    return _manifest_symbols(
        manifest,
        name_field="name",
        class_field="classification",
        prefix=PY_TESTING_PREFIX,
        runtime="python",
    )


def cpp_testing_symbols(manifest: Any) -> dict[str, str]:
    """Map ``avui::testing::*`` manifest names to their stability.

    The R7 §G regen landed the C++ ``avui::testing`` headers, so the
    live mapping is non-empty by design: every symbol enters provisional
    (TEST-041 per AVUI-API-006; TEST-058 keeps the facade
    provisional until stable-1.0).
    """

    return _manifest_symbols(
        manifest,
        name_field="name",
        class_field="apiStability",
        prefix=CPP_TESTING_PREFIX,
        runtime="cpp",
    )


def reference_classifications(text: str) -> dict[str, str]:
    """Parse ``docs/reference/api-python.md`` lines into classifications."""

    line_re = re.compile(r"^-\s+`([^`]+)`\s+—\s+\S+\s+\(([a-z]+)\)")
    classified: dict[str, str] = {}
    for line in text.splitlines():
        match = line_re.match(line)
        if match:
            # Signatures now live inside the code span. Only the qualified
            # name is a manifest key, even when defaults contain parentheses.
            classified[match.group(1).partition("(")[0]] = match.group(2)
    return classified


def classification_issues(
    facade: list[str],
    py_manifest: Any,
    cpp_manifest: Any,
    *,
    required: str = REQUIRED_CLASSIFICATION,
) -> list[str]:
    """Check facade symbols against both runtimes' classifications."""

    py_map = python_testing_symbols(py_manifest)
    cpp_map = cpp_testing_symbols(cpp_manifest)
    findings: list[str] = []
    for symbol in facade:
        qualified = PY_TESTING_PREFIX + symbol
        classification = py_map.get(qualified)
        if classification is None:
            findings.append(
                f"missing: {qualified} is absent from the Python API "
                "manifest"
            )
        elif classification != required:
            findings.append(
                f"classification: {qualified} is {classification!r}, "
                f"expected {required!r} (AVUI-API-006)"
            )
    facade_qualified = {PY_TESTING_PREFIX + symbol for symbol in facade}
    for qualified in sorted(set(py_map) - facade_qualified):
        findings.append(
            f"stale: {qualified} is classified in the manifest but not "
            "exported by the facade"
        )
    for qualified, classification in sorted(cpp_map.items()):
        if classification != required:
            findings.append(
                f"classification: {qualified} is {classification!r}, "
                f"expected {required!r} (AVUI-API-006)"
            )
    return findings


def reference_issues(py_manifest: Any, reference_text: str) -> list[str]:
    """Check manifest classifications against the generated reference."""

    py_map = python_testing_symbols(py_manifest)
    ref_map = reference_classifications(reference_text)
    findings: list[str] = []
    for qualified, classification in sorted(py_map.items()):
        documented = ref_map.get(qualified)
        if documented is None:
            findings.append(
                f"reference: {qualified} has no line in the generated "
                "Python API reference"
            )
        elif documented != classification:
            findings.append(
                f"reference: {qualified} is {classification!r} in the "
                f"manifest but {documented!r} in the reference"
            )
    for qualified in sorted(
        symbol
        for symbol in set(ref_map) - set(py_map)
        if symbol.startswith(PY_TESTING_PREFIX)
    ):
        findings.append(
            f"reference: {qualified} is documented but absent from the "
            "manifest"
        )
    return findings


def validate_promotion_bundle(document: Any) -> list[str]:
    """Validate the closed ``avui.api-promotion/v1`` shape; return failures."""

    failures: list[str] = []
    if not isinstance(document, dict):
        return ["bundle: expected object"]
    if document.get("schema") != BUNDLE_SCHEMA:
        failures.append(f"schema: expected {BUNDLE_SCHEMA!r}")
    unknown = sorted(set(document) - set(_BUNDLE_FIELDS))
    if unknown:
        failures.append(f"bundle: unknown fields {unknown}")
    missing = sorted(set(_BUNDLE_FIELDS) - set(document))
    if missing:
        failures.append(f"bundle: missing fields {missing}")
    symbols = document.get("symbols")
    if (
        not isinstance(symbols, list)
        or not symbols
        or any(not isinstance(item, str) or not item for item in symbols)
    ):
        failures.append("symbols: expected non-empty string array")
    elif symbols != sorted(set(symbols)):
        failures.append("symbols: expected sorted unique names")
    if document.get("from_class") != REQUIRED_CLASSIFICATION:
        failures.append(
            f"from_class: promotion starts from {REQUIRED_CLASSIFICATION!r}"
        )
    if document.get("to_class") != PROMOTED_CLASSIFICATION:
        failures.append(f"to_class: promotion lands on {PROMOTED_CLASSIFICATION!r}")
    runtimes = document.get("runtimes")
    if not isinstance(runtimes, dict):
        failures.append("runtimes: expected object")
        return failures
    if sorted(runtimes) != sorted(RUNTIMES):
        failures.append(f"runtimes: expected exactly {sorted(RUNTIMES)} blocks")
    for runtime, block in sorted(runtimes.items()):
        if not isinstance(block, dict):
            failures.append(f"runtimes.{runtime}: expected object")
            continue
        block_unknown = sorted(set(block) - set(_RUNTIME_FIELDS))
        if block_unknown:
            failures.append(
                f"runtimes.{runtime}: unknown fields {block_unknown}"
            )
        block_missing = sorted(set(_RUNTIME_FIELDS) - set(block))
        if block_missing:
            failures.append(
                f"runtimes.{runtime}: missing fields {block_missing}"
            )
        for field in ("manifest", "references"):
            value = block.get(field)
            if not isinstance(value, str) or not value:
                failures.append(
                    f"runtimes.{runtime}.{field}: expected non-empty string"
                )
        present = block.get("present")
        if not isinstance(present, bool):
            failures.append(f"runtimes.{runtime}.present: expected boolean")
        evidence = block.get("evidence")
        if not isinstance(evidence, list) or any(
            not isinstance(item, str) for item in evidence
        ):
            failures.append(f"runtimes.{runtime}.evidence: expected string array")
        elif present and not evidence:
            failures.append(
                f"runtimes.{runtime}.evidence: a presenting runtime must "
                "cite evidence"
            )
        scope_note = block.get("scope_note")
        if not isinstance(scope_note, str):
            failures.append(f"runtimes.{runtime}.scope_note: expected string")
        elif not present and not scope_note:
            failures.append(
                f"runtimes.{runtime}.scope_note: an absent runtime must "
                "record why (never silent)"
            )
    return failures


def promotion_issues(
    bundle: Any,
    py_manifest: Any,
    cpp_manifest: Any,
) -> list[str]:
    """Every bundle symbol must currently sit at provisional where present."""

    findings = list(validate_promotion_bundle(bundle))
    if not isinstance(bundle, dict):
        return findings
    py_map = python_testing_symbols(py_manifest)
    cpp_map = cpp_testing_symbols(cpp_manifest)
    runtimes = bundle.get("runtimes")
    symbols = bundle.get("symbols")
    if not isinstance(runtimes, dict) or not isinstance(symbols, list):
        return findings
    for symbol in symbols:
        if not isinstance(symbol, str) or not symbol:
            continue
        qualified = (
            symbol
            if symbol.startswith(PY_TESTING_PREFIX)
            else PY_TESTING_PREFIX + symbol
        )
        bare = qualified[len(PY_TESTING_PREFIX):]
        for runtime, mapping, prefix in (
            ("python", py_map, PY_TESTING_PREFIX),
            ("cpp", cpp_map, CPP_TESTING_PREFIX),
        ):
            block = runtimes.get(runtime)
            if not isinstance(block, dict) or block.get("present") is not True:
                continue
            runtime_name = prefix + bare
            classification = mapping.get(runtime_name)
            if classification is None:
                findings.append(
                    f"{runtime}: {runtime_name} is not in the API "
                    f"manifest; cannot promote {qualified}"
                )
            elif classification != REQUIRED_CLASSIFICATION:
                findings.append(
                    f"{runtime}: {runtime_name} is {classification!r}, "
                    f"not {REQUIRED_CLASSIFICATION!r}; cannot promote "
                    f"{qualified}"
                )
    return findings


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise PromotionError(f"cannot read {path}: {error}") from error


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise PromotionError(f"cannot read {path}: {error}") from error


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m avui.acceptance",
        description=(
            "Gate API promotion out of provisional (AVUI-TEST-058, "
            "AVUI-API-006)."
        ),
    )
    parser.add_argument("--python-manifest", type=Path, default=PY_MANIFEST)
    parser.add_argument("--cpp-manifest", type=Path, default=CPP_MANIFEST)
    parser.add_argument("--reference", type=Path, default=PY_REFERENCE)
    parser.add_argument(
        "--check",
        action="store_true",
        help="check the avui.testing facade against both manifests",
    )
    parser.add_argument(
        "--validate-bundle",
        type=Path,
        default=None,
        help="validate an avui.api-promotion/v1 evidence bundle",
    )
    args = parser.parse_args(argv)
    if not args.check and args.validate_bundle is None:
        parser.error("choose --check or --validate-bundle")

    try:
        py_manifest = _read_json(args.python_manifest)
        cpp_manifest = _read_json(args.cpp_manifest)
        reference_text = _read_text(args.reference)
    except PromotionError as error:
        print(f"promotion: {error}", file=sys.stderr)
        return EXIT_USAGE

    py_map = python_testing_symbols(py_manifest)
    cpp_map = cpp_testing_symbols(cpp_manifest)
    print(
        f"promotion: python manifest classifies {len(py_map)} "
        f"avui.testing symbols; cpp manifest classifies {len(cpp_map)} "
        "avui::testing symbols (the empty set is documented, never silent)"
    )

    if args.validate_bundle is not None:
        try:
            bundle = _read_json(args.validate_bundle)
        except PromotionError as error:
            print(f"promotion: {error}", file=sys.stderr)
            return EXIT_USAGE
        if not isinstance(bundle, dict):
            print("promotion: bundle must be an object", file=sys.stderr)
            return EXIT_USAGE
        findings = promotion_issues(bundle, py_manifest, cpp_manifest)
        for finding in findings:
            print(f"FAIL {finding}")
        print(
            f"promotion: bundle cites {len(bundle.get('symbols', []))} "
            f"symbols; {len(findings)} findings (AVUI-TEST-058)"
        )
        return EXIT_FINDINGS if findings else EXIT_OK

    facade = facade_symbols()
    findings = classification_issues(facade, py_manifest, cpp_manifest)
    findings += reference_issues(py_manifest, reference_text)
    for finding in findings:
        print(f"FAIL {finding}")
    print(
        f"promotion: {len(facade)} facade symbols checked; "
        f"{len(findings)} findings (AVUI-TEST-058)"
    )
    return EXIT_FINDINGS if findings else EXIT_OK


__all__ = [
    "BUNDLE_SCHEMA",
    "CPP_MANIFEST",
    "EXIT_FINDINGS",
    "EXIT_OK",
    "EXIT_USAGE",
    "PY_MANIFEST",
    "PY_REFERENCE",
    "PROMOTED_CLASSIFICATION",
    "REQUIRED_CLASSIFICATION",
    "RUNTIMES",
    "PromotionError",
    "classification_issues",
    "cpp_testing_symbols",
    "facade_symbols",
    "promotion_issues",
    "python_testing_symbols",
    "reference_classifications",
    "reference_issues",
    "validate_promotion_bundle",
]


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
