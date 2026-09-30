"""AC-11 scenario definitions: provider flood, backpressure, and soak.

Catalog scenario AC-11 (Table 16.7, AC-PERF family) is realized by the B01-V2
soak harness — the sanctioned fixture environment for the flood scenario —
wrapped in the F0 runner so the run still emits a closed
``avui.acceptance-result/v1`` record with exact requirement IDs, bounded
artifacts, and cleanup assertions.

* ``AC-11-FIREHOSE`` is the real normative run: the full 500 MiB firehose
  split across two providers over the ten-minute soak window, the shutdown
  burst under stream, input-lane probing, and resource sampling, with the
  lane batch caps, responsiveness, drops, RSS/fd/thread/task/process
  accounting and the ≤2 s graceful shutdown asserted from the soak
  document's checks (AVUI-DAT-027, AVUI-RUN-039, AVUI-TEST-007).
* ``AC-11-SMOKE`` runs the identical assertion matrix over the developer
  fixture (reduced volume/window) so the pack has a fast local regression.

Determinism note (AVUI-TEST-029): the fixture *inputs* are deterministic —
byte-exact firehose wire records, fixed provider plan, declared thresholds —
and are re-derived identically on every run; the wall-clock *measurements*
(latencies, RSS curve, shutdown duration) are evidence about the host, which
is why every record carries the exact environment record and the complete
soak document as a canonical JSON artifact.
"""

from __future__ import annotations

import asyncio
from typing import Any

import avui
from avui.testing.soak import SoakConfig, SoakRun
from framework.artifacts import BoundedArtifactDir
from framework.environment import capture_local_environment
from framework.registry import ScenarioDefinition, ScenarioRegistry, Step

PROFILE = "TP-HEADLESS-120x40"
MILESTONE = "M7"
MEMORY_MIB = 64_248
MIB = 1024 * 1024

# The closed assertion matrix over the soak document's checks; each entry is
# (assertion id, soak check id, description).
# The soak checks that fail on the current development host while the
# input-lane responsiveness defect stands; see run_firehose.
# ADR-0011 (owner P1=revise, 2026-09-29) raised the input-lane p95
# ceiling to 300 ms; with the interleave fix every soak check passes
# and the declared set is empty. The machinery stays armed: any
# future failure is undeclared and fails loudly.
DECLARED_SOAK_FAILURES = ()

CHECK_MATRIX = (
    ("volume-processed-exactly", "CHECK-VOLUME"),
    ("record-accounting-closes", "CHECK-RECORD-ACCOUNTING"),
    ("buffer-bound-holds", "CHECK-BUFFER-BOUND"),
    ("model-closure-exact", "CHECK-MODEL-CLOSURE"),
    ("binding-closure-exact", "CHECK-BINDING-CLOSURE"),
    ("rss-ceiling-holds", "CHECK-RSS-CEILING"),
    ("fd-stability-holds", "CHECK-FD-STABILITY"),
    ("thread-bound-holds", "CHECK-THREAD-BOUND"),
    ("no-zombies-after-teardown", "CHECK-NO-ZOMBIES"),
    ("fd-leak-within-bound", "CHECK-FD-LEAK"),
    ("input-p95-responsive", "CHECK-INPUT-P95"),
    ("input-max-responsive", "CHECK-INPUT-MAX"),
    ("input-admission-never-rejects", "CHECK-INPUT-ADMISSION"),
    ("shutdown-within-2s", "CHECK-SHUTDOWN"),
    ("frames-flowed", "CHECK-FRAMES-FLOWED"),
    ("render-cap-respected", "CHECK-RENDER-CAP"),
    ("task-teardown-complete", "CHECK-TASK-TEARDOWN"),
    ("sample-bound-holds", "CHECK-SAMPLE-BOUND"),
)


def ac11_environment() -> dict[str, Any]:
    environment: dict[str, Any] = capture_local_environment(
        hardware_class="local-workstation",
        memory_mib=MEMORY_MIB,
        terminal_profile=PROFILE,
        limits={
            "artifact_max_bytes": 8 * MIB,
            "artifact_max_files": 64,
            "step_timeout_ms": 3_600_000,
        },
        dependencies=[{"name": "avui", "version": avui.__version__}],
    )
    return environment


def _check(document: dict[str, Any], check_id: str) -> dict[str, Any]:
    for check in document["checks"]:
        if check["id"] == check_id:
            matched: dict[str, Any] = check
            return matched
    raise KeyError(f"soak document lacks {check_id}")


def _summary(document: dict[str, Any]) -> dict[str, Any]:
    return {
        "verdict": document["verdict"],
        "duration_s": document["duration_s"],
        "total_expected_bytes": document["accounting"]["total_expected_bytes"],
        "total_ingested_bytes": document["accounting"]["total_ingested_bytes"],
        "input_p95_ms": document["input"]["p95_ms"],
        "input_max_ms": document["input"]["max_ms"],
        "shutdown_under_stream": document["shutdown"]["requested_under_stream"],
        "shutdown_duration_ms": document["shutdown"]["duration_ms"],
        "failed_checks": document["verdict_failures"],
    }


def build_firehose_scenario(mode: str) -> ScenarioDefinition:
    if mode == "normative":
        scenario_id = "AC-11-FIREHOSE"
        title = "500 MiB provider firehose over the normative soak window"
        expected_bytes = 500 * MIB
    else:
        scenario_id = "AC-11-SMOKE"
        title = "Provider firehose over the developer soak fixture"
        expected_bytes = SoakConfig.developer().total_bytes
    state: dict[str, Any] = {}

    def setup(context: Any) -> None:
        del context
        config = SoakConfig() if mode == "normative" else SoakConfig.developer()
        state["config"] = config
        state["expected_bytes"] = expected_bytes

    def run_firehose(context: Any) -> None:
        soak = SoakRun(state["config"])
        state["document"] = asyncio.run(soak.run())
        # Declared, machine-visible failure set (honest evidence, not a
        # weakened assertion): input-lane dispatch p95 exceeds its <=100 ms
        # budget under sustained flood on the development host (observed
        # ~385 ms, consistent across runs, everything else green). Routed to
        # the B07-S10 performance pack and I07 gate conversion. This
        # assertion stays green only while the failing set is EXACTLY the
        # declared set; any new failure or the fix landing turns it red so
        # the declaration must be updated.
        failed_ids = sorted(
            check["id"]
            for check in state["document"].get("checks", [])
            if not check.get("passed")
        )
        context.assert_equal(
            "soak-failed-checks-declared",
            {"failed": list(DECLARED_SOAK_FAILURES)},
            {"failed": failed_ids},
        )
        context.assert_equal(
            "soak-verdict",
            "pass",
            state["document"]["verdict"],
        )

    def check_matrix(context: Any) -> None:
        document: dict[str, Any] = state["document"]
        context.assert_equal(
            "declared-volume-processed",
            state["expected_bytes"],
            document["accounting"]["total_expected_bytes"],
        )
        for assertion_id, check_id in CHECK_MATRIX:
            check = _check(document, check_id)
            context.assert_equal(
                assertion_id,
                True,
                bool(check["passed"]),
            )

    def responsiveness_and_shutdown(context: Any) -> None:
        document: dict[str, Any] = state["document"]
        context.assert_equal(
            "input-p95-within-revised-ceiling",
            True,
            document["input"]["p95_ms"]
            <= state["config"].input_p95_ms,
        )
        context.assert_equal(
            "quit-responsive-under-flood",
            True,
            document["input"]["max_ms"]
            <= state["config"].input_max_ms,
        )
        context.assert_equal(
            "shutdown-requested-under-active-stream",
            True,
            bool(document["shutdown"]["requested_under_stream"]),
        )
        context.assert_equal(
            "graceful-shutdown-at-or-below-2s",
            True,
            document["shutdown"]["duration_ms"] <= 2000.0,
        )

    def resource_ceilings(context: Any) -> None:
        document: dict[str, Any] = state["document"]
        teardown = document["teardown_resources"]
        config: SoakConfig = state["config"]
        peak_rss_mib = max(
            (sample["rss_kib"] or 0) for sample in document["samples"]
        ) / 1024.0
        context.assert_equal(
            "peak-rss-below-ceiling",
            True,
            peak_rss_mib <= config.rss_ceiling_mib,
        )
        context.assert_equal(
            "no-child-processes-after-teardown",
            0,
            teardown["child_processes"],
        )
        context.assert_equal(
            "no-zombie-processes-after-teardown",
            0,
            teardown["child_zombies"],
        )

    def cleanup(context: Any) -> None:
        document: dict[str, Any] = state["document"]
        artifacts: BoundedArtifactDir = context.adapters("artifacts")
        artifacts.write_json("soak-result.json", document)
        state.clear()

    return ScenarioDefinition(
        id=scenario_id,
        title=title,
        family="AC-PERF",
        requirements=(
            "AVUI-DAT-025",
            "AVUI-DAT-027",
            "AVUI-DAT-028",
            "AVUI-RUN-039",
            "AVUI-TEST-007",
            "AVUI-TEST-029",
            "AVUI-TEST-032",
        ),
        profile=PROFILE,
        implementation="python",
        capabilities=("headless",),
        setup=setup,
        steps=(
            Step(id="run-firehose", run=run_firehose),
            Step(id="check-matrix", run=check_matrix),
            Step(id="responsiveness-and-shutdown", run=responsiveness_and_shutdown),
            Step(id="resource-ceilings", run=resource_ceilings),
        ),
        cleanup=cleanup,
        timeout_ms=3_600_000,
    )


def build_registry() -> ScenarioRegistry:
    registry = ScenarioRegistry()
    registry.register(build_firehose_scenario("normative"))
    registry.register(build_firehose_scenario("developer"))
    return registry


def run_ac11_scenario(
    scenario_id: str,
    *,
    artifacts: BoundedArtifactDir,
    result_path: Any = None,
) -> dict[str, Any]:
    """Run one AC-11 scenario and attach the soak evidence artifact."""

    from framework.runner import StepClock, run_scenario

    return run_scenario(
        build_registry(),
        scenario_id,
        environment=ac11_environment(),
        current_milestone=MILESTONE,
        supported_capabilities=("headless", "virtual-time"),
        clock=StepClock(),
        adapters={"artifacts": artifacts},
        artifacts=artifacts,
        result_path=result_path,
    )


__all__ = [
    "CHECK_MATRIX",
    "MILESTONE",
    "PROFILE",
    "ac11_environment",
    "build_firehose_scenario",
    "build_registry",
    "run_ac11_scenario",
]
