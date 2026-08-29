// Budget-bounded regex engine tests — the AVUI-DAT-021/022 support engine
// (the parser corpus drives the end-to-end regex parser behavior).
#include <gtest/gtest.h>

#include <string>

#include <avui/data/regex_lite.hpp>

namespace avui::data::test {
namespace {

BudgetRegex compile(const std::string& pattern, bool multiline = false) {
    BudgetRegex re;
    BudgetRegex::CompileError error;
    EXPECT_TRUE(BudgetRegex::compile(pattern, re, error, multiline))
        << pattern << ": " << error.message;
    return re;
}

TEST(BudgetRegex, LiteralsAndSearch) {
    const auto re = compile("world");
    const auto m = re.search("hello world");
    ASSERT_TRUE(m.matched);
    EXPECT_EQ(m.matched_text, "world");
    EXPECT_FALSE(re.search("hello").matched);
}

TEST(BudgetRegex, ClassesQuantifiersAnchors) {
    EXPECT_TRUE(compile("^[0-9]+$").search("12345").matched);
    EXPECT_FALSE(compile("^[0-9]+$").search("1234a").matched);
    EXPECT_TRUE(compile("[^0-9]+").search("123abc").matched);
    EXPECT_TRUE(compile("a{2,3}").search("caaaab").matched);
    EXPECT_TRUE(compile("a{2,}").search("caaaaab").matched);
    EXPECT_TRUE(compile("colou?r").search("color").matched);
    EXPECT_TRUE(compile("colou?r").search("colour").matched);
    EXPECT_TRUE(compile("\\d\\d-\\d\\d").search("call 555-12 now").matched);
    EXPECT_TRUE(compile("^\\s+$").search(" \t\n\r").matched);
}

TEST(BudgetRegex, AlternationAndGroups) {
    const auto re = compile("(cat|dog)s?");
    EXPECT_TRUE(re.search("dogs").matched);
    EXPECT_TRUE(re.search("a cat").matched);
    EXPECT_FALSE(re.search("bird").matched);
    const auto num = compile("(?:ab)+");
    EXPECT_TRUE(num.search("ababab").matched);
}

TEST(BudgetRegex, NamedGroupsExtract) {
    const auto re = compile("(?P<k>\\w+)=(?P<v>\\d+)");
    const auto m = re.search("set alpha=42 done");
    ASSERT_TRUE(m.matched);
    EXPECT_EQ(m.named.at("k"), "alpha");
    EXPECT_EQ(m.named.at("v"), "42");
    ASSERT_EQ(m.groups.size(), 2u);
    EXPECT_TRUE(m.groups[0].has_value());
}

TEST(BudgetRegex, LazyQuantifiers) {
    const auto m = compile("a.*?b").search("aXXbYYb");
    ASSERT_TRUE(m.matched);
    EXPECT_EQ(m.matched_text, "aXXb");
}

TEST(BudgetRegex, MultilineAnchors) {
    const auto re = compile("^b", true);
    EXPECT_TRUE(re.search("a\nb").matched);
    EXPECT_FALSE(compile("^b").search("a\nb").matched);
}

TEST(BudgetRegex, DotMatchesOneCodePointNotOneByte) {
    // é is two UTF-8 bytes but one code point.
    const auto m = compile("^.$").search("é");
    EXPECT_TRUE(m.matched);
    EXPECT_FALSE(compile("^..$").search("é").matched);
}

TEST(BudgetRegex, EmptyLoopTerminates) {
    // (a*)* must not loop forever even without budget pressure.
    const auto m = compile("(a*)*b").search("aaab");
    EXPECT_TRUE(m.matched);
    EXPECT_TRUE(compile("(a*)*").search("zzz").matched); // empty match
}

TEST(BudgetRegex, BudgetExhaustionIsACleanAbort) {
    const auto re = compile("(a+)+$");
    const auto m = re.search(std::string(28, 'a') + "!", 5000);
    EXPECT_FALSE(m.matched);
    EXPECT_TRUE(m.budget_exceeded);
}

TEST(BudgetRegex, CompileErrors) {
    BudgetRegex re;
    BudgetRegex::CompileError error;
    EXPECT_FALSE(BudgetRegex::compile("(unclosed", re, error));
    EXPECT_FALSE(BudgetRegex::compile("a{999}", re, error)); // bounded max
    EXPECT_FALSE(BudgetRegex::compile("*x", re, error));
    EXPECT_FALSE(BudgetRegex::compile("(?i)flags", re, error));
    EXPECT_FALSE(BudgetRegex::compile("[z-a]", re, error));
    EXPECT_FALSE(BudgetRegex::compile("a**", re, error));
    EXPECT_FALSE(BudgetRegex::compile("a{2}{3}", re, error));
}

} // namespace
} // namespace avui::data::test
