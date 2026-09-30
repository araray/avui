// Sanitization tests (AVUI-TXT-002, AVUI-TXT-006): tab expansion at decode
// time, control-char policy, ANSI stripping, OSC always stripped.
#include <gtest/gtest.h>

#include <avui/text/sanitize.hpp>

namespace {

using avui::text::ControlPolicy;
using avui::text::sanitize;
using avui::text::SanitizeOptions;

TEST(TextSanitize, PlainTextPassesThrough) {
    EXPECT_EQ(sanitize("hello \xE4\xBD\xA0"), "hello \xE4\xBD\xA0");
    EXPECT_EQ(sanitize(""), "");
    EXPECT_EQ(sanitize("line1\nline2\n"), "line1\nline2\n");
}

TEST(TextSanitize, TabsExpandToEight) {
    EXPECT_EQ(sanitize("a\tb"), "a       b");      // 7 spaces to col 8
    EXPECT_EQ(sanitize("\tx"), "        x");       // full stop from col 0
    EXPECT_EQ(sanitize("ab\tcd\te"), "ab      cd      e");
    EXPECT_EQ(sanitize("1234567\tx"), "1234567 x"); // 1 space to col 8
    // Column resets at newline (decode-time expansion, AVUI-TXT-002).
    EXPECT_EQ(sanitize("a\nb\tc"), "a\nb       c");
    // Wide chars advance the tab column by cells, not bytes.
    EXPECT_EQ(sanitize("\xE4\xBD\xA0\t" "x"), "\xE4\xBD\xA0      x"); // 你=2 cells
}

TEST(TextSanitize, ControlCharReplacementDefault) {
    EXPECT_EQ(sanitize("a\x01" "b"), "a\xEF\xBF\xBD" "b");   // C0 -> U+FFFD
    EXPECT_EQ(sanitize("a\x7F" "b"), "a\xEF\xBF\xBD" "b");   // DEL
    EXPECT_EQ(sanitize("a\xC2\x85" "b"), "a\xEF\xBF\xBD" "b"); // C1 NEL
    // CRLF collapses to one newline: it is the RFC 4180 record separator
    // in data files, not a hostile control byte (2026-09-30 Windows fix).
    EXPECT_EQ(sanitize("a\r\nb"), "a\nb");
}

TEST(TextSanitize, ControlCharCaretNotation) {
    SanitizeOptions opts;
    opts.control = ControlPolicy::CaretNotation;
    EXPECT_EQ(sanitize("a\x01" "b", opts), "a^Ab");
    // Embedded NUL: construct with explicit length (string_view from a
    // const char* literal would truncate at the NUL).
    EXPECT_EQ(sanitize(std::string("a\x00" "b", 3), opts), "a^@b");
    EXPECT_EQ(sanitize("a\x7F" "b", opts), "a^?b");
    // C1 has no caret form: U+FFFD even under caret notation.
    EXPECT_EQ(sanitize("a\xC2\x9B" "b", opts), "a\xEF\xBF\xBD" "b");
}

TEST(TextSanitize, DropPolicyCanPreserveStructuralTabsAndNewlines) {
    SanitizeOptions opts;
    opts.control = ControlPolicy::Drop;
    opts.preserve_tabs = true;
    const std::string source("a\0\tb\r\nc", 8);
    EXPECT_EQ(sanitize(source, opts), "a\tb\nc");
}

TEST(TextSanitize, AnsiCsiStripped) {
    EXPECT_EQ(sanitize("\x1B[31mred\x1B[0m"), "red");
    EXPECT_EQ(sanitize("\x1B[1;42;7H" "x"), "x");
    EXPECT_EQ(sanitize("\x1B[?25l" "x"), "x");     // private-mode CSI
    EXPECT_EQ(sanitize("a\x1B[2Kb"), "ab");
    // Incomplete CSI at end of input is stripped, not passed through.
    EXPECT_EQ(sanitize("a\x1B[31"), "a");
    EXPECT_EQ(sanitize("a\x1B"), "a"); // lone trailing ESC
}

TEST(TextSanitize, OscAlwaysStripped) {
    // BEL-terminated (title set) and ST-terminated (hyperlink).
    EXPECT_EQ(sanitize("\x1B]0;evil title\x07" "ok"), "ok");
    EXPECT_EQ(sanitize("\x1B]8;;http://x\x1B\\label\x1B]8;;\x1B\\"), "label");
    // Unterminated OSC consumes to end of input (never interpreted).
    EXPECT_EQ(sanitize("a\x1B]8;;http://evil"), "a");
}

TEST(TextSanitize, DcsAndCharsetStripped) {
    EXPECT_EQ(sanitize("\x1BPq#0\x1B\\" "ok"), "ok");   // DCS … ST
    EXPECT_EQ(sanitize("\x1B(B" "ok"), "ok");           // charset designate
    EXPECT_EQ(sanitize("\x1B_" "payload\x1B\\" "ok"), "ok"); // APC … ST
}

TEST(TextSanitize, MalformedSequences) {
    // ESC + final byte (0x30-0x7E) is a valid Fe escape: stripped (ESC c=RIS).
    EXPECT_EQ(sanitize("a\x1B" "c" "b"), "ab");
    // ESC followed by a non-sequence byte: ESC dropped, byte reprocessed
    // (0x0F is a C0 control -> U+FFFD under the default policy).
    EXPECT_EQ(sanitize("a\x1B\x0F" "b"), "a\xEF\xBF\xBD" "b");
    // Stray UTF-8 continuation / overlong: replaced, escapes never formed.
    EXPECT_EQ(sanitize("a\x80" "b"), "a\xEF\xBF\xBD" "b");
    EXPECT_EQ(sanitize("\xC0\xAF"), "\xEF\xBF\xBD\xEF\xBF\xBD");
}

} // namespace
