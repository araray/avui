"""Command-line entry point for the local DAT-027 soak harness.

Usage::

    python -m avui.testing.soak --mode developer
    python -m avui.testing.soak --mode normative --result soak-result.json

The harness never acquires a terminal and never writes while a terminal
backend owns the screen: it runs the headless backend only. The result
document goes to ``--result`` and/or stdout as canonical JSON; progress
notes go to stderr. Exit codes: 0 pass, 1 fail, 2 invalid invocation.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .config import SoakConfig
from .harness import SoakRun
from .result import canonical_result_json, validate_result, write_result

EXIT_PASS = 0
EXIT_FAIL = 1
EXIT_USAGE = 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m avui.testing.soak",
        description="Run the local sustained-load acceptance (soak) scenario.",
    )
    parser.add_argument(
        "--mode",
        choices=("normative", "developer"),
        default=None,
        help="normative processes the full 500 MiB over the spec soak window; "
        "developer scales the volume down",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="optional JSON file with declared SoakConfig field overrides",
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

    overrides: dict[str, object] = {}
    if args.config is not None:
        try:
            loaded = json.loads(args.config.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            sys.stderr.write(f"avui: cannot read soak config: {error}\n")
            return EXIT_USAGE
        if not isinstance(loaded, dict):
            sys.stderr.write("avui: soak config document must be an object\n")
            return EXIT_USAGE
        overrides.update(loaded)
    if args.mode is not None:
        if "mode" in overrides and overrides["mode"] != args.mode:
            sys.stderr.write("avui: --mode conflicts with the config document mode\n")
            return EXIT_USAGE
        overrides["mode"] = args.mode
    try:
        config = SoakConfig.from_json(overrides)
    except Exception as error:  # noqa: BLE001 - structured message, usage exit
        sys.stderr.write(f"avui: invalid soak config: {error}\n")
        return EXIT_USAGE

    def note(message: str) -> None:
        if not args.quiet:
            sys.stderr.write(f"avui soak: {message}\n")
            sys.stderr.flush()

    note(
        f"mode={config.mode} volume={config.total_bytes} bytes "
        f"window={config.soak_window_s}s providers={config.provider_count}"
    )
    run = SoakRun(config)
    import asyncio

    document = asyncio.run(run.run())
    # The captured run is written to disk before the document is judged: a
    # closed-shape validation failure means a harness bug, and the exact
    # evidence of the real run must survive it for diagnosis.
    if args.result is not None:
        try:
            written = write_result(document, args.result)
        except OSError as error:
            sys.stderr.write(f"avui: cannot write soak result: {error}\n")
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
        + (f" failed_checks={','.join(failed_checks)}" if failed_checks else "")
    )
    if args.result is None:
        sys.stdout.write(canonical_result_json(document) + "\n")
    return EXIT_PASS if verdict == "pass" else EXIT_FAIL


if __name__ == "__main__":
    raise SystemExit(main())
