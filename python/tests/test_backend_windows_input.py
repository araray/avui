from __future__ import annotations

import pytest

from avui.backend import BackendError, MouseMode
from avui.backend._windows_input import (
    WindowsInputTranslator,
    WindowsKey,
    WindowsModifier,
    WindowsMouseButton,
    WindowsMouseEvent,
)
from avui.input import InputNormalizer
from avui.runtime import EventEmitter, VirtualClock


def test_unicode_named_keys_modifiers_and_repeats() -> None:
    input_ = WindowsInputTranslator()
    input_.push_key(True, 1, WindowsKey.OTHER, ord("a"), WindowsModifier.NONE)
    input_.push_key(True, 2, WindowsKey.UP, 0, WindowsModifier.CONTROL)
    input_.push_key(
        True,
        1,
        WindowsKey.F1,
        0,
        WindowsModifier.SHIFT | WindowsModifier.ALT,
    )
    input_.push_key(True, 1, WindowsKey.F24, 0, WindowsModifier.CONTROL)
    input_.push_key(True, 1, WindowsKey.TAB, 0, WindowsModifier.SHIFT)
    input_.push_key(True, 1, WindowsKey.ENTER, 0, WindowsModifier.CONTROL)
    input_.push_key(True, 1, WindowsKey.SPACE, 0, WindowsModifier.CONTROL)
    input_.push_key(
        True,
        1,
        WindowsKey.SPACE,
        0,
        WindowsModifier.ALT | WindowsModifier.CONTROL,
    )
    expected = (
        b"a\x1b[1;5A\x1b[1;5A\x1b[1;4P\x1b[38;5~\x1b[Z"
        b"\x1b[57345;5u\0\x1b\0"
    )
    assert input_.take(4096) == expected
    assert not input_.has_bytes


def test_surrogate_pairs_alt_gr_and_malformed_utf16() -> None:
    input_ = WindowsInputTranslator()
    input_.push_key(True, 1, WindowsKey.OTHER, 0xD83D, WindowsModifier.NONE)
    input_.push_key(True, 1, WindowsKey.OTHER, 0xDE00, WindowsModifier.NONE)
    input_.push_key(
        True,
        1,
        WindowsKey.OTHER,
        ord("é"),
        WindowsModifier.ALT | WindowsModifier.CONTROL | WindowsModifier.ALT_GR,
    )
    input_.push_key(True, 1, WindowsKey.OTHER, 0xD800, WindowsModifier.NONE)
    input_.push_key(True, 1, WindowsKey.LEFT, 0, WindowsModifier.NONE)
    assert input_.take(4096) == "😀é�\x1b[D".encode()


# Covers AVUI-RUN-012 (Windows half): with no signals, console input
# records (mouse, focus, resize) replace signal-based notification and
# are mode-gated by the translator.
def test_mouse_focus_and_resize_are_mode_gated() -> None:
    input_ = WindowsInputTranslator()
    input_.push_mouse(
        WindowsMouseEvent.BUTTON,
        4,
        2,
        WindowsMouseButton.LEFT,
        0,
        WindowsModifier.CONTROL,
    )
    input_.push_focus(True)
    assert not input_.has_bytes

    input_.set_modes(True, MouseMode.SGR_1006)
    input_.push_mouse(
        WindowsMouseEvent.BUTTON,
        4,
        2,
        WindowsMouseButton.LEFT,
        0,
        WindowsModifier.CONTROL,
    )
    input_.push_mouse(
        WindowsMouseEvent.MOVE,
        5,
        2,
        WindowsMouseButton.LEFT,
        0,
        WindowsModifier.SHIFT,
    )
    input_.push_mouse(
        WindowsMouseEvent.BUTTON,
        5,
        2,
        WindowsMouseButton.NONE,
        0,
        WindowsModifier.CONTROL,
    )
    input_.push_mouse(
        WindowsMouseEvent.WHEEL_VERTICAL,
        5,
        2,
        WindowsMouseButton.LEFT,
        120,
        WindowsModifier.NONE,
    )
    input_.push_mouse(
        WindowsMouseEvent.WHEEL_HORIZONTAL,
        5,
        2,
        WindowsMouseButton.LEFT,
        -120,
        WindowsModifier.ALT,
    )
    input_.push_focus(True)
    input_.push_focus(False)
    input_.push_resize()
    assert input_.take(4096) == (
        b"\x1b[<16;5;3M\x1b[<36;6;3M\x1b[<16;6;3m"
        b"\x1b[<64;6;3M\x1b[<74;6;3M\x1b[I\x1b[O"
    )
    assert input_.take_resize()
    assert not input_.take_resize()


def test_all_named_keys_match_the_windows_console_contract() -> None:
    input_ = WindowsInputTranslator()
    expected = bytearray()
    letters = {
        WindowsKey.UP: "A",
        WindowsKey.DOWN: "B",
        WindowsKey.RIGHT: "C",
        WindowsKey.LEFT: "D",
        WindowsKey.HOME: "H",
        WindowsKey.END: "F",
    }
    for key, final in letters.items():
        input_.push_key(True, 1, key, 0, WindowsModifier.NONE)
        input_.push_key(True, 1, key, 0, WindowsModifier.SHIFT)
        expected.extend(f"\x1b[{final}\x1b[1;2{final}".encode("ascii"))

    tilde_codes = {
        WindowsKey.INSERT: 2,
        WindowsKey.DELETE: 3,
        WindowsKey.PAGE_UP: 5,
        WindowsKey.PAGE_DOWN: 6,
        WindowsKey.F5: 15,
        WindowsKey.F6: 17,
        WindowsKey.F7: 18,
        WindowsKey.F8: 19,
        WindowsKey.F9: 20,
        WindowsKey.F10: 21,
        WindowsKey.F11: 23,
        WindowsKey.F12: 24,
        WindowsKey.F13: 25,
        WindowsKey.F14: 26,
        WindowsKey.F15: 28,
        WindowsKey.F16: 29,
        WindowsKey.F17: 31,
        WindowsKey.F18: 32,
        WindowsKey.F19: 33,
        WindowsKey.F20: 34,
        WindowsKey.F21: 35,
        WindowsKey.F22: 36,
        WindowsKey.F23: 37,
        WindowsKey.F24: 38,
    }
    for key, code in tilde_codes.items():
        input_.push_key(True, 1, key, 0, WindowsModifier.NONE)
        input_.push_key(True, 1, key, 0, WindowsModifier.ALT)
        expected.extend(f"\x1b[{code}~\x1b[{code};3~".encode("ascii"))

    for index, key in enumerate(
        (WindowsKey.F1, WindowsKey.F2, WindowsKey.F3, WindowsKey.F4)
    ):
        final = chr(ord("P") + index)
        input_.push_key(True, 1, key, 0, WindowsModifier.NONE)
        input_.push_key(True, 1, key, 0, WindowsModifier.CONTROL)
        expected.extend(f"\x1bO{final}\x1b[1;5{final}".encode("ascii"))

    assert input_.take(len(expected) + 1) == bytes(expected)


def test_plain_functional_keys_key_up_zero_repeat_and_alt_text() -> None:
    input_ = WindowsInputTranslator()
    input_.push_key(False, 1, WindowsKey.OTHER, ord("x"), WindowsModifier.NONE)
    input_.push_key(True, 0, WindowsKey.OTHER, ord("x"), WindowsModifier.NONE)
    input_.push_key(True, 2, WindowsKey.TAB, 0, WindowsModifier.NONE)
    input_.push_key(True, 1, WindowsKey.ENTER, 0, WindowsModifier.NONE)
    input_.push_key(True, 1, WindowsKey.BACKSPACE, 0, WindowsModifier.NONE)
    input_.push_key(True, 1, WindowsKey.ESCAPE, 0, WindowsModifier.NONE)
    input_.push_key(True, 1, WindowsKey.OTHER, ord("x"), WindowsModifier.ALT)
    assert input_.take(100) == b"\t\t\r\x7f\x1b\x1bx"


def test_translated_stream_is_consumed_by_shared_input_normalizer() -> None:
    input_ = WindowsInputTranslator()
    input_.set_modes(True, MouseMode.SGR_1006)
    input_.push_key(True, 1, WindowsKey.OTHER, ord("é"), WindowsModifier.NONE)
    input_.push_key(True, 1, WindowsKey.UP, 0, WindowsModifier.CONTROL)
    input_.push_mouse(
        WindowsMouseEvent.BUTTON,
        4,
        2,
        WindowsMouseButton.LEFT,
        0,
        WindowsModifier.NONE,
    )
    input_.push_focus(True)

    clock = VirtualClock()
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    normalizer = InputNormalizer(
        clock,
        EventEmitter(next_sequence, clock, "backend:windows-console"),
    )
    events = normalizer.feed(input_.take(4096)).events
    assert [(event.type, event.payload) for event in events] == [
        ("input.text", {"text": "é"}),
        (
            "input.key.pressed",
            {"key": "Ctrl+Up", "text": None, "repeat": False},
        ),
        (
            "input.mouse.pressed",
            {
                "x": 4,
                "y": 2,
                "button": "left",
                "delta_x": 0,
                "delta_y": 0,
                "capture": False,
            },
        ),
    ]


def test_buffer_and_read_chunks_are_bounded_without_partial_sequences() -> None:
    input_ = WindowsInputTranslator()
    input_.push_key(True, 0xFFFF, WindowsKey.UP, 0, WindowsModifier.NONE)
    data = input_.take(WindowsInputTranslator.MAX_BUFFERED_BYTES)
    assert len(data) <= WindowsInputTranslator.MAX_BUFFERED_BYTES
    assert data.endswith(b"\x1b[A")
    assert input_.dropped_bytes > 0
    with pytest.raises(BackendError, match="input chunk bound must be positive"):
        input_.take(0)


def test_mouse_state_reset_clamping_and_multi_button_order() -> None:
    input_ = WindowsInputTranslator()
    input_.set_modes(False, MouseMode.X10)
    input_.push_mouse(
        WindowsMouseEvent.BUTTON,
        -4,
        -2,
        WindowsMouseButton.LEFT | WindowsMouseButton.RIGHT,
        0,
        WindowsModifier.NONE,
    )
    input_.push_mouse(
        WindowsMouseEvent.BUTTON,
        0,
        0,
        WindowsMouseButton.RIGHT,
        0,
        WindowsModifier.NONE,
    )
    input_.set_modes(False, MouseMode.NONE)
    input_.set_modes(False, MouseMode.SGR_1006)
    input_.push_mouse(
        WindowsMouseEvent.MOVE,
        0,
        0,
        WindowsMouseButton.NONE,
        0,
        WindowsModifier.NONE,
    )
    assert input_.take(100) == b"\x1b[<0;1;1M\x1b[<0;1;1m\x1b[<35;1;1M"


@pytest.mark.parametrize(
    ("call", "exception"),
    (
        (lambda value: value.set_modes(1, MouseMode.NONE), TypeError),
        (
            lambda value: value.push_key(
                True, -1, WindowsKey.OTHER, 0, WindowsModifier.NONE
            ),
            ValueError,
        ),
        (
            lambda value: value.push_key(
                True, 1, WindowsKey.OTHER, 0x10000, WindowsModifier.NONE
            ),
            ValueError,
        ),
        (
            lambda value: value.push_mouse(
                WindowsMouseEvent.MOVE,
                2**31,
                0,
                WindowsMouseButton.NONE,
                0,
                WindowsModifier.NONE,
            ),
            ValueError,
        ),
        (lambda value: value.push_focus(1), TypeError),
    ),
)
def test_typed_fact_boundary_rejects_invalid_values(
    call: object,
    exception: type[Exception],
) -> None:
    with pytest.raises(exception):
        assert callable(call)
        call(WindowsInputTranslator())
