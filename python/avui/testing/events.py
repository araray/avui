"""Scoped opt-in observation tap over delivered events (AVUI-TEST-044).

The tap observes at the writer's single observation point — the runtime
session's delivered-event handler, the same seam record/replay captures
through (``ApplicationRecorder.capture_input``). Because both observers
sit at that one point, a tap record is exactly what record/replay
persists: the delivered event's Schema 5.3 ``avui.event/v1`` document
under the ordinary default redaction policy.

The ring is bounded (default 4096 records); overflow evicts the oldest
record and is counted visibly on :attr:`EventTap.overflow_count` — silent
drop is a defect. With no tap open nothing is wrapped, so the runtime's
behavior is untouched; with a tap open the wrapper only records and always
delegates, so behavior is unchanged there too.
"""

from __future__ import annotations

from collections import deque
from types import TracebackType
from typing import TYPE_CHECKING, Any, cast

from avui.data.redaction import Redactor
from avui.errors import ArgumentError, LifecycleError
from avui.runtime.event import Event

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .harness import HeadlessHarness

DEFAULT_TAP_CAPACITY = 4096


class EventTap:
    """A bounded, redacting ring of delivered-event records."""

    def __init__(self, capacity: int = DEFAULT_TAP_CAPACITY) -> None:
        if type(capacity) is not int or capacity < 1:
            raise ArgumentError(
                "observation tap capacity must be a positive integer",
                parameter="capacity",
                source="avui.testing.EventTap",
            )
        self._capacity = capacity
        self._records: deque[dict[str, Any]] = deque(maxlen=capacity)
        self._overflow_count = 0
        self._observed_count = 0
        self._redactor = Redactor()
        self._attached: tuple[Any, Any] | None = None

    @property
    def capacity(self) -> int:
        return self._capacity

    @property
    def open(self) -> bool:
        """True while the tap observes delivered events."""

        return self._attached is not None

    @property
    def events(self) -> tuple[dict[str, Any], ...]:
        """Captured event records, oldest first (redacted Schema 5.3 docs)."""

        return tuple(self._records)

    @property
    def observed_count(self) -> int:
        """Total delivered events seen, including those evicted by the ring."""

        return self._observed_count

    @property
    def overflow_count(self) -> int:
        """Records evicted from the ring because it was full."""

        return self._overflow_count

    def to_json(self) -> dict[str, Any]:
        """Visible tap census: capacity, captured, observed, and overflow."""

        return {
            "capacity": self._capacity,
            "captured": len(self._records),
            "observed": self._observed_count,
            "overflow": self._overflow_count,
        }

    def observe(self, event: Event) -> None:
        """Record one delivered event; eviction is counted, never silent."""

        self._observed_count += 1
        if len(self._records) == self._capacity:
            self._overflow_count += 1
            self._records.popleft()
        self._records.append(
            cast("dict[str, Any]", self._redactor.redact(event.to_json()))
        )

    def _attach(self, session: Any, previous: Any) -> None:
        self._attached = (session, previous)

        def tap_handler(event: Event) -> None:
            self.observe(event)
            if previous is not None:
                previous(event)

        wrapped: Any = tap_handler
        wrapped.__wrapped_tap__ = self
        session.set_event_handler(tap_handler)

    def close(self) -> None:
        """Detach the tap, restoring the exact handler it wrapped.

        Idempotent; when the session has since closed or a newer
        observer replaced the wrapper, the handler is left untouched.
        """

        attached = self._attached
        if attached is None:
            return
        self._attached = None
        session, previous = attached
        current = getattr(session, "_event_handler", None)
        if current is None or not getattr(current, "__wrapped_tap__", None):
            return
        session.set_event_handler(previous)

    def __enter__(self) -> EventTap:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        del exc_type, exc_value, traceback
        self.close()


def observe_events(
    harness: HeadlessHarness, capacity: int = DEFAULT_TAP_CAPACITY
) -> EventTap:
    """Open a scoped observation tap on a started harness.

    The tap wraps the runtime session's delivered-event handler — the
    writer's single observation point — and must close (``tap.close()`` or
    the context-manager form) before the harness stops. Opening requires a
    started harness; opening on an unstarted one raises the typed
    ``testing.harness_not_started`` record.
    """

    owners = getattr(harness.application, "_owners", None)
    session = getattr(owners, "session", None) if owners is not None else None
    if session is None:
        raise LifecycleError(
            "observation tap requires a started headless harness",
            code="testing.harness_not_started",
            context={"application_id": harness.application.id},
            remediation=(
                "Start the harness (or enter its async context) before "
                "opening the observation tap."
            ),
        )
    tap = EventTap(capacity)
    tap._attach(session, session._event_handler)
    return tap


__all__ = [
    "DEFAULT_TAP_CAPACITY",
    "EventTap",
    "observe_events",
]
