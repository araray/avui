// Designated TextView SGR parsing and hostile-sequence stripping.
// Spans are stored in the byte domain (AVUI-TXT-014).
#include <gtest/gtest.h>

#include <avui/text/styled_sanitize.hpp>

namespace avui::text::test {
namespace {

TEST(StyledSanitize, MapsAttributesAndSixteenColorSgr) {
    const StyledText text =
        sanitize_sgr("base\x1b[1;31mred\x1b[22;39m plain\x1b[104mblue-bg");
    EXPECT_EQ(text.text, "basered plainblue-bg");
    ASSERT_EQ(text.spans.size(), 4u);
    EXPECT_EQ(text.spans[0].byte_length, 4u);
    EXPECT_TRUE(text.spans[1].style.attrs.has(Attr::Bold));
    ASSERT_TRUE(text.spans[1].style.fg.has_value());
    EXPECT_EQ(text.spans[1].style.fg, Color::named(1));
    EXPECT_FALSE(text.spans[2].style.attrs.has(Attr::Bold));
    EXPECT_FALSE(text.spans[2].style.fg.has_value());
    ASSERT_TRUE(text.spans[3].style.bg.has_value());
    EXPECT_EQ(text.spans[3].style.bg, Color::named(12));
}

TEST(StyledSanitize, MapsIndexedAndRgbColors) {
    const StyledText text =
        sanitize_sgr("\x1b[38;5;123;48;2;1;2;3mcolor\x1b[0mreset");
    ASSERT_EQ(text.spans.size(), 2u);
    EXPECT_EQ(text.spans[0].style.fg, Color::indexed(123));
    EXPECT_EQ(text.spans[0].style.bg, Color::rgb(1, 2, 3));
    EXPECT_FALSE(text.spans[1].style.fg.has_value());
    EXPECT_FALSE(text.spans[1].style.bg.has_value());
}

TEST(StyledSanitize, ResetRestoresBaseFields) {
    Style base;
    base.fg = Color::named(6);
    base.attrs = Attrs{}.with(Attr::Underline);
    const StyledText text = sanitize_sgr("\x1b[31;24mx\x1b[0my", base);
    ASSERT_EQ(text.spans.size(), 2u);
    EXPECT_EQ(text.spans[0].style.fg, Color::named(1));
    EXPECT_TRUE(text.spans[0].style.attrs.has(Attr::Underline));
    EXPECT_EQ(text.spans[1].style, base);
}

TEST(StyledSanitize, OscAndEveryNonSgrEscapeStayAbsent) {
    const StyledText text = sanitize_sgr("a\x1b]52;c;secret\x07"
                                         "b\x1b[2Kc\x1bPpayload\x1b\\d\x1b(Be");
    EXPECT_EQ(text.text, "abcde");
    ASSERT_EQ(text.spans.size(), 1u);
    EXPECT_EQ(text.spans[0].byte_length, 5u);
}

TEST(StyledSanitize, ControlsTabsAndInvalidUtf8RemainDisplaySafe) {
    const StyledText text =
        sanitize_sgr(std::string("a\t\x01\x80", 4), {},
                     SanitizeOptions{ControlPolicy::CaretNotation, 4});
    EXPECT_EQ(text.text, std::string("a   ^A") + u8"�");
    ASSERT_EQ(text.spans.size(), 1u);
}

} // namespace
} // namespace avui::text::test
