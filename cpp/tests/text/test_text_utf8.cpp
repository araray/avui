// UTF-8 decoder tests (AVUI-TXT-001): strict validation, maximal-subpart
// replacement, incremental decoding across chunk boundaries.
#include <gtest/gtest.h>

#include <avui/text/utf8.hpp>

namespace {

using avui::text::DecodeStatus;
using avui::text::decode_one;
using avui::text::is_valid_utf8;
using avui::text::Utf8Decoder;

TEST(TextUtf8, DecodeAsciiAndMultibyte) {
    const std::string s = "a\xc3\xa9\xe4\xbd\xa0\xf0\x9f\x98\x80"; // a é 你 😀
    auto r = decode_one(s, 0);
    EXPECT_EQ(r.status, DecodeStatus::Ok);
    EXPECT_EQ(r.code_point, U'a');
    EXPECT_EQ(r.length, 1);
    r = decode_one(s, 1);
    EXPECT_EQ(r.code_point, 0xE9);
    EXPECT_EQ(r.length, 2);
    r = decode_one(s, 3);
    EXPECT_EQ(r.code_point, 0x4F60);
    EXPECT_EQ(r.length, 3);
    r = decode_one(s, 6);
    EXPECT_EQ(r.code_point, 0x1F600);
    EXPECT_EQ(r.length, 4);
}

TEST(TextUtf8, RejectsOverlongs) {
    EXPECT_EQ(decode_one("\xC0\x80", 0).status, DecodeStatus::Invalid); // NUL
    EXPECT_EQ(decode_one("\xC1\xBF", 0).status, DecodeStatus::Invalid);
    EXPECT_EQ(decode_one("\xE0\x80\x80", 0).status, DecodeStatus::Invalid);
    EXPECT_EQ(decode_one("\xE0\x9F\xBF", 0).status, DecodeStatus::Invalid);
    EXPECT_EQ(decode_one("\xF0\x80\x80\x80", 0).status, DecodeStatus::Invalid);
    EXPECT_EQ(decode_one("\xF0\x8F\xBF\xBF", 0).status, DecodeStatus::Invalid);
}

TEST(TextUtf8, RejectsSurrogatesAndOutOfRange) {
    EXPECT_EQ(decode_one("\xED\xA0\x80", 0).status, DecodeStatus::Invalid); // D800
    EXPECT_EQ(decode_one("\xED\xBF\xBF", 0).status, DecodeStatus::Invalid); // DFFF
    EXPECT_EQ(decode_one("\xED\x9F\xBF", 0).status, DecodeStatus::Ok);      // D7FF ok
    EXPECT_EQ(decode_one("\xF4\x90\x80\x80", 0).status,
              DecodeStatus::Invalid); // > U+10FFFF
    EXPECT_EQ(decode_one("\xF5\x80\x80\x80", 0).status, DecodeStatus::Invalid);
}

TEST(TextUtf8, TruncatedSequences) {
    EXPECT_EQ(decode_one("\xE4\xBD", 0).status, DecodeStatus::Truncated);
    EXPECT_EQ(decode_one("\xF0\x9F\x98", 0).status, DecodeStatus::Truncated);
    EXPECT_EQ(decode_one("\xC3", 0).status, DecodeStatus::Truncated);
    EXPECT_EQ(decode_one("", 0).status, DecodeStatus::Truncated);
}

TEST(TextUtf8, InvalidLengthIsMaximalSubpart) {
    // E4 82 41: lead + one valid continuation, then 'A' breaks it.
    const auto r = decode_one("\xE4\x82" "A", 0);
    EXPECT_EQ(r.status, DecodeStatus::Invalid);
    EXPECT_EQ(r.length, 2); // skip lead + valid prefix only
    // Stray continuation byte: skip 1.
    EXPECT_EQ(decode_one("\x80", 0).length, 1);
}

TEST(TextUtf8, IsValidUtf8) {
    EXPECT_TRUE(is_valid_utf8(""));
    EXPECT_TRUE(is_valid_utf8("hello \xe4\xbd\xa0"));
    EXPECT_FALSE(is_valid_utf8("he\x80llo"));
    EXPECT_FALSE(is_valid_utf8("\xED\xA0\x80"));
    EXPECT_FALSE(is_valid_utf8("\xE4\xBD")); // truncated
}

TEST(TextUtf8, IncrementalDecodeAcrossChunkBoundary) {
    Utf8Decoder d;
    // 你 = E4 BD A0, split after the first byte.
    EXPECT_EQ(d.feed("ab\xE4"), "ab");
    EXPECT_TRUE(d.has_pending());
    EXPECT_EQ(d.feed("\xBD"), "");
    EXPECT_EQ(d.feed("\xA0" "c"), "\xE4\xBD\xA0" "c");
    EXPECT_FALSE(d.has_pending());
    EXPECT_EQ(d.finish(), "");
}

TEST(TextUtf8, IncrementalFinishReplacesTruncatedTail) {
    Utf8Decoder d;
    EXPECT_EQ(d.feed("x\xF0\x9F"), "x");
    EXPECT_EQ(d.finish(), "\xEF\xBF\xBD"); // U+FFFD
}

TEST(TextUtf8, IncrementalInvalidByteMidSequence) {
    Utf8Decoder d;
    // E4 held, then 'z' arrives: held prefix becomes U+FFFD, 'z' decoded.
    EXPECT_EQ(d.feed("\xE4"), "");
    EXPECT_EQ(d.feed("z"), "\xEF\xBF\xBD" "z");
}

TEST(TextUtf8, IncrementalOverlongDetectedOnCompletion) {
    Utf8Decoder d;
    // E0 held; 80 arrives -> overlong lead replaced, stray 80 replaced too.
    EXPECT_EQ(d.feed("\xE0"), "");
    EXPECT_EQ(d.feed("\x80"), "\xEF\xBF\xBD\xEF\xBF\xBD");
    EXPECT_FALSE(d.has_pending());
}

} // namespace
