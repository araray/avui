#!/usr/bin/env python3
"""Build the machine-readable requirement→evidence map (B07-T1).

Reconciles the governance ledger's 670 canonical IDs against the landed
B07 acceptance/reference/doc evidence and emits one JSON record per ID:

- ``status``: the progress matrix's current per-ID status (row expansion)
- ``acceptance``: scenario IDs from the landed packs citing the ID
- ``reference_apps``: reference apps whose README/tests cite the ID
- ``guides``: guide documents citing the ID
- ``adrs``: decision records citing the ID

The map is deterministic (sorted inputs, canonical JSON) and is consumed
by the T1 recount to convert matrix rows from exact per-ID evidence
instead of projection.
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
MATRIX = ROOT / "docs" / "progress_matrix.md"
ACCEPTANCE = ROOT / "tests" / "acceptance"
REFERENCE = ROOT / "examples" / "reference"
GUIDES = ROOT / "docs" / "guides"
ADRS = ROOT / "docs" / "decisions"
OUTPUT = ROOT / "docs" / "audit" / "requirement-evidence-map.json"

ID_IN_TEXT = re.compile(r"\bAVUI-([A-Z0-9]+)-(\d{3})\b")


def _expand_rows() -> dict[str, str]:
    """Per-ID status from the matrix rows (grouped ranges expanded)."""

    statuses: dict[str, str] = {}
    for line in MATRIX.read_text(encoding="utf-8").splitlines():
        match = re.match(
            r"^\|\s*AVUI-([A-Z0-9]+)-([0-9][0-9…, ]*[0-9]*)\s*\|", line
        )
        if not match:
            continue
        area, numbers = match.group(1), match.group(2)
        ids: list[str] = []
        for part in numbers.split(","):
            part = part.strip()
            if "…" in part:
                low, high = part.split("…")
                ids.extend(
                    f"AVUI-{area}-{value:03d}"
                    for value in range(int(low), int(high) + 1)
                )
            elif part.isdigit():
                ids.append(f"AVUI-{area}-{int(part):03d}")
        if not ids:
            continue
        cells = [cell.strip().lower().strip("*") for cell in line.split("|")]
        left, right = cells[3], cells[4]

        def classify(cell: str) -> str:
            if "not started" in cell:
                return "not-started"
            if "deferred" in cell:
                return "deferred"
            if "n/a" in cell:
                return "na"
            if "partial" in cell:
                return "partial"
            if cell == "done":
                return "done"
            return "unknown"

        first, second = classify(left), classify(right)
        # N/A-aware combination matching the documented recount method:
        # a row N/A on one side takes the other side's status.
        if first == "na":
            row_status = second
        elif second == "na":
            row_status = first
        else:
            row_status = first if first == second else "partial"
        for identifier in ids:
            statuses[identifier] = row_status
    return statuses


def _citations(paths: list[Path], root: Path) -> dict[str, list[str]]:
    """Map requirement ID → relative artifact names citing it."""

    found: dict[str, set[str]] = {}
    for path in paths:
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for area, number in ID_IN_TEXT.findall(text):
            identifier = f"AVUI-{area}-{number}"
            found.setdefault(identifier, set()).add(
                str(path.relative_to(root))
            )
    return {
        identifier: sorted(names) for identifier, names in sorted(found.items())
    }


def _acceptance_map() -> dict[str, list[str]]:
    """Requirement ID → citing scenario IDs (from pack sources)."""

    mapping: dict[str, set[str]] = {}
    for source in sorted(ACCEPTANCE.rglob("*.py")):
        if "framework" in source.parts:
            continue
        try:
            text = source.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        scenarios = re.findall(r'id="((?:AC|S)-[^"]+)"', text)
        if not scenarios:
            continue
        for area, number in ID_IN_TEXT.findall(text):
            identifier = f"AVUI-{area}-{number}"
            mapping.setdefault(identifier, set()).update(scenarios)
    return {
        identifier: sorted(scenarios)
        for identifier, scenarios in sorted(mapping.items())
    }


def build() -> dict[str, Any]:
    statuses = _expand_rows()
    acceptance = _acceptance_map()
    reference = _citations(
        [*(REFERENCE).rglob("*.md"), *(REFERENCE).rglob("*.py")], ROOT
    )
    guides = _citations(list(GUIDES.glob("*.md")), ROOT)
    adrs = _citations(list(ADRS.glob("*.md")), ROOT)
    all_ids = sorted(set(statuses) | set(acceptance) | set(reference) | set(guides))
    records = []
    for identifier in all_ids:
        records.append(
            {
                "id": identifier,
                "matrixStatus": statuses.get(identifier, "uncited"),
                "acceptance": acceptance.get(identifier, []),
                "referenceApps": reference.get(identifier, []),
                "guides": guides.get(identifier, []),
                "adrs": adrs.get(identifier, []),
            }
        )
    return {
        "$schema": "avui.requirement-evidence-map/v1",
        "generator": "scripts/traceability_map.py",
        "records": records,
        "summary": {
            "ids": len(records),
            "withAcceptance": sum(1 for r in records if r["acceptance"]),
            "withReference": sum(1 for r in records if r["referenceApps"]),
            "withGuides": sum(1 for r in records if r["guides"]),
            "matrix": {
                status: sum(1 for r in records if r["matrixStatus"] == status)
                for status in sorted({r["matrixStatus"] for r in records})
            },
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    document = build()
    body = json.dumps(document, indent=2, ensure_ascii=False) + "\n"
    if args.check:
        current = OUTPUT.read_text(encoding="utf-8") if OUTPUT.is_file() else ""
        if current != body:
            print("DRIFT requirement-evidence-map.json", file=__import__("sys").stderr)
            return 1
        return 0
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(body, encoding="utf-8")
    print(json.dumps(document["summary"], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
