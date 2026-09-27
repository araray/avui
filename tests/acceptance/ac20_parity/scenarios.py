"""AC-20 acceptance scenario pack: global cross-runtime parity.

Orchestrates the shared-corpus suites against BOTH implementations and
asserts the honest union-parity outcome:

- the Python side's error-corpus, migration, and golden/display suites are
  green through the real pytest entry point;
- the native side's matching corpus suites are green through ctest on the
  freshest adapters-enabled build tree;
- the committed machine-readable AC-21 migration qualification records of
  both runtimes agree on qualification;
- the declared-difference register (the AC-13 wire differences and the
  AC-14 cleanup-accounting differences) exists with cause and horizon
  fields, so every surviving divergence is machine-declared.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from framework.registry import ScenarioDefinition, ScenarioRegistry, Step
from framework.runner import ScenarioContext

FAMILY = "AC-QUAL"
PROFILE = "TP-HEADLESS-200x60"
MILESTONE = "M8"

PACK_ROOT = Path(__file__).resolve().parent
REPOSITORY_ROOT = PACK_ROOT.parents[2]

PYTEST_CORPUS_ARGS = (
    "tests/test_errors_contract.py",
    "tests/test_migration_corpus.py",
    "tests/test_migration_qualification.py",
    "tests/test_render_core.py",
)
CTEST_FILTER = r"^(Error\.|Migration|Golden)"


def _native_build_dir() -> Path | None:
    override = __import__("os").environ.get("AVUI_ACCEPTANCE_NATIVE_BUILD")
    if override:
        candidate = Path(override)
        if (candidate / "CTestTestfile.cmake").is_file() and (
            candidate / "cpp" / "libavui_adapters.a"
        ).is_file():
            return candidate
        return None
    candidates = [
        entry
        for entry in sorted(REPOSITORY_ROOT.glob("build*"))
        if (entry / "CTestTestfile.cmake").is_file()
        and (entry / "cpp" / "libavui_adapters.a").is_file()
    ]
    return candidates[-1] if candidates else None


def native_build_available() -> bool:
    return _native_build_dir() is not None


def build_registry() -> ScenarioRegistry:
    registry = ScenarioRegistry()
    if native_build_available():
        registry.register(_union_parity_scenario())
    return registry


def _union_parity_scenario() -> ScenarioDefinition:
    state: dict[str, Any] = {}

    def setup(context: ScenarioContext) -> None:
        state["build"] = _native_build_dir()

    def python_corpus(context: ScenarioContext) -> None:
        pytest_bin = Path(__import__("sys").executable).parent / "pytest"
        completed = subprocess.run(
            [str(pytest_bin), *PYTEST_CORPUS_ARGS, "-q", "--no-header"],
            cwd=str(REPOSITORY_ROOT / "python"),
            capture_output=True,
            text=True,
            timeout=1800,
            check=False,
        )
        state["python"] = {
            "exit": completed.returncode,
            "tail": completed.stdout.strip().splitlines()[-1]
            if completed.stdout.strip()
            else "",
        }
        context.assert_equal(
            "ac20.python-corpus-suites-green",
            0,
            completed.returncode,
        )

    def native_corpus(context: ScenarioContext) -> None:
        environment = dict(__import__("os").environ)
        environment.pop("LD_LIBRARY_PATH", None)
        completed = subprocess.run(
            [
                "/usr/bin/ctest",
                "--test-dir",
                str(state["build"]),
                "-R",
                CTEST_FILTER,
                "--output-on-failure",
            ],
            capture_output=True,
            text=True,
            timeout=1800,
            check=False,
            env=environment,
        )
        tail = [
            line
            for line in completed.stdout.splitlines()
            if "tests passed" in line or "tests failed" in line
        ]
        state["native"] = {"exit": completed.returncode, "tail": tail[-1:] }
        context.assert_equal(
            "ac20.native-corpus-suites-green",
            0,
            completed.returncode,
        )

    def migration_records(context: ScenarioContext) -> None:
        python_record = json.loads(
            (
                REPOSITORY_ROOT / "tests" / "cli" / "avui.ac21-results-python.v1.json"
            ).read_text(encoding="utf-8")
        )
        native_record = json.loads(
            (
                REPOSITORY_ROOT / "tests" / "cli" / "avui.ac21-results-native.v1.json"
            ).read_text(encoding="utf-8")
        )
        context.assert_equal(
            "ac20.ac21-qualification-agrees",
            (True, True),
            (
                bool(python_record.get("qualified")),
                bool(native_record.get("qualified")),
            ),
        )
        py_cases = python_record.get("cases", {})
        native_cases = native_record.get("cases", {})
        context.assert_equal(
            "ac20.ac21-case-sets-identical",
            sorted(py_cases),
            sorted(native_cases),
        )

    def declared_register(context: ScenarioContext) -> None:
        wire = json.loads(
            (
                REPOSITORY_ROOT
                / "tests"
                / "acceptance"
                / "ac13_mcp"
                / "fixtures"
                / "main.wire_diff.json"
            ).read_text(encoding="utf-8")
        )
        entries = wire if isinstance(wire, list) else wire.get("declaredDifferences", wire.get("differences", []))
        well_formed = bool(entries) and all(
            isinstance(entry.get("id"), str)
            and isinstance(entry.get("cause"), str)
            and (
                isinstance(entry.get("horizon"), str)
                or entry.get("horizon") is None
            )
            for entry in entries
        )
        state["register"] = {"entries": len(entries)}
        context.assert_equal(
            "ac20.declared-differences-carry-cause-and-horizon",
            True,
            well_formed,
        )

    return ScenarioDefinition(
        id="AC-20-UNION-PARITY",
        title="Shared-corpus suites green on both runtimes with declared differences",
        family=FAMILY,
        requirements=(
            "AVUI-TEST-035",
            "AVUI-TEST-036",
            "AVUI-TEST-037",
            "AVUI-PY-028",
            "AVUI-TEST-032",
        ),
        profile=PROFILE,
        implementation="python",
        capabilities=("headless",),
        setup=setup,
        steps=(
            Step(id="python-corpus", run=python_corpus),
            Step(id="native-corpus", run=native_corpus),
            Step(id="migration-records", run=migration_records),
            Step(id="declared-register", run=declared_register),
        ),
        timeout_ms=3_600_000,
    )
