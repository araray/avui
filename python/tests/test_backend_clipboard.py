"""BCK-020: bounded OSC52 clipboard write — capability truth, opt-in
producer, drop counting, and the no-read-back invariant (D19.6)."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field, replace
from pathlib import Path
import tempfile
from typing import Mapping

import pytest

from avui.backend import (
    ActiveProbeResults,
    AnsiVtBackend,
    AnsiVtConfig,
    BackendInfo,
    ClipboardMode,
    DiscoveryInfo,
    DiscoveryOptions,
    HeadlessBackend,
    InputCapabilities,
    KeyboardProtocol,
    MAX_CLIPBOARD_BYTES,
    OutputCapabilities,
    ReadResult,
    TerminalInfo,
    TerminfoHints,
    TerminalControl,
    CapabilityProfile,
    ColorCapabilities,
    ColorLevel,
    MouseMode,
    UnicodeCapabilities,
    AttributeCapabilities,
    discover_profile,
)
from avui.backend._probe import (
    parse_probe_responses,
    store_probe_cache,
    load_probe_cache,
)
from avui.core import Size
from avui.backend.base import Backend

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]

_OSC = b"\x1b]"
_ST = b"\x1b\\"

BUNDLED_TERMS = (
    "xterm-256color",
    "xterm",
    "rxvt",
    "linux",
    "vt100",
    "vt220",
    "screen-256color",
    "tmux-256color",
)


def clipboard_profile(
    clipboard: ClipboardMode = ClipboardMode.OSC52,
) -> CapabilityProfile:
    return CapabilityProfile(
        backend=BackendInfo("ansi-vt", "test"),
        terminal=TerminalInfo(
            term="xterm-256color",
            program="fixture",
            profile="fixture-profile",
            cache_key="fixture",
        ),
        size=Size(20, 5),
        color=ColorCapabilities(ColorLevel.TRUECOLOR, False, True),
        attributes=AttributeCapabilities(
            bold=True,
            dim=True,
            italic=True,
            underline=True,
            reverse=True,
            blink=True,
            strike=True,
        ),
        unicode=UnicodeCapabilities(utf8=True, emoji_wide=True),
        input=InputCapabilities(
            MouseMode.SGR_1006, True, True, KeyboardProtocol.KITTY
        ),
        output=OutputCapabilities(
            cursor_control=True,
            cursor_shape=True,
            title=True,
            hyperlinks=True,
            clipboard=clipboard,
            synchronized_output=True,
        ),
        discovery=DiscoveryInfo(("fixture",), (), 100),
    )


@dataclass(slots=True)
class FakeTransport:
    selected_profile: CapabilityProfile = field(
        default_factory=clipboard_profile
    )
    current_size: Size = Size(20, 5)
    reads: deque[ReadResult] = field(default_factory=deque)
    write_results: deque[bool | BaseException] = field(default_factory=deque)
    _acquired: bool = False
    writes: list[bytes] = field(default_factory=list)

    @property
    def acquired(self) -> bool:
        return self._acquired

    @property
    def backend_name(self) -> str:
        return "ansi-vt-test"

    def acquire(self) -> None:
        self._acquired = True

    def restore_input(self) -> None:
        return None

    def release(self) -> None:
        self._acquired = False

    def query_size(self) -> Size:
        return self.current_size

    def discover_profile(
        self,
        environment: Mapping[str, str],
        size: Size,
        backend_version: str,
        options: DiscoveryOptions,
    ) -> CapabilityProfile:
        return replace(self.selected_profile, size=size)

    def read(self, max_bytes: int) -> ReadResult:
        return self.reads.popleft() if self.reads else ReadResult()

    def wait_readable(self, timeout_ms: int) -> bool:
        return False

    def wait_for_activity(self, timeout_ms: int) -> bool:
        return False

    async def wait_for_activity_async(self, timeout_ms: int) -> bool:
        return False

    def write_all(self, data: bytes) -> bool:
        self.writes.append(data)
        if self.write_results:
            result = self.write_results.popleft()
            if isinstance(result, BaseException):
                raise result
            return result
        return True

    def consume_resize_notification(self) -> bool:
        return False

    def consume_control_notification(self) -> TerminalControl:
        return TerminalControl.NONE

    def input_modes_changed(self, focus_events: bool, mouse: MouseMode) -> None:
        return None

    def clipboard_bytes(self) -> list[bytes]:
        return [write for write in self.writes if b"52;c;" in write]


def initialized(
    transport: FakeTransport | None = None,
    config: AnsiVtConfig | None = None,
) -> tuple[AnsiVtBackend, FakeTransport]:
    selected = transport or FakeTransport()
    selected_config = config or AnsiVtConfig()
    if selected_config.environment is None:
        selected_config = replace(
            selected_config,
            environment={"TERM": "xterm-256color", "LANG": "C.UTF-8"},
        )
    backend = AnsiVtBackend(selected, selected_config)
    backend.initialize()
    return backend, selected


def test_max_clipboard_bytes_constant_is_the_d19_6_bound() -> None:
    assert MAX_CLIPBOARD_BYTES == 131_072


def test_bundled_profiles_never_claim_a_clipboard_producer() -> None:
    """Pre-fix fixture (BCK-020): without the probe layer, no bundled or
    dumb profile may read output.clipboard as anything but NONE."""

    terms = list(BUNDLED_TERMS) + ["dumb", ""]
    for term in terms:
        profile = discover_profile(
            environment={"TERM": term},
            terminfo=TerminfoHints(),
            probes=ActiveProbeResults(),
            size=Size(80, 24),
            backend_name="ansi-vt",
            backend_version="1.0",
        )
        assert profile.output.clipboard is ClipboardMode.NONE, (
            f"TERM={term!r} claims a clipboard without a producer"
        )


def test_xtversion_affirmation_is_modern_markers_only() -> None:
    for program in ("kitty", "wezterm", "foot", "iTerm2 3.5"):
        reply = f"\x1bP>|{program}\x1b\\".encode()
        run = parse_probe_responses(reply, width_requested=True)
        assert run.results.clipboard is True, program
        assert run.results.synchronized_output is True, program

    vte = parse_probe_responses(
        b"\x1bP>|VTE(0.76)\x1b\\", width_requested=True
    )
    assert vte.results.clipboard is None
    assert vte.results.hyperlinks is True  # vte still affirms links only

    unknown = parse_probe_responses(
        b"\x1bP>|some-unknown-terminal\x1b\\", width_requested=True
    )
    assert unknown.results.clipboard is None


def test_probe_affirmed_clipboard_flips_the_profile_only_when_set() -> None:
    affirmed = discover_profile(
        environment={"TERM": "xterm-256color"},
        terminfo=TerminfoHints(available=True),
        probes=ActiveProbeResults(enabled=True, clipboard=True),
        size=Size(80, 24),
        backend_name="ansi-vt",
        backend_version="1.0",
    )
    assert affirmed.output.clipboard is ClipboardMode.OSC52

    denied = discover_profile(
        environment={"TERM": "xterm-256color"},
        terminfo=TerminfoHints(available=True),
        probes=ActiveProbeResults(enabled=True, clipboard=False),
        size=Size(80, 24),
        backend_name="ansi-vt",
        backend_version="1.0",
    )
    assert denied.output.clipboard is ClipboardMode.NONE

    for term in ("screen-256color", "tmux-256color"):
        multiplexer = discover_profile(
            environment={"TERM": term},
            terminfo=TerminfoHints(available=True),
            probes=ActiveProbeResults(enabled=True, clipboard=True),
            size=Size(80, 24),
            backend_name="ansi-vt",
            backend_version="1.0",
        )
        assert multiplexer.output.clipboard is ClipboardMode.NONE


def test_opt_in_write_emits_the_exact_osc52_sequence() -> None:
    import base64

    backend, transport = initialized(
        config=AnsiVtConfig(clipboard_write="bounded")
    )
    assert backend.capabilities.output.clipboard is ClipboardMode.OSC52
    assert backend.write_clipboard("commit-hash") is True
    assert backend.clipboard_dropped == 0
    expected = (
        _OSC + b"52;c;" + base64.b64encode(b"commit-hash") + _ST
    )
    assert transport.clipboard_bytes() == [expected]


def test_default_off_never_advertises_or_emits() -> None:
    backend, transport = initialized()  # profile affirms OSC52, config off
    assert backend.capabilities.output.clipboard is ClipboardMode.NONE
    assert backend.write_clipboard("secret") is False
    assert backend.clipboard_dropped == 1
    assert transport.clipboard_bytes() == []


def test_non_affirming_write_is_a_counted_drop() -> None:
    transport = FakeTransport(
        selected_profile=clipboard_profile(ClipboardMode.NONE)
    )
    backend, transport = initialized(
        transport,
        config=AnsiVtConfig(clipboard_write="bounded"),
    )
    assert backend.capabilities.output.clipboard is ClipboardMode.NONE
    assert backend.write_clipboard("anything") is False
    assert backend.clipboard_dropped == 1
    assert transport.clipboard_bytes() == []


def test_truncation_counts_a_drop_and_still_writes_the_bound() -> None:
    import base64

    backend, transport = initialized(
        config=AnsiVtConfig(clipboard_write="bounded")
    )
    text = "a" * (MAX_CLIPBOARD_BYTES + 1)
    assert backend.write_clipboard(text) is True
    assert backend.clipboard_dropped == 1
    written = transport.clipboard_bytes()
    assert len(written) == 1
    payload = written[0][len(_OSC) + len(b"52;c;") : -len(_ST)]
    assert len(payload) == 4 * ((MAX_CLIPBOARD_BYTES + 2) // 3)
    decoded = base64.b64decode(payload, validate=True)
    assert len(decoded) == MAX_CLIPBOARD_BYTES
    assert decoded == b"a" * MAX_CLIPBOARD_BYTES

    tight_backend, tight_transport = initialized(
        config=AnsiVtConfig(
            clipboard_write="bounded",
            max_clipboard_bytes=4,
        )
    )
    assert tight_backend.write_clipboard("héllo") is True
    assert tight_backend.clipboard_dropped == 1
    payload = tight_transport.clipboard_bytes()[0]
    payload = payload[len(_OSC) + len(b"52;c;") : -len(_ST)]
    # 4 bytes bounds exactly "hél": the UTF-8 boundary survives the cut.
    assert base64.b64decode(payload) == "hél".encode("utf-8")


def test_transport_write_failure_is_a_counted_drop() -> None:
    transport = FakeTransport()
    backend, transport = initialized(
        transport,
        config=AnsiVtConfig(clipboard_write="bounded"),
    )
    transport.write_results.append(False)
    assert backend.write_clipboard("hash") is False
    assert backend.clipboard_dropped == 1


def test_uninitialized_or_malformed_calls_are_typed() -> None:
    backend = AnsiVtBackend(FakeTransport())
    with pytest.raises(Exception, match="not initialized"):
        backend.write_clipboard("early")

    backend, _ = initialized(
        config=AnsiVtConfig(clipboard_write="bounded")
    )
    with pytest.raises(TypeError):
        backend.write_clipboard(b"bytes")  # type: ignore[arg-type]

    with pytest.raises(ValueError):
        AnsiVtConfig(clipboard_write="always")
    with pytest.raises(ValueError):
        AnsiVtConfig(max_clipboard_bytes=0)


def test_writer_guard_asserts_the_clipboard_op() -> None:
    backend, _ = initialized(
        config=AnsiVtConfig(clipboard_write="bounded")
    )
    seen: list[str] = []
    backend.set_writer_guard(lambda operation: seen.append(operation))
    backend.write_clipboard("guarded")
    assert seen == ["backend.write_clipboard"]


def test_probe_cache_round_trips_the_clipboard_field() -> None:
    with tempfile.TemporaryDirectory() as directory:
        cache = Path(directory) / "probes.json"
        affirmed = ActiveProbeResults(
            enabled=True,
            completed=("xtversion",),
            clipboard=True,
            terminal_program="kitty",
        )
        store_probe_cache(cache, "test-key", affirmed)
        loaded = load_probe_cache(cache, "test-key")
        assert loaded is not None
        assert loaded.clipboard is True
        assert loaded.cached is True
        assert loaded.terminal_program == "kitty"

        denied = replace(affirmed, clipboard=False)
        store_probe_cache(cache, "test-key-2", denied)
        loaded = load_probe_cache(cache, "test-key-2")
        assert loaded is not None
        assert loaded.clipboard is False


def test_no_clipboard_read_back_query_is_ever_issued() -> None:
    """BCK-020: the forbidden ?52c read-back query appears nowhere in the
    backend sources of either runtime."""

    sources = [
        *REPOSITORY_ROOT.glob("python/avui/backend/*.py"),
        *REPOSITORY_ROOT.glob("cpp/backends/ansi_vt/src/*.cpp"),
        *REPOSITORY_ROOT.glob("cpp/backends/ansi_vt/src/*.hpp"),
        *REPOSITORY_ROOT.glob("cpp/backends/ansi_vt/include/**/*.hpp"),
        *REPOSITORY_ROOT.glob("cpp/include/avui/backend/*.hpp"),
    ]
    assert sources, "expected backend sources to scan"
    offenders = [
        str(path)
        for path in sources
        if b"?52c" in path.read_bytes()
    ]
    assert offenders == []


def test_write_clipboard_joins_the_writer_operation_set() -> None:
    assert "write_clipboard" in Backend._WRITER_OPERATIONS
    # Backends without a producer inherit the truthful-false default.
    headless = HeadlessBackend()
    assert headless.write_clipboard("x") is False
