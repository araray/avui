#!/usr/bin/env python3
"""Deterministic crash-artifact normalization and minimization (B06 Q2).

Delta-debugging minimizer for AVUI fuzz findings. It shrinks a crashing
input byte-by-byte under a fixed, reproducible schedule and writes a
normalized artifact directory:

    minimized/input.bin     minimal reproducer
    minimized/steps.json    what was tried, in order
    minimized/finding.json  reproducer metadata (last check output)

Reproduction checkers (--kind):
    python   run the pyfuzz.py target directly on the candidate bytes
    cpp      run the C++ harness with --check on a one-file corpus
    command  run a caller-supplied command template ('%I' -> input path);
             nonzero exit (or 70/134/136/139) means "still crashes"

Usage:
    python3 normalize_artifact.py --kind python --target config-source \
        --input ../artifacts/config-source/crash-110/input.bin
    python3 normalize_artifact.py --kind cpp --target ahp-frame \
        --harness ../cpp/build/avui_fuzz --input crash/input.bin
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Callable, List, Optional

REPRO_EXIT_CODES = {2, 70, 134, 136, 139}


def make_python_checker(target: str) -> Callable[[bytes], Optional[str]]:
    sys.path.insert(0, str(Path(__file__).resolve().parent / "python"))
    import pyfuzz  # noqa: E402

    targets = pyfuzz.build_targets()
    if target not in targets:
        raise SystemExit(f"unknown pyfuzz target '{target}'")
    run_target = targets[target]
    import random  # noqa: E402

    def check(payload: bytes) -> Optional[str]:
        try:
            run_target(payload, random.Random(0))
        except Exception as error:  # noqa: BLE001
            if pyfuzz._is_expected(error, type(error).__qualname__):
                return None
            return f"{type(error).__qualname__}: {error}"
        return None

    return check


def make_cpp_checker(target: str, harness: Path) -> Callable[[bytes], Optional[str]]:
    def check(payload: bytes) -> Optional[str]:
        with tempfile.TemporaryDirectory(prefix="avui-fuzz-min-") as tmp:
            corpus = Path(tmp) / "corpus"
            corpus.mkdir()
            (corpus / "candidate.bin").write_bytes(payload)
            result = subprocess.run(
                [str(harness), target, str(corpus),
                 "--out", str(Path(tmp) / "artifacts"), "--check"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                timeout=120, check=False)
            if result.returncode in REPRO_EXIT_CODES:
                detail = result.stderr.decode("utf-8", errors="replace")
                return detail.strip().splitlines()[0] if detail.strip() else \
                    f"exit {result.returncode}"
            if result.returncode != 0:
                # Harness misuse (unknown target, missing corpus): loud fail.
                raise SystemExit(
                    f"harness failed: {result.stderr.decode(errors='replace')}")
            return None

    return check


def make_command_checker(template: str) -> Callable[[bytes], Optional[str]]:
    def check(payload: bytes) -> Optional[str]:
        with tempfile.TemporaryDirectory(prefix="avui-fuzz-min-") as tmp:
            path = Path(tmp) / "input.bin"
            path.write_bytes(payload)
            command = template.replace("%I", str(path))
            result = subprocess.run(
                command, shell=True, stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE, timeout=300, check=False)
            if result.returncode in REPRO_EXIT_CODES:
                detail = result.stderr.decode("utf-8", errors="replace")
                return detail.strip().splitlines()[0] if detail.strip() else \
                    f"exit {result.returncode}"
            return None

    return check


def ddmin(check: Callable[[bytes], Optional[str]], payload: bytes,
          max_steps: int, log: List[dict]) -> bytes:
    """Classic delta-debugging over bytes; deterministic chunk ordering."""
    assert check(payload) is not None, "input does not reproduce as given"
    current = payload
    steps = 0

    def try_candidate(candidate: bytes) -> bool:
        nonlocal steps
        if not candidate or candidate == current:
            return False
        if steps >= max_steps:
            return False
        steps += 1
        outcome = check(candidate)
        reproduced = outcome is not None
        log.append({"step": steps, "size": len(candidate),
                    "reproduced": reproduced})
        return reproduced

    chunk = max(2, len(current) // 2)
    while chunk >= 1 and steps < max_steps:
        offset = 0
        while offset < len(current) and steps < max_steps:
            candidate = current[:offset] + current[offset + chunk:]
            if try_candidate(candidate):
                current = candidate
                # Restart at the same offset with the same granularity.
                continue
            offset += chunk
        if chunk == 1:
            break
        chunk = max(1, chunk // 2)
    return current


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind", required=True,
                        choices=("python", "cpp", "command"))
    parser.add_argument("--target")
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--harness", type=Path,
                        default=Path(__file__).resolve().parent /
                        "cpp" / "build" / "avui_fuzz")
    parser.add_argument("--check-cmd",
                        help="command template for --kind command ('%%I')")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--max-steps", type=int, default=2000)
    options = parser.parse_args()

    if options.kind == "python":
        if not options.target:
            parser.error("--target is required for --kind python")
        check = make_python_checker(options.target)
    elif options.kind == "cpp":
        if not options.target:
            parser.error("--target is required for --kind cpp")
        check = make_cpp_checker(options.target, options.harness)
    else:
        if not options.check_cmd:
            parser.error("--check-cmd is required for --kind command")
        check = make_command_checker(options.check_cmd)

    payload = options.input.read_bytes()
    outcome = check(payload)
    if outcome is None:
        raise SystemExit("input does not reproduce as given; refusing to "
                         "minimize")

    log: List[dict] = []
    start = time.monotonic()
    minimal = ddmin(check, payload, options.max_steps, log)
    elapsed = time.monotonic() - start
    final_outcome = check(minimal)
    if final_outcome is None:
        raise SystemExit("internal error: minimized input stopped reproducing")

    options.out.mkdir(parents=True, exist_ok=True)
    (options.out / "input.bin").write_bytes(minimal)
    (options.out / "steps.json").write_text(
        json.dumps({"original_bytes": len(payload), "minimal_bytes": len(minimal),
                    "steps": len(log), "elapsed_seconds": round(elapsed, 3),
                    "max_steps": options.max_steps}, indent=2) + "\n")
    (options.out / "finding.json").write_text(
        json.dumps({"reproduces": True, "detail": final_outcome,
                    "original": str(options.input)}, indent=2) + "\n")
    print(f"minimized: {len(payload)} -> {len(minimal)} bytes "
          f"({len(log)} checks, {elapsed:.1f}s)")
    print(f"artifact: {options.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
