// Index-domain tests (Table 3.4; AVUI-API-001, AVUI-API-002, AVUI-DOM-005,
// AVUI-TXT-004): strong domain types with explicit, potentially failing
// conversions over a mixed string, verified against hand-computed positions.
// AVUI-ARCH-006: cursor/selection APIs are not byte-offset-only.
#include <gtest/gtest.h>

#include <type_traits>

#include <avui/text/positions.hpp>

namespace {

using avui::text::ByteIndex;
using avui::text::CellIndex;
using avui::text::CodePointIndex;
using avui::text::GraphemeIndex;
using avui::text::PositionError;

// ASCII + combining + wide CJK + RI flag + emoji ZWJ + tab.
// Domains (hand-computed, default TextPolicy with emoji_wide):
//   cluster:  0     1        2      3          4          5
//   text:     a   e+U+0301   你    🇦🇺        👨‍👩        \t
//   bytes:    0   1..3      4..6  7..14      15..25      26     (size 27)
//   cps:      0   1,2       3     4,5        6,7,8       9      (10 cps)
//   cells:    0   1         2-3   4-5        6-7         8(w0)   (8 cells)
const std::string kMixed =
    "a"
    "e\xCC\x81"
    "\xE4\xBD\xA0"
    "\xF0\x9F\x87\xA6\xF0\x9F\x87\xBA"
    "\xF0\x9F\x91\xA8\xE2\x80\x8D\xF0\x9F\x91\xA9"
    "\t";

TEST(TextPositions, StrongTypesDoNotConvertImplicitly) {
    static_assert(!std::is_convertible_v<ByteIndex, GraphemeIndex>);
    static_assert(!std::is_convertible_v<GraphemeIndex, ByteIndex>);
    static_assert(!std::is_convertible_v<ByteIndex, CellIndex>);
    static_assert(!std::is_convertible_v<CodePointIndex, CellIndex>);
    static_assert(!std::is_convertible_v<std::size_t, ByteIndex>);
    static_assert(!std::is_convertible_v<GraphemeIndex, std::size_t>);
    SUCCEED();
}

TEST(TextPositions, ByteToCodePoint) {
    using avui::text::byte_to_code_point;
    EXPECT_EQ(byte_to_code_point(kMixed, ByteIndex{0}).index.value(), 0);
    EXPECT_EQ(byte_to_code_point(kMixed, ByteIndex{4}).index.value(), 3); // 你
    EXPECT_EQ(byte_to_code_point(kMixed, ByteIndex{27}).index.value(), 10);
    EXPECT_EQ(byte_to_code_point(kMixed, ByteIndex{5}).error,
              PositionError::MidCodePoint); // inside 你's UTF-8 sequence
    EXPECT_EQ(byte_to_code_point(kMixed, ByteIndex{28}).error,
              PositionError::OutOfRange);
}

TEST(TextPositions, CodePointToByte) {
    using avui::text::code_point_to_byte;
    EXPECT_EQ(code_point_to_byte(kMixed, CodePointIndex{3}).index.value(), 4);
    EXPECT_EQ(code_point_to_byte(kMixed, CodePointIndex{9}).index.value(), 26);
    EXPECT_EQ(code_point_to_byte(kMixed, CodePointIndex{10}).index.value(), 27);
    EXPECT_EQ(code_point_to_byte(kMixed, CodePointIndex{11}).error,
              PositionError::OutOfRange);
}

TEST(TextPositions, ByteToGrapheme) {
    using avui::text::byte_to_grapheme;
    EXPECT_EQ(byte_to_grapheme(kMixed, ByteIndex{7}).index.value(), 3);
    EXPECT_EQ(byte_to_grapheme(kMixed, ByteIndex{26}).index.value(), 5);
    EXPECT_EQ(byte_to_grapheme(kMixed, ByteIndex{27}).index.value(), 6);
    EXPECT_EQ(byte_to_grapheme(kMixed, ByteIndex{11}).error,
              PositionError::MidGrapheme); // second RI: char boundary, mid-cluster
    EXPECT_EQ(byte_to_grapheme(kMixed, ByteIndex{2}).error,
              PositionError::MidGrapheme); // U+0301's lead byte: mid-cluster
    EXPECT_EQ(byte_to_grapheme(kMixed, ByteIndex{3}).error,
              PositionError::MidCodePoint); // inside U+0301's encoding
    EXPECT_EQ(byte_to_grapheme(kMixed, ByteIndex{5}).error,
              PositionError::MidCodePoint);
    EXPECT_EQ(byte_to_grapheme(kMixed, ByteIndex{28}).error,
              PositionError::OutOfRange);
}

TEST(TextPositions, GraphemeToByte) {
    using avui::text::grapheme_to_byte;
    EXPECT_EQ(grapheme_to_byte(kMixed, GraphemeIndex{3}).index.value(), 7);
    EXPECT_EQ(grapheme_to_byte(kMixed, GraphemeIndex{6}).index.value(), 27);
    EXPECT_EQ(grapheme_to_byte(kMixed, GraphemeIndex{7}).error,
              PositionError::OutOfRange);
}

TEST(TextPositions, CodePointGraphemeRoundTrip) {
    using avui::text::code_point_to_grapheme;
    using avui::text::grapheme_to_code_point;
    EXPECT_EQ(code_point_to_grapheme(kMixed, CodePointIndex{4}).index.value(),
              3); // first RI starts the flag cluster
    EXPECT_EQ(code_point_to_grapheme(kMixed, CodePointIndex{2}).error,
              PositionError::MidGrapheme); // the combining mark itself
    EXPECT_EQ(grapheme_to_code_point(kMixed, GraphemeIndex{3}).index.value(),
              4);
}

TEST(TextPositions, ByteToCell) {
    using avui::text::byte_to_cell;
    EXPECT_EQ(byte_to_cell(kMixed, ByteIndex{0}).index.value(), 0);
    EXPECT_EQ(byte_to_cell(kMixed, ByteIndex{4}).index.value(), 2);  // 你
    EXPECT_EQ(byte_to_cell(kMixed, ByteIndex{7}).index.value(), 4);  // flag
    EXPECT_EQ(byte_to_cell(kMixed, ByteIndex{15}).index.value(), 6); // 👨‍👩
    EXPECT_EQ(byte_to_cell(kMixed, ByteIndex{26}).index.value(), 8); // tab w0
    EXPECT_EQ(byte_to_cell(kMixed, ByteIndex{27}).index.value(), 8); // end
    EXPECT_EQ(byte_to_cell(kMixed, ByteIndex{11}).error,
              PositionError::MidGrapheme);
    EXPECT_EQ(byte_to_cell(kMixed, ByteIndex{5}).error,
              PositionError::MidCodePoint);
}

TEST(TextPositions, CellToByteHitTestSemantics) {
    using avui::text::cell_to_byte;
    // The second half of a wide grapheme maps to its cluster's byte offset.
    EXPECT_EQ(cell_to_byte(kMixed, CellIndex{3}).index.value(), 4);  // 你 tail
    EXPECT_EQ(cell_to_byte(kMixed, CellIndex{5}).index.value(), 7);  // flag tail
    EXPECT_EQ(cell_to_byte(kMixed, CellIndex{6}).index.value(), 15);
    EXPECT_EQ(cell_to_byte(kMixed, CellIndex{8}).index.value(), 27); // end
    EXPECT_EQ(cell_to_byte(kMixed, CellIndex{9}).error, PositionError::OutOfRange);
}

TEST(TextPositions, GraphemeCellConversions) {
    using avui::text::cell_to_grapheme;
    using avui::text::grapheme_to_cell;
    EXPECT_EQ(grapheme_to_cell(kMixed, GraphemeIndex{4}).index.value(), 6);
    EXPECT_EQ(cell_to_grapheme(kMixed, CellIndex{5}).index.value(), 3);
    EXPECT_EQ(grapheme_to_cell(kMixed, GraphemeIndex{6}).index.value(), 8);
    EXPECT_EQ(grapheme_to_cell(kMixed, GraphemeIndex{7}).error,
              PositionError::OutOfRange);
}

TEST(TextPositions, CellDomainRespectsPolicy) {
    // With emoji_wide unset the flag and ZWJ sequence measure 1 cell each:
    // cells become a=0, e=1, 你=2-3, flag=4, 👨‍👩=5, tab=6(w0) -> total 6.
    avui::text::TextPolicy narrow_emoji;
    narrow_emoji.emoji_wide = false;
    EXPECT_EQ(byte_to_cell(kMixed, ByteIndex{7}, narrow_emoji).index.value(),
              4);
    EXPECT_EQ(byte_to_cell(kMixed, ByteIndex{15}, narrow_emoji).index.value(),
              5);
    EXPECT_EQ(byte_to_cell(kMixed, ByteIndex{27}, narrow_emoji).index.value(),
              6);
}

} // namespace
