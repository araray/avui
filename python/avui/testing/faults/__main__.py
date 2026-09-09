"""Command-line entry point for the local fault-injection harness.

Usage::

    python -m avui.testing.faults --mode bounded
    python -m avui.testing.faults --scenario snapshot-disk-faults --result fault-result.json

Bounded mode is the default local profile; extended multiplies the declared
iteration counts for long local evidence runs. This is never a CI job. The
result document goes to ``--result`` and/or stdout as canonical JSON;
progress notes go to stderr. Exit codes: 0 pass, 1 fail, 2 invalid
invocation.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from .config import FaultConfig
from .result import SCHEMA_ID, canonical_result_json, validate_result, write_result
from .runner import FaultSuite

EXIT_PASS = 0
EXIT_FAIL = 1
EXIT_USAGE = 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m avui.testing.faults",
        description="Run the local fault-injection (AVUI-TEST-008) suite.",
    )
    parser.add_argument(
        "--mode",
        choices=("bounded", "extended"),
        default=None,
        help="bounded is the fast local profile; extended multiplies iterations",
    )
    parser.add_argument(
        "--scenario",
        action="append",
        default=None,
        help="run only the named scenario (repeatable; default all)",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="optional JSON file with declared FaultConfig field overrides",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="list the declared scenarios and exit",
    )
    parser.add_argument(
        "--result",
        type=Path,
        default=None,
        help="optional path for the canonical machine-readable result document",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="suppress progress notes on stderr",
    )
    args = parser.parse_args(argv)

    if args.list:
        from .scenarios import SCENARIO_REGISTRY

        for scenario_id, title, _function in SCENARIO_REGISTRY:
            sys.stdout.write(f"{scenario_id}: {title}\n")
        return EXIT_PASS

    overrides: dict[str, object] = {}
    if args.config is not None:
        try:
            loaded = json.loads(args.config.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            sys.stderr.write(f"avui: cannot read fault config: {error}\n")
            return EXIT_USAGE
        if not isinstance(loaded, dict):
            sys.stderr.write("avui: fault config document must be an object\n")
            return EXIT_USAGE
        overrides.update(loaded)
    if args.mode is not None:
        if "mode" in overrides and overrides["mode"] != args.mode:
            sys.stderr.write("avui: --mode conflicts with the config document mode\n")
            return EXIT_USAGE
        overrides["mode"] = args.mode
    try:
        config = FaultConfig.from_json(overrides)
    except Exception as error:  # noqa: BLE001 - structured message, usage exit
        sys.stderr.write(f"avui: invalid fault config: {error}\n")
        return EXIT_USAGE

    selected = list(args.scenario) if args.scenario else None
    suite = FaultSuite(config)

    def note(message: str) -> None:
        if not args.quiet:
            sys.stderr.write(f"avui faults: {message}\n")
            sys.stderr.flush()

    note(
        f"schema={SCHEMA_ID} mode={config.mode} "
        f"scenarios={'all' if selected is None else ','.join(selected)} "
        f"budget={config.scenario_budget_s}s/scenario"
    )
    try:
        document = asyncio.run(suite.run(selected))
    except Exception as error:  # noqa: BLE001 - structured message, usage exit
        sys.stderr.write(f"avui: fault suite failed to run: {error}\n")
        return EXIT_USAGE

    # The captured run is written to disk before the document is judged: a
    # closed-shape validation failure means a harness bug, and the exact
    # evidence of the real run must survive it for diagnosis.
    if args.result is not None:
        try:
            written = write_result(document, args.result)
        except OSError as error:
            sys.stderr.write(f"avui: cannot write fault result: {error}\n")
            return EXIT_USAGE
        note(f"result written to {written}")
    failures = validate_result(document)
    if failures:
        note(f"result document failed schema validation: {failures}")
        return EXIT_USAGE
    verdict = document["verdict"]
    failed_checks = document["verdict_failures"]
    note(
        f"verdict={verdict}"
        + (
            f" failed_checks={','.join(sorted(set(failed_checks)))}"
            if failed_checks
            else ""
        )
    )
    for scenario in document["scenarios"]:
        note(
            f"scenario {scenario['scenario']}: {scenario['verdict']} "
            f"({scenario['duration_s']}s)"
        )
    if args.result is None:
        sys.stdout.write(canonical_result_json(document) + "\n")
    return EXIT_PASS if verdict == "pass" else EXIT_FAIL


if __name__ == "__main__":
    raise SystemExit(main())
