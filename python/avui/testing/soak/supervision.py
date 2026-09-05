"""Deadline supervision that cannot be starved by the supervised loop.

The soak supervisor historically shared the writer event loop it
supervised. When the writer loop saturated (the exact failure the
deadline exists to detect), every resumption on that loop was starved
with it, so ``deadline_exceeded`` could never fire and a broken run
stalled until an external kill. :class:`DeadlineWatchdog` watches the
same monotonic deadline from an independent daemon thread, so it
observes the deadline no matter what the supervised loop is doing.

On expiry the watchdog performs only actions that are safe from a
foreign thread and that take effect without a live loop turn: it
records the deadline event through the injected callback and requests
an application stop through the injected stop hook (which posts to the
bounded lifecycle queue and is processed when the loop next runs).
"""

from __future__ import annotations

import threading
from collections.abc import Callable

MONOTONIC = Callable[[], float]

DEFAULT_POLL_INTERVAL_S = 0.05


class DeadlineWatchdog:
    """Watch one monotonic deadline from an independent daemon thread."""

    def __init__(
        self,
        *,
        monotonic: MONOTONIC,
        poll_interval_s: float = DEFAULT_POLL_INTERVAL_S,
    ) -> None:
        if not callable(monotonic):
            raise TypeError("watchdog monotonic source must be callable")
        if type(poll_interval_s) is not int and type(poll_interval_s) is not float:
            raise TypeError("watchdog poll interval must be a number")
        if not 0.001 <= float(poll_interval_s) <= 60.0:
            raise ValueError("watchdog poll interval is outside its declared range")
        self._monotonic = monotonic
        self._poll_interval_s = float(poll_interval_s)
        self._stop = threading.Event()
        self._fired = threading.Event()
        self._thread: threading.Thread | None = None
        self._on_exceeded: Callable[[], None] | None = None
        self._hook_error: str | None = None

    @property
    def fired(self) -> bool:
        """Whether the deadline has been observed as exceeded."""

        return self._fired.is_set()

    @property
    def hook_error(self) -> str | None:
        """Bounded description of a deadline-hook failure, if one occurred."""

        return self._hook_error

    def start(self, deadline: float, *, on_exceeded: Callable[[], None]) -> None:
        """Start watching ``deadline``; call ``on_exceeded`` once on expiry."""

        if self._thread is not None:
            raise RuntimeError("watchdog has already been started")
        if not callable(on_exceeded):
            raise TypeError("watchdog deadline hook must be callable")
        if type(deadline) is not int and type(deadline) is not float:
            raise TypeError("watchdog deadline must be a number")
        self._on_exceeded = on_exceeded
        self._thread = threading.Thread(
            target=self._watch,
            args=(float(deadline),),
            name="avui-soak:deadline-watchdog",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        """Stop the watchdog and join its thread; idempotent."""

        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=5.0)
        self._thread = None

    def _watch(self, deadline: float) -> None:
        while not self._stop.wait(self._poll_interval_s):
            if self._monotonic() < deadline:
                continue
            if self._fired.is_set():
                return
            self._fired.set()
            hook = self._on_exceeded
            self._on_exceeded = None
            if hook is None:
                return
            try:
                hook()
            except Exception as error:  # noqa: BLE001 - recorded, never hidden
                # Ordinary hook failures are recorded honestly;
                # process-fatal BaseException classes still propagate
                # untouched from this daemon thread.
                self._hook_error = f"{type(error).__name__}: {error}"[:256]
            return


__all__ = ["DEFAULT_POLL_INTERVAL_S", "DeadlineWatchdog"]
