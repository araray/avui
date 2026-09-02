"""Native closed system-metric provider tests."""

from __future__ import annotations

from collections.abc import Callable
import os
import sys

import pytest

from avui import ArgumentError
from avui.data import (
    FileRunResult,
    FileSpec,
    PollResult,
    ProviderConfig,
    ProviderError,
    ProviderManager,
    ProviderMode,
    ProviderRegistry,
    ProviderState,
    RetryConfig,
    Sample,
    SystemMetric,
    SystemProvider,
    SystemSpec,
    collect_system_metric,
    register_native_providers,
)
from avui.data import system as system_module
from avui.runtime import Application, VirtualClock


pytestmark = pytest.mark.skipif(
    sys.platform != "linux", reason="the closed native system surface is Linux procfs"
)


def _read_result(
    value: object,
    *,
    malformed: int = 0,
    degraded: bool = False,
    error: str = "",
    bytes_read: int = 64,
) -> FileRunResult:
    return FileRunResult(
        PollResult(
            value=value,
            malformed=malformed,
            degraded=degraded,
            error=error,
            metadata={"bytes": bytes_read},
        )
    )


def _loadavg_record() -> list[dict[str, str]]:
    return [
        {
            "load1": "0.25",
            "load5": "1.50",
            "load15": "2.75",
            "run": "3/42",
            "last_pid": "991",
        }
    ]


def _raw_records(*lines: str) -> list[dict[str, str]]:
    return [{"line": line} for line in lines]


def test_system_declarations_are_closed_and_typed() -> None:
    assert SystemSpec().metric is SystemMetric.CPU
    with pytest.raises(TypeError, match="SystemMetric"):
        SystemSpec("loadavg")  # type: ignore[arg-type]
    assert SystemSpec(SystemMetric.FILESYSTEM).path == os.path.abspath(os.sep)
    with pytest.raises(ValueError, match="only for filesystem"):
        SystemSpec(SystemMetric.CPU, "/")
    with pytest.raises(TypeError, match="SystemSpec"):
        SystemProvider(ProviderConfig("bad"), object())  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="callable"):
        collect_system_metric(SystemSpec(), read_file=None)  # type: ignore[arg-type]

    provider = SystemProvider(
        ProviderConfig("system"),
        SystemSpec(SystemMetric.LOADAVG),
        read_file=lambda _spec: _read_result(_loadavg_record()),
    )
    assert provider.mode is ProviderMode.PULL
    assert provider.config.default_merge == "replace"
    assert provider.system_spec == SystemSpec(SystemMetric.LOADAVG)


def test_system_public_argument_failures_are_structured_and_paths_match_native() -> None:
    with pytest.raises(ArgumentError) as metric:
        SystemSpec("cpu")  # type: ignore[arg-type]
    assert metric.value.context == {
        "parameter": "metric",
        "source": "avui.data.SystemSpec",
    }

    with pytest.raises(ArgumentError) as path:
        SystemSpec(SystemMetric.FILESYSTEM, object())  # type: ignore[arg-type]
    assert path.value.context == {
        "maximum_utf8_bytes": 4096,
        "parameter": "path",
        "source": "avui.data.SystemSpec",
    }
    assert SystemSpec(SystemMetric.FILESYSTEM, "relative-volume").path == (
        "relative-volume"
    )

    with pytest.raises(ArgumentError) as collection:
        collect_system_metric(object())  # type: ignore[arg-type]
    assert collection.value.context == {
        "parameter": "spec",
        "source": "avui.data.collect_system_metric",
    }

    config = ProviderConfig("system-errors")
    with pytest.raises(ArgumentError) as provider_config:
        SystemProvider(object())  # type: ignore[arg-type]
    assert provider_config.value.context == {
        "parameter": "config",
        "source": "avui.data.SystemProvider",
    }
    with pytest.raises(ArgumentError) as provider_spec:
        SystemProvider(config, object())  # type: ignore[arg-type]
    assert provider_spec.value.context == {
        "parameter": "spec",
        "provider_id": "system-errors",
        "source": "avui.data.SystemProvider",
    }


def test_reader_fatal_exceptions_are_not_swallowed() -> None:
    def interrupt(_spec: FileSpec) -> FileRunResult:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        collect_system_metric(
            SystemSpec(SystemMetric.LOADAVG),
            read_file=interrupt,
        )


def test_loadavg_is_typed_and_malformed_input_fails_closed() -> None:
    observed: list[FileSpec] = []

    def read_file(spec: FileSpec) -> FileRunResult:
        observed.append(spec)
        return _read_result(_loadavg_record(), bytes_read=28)

    result = collect_system_metric(
        SystemSpec(SystemMetric.LOADAVG), read_file=read_file
    )
    assert result.ok
    assert result.value == {
        "load1": 0.25,
        "load5": 1.5,
        "load15": 2.75,
        "runnable": 3,
        "threads": 42,
        "last_pid": 991,
    }
    assert result.metadata == {"metric": "loadavg", "bytes": 28}
    assert observed[0].path == "/proc/loadavg"
    assert observed[0].parser.kind == "columns"

    for record in (
        [{"load1": "nan", "load5": "0", "load15": "0", "run": "1/2", "last_pid": "3"}],
        [{"load1": "0", "load5": "0", "load15": "0", "run": "3/2", "last_pid": "3"}],
        [{"load1": "0", "load5": "0", "load15": "0", "run": "x/2", "last_pid": "3"}],
        [{"load1": "0", "load5": "0", "load15": "0", "run": f"{2**64}/2", "last_pid": "3"}],
    ):

        def read_malformed(_spec: FileSpec) -> FileRunResult:
            return _read_result(record)

        failed = collect_system_metric(
            SystemSpec(SystemMetric.LOADAVG), read_file=read_malformed
        )
        assert not failed.ok
        assert failed.error == "system: malformed /proc/loadavg"
        assert failed.metadata == {"metric": "loadavg"}


def test_meminfo_preserves_total_parser_records_and_counters() -> None:
    records = [
        {"name": "MemTotal", "value": 1024, "unit": "kB"},
        {"_error": "proc/meminfo: bad", "_raw": "bad"},
    ]
    result = collect_system_metric(
        SystemSpec(SystemMetric.MEMINFO),
        read_file=lambda spec: _read_result(
            records,
            malformed=1,
            degraded=True,
            error="partial meminfo",
            bytes_read=44,
        ),
    )
    assert result.ok and result.degraded
    assert result.value == records
    assert result.malformed == 1
    assert result.error == "partial meminfo"
    assert result.metadata == {"metric": "meminfo", "bytes": 44, "records": 2}


def test_cpu_memory_process_and_network_snapshots_are_bounded_and_typed() -> None:
    meminfo = [
        {"name": "MemTotal", "value": 1000, "unit": "kB"},
        {"name": "MemFree", "value": 100, "unit": "kB"},
        {"name": "MemAvailable", "value": 400, "unit": "kB"},
        {"name": "Cached", "value": 200, "unit": "kB"},
        {"name": "SReclaimable", "value": 10, "unit": "kB"},
        {"name": "SwapTotal", "value": 300, "unit": "kB"},
        {"name": "SwapFree", "value": 250, "unit": "kB"},
    ]

    def read_file(spec: FileSpec) -> FileRunResult:
        if spec.path == "/proc/stat":
            return _read_result(
                _raw_records(
                    "cpu 100 20 30 400 10 5 7 2 0 0",
                    "cpu0 50 10 15 200 5 2 3 1 0 0",
                    "cpu1 50 10 15 200 5 3 4 1 0 0",
                ),
                bytes_read=96,
            )
        if spec.path == "/proc/meminfo":
            return _read_result(meminfo, bytes_read=160)
        if spec.path == "/proc/self/status":
            return _read_result(
                _raw_records("VmSize: 2048 kB", "VmRSS: 256 kB", "Threads: 3"),
                bytes_read=48,
            )
        if spec.path == "/proc/net/dev":
            return _read_result(
                _raw_records(
                    "Inter-| Receive | Transmit",
                    " face |bytes packets errs drop fifo frame compressed multicast|bytes packets errs drop fifo colls carrier compressed",
                    " lo: 10 0 0 0 0 0 0 0 20 0 0 0 0 0 0 0",
                    " eth0: 100 1 0 0 0 0 0 0 200 2 0 0 0 0 0 0",
                ),
                bytes_read=220,
            )
        raise AssertionError(spec.path)

    cpu = collect_system_metric(SystemSpec(SystemMetric.CPU), read_file=read_file)
    assert cpu.ok
    assert cpu.value["logical_count"] == 2
    assert cpu.value["user_ticks"] == 120
    assert cpu.value["system_ticks"] == 42
    assert cpu.value["idle_ticks"] == 410
    assert cpu.value["other_ticks"] == 2
    assert cpu.value["total_ticks"] == 574

    memory = collect_system_metric(
        SystemSpec(SystemMetric.MEMORY), read_file=read_file
    )
    assert memory.ok
    assert memory.value == {
        "total_bytes": 1_024_000,
        "available_bytes": 409_600,
        "used_bytes": 614_400,
        "free_bytes": 102_400,
        "cached_bytes": 215_040,
        "swap_total_bytes": 307_200,
        "swap_free_bytes": 256_000,
    }

    process = collect_system_metric(
        SystemSpec(SystemMetric.PROCESS), read_file=read_file
    )
    assert process.ok
    assert process.value["pid"] == os.getpid()
    assert process.value["resident_bytes"] == 262_144
    assert process.value["virtual_bytes"] == 2_097_152
    assert process.value["thread_count"] == 3

    network = collect_system_metric(
        SystemSpec(SystemMetric.NETWORK), read_file=read_file
    )
    assert network.ok
    assert network.value == {
        "interface_count": 2,
        "rx_bytes": 110,
        "tx_bytes": 220,
        "interfaces": [
            {"name": "lo", "rx_bytes": 10, "tx_bytes": 20},
            {"name": "eth0", "rx_bytes": 100, "tx_bytes": 200},
        ],
    }


def test_linux_topology_and_interface_identity_fail_closed() -> None:
    def duplicate_cpu(spec: FileSpec) -> FileRunResult:
        assert spec.path == "/proc/stat"
        return _read_result(
            _raw_records(
                "cpu 1 0 1 1 0 0 0 0",
                "cpu0 1 0 1 1 0 0 0 0",
                "cpu0 1 0 1 1 0 0 0 0",
            )
        )

    cpu = collect_system_metric(
        SystemSpec(SystemMetric.CPU),
        read_file=duplicate_cpu,
    )
    assert not cpu.ok
    assert cpu.error == "system: malformed /proc/stat"

    def duplicate_network(spec: FileSpec) -> FileRunResult:
        assert spec.path == "/proc/net/dev"
        row = "eth0: 1 0 0 0 0 0 0 0 2 0 0 0 0 0 0 0"
        return _read_result(_raw_records("header", "header", row, row))

    network = collect_system_metric(
        SystemSpec(SystemMetric.NETWORK),
        read_file=duplicate_network,
    )
    assert not network.ok
    assert network.error == "system: malformed /proc/net/dev"


class _FakeWindowsCall:
    def __init__(self, callback: Callable[..., int]) -> None:
        self._callback = callback
        self.argtypes: object = None
        self.restype: object = None

    def __call__(self, *args: object) -> int:
        return self._callback(*args)


def test_windows_interface_table_size_is_bounded_before_allocation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row_size = system_module.ctypes.sizeof(system_module._MibIfRow)
    limit = (
        system_module.ctypes.sizeof(system_module.wintypes.DWORD)
        + system_module._MAX_INTERFACES * row_size
    )

    def oversized(_table: object, size_pointer: object, _ordered: object) -> int:
        size_pointer._obj.value = limit + 1  # type: ignore[attr-defined]
        return 122

    class Library:
        GetIfTable = _FakeWindowsCall(oversized)

    def forbidden_allocation(_size: int) -> object:
        raise AssertionError("oversized table must be rejected before allocation")

    monkeypatch.setattr(system_module, "_windows_library", lambda _name: Library())
    monkeypatch.setattr(
        system_module.ctypes,
        "create_string_buffer",
        forbidden_allocation,
    )

    result = system_module._collect_windows_network()
    assert not result.ok
    assert result.error == "system: network counter query failed"


def test_windows_process_enumeration_has_a_hard_work_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed: list[int] = []

    def one(*_args: object) -> int:
        return 1

    def snapshot(*_args: object) -> int:
        return 17

    def another_process(_snapshot: object, entry_pointer: object) -> int:
        entry = entry_pointer._obj  # type: ignore[attr-defined]
        entry.th32ProcessID = os.getpid() + 1
        entry.cntThreads = 1
        return 1

    def close(handle: object) -> int:
        closed.append(int(handle))
        return 1

    class Kernel:
        GetCurrentProcess = _FakeWindowsCall(one)
        GetProcessTimes = _FakeWindowsCall(one)
        CreateToolhelp32Snapshot = _FakeWindowsCall(snapshot)
        Process32FirstW = _FakeWindowsCall(another_process)
        Process32NextW = _FakeWindowsCall(another_process)
        CloseHandle = _FakeWindowsCall(close)

    class Psapi:
        GetProcessMemoryInfo = _FakeWindowsCall(one)

    monkeypatch.setattr(system_module, "_MAX_PROCESS_TABLE_ROWS", 3)
    monkeypatch.setattr(
        system_module,
        "_windows_library",
        lambda name: Kernel() if name == "kernel32" else Psapi(),
    )

    result = system_module._collect_windows_process()
    assert not result.ok
    assert result.error == "system: process counter query failed"
    assert closed == [17]


def test_filesystem_snapshot_conserves_space() -> None:
    result = collect_system_metric(SystemSpec(SystemMetric.FILESYSTEM))
    assert result.ok, result.error
    assert result.value["total_bytes"] > 0
    assert result.value["used_bytes"] + result.value["free_bytes"] == result.value[
        "total_bytes"
    ]
    assert result.value["available_bytes"] <= result.value["free_bytes"]


@pytest.mark.parametrize("metric", list(SystemMetric))
def test_live_linux_system_metric_smoke(metric: SystemMetric) -> None:
    result = collect_system_metric(SystemSpec(metric))
    assert result.ok, result.error
    if metric is SystemMetric.LOADAVG:
        assert result.value["load1"] >= 0.0
    elif metric is SystemMetric.MEMINFO:
        assert result.value and result.value[0]["name"]
    elif metric is SystemMetric.CPU:
        assert result.value["total_ticks"] >= result.value["idle_ticks"]
    elif metric is SystemMetric.MEMORY:
        assert result.value["total_bytes"] >= result.value["used_bytes"]
    elif metric is SystemMetric.PROCESS:
        assert result.value["pid"] == os.getpid()
    elif metric is SystemMetric.FILESYSTEM:
        assert result.value["path"] == os.path.abspath(os.sep)
    else:
        assert result.value["interface_count"] == len(result.value["interfaces"])


def test_reader_faults_are_contained_and_provider_self_heals() -> None:
    attempts = 0

    def read_file(_spec: FileSpec) -> FileRunResult:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return FileRunResult(PollResult.failure("injected read failure"))
        return _read_result(_loadavg_record())

    clock = VirtualClock()
    application = Application("system", clock)
    manager = ProviderManager(application)
    provider = SystemProvider(
        ProviderConfig(
            "host",
            jitter=0.0,
            retry=RetryConfig(base_ms=100, cap_ms=100),
        ),
        SystemSpec(SystemMetric.LOADAVG),
        read_file=read_file,
    )
    samples: list[Sample] = []
    manager.add(provider)
    manager.subscribe("host", samples.append)
    manager.start("host")
    application.drain(4096)
    assert len(samples) == 1 and samples[0].quality.value == "error"
    assert provider.state is ProviderState.DEGRADED

    clock.advance(100)
    application.drain(4096)
    assert len(samples) == 2 and samples[1].quality.value == "good"
    assert samples[1].value["threads"] == 42
    assert provider.state.value == ProviderState.READY.value
    assert attempts == 2


def test_system_registry_factory_is_stable_and_rejects_unknown_metrics() -> None:
    registry = ProviderRegistry()
    assert register_native_providers(registry).ok
    default = registry.create("system", ProviderConfig("default"), {})
    meminfo = registry.create("system", ProviderConfig("memory"), {"metric": "meminfo"})
    cpu = registry.create("system", ProviderConfig("cpu"), {"metric": "cpu"})
    filesystem = registry.create(
        "system",
        ProviderConfig("filesystem"),
        {"metric": "filesystem", "path": os.path.abspath(os.sep)},
    )
    assert isinstance(default, SystemProvider)
    assert default.system_spec.metric is SystemMetric.CPU
    assert isinstance(meminfo, SystemProvider)
    assert meminfo.system_spec.metric is SystemMetric.MEMINFO
    assert isinstance(cpu, SystemProvider)
    assert cpu.system_spec.metric is SystemMetric.CPU
    assert isinstance(filesystem, SystemProvider)
    assert filesystem.system_spec.path == os.path.abspath(os.sep)
    with pytest.raises(ProviderError, match="outside"):
        registry.create("system", ProviderConfig("bad"), {"metric": "bogus"})
    with pytest.raises(ProviderError, match="only for filesystem"):
        registry.create(
            "system", ProviderConfig("bad-path"), {"metric": "cpu", "path": "/"}
        )


def test_invalid_reader_results_and_exceptions_are_typed_failures() -> None:
    readers: tuple[Callable[[FileSpec], object], ...] = (
        lambda _spec: object(),
        lambda _spec: FileRunResult(),
        lambda _spec: FileRunResult(
            PollResult.failure("\x1b]52;c;private-reader-secret\x07")
        ),
        lambda _spec: (_ for _ in ()).throw(RuntimeError("private backend text")),
    )
    for reader in readers:
        result = collect_system_metric(
            SystemSpec(SystemMetric.LOADAVG),
            read_file=reader,  # type: ignore[arg-type]
        )
        assert not result.ok
        assert result.metadata == {"metric": "loadavg"}
        assert "private backend text" not in result.error
        assert "private-reader-secret" not in result.error
