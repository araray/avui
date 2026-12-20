"""Bounded writer pump for tests waiting on real worker or filesystem I/O."""

from collections.abc import Callable
import time

from avui.runtime import RuntimeQueue


def drain_until(
    queue: RuntimeQueue, complete: Callable[[], bool], timeout: float = 15.0
) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        processed = queue.drain(4096)
        if complete():
            return True
        if not processed:
            time.sleep(0.001)
    queue.drain(4096)
    return complete()
