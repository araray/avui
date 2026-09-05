"""The frame-stats signal of Table 14.20 (AVUI-OBS-008).

Per-frame stage durations (style, layout, paint, diff, commit) and
damaged-region sizes are retained over a bounded sliding window (default
240 frames) and projected through neutral snapshot/query APIs. The window is
deterministic under an injected clock: frame timestamps come from the session
clock and aggregates are exact bounded-window reductions, never wall-clock
rates.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from threading import Lock
from typing import Deque, Mapping

from avui.errors import ArgumentError

FRAME_STAGES: tuple[str, ...] = ("style", "layout", "paint", "diff", "commit")
DEFAULT_FRAME_WINDOW_CAPACITY = 240
MAX_FRAME_WINDOW_CAPACITY = 65536


@dataclass(frozen=True)
class FrameRecord:
    """One retained frame-stat record over the closed stage set."""

    timestamp_ms: int
    durations: dict[str, int]
    changed_cells: int
    damage_regions: int
    full_frame: bool
    duration_ms: int

    @property
    def stage_durations(self) -> dict[str, int]:
        return dict(self.durations)


def prepare_frame_durations(
    durations: Mapping[str, int] | None,
) -> dict[str, int]:
    """Validate one closed-stage duration mapping (non-negative integer ms)."""

    if durations is None:
        durations = {}
    if not isinstance(durations, Mapping):
        raise ArgumentError(
            "frame stage durations must be a mapping",
            parameter="durations",
            source="avui.observability",
        )
    supplied = set(durations)
    allowed = set(FRAME_STAGES)
    if not supplied <= allowed:
        raise ArgumentError(
            "frame stage durations must use the closed stage set",
            parameter="durations",
            source="avui.observability",
        )
    prepared: dict[str, int] = {}
    for stage in FRAME_STAGES:
        if stage not in durations:
            continue
        value = durations[stage]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ArgumentError(
                "frame stage durations must be non-negative integers",
                parameter=stage,
                source="avui.observability",
            )
        prepared[stage] = value
    return prepared


class FrameStatsWindow:
    """Bounded sliding frame-stat window with neutral snapshot aggregates."""

    __slots__ = ("_capacity", "_entries", "_lock")

    def __init__(self, capacity: int = DEFAULT_FRAME_WINDOW_CAPACITY) -> None:
        if (
            isinstance(capacity, bool)
            or not isinstance(capacity, int)
            or capacity < 1
        ):
            raise ArgumentError(
                "frame window capacity must be a positive integer",
                parameter="capacity",
                source="avui.observability",
            )
        if capacity > MAX_FRAME_WINDOW_CAPACITY:
            raise ArgumentError(
                "frame window capacity exceeds the closed maximum",
                parameter="capacity",
                source="avui.observability",
                context={"maximum": MAX_FRAME_WINDOW_CAPACITY},
            )
        self._capacity = capacity
        self._entries: Deque[FrameRecord] = deque(maxlen=capacity)
        self._lock = Lock()

    @property
    def capacity(self) -> int:
        return self._capacity

    def record(
        self,
        *,
        timestamp_ms: int,
        durations: Mapping[str, int] | None = None,
        changed_cells: int = 0,
        damage_regions: int = 0,
        full_frame: bool = False,
    ) -> int:
        """Retain one frame; return the number of older records evicted."""

        if isinstance(changed_cells, bool) or not isinstance(changed_cells, int):
            raise ArgumentError(
                "frame changed-cell count must be an integer",
                parameter="changed_cells",
                source="avui.observability",
            )
        if changed_cells < 0:
            raise ArgumentError(
                "frame changed-cell count must be non-negative",
                parameter="changed_cells",
                source="avui.observability",
            )
        if isinstance(damage_regions, bool) or not isinstance(damage_regions, int):
            raise ArgumentError(
                "frame damage-region count must be an integer",
                parameter="damage_regions",
                source="avui.observability",
            )
        if damage_regions < 0:
            raise ArgumentError(
                "frame damage-region count must be non-negative",
                parameter="damage_regions",
                source="avui.observability",
            )
        if not isinstance(full_frame, bool):
            raise ArgumentError(
                "frame full-frame flag must be a bool",
                parameter="full_frame",
                source="avui.observability",
            )
        prepared = prepare_frame_durations(durations)
        entry = FrameRecord(
            timestamp_ms=timestamp_ms,
            durations=prepared,
            changed_cells=changed_cells,
            damage_regions=damage_regions,
            full_frame=full_frame,
            duration_ms=sum(prepared[stage] for stage in FRAME_STAGES if stage in prepared),
        )
        with self._lock:
            before = len(self._entries)
            self._entries.append(entry)
            return before + 1 - len(self._entries)

    def snapshot(self) -> dict[str, object]:
        """Return the bounded window plus exact windowed aggregates."""

        with self._lock:
            entries = tuple(self._entries)
        stage_aggregates: dict[str, dict[str, int]] = {}
        for stage in FRAME_STAGES:
            values = [
                entry.durations[stage] for entry in entries if stage in entry.durations
            ]
            if not values:
                continue
            stage_aggregates[stage] = {
                "count": len(values),
                "sum": sum(values),
                "minimum": min(values),
                "maximum": max(values),
            }
        changed = [entry.changed_cells for entry in entries]
        damaged = [entry.damage_regions for entry in entries]
        document: dict[str, object] = {
            "capacity": self._capacity,
            "frames": [
                {
                    "timestampMs": entry.timestamp_ms,
                    "durations": dict(entry.durations),
                    "durationMs": entry.duration_ms,
                    "changedCells": entry.changed_cells,
                    "damageRegions": entry.damage_regions,
                    "fullFrame": entry.full_frame,
                }
                for entry in entries
            ],
            "stages": stage_aggregates,
            "framesCount": len(entries),
            "fullFrameCount": sum(1 for entry in entries if entry.full_frame),
        }
        if changed:
            document["changedCells"] = {
                "sum": sum(changed),
                "minimum": min(changed),
                "maximum": max(changed),
            }
            document["damageRegions"] = {
                "sum": sum(damaged),
                "minimum": min(damaged),
                "maximum": max(damaged),
            }
        return document

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


__all__ = [
    "DEFAULT_FRAME_WINDOW_CAPACITY",
    "FRAME_STAGES",
    "MAX_FRAME_WINDOW_CAPACITY",
    "FrameRecord",
    "FrameStatsWindow",
    "prepare_frame_durations",
]