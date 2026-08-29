from __future__ import annotations

import pytest

from avui.input import KeyError, make_chord, parse_key_chord


def test_key_chords_are_canonical_and_round_trip() -> None:
    assert make_chord("Enter").canonical == "Enter"
    assert make_chord("tab", ("shift",)).canonical == "Shift+Tab"
    assert make_chord("c", ("ctrl",)).canonical == "Ctrl+C"
    assert make_chord("Left", ("shift", "ctrl")).canonical == "Ctrl+Shift+Left"
    assert make_chord("spacebar").canonical == "Space"

    spellings = (
        "Enter",
        "Shift+Tab",
        "Ctrl+C",
        "F1",
        "F24",
        "Ctrl+Alt+Delete",
        "PageDown",
        "Ctrl+\\",
        "Alt+-",
        "Ctrl++",
    )
    assert tuple(parse_key_chord(item).canonical for item in spellings) == spellings
    assert parse_key_chord("+").canonical == "+"
    assert parse_key_chord("Ctrl+").canonical == "Ctrl++"


def test_key_chords_reject_unknown_or_malformed_names() -> None:
    for spelling in ("", "F25", "Banana", "Ctrl+Hyper+A", "Ctrl+++"):
        with pytest.raises(KeyError):
            parse_key_chord(spelling)
    with pytest.raises(KeyError):
        make_chord("A", ("hyper",))
    with pytest.raises(TypeError):
        make_chord("A", "ctrl")
