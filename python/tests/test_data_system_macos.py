"""Native macOS system-provider ABI and integration coverage."""

from __future__ import annotations

import ctypes
import os
import sys

import pytest

from avui.data import SystemMetric, SystemSpec, collect_system_metric
from avui.data import system as system_module


def test_darwin_ctypes_layouts_match_public_native_structures() -> None:
    assert ctypes.sizeof(system_module._DarwinVmStatistics64) == 160
    assert system_module._DarwinVmStatistics64.external_page_count.offset == 136
    assert ctypes.sizeof(system_module._DarwinXswUsage) == 32
    assert ctypes.sizeof(system_module._DarwinProcTaskInfo) == 96
    assert ctypes.sizeof(system_module._DarwinIfDataPrefix) == 48


@pytest.mark.skipif(sys.platform != "darwin", reason="native macOS system counters")
@pytest.mark.parametrize(
    "metric",
    [
        SystemMetric.CPU,
        SystemMetric.MEMORY,
        SystemMetric.PROCESS,
        SystemMetric.FILESYSTEM,
        SystemMetric.NETWORK,
    ],
)
def test_live_macos_system_metric(metric: SystemMetric) -> None:
    result = collect_system_metric(SystemSpec(metric))
    assert result.ok, result.error
    if metric is SystemMetric.CPU:
        assert result.value["logical_count"] >= 1
        assert result.value["total_ticks"] == sum(
            result.value[name]
            for name in (
                "user_ticks",
                "system_ticks",
                "idle_ticks",
                "other_ticks",
            )
        )
    elif metric is SystemMetric.MEMORY:
        assert (
            result.value["used_bytes"] + result.value["available_bytes"]
            == result.value["total_bytes"]
        )
    elif metric is SystemMetric.PROCESS:
        assert result.value["pid"] == os.getpid()
        assert result.value["thread_count"] >= 1
    elif metric is SystemMetric.FILESYSTEM:
        assert (
            result.value["used_bytes"] + result.value["free_bytes"]
            == result.value["total_bytes"]
        )
    else:
        assert result.value["interface_count"] == len(result.value["interfaces"])


@pytest.mark.skipif(sys.platform != "darwin", reason="native macOS system counters")
def test_legacy_linux_views_fail_closed_on_macos() -> None:
    for metric in (SystemMetric.LOADAVG, SystemMetric.MEMINFO):
        result = collect_system_metric(SystemSpec(metric))
        assert not result.ok
        assert result.metadata == {"metric": metric.value}
