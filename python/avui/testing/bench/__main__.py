"""Command-line entry point for the local benchmark harness.

Usage::

    python -m avui.testing.bench --list
    python -m avui.testing.bench --only 'py.frame' --out local/bench/records
    python -m avui.testing.bench --cpp-binary build-bench/avui_bench

Python cases run in process; C++ cases are ingested from a compiled
``avui_bench`` binary that prints one JSON line per case. Records are written
as canonical ``avui.bench-result/v1`` documents into a bounded-retention
store; every threshold is labeled provisional (AVUI-TEST-040) and no CI is
involved. Exit codes: 0 all pass, 1 a provisional verdict failed, 2 invalid
invocation.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from .cases import build_python_cases
from .environment import git_commit
from .result import SCHEMA_ID, validate_result
from .runner import MIN_RUNS, MIN_WARMUP, run_case
from .stats import summarize
from .store import DEFAULT_KEEP, ResultStore

EXIT_PASS = 0
EXIT_FAIL = 1
EXIT_USAGE = 2


def note(message: str) -> None:
    print(f"bench: {message}", file=sys.stderr)


def _cpp_toolchain(binary: Path) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """Run the compiled C++ bench binary; return toolchain + raw cases."""

    completed = subprocess.run(
        [str(binary)],
        capture_output=True,
        text=True,
        timeout=1800,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(
            f"cpp bench binary failed ({completed.returncode}): "
            f"{completed.stderr.strip()[:512]}"
        )
    toolchain: dict[str, str] | None = None
    cases: list[dict[str, Any]] = []
    for line in completed.stdout.splitlines():
        if not line.strip():
            continue
        document = json.loads(line)
        kind = document.get("kind")
        if kind == "environment":
            toolchain = {
                "compiler": str(document.get("compiler", "unavailable"))[:256],
                "version": str(document.get("compiler_version", "unavailable"))[:256],
                "flags": str(document.get("flags", "unavailable"))[:256],
            }
        elif kind == "bench-case":
            cases.append(document)
        else:
            raise RuntimeError(f"cpp bench emitted an unknown line kind: {kind!r}")
    if toolchain is None:
        raise RuntimeError("cpp bench binary did not report its toolchain")
    return toolchain, cases


def _cpp_case_to_result(
    raw: dict[str, Any],
    *,
    toolchain: dict[str, str],
    commit: tuple[str, bool],
) -> dict[str, Any]:
    samples = raw.get("samples")
    if not isinstance(samples, list) or len(samples) < MIN_RUNS:
        raise RuntimeError(
            f"cpp case {raw.get('identifier')!r} carried fewer than "
            f"{MIN_RUNS} samples"
        )
    ops = int(raw.get("ops_per_sample", 1))
    statistics = summarize(
        [value / ops for value in samples],
        warmup_discarded=int(raw.get("warmup", 0)),
    )
    threshold_p95 = float(raw["threshold_p95_s"])
    failures: list[str] = []
    if statistics["p95_s"] > threshold_p95:
        failures.append(
            f"p95 {statistics['p95_s']:.9f}s exceeds the provisional ceiling "
            f"{threshold_p95:.9f}s"
        )
    return {
        "schema": "avui.bench-result/v1",
        "benchmark": str(raw["identifier"]),
        "runtime": "cpp",
        "mode": str(raw.get("mode", "developer")),
        "profile": "headless-deterministic",
        "unit": str(raw.get("unit", "s/op")),
        "ops_per_sample": int(raw.get("ops_per_sample", 1)),
        "runs": len(samples),
        "requirement_ids": list(raw.get("requirement_ids", [])),
        "dataset": dict(raw.get("dataset", {})),
        "threshold": {
            "p95_s": threshold_p95,
            "status": "provisional",
            "basis": str(raw.get("threshold_basis", "")),
        },
        "gate": False,
        "statistics": statistics,
        "verdict": "fail" if failures else "pass",
        "verdict_failures": failures,
        "environment": {
            "harness": {"name": "avui-bench", "version": "avui.bench/v1"},
            "commit": commit[0],
            "commit_dirty": commit[1],
            "host": {},
            "os": {},
            "runtime": dict(toolchain),
            "terminal_profile": "headless",
        },
        "rationale": str(raw.get("rationale", "")),
    }


def _finalize(
    documents: list[dict[str, Any]],
    *,
    toolchain: dict[str, str] | None,
    commit: tuple[str, bool],
) -> None:
    """Attach the cpp toolchain identity and pairwise overhead comparisons."""

    by_id = {document["benchmark"]: document for document in documents}
    for document in by_id.values():
        if toolchain is not None and document.get("runtime") == "cpp":
            document["environment"]["runtime"] = {
                key: str(value) for key, value in sorted(toolchain.items())
            }
            document["environment"]["commit"] = commit[0]
            document["environment"]["commit_dirty"] = commit[1]
    for document in by_id.values():
        comparison = document.get("comparison")
        if not isinstance(comparison, dict):
            document.pop("comparison", None)
            continue
        baseline = by_id.get(str(comparison["baseline_identifier"]))
        if baseline is None:
            document.pop("comparison", None)
            continue
        baseline_p50 = float(baseline["statistics"]["p50_s"])
        variant_p50 = float(document["statistics"]["p50_s"])
        document["comparison"] = {
            "baseline_identifier": comparison["baseline_identifier"],
            "delta_p50_s": round(variant_p50 - baseline_p50, 9),
            "overhead_ratio": (
                round(variant_p50 / baseline_p50, 6) if baseline_p50 > 0 else 0.0
            ),
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m avui.testing.bench",
        description="Run the local AVUI performance benchmark suite.",
    )
    parser.add_argument("--list", action="store_true", help="list cases and exit")
    parser.add_argument("--only", default=None, help="regex filter on case ids")
    parser.add_argument("--runs", type=int, default=MIN_RUNS)
    parser.add_argument("--warmup", type=int, default=MIN_WARMUP)
    parser.add_argument(
        "--out", default="local/bench/records", help="record store directory"
    )
    parser.add_argument("--keep", type=int, default=DEFAULT_KEEP)
    parser.add_argument(
        "--cpp-binary", default=None, help="path to a compiled avui_bench binary"
    )
    parser.add_argument(
        "--no-store", action="store_true", help="do not persist records"
    )
    args = parser.parse_args(argv)

    if args.runs < MIN_RUNS:
        print(
            f"--runs must be >= {MIN_RUNS} (AVUI-TEST-039 30-run protocol)",
            file=sys.stderr,
        )
        return EXIT_USAGE
    if args.warmup < MIN_WARMUP:
        print(f"--warmup must be >= {MIN_WARMUP}", file=sys.stderr)
        return EXIT_USAGE

    commit = git_commit()
    selected = [
        case
        for case in build_python_cases()
        if args.only is None or re.search(args.only, case.identifier)
    ]
    if args.list:
        for case in selected:
            print(
                f"{case.identifier:40s} ops={case.ops_per_sample:<6d} "
                f"p95<={case.threshold_p95_s:g}s {case.mode}"
            )
        return EXIT_PASS

    store = None if args.no_store else ResultStore(args.out, keep=args.keep)
    documents: list[dict[str, Any]] = []
    toolchain: dict[str, str] | None = None

    if args.cpp_binary:
        try:
            toolchain, raw_cases = _cpp_toolchain(Path(args.cpp_binary))
            documents.extend(
                _cpp_case_to_result(raw, toolchain=toolchain, commit=commit)
                for raw in raw_cases
            )
        except (OSError, RuntimeError, json.JSONDecodeError, KeyError) as error:
            print(f"cpp bench ingestion failed: {error}", file=sys.stderr)
            return EXIT_USAGE

    for case in selected:
        note(f"running {case.identifier}")
        documents.append(
            run_case(
                case,
                runtime="python",
                runs=args.runs,
                warmup=args.warmup,
                commit=commit,
            )
        )

    _finalize(documents, toolchain=toolchain, commit=commit)

    failures: list[str] = []
    for document in documents:
        benchmark = document.get("benchmark", "<unknown>")
        problems = validate_result(document)
        if problems:
            failures.extend(f"{benchmark}: {problem}" for problem in problems)
            continue
        if store is not None:
            store.write(document)
        statistics = document["statistics"]
        comparison = document.get("comparison")
        print(
            f"{benchmark:40s} "
            f"p50={statistics['p50_s']:.6f}s p95={statistics['p95_s']:.6f}s "
            f"verdict={document['verdict']}"
            + (
                f" (overhead x{comparison['overhead_ratio']:.3f})"
                if isinstance(comparison, dict)
                else ""
            )
        )
        if document["verdict"] == "fail":
            failures.append(f"{benchmark}: {document['verdict_failures']}")

    if failures:
        for failure in failures:
            print(f"FAIL {failure}", file=sys.stderr)
        return EXIT_FAIL
    if store is not None:
        note(f"records retained under {store.directory} (keep={store.keep})")
    note(f"schema {SCHEMA_ID}; every threshold is provisional (no gates)")
    return EXIT_PASS


if __name__ == "__main__":
    raise SystemExit(main())
