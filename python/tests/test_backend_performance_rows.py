"""Per-backend performance rows, Python mirror (AVUI-BCK-022).

Covers the same evidence as the C++ leg
(``cpp/tests/backend/test_backend_performance_rows.cpp``) through the shared
harness `tests/portability/backend_performance.py` (imported by path like
the governance auditor): the seeded-regression proof that the gate trips on
every ceiling field, the unmeasurable-row reason requirement, the
headless-denominator ratio checks, and one bounded real measurement of the
in-process Python backends.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO_ROOT / "tests" / "portability" / "backend_performance.py"
_SPEC = importlib.util.spec_from_file_location("backend_performance", _SCRIPT)
assert _SPEC is not None and _SPEC.loader is not None
perf = importlib.util.module_from_spec(_SPEC)
sys.modules["backend_performance"] = perf
_SPEC.loader.exec_module(perf)


def fabricated_row(
    backend: str,
    commits_per_s: float,
    first_frame_latency_s: float,
    bytes_per_frame: float,
) -> dict[str, Any]:
    return {
        "runtime": "python",
        "backend": backend,
        "measured": True,
        "commits_per_s": commits_per_s,
        "first_frame_latency_s": first_frame_latency_s,
        "bytes_per_frame": bytes_per_frame,
        "commits": 20,
    }


def fabricated_baseline() -> list[dict[str, Any]]:
    # In-budget fabricated rows (no timing involved), derived from the
    # ceilings so the baseline stays in-budget under any future
    # calibration: headless sits at floor*2 / ceiling/2, ansi-vt at a
    # clamped 2x of headless. Every headless-denominator ratio holds.
    headless_limits = perf.CEILINGS["python"]["headless"]
    ansi_limits = perf.CEILINGS["python"]["ansi-vt"]
    headless = fabricated_row(
        "headless",
        headless_limits["commits_per_s_min"] * 2.0,
        headless_limits["first_frame_latency_s_max"] / 2.0,
        headless_limits["bytes_per_frame_max"] / 2.0,
    )
    ansi = fabricated_row(
        "ansi-vt",
        max(
            min(
                headless["commits_per_s"] * 2.0,
                ansi_limits["commits_per_s_min"] * 2.0,
            ),
            float(ansi_limits["commits_per_s_min"]),
        ),
        min(
            headless["first_frame_latency_s"] * 2.0,
            ansi_limits["first_frame_latency_s_max"] / 2.0,
        ),
        min(
            headless["bytes_per_frame"] * 2.0,
            ansi_limits["bytes_per_frame_max"] / 2.0,
        ),
    )
    return [headless, ansi]


def test_fabricated_baseline_passes_the_gate() -> None:
    ok, violations = perf.evaluate_gate(fabricated_baseline())
    assert ok, violations


def test_seeded_regression_trips_the_gate_per_field() -> None:
    baseline = fabricated_baseline()
    assert perf.evaluate_gate(baseline)[0]
    for backend in perf.MEASURED_BACKENDS["python"]:
        limits = perf.CEILINGS["python"][backend]
        for field in ("commits_per_s", "first_frame_latency_s", "bytes_per_frame"):
            seeded = [dict(row) for row in baseline]
            victim = next(row for row in seeded if row["backend"] == backend)
            victim[field] = perf._seeded_breach(field, limits)
            ok, violations = perf.evaluate_gate(seeded)
            assert not ok, f"{backend}/{field}: seeded breach did not trip the gate"


def test_ratio_breaches_trip_the_gate() -> None:
    # Shrink the headless denominator (still inside its own absolute
    # budgets) and hold the ansi-vt row at its ceiling edge: every ratio
    # breaches while no absolute ceiling does.
    ansi = perf.CEILINGS["python"]["ansi-vt"]
    headless = perf.CEILINGS["python"]["headless"]
    rows = fabricated_baseline()
    denominator = next(row for row in rows if row["backend"] == "headless")
    victim = next(row for row in rows if row["backend"] == "ansi-vt")
    denominator["commits_per_s"] = headless["commits_per_s_min"] * 8.0
    denominator["first_frame_latency_s"] = headless["first_frame_latency_s_max"] / 8.0
    denominator["bytes_per_frame"] = headless["bytes_per_frame_max"] / 8.0
    victim["commits_per_s"] = ansi["commits_per_s_min"]
    victim["first_frame_latency_s"] = ansi["first_frame_latency_s_max"]
    victim["bytes_per_frame"] = ansi["bytes_per_frame_max"]
    ok, violations = perf.evaluate_gate(rows)
    assert not ok, "ratio breach did not trip the gate"
    assert any("ratio vs headless" in v for v in violations), violations


def test_unmeasurable_rows_require_a_reason() -> None:
    measured, _violations = perf.evaluate_gate(fabricated_baseline())
    assert measured
    for backend, reason in sorted(perf.UNMEASURABLE["python"].items()):
        assert reason.strip(), f"{backend}: reason must be non-empty"
        row = {
            "runtime": "python",
            "backend": backend,
            "measured": False,
            "reason": reason,
        }
        ok, _violations = perf.evaluate_gate(fabricated_baseline() + [row])
        assert ok, f"{backend}: reasoned unmeasurable row must pass"

    reasonless = {
        "runtime": "python",
        "backend": "curses",
        "measured": False,
        "reason": "",
    }
    ok, violations = perf.evaluate_gate(fabricated_baseline() + [reasonless])
    assert not ok
    assert any("unmeasurable without a reason" in v for v in violations), violations


def test_real_measurement_holds_the_gate() -> None:
    rows = perf.collect_python_rows(20)
    measured_backends = {row["backend"] for row in rows if row.get("measured")}
    assert measured_backends == set(perf.MEASURED_BACKENDS["python"])
    for row in rows:
        if not row.get("measured"):
            assert row["reason"].strip(), row["backend"]
            continue
        assert row["commits_per_s"] > 0.0, row["backend"]
        assert row["bytes_per_frame"] > 0.0, row["backend"]
        assert row["first_frame_latency_s"] >= 0.0, row["backend"]
        assert row["commits"] == 20, row["backend"]
    section = perf.build_performance_section(rows, 20)
    assert section["schema"] == perf.SCHEMA
    assert section["denominator"] == "headless"
    assert section["gate"]["status"] == "pass", section["gate"]["violations"]
    assert section["seeded_regression"]["status"] == "pass"
    assert len(section["seeded_regression"]["proofs"]) == 6
    assert all(proof["tripped"] for proof in section["seeded_regression"]["proofs"])
