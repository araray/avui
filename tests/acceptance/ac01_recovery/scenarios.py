"""AC-01 acceptance scenarios: the complete exit-path matrix (Table 16.7).

Every scenario runs on the B06 F0 framework runner
(``avui.acceptance-result/v1`` records) against genuine AVUI surfaces:

* four in-process paths (normal exit, cancellation chord, unhandled
  exception, partial backend-initialization failure) drive the real
  ``RuntimeSession`` restoration owner over a real pseudo-terminal with a VT
  parser, mirroring the B06 R2 backend conformance harness;
* four subprocess paths (SIGTERM, SIGHUP, worker crash, kill -9 of a worker)
  run ``exit_driver.py`` on the PTY so real signals and real worker
  processes exercise the full restoration contract with byte-level
  restoration-before-diagnostics evidence.

Assertions cite the exact requirement IDs of the AC-RECOVERY family:
AVUI-TEST-030 (matrix completeness), AVUI-RUN-004 (finally-safe restoration
with diagnostics after), AVUI-RUN-029 (startup ordering, restoration on
post-acquisition failure), AVUI-BCK-002 (fixed restore sequence, reaping
before final restoration), AVUI-REL-011 (restoration on every exit path),
AVUI-REL-012 (restoration precedes diagnostics; failures never abort
remaining cleanup).
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import termios
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from avui.backend import AnsiVtBackend, AnsiVtConfig, BackendError, BackendErrorKind
from avui.backend.posix_terminal import (
    PosixTerminalConfig,
    _make_posix_terminal_transport_for_fds,
)
from avui.render import FramePipeline
from avui.runtime import InterruptController, InterruptHooks, VirtualClock
from avui.runtime.application import Application, AppState
from avui.runtime.scope import ScopeKind
from avui.runtime.session import RuntimeSession, RuntimeSessionConfig
from framework.registry import ScenarioDefinition, ScenarioRegistry, Step
from framework.runner import ScenarioContext

from .pty_support import (
    DIAGNOSTICS_SENTINEL,
    ENTER_ALTERNATE,
    LEAVE_ALTERNATE,
    SHOW_CURSOR,
    PtyPair,
    VtScreen,
    await_file,
)

RECOVERY_REQUIREMENTS = (
    "AVUI-TEST-030",
    "AVUI-RUN-004",
    "AVUI-BCK-002",
    "AVUI-REL-011",
    "AVUI-REL-012",
)
STARTUP_REQUIREMENTS = RECOVERY_REQUIREMENTS + ("AVUI-RUN-029",)

PTY_PROFILE = "TP-PTY-ANSI-VT-40x12"
DRIVER_TIMEOUT_S = 40.0
READY_TIMEOUT_S = 20.0


@dataclass(frozen=True)
class ScenarioScript:
    """Setup/steps/cleanup triple handed to the framework registry."""

    setup: Callable[[ScenarioContext], None]
    steps: tuple[Step, ...]
    cleanup: Callable[[ScenarioContext], None]


@dataclass
class InProcessRun:
    """The shared in-process PTY substrate of the four local exit paths."""

    pair: PtyPair
    transport: Any
    backend: AnsiVtBackend
    clock: VirtualClock
    app: Application
    session: RuntimeSession
    screen: VtScreen
    sane: list[Any]
    started: bool = False
    closed: bool = field(default=False, init=False)

    def drain(self) -> bytes:
        payload = self.pair.drain()
        self.screen.feed(payload)
        return payload

    def start(self) -> None:
        self.session.start()
        self.started = True
        self.drain()

    def pump(
        self,
        cycles: int = 400,
        stop: Callable[[], bool] | None = None,
    ) -> None:
        """Bounded runtime cycles until the app leaves RUNNING."""

        for _ in range(cycles):
            if self.app.state is not AppState.RUNNING:
                return
            if stop is not None and stop():
                return
            self.session.run_cycle()
            if self.app.state is not AppState.RUNNING:
                return
            self.drain()

    def restore_evidence(self) -> dict[str, Any]:
        wire = self.drain()
        return {
            "wire": wire,
            "enter_alternate_offset": wire.find(ENTER_ALTERNATE),
            "leave_alternate_offset": wire.find(LEAVE_ALTERNATE),
            "show_cursor_offset": wire.find(SHOW_CURSOR),
            "termios_restored": termios.tcgetattr(self.pair.slave) == self.sane,
            "transport_released": not self.transport.acquired,
            "backend_shutdown_called": self.backend.shutdown_called,
        }

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        with suppress(Exception):  # defensive teardown only
            if not self.session.closed:
                self.session.close("scenario cleanup")
        self.pair.close()


def _build_in_process_run(
    scenario_id: str,
    *,
    event_handler: Callable[[Any], None] | None = None,
    backend_factory: Callable[[Any, VirtualClock], AnsiVtBackend] | None = None,
) -> InProcessRun:
    pair = PtyPair(40, 12)
    sane = pair.sane_attributes()
    clock = VirtualClock()
    transport = _make_posix_terminal_transport_for_fds(
        pair.slave,
        pair.slave,
        PosixTerminalConfig(enable_signal_resize=False),
    )
    if backend_factory is not None:
        selected = backend_factory(transport, clock)
    else:
        selected = AnsiVtBackend(
            transport,
            AnsiVtConfig(environment={"TERM": "xterm-256color", "LANG": "C.UTF-8"}),
            clock=clock,
        )
    app = Application(scenario_id.lower(), clock)
    pipeline = FramePipeline(selected, clock)
    session = RuntimeSession(app, selected, pipeline, RuntimeSessionConfig())
    if event_handler is not None:
        session.set_event_handler(event_handler)
    return InProcessRun(
        pair=pair,
        transport=transport,
        backend=selected,
        clock=clock,
        app=app,
        session=session,
        screen=VtScreen(40, 12),
        sane=sane,
    )


# --------------------------------------------------------------------------
# In-process exit paths
# --------------------------------------------------------------------------


def _normal_exit_steps() -> tuple[Step, ...]:
    state: dict[str, Any] = {}

    def setup(context: ScenarioContext) -> None:
        state["run"] = _build_in_process_run("AC-01-NORMAL-EXIT")

    def acquired(context: ScenarioContext) -> None:
        run: InProcessRun = state["run"]
        run.start()
        # AVUI-RUN-029: configuration validation and graph construction
        # completed before terminal-mode acquisition.
        context.assert_equal(
            "ac01.normal.startup-order-before-acquire",
            True,
            run.app.executed_steps.index("validate_config")
            < run.app.executed_steps.index("acquire_backend")
            and run.app.executed_steps.index("construct_graph")
            < run.app.executed_steps.index("acquire_backend"),
        )
        context.assert_equal(
            "ac01.normal.alternate-entered", True, run.screen.alternate
        )
        context.assert_equal(
            "ac01.normal.cursor-hidden", False, run.screen.cursor_visible
        )
        context.assert_equal("ac01.normal.running", "RUNNING", run.app.state.value)

    def quit(context: ScenarioContext) -> None:
        run: InProcessRun = state["run"]
        posted = run.session.request_shutdown("normal exit")
        context.assert_equal(
            "ac01.normal.shutdown-accepted", "ACCEPTED", posted.name
        )
        run.pump()
        run.session.close("scenario complete")
        state["evidence"] = run.restore_evidence()

    def restored(context: ScenarioContext) -> None:
        run: InProcessRun = state["run"]
        evidence: dict[str, Any] = state["evidence"]
        context.assert_equal(
            "ac01.normal.terminated", "TERMINATED", run.app.state.value
        )
        context.assert_equal(
            "ac01.normal.shutdown-reason", "normal exit", run.app.shutdown_reason
        )
        context.assert_equal(
            "ac01.normal.restore-sequence-present",
            True,
            evidence["leave_alternate_offset"] >= 0,
        )
        context.assert_equal(
            "ac01.normal.restore-order-alternate-then-cursor",
            True,
            evidence["show_cursor_offset"] > evidence["leave_alternate_offset"],
        )
        context.assert_equal(
            "ac01.normal.screen-restored", False, run.screen.alternate
        )
        context.assert_equal(
            "ac01.normal.cursor-visible", True, run.screen.cursor_visible
        )
        context.assert_equal(
            "ac01.normal.termios-restored", True, evidence["termios_restored"]
        )
        context.assert_equal(
            "ac01.normal.transport-released", True, evidence["transport_released"]
        )
        context.assert_equal(
            "ac01.normal.backend-shutdown-called",
            True,
            evidence["backend_shutdown_called"],
        )

    def cleanup(context: ScenarioContext) -> None:
        run: InProcessRun | None = state.pop("run", None)
        if run is not None:
            run.close()

    return ScenarioScript(
        setup=setup,
        steps=(
            Step(id="acquire", run=acquired),
            Step(id="quit", run=quit),
            Step(id="restored", run=restored),
        ),
        cleanup=cleanup,
    )


def _cancellation_chord_steps() -> tuple[Step, ...]:
    state: dict[str, Any] = {}

    def setup(context: ScenarioContext) -> None:
        events: list[str] = []

        def request_shutdown(reason: str) -> bool:
            events.append(reason)
            run: InProcessRun = state["run"]
            run.session.request_shutdown(reason)
            return True

        def request_confirmation(prompt: str, resolve: Callable[[bool], None]) -> bool:
            resolve(True)
            return True

        state["run"] = _build_in_process_run("AC-01-CANCELLATION-CHORD")
        state["events"] = events
        state["controller"] = InterruptController(
            state["run"].app,
            hooks=InterruptHooks(
                request_shutdown=request_shutdown,
                request_confirmation=request_confirmation,
            ),
        )

    def foreground_cancel(context: ScenarioContext) -> None:
        run: InProcessRun = state["run"]
        controller: InterruptController = state["controller"]
        run.start()
        scope = run.app.root_scope.create_child(
            ScopeKind.COMMAND, "ac01-foreground-work"
        )
        cancelled = {"called": False}

        def note_cancelled() -> None:
            cancelled["called"] = True

        controller.register_foreground(scope, "chord fixture", note_cancelled)
        first = controller.interrupt()
        context.assert_equal(
            "ac01.chord.first-press-cancels-foreground",
            "foreground-cancelled",
            first.value,
        )
        context.assert_equal(
            "ac01.chord.foreground-cancelled", True, cancelled["called"]
        )
        context.assert_equal(
            "ac01.chord.still-running", "RUNNING", run.app.state.value
        )

    def second_press(context: ScenarioContext) -> None:
        run: InProcessRun = state["run"]
        controller: InterruptController = state["controller"]
        run.clock.advance(400)
        outcome = controller.interrupt()
        context.assert_equal(
            "ac01.chord.second-press-confirmed",
            "confirmation-requested",
            outcome.value,
        )
        run.pump()
        run.session.close("scenario complete")
        state["evidence"] = run.restore_evidence()

    def restored(context: ScenarioContext) -> None:
        run: InProcessRun = state["run"]
        evidence: dict[str, Any] = state["evidence"]
        events: list[str] = state["events"]
        context.assert_equal(
            "ac01.chord.force-quit-confirmed-requested-shutdown",
            True,
            len(events) == 1 and events[0] == "force-quit confirmed",
        )
        context.assert_equal(
            "ac01.chord.terminated", "TERMINATED", run.app.state.value
        )
        context.assert_equal(
            "ac01.chord.restore-sequence-present",
            True,
            evidence["leave_alternate_offset"] >= 0,
        )
        context.assert_equal(
            "ac01.chord.screen-restored", False, run.screen.alternate
        )
        context.assert_equal(
            "ac01.chord.cursor-visible", True, run.screen.cursor_visible
        )
        context.assert_equal(
            "ac01.chord.termios-restored", True, evidence["termios_restored"]
        )
        context.assert_equal(
            "ac01.chord.backend-shutdown-called",
            True,
            evidence["backend_shutdown_called"],
        )

    def cleanup(context: ScenarioContext) -> None:
        run: InProcessRun | None = state.pop("run", None)
        if run is not None:
            run.close()

    return ScenarioScript(
        setup=setup,
        steps=(
            Step(id="foreground-cancel", run=foreground_cancel),
            Step(id="second-press", run=second_press),
            Step(id="restored", run=restored),
        ),
        cleanup=cleanup,
    )


def _unhandled_exception_steps() -> tuple[Step, ...]:
    state: dict[str, Any] = {}

    def setup(context: ScenarioContext) -> None:
        def exploding_handler(_event: Any) -> None:
            raise RuntimeError("scripted unhandled application exception")

        state["run"] = _build_in_process_run(
            "AC-01-UNHANDLED-EXCEPTION", event_handler=exploding_handler
        )

    def fail(context: ScenarioContext) -> None:
        run: InProcessRun = state["run"]
        run.start()
        run.pair.write_master(b"x")
        run.backend.wait_for_event(500)
        propagated: BaseException | None = None
        try:
            run.session.run_cycle()
        except RuntimeError as error:
            propagated = error
        state["propagated"] = propagated
        # The exception reaches the caller only after the session failure
        # path ran the full shutdown: restoration already happened.
        state["evidence"] = run.restore_evidence()

    def restored_before_propagation(context: ScenarioContext) -> None:
        run: InProcessRun = state["run"]
        evidence: dict[str, Any] = state["evidence"]
        propagated = state["propagated"]
        context.assert_equal(
            "ac01.exception.propagated",
            "RuntimeError",
            type(propagated).__name__ if propagated is not None else None,
        )
        context.assert_equal(
            "ac01.exception.terminal-restored-before-catch",
            True,
            evidence["leave_alternate_offset"] >= 0,
        )
        context.assert_equal(
            "ac01.exception.screen-restored", False, run.screen.alternate
        )
        context.assert_equal(
            "ac01.exception.cursor-visible", True, run.screen.cursor_visible
        )
        context.assert_equal(
            "ac01.exception.termios-restored", True, evidence["termios_restored"]
        )
        context.assert_equal(
            "ac01.exception.backend-shutdown-called",
            True,
            evidence["backend_shutdown_called"],
        )
        context.assert_equal(
            "ac01.exception.not-running",
            True,
            run.app.state.value in {"FAILED", "TERMINATED", "STOPPING"},
        )

    def cleanup(context: ScenarioContext) -> None:
        run: InProcessRun | None = state.pop("run", None)
        if run is not None:
            run.close()

    return ScenarioScript(
        setup=setup,
        steps=(
            Step(id="fail", run=fail),
            Step(id="restored-before-propagation", run=restored_before_propagation),
        ),
        cleanup=cleanup,
    )


class _FailingInputModesBackend(AnsiVtBackend):
    """Fails input-mode application after the terminal was already acquired.

    ``RuntimeSession._acquire_backend`` calls ``initialize()`` (alternate
    screen entered, raw mode set) and then ``set_input_modes``; raising here
    is the scripted partial backend-initialization failure with mode changes
    already applied (AVUI-RUN-029).
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.set_input_modes_calls = 0

    def set_input_modes(self, modes: Any) -> Any:
        self.set_input_modes_calls += 1
        raise BackendError(
            BackendErrorKind.FATAL,
            "set_input_modes",
            "scripted partial backend initialization failure",
        )


def _partial_backend_init_steps() -> tuple[Step, ...]:
    state: dict[str, Any] = {}

    def setup(context: ScenarioContext) -> None:
        def failing(transport: Any, clock: VirtualClock) -> AnsiVtBackend:
            return _FailingInputModesBackend(
                transport,
                AnsiVtConfig(
                    environment={"TERM": "xterm-256color", "LANG": "C.UTF-8"}
                ),
                clock=clock,
            )

        state["run"] = _build_in_process_run(
            "AC-01-PARTIAL-BACKEND-INIT",
            backend_factory=failing,
        )

    def fail_after_acquisition(context: ScenarioContext) -> None:
        run: InProcessRun = state["run"]
        startup_failure: BaseException | None = None
        try:
            run.session.start()
        except Exception as error:  # noqa: BLE001 - the failure is the evidence
            startup_failure = error
        state["startup_failure"] = startup_failure
        state["evidence"] = run.restore_evidence()

    def restored(context: ScenarioContext) -> None:
        run: InProcessRun = state["run"]
        evidence: dict[str, Any] = state["evidence"]
        backend: _FailingInputModesBackend = run.backend  # type: ignore[assignment]
        context.assert_equal(
            "ac01.partial.startup-failed",
            True,
            state["startup_failure"] is not None,
        )
        context.assert_equal(
            "ac01.partial.failure-after-mode-changes",
            True,
            backend.set_input_modes_calls == 1
            and evidence["enter_alternate_offset"] >= 0,
        )
        context.assert_equal(
            "ac01.partial.entered-then-left-alternate",
            True,
            run.screen.alternate is False
            and evidence["leave_alternate_offset"]
            > evidence["enter_alternate_offset"],
        )
        context.assert_equal(
            "ac01.partial.termios-restored", True, evidence["termios_restored"]
        )
        context.assert_equal(
            "ac01.partial.transport-released", True, evidence["transport_released"]
        )
        context.assert_equal(
            "ac01.partial.backend-shutdown-called",
            True,
            evidence["backend_shutdown_called"],
        )
        context.assert_equal(
            "ac01.partial.startup-order-validated-before-acquire",
            True,
            run.app.executed_steps.index("validate_config")
            < run.app.executed_steps.index("acquire_backend"),
        )

    def cleanup(context: ScenarioContext) -> None:
        run: InProcessRun | None = state.pop("run", None)
        if run is not None:
            run.close()

    return ScenarioScript(
        setup=setup,
        steps=(
            Step(id="fail-after-acquisition", run=fail_after_acquisition),
            Step(id="restored", run=restored),
        ),
        cleanup=cleanup,
    )


# --------------------------------------------------------------------------
# Subprocess exit paths (real signals, real workers)
# --------------------------------------------------------------------------


@dataclass
class DriverResult:
    wire: bytes
    summary: dict[str, Any]
    returncode: int
    screen: VtScreen
    termios_restored: bool


_DRIVER_SIGNALS = {"sigterm": signal.SIGTERM, "sighup": signal.SIGHUP}


def _run_driver(mode: str, workdir: Path) -> DriverResult:
    driver = Path(__file__).parent / "exit_driver.py"
    summary_path = workdir / f"{mode}.summary.json"
    ready_path = workdir / f"{mode}.ready"
    worker_ready = workdir / f"{mode}.worker.ready"
    for stale in (summary_path, ready_path, worker_ready):
        stale.unlink(missing_ok=True)

    pair = PtyPair(40, 12)
    sane = pair.sane_attributes()
    screen = VtScreen(40, 12)
    process = subprocess.Popen(
        [
            sys.executable,
            str(driver),
            mode,
            str(summary_path),
            str(ready_path),
            str(worker_ready),
        ],
        stdin=pair.slave,
        stdout=pair.slave,
        stderr=pair.slave,
        env={**os.environ, "TERM": "xterm-256color", "LANG": "C.UTF-8"},
        cwd=str(workdir),
    )
    try:
        if not await_file(ready_path, READY_TIMEOUT_S):
            raise TimeoutError(f"driver {mode} never became ready")
        wire = bytearray(pair.drain())
        screen.feed(bytes(wire))

        if mode in _DRIVER_SIGNALS:
            os.kill(process.pid, _DRIVER_SIGNALS[mode])
        if mode == "worker-kill9":
            if not await_file(worker_ready, READY_TIMEOUT_S):
                raise TimeoutError("worker never became ready")
            worker_pid = int(worker_ready.read_text(encoding="utf-8").strip())
            os.kill(worker_pid, signal.SIGKILL)

        returncode = process.wait(timeout=DRIVER_TIMEOUT_S)
        wire.extend(pair.drain_until_quiet())
        screen.feed(bytes(wire))
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        return DriverResult(
            wire=bytes(wire),
            summary=summary,
            returncode=returncode,
            screen=screen,
            termios_restored=termios.tcgetattr(pair.slave) == sane,
        )
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)
        pair.close()


def _assert_driver_restored(
    context: ScenarioContext,
    prefix: str,
    result: DriverResult,
) -> None:
    wire = result.wire
    marker = DIAGNOSTICS_SENTINEL.encode("utf-8")
    leave_offset = wire.find(LEAVE_ALTERNATE)
    cursor_offset = wire.find(SHOW_CURSOR)
    marker_offset = wire.find(marker)
    context.assert_equal(f"{prefix}.exit-code", 0, result.returncode)
    context.assert_equal(
        f"{prefix}.summary-no-error", False, "driver_error" in result.summary
    )
    context.assert_equal(
        f"{prefix}.state-terminated", "TERMINATED", result.summary["state"]
    )
    context.assert_equal(f"{prefix}.restored-flag", True, result.summary["restored"])
    context.assert_equal(
        f"{prefix}.no-remaining-children", True, result.summary["no_remaining_children"]
    )
    context.assert_equal(
        f"{prefix}.restore-sequence-present", True, leave_offset >= 0
    )
    context.assert_equal(
        f"{prefix}.restore-order-alternate-then-cursor",
        True,
        cursor_offset > leave_offset >= 0,
    )
    context.assert_equal(
        f"{prefix}.diagnostics-after-restoration",
        True,
        marker_offset > cursor_offset >= 0,
    )
    context.assert_equal(f"{prefix}.screen-restored", False, result.screen.alternate)
    context.assert_equal(
        f"{prefix}.cursor-visible", True, result.screen.cursor_visible
    )
    context.assert_equal(
        f"{prefix}.termios-restored", True, result.termios_restored
    )


def _signal_scenario(signame: str) -> ScenarioScript:
    state: dict[str, Any] = {}

    def setup(context: ScenarioContext) -> None:
        return None

    def signalled(context: ScenarioContext) -> None:
        workdir: Path = context.adapters("workdir")
        state["result"] = _run_driver(signame, workdir)

    def restored(context: ScenarioContext) -> None:
        result: DriverResult = state["result"]
        _assert_driver_restored(context, f"ac01.{signame}", result)
        context.assert_equal(
            f"ac01.{signame}.signal-delivered",
            True,
            result.summary["signal_delivered"],
        )
        context.assert_equal(
            f"ac01.{signame}.shutdown-reason",
            f"{signame} received",
            result.summary["shutdown_reason"],
        )

    def cleanup(context: ScenarioContext) -> None:
        state.pop("result", None)

    return ScenarioScript(
        setup=setup,
        steps=(
            Step(id="signalled", run=signalled),
            Step(id="restored", run=restored),
        ),
        cleanup=cleanup,
    )


def _worker_scenario(mode: str, prefix: str) -> ScenarioScript:
    state: dict[str, Any] = {}

    def setup(context: ScenarioContext) -> None:
        return None

    def worker_exit(context: ScenarioContext) -> None:
        workdir: Path = context.adapters("workdir")
        state["result"] = _run_driver(mode, workdir)

    def restored(context: ScenarioContext) -> None:
        result: DriverResult = state["result"]
        _assert_driver_restored(context, prefix, result)
        events = [name for name, _stamp in result.summary["events"]]
        context.assert_equal(
            f"{prefix}.worker-exit-observed",
            True,
            result.summary["worker_exit_observed"],
        )
        context.assert_equal(
            f"{prefix}.reaping-before-backend-shutdown",
            True,
            "worker-exit-observed" in events
            and "backend-shutdown-begin" in events
            and events.index("worker-exit-observed")
            < events.index("backend-shutdown-begin"),
        )
        context.assert_equal(
            f"{prefix}.worker-stopped",
            True,
            result.summary["worker_status"] in {"stopped", "exhausted", "backoff"},
        )

    def cleanup(context: ScenarioContext) -> None:
        state.pop("result", None)

    return ScenarioScript(
        setup=setup,
        steps=(
            Step(id="worker-exit", run=worker_exit),
            Step(id="restored", run=restored),
        ),
        cleanup=cleanup,
    )


# --------------------------------------------------------------------------
# Registry
# --------------------------------------------------------------------------


def build_registry() -> ScenarioRegistry:
    registry = ScenarioRegistry()

    in_process: tuple[tuple[str, str, tuple[str, ...], ScenarioScript], ...] = (
        (
            "AC-01-NORMAL-EXIT",
            "Normal exit restores the terminal through the fixed sequence",
            STARTUP_REQUIREMENTS,
            _normal_exit_steps(),
        ),
        (
            "AC-01-CANCELLATION-CHORD",
            "Cancellation chord cancels foreground work then quits with restoration",
            RECOVERY_REQUIREMENTS,
            _cancellation_chord_steps(),
        ),
        (
            "AC-01-UNHANDLED-EXCEPTION",
            "Unhandled application exception restores before propagation",
            RECOVERY_REQUIREMENTS,
            _unhandled_exception_steps(),
        ),
        (
            "AC-01-PARTIAL-BACKEND-INIT",
            "Partial backend initialization failure restores the acquired terminal",
            STARTUP_REQUIREMENTS,
            _partial_backend_init_steps(),
        ),
    )
    for scenario_id, title, requirements, script in in_process:
        registry.register(
            ScenarioDefinition(
                id=scenario_id,
                title=title,
                family="AC-RECOVERY",
                requirements=requirements,
                profile=PTY_PROFILE,
                implementation="python",
                setup=script.setup,
                steps=script.steps,
                cleanup=script.cleanup,
            )
        )

    for signame in ("sigterm", "sighup"):
        script = _signal_scenario(signame)
        registry.register(
            ScenarioDefinition(
                id=f"AC-01-{signame.upper()}",
                title=f"{signame.upper()} triggers runtime-owned restoration "
                "before diagnostics",
                family="AC-RECOVERY",
                requirements=RECOVERY_REQUIREMENTS,
                profile=PTY_PROFILE,
                implementation="python",
                setup=script.setup,
                steps=script.steps,
                cleanup=script.cleanup,
            )
        )

    for scenario_id, title, mode, prefix in (
        (
            "AC-01-WORKER-CRASH",
            "Worker crash is contained and reaped before restoration",
            "worker-crash",
            "ac01.worker-crash",
        ),
        (
            "AC-01-WORKER-KILL9",
            "kill -9 of a worker is reaped before restoration",
            "worker-kill9",
            "ac01.worker-kill9",
        ),
    ):
        script = _worker_scenario(mode, prefix)
        registry.register(
            ScenarioDefinition(
                id=scenario_id,
                title=title,
                family="AC-RECOVERY",
                requirements=RECOVERY_REQUIREMENTS,
                profile=PTY_PROFILE,
                implementation="python",
                setup=script.setup,
                steps=script.steps,
                cleanup=script.cleanup,
            )
        )
    return registry


__all__ = [
    "PTY_PROFILE",
    "RECOVERY_REQUIREMENTS",
    "STARTUP_REQUIREMENTS",
    "build_registry",
]
