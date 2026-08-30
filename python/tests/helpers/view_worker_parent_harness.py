"""Abrupt parent used to prove worker parent-death enforcement."""

from __future__ import annotations

import os
from pathlib import Path
import sys
import time

from avui.runtime import (
    RuntimeQueue,
    ViewWorkerConfig,
    ViewWorkerProcessOptions,
    ViewWorkerTransportCallbacks,
    make_posix_view_worker_spawner,
)


def main() -> int:
    helper = Path(sys.argv[1])
    pid_path = Path(sys.argv[2])
    ready_path = Path(sys.argv[3])
    spawner = make_posix_view_worker_spawner(
        RuntimeQueue(), ViewWorkerProcessOptions()
    )
    transport = spawner(
        ViewWorkerConfig(
            "metrics",
            "view:metrics",
            (sys.executable, str(helper), "linger", str(ready_path)),
            "sha256:theme",
            env={"PYTHONPATH": str(helper.parents[2])},
        ),
        ViewWorkerTransportCallbacks(lambda _frame: None, lambda _error: None, lambda _exit: None),
    )
    pid_path.write_text(str(transport.pid), encoding="utf-8")
    deadline = time.monotonic() + 5.0
    while not ready_path.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    if not ready_path.exists():
        return 4
    os._exit(0)


if __name__ == "__main__":
    raise SystemExit(main())
