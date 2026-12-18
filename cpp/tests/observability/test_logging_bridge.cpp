// The stdlib logging bridge seam tests — 16.5 (AVUI-OBS-034, AVUI-OBS-035).
//
// The Python runtime ships AvuiLogHandler (a logging.Handler adapter); the
// declared C++ difference (AVUI-OBS-040) is that there is no C++ bridge
// module — the C++ side binds ObservabilitySession::emit_log directly.
// This test drives the SAME shared corpus
// (tests/observability/logging_bridge_corpus.jsonl) through emit_log
// and compares the retained log documents to the corpus expectations,
// proving the two runtimes share one seam, one closed category/level
// mapping, and one bounded field pipeline.
#include <avui/observability/session.hpp>

#include <gtest/gtest.h>

#include <algorithm>
#include <fstream>
#include <iomanip>
#include <sstream>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

#ifndef AVUI_OBSERVABILITY_DATA_DIR
#define AVUI_OBSERVABILITY_DATA_DIR "../../tests/observability"
#endif

namespace {

using avui::observability::LogCategory;
using avui::observability::LogLevel;
using avui::observability::LogRecord;
using avui::observability::LogSink;
using avui::observability::ObservabilityClosedError;
using avui::observability::ObservabilityConfig;
using avui::observability::ObservabilitySession;
using avui::observability::log_category_from_string;
using avui::observability::log_level_from_string;
using avui::observability::to_string;
using nlohmann::json;

class CapturingSink final : public LogSink {
  public:
    std::vector<LogRecord> records;

    void publish(const LogRecord &record) override {
        records.push_back(record);
    }
};

// The Python bridge receives LogRecord.getMessage(), where the stdlib has
// already applied printf-style args; emit_log takes a flat message, so this
// mirrors the %-formatting for the corpus's %d / %.Nf / %s patterns.
std::string format_python(const std::string &pattern, const json &args) {
    if (!args.is_array() || args.empty()) {
        return pattern;
    }
    std::string out;
    std::size_t slot = 0;
    for (std::size_t i = 0; i < pattern.size();) {
        if (pattern[i] != '%' || i + 1 >= pattern.size() ||
            slot >= args.size()) {
            out += pattern[i];
            ++i;
            continue;
        }
        if (pattern[i + 1] == '%') {
            out += '%';
            i += 2;
            continue;
        }
        const std::size_t end = pattern.find_first_of("dfs", i + 1);
        if (end == std::string::npos) {
            out += pattern[i];
            ++i;
            continue;
        }
        const std::string spec = pattern.substr(i, end - i + 1);
        const json &value = args.at(slot++);
        if (spec.back() == 'd') {
            out += std::to_string(value.get<long long>());
        } else if (spec.back() == 'f') {
            std::size_t precision = 6;
            const std::size_t dot = spec.find('.');
            if (dot != std::string::npos && end > dot + 1) {
                precision = static_cast<std::size_t>(
                    std::stoul(spec.substr(dot + 1, end - dot - 1)));
            }
            std::ostringstream stream;
            stream << std::fixed << std::setprecision(precision)
                   << value.get<double>();
            out += stream.str();
        } else {
            out += value.get<std::string>();
        }
        i = end + 1;
    }
    return out;
}

TEST(LoggingBridge, EmitLogCorpusMatchesSharedExpectations) {
    std::ifstream in(std::string(AVUI_OBSERVABILITY_DATA_DIR) +
                     "/logging_bridge_corpus.jsonl");
    ASSERT_TRUE(in.good()) << "missing logging bridge corpus at "
                           << AVUI_OBSERVABILITY_DATA_DIR;
    std::string line;
    std::size_t cases = 0;
    std::size_t retained_cases = 0;
    std::size_t suppressed_cases = 0;
    while (std::getline(in, line)) {
        if (line.empty()) {
            continue;
        }
        ++cases;
        const json c = json::parse(line);
        const std::string name = c.at("name").get<std::string>();
        ObservabilityConfig config;
        config.log_default_level = log_level_from_string(
            c.at("defaultLevel").is_string()
                ? c.at("defaultLevel").get<std::string>()
                : "info");
        ObservabilitySession session(config);
        std::string message = c.at("msg").get<std::string>();
        message = format_python(message, c.value("args", json::array()));
        std::replace(message.begin(), message.end(), '\0', ' ');
        const json &extra = c.at("extra");
        json fields = json::object();
        for (auto item = extra.begin(); item != extra.end(); ++item) {
            fields[item.key()] = item.value();
        }
        const bool suppressed = c.at("expect").is_null();
        bool retained = false;
        if (suppressed) {
            // The suppressed case: a debug record under a warning-level
            // session — the same record the Python handler emitted.
            retained = session.emit_log(LogCategory::Plugin,
                                        LogLevel::Debug, message, fields);
            EXPECT_FALSE(retained) << name;
            ++suppressed_cases;
        } else {
            const LogCategory category = log_category_from_string(
                c.at("category").get<std::string>());
            const LogLevel level = log_level_from_string(
                c.at("level").get<std::string>());
            retained = session.emit_log(category, level, message, fields);
            EXPECT_TRUE(retained) << name;
            ++retained_cases;
        }
        const json logs = session.snapshot()["logs"];
        const json categories = logs["categories"];
        std::size_t total = 0;
        for (auto entry = categories.begin(); entry != categories.end();
             ++entry) {
            total += entry.value().size();
        }
        EXPECT_EQ(total, suppressed ? 0u : 1u) << name;
        if (suppressed) {
            continue;
        }
        const std::string category_name =
            c.at("category").get<std::string>();
        const json &category_logs =
            categories.at(category_name);
        ASSERT_FALSE(category_logs.empty()) << name;
        const json &document = category_logs.back();
        const json &expect = c.at("expect");
        EXPECT_EQ(document.at("message").get<std::string>(),
                  expect.at("message").get<std::string>())
            << name;
        EXPECT_EQ(document.at("fields"), expect.at("fields")) << name;
        EXPECT_EQ(document.value("fieldsOverflow", 0),
                  expect.at("fieldsOverflow")) << name;
    }
    EXPECT_GE(cases, 16u);
    EXPECT_GE(retained_cases, 15u);
    EXPECT_GE(suppressed_cases, 1u);
}

TEST(LoggingBridge, PublishIsWriterOwnedAndSinksSeeRetainedRecords) {
    CapturingSink sink;
    ObservabilitySession session(ObservabilityConfig{}, nullptr,
                                 {&sink});
    EXPECT_TRUE(session.emit_log(LogCategory::Plugin, LogLevel::Info,
                                "one"));
    EXPECT_TRUE(session.emit_log(LogCategory::Plugin, LogLevel::Info,
                                "two"));
    EXPECT_TRUE(sink.records.empty());
    EXPECT_EQ(session.publish(), 2u);
    ASSERT_EQ(sink.records.size(), 2u);
    EXPECT_EQ(sink.records[0].message, "one");
    EXPECT_EQ(sink.records[1].message, "two");
    EXPECT_EQ(session.publish(), 0u);
}

TEST(LoggingBridge, ClosedSessionIsTypedAndIdempotent) {
    ObservabilitySession session;
    EXPECT_TRUE(session.emit_log(LogCategory::Plugin, LogLevel::Info,
                                "before close"));
    session.close();
    EXPECT_THROW(
        session.emit_log(LogCategory::Plugin, LogLevel::Info, "after"),
        ObservabilityClosedError);
    EXPECT_EQ(session.publish(), 0u);
    session.close();
    EXPECT_TRUE(session.closed());
}

} // namespace
