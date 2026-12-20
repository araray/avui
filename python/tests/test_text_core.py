"""Python Unicode 15.1/text/Painter conformance and C++ corpus parity.

VS15/VS16 presentation-selector widths (AVUI-TXT-011); SGR spans in
the byte domain with declared index-domain conversion (AVUI-TXT-014).

Cursor conversions span byte/cell/codepoint/grapheme (AVUI-ARCH-006).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from avui.core import Point, Rect, Size
from avui.render import (
    Attr,
    Canvas,
    Cell,
    Color,
    PaintError,
    Painter,
    PainterMode,
    Style,
    sanitize_sgr,
)
from avui.text import (
    ByteIndex,
    CellIndex,
    CodePointIndex,
    ControlPolicy,
    DecodeStatus,
    GraphemeIndex,
    GraphemeSpan,
    PositionError,
    SanitizeOptions,
    TextPolicy,
    Utf8Decoder,
    byte_to_cell,
    byte_to_code_point,
    byte_to_grapheme,
    cell_to_byte,
    cell_to_grapheme,
    code_point_to_byte,
    code_point_to_grapheme,
    code_point_width,
    decode_one,
    decode_utf8,
    grapheme_clusters,
    grapheme_count,
    grapheme_spans,
    grapheme_to_byte,
    grapheme_to_cell,
    grapheme_to_code_point,
    grapheme_width,
    graphemes,
    is_valid_utf8,
    sanitize,
    text_width,
)


def test_grapheme_targeted_sequences() -> None:
    assert graphemes("hello") == ("h", "e", "l", "l", "o")
    assert graphemes("e\u0301") == ("e\u0301",)
    assert graphemes("\u0301x") == ("\u0301", "x")
    assert graphemes("a\r\nb") == ("a", "\r\n", "b")
    assert graphemes("🇦🇺🇧") == ("🇦🇺", "🇧")
    assert graphemes("👨‍👩‍👧‍👦") == ("👨‍👩‍👧‍👦",)
    assert graphemes("각") == ("각",)
    assert graphemes("\u0600a") == ("\u0600a",)
    assert graphemes("a\u0903") == ("a\u0903",)
    assert graphemes("a\ud800b") == ("a", "\ufffd", "b")


@pytest.mark.parametrize("text, expected", [
    ("", ()),
    ("\x00\t\x7f A", ("\x00", "\t", "\x7f", " ", "A")),
    ("\r\n\r\n\rA\n", ("\r\n", "\r\n", "\r", "A", "\n")),
])
def test_ascii_grapheme_count_and_offsets_agree_with_clusters(text: str, expected: tuple[str, ...]) -> None:
    assert graphemes(text) == expected
    assert grapheme_count(text) == len(expected)
    offset = 0
    for cluster, value in zip(grapheme_clusters(text), expected, strict=True):
        assert (cluster.byte_offset, cluster.codepoint_offset) == (offset, offset)
        assert (cluster.byte_length, cluster.codepoint_length) == (len(value), len(value))
        offset += len(value)


@pytest.mark.parametrize("convert", [str, str.encode])
def test_sanitize_ascii_preserves_text_and_still_processes_controls(convert) -> None:
    options = SanitizeOptions(control=ControlPolicy.DROP, tab_width=4)
    assert sanitize(convert("  draft --scope source.txt  "), options) == "  draft --scope source.txt  "
    assert sanitize(convert("a\t\x1b[31mb\x1b[0m\r\nc\x7f"), options) == "a   b\nc"


def test_sanitize_mixed_unicode_preserves_layout_and_removes_controls() -> None:
    text = "Review — e\u0301 👨‍👩‍👧‍👦\n次の行"
    assert sanitize(text) == text
    assert sanitize("你\t\x1b[31me\u0301\x1b[0m\r\n😀\x9f\ud800") == "你      e\u0301\n😀\ufffd\ufffd"


def _grapheme_break_case(line: str) -> tuple[str, list[int]] | None:
    body = line.split("#", 1)[0].strip()
    if not body:
        return None
    text: list[str] = []
    breaks: list[int] = []
    byte_offset = 0
    boundary = True
    for token in body.split():
        if token == "÷":
            boundary = True
        elif token == "×":
            boundary = False
        else:
            if boundary:
                breaks.append(byte_offset)
            character = chr(int(token, 16))
            text.append(character)
            byte_offset += len(character.encode("utf-8"))
            boundary = False
    breaks.append(byte_offset)
    return "".join(text), breaks


def test_full_unicode_15_1_grapheme_break_corpus() -> None:
    repository = Path(__file__).resolve().parents[2]
    corpus = repository / "cpp/tests/text/data/GraphemeBreakTest.txt"
    cases = 0
    for line_number, line in enumerate(
        corpus.read_text(encoding="utf-8").splitlines(), 1
    ):
        parsed = _grapheme_break_case(line)
        if parsed is None:
            continue
        text, expected = parsed
        actual = [cluster.byte_offset for cluster in grapheme_clusters(text)]
        actual.append(len(text.encode("utf-8")))
        assert actual == expected, f"GraphemeBreakTest line {line_number}"
        cases += 1
    assert cases == 1187


def test_width_policy_matches_cpp_contract() -> None:
    assert code_point_width("a") == 1
    assert code_point_width("é") == 1
    assert code_point_width("é", TextPolicy(ambiguous_wide=True)) == 2
    assert code_point_width("·") == 1
    assert code_point_width("你") == 2
    assert code_point_width("Ａ") == 2
    assert code_point_width("あ") == 2
    assert code_point_width("\u0301") == 0
    assert code_point_width("\u200d") == 0
    assert code_point_width("\ufe0f") == 0
    assert code_point_width("\x1b") == 0
    assert code_point_width("😀") == 2
    assert code_point_width("😀", TextPolicy(emoji_wide=False)) == 1
    assert code_point_width("你", TextPolicy(utf8=False)) == 1
    assert code_point_width("\u0301", TextPolicy(ascii_only=True)) == 1


def test_grapheme_and_total_width_rules() -> None:
    assert grapheme_width("e\u0301") == 1
    assert grapheme_width("\u0301") == 0
    assert grapheme_width("👨‍👩") == 2
    assert grapheme_width("👨‍👩", TextPolicy(emoji_wide=False)) == 1
    assert grapheme_width("🇦🇺") == 2
    assert grapheme_width("☹") == 2
    assert grapheme_width("☹︎") == 1
    assert grapheme_width("#️⃣") == 2
    assert grapheme_width("#️⃣", TextPolicy(emoji_wide=False)) == 1
    assert text_width("ae\u0301你🇦🇺") == 6


def test_utf8_strict_decode_and_maximal_subparts() -> None:
    data = "aé你😀".encode()
    assert decode_one(data, 0).code_point == ord("a")
    assert decode_one(data, 1).length == 2
    assert decode_one(data, 3).length == 3
    assert decode_one(data, 6).length == 4
    assert decode_one(b"\xc0\x80").status is DecodeStatus.INVALID
    assert decode_one(b"\xed\xa0\x80").status is DecodeStatus.INVALID
    assert decode_one(b"\xf4\x90\x80\x80").status is DecodeStatus.INVALID
    assert decode_one(b"\xe4\xbd").status is DecodeStatus.TRUNCATED
    invalid = decode_one(b"\xe4\x82A")
    assert invalid.status is DecodeStatus.INVALID and invalid.length == 2
    assert is_valid_utf8("hello 你".encode())
    assert not is_valid_utf8(b"he\x80llo")
    assert decode_utf8(b"\xc0\xaf") == "\ufffd\ufffd"


def test_incremental_utf8_decoder() -> None:
    decoder = Utf8Decoder()
    assert decoder.feed(b"ab\xe4") == "ab"
    assert decoder.has_pending
    assert decoder.feed(b"\xbd") == ""
    assert decoder.feed(b"\xa0c") == "你c"
    assert not decoder.has_pending
    assert decoder.finish() == ""

    truncated = Utf8Decoder()
    assert truncated.feed(b"x\xf0\x9f") == "x"
    assert truncated.finish() == "\ufffd"
    overlong = Utf8Decoder()
    assert overlong.feed(b"\xe0") == ""
    assert overlong.feed(b"\x80") == "\ufffd\ufffd"


def test_sanitize_tabs_controls_and_invalid_utf8() -> None:
    assert sanitize("hello 你") == "hello 你"
    assert sanitize(b"a\tb") == "a       b"
    assert sanitize("你\tx") == "你      x"
    assert sanitize("a\nb\tc") == "a\nb       c"
    assert sanitize(b"a\x01b") == "a\ufffdb"
    assert sanitize(b"a\x7fb") == "a\ufffdb"
    assert sanitize(b"a\xc2\x85b") == "a\ufffdb"
    caret = SanitizeOptions(ControlPolicy.CARET_NOTATION)
    assert sanitize(b"a\x01b", caret) == "a^Ab"
    assert sanitize(b"a\x00b", caret) == "a^@b"
    assert sanitize(b"a\x7fb", caret) == "a^?b"
    assert sanitize(b"\xc0\xaf") == "\ufffd\ufffd"
    assert sanitize("a\ud800b") == "a\ufffdb"

    dropped = SanitizeOptions(
        control=ControlPolicy.DROP,
        preserve_tabs=True,
    )
    assert sanitize(b"a\x00\tb\r\nc", dropped) == "a\tb\nc"


def test_sanitize_strips_ansi_osc_and_string_sequences() -> None:
    assert sanitize(b"\x1b[31mred\x1b[0m") == "red"
    assert sanitize(b"a\x1b[2Kb") == "ab"
    assert sanitize(b"a\x1b[31") == "a"
    assert sanitize(b"a\x1b") == "a"
    assert sanitize(b"\x1b]0;evil\x07ok") == "ok"
    assert sanitize(b"\x1b]8;;http://x\x1b\\label\x1b]8;;\x1b\\") == "label"
    assert sanitize(b"a\x1b]8;;http://evil") == "a"
    assert sanitize(b"\x1bPq#0\x1b\\ok") == "ok"
    assert sanitize(b"\x1b(Bok") == "ok"
    assert sanitize(b"a\x1b\x0fb") == "a\ufffdb"


def test_styled_sanitize_maps_sgr_and_strips_everything_else() -> None:
    styled = sanitize_sgr(b"base\x1b[1;31mred\x1b[22;39m plain\x1b[104mblue-bg")
    assert styled.text == "basered plainblue-bg"
    assert len(styled.spans) == 4
    assert styled.spans[1].style.attrs & Attr.BOLD
    assert styled.spans[1].style.fg == Color.named(1)
    assert styled.spans[2].style.attrs == Attr.NONE
    assert styled.spans[3].style.bg == Color.named(12)

    colors = sanitize_sgr(b"\x1b[38;5;123;48;2;1;2;3mcolor\x1b[0mreset")
    assert colors.spans[0].style.fg == Color.indexed(123)
    assert colors.spans[0].style.bg == Color.rgb(1, 2, 3)
    assert colors.spans[1].style == Style()

    hostile = sanitize_sgr(b"a\x1b]52;c;secret\x07b\x1b[2Kc\x1bPpayload\x1b\\d\x1b(Be")
    assert hostile.text == "abcde"
    assert hostile.spans[0].byte_length == 5


_MIXED = "ae\u0301你🇦🇺👨‍👩\t"


def test_explicit_position_domain_conversions() -> None:
    assert byte_to_code_point(_MIXED, ByteIndex(4)).index == CodePointIndex(3)
    assert (
        byte_to_code_point(_MIXED, ByteIndex(5)).error is PositionError.MID_CODE_POINT
    )
    assert code_point_to_byte(_MIXED, CodePointIndex(9)).index == ByteIndex(26)
    assert byte_to_grapheme(_MIXED, ByteIndex(7)).index == GraphemeIndex(3)
    assert byte_to_grapheme(_MIXED, ByteIndex(11)).error is PositionError.MID_GRAPHEME
    assert byte_to_grapheme(_MIXED, ByteIndex(3)).error is PositionError.MID_CODE_POINT
    assert grapheme_to_byte(_MIXED, GraphemeIndex(6)).index == ByteIndex(27)
    assert (
        code_point_to_grapheme(_MIXED, CodePointIndex(2)).error
        is PositionError.MID_GRAPHEME
    )
    assert grapheme_to_code_point(_MIXED, GraphemeIndex(3)).index == CodePointIndex(4)
    assert code_point_to_byte("a\ud800b", CodePointIndex(2)).index == ByteIndex(4)


def test_position_cell_domain_and_policy() -> None:
    assert byte_to_cell(_MIXED, ByteIndex(4)).index == CellIndex(2)
    assert byte_to_cell(_MIXED, ByteIndex(7)).index == CellIndex(4)
    assert byte_to_cell(_MIXED, ByteIndex(15)).index == CellIndex(6)
    assert byte_to_cell(_MIXED, ByteIndex(27)).index == CellIndex(8)
    assert cell_to_byte(_MIXED, CellIndex(3)).index == ByteIndex(4)
    assert cell_to_byte(_MIXED, CellIndex(5)).index == ByteIndex(7)
    assert cell_to_grapheme(_MIXED, CellIndex(5)).index == GraphemeIndex(3)
    assert grapheme_to_cell(_MIXED, GraphemeIndex(4)).index == CellIndex(6)
    narrow = TextPolicy(emoji_wide=False)
    assert byte_to_cell(_MIXED, ByteIndex(15), narrow).index == CellIndex(5)
    assert byte_to_cell(_MIXED, ByteIndex(27), narrow).index == CellIndex(6)


def test_painter_clip_origin_and_wide_footprints() -> None:
    canvas = Canvas(Size(20, 5))
    painter = Painter(canvas, Rect.from_xywh(5, 2, 4, 2))
    red = Style(fg=Color.named(1))
    painter.put(Point(), "A", 1, red)
    painter.put(Point(3, 1), "B", 1, red)
    assert canvas.cell(Point(5, 2)).grapheme == "A"
    assert canvas.cell(Point(8, 3)).grapheme == "B"
    painter.put(Point(4, 0), "x", 1, red)
    painter.put(Point(3, 0), "你", 2, red)
    assert painter.dropped_writes == 2
    assert canvas.cell(Point(8, 2)) == Cell.blank()


def test_painter_fill_strict_subpaint_and_local_coordinates() -> None:
    canvas = Canvas(Size(8, 3))
    reverse = Style(attrs=Attr.REVERSE)
    painter = Painter(canvas, Rect.from_xywh(2, 1, 4, 2))
    painter.fill(Rect.from_xywh(-2, -1, 8, 4), reverse)
    assert painter.dropped_writes == 24
    assert canvas.cell(Point(2, 1)).style == reverse
    assert canvas.cell(Point(1, 1)).style == Style()

    strict = Painter(canvas, canvas.bounds, PainterMode.STRICT)
    child = strict.sub_painter(Rect.from_xywh(2, 1, 2, 1))
    with pytest.raises(PaintError):
        child.put(Point(), "x", 1)
    local = strict.local_painter(Rect.from_xywh(3, 1, 2, 1))
    local.put(Point(), "a", 1)
    local.put(Point(1, 0), "b", 1)
    assert canvas.cell(Point(3, 1)).grapheme == "a"
    assert canvas.cell(Point(4, 1)).grapheme == "b"


def test_painter_write_text_segments_before_width_and_paints_atomically() -> None:
    canvas = Canvas(Size(12, 1))
    painter = Painter(canvas, canvas.bounds)
    painter.write_text(Point(), "e\u0301你👨‍👩", Style())
    assert canvas.cell(Point(0, 0)).grapheme == "e\u0301"
    assert canvas.cell(Point(1, 0)).grapheme == "你"
    assert canvas.cell(Point(2, 0)).continuation
    assert canvas.cell(Point(3, 0)).grapheme == "👨‍👩"
    assert canvas.cell(Point(4, 0)).continuation


def test_grapheme_spans_offset_width_sum() -> None:
    spans = grapheme_spans("ae\u0301你🇦🇺")
    assert isinstance(spans[0], GraphemeSpan)
    assert [(s.byte_offset, s.byte_length, s.width) for s in spans] == [
        (0, 1, 1),   # "a"
        (1, 3, 1),   # "e" + combining acute
        (4, 3, 2),   # 你
        (7, 8, 2),   # regional-indicator flag
    ]
    assert spans[-1].byte_offset + spans[-1].byte_length == 15
    assert sum(s.width for s in spans) == text_width("ae\u0301你🇦🇺") == 6
    assert grapheme_spans("") == ()


def test_grapheme_spans_cluster_shapes() -> None:
    crlf = grapheme_spans("a\r\nb")
    assert [(s.byte_offset, s.byte_length, s.width) for s in crlf] == [
        (0, 1, 1),
        (1, 2, 0),  # CRLF is one zero-width cluster
        (3, 1, 1),
    ]
    assert [(s.byte_length, s.width) for s in grapheme_spans("😀")] == [(4, 2)]
    assert grapheme_spans("#\ufe0f\u20e3")[0].width == 2
    assert grapheme_spans("☹\ufe0e")[0].width == 1
    narrow = TextPolicy(emoji_wide=False)
    assert grapheme_spans("🇦🇺", narrow)[0].width == 1
    assert grapheme_spans("#\ufe0f\u20e3", narrow)[0].width == 1


def test_grapheme_spans_ill_formed_maximal_subparts() -> None:
    # An invalid maximal subpart spans its full byte extent (regression:
    # the span length used to be 1 while the walk advanced by the
    # subpart extent), so later spans keep correct offsets.
    spans = grapheme_spans(b"a\xe1\x80b")
    assert [(s.byte_offset, s.byte_length, s.width) for s in spans] == [
        (0, 1, 1),
        (1, 2, 1),  # E1 80 subpart -> U+FFFD, one cell
        (3, 1, 1),
    ]
    spans = grapheme_spans(b"a\xf0\x90\x80c")
    assert [(s.byte_offset, s.byte_length, s.width) for s in spans] == [
        (0, 1, 1),
        (1, 3, 1),  # F0 90 80 subpart -> U+FFFD, one cell
        (4, 1, 1),
    ]
    # A surrogate lead stops at the lead alone (the second byte fails the
    # range check), so the walk emits one U+FFFD per byte.
    spans = grapheme_spans(b"a\xed\xa0\x80c")
    assert [(s.byte_offset, s.byte_length, s.width) for s in spans] == [
        (0, 1, 1),
        (1, 1, 1),
        (2, 1, 1),
        (3, 1, 1),
        (4, 1, 1),
    ]
    # The str path (lone surrogate -> one U+FFFD) agrees with a well-formed
    # U+FFFD in the bytes path.
    assert [(s.byte_offset, s.byte_length, s.width) for s in grapheme_spans("a\ud800b")] == [
        (0, 1, 1),
        (1, 3, 1),
        (4, 1, 1),
    ]
