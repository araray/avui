// Parser library tests — Table 7.12 (AVUI-DAT-021/022/023). The conformance
// corpus is a committed cross-language data file (parser_corpus.jsonl): one
// JSON object per line with {name, parser, options?, keep_raw?, input,
// records, skipped, malformed, short_rows?, run_error?}. An expected record
// of {"_error": true} asserts the actual record carries an `_error` field
// (messages are implementation text, shapes are conformance).
#include <gtest/gtest.h>

#include <fstream>
#include <sstream>
#include <string>

#include <avui/data/parsers.hpp>

namespace avui::data::test {
namespace {

// --- corpus driver ---

void check_records(const std::vector<nlohmann::json>& expected,
                   const std::vector<nlohmann::json>& actual,
                   const std::string& name) {
    ASSERT_EQ(actual.size(), expected.size()) << name;
    for (std::size_t i = 0; i < expected.size(); ++i) {
        if (expected[i].is_object() &&
            expected[i].value("_error", false) == true &&
            expected[i].size() == 1) {
            EXPECT_TRUE(actual[i].contains("_error"))
                << name << " record " << i << ": " << actual[i].dump();
            continue;
        }
        EXPECT_EQ(actual[i], expected[i])
            << name << " record " << i;
    }
}

TEST(ParserCorpus, ConformanceCases) {
    std::ifstream in(std::string(AVUI_PARSER_DATA_DIR) + "/parser_corpus.jsonl");
    ASSERT_TRUE(in) << "corpus file missing";
    std::string line;
    int cases = 0;
    while (std::getline(in, line)) {
        if (line.empty() || line.front() == '#') {
            continue;
        }
        ++cases;
        const nlohmann::json c = nlohmann::json::parse(line);
        const std::string name = c.at("name").get<std::string>();
        ParserSpec spec;
        spec.kind = c.at("parser").get<std::string>();
        spec.options = c.value("options", nlohmann::json::object());
        if (c.contains("keep_raw")) {
            spec.keep_raw = c.at("keep_raw").get<bool>();
        }
        std::unique_ptr<RecordParser> parser;
        ASSERT_NO_THROW(parser = RecordParser::create(spec)) << name;
        parser->feed(c.at("input").get<std::string>());
        const ParseOutcome outcome = parser->finish();
        check_records(c.at("records").get<std::vector<nlohmann::json>>(),
                      outcome.records, name);
        EXPECT_EQ(outcome.skipped, c.value("skipped", 0)) << name;
        EXPECT_EQ(outcome.malformed, c.value("malformed", 0)) << name;
        EXPECT_EQ(outcome.short_rows, c.value("short_rows", 0)) << name;
        EXPECT_EQ(outcome.run_error, c.value("run_error", false)) << name;
    }
    EXPECT_GE(cases, 35) << "corpus shrank?";
}

// --- direct behavior ---

TEST(Parsers, KeepRawDefaultsPerKind) {
    // DS:DATA-050: true for raw/lines, false for structured parsers.
    EXPECT_TRUE(default_keep_raw("raw"));
    EXPECT_TRUE(default_keep_raw("lines"));
    for (const char* k : {"columns", "csv", "tsv", "json", "jsonl", "regex",
                          "kv", "proc", "passthrough"}) {
        EXPECT_FALSE(default_keep_raw(k)) << k;
    }
}

TEST(Parsers, UnknownKindThrowsAtDeclaration) {
    ParserSpec spec;
    spec.kind = "bogus";
    EXPECT_THROW(RecordParser::create(spec), ParserError);
    // An uncompilable regex is a config error, not a per-record failure.
    spec.kind = "regex";
    spec.options = {{"pattern", "(unclosed"}};
    EXPECT_THROW(RecordParser::create(spec), ParserError);
}

TEST(Parsers, PassthroughValidatesStructure) {
    ParserSpec spec;
    spec.kind = "passthrough";
    auto parser = RecordParser::create(spec);
    parser->feed_record(nlohmann::json{{"a", 1}});
    parser->feed_record(42); // non-conforming
    parser->feed_record(nlohmann::json::array({1, 2}));
    const ParseOutcome outcome = parser->finish();
    ASSERT_EQ(outcome.records.size(), 3u);
    EXPECT_EQ(outcome.records[0], nlohmann::json({{"a", 1}}));
    EXPECT_TRUE(outcome.records[1].contains("_error"));
    EXPECT_TRUE(outcome.records[2].contains("_error"));
    EXPECT_EQ(outcome.malformed, 2u);
}

TEST(Parsers, SanitizeBeforeParsingStripsOscAlways) {
    // AVUI-DAT-023 / DS:SEC-011: an OSC 52 clipboard-write attempt inside
    // provider output is stripped before parsing, never interpreted.
    const std::string hostile =
        "{\"a\": \"safe\"}\n\x1b]52;c;SGFja2Vk\x07{\"a\": \"after\"}\n";
    ParserSpec spec;
    spec.kind = "jsonl";
    auto parser = RecordParser::create(spec);
    parser->feed(sanitize_for_parsing(hostile));
    const ParseOutcome outcome = parser->finish();
    ASSERT_EQ(outcome.records.size(), 2u);
    EXPECT_EQ(outcome.records[0].at("a"), "safe");
    EXPECT_EQ(outcome.records[1].at("a"), "after");
    // ANSI SGR codes are stripped too.
    auto p2 = RecordParser::create(spec);
    p2->feed(sanitize_for_parsing("\x1b[31m{\"a\": 1}\x1b[0m\n"));
    const ParseOutcome o2 = p2->finish();
    ASSERT_EQ(o2.records.size(), 1u);
    EXPECT_EQ(o2.records[0].at("a"), 1);
}

TEST(Parsers, IncrementalSanitizerCarriesEscapeStateAcrossChunks) {
    IncrementalParserSanitizer sanitizer;
    EXPECT_EQ(sanitizer.feed("safe\x1b"), "safe");
    EXPECT_EQ(sanitizer.feed("]52;c;hidden\nclipboard\x1b"), "");
    EXPECT_EQ(sanitizer.feed("\\after\t"), "after       ");
    EXPECT_EQ(sanitizer.feed("\x1b[3"), "");
    EXPECT_EQ(sanitizer.feed("1mred\x1bPprivate\x1b"), "red");
    EXPECT_EQ(sanitizer.feed("\\visible"), "visible");
    EXPECT_EQ(sanitizer.finish(), "");
    EXPECT_EQ(sanitizer.finish(), "");
    EXPECT_THROW(sanitizer.feed("late"), ParserError);

    sanitizer.reset();
    EXPECT_EQ(sanitizer.feed("again"), "again");
}

TEST(Parsers, ParserAwareSanitizerPreservesOnlyLexicalTabs) {
    ParserSpec raw;
    raw.kind = "raw";
    EXPECT_EQ(sanitize_for_parsing("a\tb\n", raw), "a       b\n");

    ParserSpec tsv;
    tsv.kind = "tsv";
    EXPECT_TRUE(parser_preserves_lexical_tabs(tsv));
    EXPECT_EQ(sanitize_for_parsing("a\tb\n", tsv), "a\tb\n");

    ParserSpec columns;
    columns.kind = "columns";
    columns.options = {{"sep", "\t"}};
    EXPECT_TRUE(parser_preserves_lexical_tabs(columns));
    EXPECT_EQ(sanitize_for_parsing("a\tb\n", columns), "a\tb\n");

    ParserSpec csv;
    csv.kind = "csv";
    csv.options = {{"delimiter", "\t"}};
    EXPECT_TRUE(parser_preserves_lexical_tabs(csv));

    ParserSpec kv;
    kv.kind = "kv";
    kv.options = {{"pair_sep", "\t"}};
    EXPECT_TRUE(parser_preserves_lexical_tabs(kv));
}

TEST(Parsers, IncrementalFeedAcrossChunks) {
    ParserSpec spec;
    spec.kind = "jsonl";
    auto parser = RecordParser::create(spec);
    parser->feed("{\"a\": 1}\n{\"a\":");
    EXPECT_TRUE(parser->take_records().size() == 1u);
    parser->feed(" 2}\n");
    const ParseOutcome outcome = parser->finish();
    ASSERT_EQ(outcome.records.size(), 1u);
    EXPECT_EQ(outcome.records[0].at("a"), 2);
}

TEST(Parsers, RegexBudgetCutsOffCatastrophicPattern) {
    // AVUI-DAT-022: a pattern exceeding the per-record budget aborts the
    // parse with a "pattern too slow" run-level error — never a hang.
    ParserSpec spec;
    spec.kind = "regex";
    spec.options = {{"pattern", "(x+)+$"}, {"budget", 10000}};
    auto parser = RecordParser::create(spec);
    parser->feed("xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx!\n");
    const ParseOutcome outcome = parser->finish();
    EXPECT_TRUE(outcome.run_error);
    EXPECT_NE(outcome.error.find("too slow"), std::string::npos);
}

TEST(Parsers, ColumnsMaxsplitExplicitOverridesNamesDefault) {
    ParserSpec spec;
    spec.kind = "columns";
    spec.options = {{"names", nlohmann::json::array({"a", "b", "c"})},
                    {"maxsplit", 0}};
    auto parser = RecordParser::create(spec);
    parser->feed("1 2 3\n");
    const ParseOutcome outcome = parser->finish();
    // maxsplit 0: one field only; b/c pad with nulls (counted).
    ASSERT_EQ(outcome.records.size(), 1u);
    EXPECT_EQ(outcome.records[0].at("a"), "1 2 3");
    EXPECT_EQ(outcome.records[0].at("b"), nullptr);
    EXPECT_EQ(outcome.short_rows, 1u);
}

TEST(Parsers, JsonlBlankLinesAreNotRecords) {
    ParserSpec spec;
    spec.kind = "jsonl";
    auto parser = RecordParser::create(spec);
    parser->feed("\n{\"a\": 1}\n   \n");
    const ParseOutcome outcome = parser->finish();
    EXPECT_EQ(outcome.records.size(), 1u);
    EXPECT_EQ(outcome.malformed, 0u);
    EXPECT_EQ(outcome.skipped, 0u);
}

} // namespace
} // namespace avui::data::test
