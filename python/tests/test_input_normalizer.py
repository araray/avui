"""Cross-language raw VT input normalization parity (AVUI-EVT-004/AVUI-EVT-005)."""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from avui.input import InputNormalizer, NormalizerConfig
from avui.runtime import Event, EventEmitter, VirtualClock


@dataclass(slots=True)
class Harness:
    clock: VirtualClock = field(default_factory=VirtualClock)
    sequence: int = 0
    normalizer: InputNormalizer = field(init=False)

    def __post_init__(self) -> None:
        emitter = EventEmitter(self.next_sequence, self.clock, "backend:test")
        self.normalizer = InputNormalizer(self.clock, emitter)

    def next_sequence(self) -> int:
        self.sequence += 1
        return self.sequence

    def feed(self, data: bytes) -> tuple[Event, ...]:
        return self.normalizer.feed(data).events


def configured(config: NormalizerConfig) -> tuple[InputNormalizer, VirtualClock]:
    clock = VirtualClock()
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    return InputNormalizer(
        clock, EventEmitter(next_sequence, clock, "backend:test"), config
    ), clock


def test_config_rejects_invalid_bounds_and_input_requires_bytes() -> None:
    with pytest.raises(ValueError):
        NormalizerConfig(esc_delay_ms=-1)
    with pytest.raises(ValueError):
        NormalizerConfig(paste_cap_bytes=0)
    with pytest.raises(ValueError):
        NormalizerConfig(max_sequence_bytes=0)
    harness = Harness()
    with pytest.raises(TypeError):
        harness.normalizer.feed("text")  # type: ignore[arg-type]


def test_printable_utf8_and_grapheme_clusters_are_complete() -> None:
    harness = Harness()
    events = harness.feed(b"hi")
    assert [event.type for event in events] == ["input.text", "input.text"]
    assert [event.payload["text"] for event in events] == ["h", "i"]
    assert harness.feed(b"\xf0\x9f") == ()
    assert harness.feed(b"\x98\x80")[0].payload["text"] == "😀"
    family = "👨‍👩‍👧".encode()
    events = harness.feed(family)
    assert len(events) == 1
    assert events[0].payload["text"] == "👨‍👩‍👧"


def test_reset_drops_partial_decoder_state_across_terminal_reacquisition() -> None:
    harness = Harness()
    assert harness.feed(b"\x1b") == ()
    assert harness.normalizer.esc_deadline_ms == 25
    harness.normalizer.reset()
    assert harness.normalizer.esc_deadline_ms is None
    harness.clock.advance_ms(25)
    assert harness.normalizer.poll_timeouts().events == ()
    event = harness.feed(b"x")[0]
    assert event.type == "input.text"
    assert event.payload["text"] == "x"


@pytest.mark.parametrize(
    ("data", "key"),
    [
        (b"\r", "Enter"),
        (b"\n", "Enter"),
        (b"\t", "Tab"),
        (b"\x7f", "Backspace"),
        (b"\0", "Ctrl+Space"),
        (b"\x01", "Ctrl+A"),
        (b"\x03", "Ctrl+C"),
        (b"\x1a", "Ctrl+Z"),
        (b"\x1c", "Ctrl+\\"),
    ],
)
def test_named_control_keys(data: bytes, key: str) -> None:
    event = Harness().feed(data)[0]
    assert event.type == "input.key.pressed"
    assert event.payload == {"key": key, "text": None, "repeat": False}


@pytest.mark.parametrize(
    ("data", "key"),
    [
        (b"\x1b[A", "Up"),
        (b"\x1b[B", "Down"),
        (b"\x1b[C", "Right"),
        (b"\x1b[D", "Left"),
        (b"\x1b[H", "Home"),
        (b"\x1b[F", "End"),
        (b"\x1b[Z", "Shift+Tab"),
        (b"\x1b[2~", "Insert"),
        (b"\x1b[3~", "Delete"),
        (b"\x1b[5~", "PageUp"),
        (b"\x1b[6~", "PageDown"),
        (b"\x1b[15~", "F5"),
        (b"\x1b[24~", "F12"),
        (b"\x1b[1;5A", "Ctrl+Up"),
        (b"\x1b[1;2D", "Shift+Left"),
        (b"\x1b[3;4~", "Alt+Shift+Delete"),
        (b"\x1b[1;8H", "Ctrl+Alt+Shift+Home"),
        (b"\x1bOP", "F1"),
        (b"\x1bOQ", "F2"),
        (b"\x1bOR", "F3"),
        (b"\x1bOS", "F4"),
    ],
)
def test_csi_and_ss3_function_keys(data: bytes, key: str) -> None:
    assert Harness().feed(data)[0].payload["key"] == key


def test_kitty_keyboard_text_keys_associated_text_repeat_and_release() -> None:
    harness = Harness()
    event = harness.feed(b"\x1b[97u")[0]
    assert event.type == "input.text" and event.payload["text"] == "a"
    event = harness.feed(b"\x1b[97;5u")[0]
    assert event.payload["key"] == "Ctrl+A"
    event = harness.feed(b"\x1b[57352;1:2u")[0]
    assert event.payload["key"] == "Up" and event.payload["repeat"] is True
    event = harness.feed(b"\x1b[57368;3u")[0]
    assert event.payload["key"] == "Alt+F5"
    event = harness.feed(b"\x1b[101;1;101:769u")[0]
    assert event.type == "input.text" and event.payload["text"] == "é"
    assert harness.feed(b"\x1b[97;1:3u") == ()
    assert harness.feed(b"\x1b[999999999999999999999u") == ()
    assert harness.feed(b"\x1b[55296u") == ()


def test_kitty_associated_text_flag_gates_the_text_parameter() -> None:
    # AVUI-BCK-016: the associated-text parameter only decodes while the
    # flag-16 push is in force; with the flag off the same bytes decode as
    # an ordinary kitty key report.
    normalizer, _clock = configured(NormalizerConfig(kitty_associated_text=False))
    event = normalizer.feed(b"\x1b[97;5;97u").events[0]
    assert event.type == "input.key.pressed"
    assert event.payload["key"] == "Ctrl+A"
    event = normalizer.feed(b"\x1b[101;1;101:769u").events[0]
    assert event.type == "input.text" and event.payload["text"] == "e"
    harness = Harness()
    event = harness.feed(b"\x1b[97;5;97u")[0]
    assert event.type == "input.text" and event.payload["text"] == "a"
    with pytest.raises(TypeError):
        NormalizerConfig(kitty_associated_text=1)  # type: ignore[arg-type]


def test_escape_disambiguation_alt_chords_and_late_xtversion() -> None:
    harness = Harness()
    assert harness.feed(b"\x1b") == ()
    assert harness.normalizer.esc_deadline_ms == 25
    harness.clock.advance_ms(24)
    assert harness.normalizer.poll_timeouts().events == ()
    harness.clock.advance_ms(1)
    assert harness.normalizer.poll_timeouts().events[0].payload["key"] == "Esc"
    assert harness.feed(b"\x1bx")[0].payload["key"] == "Alt+X"
    assert harness.feed(b"\x1bX")[0].payload["key"] == "Alt+Shift+X"
    assert harness.feed(b"\x1bP>|kitty(0.42)\x1b\\") == ()
    assert harness.feed(b"\x1bP") == ()
    harness.clock.advance_ms(25)
    assert harness.normalizer.poll_timeouts().events[0].payload["key"] == "Alt+P"


def test_held_csi_times_out_to_escape_then_text() -> None:
    harness = Harness()
    assert harness.feed(b"\x1b[1") == ()
    harness.clock.advance_ms(30)
    events = harness.normalizer.poll_timeouts().events
    assert [
        event.payload.get("key") or event.payload.get("text") for event in events
    ] == [
        "Esc",
        "[",
        "1",
    ]


def test_bracketed_paste_is_atomic_bounded_and_split_safe() -> None:
    harness = Harness()
    assert harness.feed(b"\x1b[200~hello ") == ()
    assert harness.feed(b"world\x1b[20") == ()
    events = harness.feed(b"1~")
    assert len(events) == 1
    assert events[0].type == "input.paste"
    assert events[0].payload == {
        "text": "hello world",
        "size": 11,
        "truncated": False,
    }

    normalizer, _clock = configured(NormalizerConfig(paste_cap_bytes=4))
    event = normalizer.feed(b"\x1b[200~abcdefgh\x1b[201~").events[0]
    assert event.payload == {"text": "abcd", "size": 8, "truncated": True}


def test_sgr_and_x10_mouse_with_motion_coalescing() -> None:
    harness = Harness()
    event = harness.feed(b"\x1b[<0;5;3M")[0]
    assert event.type == "input.mouse.pressed"
    assert event.payload["button"] == "left"
    assert (event.payload["x"], event.payload["y"]) == (4, 2)
    assert harness.feed(b"\x1b[<0;5;3m")[0].type == "input.mouse.released"
    event = harness.feed(b"\x1b[<64;1;1M")[0]
    assert event.type == "input.mouse.wheel" and event.payload["delta_y"] == 1
    event = harness.feed(b"\x1b[<16;2;2M")[0]
    assert event.modifiers == ("ctrl",)

    events = harness.feed(b"\x1b[<35;1;1M\x1b[<35;2;1M\x1b[<35;3;1M")
    assert len(events) == 1
    assert events[0].type == "input.mouse.moved"
    assert events[0].payload["x"] == 2

    event = harness.feed(b"\x1b[M" + bytes((32, 42, 36)))[0]
    assert event.type == "input.mouse.pressed"
    assert event.payload["button"] == "left"
    assert (event.payload["x"], event.payload["y"]) == (9, 3)


def test_invalid_utf8_c1_and_unknown_sequences_are_dropped_boundedly() -> None:
    harness = Harness()
    assert harness.feed(b"\xff") == ()
    assert harness.feed("\u0085".encode()) == ()
    assert harness.feed(b"\x1b[999~") == ()
    normalizer, _clock = configured(NormalizerConfig(max_sequence_bytes=8))
    events = normalizer.feed(b"\x1b[123456789").events
    assert "".join(event.payload["text"] for event in events) == "[123456789"
    assert not normalizer.holding


def test_end_of_input_flushes_held_escape_and_requests_shutdown() -> None:
    harness = Harness()
    assert harness.feed(b"\x1b") == ()
    result = harness.normalizer.end_of_input()
    assert result.shutdown_requested is True
    assert result.events[0].payload["key"] == "Esc"


def test_pixel_mouse_configuration_validates_clamps_and_resets() -> None:
    harness = Harness()
    with pytest.raises(ValueError):
        harness.normalizer.configure_pixel_mouse(0, 600, 80, 24)
    with pytest.raises(ValueError):
        harness.normalizer.configure_pixel_mouse(800, 600, 80, 0)
    with pytest.raises(ValueError):
        harness.normalizer.configure_pixel_mouse(800.0, 600, 80, 24)

    harness.normalizer.configure_pixel_mouse(800, 600, 80, 24)
    event = harness.feed(b"\x1b[<0;400;300M")[0]
    assert event.type == "input.mouse.pressed"
    assert (event.payload["x"], event.payload["y"]) == (39, 11)
    assert event.payload["pixel"] == {"x": 399, "y": 299}

    # Off-size reports clamp to the reported geometry (BCK-019).
    event = harness.feed(b"\x1b[<0;9999;9999M")[0]
    assert (event.payload["x"], event.payload["y"]) == (79, 23)
    assert event.payload["pixel"] == {"x": 799, "y": 599}

    # Motion coalescing keeps the pixel payload of the surviving event.
    events = harness.feed(b"\x1b[<35;10;10M\x1b[<35;900;900M")
    assert len(events) == 1
    assert events[0].payload["pixel"] == {"x": 799, "y": 599}
    assert events[0].payload["x"] == 79

    harness.normalizer.clear_pixel_mouse()
    event = harness.feed(b"\x1b[<0;400;300M")[0]
    assert (event.payload["x"], event.payload["y"]) == (399, 299)
    assert "pixel" not in event.payload

    # reset() drops pixel bounds with the rest of the decoder state.
    harness.normalizer.configure_pixel_mouse(800, 600, 80, 24)
    harness.normalizer.reset()
    event = harness.feed(b"\x1b[<0;400;300M")[0]
    assert "pixel" not in event.payload
