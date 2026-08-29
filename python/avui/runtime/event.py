"""Immutable normalized events suitable for scripted headless input."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from enum import Enum
import json
from typing import Any, Callable

from .clock import Clock


class EventPhase(str, Enum):
    CAPTURE = "capture"
    TARGET = "target"
    BUBBLE = "bubble"
    DIRECT = "direct"


@dataclass(frozen=True, slots=True)
class Event:
    """Schema 5.3's backend-neutral event envelope (AVUI-EVT-001/002)."""

    SCHEMA = "avui.event/v1"

    type: str
    seq: int = 0
    ts_ms: int = 0
    source: str = ""
    target: str | None = None
    payload: Any = None
    modifiers: tuple[str, ...] = ()
    phase: EventPhase = EventPhase.TARGET
    handled: bool = False
    default_prevented: bool = False
    trace_id: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.phase, EventPhase):
            raise ValueError("event phase must be an EventPhase")
        if not self.type:
            raise ValueError("event type must not be empty")
        if self.seq < 0 or self.ts_ms < 0:
            raise ValueError("event seq and ts_ms must be non-negative")
        allowed = {"shift", "ctrl", "alt", "meta"}
        normalized = tuple(sorted(set(self.modifiers)))
        if any(modifier not in allowed for modifier in normalized):
            raise ValueError("unknown event modifier")
        object.__setattr__(self, "modifiers", normalized)
        if self.target is not None and not self.target.startswith("avui://"):
            raise ValueError("event target must be an avui:// address or null")
        try:
            json.dumps(self.payload, allow_nan=False)
        except (TypeError, ValueError) as error:
            raise ValueError("event payload must be JSON-serializable") from error

    def to_json(self) -> dict[str, Any]:
        return {
            "$schema": self.SCHEMA,
            "type": self.type,
            "seq": self.seq,
            "ts_ms": self.ts_ms,
            "source": self.source,
            "target": self.target,
            "payload": deepcopy(self.payload),
            "modifiers": list(self.modifiers),
            "phase": self.phase.value,
            "handled": self.handled,
            "default_prevented": self.default_prevented,
            "trace_id": self.trace_id,
        }


class EventEmitter:
    """Stamp events in one application sequence and monotonic time domain."""

    def __init__(
        self,
        seq_source: Callable[[], int],
        clock: Clock,
        source: str,
    ) -> None:
        if not callable(seq_source):
            raise TypeError("event sequence source must be callable")
        if not isinstance(source, str) or not source:
            raise ValueError("event emitter source must be non-empty")
        self._seq_source = seq_source
        self._clock = clock
        self._source = source

    @property
    def source(self) -> str:
        return self._source

    def emit(
        self,
        event_type: str,
        payload: Any = None,
        target: str | None = None,
        phase: EventPhase = EventPhase.TARGET,
        modifiers: tuple[str, ...] = (),
        *,
        trace_id: str = "",
    ) -> Event:
        seq = self._seq_source()
        if type(seq) is not int or seq < 0:
            raise ValueError("event sequence source must return a non-negative int")
        now_ms = self._clock.now_ms
        if type(now_ms) is not int or now_ms < 0:
            raise ValueError("event clock must return non-negative integer milliseconds")
        return Event(
            type=event_type,
            seq=seq,
            ts_ms=now_ms,
            source=self._source,
            target=target,
            payload=deepcopy(payload),
            modifiers=modifiers,
            phase=phase,
            trace_id=trace_id,
        )
