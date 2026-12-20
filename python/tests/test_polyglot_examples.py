"""Byte-verify the polyglot embedding arcade against frozen fixtures.

The same five embedding examples exist in every language binding, each
language ships bindings/<lang>/run_one.sh to run one example by name
(the embeddable-library delivery form, AVUI-ARCH-002), and every
runner's stdout must be byte-identical to bindings/examples-expected/.

The shared native prerequisites are staged exactly once per session by the
staged_native fixture below (AV-09): compilation time is spent there,
under its own generous budget, so the 90-second timeout of each test case
keeps applying to the example run alone.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[2]
EXPECTED = ROOT / "bindings" / "examples-expected"
STAGER = ROOT / "bindings" / "scripts" / "stage-native.sh"
STAGED_DIR = ROOT / "bindings" / ".native"
STAMP = STAGED_DIR / "staging.stamp"
STAGED_LIBS = ("libavui_c.so", "libavui_core.so", "libavui_config.so")

# AV-09: cold staging (a cmake configure plus the core/config build and the
# facade relink) runs under its own budget, fully separate from the 90 s
# per-program timeout of the test cases. Slow cold CI hosts may raise it.
STAGING_TIMEOUT = int(os.environ.get("AVUI_STAGING_TIMEOUT", "1800"))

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


@pytest.fixture(scope="session")
def staged_native() -> dict[str, str]:
    """Build the shared prerequisites once, separately from each program."""
    try:
        result = subprocess.run(
            ["bash", str(STAGER)], cwd=ROOT, timeout=STAGING_TIMEOUT,
            capture_output=True,
        )
    except subprocess.TimeoutExpired:
        pytest.fail(f"native staging exceeded {STAGING_TIMEOUT}s before example execution")
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")[-1600:]
    for lib in STAGED_LIBS:
        assert (STAGED_DIR / lib).is_file(), f"native staging did not produce {lib}"
    stamp = dict(line.split("=", 1) for line in STAMP.read_text().splitlines())
    if shutil.which("git") and (ROOT / ".git").exists():
        revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT)
        assert stamp["revision"] == revision.decode().strip()
    return {
        **os.environ,
        "AVUI_EXAMPLES_PRESTAGED": "1",
        "AVUI_C_SHARED_DIR": str(STAGED_DIR),
    }


@pytest.mark.parametrize(
    ("language", "name"),
    CASES,
    ids=[f"{language}-{name}" for language, name in CASES],
)
def test_polyglot_example_matches_frozen_fixture(
    language: str, name: str, staged_native: dict[str, str]
) -> None:
    runner_rel, tool = LANGUAGES[language]
    if shutil.which(tool) is None:
        pytest.skip(f"{language} toolchain {tool!r} is not on PATH")
    runner = ROOT / runner_rel
    if not runner.is_file():
        pytest.skip(f"{language} runner is missing: {runner}")

    # AV-09: the 90 s budget covers THIS program only — native staging
    # already happened once in the session fixture above.
    completed = subprocess.run(
        ["bash", str(runner), name],
        cwd=ROOT,
        env=staged_native,
        timeout=90,
        capture_output=True,
    )
    stderr_tail = completed.stderr.decode("utf-8", "replace")[-800:]
    assert completed.returncode == 0, f"exit {completed.returncode}: {stderr_tail!r}"
    expected = (EXPECTED / f"{name}.txt").read_bytes()
    difference = first_difference(expected, completed.stdout)
    assert completed.stdout == expected, f"{language}/{name}: {difference}"
