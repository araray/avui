"""Native Windows system-provider integration coverage."""

from __future__ import annotations

import os
import sys

import pytest

from avui.data import (
    SystemMetric,
    SystemSpec,
    collect_system_metric,
)


pytestmark = pytest.mark.skipif(
    sys.platform != "win32", reason="native Windows system counters"
)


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
def test_live_windows_system_metric(metric: SystemMetric) -> None:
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
        assert result.value["used_bytes"] + result.value["available_bytes"] == result.value[
            "total_bytes"
        ]
    elif metric is SystemMetric.PROCESS:
        assert result.value["pid"] == os.getpid()
        assert result.value["thread_count"] >= 1
    elif metric is SystemMetric.FILESYSTEM:
        assert result.value["used_bytes"] + result.value["free_bytes"] == result.value[
            "total_bytes"
        ]
    else:
        assert result.value["interface_count"] == len(result.value["interfaces"])


def test_legacy_linux_views_fail_closed_on_windows() -> None:
    for metric in (SystemMetric.LOADAVG, SystemMetric.MEMINFO):
        result = collect_system_metric(SystemSpec(metric))
        assert not result.ok
        assert result.metadata == {"metric": metric.value}
