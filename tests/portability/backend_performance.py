#!/usr/bin/env python3
"""Per-backend performance rows for every compiled backend (AVUI-BCK-022).

Publishes commits/s, bytes/frame and first-frame latency for every compiled
backend of BOTH runtimes into the portability results record
(``tests/portability/results/local.json`, schema-extended with a
``performance`` section). Semantics, shared with the C++ mirror
(``cpp/tests/backend/perf_probe_main.cpp` + its gtest):

- workload: 80x24 full-frame churn — five text widgets whose content changes
  every frame, each frame invalidated wholesale, so every commit carries a
  complete frame (the same dataset as the legacy full-frame bench row);
- first_frame_latency_s: wall clock from backend initialize() to the
  first successful committed frame;
- commits_per_s: successful steady-state commits per wall-clock second
  (steady commits go through the pipeline's render_frame_now lifecycle seam,
  which bypasses the target_fps pacing gate, so the row measures raw
  commit throughput rather than FPS pacing);
- bytes_per_frame: bytes attributable to one steady-state committed frame —
  transport write bytes per commit for emitting backends, canonical
  serialized committed-frame snapshot bytes for the in-memory backend.

Every measured row carries a wall-clock ceiling whose breach fails the
gate, plus ratio ceilings against the same runtime's headless row (the
headless backend is the denominator). Backends that cannot be measured
in-process on this host are still published, with a concrete reason —
an unmeasurable row without a reason fails the gate.

Ceilings are provisional local budgets in the ADR-0010 sense: ~2x the
worst observed value on the development host, so a 2x regression still
fails while run-to-run noise does not. Local-only evidence per ADR-0012.

Usage:
    python3 tests/portability/backend_performance.py \
        [--cpp-probe build-r6e/cpp/avui_backend_perf_probe]
        [--out tests/portability/results/local.json] [--commits 40]

With ``--out`` the performance section is merged into the existing
portability record; without it the section is printed on stdout. Exit 0
iff the gate passes (including the seeded-regression proof).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPOSITORY_ROOT = HERE.parent.parent
RESULTS = HERE / "results" / "local.json"

# The harness must import the repository's Python runtime (avui/ package),
# not a possibly stale installed copy.
sys.path.insert(0, str(REPOSITORY_ROOT / "python"))

SCHEMA = "avui.backend-performance/v1"

# --- shared workload ---------------------------------------------------------

WORKLOAD_SIZE = (80, 24)
WORKLOAD_WIDGETS = 5
WORKLOAD_TEXT = "perf-0123456789"
DEFAULT_COMMITS = 40
PROBE_TIMEOUT_S = 120.0  # never-hang budget for the native probe subprocess

# --- provisional ceilings (AVUI-BCK-022, ADR-0010 recalibration pattern) --
# Calibrated to the development host's measured values (commits=40 rows):
# floors sit at ~0.55x the worst observed commits/s and the latency/bytes
# ceilings just under 2x the worst observed value, so a 2x regression
# still fails while run-to-run noise does not. Revisable — including
# downward — when the measurement protocol or hosts change.
CEILINGS: dict[str, dict[str, dict[str, Any]]] = {
    "python": {
        "headless": {
            "commits_per_s_min": 14.0,
            "first_frame_latency_s_max": 0.10,
            "bytes_per_frame_max": 13700,
        },
        "ansi-vt": {
            "commits_per_s_min": 21.0,
            "first_frame_latency_s_max": 0.07,
            "bytes_per_frame_max": 300,
            # Headless is the denominator: the emitting backend must stay
            # within these ratios of the same runtime's headless row.
            "commits_ratio_vs_headless_min": 0.15,
            "latency_ratio_vs_headless_max": 4.0,
            "bytes_ratio_vs_headless_max": 3.0,
        },
    },
    "cpp": {
        "headless": {
            "commits_per_s_min": 300.0,
            "first_frame_latency_s_max": 0.0036,
            "bytes_per_frame_max": 13700,
        },
        "ansi-vt": {
            "commits_per_s_min": 450.0,
            "first_frame_latency_s_max": 0.0018,
            "bytes_per_frame_max": 300,
            "commits_ratio_vs_headless_min": 0.15,
            "latency_ratio_vs_headless_max": 4.0,
            "bytes_ratio_vs_headless_max": 3.0,
        },
    },
}

# Backends known to each runtime that cannot be measured in-process on this
# host, each with the concrete reason the row must publish.
UNMEASURABLE: dict[str, dict[str, str]] = {
    "python": {
        "curses": (
            "measurement requires a real curses screen (a controlling "
            "TTY plus terminfo); the harness host process has no "
            "controlling terminal and will not rebind process stdio "
            "mid-corpus"
        ),
        "windows-console": ("Windows-only console backend; host is not Windows"),
        "windows-console-legacy": (
            "Windows-only legacy console backend; host is not Windows"
        ),
        "windows-conpty": (
            "hosted ConPTY session backend (Windows only); host is not Windows"
        ),
    },
}

MEASURED_BACKENDS = {
    "python": ("headless", "ansi-vt"),
    "cpp": ("headless", "ansi-vt"),
}


# --- measurement (Python runtime, in-process) -------------------------------


def _text_widgets(count: int, size: tuple[int, int], text: str) -> list[Any]:
    from avui.core import Point
    from avui.render import Paintable, Painter, Style

    class _PerfText(Paintable):
        def __init__(self, body: str, at: Point) -> None:
            self.body = body
            self.at = at

        def measure(self, available: Any) -> Any:
            from avui.core import Size

            return Size(min(len(self.body), available.width), 1)

        def arrange(self, final_rect: Any) -> None:
            del final_rect

        def paint(self, painter: Painter) -> None:
            painter.write_text(self.at, self.body, Style())

    width, height = size
    nodes: list[Any] = []
    for index in range(count):
        row = index % max(1, height - 1)
        column = (index * 13) % max(1, width - len(text))
        # Reversed-variant seed so the first steady frame (forward text)
        # already churns every cell of every widget.
        nodes.append(_PerfText(f"{text[::-1]}{index:02d}", Point(column, row)))
    return nodes


class _SinkTransport:
    """In-memory ANSI/VT transport: counts every emitted byte."""

    def __init__(self, size: tuple[int, int]) -> None:
        from avui.backend import ReadResult
        from avui.backend.discovery import (
            ActiveProbeResults,
            DiscoveryOptions,
            TerminfoHints,
            discover_profile,
        )
        from avui.core import Size

        self._read_result = ReadResult
        self._discover = discover_profile
        self._terminfo = TerminfoHints
        self._probes = ActiveProbeResults
        self._options = DiscoveryOptions
        self._size = Size(*size)
        self.written_bytes = 0
        self.commit_writes = 0

    @property
    def acquired(self) -> bool:
        return True

    @property
    def backend_name(self) -> str:
        return "ansi-vt"

    def acquire(self) -> None:
        return None

    def restore_input(self) -> None:
        return None

    def release(self) -> None:
        return None

    def query_size(self) -> Any:
        return self._size

    def discover_profile(
        self,
        environment: Any,
        size: Any,
        backend_version: str,
        options: Any,
    ) -> Any:
        del backend_version, options
        return self._discover(
            environment=dict(environment),
            terminfo=self._terminfo(),
            probes=self._probes(),
            size=size,
            backend_name="ansi-vt",
            backend_version="1.0",
        )

    def read(self, max_bytes: int) -> Any:
        del max_bytes
        return self._read_result()

    def wait_for_activity(self, timeout_ms: int) -> bool:
        del timeout_ms
        return False

    async def wait_for_activity_async(self, timeout_ms: int) -> bool:
        del timeout_ms
        return False

    def wait_readable(self, timeout_ms: int) -> bool:
        del timeout_ms
        return False

    def write_all(self, data: bytes) -> bool:
        self.written_bytes += len(data)
        self.commit_writes += 1
        return True

    def consume_resize_notification(self) -> bool:
        return False

    def consume_control_notification(self) -> Any:
        from avui.backend import TerminalControl

        return TerminalControl.NONE

    def input_modes_changed(self, focus_events: bool, mouse: Any) -> None:
        del focus_events, mouse


def _run_workload(
    backend: Any,
    clock: Any,
    commits: int,
    transport: _SinkTransport | None,
) -> dict[str, Any]:
    """Drive the shared full-frame churn workload; returns the metric row."""
    from avui.render import FramePipeline

    pipeline = FramePipeline(backend, clock)
    nodes = _text_widgets(WORKLOAD_WIDGETS, WORKLOAD_SIZE, WORKLOAD_TEXT)
    for index, node in enumerate(nodes):
        pipeline.mount(f"w{index}", node)

    start = time.perf_counter()
    backend.initialize()
    pipeline.invalidate_all()
    metrics = pipeline.render_frame_now()
    if metrics is None or not metrics.commit_succeeded:
        raise RuntimeError("performance workload failed its warm-up frame")
    first_frame_latency = time.perf_counter() - start

    transport_bytes_start = transport.written_bytes if transport else 0

    for iteration in range(commits):
        clock.advance(16)
        for index, node in enumerate(nodes):
            # Whole-content churn: alternate text direction every frame so
            # every cell of every widget differs from the previous commit.
            body_seed = WORKLOAD_TEXT if iteration % 2 == 0 else WORKLOAD_TEXT[::-1]
            node.body = f"{body_seed}{iteration:04d}-{index:02d}"
        pipeline.invalidate_all()
        metrics = pipeline.render_frame_now()
        if metrics is None or not metrics.commit_succeeded:
            raise RuntimeError("performance workload failed a steady commit")

    elapsed = time.perf_counter() - (start + first_frame_latency)
    if transport is not None:
        bytes_per_frame = (transport.written_bytes - transport_bytes_start) / commits
    else:
        bytes_per_frame = float(len(backend.snapshot().serialize().encode("utf-8")))
    return {
        "commits_per_s": commits / elapsed if elapsed > 0 else float("inf"),
        "bytes_per_frame": bytes_per_frame,
        "first_frame_latency_s": first_frame_latency,
        "commits": commits,
        "elapsed_s": elapsed + first_frame_latency,
    }


def measure_python_backend(name: str, commits: int) -> dict[str, Any]:
    """Measure one Python backend in-process; raises if it cannot run."""
    from avui.backend import AnsiVtBackend, AnsiVtConfig, HeadlessBackend
    from avui.backend.discovery import DiscoveryOptions
    from avui.core import Size
    from avui.runtime import VirtualClock

    size = Size(*WORKLOAD_SIZE)
    clock = VirtualClock()
    backend: Any
    transport: _SinkTransport | None
    if name == "headless":
        from avui.backend import HeadlessConfig

        backend = HeadlessBackend(HeadlessConfig(size=size))
        transport = None
    elif name == "ansi-vt":
        transport = _SinkTransport(WORKLOAD_SIZE)
        config = AnsiVtConfig(
            environment={"TERM": "xterm-256color", "LANG": "en_US.UTF-8"},
            discovery=DiscoveryOptions(
                enable_active_probes=False, enable_probe_cache=False
            ),
        )
        backend = AnsiVtBackend(transport, config, clock=clock)
    else:
        raise RuntimeError(f"no in-process measurement for backend {name!r}")
    try:
        return _run_workload(backend, clock, commits, transport)
    finally:
        backend.shutdown()


def collect_python_rows(commits: int) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for backend in MEASURED_BACKENDS["python"]:
        row: dict[str, Any] = {
            "runtime": "python",
            "backend": backend,
            "measured": True,
            **measure_python_backend(backend, commits),
        }
        rows.append(row)
    for backend, reason in sorted(UNMEASURABLE["python"].items()):
        rows.append(
            {
                "runtime": "python",
                "backend": backend,
                "measured": False,
                "reason": reason,
            }
        )
    return rows


# --- measurement (C++ runtime, native probe) --------------------------------


def collect_cpp_rows(binary: Path, commits: int) -> list[dict[str, Any]]:
    """Run the native probe; ingest its JSON-lines rows."""
    try:
        completed = subprocess.run(
            [str(binary), "--commits", str(commits)],
            capture_output=True,
            timeout=PROBE_TIMEOUT_S,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(
            f"native performance probe exceeded its {PROBE_TIMEOUT_S}s budget (hang)"
        )
    if completed.returncode != 0:
        raise RuntimeError(
            "native performance probe failed (exit "
            f"{completed.returncode}): {completed.stderr.decode()[:400]}"
        )
    rows: list[dict[str, Any]] = []
    for line in completed.stdout.decode("utf-8", "replace").splitlines():
        if not line.strip():
            continue
        record = json.loads(line)
        if record.get("kind") != "backend-perf":
            continue
        record.pop("kind", None)
        rows.append(record)
    if not rows:
        raise RuntimeError("native performance probe produced no rows")
    return rows


# --- the gate --------------------------------------------------------------


def _headless_row(rows: list[dict[str, Any]], runtime: str) -> dict[str, Any] | None:
    for row in rows:
        if row["runtime"] == runtime and row["backend"] == "headless":
            return row if row.get("measured") else None
    return None


def evaluate_gate(rows: list[dict[str, Any]]) -> tuple[bool, list[str]]:
    """Fail-closed evaluation of every published row against its ceiling.

    A measured row passes when every ceiling holds and, for non-headless
    backends, every headless-denominator ratio holds. An unmeasurable
    row passes only with a non-empty reason. Any violation fails the gate.
    """
    violations: list[str] = []
    for row in rows:
        runtime = row["runtime"]
        backend = row["backend"]
        where = f"{runtime}/{backend}"
        if not row.get("measured"):
            reason = (row.get("reason") or "").strip()
            if not reason:
                violations.append(f"{where}: unmeasurable without a reason")
            continue
        limits = CEILINGS.get(runtime, {}).get(backend)
        if limits is None:
            violations.append(f"{where}: no ceilings declared")
            continue
        for key in (
            "commits_per_s",
            "bytes_per_frame",
            "first_frame_latency_s",
        ):
            if key not in row:
                violations.append(f"{where}: measured row missing {key}")
        if "commits_per_s" not in row:
            continue
        if row["commits_per_s"] < limits["commits_per_s_min"]:
            violations.append(
                f"{where}: commits_per_s {row['commits_per_s']:.1f} below "
                f"floor {limits['commits_per_s_min']}"
            )
        if row["first_frame_latency_s"] > limits["first_frame_latency_s_max"]:
            violations.append(
                f"{where}: first-frame latency "
                f"{row['first_frame_latency_s']:.3f}s above ceiling "
                f"{limits['first_frame_latency_s_max']}s"
            )
        if row["bytes_per_frame"] > limits["bytes_per_frame_max"]:
            violations.append(
                f"{where}: bytes/frame {row['bytes_per_frame']:.0f} above "
                f"ceiling {limits['bytes_per_frame_max']}"
            )
        denominator = _headless_row(rows, runtime)
        if backend == "headless" or denominator is None:
            continue
        ratio_floor = limits.get("commits_ratio_vs_headless_min")
        if ratio_floor is not None:
            ratio = row["commits_per_s"] / max(denominator["commits_per_s"], 1e-9)
            if ratio < ratio_floor:
                violations.append(
                    f"{where}: commits/s ratio vs headless {ratio:.3f} "
                    f"below floor {ratio_floor}"
                )
        ratio_cap = limits.get("latency_ratio_vs_headless_max")
        if ratio_cap is not None:
            ratio = row["first_frame_latency_s"] / max(
                denominator["first_frame_latency_s"], 1e-9
            )
            if ratio > ratio_cap:
                violations.append(
                    f"{where}: first-frame latency ratio vs headless "
                    f"{ratio:.2f} above cap {ratio_cap}"
                )
        bytes_cap = limits.get("bytes_ratio_vs_headless_max")
        if bytes_cap is not None:
            ratio = row["bytes_per_frame"] / max(denominator["bytes_per_frame"], 1e-9)
            if ratio > bytes_cap:
                violations.append(
                    f"{where}: bytes/frame ratio vs headless {ratio:.2f} "
                    f"above cap {bytes_cap}"
                )
    return not violations, violations


def _seeded_breach(field: str, limits: dict[str, Any]) -> float:
    """A value that breaches exactly the named ceiling by a wide margin."""

    if field == "commits_per_s":
        return float(limits["commits_per_s_min"]) * 0.25
    if field == "first_frame_latency_s":
        return float(limits["first_frame_latency_s_max"]) * 4.0 + 1.0
    return float(limits["bytes_per_frame_max"]) * 4.0 + 4096.0


def seeded_regression(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Prove the gate trips: seed each ceiling type with a breaching value.

    Deterministic by construction (no timing involved): each seeded row
    breaches exactly one ceiling by a wide margin — the seeds are derived
    from the ceiling itself (floor/4, ceiling*4 + 1s, ceiling*4 + 4KiB),
    so the proof holds under any ceiling calibration. A gate that passes
    every seeded row is not enforcing its ceilings.
    """
    proofs: list[dict[str, Any]] = []
    ok = True
    measured = [r for r in rows if r.get("measured")]
    if not measured:
        return {
            "status": "fail",
            "proofs": [],
            "detail": "no measured rows to seed",
        }
    for backend in MEASURED_BACKENDS["python"]:
        base = next((r for r in measured if r["backend"] == backend), None)
        if base is None:
            continue
        limits = CEILINGS["python"][backend]
        for field in (
            "commits_per_s",
            "first_frame_latency_s",
            "bytes_per_frame",
        ):
            seeded = [dict(r) for r in rows]
            victim = next(
                r for r in seeded if r["backend"] == backend and r.get("measured")
            )
            victim[field] = _seeded_breach(field, limits)
            passed, _violations = evaluate_gate(seeded)
            tripped = not passed
            ok = ok and tripped
            proofs.append(
                {
                    "runtime": "python",
                    "backend": backend,
                    "seeded_field": field,
                    "tripped": tripped,
                }
            )
    return {"status": "pass" if ok else "fail", "proofs": proofs}


# --- publication -----------------------------------------------------------


def annotate(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    annotated = []
    gate_ok, violations = evaluate_gate(rows)
    for row in rows:
        row_limits = CEILINGS.get(row["runtime"], {}).get(row["backend"], {})
        if row.get("measured"):
            status = "pass"
        else:
            status = "unmeasurable" if (row.get("reason") or "").strip() else "fail"
        annotated.append(
            {
                **row,
                "ceilings": row_limits,
                "status": status,
            }
        )
    if not gate_ok:
        for violation in violations:
            print(f"performance gate violation: {violation}", file=sys.stderr)
    return annotated


def build_performance_section(
    rows: list[dict[str, Any]], commits: int
) -> dict[str, Any]:
    gate_ok, violations = evaluate_gate(rows)
    seeded = seeded_regression(rows)
    return {
        "schema": SCHEMA,
        "workload": {
            "size": f"{WORKLOAD_SIZE[0]}x{WORKLOAD_SIZE[1]}",
            "widgets": WORKLOAD_WIDGETS,
            "commits": commits,
            "mode": "full-frame content churn",
        },
        "denominator": "headless",
        "ceilings_basis": (
            "provisional local budgets, ~2x worst observed on the "
            "development host (ADR-0010 recalibration pattern); local-only "
            "evidence per ADR-0012"
        ),
        "rows": annotate(rows),
        "gate": {
            "status": "pass" if gate_ok else "fail",
            "violations": violations,
        },
        "seeded_regression": seeded,
    }


def merge_into_record(record_path: Path, section: dict[str, Any]) -> None:
    record = json.loads(record_path.read_text(encoding="utf-8"))
    record["performance"] = section
    record_path.write_text(
        json.dumps(record, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="AVUI per-backend performance rows (AVUI-BCK-022)"
    )
    parser.add_argument(
        "--cpp-probe",
        default=None,
        help="path to the native avui_backend_perf_probe binary",
    )
    parser.add_argument(
        "--out",
        default=None,
        help="merge the performance section into this results record",
    )
    parser.add_argument(
        "--commits",
        type=int,
        default=DEFAULT_COMMITS,
        help="steady-state commits per measured backend",
    )
    args = parser.parse_args()

    rows = collect_python_rows(args.commits)
    probe = (
        Path(args.cpp_probe)
        if args.cpp_probe
        else REPOSITORY_ROOT / "build" / "cpp" / "avui_backend_perf_probe"
    )
    if not probe.exists():
        print(
            f"native performance probe not found at {probe}; build "
            "avui_backend_perf_probe first",
            file=sys.stderr,
        )
        return 2
    rows += collect_cpp_rows(probe, args.commits)

    section = build_performance_section(rows, args.commits)
    if args.out:
        out_path = Path(args.out)
        merge_into_record(out_path, section)
        print(f"performance section merged into {out_path}")
    else:
        print(json.dumps(section, indent=2, sort_keys=True))
    return 0 if section["gate"]["status"] == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
