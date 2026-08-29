"""Immutable normalized events suitable for scripted headless input."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from enum import Enum
import json
from typing import Any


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
