"""Byte-verify the polyglot embedding arcade against frozen fixtures.

The same five embedding examples exist in every language binding, each
language ships bindings/<lang>/run_one.sh to run one example by name
(the embeddable-library delivery form, AVUI-ARCH-002), and every
runner's stdout must be byte-identical to bindings/examples-expected/.
"""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[2]
EXPECTED = ROOT / "bindings" / "examples-expected"

EXAMPLES = (
    "01_boot_probe",
    "02_event_bus",
    "03_headless_terminal",
    "04_contracts",
    "05_diagnostics",
)

# language -> (runner, toolchain binary that must be on PATH)
LANGUAGES: dict[str, tuple[str, str]] = {
    "c": ("bindings/c/run_one.sh", "gcc"),
    "rust": ("bindings/rust/run_one.sh", "cargo"),
    "go-cgo": ("bindings/go-cgo/run_one.sh", "go"),
    "java": ("bindings/java/run_one.sh", "java"),
    "node": ("bindings/node/run_one.sh", "node"),
    "pascal": ("bindings/pascal/run_one.sh", "fpc"),
}

CASES = [(language, name) for language in LANGUAGES for name in EXAMPLES]


def first_difference(expected: bytes, actual: bytes) -> str:
    """Describe the first line where two stdout byte streams disagree."""
    expected_lines = expected.splitlines(keepends=True)
    actual_lines = actual.splitlines(keepends=True)
    for index in range(max(len(expected_lines), len(actual_lines))):
        want = expected_lines[index] if index < len(expected_lines) else b"<end>"
        got = actual_lines[index] if index < len(actual_lines) else b"<end>"
        if want != got:
            return f"line {index + 1}: expected {want!r}, got {got!r}"
    return (
        f"no line differs; expected tail {expected[-32:]!r}"
        f" actual tail {actual[-32:]!r}"
    )


@pytest.mark.parametrize(
    ("language", "name"),
    CASES,
    ids=[f"{language}-{name}" for language, name in CASES],
)
def test_polyglot_example_matches_frozen_fixture(language: str, name: str) -> None:
    runner_rel, tool = LANGUAGES[language]
    if shutil.which(tool) is None:
        pytest.skip(f"{language} toolchain {tool!r} is not on PATH")
    runner = ROOT / runner_rel
    if not runner.is_file():
        pytest.skip(f"{language} runner is missing: {runner}")

    completed = subprocess.run(
        ["bash", str(runner), name],
        cwd=ROOT,
        timeout=90,
        capture_output=True,
    )
    stderr_tail = completed.stderr.decode("utf-8", "replace")[-800:]
    assert completed.returncode == 0, f"exit {completed.returncode}: {stderr_tail!r}"
    expected = (EXPECTED / f"{name}.txt").read_bytes()
    difference = first_difference(expected, completed.stdout)
    assert completed.stdout == expected, f"{language}/{name}: {difference}"
