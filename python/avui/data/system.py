"""Bounded native system snapshots for the core ``system`` provider."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import Enum
import math
import os
import sys

from .file import FileRunResult, FileSpec, run_file_read
from .parsers import ParserSpec
from .provider import (
    CoalesceMode,
    PollResult,
    Provider,
    ProviderConfig,
    ProviderMode,
)


LOADAVG_PATH = "/proc/loadavg"
MEMINFO_PATH = "/proc/meminfo"
CPU_STAT_PATH = "/proc/stat"
PROCESS_STATUS_PATH = "/proc/self/status"
NETWORK_DEV_PATH = "/proc/net/dev"
MAX_SYSTEM_FILE_BYTES = 1024 * 1024
_UINT64_MAX = (1 << 64) - 1


class SystemMetric(str, Enum):
    LOADAVG = "loadavg"
    MEMINFO = "meminfo"
    CPU = "cpu"
    MEMORY = "memory"
    PROCESS = "process"
    FILESYSTEM = "filesystem"
    NETWORK = "network"


@dataclass(frozen=True, slots=True)
class SystemSpec:
    metric: SystemMetric = SystemMetric.LOADAVG
    path: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.metric, SystemMetric):
            raise TypeError("system metric must be a SystemMetric")
        if self.metric is SystemMetric.FILESYSTEM:
            selected = os.path.abspath(os.sep if self.path is None else self.path)
            try:
                encoded = selected.encode("utf-8", errors="strict")
            except UnicodeEncodeError as error:
                raise ValueError(
                    "filesystem metric path must be valid Unicode"
                ) from error
            if not selected or "\0" in selected or len(encoded) > 4096:
                raise ValueError(
                    "filesystem metric path must be non-empty and at most 4096 UTF-8 bytes"
                )
            object.__setattr__(self, "path", selected)
        elif self.path is not None:
            raise ValueError("system metric path is valid only for filesystem")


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


def _raw_spec(path: str, max_bytes: int = MAX_SYSTEM_FILE_BYTES) -> FileSpec:
    return FileSpec(
        path,
        max_bytes=max_bytes,
        parser=ParserSpec("raw"),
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


def _raw_lines(poll: PollResult, source: str) -> list[str]:
    if not isinstance(poll.value, list):
        raise ValueError(f"malformed {source} record list")
    lines: list[str] = []
    for record in poll.value:
        if (
            type(record) is not dict
            or set(record) != {"line"}
            or type(record["line"]) is not str
        ):
            raise ValueError(f"malformed {source} record")
        lines.append(record["line"])
    return lines


def _bounded_uint(value: int, name: str) -> int:
    if type(value) is not int or not 0 <= value <= _UINT64_MAX:
        raise ValueError(f"invalid {name}")
    return value


def _checked_add(*values: int) -> int:
    return _bounded_uint(sum(values), "counter sum")


def _checked_scale(value: int, scale: int, name: str) -> int:
    return _bounded_uint(value * scale, name)


def _metadata(metric: SystemMetric, **facts: object) -> dict[str, object]:
    return {"metric": metric.value, **facts}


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


def _collect_linux_cpu(read_file: SystemFileRead) -> PollResult:
    metric = SystemMetric.CPU
    poll = _read_result(metric, _raw_spec(CPU_STAT_PATH, 64 * 1024), read_file)
    if not poll.ok:
        return poll
    try:
        lines = _raw_lines(poll, CPU_STAT_PATH)
        aggregate = next(line for line in lines if line.startswith("cpu "))
        fields = aggregate.split()
        if len(fields) < 9 or fields[0] != "cpu":
            raise ValueError("invalid aggregate")
        counters = [_decimal(field, "CPU counter") for field in fields[1:9]]
        user_ticks = _checked_add(counters[0], counters[1])
        system_ticks = _checked_add(counters[2], counters[5], counters[6])
        idle_ticks = _checked_add(counters[3], counters[4])
        other_ticks = counters[7]
        total_ticks = _checked_add(
            user_ticks, system_ticks, idle_ticks, other_ticks
        )
        logical_count = sum(
            1
            for line in lines
            if line.startswith("cpu")
            and len(line) > 3
            and line.split(maxsplit=1)[0][3:].isdecimal()
        )
        tick_hz = os.sysconf("SC_CLK_TCK")
        if type(tick_hz) is not int or tick_hz <= 0 or logical_count <= 0:
            raise ValueError("invalid CPU topology")
        value = {
            "logical_count": logical_count,
            "tick_hz": tick_hz,
            "user_ticks": user_ticks,
            "system_ticks": system_ticks,
            "idle_ticks": idle_ticks,
            "other_ticks": other_ticks,
            "total_ticks": total_ticks,
        }
    except (OSError, StopIteration, ValueError):
        return _failure(metric, f"system: malformed {CPU_STAT_PATH}")
    return PollResult(
        value=value,
        metadata=_metadata(metric, bytes=poll.metadata.get("bytes", 0)),
    )


def _meminfo_values(records: object) -> dict[str, int]:
    if not isinstance(records, list):
        raise ValueError("invalid meminfo records")
    values: dict[str, int] = {}
    for record in records:
        if type(record) is not dict or "_error" in record:
            continue
        name = record.get("name")
        value = record.get("value")
        unit = record.get("unit", "")
        if type(name) is not str or type(value) is not int or value < 0:
            raise ValueError("invalid meminfo record")
        scale = 1024 if unit == "kB" else 1 if unit == "" else 0
        if scale == 0:
            continue
        values[name] = _checked_scale(value, scale, name)
    return values


def _collect_linux_memory(read_file: SystemFileRead) -> PollResult:
    metric = SystemMetric.MEMORY
    poll = _read_result(metric, _meminfo_spec(), read_file)
    if not poll.ok:
        return poll
    try:
        values = _meminfo_values(poll.value)
        total = values["MemTotal"]
        free = values["MemFree"]
        available = values.get(
            "MemAvailable",
            _checked_add(
                free,
                values.get("Buffers", 0),
                values.get("Cached", 0),
            ),
        )
        if available > total:
            raise ValueError("available exceeds total")
        cached = _checked_add(
            values.get("Cached", 0), values.get("SReclaimable", 0)
        )
        value = {
            "total_bytes": total,
            "available_bytes": available,
            "used_bytes": total - available,
            "free_bytes": free,
            "cached_bytes": cached,
            "swap_total_bytes": values.get("SwapTotal", 0),
            "swap_free_bytes": values.get("SwapFree", 0),
        }
    except (KeyError, ValueError):
        return _failure(metric, "system: malformed /proc/meminfo snapshot")
    return PollResult(
        value=value,
        malformed=poll.malformed,
        degraded=poll.degraded,
        error=poll.error,
        metadata=_metadata(metric, bytes=poll.metadata.get("bytes", 0)),
    )


def _status_kib(lines: list[str], name: str) -> int:
    prefix = f"{name}:"
    line = next(line for line in lines if line.startswith(prefix))
    fields = line[len(prefix) :].split()
    if len(fields) != 2 or fields[1] != "kB":
        raise ValueError(f"invalid {name}")
    return _checked_scale(_decimal(fields[0], name), 1024, name)


def _status_uint(lines: list[str], name: str) -> int:
    prefix = f"{name}:"
    line = next(line for line in lines if line.startswith(prefix))
    fields = line[len(prefix) :].split()
    if len(fields) != 1:
        raise ValueError(f"invalid {name}")
    return _decimal(fields[0], name)


def _collect_linux_process(read_file: SystemFileRead) -> PollResult:
    metric = SystemMetric.PROCESS
    poll = _read_result(metric, _raw_spec(PROCESS_STATUS_PATH), read_file)
    if not poll.ok:
        return poll
    try:
        import resource

        lines = _raw_lines(poll, PROCESS_STATUS_PATH)
        usage = resource.getrusage(resource.RUSAGE_SELF)
        user_cpu_ms = _bounded_uint(round(usage.ru_utime * 1000), "user CPU")
        system_cpu_ms = _bounded_uint(round(usage.ru_stime * 1000), "system CPU")
        value = {
            "pid": os.getpid(),
            "parent_pid": os.getppid(),
            "resident_bytes": _status_kib(lines, "VmRSS"),
            "virtual_bytes": _status_kib(lines, "VmSize"),
            "thread_count": _status_uint(lines, "Threads"),
            "user_cpu_ms": user_cpu_ms,
            "system_cpu_ms": system_cpu_ms,
        }
    except (ImportError, OSError, StopIteration, ValueError):
        return _failure(metric, f"system: malformed {PROCESS_STATUS_PATH}")
    return PollResult(
        value=value,
        metadata=_metadata(metric, bytes=poll.metadata.get("bytes", 0)),
    )


def _collect_filesystem(spec: SystemSpec) -> PollResult:
    metric = SystemMetric.FILESYSTEM
    assert spec.path is not None
    try:
        facts = os.statvfs(spec.path)
        scale = facts.f_frsize or facts.f_bsize
        total = _checked_scale(facts.f_blocks, scale, "filesystem total")
        free = _checked_scale(facts.f_bfree, scale, "filesystem free")
        available = _checked_scale(
            facts.f_bavail, scale, "filesystem available"
        )
        if free > total or available > total:
            raise ValueError("filesystem counters exceed total")
        readonly_flag = getattr(os, "ST_RDONLY", 1)
        value = {
            "path": spec.path,
            "total_bytes": total,
            "used_bytes": total - free,
            "free_bytes": free,
            "available_bytes": available,
            "readonly": bool(facts.f_flag & readonly_flag),
        }
    except (OSError, ValueError):
        return _failure(metric, "system: filesystem counter query failed")
    return PollResult(value=value, metadata=_metadata(metric, path=spec.path))


def _collect_linux_network(read_file: SystemFileRead) -> PollResult:
    metric = SystemMetric.NETWORK
    poll = _read_result(metric, _raw_spec(NETWORK_DEV_PATH), read_file)
    if not poll.ok:
        return poll
    try:
        lines = _raw_lines(poll, NETWORK_DEV_PATH)
        interfaces: list[dict[str, object]] = []
        total_rx = 0
        total_tx = 0
        for line in lines[2:]:
            if ":" not in line:
                raise ValueError("missing interface separator")
            name, fields_text = line.split(":", 1)
            name = name.strip()
            fields = fields_text.split()
            if not name or len(name.encode("utf-8")) > 256 or len(fields) < 16:
                raise ValueError("invalid interface row")
            rx_bytes = _decimal(fields[0], "network receive bytes")
            tx_bytes = _decimal(fields[8], "network transmit bytes")
            total_rx = _checked_add(total_rx, rx_bytes)
            total_tx = _checked_add(total_tx, tx_bytes)
            interfaces.append(
                {"name": name, "rx_bytes": rx_bytes, "tx_bytes": tx_bytes}
            )
            if len(interfaces) > 1024:
                raise ValueError("too many interfaces")
        if not interfaces:
            raise ValueError("no interfaces")
        value = {
            "interface_count": len(interfaces),
            "rx_bytes": total_rx,
            "tx_bytes": total_tx,
            "interfaces": interfaces,
        }
    except (UnicodeEncodeError, ValueError):
        return _failure(metric, f"system: malformed {NETWORK_DEV_PATH}")
    return PollResult(
        value=value,
        metadata=_metadata(metric, bytes=poll.metadata.get("bytes", 0)),
    )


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
    if spec.metric is SystemMetric.FILESYSTEM:
        return _collect_filesystem(spec)
    if sys.platform != "linux":
        return _failure(
            spec.metric,
            f"system: {spec.metric.value} counters are unavailable on this platform",
        )
    if spec.metric is SystemMetric.CPU:
        return _collect_linux_cpu(read_file)
    if spec.metric is SystemMetric.MEMORY:
        return _collect_linux_memory(read_file)
    if spec.metric is SystemMetric.PROCESS:
        return _collect_linux_process(read_file)
    if spec.metric is SystemMetric.NETWORK:
        return _collect_linux_network(read_file)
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
    """Pull/replace access to bounded native system snapshots."""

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
    "CPU_STAT_PATH",
    "LOADAVG_PATH",
    "MAX_SYSTEM_FILE_BYTES",
    "MEMINFO_PATH",
    "NETWORK_DEV_PATH",
    "PROCESS_STATUS_PATH",
    "SystemFileRead",
    "SystemMetric",
    "SystemProvider",
    "SystemSpec",
    "collect_system_metric",
]
