"""Closed native system metrics over the Linux procfs contract."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import Enum
import math
import sys

from .file import FileRunResult, FileSpec, run_file_read
from .parsers import ParserSpec
from .provider import (
    CoalesceMode,
    PollResult,
    Provider,
    ProviderConfig,
    ProviderError,
    ProviderMode,
    ProviderState,
)


LOADAVG_PATH = "/proc/loadavg"
MEMINFO_PATH = "/proc/meminfo"
MAX_SYSTEM_FILE_BYTES = 1024 * 1024


class SystemMetric(str, Enum):
    LOADAVG = "loadavg"
    MEMINFO = "meminfo"


@dataclass(frozen=True, slots=True)
class SystemSpec:
    metric: SystemMetric = SystemMetric.LOADAVG

    def __post_init__(self) -> None:
        if not isinstance(self.metric, SystemMetric):
            raise TypeError("system metric must be a SystemMetric")


SystemFileRead = Callable[[FileSpec], FileRunResult]


def _loadavg_spec() -> FileSpec:
    return FileSpec(
        LOADAVG_PATH,
        max_bytes=4096,
        parser=ParserSpec(
            "columns",
            {
                "names": ["load1", "load5", "load15", "run", "last_pid"],
                "maxsplit": 4,
            },
        ),
        errors="strict",
    )


def _meminfo_spec() -> FileSpec:
    return FileSpec(
        MEMINFO_PATH,
        max_bytes=MAX_SYSTEM_FILE_BYTES,
        parser=ParserSpec("proc", {"format": "meminfo"}),
        errors="strict",
    )


def _failure(metric: SystemMetric, message: str) -> PollResult:
    result = PollResult.failure(message)
    result.metadata["metric"] = metric.value
    return result


def _read_result(
    metric: SystemMetric,
    spec: FileSpec,
    read_file: SystemFileRead,
) -> PollResult:
    try:
        result = read_file(spec)
    except BaseException:
        return _failure(metric, f"system: {metric.value} reader failed: internal")
    if not isinstance(result, FileRunResult) or result.poll is None:
        return _failure(
            metric,
            f"system: {metric.value} reader returned an invalid result",
        )
    poll = result.poll
    if not poll.ok:
        return _failure(
            metric,
            f"system: cannot read {spec.path}: {poll.error or 'unknown failure'}",
        )
    return poll


def _decimal(value: object, name: str) -> int:
    if not isinstance(value, str) or not value.isascii() or not value.isdecimal():
        raise ValueError(f"invalid {name}")
    return int(value)


def _load(value: object, name: str) -> float:
    if not isinstance(value, str):
        raise ValueError(f"invalid {name}")
    selected = float(value)
    if not math.isfinite(selected) or selected < 0.0:
        raise ValueError(f"invalid {name}")
    return selected


def collect_system_metric(
    spec: SystemSpec,
    *,
    read_file: SystemFileRead = run_file_read,
) -> PollResult:
    """Collect one bounded system snapshot through the total parser path."""

    if not isinstance(spec, SystemSpec):
        raise TypeError("system collection requires a SystemSpec")
    if not callable(read_file):
        raise TypeError("system file reader must be callable")
    if sys.platform != "linux":
        return _failure(
            spec.metric,
            "system provider is unavailable on this platform",
        )
    if spec.metric is SystemMetric.MEMINFO:
        poll = _read_result(spec.metric, _meminfo_spec(), read_file)
        if not poll.ok:
            return poll
        if not isinstance(poll.value, list) or not all(
            isinstance(record, dict) for record in poll.value
        ):
            return _failure(
                spec.metric,
                "system: malformed /proc/meminfo parser result",
            )
        metadata = {
            "metric": spec.metric.value,
            "bytes": poll.metadata.get("bytes", 0),
            "records": len(poll.value),
        }
        return PollResult(
            value=poll.value,
            malformed=poll.malformed,
            degraded=poll.degraded,
            error=poll.error,
            metadata=metadata,
        )

    poll = _read_result(spec.metric, _loadavg_spec(), read_file)
    if not poll.ok:
        return poll
    try:
        if (
            not isinstance(poll.value, list)
            or len(poll.value) != 1
            or not isinstance(poll.value[0], dict)
        ):
            raise ValueError("invalid record count")
        record = poll.value[0]
        run = record.get("run")
        if not isinstance(run, str) or run.count("/") != 1:
            raise ValueError("invalid runnable field")
        runnable_text, threads_text = run.split("/", 1)
        runnable = _decimal(runnable_text, "runnable")
        threads = _decimal(threads_text, "threads")
        if runnable > threads:
            raise ValueError("runnable exceeds threads")
        value = {
            "load1": _load(record.get("load1"), "load1"),
            "load5": _load(record.get("load5"), "load5"),
            "load15": _load(record.get("load15"), "load15"),
            "runnable": runnable,
            "threads": threads,
            "last_pid": _decimal(record.get("last_pid"), "last_pid"),
        }
    except (OverflowError, ValueError):
        return _failure(spec.metric, "system: malformed /proc/loadavg")
    return PollResult(
        value=value,
        metadata={
            "metric": spec.metric.value,
            "bytes": poll.metadata.get("bytes", 0),
        },
    )


class SystemProvider(Provider):
    """Pull/replace access to the closed native Linux system metrics."""

    def __init__(
        self,
        config: ProviderConfig,
        spec: SystemSpec = SystemSpec(),
        *,
        read_file: SystemFileRead = run_file_read,
    ) -> None:
        if not isinstance(spec, SystemSpec):
            raise TypeError("system provider requires a SystemSpec")
        if not callable(read_file):
            raise TypeError("system provider file reader must be callable")
        if sys.platform != "linux":
            raise ProviderError(
                ProviderState.CREATED,
                "configure system provider on an unsupported platform",
                config.id,
            )
        super().__init__(
            replace(
                config,
                mode=ProviderMode.PULL,
                coalesce=CoalesceMode.LATEST_VALUE,
                default_merge="replace",
            )
        )
        self._spec = spec
        self._read_file = read_file

    @property
    def system_spec(self) -> SystemSpec:
        return self._spec

    def poll(self) -> PollResult:
        return collect_system_metric(self._spec, read_file=self._read_file)


__all__ = [
    "LOADAVG_PATH",
    "MAX_SYSTEM_FILE_BYTES",
    "MEMINFO_PATH",
    "SystemFileRead",
    "SystemMetric",
    "SystemProvider",
    "SystemSpec",
    "collect_system_metric",
]
