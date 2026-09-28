#!/usr/bin/env python3
"""Verify the shared corpus manifest (B07-P1).

Checks that every domain path in tests/golden/corpus_manifest.json exists
and is non-empty, that no duplicate "shared" copy of a relocated corpus
remains, and that every declared-difference pointer resolves. Local,
deterministic, no network.
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "tests" / "golden" / "corpus_manifest.json"
ID_PATTERN = re.compile(r"^AVUI-[A-Z0-9]+-\d{3}$")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    args = parser.parse_args(argv)
    document = json.loads(MANIFEST.read_text(encoding="utf-8"))
    problems: list[str] = []
    seen_paths: dict[str, str] = set()  # type: ignore[assignment]
    seen_paths = {}
    for domain in document.get("domains", []):
        name = domain.get("domain", "?")
        relative = domain.get("path", "")
        target = ROOT / relative
        if not target.is_dir():
            problems.append(f"{name}: missing directory {relative}")
        elif not any(target.iterdir()):
            problems.append(f"{name}: empty directory {relative}")
        if relative in seen_paths:
            problems.append(
                f"{name}: duplicate path with {seen_paths[relative]}"
            )
        seen_paths[relative] = name
        for identifier in domain.get("requirements", []):
            if not ID_PATTERN.match(identifier):
                problems.append(f"{name}: bad requirement ID {identifier!r}")
        for pointer in domain.get("declaredDifferences", []):
            inner = pointer.split(" ")[0]
            if "*" in inner:
                glob_target = list(ROOT.glob(inner))
                if not glob_target:
                    problems.append(f"{name}: declared-difference glob empty: {pointer}")
            elif not (ROOT / inner).exists():
                problems.append(f"{name}: declared-difference pointer missing: {pointer}")
    # No stale copies of the relocated display-list corpus remain.
    stale = ROOT / "cpp" / "tests" / "golden" / "data"
    if stale.exists():
        problems.append("stale copy remains at cpp/tests/golden/data")
    for problem in problems:
        print(f"FAIL {problem}")
    if problems:
        return 1
    print(
        f"corpus manifest OK: {len(document['domains'])} domains, "
        f"{sum(len(d.get('declaredDifferences', [])) for d in document['domains'])} declared-difference pointers"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
