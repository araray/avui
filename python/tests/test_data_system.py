"""Native closed system-metric provider tests."""

from __future__ import annotations

from collections.abc import Callable
import sys

import pytest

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


def test_system_declarations_are_closed_and_typed() -> None:
    assert SystemSpec().metric is SystemMetric.LOADAVG
    with pytest.raises(TypeError, match="SystemMetric"):
        SystemSpec("loadavg")  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="SystemSpec"):
        SystemProvider(ProviderConfig("bad"), object())  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="callable"):
        collect_system_metric(SystemSpec(), read_file=None)  # type: ignore[arg-type]

    provider = SystemProvider(
        ProviderConfig("system"),
        read_file=lambda _spec: _read_result(_loadavg_record()),
    )
    assert provider.mode is ProviderMode.PULL
    assert provider.config.default_merge == "replace"
    assert provider.system_spec == SystemSpec()


def test_loadavg_is_typed_and_malformed_input_fails_closed() -> None:
    observed: list[FileSpec] = []

    def read_file(spec: FileSpec) -> FileRunResult:
        observed.append(spec)
        return _read_result(_loadavg_record(), bytes_read=28)

    result = collect_system_metric(SystemSpec(), read_file=read_file)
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
    ):

        def read_malformed(_spec: FileSpec) -> FileRunResult:
            return _read_result(record)

        failed = collect_system_metric(SystemSpec(), read_file=read_malformed)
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


@pytest.mark.parametrize("metric", list(SystemMetric))
def test_live_linux_system_metric_smoke(metric: SystemMetric) -> None:
    result = collect_system_metric(SystemSpec(metric))
    assert result.ok, result.error
    if metric is SystemMetric.LOADAVG:
        assert result.value["load1"] >= 0.0
    else:
        assert result.value and result.value[0]["name"]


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
    assert isinstance(default, SystemProvider)
    assert default.system_spec.metric is SystemMetric.LOADAVG
    assert isinstance(meminfo, SystemProvider)
    assert meminfo.system_spec.metric is SystemMetric.MEMINFO
    with pytest.raises(ProviderError, match=r"loadavg\|meminfo"):
        registry.create("system", ProviderConfig("bad"), {"metric": "cpu"})


def test_invalid_reader_results_and_exceptions_are_typed_failures() -> None:
    readers: tuple[Callable[[FileSpec], object], ...] = (
        lambda _spec: object(),
        lambda _spec: FileRunResult(),
        lambda _spec: (_ for _ in ()).throw(RuntimeError("private backend text")),
    )
    for reader in readers:
        result = collect_system_metric(
            SystemSpec(),
            read_file=reader,  # type: ignore[arg-type]
        )
        assert not result.ok
        assert result.metadata == {"metric": "loadavg"}
        assert "private backend text" not in result.error
