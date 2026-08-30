"""Real POSIX isolated-View process transport coverage (RUN-017/023)."""

from __future__ import annotations

from collections.abc import Callable
import errno
from pathlib import Path
import os
import subprocess
import sys
import time

import pytest

from avui.runtime import (
    Application,
    IpcFrame,
    IpcMessageType,
    ViewLifecycleMode,
    ViewWorkerConfig,
    ViewWorkerStatus,
    ViewWorkerSupervisor,
    VirtualClock,
    decode_ipc_json,
    make_posix_view_worker_spawner,
)


pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX transport")
_HELPERS = Path(__file__).parent / "helpers"
_WORKER = _HELPERS / "view_worker_process_helper.py"
_HARNESS = _HELPERS / "view_worker_parent_harness.py"


def _wait_until(
    application: Application,
    predicate: Callable[[], bool],
    timeout: float = 5.0,
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        application.drain(4096)
        if predicate():
            return
        time.sleep(0.005)
    application.drain(4096)
    assert predicate()


def test_real_worker_handshake_redirected_stdio_and_graceful_exit(
    tmp_path: Path,
) -> None:
    clock = VirtualClock()
    application = Application("process-worker", clock)
    application.views.set_mode(ViewLifecycleMode.ISOLATION_WARMTH)
    application.views.add("metrics")
    supervisor = ViewWorkerSupervisor(
        application.views,
        application.scheduler,
        clock,
        "run-process",
        make_posix_view_worker_spawner(application.queue),
    )
    observed: list[IpcFrame] = []
    supervisor.add_frame_observer(
        lambda _view_id, frame: observed.append(frame)
    )
    supervisor.add(
        ViewWorkerConfig(
            "metrics",
            "view:metrics",
            (sys.executable, str(_WORKER), "healthy"),
            "sha256:theme",
            cwd=str(tmp_path),
            env={"PYTHONPATH": str(Path(__file__).parents[1])},
        )
    )
    supervisor.start("metrics")
    _wait_until(
        application,
        lambda: supervisor.status("metrics") is ViewWorkerStatus.RUNNING
        and bool(observed),
    )
    metric = next(
        frame
        for frame in observed
        if frame.message_type is IpcMessageType.METRIC
    )
    payload = decode_ipc_json(metric.payload)
    assert payload["stdio_isatty"] == [False, False, False]
    assert payload["view"] == "metrics"
    assert payload["cwd"] == str(tmp_path)

    supervisor.stop("metrics", "test complete")
    _wait_until(
        application,
        lambda: supervisor.status("metrics") is ViewWorkerStatus.STOPPED,
    )
    workers = supervisor.inspect()["workers"]
    assert isinstance(workers, list) and workers[0]["pid"] is None
    supervisor.close()


def test_final_frame_is_delivered_before_unexpected_exit() -> None:
    clock = VirtualClock()
    application = Application("final-frame", clock)
    application.views.set_mode(ViewLifecycleMode.ISOLATION_WARMTH)
    application.views.add("metrics")
    supervisor = ViewWorkerSupervisor(
        application.views,
        application.scheduler,
        clock,
        "run-final-frame",
        make_posix_view_worker_spawner(application.queue),
    )
    observed: list[IpcFrame] = []
    supervisor.add_frame_observer(
        lambda _view_id, frame: observed.append(frame)
    )
    supervisor.add(
        ViewWorkerConfig(
            "metrics",
            "view:metrics",
            (sys.executable, str(_WORKER), "exit-after-welcome"),
            "sha256:theme",
            env={"PYTHONPATH": str(Path(__file__).parents[1])},
            restart_max_attempts=0,
        )
    )
    supervisor.start("metrics")
    _wait_until(
        application,
        lambda: supervisor.status("metrics") is ViewWorkerStatus.EXHAUSTED
        and any(
            frame.message_type is IpcMessageType.METRIC
            for frame in observed
        ),
    )
    supervisor.close()


def _process_exists(process_id: int) -> bool:
    try:
        os.kill(process_id, 0)
    except OSError as error:
        return error.errno == errno.EPERM
    return True


@pytest.mark.skipif(
    not sys.platform.startswith("linux"),
    reason="Linux PR_SET_PDEATHSIG coverage",
)
def test_abrupt_parent_death_kills_worker(tmp_path: Path) -> None:
    pid_path = tmp_path / "worker.pid"
    ready_path = tmp_path / "worker.ready"
    completed = subprocess.run(
        (
            sys.executable,
            str(_HARNESS),
            str(_WORKER),
            str(pid_path),
            str(ready_path),
        ),
        check=False,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        env={
            **os.environ,
            "PYTHONPATH": str(Path(__file__).parents[1]),
        },
        timeout=10,
    )
    assert completed.returncode == 0
    process_id = int(pid_path.read_text(encoding="utf-8"))
    deadline = time.monotonic() + 5.0
    while _process_exists(process_id) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not _process_exists(process_id)
