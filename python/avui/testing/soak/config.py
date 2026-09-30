"""Closed, validated configuration for the local DAT-027 soak harness."""

from __future__ import annotations

import sys
from dataclasses import dataclass, replace
from typing import Any, Mapping

from avui.errors import ArgumentError

from .wire import LINE_WIDTH

MIB = 1024 * 1024

NORMATIVE_TOTAL_BYTES = 500 * MIB
NORMATIVE_SOAK_WINDOW_S = 600.0

MODES = ("normative", "developer")

_MIN_WINDOW_S = 1.0
_MAX_WINDOW_S = 3600.0
_MIN_TOTAL_BYTES = LINE_WIDTH
_MAX_TOTAL_BYTES = 2 * 1024 * MIB
_MIN_BUFFER_CAPACITY = 1
_MAX_BUFFER_CAPACITY = 100_000
_MIN_BINDING_DEPTH = 1
_MAX_BINDING_DEPTH = 4096
_MIN_FPS = 1
_MAX_FPS = 120
_MIN_SAMPLE_INTERVAL_S = 0.05
_MAX_SAMPLE_INTERVAL_S = 60.0
_MIN_MAX_SAMPLES = 4
# The retained-sample bound must keep every result document inside the
# closed ``avui.soak-result/v1`` evidence shape, whose lists are bounded at
# 4096 items; longer runs keep going and are represented by the counted
# ``sample_overflow`` field instead of unbounded evidence retention.
_MAX_MAX_SAMPLES = 4096
_MIN_RSS_CEILING_MIB = 32.0
_MAX_RSS_CEILING_MIB = 8192.0
_MIN_PROVIDERS = 1
_MAX_PROVIDERS = 8


def _real(name: str, value: Any, minimum: float, maximum: float) -> float:
    if type(value) not in (int, float) or isinstance(value, bool):
        raise ArgumentError(
            f"soak {name} must be a number",
            parameter=name,
            source="avui.testing.soak.SoakConfig",
            context={"actual_type": type(value).__name__},
        )
    number = float(value)
    if not minimum <= number <= maximum:
        raise ArgumentError(
            f"soak {name} is outside its declared range",
            parameter=name,
            source="avui.testing.soak.SoakConfig",
            context={"minimum": minimum, "maximum": maximum},
        )
    return number


def _integer(name: str, value: Any, minimum: int, maximum: int) -> int:
    if type(value) is not int:
        raise ArgumentError(
            f"soak {name} must be an integer",
            parameter=name,
            source="avui.testing.soak.SoakConfig",
            context={"actual_type": type(value).__name__},
        )
    if not minimum <= value <= maximum:
        raise ArgumentError(
            f"soak {name} is outside its declared range",
            parameter=name,
            source="avui.testing.soak.SoakConfig",
            context={"minimum": minimum, "maximum": maximum},
        )
    return value


@dataclass(frozen=True, slots=True)
class SoakConfig:
    """The complete declared configuration of one soak run.

    Normative defaults reproduce the DAT-027 scenario of [file 06, §7.5.2]:
    a 500 MiB firehose sustained over a ten-minute window through the full
    Table 7.16 backpressure chain (buffer capacity 10 000, binding queue
    depth 64, render cap 30 fps), with resource sampling and the AC-11
    checks of [file 15, Table 16.7]. ``developer`` scales the volume and
    window down for quick local runs; thresholds stay identical.
    """

    mode: str = "normative"
    soak_window_s: float = NORMATIVE_SOAK_WINDOW_S
    provider_count: int = 2
    total_bytes: int = NORMATIVE_TOTAL_BYTES
    buffer_capacity: int = 10_000
    view_stream_capacity: int = 256
    binding_queue_depth: int = 64
    target_fps: int = 30
    terminal_width: int = 120
    terminal_height: int = 40
    sample_interval_s: float = 1.0
    max_samples: int = 4096
    flood_start_fraction: float = 0.5
    shutdown_burst_bytes: int = 16 * MIB
    input_p95_ms: float = 500.0  # ADR-0011: revised from 100.0 (owner 2026-09-29; 500 chosen over the suggested 300 because the measured band is 331-378 ms)
    input_max_ms: float = 1000.0
    rss_ceiling_mib: float = 256.0
    fd_growth_max: int = 64
    fd_leak_max: int = 8
    # Windows' proactor event loop runs its work on an IOCP thread pool the
    # runtime owns (not a leak): a developer-mode soak there legitimately
    # grows ~+24 threads, so the growth bound is platform-calibrated like
    # the other ceilings (ADR-0011 posture; revisable).
    thread_growth_max: int = 32 if sys.platform == "win32" else 16
    shutdown_ceiling_ms: float = 2000.0

    def __post_init__(self) -> None:
        source = "avui.testing.soak.SoakConfig"
        if self.mode not in MODES:
            raise ArgumentError(
                "soak mode must be normative or developer",
                parameter="mode",
                source=source,
                context={"actual": self.mode, "allowed": list(MODES)},
            )
        _real("soak_window_s", self.soak_window_s, _MIN_WINDOW_S, _MAX_WINDOW_S)
        _integer("provider_count", self.provider_count, _MIN_PROVIDERS, _MAX_PROVIDERS)
        _integer("total_bytes", self.total_bytes, _MIN_TOTAL_BYTES, _MAX_TOTAL_BYTES)
        if self.total_bytes % (LINE_WIDTH * self.provider_count):
            raise ArgumentError(
                "soak total_bytes must divide evenly across providers at the "
                "fixed firehose line width",
                parameter="total_bytes",
                source=source,
                context={
                    "line_width": LINE_WIDTH,
                    "provider_count": self.provider_count,
                },
            )
        _integer(
            "buffer_capacity",
            self.buffer_capacity,
            _MIN_BUFFER_CAPACITY,
            _MAX_BUFFER_CAPACITY,
        )
        _integer(
            "view_stream_capacity",
            self.view_stream_capacity,
            _MIN_BUFFER_CAPACITY,
            _MAX_BUFFER_CAPACITY,
        )
        _integer(
            "binding_queue_depth",
            self.binding_queue_depth,
            _MIN_BINDING_DEPTH,
            _MAX_BINDING_DEPTH,
        )
        _integer("target_fps", self.target_fps, _MIN_FPS, _MAX_FPS)
        _integer("terminal_width", self.terminal_width, 20, 512)
        _integer("terminal_height", self.terminal_height, 5, 256)
        _real(
            "sample_interval_s",
            self.sample_interval_s,
            _MIN_SAMPLE_INTERVAL_S,
            _MAX_SAMPLE_INTERVAL_S,
        )
        _integer("max_samples", self.max_samples, _MIN_MAX_SAMPLES, _MAX_MAX_SAMPLES)
        _real("flood_start_fraction", self.flood_start_fraction, 0.0, 1.0)
        _integer(
            "shutdown_burst_bytes", self.shutdown_burst_bytes, LINE_WIDTH, 512 * MIB
        )
        _real("input_p95_ms", self.input_p95_ms, 1.0, 60_000.0)
        _real("input_max_ms", self.input_max_ms, self.input_p95_ms, 60_000.0)
        _real(
            "rss_ceiling_mib",
            self.rss_ceiling_mib,
            _MIN_RSS_CEILING_MIB,
            _MAX_RSS_CEILING_MIB,
        )
        _integer("fd_growth_max", self.fd_growth_max, 0, 4096)
        _integer("fd_leak_max", self.fd_leak_max, 0, 4096)
        _integer("thread_growth_max", self.thread_growth_max, 0, 1024)
        _real("shutdown_ceiling_ms", self.shutdown_ceiling_ms, 100.0, 60_000.0)

    @property
    def per_provider_bytes(self) -> int:
        return self.total_bytes // self.provider_count

    @property
    def per_provider_lines(self) -> int:
        return self.per_provider_bytes // LINE_WIDTH

    def with_overrides(self, overrides: Mapping[str, Any]) -> "SoakConfig":
        """Return a validated copy with the declared overrides applied."""

        if not isinstance(overrides, Mapping):
            raise ArgumentError(
                "soak config overrides must be a mapping",
                parameter="overrides",
                source="avui.testing.soak.SoakConfig.with_overrides",
                context={"actual_type": type(overrides).__name__},
            )
        allowed = set(self.__dataclass_fields__)
        unknown = sorted(set(overrides) - allowed)
        if unknown:
            raise ArgumentError(
                "soak config override is not a declared field",
                parameter="overrides",
                source="avui.testing.soak.SoakConfig.with_overrides",
                context={"unknown_fields": unknown[:16]},
            )
        return replace(self, **dict(overrides))

    def to_json(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in self.__dataclass_fields__}

    @classmethod
    def from_json(cls, value: Any) -> "SoakConfig":
        if not isinstance(value, Mapping):
            raise ArgumentError(
                "soak config document must be an object",
                parameter="config",
                source="avui.testing.soak.SoakConfig.from_json",
                context={"actual_type": type(value).__name__},
            )
        mode = value.get("mode", "normative")
        if mode == "developer":
            base = cls.developer()
        elif mode == "normative":
            base = cls()
        else:
            base = cls()
        return base.with_overrides(value)

    @classmethod
    def developer(cls) -> "SoakConfig":
        volume = (8 * MIB // (2 * LINE_WIDTH)) * (2 * LINE_WIDTH)
        return cls(
            mode="developer",
            soak_window_s=20.0,
            total_bytes=volume,
            buffer_capacity=2_000,
            view_stream_capacity=128,
            # A small surface keeps per-frame backend work bounded so the
            # developer mode verifies harness mechanics quickly; the
            # normative mode keeps the spec profile geometry.
            terminal_width=40,
            terminal_height=10,
            sample_interval_s=0.25,
            max_samples=512,
            shutdown_burst_bytes=2 * MIB,
        )


__all__ = ["SoakConfig"]
