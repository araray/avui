"""In-memory terminal transport for deterministic byte capture (AVUI-BCK-004).

``MemoryTransport`` is a public ``TerminalTransport`` with no platform
handles: it reports a configured fixed size, accepts every write into a
bounded buffer, and never produces input. Discovery delegates to the
public layered ``avui.backend.discover_profile`` over fixed terminfo
evidence, so the capability profile — and therefore every emitted byte —
is a pure function of the configuration. Pair it with an
``AnsiVtConfig`` whose ``environment`` is a fixed mapping for fully
host-independent sessions.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from avui.core import Size

from .ansi_vt import ReadResult, ReadStatus, TerminalControl, TerminalTransport
from .capabilities import CapabilityProfile
from .discovery import (
    ActiveProbeResults,
    DiscoveryOptions,
    TerminfoHints,
    discover_profile,
)

MEMORY_CAPACITY_BYTES = 8 << 20

# Fixed sane capability evidence: truecolor, every SGR attribute, cursor
# control and shapes, and OSC 8 hyperlinks affirmed; synchronized output
# and in-band resize stay off. Without cursor_control the backend refuses
# to initialize, so the default must stay affirmative.
MEMORY_TERMINFO_HINTS = TerminfoHints(
    available=True,
    colors=256,
    truecolor=True,
    cursor_control=True,
    cursor_shape=True,
    bold=True,
    dim=True,
    italic=True,
    underline=True,
    reverse=True,
    blink=True,
    strike=True,
    hyperlinks=True,
    synchronized_output=False,
    utf8=True,
    emoji_wide=True,
)


@dataclass(frozen=True, slots=True)
class MemoryTransportConfig:
    """Configuration for :class:`MemoryTransport`.

    ``environment`` is not consumed by the transport itself — discovery
    always observes the environment the backend supplies — but it lets
    one config drive both ``MemoryTransportConfig`` and
    ``AnsiVtConfig`` so a fixed mapping stays the single source of
    truth for deterministic sessions.
    """

    size: Size = Size(80, 24)
    capacity_bytes: int = MEMORY_CAPACITY_BYTES
    backend_name: str = "memory"
    environment: Mapping[str, str] | None = None
    terminfo: TerminfoHints = MEMORY_TERMINFO_HINTS

    def __post_init__(self) -> None:
        if not isinstance(self.size, Size):
            raise TypeError("size must be a Size")
        if type(self.capacity_bytes) is not int or self.capacity_bytes <= 0:
            raise ValueError("capacity_bytes must be a positive integer")
        if not isinstance(self.backend_name, str) or not self.backend_name:
            raise ValueError("backend_name must be a non-empty string")
        if self.environment is not None and (
            not isinstance(self.environment, Mapping)
            or any(
                not isinstance(key, str) or not isinstance(value, str)
                for key, value in self.environment.items()
            )
        ):
            raise TypeError("environment must map strings to strings or be None")
        if not isinstance(self.terminfo, TerminfoHints):
            raise TypeError("terminfo must be TerminfoHints")


class MemoryTransport(TerminalTransport):
    """The smallest public in-memory ``TerminalTransport``.

    ``write_all`` is all-or-nothing against ``capacity_bytes``: a write
    that would overflow the bound is refused whole (``False``) and counted
    in ``writes_refused``; accepted writes append in order. ``captured``
    exposes the retained bytes without consuming them; ``take`` drains.
    """

    def __init__(self, config: MemoryTransportConfig | None = None) -> None:
        if config is not None and not isinstance(config, MemoryTransportConfig):
            raise TypeError("config must be a MemoryTransportConfig")
        self._config = config if config is not None else MemoryTransportConfig()
        self._acquired = False
        self._captured = bytearray()
        self._writes_refused = 0

    @property
    def config(self) -> MemoryTransportConfig:
        return self._config

    @property
    def acquired(self) -> bool:
        return self._acquired

    @property
    def backend_name(self) -> str:
        return self._config.backend_name

    @property
    def captured(self) -> bytes:
        """Every accepted byte so far, without consuming the buffer."""

        return bytes(self._captured)

    @property
    def writes_refused(self) -> int:
        """Writes refused whole for exceeding ``capacity_bytes``."""

        return self._writes_refused

    def acquire(self) -> None:
        self._acquired = True

    def restore_input(self) -> None:
        return None

    def release(self) -> None:
        self._acquired = False

    def query_size(self) -> Size:
        return self._config.size

    def discover_profile(
        self,
        environment: Mapping[str, str],
        size: Size,
        backend_version: str,
        options: DiscoveryOptions,
    ) -> CapabilityProfile:
        return discover_profile(
            environment=environment,
            terminfo=self._config.terminfo,
            probes=ActiveProbeResults(),
            size=size,
            backend_name=self.backend_name,
            backend_version=backend_version,
            options=options,
        )

    def read(self, max_bytes: int) -> ReadResult:
        return ReadResult(ReadStatus.END_OF_INPUT)

    def wait_readable(self, timeout_ms: int) -> bool:
        return False

    def wait_for_activity(self, timeout_ms: int) -> bool:
        return False

    async def wait_for_activity_async(self, timeout_ms: int) -> bool:
        return False

    def write_all(self, data: bytes) -> bool:
        if len(self._captured) + len(data) > self._config.capacity_bytes:
            self._writes_refused += 1
            return False
        self._captured.extend(data)
        return True

    def consume_resize_notification(self) -> bool:
        return False

    def consume_control_notification(self) -> TerminalControl:
        return TerminalControl.NONE

    def input_modes_changed(self, focus_events: bool, mouse: object) -> None:
        return None

    def take(self) -> bytes:
        """Drain and return every byte captured since the last take()."""

        captured = bytes(self._captured)
        self._captured.clear()
        return captured


def make_memory_transport(
    config: MemoryTransportConfig | None = None,
) -> TerminalTransport:
    """Create an in-memory transport that captures emitted VT bytes."""

    return MemoryTransport(config)


__all__ = [
    "MEMORY_CAPACITY_BYTES",
    "MEMORY_TERMINFO_HINTS",
    "MemoryTransport",
    "MemoryTransportConfig",
    "make_memory_transport",
]
