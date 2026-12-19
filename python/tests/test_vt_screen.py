"""Python mirror of the C++ VtScreen suite (AVUI-TEST-041).

Same feed bytes, same expected band strings: the cross-language
consistency proof for the VT projection, SGR style tracking, and
region band extraction. Mirrors ``cpp/tests/test_testing_surface.cc``.
"""

from __future__ import annotations

from avui.core import Point, Rect, Size
from avui.render import Attr, Color, Style
from avui.testing import VtScreen


def test_primary_screen_text_is_dropped() -> None:
    screen = VtScreen(Size(10, 2))
    assert screen.alternate is False
    assert screen.cursor_visible is True
    screen.feed(b"primary text")
    assert screen.plain_text() == "\n"
    screen.feed(b"\x1b[?1049h")
    assert screen.alternate is True
    screen.feed(b"alt\r")
    assert screen.plain_text() == "alt\n"
    screen.feed(b"\x1b[?1049l")
    assert screen.alternate is False
    screen.feed(b"dropped")
    assert screen.plain_text() == "alt\n"


def test_alternate_screen_clears_and_homes() -> None:
    screen = VtScreen(Size(10, 3))
    screen.feed(b"\x1b[?1049h")
    assert screen.alternate is True
    assert screen.cursor == Point(0, 0)
    assert screen.plain_text() == "\n\n"
    screen.feed(b"hello\n")
    assert screen.plain_text() == "hello\n\n"


def test_cursor_addressing_and_visibility() -> None:
    screen = VtScreen(Size(10, 3))
    screen.feed(b"\x1b[?1049h")
    screen.feed(b"hello\r")
    assert screen.plain_text() == "hello\n\n"
    screen.feed(b"\x1b[2;5H")
    assert screen.cursor == Point(4, 1)
    screen.feed(b"\x1b[?25l")
    assert screen.cursor_visible is False
    screen.feed(b"\x1b[?25h")
    assert screen.cursor_visible is True


def test_cursor_home_defaults_and_validation() -> None:
    screen = VtScreen(Size(10, 3))
    screen.feed(b"\x1b[?1049h")
    screen.feed(b"\x1b[5H")
    assert screen.cursor == Point(0, 4)
    screen.feed(b"\x1b[;7H")
    assert screen.cursor == Point(6, 0)
    screen.feed(b"\x1b[H")
    assert screen.cursor == Point(0, 0)
    # Complete H tokens with non-numeric fields fail validation: the cursor
    # stays put and nothing is written.
    screen.feed(b"\x1b[?5H")
    assert screen.cursor == Point(0, 0)
    screen.feed(b"\x1b[2;?5H")
    assert screen.cursor == Point(0, 0)
    screen.feed(b"row\r")
    assert screen.plain_text() == "row\n\n"
    screen.feed(b"\x1b[2J")
    assert screen.plain_text() == "\n\n"


def test_incomplete_tokens_are_retained_until_complete() -> None:
    screen = VtScreen(Size(5, 2))
    screen.feed(b"\x1b[?1049h")
    screen.feed(b"hel")
    assert screen.plain_text() == "\n"
    screen.feed(b"lo\x1b[?25l")
    assert screen.plain_text() == "hello\n"
    assert screen.cursor_visible is False


def test_malformed_tokens_are_retained_forever() -> None:
    screen = VtScreen(Size(5, 2))
    screen.feed(b"\x1b[?1049h")
    screen.feed(b"\x1b[ ?5h")
    screen.feed(b"ignored")
    screen.feed(b"\x1b[?25l")
    assert screen.plain_text() == "\n"
    assert screen.cursor_visible is True


def test_osc_forms_are_consumed() -> None:
    screen = VtScreen(Size(8, 1))
    screen.feed(b"\x1b[?1049h")
    screen.feed(b"\x1b]0;bel-form\x07")
    screen.feed(b"\x1b]0;esc-form\x1b\\")
    screen.feed(b"tail\r")
    assert screen.plain_text() == "tail"


def test_two_byte_escapes_are_consumed() -> None:
    screen = VtScreen(Size(8, 1))
    screen.feed(b"\x1b[?1049h")
    screen.feed(b"\x1bM")
    screen.feed(b"ok\r")
    assert screen.plain_text() == "ok"


def test_sgr_style_is_tracked_and_stamped() -> None:
    screen = VtScreen(Size(10, 4))
    screen.feed(b"\x1b[?1049h")
    screen.feed(b"\x1b[1;31mHi")
    assert screen.style.attrs == Attr.BOLD
    assert screen.style.fg == Color.named(1)
    screen.feed(b"\x1b[0;38;5;196mYo")
    screen.feed(b"\x1b[4mZ")
    screen.feed(b"\x1b[48;2;10;20;30mW\r")
    assert screen.plain_text() == "HiYoZW\n\n\n"

    row = Rect(Point(0, 0), Size(10, 1))
    assert screen.region_foreground_codes(row) == "1 1 ic4 ic4 ic4 ic4"
    assert screen.region_background_codes(row) == ". . . . . r0a141e"
    assert screen.region_attribute_codes(row) == "001 001 000 000 008 008"

    # A sub-rect band projects only its own cells.
    sub = Rect(Point(2, 0), Size(2, 1))
    assert screen.region_text(sub) == "Yo"
    assert screen.region_foreground_codes(sub) == "ic4 ic4"
    assert screen.region_background_codes(sub) == ""
    assert screen.region_attribute_codes(sub) == ""

    # The full-screen text band equals plain_text().
    full = Rect(Point(), Size(10, 4))
    assert screen.region_text(full) == screen.plain_text()


def test_sgr_style_persists_across_clear() -> None:
    screen = VtScreen(Size(10, 4))
    screen.feed(b"\x1b[?1049h")
    screen.feed(b"\x1b[0;38;5;196;48;2;10;20;30mW\r")
    before = screen.style
    screen.feed(b"\x1b[2J")  # clear resets cells, never the style
    assert screen.style == before
    screen.feed(b"\x1b[H")
    screen.feed(b"Q\r")
    assert screen.plain_text() == "Q\n\n\n"
    row = Rect(Point(0, 0), Size(10, 1))
    assert screen.region_foreground_codes(row) == "ic4"
    assert screen.region_background_codes(row) == "r0a141e"
    assert screen.region_attribute_codes(row) == ""


def test_sgr_tracked_outside_alternate_and_bare_reset() -> None:
    screen = VtScreen(Size(10, 2))
    screen.feed(b"\x1b[31m")  # tracked even before the alternate screen
    assert screen.style.fg == Color.named(1)
    screen.feed(b"\x1b[?1049h")
    screen.feed(b"\x1b[?1049l")
    screen.feed(b"\x1b[92m")  # bright green fg, still tracked
    assert screen.style.fg == Color.named(10)
    screen.feed(b"\x1b[101m")  # bright red bg
    assert screen.style.bg == Color.named(9)
    screen.feed(b"\x1b[m")  # bare SGR: reset to terminal default
    assert screen.style == Style()


def test_wide_grapheme_bands_count_lead_cells_only() -> None:
    screen = VtScreen(Size(10, 2))
    screen.feed(b"\x1b[?1049h\x1b[38;5;196m\xe6\x97\xa5\r")  # 日
    assert screen.plain_text() == "\u65e5\n"
    row = Rect(Point(0, 0), Size(10, 1))
    # One foreground token for the two-column footprint; the continuation
    # cell contributes none, so the default-only tail trims to nothing.
    assert screen.region_foreground_codes(row) == "ic4"
    assert screen.region_attribute_codes(row) == ""
    assert screen.region_background_codes(row) == ""


def test_region_bands_clip_and_trim() -> None:
    screen = VtScreen(Size(10, 2))
    screen.feed(b"\x1b[?1049h\x1b[38;5;196m\xe6\x97\xa5\r")
    # Fully outside: empty.
    far = Rect(Point(20, 20), Size(2, 2))
    assert screen.region_text(far) == ""
    assert screen.region_foreground_codes(far) == ""
    # Negative origin clips to the screen; the wide lead cell lands inside.
    negative = Rect(Point(-3, -2), Size(5, 5))
    assert screen.region_text(negative) == "\u65e5\n"
    # Overhang past the right edge clips to the two blank columns.
    edge = Rect(Point(8, 0), Size(5, 1))
    assert screen.region_text(edge) == ""
    assert screen.region_foreground_codes(edge) == ""
    # Zero-sized rects are empty.
    empty = Rect(Point(2, 0), Size(0, 3))
    assert screen.region_text(empty) == ""
