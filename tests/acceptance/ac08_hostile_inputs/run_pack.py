"""Run the AC-08 acceptance scenario pack and emit canonical result records.

Usage (run as a module from the acceptance root so package imports resolve):

    cd tests/acceptance && python3 -m ac08_hostile_inputs.run_pack \
        [--implementation python|cpp|both] [--results-dir PATH] [--milestone M7]

Records are written as canonical ``avui.acceptance-result/v1`` JSON under the
results directory (default: the task-local ``build-s4`` tree, which is
gitignored). The exit status is non-zero when any scenario does not pass.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "tests" / "acceptance"))

from framework.environment import build_environment, capture_local_environment  # noqa: E402
from framework.result import (  # noqa: E402
    canonical_result_json,
    validate_result,
    write_result,
)
from framework.runner import run_scenario  # noqa: E402

from .scenarios import SCENARIO_IDS, build_registry  # noqa: E402

PACK_NAME = "ac08_hostile_inputs"
DEFAULT_MILESTONE = "M7"


def _git_commit() -> str | None:
    try:
        completed = subprocess.run(  # nosec - read-only git query
            ["git", "rev-parse", "--short=12", "HEAD"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            check=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    sha = completed.stdout.decode().strip()
    return sha if re.fullmatch(r"[0-9a-f]{7,64}", sha) else None


def _memory_mib() -> int:
    try:
        for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        return 4096
    return 4096


def _cpp_compiler() -> str | None:
    cache = REPO_ROOT / "build-s4" / "CMakeCache.txt"
    try:
        for line in cache.read_text(encoding="utf-8").splitlines():
            if line.startswith("CMAKE_CXX_COMPILER:"):
                return line.split("=", 1)[1].strip()
    except OSError:
        return None
    return None


def python_environment() -> dict:
    return capture_local_environment(
        hardware_class="local-workstation",
        memory_mib=_memory_mib(),
        terminal_profile="TP-HEADLESS-80x24",
        build_configuration="venv-editable",
        dependencies=[{"name": "avui", "version": "0.0.0"}],
    )


def cpp_environment() -> dict:
    python_record = python_environment()
    hardware = python_record["hardware"]
    os_record = python_record["os"]
    return build_environment(
        hardware_class=hardware["class"],
        cpu=hardware["cpu"],
        cores=hardware["cores"],
        memory_mib=hardware["memory_mib"],
        os_name=os_record["name"],
        os_version=os_record["version"],
        os_kernel=os_record["kernel"],
        terminal_profile="TP-HEADLESS-80x24",
        terminal_multiplexer=None,
        terminal_term=None,
        language="cpp",
        implementation_version="0.0.0",
        build_configuration="local-debug",
        compiler=_cpp_compiler(),
        dependencies=[],
        artifact_max_files=64,
        artifact_max_bytes=1_048_576,
        step_timeout_ms=10_000,
    )


def run_pack(implementation: str, *, results_dir: Path, milestone: str) -> int:
    registry = build_registry()
    environment = (
        python_environment() if implementation == "python" else cpp_environment()
    )
    commit = _git_commit()
    results_dir.mkdir(parents=True, exist_ok=True)
    failures = 0
    for scenario_id in SCENARIO_IDS:
        record = run_scenario(
            registry,
            scenario_id,
            environment=environment,
            current_milestone=milestone,
            implementation=implementation,
            supported_capabilities=("headless", "virtual-time"),
            adapters={"state": {}, "implementation": implementation},
            commit=commit,
        )
        problems = validate_result(record)
        if problems:
            print(f"{scenario_id}: malformed record: {problems[0]}")
            failures += 1
            continue
        destination = results_dir / f"{implementation}" / f"{scenario_id}.result.json"
        destination.parent.mkdir(parents=True, exist_ok=True)
        write_result(record, destination)
        if record["status"] != "pass":
            failure = record.get("failure") or {}
            print(
                f"{scenario_id} [{implementation}]: {record['status']} "
                f"({failure.get('kind')}: {str(failure.get('message'))[:160]})",
            )
            failures += 1
        else:
            print(f"{scenario_id} [{implementation}]: pass")
    return failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the AC-08 scenario pack")
    parser.add_argument(
        "--implementation",
        choices=("python", "cpp", "both"),
        default="both",
    )
    parser.add_argument(
        "--results-dir",
        type=Path,
        default=REPO_ROOT / "build-s4" / "acceptance-results" / PACK_NAME,
    )
    parser.add_argument("--milestone", default=DEFAULT_MILESTONE)
    options = parser.parse_args(argv)
    implementations = (
        ("python", "cpp") if options.implementation == "both" else (options.implementation,)
    )
    failures = 0
    for implementation in implementations:
        failures += run_pack(
            implementation,
            results_dir=options.results_dir,
            milestone=options.milestone,
        )
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
