// Display width tests (AVUI-TXT-001, AVUI-DOM-005): EAW W/F/A, emoji rules
// under unicode.emoji_wide, combining/zero-width marks, regional-indicator
// flags, control chars, and policy degradation (utf8/ascii_only).
#include <gtest/gtest.h>

#include <avui/text/width.hpp>

namespace {

using avui::text::code_point_width;
using avui::text::grapheme_width;
using avui::text::text_width;
using avui::text::TextPolicy;

TEST(TextWidth, AsciiAndLatin) {
    EXPECT_EQ(code_point_width(U'a'), 1);
    EXPECT_EQ(code_point_width(0xE9), 1); // é (EAW ambiguous -> narrow default)
    TextPolicy wide_ambig;
    wide_ambig.ambiguous_wide = true;
    EXPECT_EQ(code_point_width(0xE9, wide_ambig), 2); // unicode.ambiguous_width
    EXPECT_EQ(code_point_width(0x00B7), 1);           // · ambiguous, narrow
    EXPECT_EQ(code_point_width(0x00B7, wide_ambig), 2);
}

TEST(TextWidth, EastAsianWideFullwidth) {
    EXPECT_EQ(code_point_width(0x4F60), 2);   // 你 (W)
    EXPECT_EQ(code_point_width(0xFF21), 2);   // Ａ fullwidth A (F)
    EXPECT_EQ(code_point_width(0x3042), 2);   // あ (W)
    EXPECT_EQ(text_width("ab\xE4\xBD\xA0" "c"), 5); // "ab你c"
}

TEST(TextWidth, CombiningAndZeroWidth) {
    EXPECT_EQ(code_point_width(0x0301), 0);   // combining acute (Mn)
    EXPECT_EQ(code_point_width(0x200D), 0);   // ZWJ (Cf)
    EXPECT_EQ(code_point_width(0xFE0F), 0);   // VS16 (Mn)
    EXPECT_EQ(code_point_width(0x20E3), 0);   // keycap (Me)
    // "e" + combining acute: cluster width 1.
    EXPECT_EQ(grapheme_width("e\xCC\x81"), 1);
    // Lone combining mark cluster: width 0.
    EXPECT_EQ(grapheme_width("\xCC\x81"), 0);
}

TEST(TextWidth, EmojiWideFlag) {
    TextPolicy narrow_emoji;
    narrow_emoji.emoji_wide = false;
    EXPECT_EQ(code_point_width(0x1F600), 2);              // 😀 wide by default
    EXPECT_EQ(code_point_width(0x1F600, narrow_emoji), 1); // degraded: narrow
    // ZWJ sequence: max of parts -> 2 when emoji_wide.
    const std::string zwj_seq =
        "\xF0\x9F\x91\xA8\xE2\x80\x8D\xF0\x9F\x91\xA9"; // 👨‍👩
    EXPECT_EQ(grapheme_width(zwj_seq), 2);
    EXPECT_EQ(grapheme_width(zwj_seq, narrow_emoji), 1);
}

TEST(TextWidth, RegionalIndicatorFlags) {
    const std::string flag = "\xF0\x9F\x87\xA6\xF0\x9F\x87\xBA"; // 🇦🇺
    EXPECT_EQ(grapheme_width(flag), 2);
    TextPolicy narrow_emoji;
    narrow_emoji.emoji_wide = false;
    EXPECT_EQ(grapheme_width(flag, narrow_emoji), 1);
}

TEST(TextWidth, VariationSelectors) {
    // U+2639 (☹, Extended_Pictographic) alone: wide when emoji_wide.
    EXPECT_EQ(grapheme_width("\xE2\x98\xB9"), 2);
    // VS15 forces text presentation: narrow.
    EXPECT_EQ(grapheme_width("\xE2\x98\xB9\xEF\xB8\x8E"), 1);
    // VS16 on an ASCII emoji base ('#' + VS16 + keycap): wide when emoji_wide.
    const std::string keycap = "#\xEF\xB8\x8F\xE2\x83\xA3";
    EXPECT_EQ(grapheme_width(keycap), 2);
    TextPolicy narrow_emoji;
    narrow_emoji.emoji_wide = false;
    EXPECT_EQ(grapheme_width(keycap, narrow_emoji), 1);
}

TEST(TextWidth, ControlsAreZeroWidth) {
    EXPECT_EQ(code_point_width(0x00), 0);
    EXPECT_EQ(code_point_width(0x1B), 0); // ESC
    EXPECT_EQ(code_point_width(0x7F), 0); // DEL
    EXPECT_EQ(code_point_width(0x9B), 0); // C1 CSI
}

TEST(TextWidth, DegradedPolicies) {
    TextPolicy no_utf8;
    no_utf8.utf8 = false;
    EXPECT_EQ(code_point_width(0x4F60, no_utf8), 1); // '?' substitution cell
    TextPolicy ascii;
    ascii.ascii_only = true;
    EXPECT_EQ(code_point_width(0x1F600, ascii), 1);  // render.ascii_only
    EXPECT_EQ(code_point_width(U'a', ascii), 1);
    EXPECT_EQ(code_point_width(0x0301, ascii), 1);   // non-ASCII -> '?' cell
}

TEST(TextWidth, TextWidthSumsClusters) {
    // "aé" + combining + 你 + flag: 1 + 1 + 2 + 2 = 6 cells.
    const std::string s = "a"
                          "e\xCC\x81"
                          "\xE4\xBD\xA0"
                          "\xF0\x9F\x87\xA6\xF0\x9F\x87\xBA";
    EXPECT_EQ(text_width(s), 6);
}

TEST(TextWidth, GraphemeSpansOffsetWidthSum) {
    using avui::text::GraphemeSpan;
    using avui::text::grapheme_spans;

    // Spans walk "a" + "e\u0301" + 你 + flag with byte ranges and widths.
    const std::string s = "a"
                          "e\xCC\x81"
                          "\xE4\xBD\xA0"
                          "\xF0\x9F\x87\xA6\xF0\x9F\x87\xBA";
    const std::vector<GraphemeSpan> spans = grapheme_spans(s);
    ASSERT_EQ(spans.size(), std::size_t{4});
    EXPECT_EQ(spans[0].byte_offset, std::size_t{0});
    EXPECT_EQ(spans[0].byte_length, std::size_t{1});
    EXPECT_EQ(spans[0].width, 1);
    EXPECT_EQ(spans[1].byte_offset, std::size_t{1});
    EXPECT_EQ(spans[1].byte_length, std::size_t{3}); // e + combining acute
    EXPECT_EQ(spans[1].width, 1);
    EXPECT_EQ(spans[2].byte_offset, std::size_t{4});
    EXPECT_EQ(spans[2].byte_length, std::size_t{3}); // 你
    EXPECT_EQ(spans[2].width, 2);
    EXPECT_EQ(spans[3].byte_offset, std::size_t{7});
    EXPECT_EQ(spans[3].byte_length, std::size_t{8}); // flag pair
    EXPECT_EQ(spans[3].width, 2);
    EXPECT_EQ(spans[3].byte_offset + spans[3].byte_length,
             std::size_t{s.size()});
    std::size_t total = 0;
    for (const GraphemeSpan& span : spans) {
        total += span.width;
    }
    EXPECT_EQ(total, std::size_t{6});
    EXPECT_EQ(total, static_cast<std::size_t>(text_width(s)));

    EXPECT_TRUE(grapheme_spans("").empty());
}

TEST(TextWidth, GraphemeSpansClusterShapes) {
    using avui::text::grapheme_spans;

    // CRLF is one zero-width cluster; controls never take a span width.
    const std::vector<avui::text::GraphemeSpan> crlf =
        grapheme_spans("a\r\nb");
    ASSERT_EQ(crlf.size(), std::size_t{3});
    EXPECT_EQ(crlf[1].byte_offset, std::size_t{1});
    EXPECT_EQ(crlf[1].byte_length, std::size_t{2});
    EXPECT_EQ(crlf[1].width, 0);

    // A wide emoji is one span of width 2 covering all 4 bytes.
    const std::vector<avui::text::GraphemeSpan> emoji =
        grapheme_spans("\xF0\x9F\x98\x80");
    ASSERT_EQ(emoji.size(), std::size_t{1});
    EXPECT_EQ(emoji[0].byte_length, std::size_t{4});
    EXPECT_EQ(emoji[0].width, 2);

    // VS16 keycap: one cluster, 6 bytes, width 2 under emoji_wide; VS15 text
    // presentation collapses the width to 1.
    const std::string keycap = "#\xEF\xB8\x8F\xE2\x83\xA3";
    EXPECT_EQ(grapheme_spans(keycap)[0].width, 2);
    EXPECT_EQ(grapheme_spans("\xE2\x98\xB9\xEF\xB8\x8E")[0].width, 1);

    // Policy degradation reaches the spans: narrow emoji policy shrinks the
    // flag and the keycap to width 1.
    TextPolicy narrow_emoji;
    narrow_emoji.emoji_wide = false;
    EXPECT_EQ(grapheme_spans(
                  "\xF0\x9F\x87\xA6\xF0\x9F\x87\xBA", narrow_emoji)[0]
                  .width,
              1);
    EXPECT_EQ(grapheme_spans(keycap, narrow_emoji)[0].width, 1);

    // Ill-formed maximal subparts keep their byte extents in the spans
    // (the decode_all regression, observable through the public seam).
    const std::string ill = "a\xE1\x80" "b";
    const std::vector<avui::text::GraphemeSpan> ill_spans =
        grapheme_spans(ill);
    ASSERT_EQ(ill_spans.size(), std::size_t{3});
    EXPECT_EQ(ill_spans[1].byte_offset, std::size_t{1});
    EXPECT_EQ(ill_spans[1].byte_length, std::size_t{2});
    EXPECT_EQ(ill_spans[1].width, 1); // U+FFFD subpart measures one cell
    EXPECT_EQ(ill_spans[2].byte_offset, std::size_t{3});
    EXPECT_EQ(ill_spans[2].byte_length, std::size_t{1});
}

} // namespace
