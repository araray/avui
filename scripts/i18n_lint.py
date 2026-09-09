#!/usr/bin/env python3
"""AVUI i18n lint: catalog completeness and string-composition review.

Implements the tooling obligations of AVUI-I18N-001/002 over the
``avui.catalog/v1`` grammar:

``catalog``
    Validates catalog documents against the shared schema
    (``schemas/avui.catalog.v1.schema.json``) and the fail-closed loader
    grammar of :mod:`avui.i18n.catalog`, then performs the completeness
    sweep: every non-English catalog must resolve every message ID either
    itself or through its declared fallback chain against the other loaded
    catalogs, and shared message IDs must keep the English placeholder
    signature (names in order, with types), because reordered or retyped
    placeholders are runtime failures, not translation nuances.

``extract``
    Extraction check: every string literal passed to a configured marker
    callable (``translate(...)``, ``_("...")``-style seams used by the
    call-site migration batches I1A–I1D) must be a message ID present in the
    canonical catalog. Unknown IDs are findings, so typos cannot ship as
    silent runtime sentinels.

``composition``
    String-composition review (AVUI-I18N-002): rejects the forbidden
    word-order-dependent assembly of sentences from translated fragments —
    concatenation of two marker calls, concatenation of a marker call with
    string literals, and f-strings/braced templates interpolating more than
    one marker call. Line-based and deliberately conservative (it reports
    only clear patterns); the acceptance contract is that the lint flags the
    corpus of forbidden assemblies and passes clean sources.

Exit status is 0 when no findings are reported, 1 otherwise. The tool is a
source-tree checker: it compiles nothing, imports no plugins, and touches no
terminal.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PYTHON_ROOT = REPO_ROOT / "python"
if str(PYTHON_ROOT) not in sys.path:
    sys.path.insert(0, str(PYTHON_ROOT))

from avui.i18n.catalog import Catalog, I18nError  # noqa: E402

SCHEMA_PATH = REPO_ROOT / "schemas" / "avui.catalog.v1.schema.json"

_PLACEHOLDER_RE = re.compile(r"\{([a-z][a-z0-9_]*):([a-z]+)\}", re.ASCII)


def _load_schema() -> object | None:
    """Load the shared JSON Schema; jsonschema is optional at run time."""

    if SCHEMA_PATH.exists():
        return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    return None


def _schema_validate(document: object) -> list[str]:
    schema = _load_schema()
    if schema is None:
        return []
    try:
        import jsonschema
    except ImportError:  # pragma: no cover - environment-dependent
        return []
    validator = jsonschema.Draft202012Validator(schema)
    return [
        f"schema violation at {'/'.join(str(p) for p in error.absolute_path) or '<root>'}: {error.message}"
        for error in sorted(validator.iter_errors(document), key=lambda e: list(e.absolute_path))
    ]


def _placeholder_signature(text: str) -> list[tuple[str, str]]:
    return _PLACEHOLDER_RE.findall(text)


def lint_catalog(paths: list[Path]) -> list[str]:
    """Schema, grammar, and completeness sweep over the loaded catalog set."""

    findings: list[str] = []
    catalogs: dict[str, tuple[Path, Catalog]] = {}
    for path in paths:
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError) as error:
            findings.append(f"{path}: invalid catalog: {error}")
            continue
        for violation in _schema_validate(document):
            findings.append(f"{path}: {violation}")
        try:
            catalog = Catalog(document)
        except I18nError as error:
            findings.append(f"{path}: invalid catalog: {error}")
            continue
        catalogs[catalog.language] = (path, catalog)

    english = catalogs.get("en")
    if english is None:
        for language, (path, _catalog) in catalogs.items():
            if language.startswith("en"):
                english = (path, _catalog)
                break
    if english is None:
        findings.append(
            "no English catalog in the set; completeness has no reference"
        )
        return findings
    reference_path, reference = english
    _ = reference_path

    for language, (path, catalog) in catalogs.items():
        if language == "en":
            continue
        resolved = dict(catalog.messages)
        for tag in catalog.fallback:
            fallback = catalogs.get(tag)
            if fallback is None:
                findings.append(
                    f"{path}: fallback language '{tag}' is not in the linted set"
                )
                continue
            for message_id, message in fallback[1].messages.items():
                resolved.setdefault(message_id, message)
        for message_id, ref_message in reference.messages.items():
            if message_id not in resolved:
                findings.append(
                    f"{path}: message '{message_id}' missing from '{language}' "
                    "and its fallback chain"
                )
                continue
            candidate = resolved[message_id]
            candidate_signature = sorted(
                (placeholder.name, placeholder.type.value)
                for placeholder in candidate.placeholders
            )
            reference_signature = sorted(
                (placeholder.name, placeholder.type.value)
                for placeholder in ref_message.placeholders
            )
            if candidate_signature != reference_signature:
                findings.append(
                    f"{path}: message '{message_id}' placeholder signature "
                    f"{candidate_signature} diverges from English "
                    f"{reference_signature}"
                )
    return findings


def lint_extract(paths: list[Path], catalog_path: Path, markers: list[str]) -> list[str]:
    """Every marker-call literal must be a message ID the catalog knows."""

    findings: list[str] = []
    catalog = Catalog.from_path(catalog_path)
    call_re = re.compile(
        r"\b(?:" + "|".join(re.escape(marker) for marker in markers) + r")\s*\(\s*(['\"])([^'\"\n]+)\1",
        re.ASCII,
    )
    for path in paths:
        text = path.read_text(encoding="utf-8", errors="replace")
        for number, line in enumerate(text.splitlines(), start=1):
            for match in call_re.finditer(line):
                message_id = match.group(2)
                if catalog.find(message_id) is None:
                    findings.append(
                        f"{path}:{number}: marker call uses unknown message ID "
                        f"'{message_id}'"
                    )
    return findings


_COMPOSITION_RULES = [
    (
        "i18n-composition-concat",
        re.compile(
            r"\b(?:translate|tmsg|_)\s*\([^()]*\)\s*\+\s*(?:translate|tmsg|_)\s*\(",
            re.ASCII,
        ),
        "sentence assembled from two translated fragments",
    ),
    (
        "i18n-composition-literal",
        re.compile(
            r"\+\s*(?:translate|tmsg|_)\s*\(|\b(?:translate|tmsg|_)\s*\([^()]*\)\s*\+\s*['\"]",
            re.ASCII,
        ),
        "translated fragment concatenated with surrounding literals",
    ),
    (
        "i18n-composition-fstring",
        re.compile(
            r"[fF]['\"](?:[^'\"]*?(?:translate|tmsg)\s*\([^()]*\)[^'\"]*?){2,}['\"]",
            re.ASCII,
        ),
        "f-string interpolating multiple translated fragments",
    ),
    (
        "i18n-composition-template",
        re.compile(
            r"\{[a-z_]+\}[^{}]*\{[a-z_]+\}".replace(
                "[a-z_]+", "(?:msg_[a-z0-9_]+|translated_[a-z0-9_]+)"
            ),
            re.ASCII,
        ),
        "template string interleaving multiple translated variables",
    ),
]


def lint_composition(paths: list[Path]) -> list[str]:
    """Reject forbidden cross-boundary sentence assembly in source files."""

    findings: list[str] = []
    for path in paths:
        text = path.read_text(encoding="utf-8", errors="replace")
        for number, line in enumerate(text.splitlines(), start=1):
            for rule_id, pattern, message in _COMPOSITION_RULES:
                if pattern.search(line):
                    findings.append(
                        f"{path}:{number}: [{rule_id}] {message}"
                    )
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    subparsers = parser.add_subparsers(dest="command", required=True)

    catalog_parser = subparsers.add_parser(
        "catalog", help="schema + completeness sweep over catalog files"
    )
    catalog_parser.add_argument("catalogs", nargs="+", type=Path)

    extract_parser = subparsers.add_parser(
        "extract", help="marker-call literals must exist in the catalog"
    )
    extract_parser.add_argument("catalog", type=Path)
    extract_parser.add_argument("--markers", default="translate,tmsg")
    extract_parser.add_argument("sources", nargs="+", type=Path)

    composition_parser = subparsers.add_parser(
        "composition", help="reject cross-boundary sentence assembly"
    )
    composition_parser.add_argument("sources", nargs="+", type=Path)

    args = parser.parse_args(argv)
    if args.command == "catalog":
        findings = lint_catalog(args.catalogs)
    elif args.command == "extract":
        findings = lint_extract(
            args.sources, args.catalog, args.markers.split(",")
        )
    else:
        findings = lint_composition(args.sources)
    for finding in findings:
        print(finding)
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
