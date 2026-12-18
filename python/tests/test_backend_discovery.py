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
    PixelSize,
    TerminfoHints,
    discover_profile,
)
from avui.backend.discovery import AvuiColorsWarning, parse_avui_colors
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


def test_avui_colors_spellings_feed_the_override_slot_and_record_source() -> None:
    # AVUI-BCK-021: AVUI_COLORS fills the color_level_override slot when
    # the programmatic slot is free; the override source is recorded.
    for spelling, level in (
        ("mono", ColorLevel.MONO),
        ("8", ColorLevel.COLORS_8),
        ("16", ColorLevel.COLORS_16),
        ("256", ColorLevel.COLORS_256),
        ("truecolor", ColorLevel.TRUECOLOR),
    ):
        profile = discovered(
            environment={"TERM": "xterm-256color", "AVUI_COLORS": spelling}
        )
        assert profile.color.level is level, spelling
        assert not profile.color.no_color
        assert profile.discovery.sources[-1] == "override", spelling

    # The programmatic slot outranks the environment spelling and the
    # shared slot appends the override source only once.
    profile = discovered(
        environment={"TERM": "xterm-256color", "AVUI_COLORS": "8"},
        options=DiscoveryOptions(color_level_override=ColorLevel.COLORS_16),
    )
    assert profile.color.level is ColorLevel.COLORS_16
    assert profile.discovery.sources.count("override") == 1

    # No AVUI_COLORS: discovery is untouched and no override is recorded.
    profile = discovered(environment={"TERM": "xterm-256color"})
    assert profile.discovery.sources == ("profile-db",)


def test_no_color_outranks_avui_colors() -> None:
    # AVUI-BCK-021: an explicit disable beats an explicit enable, so
    # NO_COLOR keeps the monochrome level and records no override.
    profile = discovered(
        environment={
            "TERM": "xterm-256color",
            "NO_COLOR": "1",
            "AVUI_COLORS": "truecolor",
        }
    )
    assert profile.color.level is ColorLevel.MONO
    assert profile.color.no_color
    assert "override" not in profile.discovery.sources

    # CLICOLOR_FORCE outranks NO_COLOR (AVUI-STY-004) and thereby
    # re-opens the AVUI_COLORS channel above the forced level.
    profile = discovered(
        environment={
            "TERM": "xterm-256color",
            "NO_COLOR": "1",
            "CLICOLOR_FORCE": "1",
            "AVUI_COLORS": "8",
        }
    )
    assert profile.color.level is ColorLevel.COLORS_8
    assert not profile.color.no_color
    assert profile.discovery.sources[-1] == "override"


def test_invalid_avui_colors_falls_back_with_one_bounded_diagnostic() -> None:
    # AVUI-BCK-021: an invalid spelling never fails discovery — it falls
    # back to the discovered level with exactly one bounded diagnostic.
    with pytest.warns(AvuiColorsWarning) as recorded:
        profile = discovered(
            environment={
                "TERM": "xterm-256color",
                "AVUI_COLORS": "x" * 40,
            }
        )
    assert len(recorded) == 1
    message = str(recorded[0].message)
    assert "x" * 32 in message
    assert "x" * 33 not in message
    assert "mono|8|16|256|truecolor" in message
    assert profile.color.level is ColorLevel.COLORS_256
    assert "override" not in profile.discovery.sources

    # An empty spelling is just as invalid, and discovery still succeeds.
    with pytest.warns(AvuiColorsWarning):
        profile = discovered(
            environment={"TERM": "xterm-256color", "AVUI_COLORS": ""}
        )
    assert profile.color.level is ColorLevel.COLORS_256
    assert "override" not in profile.discovery.sources


def test_parse_avui_colors_validates_and_maps_spellings() -> None:
    for spelling, level in (
        ("mono", ColorLevel.MONO),
        ("8", ColorLevel.COLORS_8),
        ("16", ColorLevel.COLORS_16),
        ("256", ColorLevel.COLORS_256),
        ("truecolor", ColorLevel.TRUECOLOR),
    ):
        assert parse_avui_colors(spelling) is level
    assert parse_avui_colors("TRUECOLOR") is None
    assert parse_avui_colors("") is None
    with pytest.raises(TypeError):
        parse_avui_colors(8)  # type: ignore[arg-type]


def test_probe_mode_queries_and_replies_parse_exactly() -> None:
    # AVUI-BCK-017/AVUI-BCK-018: the DECRQSS/2048 block rides the query only when
    # requested; exact replies are consumed and everything else preserved.
    assert probe_query(width=True, modes=True) == (
        probe_query(width=True)[:-len(b"\x1b[?u")]
        + b"\x1b[?2026$p\x1b[?2048$p"
        + b"\x1b[?u"
    )
    assert b"$p" not in probe_query(width=True)
    source = (
        b"user"
        b"\x1b[?1;2c"
        b"\x1b[?2026;2$y"
        b"\x1b[?2048;1$y"
        b"\x1b[48;24;80;600;800t"
        b"\x1b[?1u"
        b"tail"
    )
    run = parse_probe_responses(source, width_requested=False, modes_requested=True)
    assert run.results.completed == ("da1", "kitty-keyboard", "modes")
    assert run.results.synchronized_output is True
    assert run.results.in_band_resize is True
    assert run.results.pixel_size == PixelSize(800, 600)
    assert run.preserved_input == b"usertail"

    # Gated off: the mode machinery never consumes without the request.
    gated = parse_probe_responses(source, width_requested=False)
    assert gated.results.completed == ("da1", "kitty-keyboard")
    assert b"\x1b[?2026;2$y" in gated.preserved_input
    assert b"\x1b[48;24;80;600;800t" in gated.preserved_input
    assert gated.results.in_band_resize is None
    assert gated.results.pixel_size is None

    # Only exact replies count; near-misses stay user input.
    malformed = (
        b"\x1b[?2025;1$y"
        b"\x1b[?2026;$y"
        b"\x1b[48;24;80;600t"
        b"\x1b[49;24;80;600;800t"
        b"\x1b[48;0;80;600;800t"
        b"\x1b[48;24;80;600;800;1t"
    )
    rejected = parse_probe_responses(malformed, width_requested=False, modes_requested=True)
    assert rejected.results.completed == ()
    assert rejected.preserved_input == malformed


def test_mode_reply_outranks_marker_and_marker_stays_fallback() -> None:
    # AVUI-BCK-017: the DECRQSS reply is authoritative in either arrival
    # order; without one, the marker inference still fills the gap.
    denied = (
        b"\x1bP>|kitty 0.40\x1b\\"
        b"\x1b[?2026;0$y"
    )
    run = parse_probe_responses(denied, width_requested=False, modes_requested=True)
    assert run.results.synchronized_output is False
    denied_first = (
        b"\x1b[?2026;4$y"
        b"\x1bP>|kitty 0.40\x1b\\"
    )
    rerun = parse_probe_responses(denied_first, width_requested=False, modes_requested=True)
    assert rerun.results.synchronized_output is False
    fallback = parse_probe_responses(
        b"\x1bP>|kitty 0.40\x1b\\", width_requested=False, modes_requested=True
    )
    assert fallback.results.synchronized_output is True


def test_probe_timeout_is_bounded_to_the_100ms_budget() -> None:
    # AVUI-BCK-017: the probe timeout may not exceed the 100 ms budget.
    assert DiscoveryOptions(probe_timeout_ms=100).probe_timeout_ms == 100
    with pytest.raises(ValueError):
        DiscoveryOptions(probe_timeout_ms=101)
    with pytest.raises(ValueError):
        DiscoveryOptions(probe_timeout_ms=-1)


def test_multiplexer_stamps_keep_in_band_resize_off_despite_probe_evidence() -> None:
    # AVUI-BCK-018: tmux/screen profiles never advertise the in-band
    # resize enable, even when the pane forwarded affirmative replies.
    evidence = ActiveProbeResults(
        enabled=True,
        completed=("da1", "modes"),
        in_band_resize=True,
        pixel_size=PixelSize(800, 600),
    )
    for term in ("tmux-256color", "screen-256color", "tmux", "screen"):
        profile = discovered(environment={"TERM": term}, probes=evidence)
        assert profile.size_capabilities.in_band_resize is False, term
        assert profile.size_capabilities.pixel_size is None, term
    affirming = discovered(
        environment={"TERM": "xterm-256color"}, probes=evidence
    )
    assert affirming.size_capabilities.in_band_resize is True
    assert affirming.size_capabilities.pixel_size == PixelSize(800, 600)
