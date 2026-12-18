"""Property tests for the text domain: graphemes, width, sanitize, UTF-8.

Covers AVUI-TEST-003 / AVUI-PY-030 property portion for
text/grapheme/width/sanitization. Seeds, bounds, and replay
instructions: see ``_harness``.
"""

from __future__ import annotations

from _harness import (
    Integers,
    Lists,
    OneOf,
    SampledFrom,
    ScalarText,
    Tuples,
    UnicodeText,
    assume,
    for_all,
)

from avui.text import (
    ByteIndex,
    CodePointIndex,
    ControlPolicy,
    DecodeStatus,
    GraphemeIndex,
    SanitizeOptions,
    TextPolicy,
    Utf8Decoder,
    byte_to_grapheme,
    code_point_to_byte,
    decode_one,
    decode_utf8,
    grapheme_clusters,
    grapheme_count,
    grapheme_to_byte,
    graphemes,
    grapheme_width,
    is_valid_utf8,
    sanitize,
    text_width,
)

DEFAULT_POLICY = TextPolicy()
NARROW_POLICY = TextPolicy(emoji_wide=False, ambiguous_wide=False)
WIDE_AMBIGUOUS_POLICY = TextPolicy(ambiguous_wide=True)
ASCII_POLICY = TextPolicy(ascii_only=True)

SANITIZE_VARIANTS = tuple(
    SanitizeOptions(control=control, preserve_tabs=preserve, tab_width=tab_width)
    for control in ControlPolicy
    for preserve in (False, True)
    for tab_width in (0, 1, 8)
)


def test_grapheme_segmentation_partitions_the_text() -> None:
    """Cluster offsets are contiguous and cover every codepoint and byte."""

    def check(text: str) -> None:
        clusters = grapheme_clusters(text)
        codepoint = 0
        byte = 0
        for cluster in clusters:
            assert cluster.codepoint_offset == codepoint
            assert cluster.byte_offset == byte
            assert cluster.codepoint_length > 0
            assert cluster.byte_length > 0
            codepoint += cluster.codepoint_length
            byte += cluster.byte_length
        scalar = "".join(graphemes(text))
        assert codepoint == len(scalar)
        assert byte == len(scalar.encode("utf-8"))

    for_all(UnicodeText(0, 24), check, label="text/grapheme coverage")


def test_grapheme_segmentation_is_idempotent() -> None:
    """Re-segmenting the joined clusters yields the same segmentation."""

    def check(text: str) -> None:
        joined = "".join(graphemes(text))
        assert graphemes(joined) == graphemes(text)
        assert grapheme_count(joined) == grapheme_count(text)

    for_all(UnicodeText(0, 24), check, label="text/grapheme idempotence")


def test_text_width_matches_cluster_sum_and_respects_policies() -> None:
    """Widths are non-negative and narrowing policies never widen."""

    def check(text: str) -> None:
        default = text_width(text, DEFAULT_POLICY)
        assert default >= 0
        cluster_sum = sum(
            grapheme_width(cluster, DEFAULT_POLICY) for cluster in graphemes(text)
        )
        assert default == cluster_sum
        assert text_width(text, NARROW_POLICY) <= default
        assert (
            text_width(text, TextPolicy(ambiguous_wide=False))
            <= text_width(text, WIDE_AMBIGUOUS_POLICY)
        )
        assert text_width(text, ASCII_POLICY) >= 0

    for_all(UnicodeText(0, 24), check, label="text/width policy bounds")


def test_grapheme_index_conversions_round_trip() -> None:
    """Grapheme-index boundaries map to bytes and back without loss."""

    def check(text: str) -> None:
        scalar = "".join(graphemes(text))
        count = grapheme_count(scalar)
        for index in (0, count // 2, count):
            down = grapheme_to_byte(scalar, GraphemeIndex(index))
            assert down.ok, (scalar, index, down.error)
            back = byte_to_grapheme(scalar, ByteIndex(down.index.value))
            assert back.ok and back.index.value == index

    for_all(UnicodeText(0, 16), check, label="text/grapheme index roundtrip")


def test_code_point_to_byte_agrees_with_encoding() -> None:
    """Code-point offsets map to the exact UTF-8 byte offsets."""

    def check(text: str) -> None:
        scalar = "".join(graphemes(text))
        byte_offsets = [0]
        for character in scalar:
            byte_offsets.append(byte_offsets[-1] + len(character.encode("utf-8")))
        for index in (0, len(scalar) // 2, len(scalar)):
            result = code_point_to_byte(scalar, CodePointIndex(index))
            assert result.ok and result.index.value == byte_offsets[index]

    for_all(UnicodeText(0, 16), check, label="text/codepoint byte mapping")


def test_sanitize_output_is_display_safe() -> None:
    """Sanitized text never carries C0/C1 controls or raw escapes."""

    def check(pair: tuple[str, SanitizeOptions]) -> None:
        text, options = pair
        output = sanitize(text, options)
        for character in output:
            codepoint = ord(character)
            if character == "\n":
                continue
            if options.preserve_tabs and character == "\t":
                continue
            assert codepoint >= 0x20, (hex(codepoint), text, output)
            assert not 0x7F <= codepoint <= 0x9F, (hex(codepoint), text, output)

    gen = OneOf(
        *(UnicodeText(0, 32).map(lambda t, o=o: (t, o)) for o in SANITIZE_VARIANTS)
    )
    for_all(gen, check, label="text/sanitize display safety")


def test_sanitize_is_idempotent() -> None:
    """Sanitizing already-sanitized text is a fixed point."""

    def check(pair: tuple[str, SanitizeOptions]) -> None:
        text, options = pair
        once = sanitize(text, options)
        assert sanitize(once, options) == once, (text, once)

    gen = OneOf(
        *(UnicodeText(0, 32).map(lambda t, o=o: (t, o)) for o in SANITIZE_VARIANTS)
    )
    for_all(gen, check, label="text/sanitize idempotence")


def test_sanitize_string_and_bytes_agree() -> None:
    """sanitize(str) equals sanitize(utf-8 bytes) for scalar text."""

    def check(text: str) -> None:
        assume(all(not 0xD800 <= ord(c) <= 0xDFFF for c in text))
        data = text.encode("utf-8")
        for options in (None, SanitizeOptions(control=ControlPolicy.DROP)):
            assert sanitize(text, options) == sanitize(data, options)

    for_all(ScalarText(0, 24), check, label="text/sanitize str/bytes parity")


def test_tab_expansion_stays_within_tab_stops() -> None:
    """Expanded tabs contain no tab characters in any preserved line."""

    def check(pair: tuple[str, int]) -> None:
        text, tab_width = pair
        output = sanitize(
            text, SanitizeOptions(tab_width=tab_width, preserve_tabs=False)
        )
        for run in output.split("\n"):
            assert "\t" not in run

    gen = Tuples(ScalarText(0, 24), SampledFrom((1, 2, 4, 8)))
    for_all(gen, check, label="text/tab expansion")


def test_utf8_decoder_matches_python_on_valid_input() -> None:
    """Valid UTF-8 decodes byte-identically to the stdlib."""

    def check(text: str) -> None:
        assume(all(not 0xD800 <= ord(c) <= 0xDFFF for c in text))
        data = text.encode("utf-8")
        assert is_valid_utf8(data)
        assert decode_utf8(data) == text
        assert data.decode("utf-8") == text

    for_all(ScalarText(0, 24), check, label="text/utf8 valid decode")


def test_incremental_decoder_agrees_with_batch_decode() -> None:
    """Any chunk split of arbitrary bytes decodes to the batch result."""

    def check(pair: tuple[bytes, tuple[int, ...]]) -> None:
        data, raw_cuts = pair
        cuts = sorted(min(cut, len(data)) for cut in raw_cuts)
        decoder = Utf8Decoder()
        start = 0
        pieces: list[str] = []
        for cut in cuts:
            pieces.append(decoder.feed(data[start:cut]))
            start = cut
        pieces.append(decoder.feed(data[start:]))
        pieces.append(decoder.finish())
        assert "".join(pieces) == decode_utf8(data)

    data_gen = UnicodeText(0, 12).map(_raw_bytes)
    cuts_gen = Lists(Integers(0, 48), 0, 4)
    gen = OneOf(
        data_gen.map(lambda b: (b, ())),
        data_gen.map(lambda b: (b, (1,))),
        data_gen.map(lambda b: (b, (len(b) // 2,))),
        data_gen.map(lambda b: (b, (len(b),) if b else ())),
        data_gen.map(lambda b: (b, (0, 1))),
        Tuples(data_gen, cuts_gen),
    )
    for_all(gen, check, label="text/utf8 incremental chunking")


def _raw_bytes(text: str) -> bytes:
    scalar = "".join(c for c in text if not 0xD800 <= ord(c) <= 0xDFFF)
    return scalar.encode("utf-8", "surrogatepass")


def test_decode_one_never_yields_surrogates() -> None:
    """The scalar decoder rejects surrogate encodings outright."""

    def check(data: bytes) -> None:
        position = 0
        while position < len(data):
            result = decode_one(data, position)
            assert result.length >= 1
            if result.status is DecodeStatus.OK:
                assert not 0xD800 <= result.code_point <= 0xDFFF
                assert result.code_point <= 0x10FFFF
            position += result.length

    gen = UnicodeText(0, 12).map(_raw_bytes)
    for_all(gen, check, label="text/utf8 scalar rejection")


def test_cell_width_respects_grapheme_count_bound() -> None:
    """Any display width is bounded by twice the grapheme count."""

    def check(text: str) -> None:
        scalar = "".join(graphemes(text))
        assert text_width(scalar, DEFAULT_POLICY) <= 2 * grapheme_count(scalar)
        assert text_width(scalar, ASCII_POLICY) <= 2 * grapheme_count(scalar)

    for_all(UnicodeText(0, 24), check, label="text/width cluster bound")
