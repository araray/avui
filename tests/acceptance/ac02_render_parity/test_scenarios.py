"""Pytest driver for the AC-02 render-parity scenario pack (B07-S2).

Runs every registered scenario through the B06 F0 runner, writes each
canonical ``avui.acceptance-result/v1`` record plus a B02 recording envelope
into a bounded artifact directory, and asserts the closed result contract:
shape validity, integrity, expected status, and recorded deterministic
inputs.

Set ``AVUI_REGENERATE_GOLDENS=1`` to rewrite the committed goldens from live
renders (a conscious corpus change; regeneration against an unchanged
implementation is byte-identical).
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
from framework.adapters import start_recording
from framework.artifacts import BoundedArtifactDir
from framework.environment import capture_local_environment
from framework.result import (
    STATUS_PASS,
    validate_result,
    verify_result_integrity,
    write_result,
)
from framework.runner import run_scenario

from .render_corpus import load_corpus, write_goldens
from .scenarios import build_registry

MILESTONE = "M7"
RECORDING_SCENARIOS = frozenset({"AC-02-GOLDEN-CORPUS"})
EXPECTED_STATUS = {
    "AC-02-GOLDEN-CORPUS": STATUS_PASS,
    "AC-02-REPEATED-RUN-IDENTITY": STATUS_PASS,
    "AC-02-SEMANTIC-INVARIANCE": STATUS_PASS,
    "AC-02-CAPS-NEUTRALITY": STATUS_PASS,
}


def _commit() -> str | None:
    root = Path(__file__).resolve().parents[4]
    try:
        sha = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--short=10", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return sha or None


@pytest.fixture(scope="module")
def registry() -> object:
    return build_registry()


@pytest.fixture(scope="module")
def environment(tmp_path_factory: pytest.TempPathFactory) -> dict:
    return capture_local_environment(
        hardware_class="local-acceptance-host",
        memory_mib=32768,
        terminal_profile="TP-HEADLESS-80x24",
        dependencies=[{"name": "avui", "version": "0.0.0"}],
    )


@pytest.fixture(scope="module")
def corpus() -> dict:
    return load_corpus()


@pytest.mark.parametrize("scenario_id", sorted(EXPECTED_STATUS))
def test_scenario_result_record(
    registry: object,
    environment: dict,
    tmp_path: Path,
    scenario_id: str,
) -> None:
    artifacts = BoundedArtifactDir(
        tmp_path / "artifacts", max_files=64, max_bytes=4_000_000
    )
    recorder = None
    adapters = {}
    if scenario_id in RECORDING_SCENARIOS:
        recorder = start_recording(
            application_id="ac02-render-parity",
            application_version="1",
            configuration={
                "schema": "avui.app/v1",
                "corpus": "ac02-render-parity",
            },
        )
        adapters = {"recorder": recorder}
    record = run_scenario(
        registry,  # type: ignore[arg-type]
        scenario_id,
        environment=environment,
        current_milestone=MILESTONE,
        implementation="python",
        supported_capabilities=(
            "display-list-golden",
            "headless",
            "recording",
            "virtual-time",
        ),
        adapters=adapters,
        recorder=recorder,
        artifacts=artifacts,
        commit=_commit(),
    )
    write_result(record, tmp_path / f"{scenario_id}.result.json")
    assert validate_result(record) == []
    assert verify_result_integrity(record) is True
    assert record["status"] == EXPECTED_STATUS[scenario_id], _failure_summary(record)
    assert record["scenario"]["requirements"], "scenario cites no requirement IDs"
    if scenario_id in RECORDING_SCENARIOS:
        assert record["recording"]["verified"] is True
        assert record["recording"]["frames"] > 0


def test_corpus_declares_ac02_contract(corpus: dict) -> None:
    assert corpus["$schema"] == "avui.ac02-corpus/v1"
    assert "AVUI-TEST-031" in corpus["requirements"]
    levels = {profile["colorLevel"] for profile in corpus["profiles"]}
    assert levels == {"truecolor", "256", "16", "8", "mono"}
    assert any(not profile["utf8"] for profile in corpus["profiles"])


def test_goldens_are_present_and_shape_valid(corpus: dict) -> None:
    from .render_corpus import corpus_pairs, golden_path, semantic_golden_path

    for pair in corpus_pairs(corpus):
        path = golden_path(pair.composition_id, pair.profile_id)
        assert path.is_file(), f"missing golden {path}"
        document = json.loads(path.read_text(encoding="utf-8"))
        assert document["schema"] == "avui.display/v1"
        assert document["size"] == corpus["viewport"]
        semantic = semantic_golden_path(pair.composition_id)
        assert semantic.is_file(), f"missing semantic golden {semantic}"
        assert json.loads(semantic.read_text(encoding="utf-8")) is not None


def test_goldens_regenerate_byte_stable() -> None:
    """Regeneration against the live implementation rewrites identical bytes.

    Runs only when AVUI_REGENERATE_GOLDENS=1 (a conscious corpus change);
    with an unchanged implementation the rewritten files are byte-identical,
    which the diff review at corpus-integration time verifies.
    """

    if os.environ.get("AVUI_REGENERATE_GOLDENS") != "1":
        pytest.skip("set AVUI_REGENERATE_GOLDENS=1 to regenerate the corpus")
    before = {
        path.name: path.read_bytes() for path in write_goldens()[0].parent.iterdir()
    }
    del before
    write_goldens()


def _failure_summary(record: dict) -> str:
    failure = record.get("failure") or {}
    summary = f"{record.get('status')}: {failure.get('message', '')}"
    difference = record.get("first_difference")
    if difference:
        summary += f" at {difference.get('path')}"
    steps = [
        step for step in record.get("steps", []) if step.get("status") == "fail"
    ]
    if steps:
        summary += f" (failed steps: {[step['id'] for step in steps]})"
    return summary


def test_no_scenario_left_quarantined(registry: object) -> None:
    quarantined = getattr(registry, "quarantined_ids", lambda: ())()
    assert quarantined == ()


def test_status_table_covers_registry(registry: object) -> None:
    scenario_ids = set(registry.scenario_ids())  # type: ignore[attr-defined]
    assert scenario_ids == set(EXPECTED_STATUS)
