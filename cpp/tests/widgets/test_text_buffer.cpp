// Bounded multiline decoding/wrapping substrate (AVUI-WID-015).
#include <gtest/gtest.h>

#include <stdexcept>
#include <string>
#include <vector>

#include <avui/text/grapheme.hpp>
#include <avui/widgets/text_buffer.hpp>

namespace avui::widgets::test {
namespace {

TEST(TextBuffer, IncrementalUtf8NeverSpraysReplacementCharacters) {
    TextBuffer buffer;
    const std::string emoji = u8"🙂";
    buffer.append_bytes(std::string_view(emoji).substr(0, 2));
    EXPECT_TRUE(buffer.empty());
    EXPECT_EQ(buffer.replacement_codepoints(), 0u);
    buffer.append_bytes(std::string_view(emoji).substr(2));
    EXPECT_EQ(buffer.plain_line(0), emoji);
    EXPECT_EQ(buffer.replacement_codepoints(), 0u);

    buffer.append_bytes(std::string("\0", 1));
    EXPECT_EQ(buffer.plain_line(0), emoji + std::string(u8"�"));
    EXPECT_EQ(buffer.nul_codepoints(), 1u);
}

TEST(TextBuffer, OneLargeInputCallPreservesUtf8AcrossInternalChunks) {
    TextBuffer::Config config;
    config.max_line_bytes = 128 * 1024;
    TextBuffer buffer(config);
    std::string source(64 * 1024 - 1, 'a');
    source += u8"🙂";
    source += "tail";
    buffer.append_bytes(source);
    EXPECT_EQ(buffer.plain_line(0), source);
    EXPECT_EQ(buffer.replacement_codepoints(), 0u);
}

TEST(TextBuffer, FinishMakesOneIncompleteSequenceVisible) {
    TextBuffer buffer;
    buffer.append_bytes("\xE2\x82");
    EXPECT_TRUE(buffer.empty());
    buffer.finish_stream();
    EXPECT_EQ(buffer.plain_line(0), u8"�");
    EXPECT_EQ(buffer.replacement_codepoints(), 1u);
}

TEST(TextBuffer, CrLfAndSplitCrLfProduceExactlyOneLineBreak) {
    TextBuffer buffer;
    buffer.append_bytes("one\r");
    buffer.append_bytes("\ntwo\nthree\rfour");
    ASSERT_EQ(buffer.size(), 4u);
    EXPECT_EQ(buffer.plain_line(0), "one");
    EXPECT_EQ(buffer.plain_line(1), "two");
    EXPECT_EQ(buffer.plain_line(2), "three");
    EXPECT_EQ(buffer.plain_line(3), "four");
}

TEST(TextBuffer, OverlongLineHardTruncatesOnceWithVisibleMarker) {
    TextBuffer::Config config;
    config.max_line_bytes = 32;
    TextBuffer buffer(config);
    buffer.append_bytes(std::string(200, 'x'));
    ASSERT_TRUE(buffer.line(0).truncated);
    EXPECT_LE(buffer.line(0).bytes.size(), 32u);
    EXPECT_NE(buffer.plain_line(0).find("[line truncated]"),
              std::string::npos);
    EXPECT_EQ(buffer.truncated_lines(), 1u);
    buffer.append_bytes(std::string(200, 'y'));
    EXPECT_EQ(buffer.truncated_lines(), 1u);
    EXPECT_EQ(buffer.plain_line(0).find('y'), std::string::npos);
}

TEST(TextBuffer, RetentionDropsOldestAndKeepsStableLineIdentities) {
    TextBuffer::Config config;
    config.max_lines = 3;
    TextBuffer buffer(config);
    buffer.set_text("zero\none\ntwo");
    const std::uint64_t one = buffer.line(1).id;
    const std::uint64_t two = buffer.line(2).id;
    buffer.append_bytes("\nthree");
    ASSERT_EQ(buffer.size(), 3u);
    EXPECT_EQ(buffer.line(0).id, one);
    EXPECT_EQ(buffer.line(1).id, two);
    EXPECT_EQ(buffer.plain_line(2), "three");
    EXPECT_EQ(buffer.dropped_lines(), 1u);
}

TEST(TextBuffer, ExplicitFrontConsumptionPreservesRetainedLineIdentities) {
    TextBuffer buffer;
    buffer.set_text("one\ntwo\nthree");
    const std::uint64_t two = buffer.line(1).id;
    const std::uint64_t three = buffer.line(2).id;
    std::vector<TextBufferChange> changes;
    buffer.add_observer(
        [&](const TextBufferChange& change) { changes.push_back(change); });

    EXPECT_EQ(buffer.consume_front_lines(1), 1u);
    ASSERT_EQ(buffer.size(), 2u);
    EXPECT_EQ(buffer.text(), "two\nthree");
    EXPECT_EQ(buffer.line(0).id, two);
    EXPECT_EQ(buffer.line(1).id, three);
    ASSERT_EQ(changes.size(), 1u);
    EXPECT_EQ(changes[0].kind, TextBufferChangeKind::LinesEvicted);
    EXPECT_EQ(changes[0].count, 1u);
    EXPECT_EQ(buffer.dropped_lines(), 1u);

    EXPECT_EQ(buffer.consume_front_lines(99), 1u);
    ASSERT_EQ(buffer.size(), 1u);
    EXPECT_EQ(buffer.line(0).id, three);
    EXPECT_EQ(buffer.consume_front_lines(1), 0u);
}

TEST(TextBuffer, ObserversDetachAndDescribeMutationKinds) {
    TextBuffer buffer;
    std::vector<TextBufferChangeKind> changes;
    const std::uint64_t observer = buffer.add_observer(
        [&](const TextBufferChange& change) { changes.push_back(change.kind); });
    buffer.append_bytes("a\nb");
    EXPECT_EQ(changes,
              (std::vector<TextBufferChangeKind>{
                  TextBufferChangeKind::LineMutated,
                  TextBufferChangeKind::LineAppended,
                  TextBufferChangeKind::LineMutated}));
    EXPECT_TRUE(buffer.remove_observer(observer));
    EXPECT_FALSE(buffer.remove_observer(observer));
    buffer.append_bytes("c");
    EXPECT_EQ(changes.size(), 3u);
}

TEST(TextBuffer, ConfigurationAndObserverResourcesHaveHardBounds) {
    TextBuffer::Config config;
    config.max_lines = kMaxTextBufferLines + 1;
    EXPECT_THROW(static_cast<void>(TextBuffer{config}), std::invalid_argument);
    config = TextBuffer::Config{};
    config.max_line_bytes = kMaxTextLineBytes + 1;
    EXPECT_THROW(static_cast<void>(TextBuffer{config}), std::invalid_argument);

    TextBuffer buffer;
    EXPECT_THROW(buffer.add_observer({}), std::invalid_argument);
    for (std::size_t index = 0; index < kMaxTextBufferObservers; ++index) {
        EXPECT_NO_THROW(buffer.add_observer([](const TextBufferChange&) {}));
    }
    EXPECT_THROW(buffer.add_observer([](const TextBufferChange&) {}),
                 std::length_error);
}

TEST(TextWrapCache, NoneCharAndWordWrappingAreGraphemeSafe) {
    TextLine line{7, 1, u8"ab🙂 cd", false};
    TextWrapCache cache;
    cache.set_layout(TextWrap::None, 4);
    const auto& none = cache.rows(line, line.bytes);
    ASSERT_EQ(none.size(), 1u);
    EXPECT_EQ(none[0].text, line.bytes);

    cache.set_layout(TextWrap::Char, 4);
    const auto& chars = cache.rows(line, line.bytes);
    ASSERT_EQ(chars.size(), 2u);
    EXPECT_EQ(chars[0].text, u8"ab🙂");
    EXPECT_EQ(chars[1].text, " cd");

    cache.set_layout(TextWrap::Word, 4);
    const auto& words = cache.rows(line, line.bytes);
    ASSERT_EQ(words.size(), 2u);
    EXPECT_EQ(words[0].text, u8"ab🙂");
    EXPECT_EQ(words[1].text, "cd");
}

TEST(TextWrapCache, HitsUntilWidthLayoutOrLineRevisionChanges) {
    TextLine line{9, 1, "alpha beta", false};
    TextWrapCache cache;
    cache.set_layout(TextWrap::Word, 6);
    cache.rows(line, line.bytes);
    cache.rows(line, line.bytes);
    EXPECT_EQ(cache.stats().misses, 1u);
    EXPECT_EQ(cache.stats().hits, 1u);

    ++line.revision;
    line.bytes = "alpha beta!";
    cache.rows(line, line.bytes);
    EXPECT_EQ(cache.stats().misses, 2u);

    cache.set_layout(TextWrap::Word, 7);
    cache.rows(line, line.bytes);
    EXPECT_EQ(cache.stats().misses, 3u);
    EXPECT_EQ(cache.stats().layout_invalidations, 2u);

    cache.invalidate_line(line.id);
    EXPECT_EQ(cache.stats().line_invalidations, 1u);
    cache.rows(line, line.bytes);
    EXPECT_EQ(cache.stats().misses, 4u);
}

TEST(TextBuffer, AnsiAndOscAreNeverPresentInPlainProjection) {
    TextBuffer buffer;
    buffer.set_text("safe\x1b[31m red\x1b[0m\x1b]52;c;secret\x07 end");
    EXPECT_EQ(buffer.plain_line(0), "safe red end");
}

TEST(TextBuffer, EscapeFilteringIsIncrementalAcrossChunksAndLines) {
    TextBuffer buffer;
    buffer.append_bytes("safe\x1b]52;c;sec");
    buffer.append_bytes("ret\nnot text\x1b");
    buffer.append_bytes("\\ end\x1b[3");
    buffer.append_bytes("1m red\x1b[0m");
    buffer.finish_stream();
    ASSERT_EQ(buffer.size(), 1u);
    EXPECT_EQ(buffer.plain_line(0), "safe end red");
    EXPECT_EQ(buffer.line(0).bytes,
              "safe end\x1b[31m red\x1b[0m");
}

TEST(TextBuffer, OversizedAndNonSgrEscapesAreDroppedBoundedly) {
    TextBuffer buffer;
    buffer.append_bytes("a\x1b[");
    buffer.append_bytes(std::string(200, '1'));
    buffer.append_bytes("mb\x1b[2Kc\x1b(Bd");
    EXPECT_EQ(buffer.plain_line(0), "abcd");
    EXPECT_EQ(buffer.line(0).bytes, "abcd");
}

TEST(TextBuffer, GraphemeRangeReplacementPreservesUnaffectedLineIdentity) {
    TextBuffer buffer;
    buffer.set_text(u8"ábc\nsecond\nthird");
    const std::uint64_t first = buffer.line(0).id;
    const std::uint64_t second = buffer.line(1).id;
    const std::uint64_t third = buffer.line(2).id;
    const std::uint64_t second_revision = buffer.line(1).revision;
    const TextBufferPoint cursor = buffer.replace(
        TextBufferPoint{first, 1}, TextBufferPoint{first, 2}, u8"🙂");
    EXPECT_EQ(buffer.text(), u8"á🙂c\nsecond\nthird");
    EXPECT_EQ(cursor.line_id, first);
    EXPECT_EQ(cursor.grapheme, 2u);
    EXPECT_EQ(buffer.line(1).id, second);
    EXPECT_EQ(buffer.line(1).revision, second_revision);
    EXPECT_EQ(buffer.line(2).id, third);
}

TEST(TextBuffer, MultilineReplacementReportsStableStructuralChanges) {
    TextBuffer buffer;
    buffer.set_text("zero\none\ntwo\nthree");
    const std::uint64_t zero = buffer.line(0).id;
    const std::uint64_t one = buffer.line(1).id;
    const std::uint64_t three = buffer.line(3).id;
    std::vector<TextBufferChangeKind> changes;
    buffer.add_observer([&](const TextBufferChange& change) {
        changes.push_back(change.kind);
    });
    const TextBufferPoint cursor = buffer.replace(
        TextBufferPoint{one, 1}, TextBufferPoint{three, 2}, "A\nB");
    ASSERT_EQ(buffer.size(), 3u);
    EXPECT_EQ(buffer.text(), "zero\noA\nBree");
    EXPECT_EQ(buffer.line(0).id, zero);
    EXPECT_EQ(buffer.line(1).id, one);
    EXPECT_NE(buffer.line(2).id, three);
    EXPECT_EQ(cursor.line_id, buffer.line(2).id);
    EXPECT_EQ(cursor.grapheme, 1u);
    EXPECT_EQ(changes,
              (std::vector<TextBufferChangeKind>{
                  TextBufferChangeKind::LineErased,
                  TextBufferChangeKind::LineErased,
                  TextBufferChangeKind::LineMutated,
                  TextBufferChangeKind::LineInserted}));
}

TEST(TextBuffer, ReplacementSanitizesControlsAndRespectsRetention) {
    TextBuffer::Config config;
    config.max_lines = 2;
    config.max_line_bytes = 32;
    TextBuffer buffer(config);
    const std::uint64_t original = buffer.line(0).id;
    const TextBufferPoint cursor = buffer.replace(
        TextBufferPoint{original, 0}, TextBufferPoint{original, 0},
        "first\nsecond\x1b]52;c;secret\x07\n" + std::string(100, 'x'));
    ASSERT_EQ(buffer.size(), 2u);
    EXPECT_EQ(buffer.plain_line(0), "second");
    EXPECT_NE(buffer.plain_line(1).find("[line truncated]"),
              std::string::npos);
    EXPECT_EQ(buffer.dropped_lines(), 1u);
    EXPECT_EQ(cursor.line_id, buffer.line(1).id);
    EXPECT_LE(cursor.grapheme,
              text::grapheme_count(buffer.plain_line(1)));
}

TEST(TextBuffer, EnumSpellingsAreClosed) {
    TextWrap wrap;
    EXPECT_TRUE(text_wrap_from_string("none", wrap));
    EXPECT_EQ(wrap, TextWrap::None);
    EXPECT_FALSE(text_wrap_from_string("soft", wrap));
    TextAlign align;
    EXPECT_TRUE(text_align_from_string("right", align));
    EXPECT_EQ(align, TextAlign::Right);
    EXPECT_FALSE(text_align_from_string("justify", align));
}

} // namespace
} // namespace avui::widgets::test
