"""Closed, validated configuration for the local fault-injection harness.

Every scenario is bounded by declared iteration counts and a per-scenario
wall-clock budget. The ``bounded`` mode is the local acceptance profile; the
``extended`` mode multiplies the declared iterations for long local evidence
runs. Neither mode is a CI job: the harness runs only when invoked
explicitly.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Mapping

from avui.errors import ArgumentError

MODES = ("bounded", "extended")

_MIN_FLOOD_MESSAGES = 100
_MAX_FLOOD_MESSAGES = 2_000_000
_MIN_METRIC_RECORDS = 100
_MAX_METRIC_RECORDS = 2_000_000
_MIN_METRIC_SERIES = 2
_MAX_METRIC_SERIES = 4_096
_MIN_SESSION_LOGS = 100
_MAX_SESSION_LOGS = 2_000_000
_MIN_AUDIT_RECORDS = 8
_MAX_AUDIT_RECORDS = 100_000
_MIN_CYCLES = 1
_MAX_CYCLES = 100_000
_MIN_HOOK_TARGETS = 2
_MAX_HOOK_TARGETS = 512
_MIN_CPU_TASKS = 2
_MAX_CPU_TASKS = 256
_MIN_ALLOCATION_BLOCKS = 1
_MAX_ALLOCATION_BLOCKS = 4_096
_MIN_BUDGET_S = 1.0
_MAX_BUDGET_S = 86_400.0
_MIN_RSS_CEILING_MIB = 64.0
_MAX_RSS_CEILING_MIB = 8192.0


def _real(name: str, value: Any, minimum: float, maximum: float) -> float:
    if type(value) not in (int, float) or isinstance(value, bool):
        raise ArgumentError(
            f"fault config {name} must be a number",
            parameter=name,
            source="avui.testing.faults.FaultConfig",
            context={"actual_type": type(value).__name__},
        )
    number = float(value)
    if not minimum <= number <= maximum:
        raise ArgumentError(
            f"fault config {name} is outside its declared range",
            parameter=name,
            source="avui.testing.faults.FaultConfig",
            context={"minimum": minimum, "maximum": maximum},
        )
    return number


def _integer(name: str, value: Any, minimum: int, maximum: int) -> int:
    if type(value) is not int:
        raise ArgumentError(
            f"fault config {name} must be an integer",
            parameter=name,
            source="avui.testing.faults.FaultConfig",
            context={"actual_type": type(value).__name__},
        )
    if not minimum <= value <= maximum:
        raise ArgumentError(
            f"fault config {name} is outside its declared range",
            parameter=name,
            source="avui.testing.faults.FaultConfig",
            context={"minimum": minimum, "maximum": maximum},
        )
    return value


@dataclass(frozen=True, slots=True)
class FaultConfig:
    """The complete declared configuration of one fault-injection suite.

    The bounded defaults keep the whole suite well under a minute of wall
    clock on a developer machine while still crossing every declared fault
    class at least once. The extended mode multiplies the iteration counts
    for long local evidence runs; per-scenario budgets and the resource
    thresholds stay identical so evidence remains comparable.
    """

    mode: str = "bounded"
    event_flood_messages: int = 2_000
    metric_flood_records: int = 4_000
    metric_series_count: int = 64
    session_flood_logs: int = 2_000
    audit_flood_records: int = 300
    provider_churn_cycles: int = 10
    process_churn_cycles: int = 15
    thread_churn_cycles: int = 50
    startup_shutdown_cycles: int = 20
    cpu_overflow_tasks: int = 8
    hook_targets: int = 16
    allocation_pressure_blocks: int = 12
    allocation_block_mib: int = 8
    scenario_budget_s: float = 60.0
    shutdown_ceiling_ms: float = 2_000.0
    input_p95_ms: float = 250.0
    rss_ceiling_mib: float = 512.0
    fd_growth_max: int = 16
    thread_growth_max: int = 8
    task_growth_max: int = 64
    child_zombies_max: int = 0

    def __post_init__(self) -> None:
        source = "avui.testing.faults.FaultConfig"
        if self.mode not in MODES:
            raise ArgumentError(
                "fault mode must be bounded or extended",
                parameter="mode",
                source=source,
                context={"actual": self.mode, "allowed": list(MODES)},
            )
        _integer(
            "event_flood_messages",
            self.event_flood_messages,
            _MIN_FLOOD_MESSAGES,
            _MAX_FLOOD_MESSAGES,
        )
        _integer(
            "metric_flood_records",
            self.metric_flood_records,
            _MIN_METRIC_RECORDS,
            _MAX_METRIC_RECORDS,
        )
        _integer(
            "metric_series_count",
            self.metric_series_count,
            _MIN_METRIC_SERIES,
            _MAX_METRIC_SERIES,
        )
        _integer(
            "session_flood_logs",
            self.session_flood_logs,
            _MIN_SESSION_LOGS,
            _MAX_SESSION_LOGS,
        )
        _integer(
            "audit_flood_records",
            self.audit_flood_records,
            _MIN_AUDIT_RECORDS,
            _MAX_AUDIT_RECORDS,
        )
        _integer(
            "provider_churn_cycles",
            self.provider_churn_cycles,
            _MIN_CYCLES,
            _MAX_CYCLES,
        )
        _integer(
            "process_churn_cycles", self.process_churn_cycles, _MIN_CYCLES, _MAX_CYCLES
        )
        _integer(
            "thread_churn_cycles", self.thread_churn_cycles, _MIN_CYCLES, _MAX_CYCLES
        )
        _integer(
            "startup_shutdown_cycles",
            self.startup_shutdown_cycles,
            _MIN_CYCLES,
            _MAX_CYCLES,
        )
        _integer(
            "cpu_overflow_tasks",
            self.cpu_overflow_tasks,
            _MIN_CPU_TASKS,
            _MAX_CPU_TASKS,
        )
        _integer(
            "hook_targets", self.hook_targets, _MIN_HOOK_TARGETS, _MAX_HOOK_TARGETS
        )
        _integer(
            "allocation_pressure_blocks",
            self.allocation_pressure_blocks,
            _MIN_ALLOCATION_BLOCKS,
            _MAX_ALLOCATION_BLOCKS,
        )
        _integer("allocation_block_mib", self.allocation_block_mib, 1, 256)
        _real("scenario_budget_s", self.scenario_budget_s, _MIN_BUDGET_S, _MAX_BUDGET_S)
        _real("shutdown_ceiling_ms", self.shutdown_ceiling_ms, 100.0, 60_000.0)
        _real("input_p95_ms", self.input_p95_ms, 1.0, 60_000.0)
        _real(
            "rss_ceiling_mib",
            self.rss_ceiling_mib,
            _MIN_RSS_CEILING_MIB,
            _MAX_RSS_CEILING_MIB,
        )
        _integer("fd_growth_max", self.fd_growth_max, 0, 4_096)
        _integer("thread_growth_max", self.thread_growth_max, 0, 1_024)
        _integer("task_growth_max", self.task_growth_max, 0, 4_096)
        _integer("child_zombies_max", self.child_zombies_max, 0, 1_024)

    @property
    def allocation_pressure_bytes(self) -> int:
        return self.allocation_pressure_blocks * self.allocation_block_mib * 1024 * 1024

    def with_overrides(self, overrides: Mapping[str, Any]) -> "FaultConfig":
        """Return a validated copy with the declared overrides applied."""

        if not isinstance(overrides, Mapping):
            raise ArgumentError(
                "fault config overrides must be a mapping",
                parameter="overrides",
                source="avui.testing.faults.FaultConfig.with_overrides",
                context={"actual_type": type(overrides).__name__},
            )
        allowed = set(self.__dataclass_fields__)
        unknown = sorted(set(overrides) - allowed)
        if unknown:
            raise ArgumentError(
                "fault config override is not a declared field",
                parameter="overrides",
                source="avui.testing.faults.FaultConfig.with_overrides",
                context={"unknown_fields": unknown[:16]},
            )
        return replace(self, **dict(overrides))

    def to_json(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in self.__dataclass_fields__}

    @classmethod
    def from_json(cls, value: Any) -> "FaultConfig":
        if not isinstance(value, Mapping):
            raise ArgumentError(
                "fault config document must be an object",
                parameter="config",
                source="avui.testing.faults.FaultConfig.from_json",
                context={"actual_type": type(value).__name__},
            )
        mode = value.get("mode", "bounded")
        base = cls.extended() if mode == "extended" else cls()
        return base.with_overrides(value)

    @classmethod
    def extended(cls) -> "FaultConfig":
        """The long-run local profile: same thresholds, more iterations."""

        return cls(
            mode="extended",
            event_flood_messages=20_000,
            metric_flood_records=40_000,
            metric_series_count=256,
            session_flood_logs=20_000,
            audit_flood_records=3_000,
            provider_churn_cycles=40,
            process_churn_cycles=100,
            thread_churn_cycles=500,
            startup_shutdown_cycles=150,
            cpu_overflow_tasks=32,
            hook_targets=128,
            allocation_pressure_blocks=48,
            scenario_budget_s=600.0,
        )


__all__ = ["FaultConfig"]
