"""Capability-discovery and active-probe conformance (AVUI-BCK-007)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from avui.backend import (
    ActiveProbeResults,
    AmbiguousWidth,
    CapabilityProfile,
    ColorLevel,
    DiscoveryOptions,
    KeyboardProtocol,
    MouseMode,
    TerminfoHints,
    discover_profile,
)
from avui.backend._probe import (
    load_probe_cache,
    parse_probe_responses,
    probe_query,
    store_probe_cache,
)
from avui.core import Size


def discovered(
    *,
    environment: dict[str, str] | None = None,
    terminfo: TerminfoHints = TerminfoHints(),
    probes: ActiveProbeResults = ActiveProbeResults(),
    options: DiscoveryOptions = DiscoveryOptions(),
) -> CapabilityProfile:
    return discover_profile(
        environment=environment or {},
        terminfo=terminfo,
        probes=probes,
        size=Size(90, 30),
        backend_name="ansi-vt",
        backend_version="1.0",
        options=options,
    )


def test_discovery_records_are_closed_and_bounded() -> None:
    with pytest.raises(TypeError):
        TerminfoHints(available=1)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        ActiveProbeResults(completed=("width", "da1"))
    with pytest.raises(ValueError):
        ActiveProbeResults(terminal_program="bad\x1bname")
    with pytest.raises(ValueError):
        DiscoveryOptions(probe_timeout_ms=0)
    with pytest.raises(TypeError):
        DiscoveryOptions(probe_cache_path="cache")  # type: ignore[arg-type]


def test_unknown_terminal_degrades_to_functional_conservative_profile() -> None:
    profile = discovered(environment={"TERM": "new-terminal"})
    assert profile.backend.name == "ansi-vt"
    assert profile.terminal.term == "new-terminal"
    assert profile.terminal.profile == ""
    assert profile.size == Size(90, 30)
    assert profile.output.cursor_control
    assert profile.input.mouse is MouseMode.NONE
    assert profile.color.level is ColorLevel.COLORS_8
    assert profile.discovery.sources == ()


def test_layers_merge_in_normative_order_and_override_wins() -> None:
    probes = ActiveProbeResults(
        cached=True,
        completed=("da1", "xtversion", "width", "kitty-keyboard"),
        cursor_control=True,
        emoji_wide=False,
        ambiguous_width=AmbiguousWidth.WIDE,
        keyboard_protocol=KeyboardProtocol.KITTY,
        synchronized_output=True,
        hyperlinks=True,
        terminal_program="kitty 0.40",
    )
    options = DiscoveryOptions(
        color_level_override=ColorLevel.COLORS_16,
        probe_results=probes,
    )
    profile = discovered(
        environment={
            "TERM": "xterm-256color",
            "COLORTERM": "truecolor",
            "TERM_PROGRAM": "environment-only",
            "LANG": "C.UTF-8",
            "NO_COLOR": "",
        },
        terminfo=TerminfoHints(
            available=True,
            colors=256,
            cursor_control=True,
            italic=False,
            mouse=True,
        ),
        probes=probes,
        options=options,
    )
    assert profile.color.level is ColorLevel.COLORS_16
    assert not profile.color.no_color
    assert not profile.attributes.italic
    assert profile.input.mouse is MouseMode.SGR_1006
    assert profile.input.keyboard_protocol is KeyboardProtocol.KITTY
    assert profile.unicode.utf8
    assert not profile.unicode.emoji_wide
    assert profile.unicode.ambiguous_width is AmbiguousWidth.WIDE
    assert profile.terminal.program == "kitty 0.40"
    assert profile.output.synchronized_output
    assert profile.output.hyperlinks
    assert profile.discovery.sources == (
        "terminfo",
        "env",
        "profile-db",
        "probe-cache",
        "override",
    )


def test_dumb_terminal_cannot_be_upgraded_by_environment_or_probe() -> None:
    profile = discovered(
        environment={
            "TERM": "dumb",
            "COLORTERM": "truecolor",
            "LANG": "C.UTF-8",
        },
        probes=ActiveProbeResults(
            enabled=True,
            completed=("da1", "xtversion", "kitty-keyboard"),
            cursor_control=True,
            keyboard_protocol=KeyboardProtocol.KITTY,
            synchronized_output=True,
            terminal_program="kitty",
        ),
    )
    assert profile.color.level is ColorLevel.MONO
    assert not profile.output.cursor_control
    assert not profile.output.cursor_shape
    assert not profile.output.synchronized_output
    assert profile.input.mouse is MouseMode.NONE
    assert not profile.input.bracketed_paste
    assert profile.input.keyboard_protocol is KeyboardProtocol.LEGACY


def test_bundled_multiplexer_and_vt_profiles_are_conservative() -> None:
    tmux = discovered(environment={"TERM": "tmux-256color"})
    assert tmux.color.level is ColorLevel.COLORS_256
    assert tmux.input.mouse is MouseMode.SGR_1006
    assert not tmux.output.synchronized_output
    assert tmux.output.clipboard.value == "none"
    vt = discovered(environment={"TERM": "vt100"})
    assert vt.color.level is ColorLevel.MONO
    assert not vt.output.cursor_shape


def test_probe_parser_consumes_only_exact_replies_and_preserves_input() -> None:
    source = (
        b"user"
        b"\x1b[?1;2c"
        b"\x1bP>|kitty 0.40\x1b\\"
        b"\x1b[1;3R\x1b[1;4R"
        b"\x1b[?1u"
        b"\x1b[31m"
        b"tail"
    )
    run = parse_probe_responses(source, width_requested=True)
    assert run.results.completed == (
        "da1",
        "xtversion",
        "width",
        "kitty-keyboard",
    )
    assert run.results.cursor_control
    assert run.results.terminal_program == "kitty 0.40"
    assert run.results.synchronized_output
    assert run.results.hyperlinks
    assert run.results.emoji_wide
    assert run.results.ambiguous_width is AmbiguousWidth.NARROW
    assert run.results.keyboard_protocol is KeyboardProtocol.KITTY
    assert run.preserved_input == b"user\x1b[31mtail"
    assert probe_query(width=True).endswith(b"\x1b[?u")
    assert "😀".encode() in probe_query(width=True)


def test_probe_parser_rejects_spoofed_or_incomplete_responses() -> None:
    unsafe = b"\x1bP>|bad\x07name\x1b\\\x1b[?x\x1bP>|incomplete"
    run = parse_probe_responses(unsafe, width_requested=False)
    assert run.results.completed == ()
    assert run.preserved_input == unsafe
    with pytest.raises(ValueError):
        parse_probe_responses(b"x" * (64 * 1024 + 1), width_requested=False)


def test_probe_cache_is_atomic_bounded_and_rejects_unsafe_files(
    tmp_path: Path,
) -> None:
    cache = tmp_path / "private" / "terminal-probes.json"
    results = ActiveProbeResults(
        enabled=True,
        completed=("da1", "kitty-keyboard"),
        cursor_control=True,
        keyboard_protocol=KeyboardProtocol.KITTY,
    )
    store_probe_cache(cache, "xterm-256color", results)
    selected = load_probe_cache(cache, "xterm-256color")
    assert selected is not None
    assert selected.cached
    assert not selected.enabled
    assert selected.completed == ("da1", "kitty-keyboard")
    assert selected.keyboard_protocol is KeyboardProtocol.KITTY
    assert not list(cache.parent.glob("*.tmp.*"))

    os.chmod(cache, 0o666)
    assert load_probe_cache(cache, "xterm-256color") is None
    os.chmod(cache, 0o600)
    cache.write_text(json.dumps({"version": 2, "entries": {}}))
    assert load_probe_cache(cache, "xterm-256color") is None
    assert load_probe_cache(cache, "x" * 257) is None


def test_clicolor_force_forces_color_past_no_color() -> None:
    profile = discovered(
        environment={
            "TERM": "xterm-256color",
            "NO_COLOR": "1",
            "CLICOLOR_FORCE": "1",
        },
        terminfo=TerminfoHints(
            available=True,
            colors=256,
            cursor_control=True,
            italic=False,
            mouse=True,
        ),
    )
    assert profile.color.level is ColorLevel.COLORS_256
    assert not profile.color.no_color


def test_clicolor_force_zero_value_is_absent() -> None:
    profile = discovered(
        environment={
            "TERM": "xterm-256color",
            "NO_COLOR": "1",
            "CLICOLOR_FORCE": "0",
        },
    )
    assert profile.color.level is ColorLevel.MONO
    assert profile.color.no_color


def test_clicolor_force_does_not_beat_the_dumb_terminal_contract() -> None:
    profile = discovered(
        environment={"TERM": "dumb", "CLICOLOR_FORCE": "1"},
    )
    assert profile.color.level is ColorLevel.MONO
    assert not profile.color.no_color
    assert not profile.output.cursor_control
