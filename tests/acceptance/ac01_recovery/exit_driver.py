#!/usr/bin/env python3
"""AC-01 exit-path driver: a real AVUI runtime session owning a real terminal.

The scenario parent attaches this process to a pseudo-terminal slave as
stdin/stdout/stderr, so every terminal-mode byte it writes is observable on
the master. It runs the genuine public runtime stack — the POSIX ANSI/VT
transport over its own stdio, ``AnsiVtBackend``, ``FramePipeline``, and the
``RuntimeSession`` restoration owner — and exits through one scripted path:

  sigterm      — the process receives SIGTERM; the handler only arms a flag
                 and the runtime performs the shutdown and restoration.
  sighup       — the same contract for SIGHUP.
  worker-crash — a real isolated-View worker exits 7 after a healthy hello;
                 the supervisor contains it; the app then quits normally.
  worker-kill9 — the scenario parent SIGKILLs the worker process; the
                 supervisor observes the signaled exit; the app quits.

The driver proves, in order, and records into its summary JSON:

  * the worker exit is observed (its reaping already completed on the
    transport wait thread) strictly before backend shutdown (AVUI-BCK-002),
  * the fixed restoration sequence is written to the terminal,
  * diagnostics are printed only after restoration (AVUI-REL-012),
  * no unreaped child remains at process exit (no zombies).

Usage: exit_driver.py <mode> <summary-path> <ready-path> <worker-ready-path>
"""

from __future__ import annotations

import json
import os
import signal
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from avui.backend import AnsiVtBackend, AnsiVtConfig
from avui.backend.posix_terminal import make_posix_terminal_transport
from avui.render import FramePipeline
from avui.runtime import ViewLifecycleMode, VirtualClock
from avui.runtime.application import Application, AppState
from avui.runtime.session import RuntimeSession, RuntimeSessionConfig
from avui.runtime.worker_process import (
    ViewWorkerProcessOptions,
    make_posix_view_worker_spawner,
)
from avui.runtime.worker_supervisor import (
    ViewWorkerConfig,
    ViewWorkerStatus,
    ViewWorkerSupervisor,
)

DIAGNOSTICS_MARKER = "AVUI-AC01-DIAGNOSTICS-AFTER-RESTORE"
PUMP_IDLE_S = 0.002
PUMP_MAX_CYCLES = 20_000
WORKER_WAIT_S = 15.0

_WORKER_ACTIVE = {ViewWorkerStatus.STARTING, ViewWorkerStatus.RUNNING}


class RecordingBackend(AnsiVtBackend):
    """AnsiVtBackend that timestamps its own shutdown for ordering evidence."""

    def __init__(
        self, *args: Any, order_log: list[tuple[str, int]], **kwargs: Any
    ) -> None:
        super().__init__(*args, **kwargs)
        self._order_log = order_log

    def shutdown(self) -> None:
        self._order_log.append(("backend-shutdown-begin", time.monotonic_ns()))
        try:
            super().shutdown()
        finally:
            self._order_log.append(("backend-shutdown-end", time.monotonic_ns()))


def build_session(
    events: list[tuple[str, int]],
) -> tuple[Application, RuntimeSession, AnsiVtBackend]:
    clock = VirtualClock()
    transport = make_posix_terminal_transport()
    backend = RecordingBackend(
        transport,
        AnsiVtConfig(environment={"TERM": "xterm-256color", "LANG": "C.UTF-8"}),
        clock=clock,
        order_log=events,
    )
    app = Application("ac01-exit-driver", clock)
    pipeline = FramePipeline(backend, clock)
    session = RuntimeSession(app, backend, pipeline, RuntimeSessionConfig())
    return app, session, backend


def pump(
    session: RuntimeSession,
    app: Application,
    stop: Callable[[], bool] | None = None,
) -> bool:
    """Bounded runtime cycles until termination (or an early stop request)."""

    for _ in range(PUMP_MAX_CYCLES):
        if app.state is not AppState.RUNNING:
            return True
        if stop is not None and stop():
            return False
        session.run_cycle()
        if app.state is not AppState.RUNNING:
            return True
        time.sleep(PUMP_IDLE_S)
    return app.state is not AppState.RUNNING


def wait_for(condition: Callable[[], bool], timeout_s: float) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(PUMP_IDLE_S)
    return condition()


def no_remaining_children() -> bool:
    """True when the process has no unreaped child left (no zombies)."""

    try:
        pid, _ = os.waitpid(-1, os.WNOHANG)
    except ChildProcessError:
        return True
    del pid
    return False


def run_signal_mode(signame: str, signum: int, ready: Path) -> dict[str, Any]:
    events: list[tuple[str, int]] = []
    armed = {"signal": False}

    def handler(received: int, _frame: object) -> None:
        # Async-signal discipline: only flip a flag; the runtime owns cleanup.
        if received == signum:
            armed["signal"] = True

    app, session, backend = build_session(events)
    previous = signal.getsignal(signum)
    signal.signal(signum, handler)
    try:
        session.start()
        events.append(("terminal-acquired", time.monotonic_ns()))
        ready.write_text("ready\n", encoding="utf-8")
        pump(session, app, stop=lambda: armed["signal"])
        posted = session.request_shutdown(f"{signame} received")
        events.append(("shutdown-requested", time.monotonic_ns()))
        terminated = pump(session, app)
        session.close("driver complete")
        events.append(("session-closed", time.monotonic_ns()))
    finally:
        signal.signal(signum, previous)
    return {
        "mode": signame,
        "signal_delivered": armed["signal"],
        "terminated": terminated,
        "shutdown_reason": app.shutdown_reason,
        "state": app.state.value,
        "shutdown_post_result": posted.value,
        "restored": not backend.initialized and backend.shutdown_called,
        "no_remaining_children": no_remaining_children(),
        "events": events,
    }


def run_worker_mode(mode: str, helper: str, ready: Path, worker_ready: Path) -> dict[str, Any]:
    events: list[tuple[str, int]] = []
    app, session, backend = build_session(events)
    app.views.set_mode(ViewLifecycleMode.ISOLATION_WARMTH)
    spawner = make_posix_view_worker_spawner(app.queue, ViewWorkerProcessOptions())
    supervisor = ViewWorkerSupervisor(
        app.views, app.scheduler, app.clock, "ac01-driver-run", spawner
    )
    app.views.add("metrics", {"focus": "filter"})
    supervisor.add(
        ViewWorkerConfig(
            "metrics",
            "view:metrics",
            (sys.executable, helper, mode, str(worker_ready)),
            "sha256:ac01-fixture-theme",
            restart_max_attempts=0,
        )
    )
    supervisor.start("metrics")
    session.start()
    events.append(("terminal-acquired", time.monotonic_ns()))
    ready.write_text("ready\n", encoding="utf-8")

    def status() -> ViewWorkerStatus:
        return supervisor.status("metrics")

    def drained_and_available() -> bool:
        session.run_cycle()
        return status() is ViewWorkerStatus.RUNNING

    def drained_and_exited() -> bool:
        session.run_cycle()
        return status() not in _WORKER_ACTIVE

    wait_for(drained_and_available, WORKER_WAIT_S)
    events.append(("worker-running", time.monotonic_ns()))
    exited = wait_for(drained_and_exited, WORKER_WAIT_S)
    events.append(("worker-exit-observed", time.monotonic_ns()))
    final_status = status().value

    posted = session.request_shutdown("driver complete after worker event")
    terminated = pump(session, app)
    supervisor.shutdown_all("driver complete")
    supervisor.close()
    events.append(("supervisor-closed", time.monotonic_ns()))
    session.close("driver complete")
    events.append(("session-closed", time.monotonic_ns()))

    worker_pid = ""
    if worker_ready.exists():
        worker_pid = worker_ready.read_text(encoding="utf-8").strip()
    return {
        "mode": f"worker-{mode}",
        "worker_exit_observed": exited,
        "worker_pid": worker_pid,
        "worker_status": final_status,
        "terminated": terminated,
        "state": app.state.value,
        "shutdown_post_result": posted.value,
        "restored": not backend.initialized and backend.shutdown_called,
        "no_remaining_children": no_remaining_children(),
        "events": events,
    }


def main() -> int:
    mode = sys.argv[1]
    summary_path = Path(sys.argv[2])
    ready_path = Path(sys.argv[3])
    worker_ready = Path(sys.argv[4])
    summary_path.parent.mkdir(parents=True, exist_ok=True)

    signals = {"sigterm": signal.SIGTERM, "sighup": signal.SIGHUP}
    try:
        if mode in signals:
            result: dict[str, Any] = run_signal_mode(mode, signals[mode], ready_path)
        elif mode in {"worker-crash", "worker-kill9"}:
            helper = str(Path(__file__).parent / "worker_helper.py")
            result = run_worker_mode(
                "crash" if mode == "worker-crash" else "linger",
                helper,
                ready_path,
                worker_ready,
            )
        else:
            raise ValueError(f"unknown driver mode {mode!r}")
    except BaseException as error:  # noqa: BLE001 - diagnostics after restore
        result = {
            "mode": mode,
            "driver_error": f"{type(error).__name__}: {error}",
            "no_remaining_children": no_remaining_children(),
        }

    # Restoration has completed above (session.close ran the restore hook);
    # diagnostics are printed only now, so their terminal bytes strictly
    # follow the restoration sequence on the wire (AVUI-REL-012).
    print(DIAGNOSTICS_MARKER, file=sys.stderr, flush=True)
    summary_path.write_text(
        json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return 0 if "driver_error" not in result else 3


if __name__ == "__main__":
    raise SystemExit(main())
