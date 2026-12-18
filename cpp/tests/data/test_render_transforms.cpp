// Render transform tests — 16.4 (AVUI-OBS-031, AVUI-OBS-032): the
// pretty and traceback twins, their committed byte-parity corpora, and
// the crash-seam equivalence (the traceback transform renders exactly
// what the crash capture produced, with planted secrets absent end-to-end).
#include <gtest/gtest.h>

#include <chrono>
#include <fstream>
#include <set>
#include <sstream>
#include <string>

#include <avui/data/transforms.hpp>
#include <avui/persistence/crash_report.hpp>

#ifndef AVUI_TRANSFORM_DATA_DIR
#define AVUI_TRANSFORM_DATA_DIR "tests/data/transforms"
#endif

namespace avui::data::test {
namespace {

using nlohmann::json;

const std::shared_ptr<TransformRegistry> kRegistry =
    TransformRegistry::with_builtins();

json traceback_record(std::size_t index) {
    return json{
        {"type", "ValueError"},
        {"code", "E" + std::to_string(index)},
        {"category", "runtime"},
        {"summary", "summary " + std::to_string(index)},
        {"detail", "detail " + std::to_string(index)},
        {"context", json{{"attempt", index}}},
        {"source", "test.cpp:" + std::to_string(index)},
        {"retrySafe", false},
        {"remediation", ""},
        {"sanitized", true},
    };
}

TEST(RenderTransforms, RegistryNamesCarryBothRenderTransforms) {
    const auto names = kRegistry->names();
    EXPECT_TRUE(std::find(names.begin(), names.end(), "pretty") !=
              names.end());
    EXPECT_TRUE(std::find(names.begin(), names.end(), "traceback") !=
              names.end());
}

TEST(RenderTransforms, PrettyCorpusByteParity) {
    std::ifstream in(std::string(AVUI_TRANSFORM_DATA_DIR) +
                     "/pretty_corpus.jsonl");
    ASSERT_TRUE(in.good()) << "missing pretty corpus at "
                           << AVUI_TRANSFORM_DATA_DIR;
    std::string line;
    std::size_t cases = 0;
    while (std::getline(in, line)) {
        if (line.empty()) {
            continue;
        }
        ++cases;
        const json c = json::parse(line);
        const std::string name = c.at("name").get<std::string>();
        const TransformResult r = kRegistry->apply("pretty", c.at("input"));
        ASSERT_TRUE(r.ok) << name << ": " << r.error;
        ASSERT_TRUE(r.value.is_string()) << name;
        EXPECT_EQ(r.value.get<std::string>(),
                  c.at("expect").get<std::string>())
            << name;
    }
    EXPECT_GE(cases, 30u);
}

TEST(RenderTransforms, TracebackCorpusByteParity) {
    std::ifstream in(std::string(AVUI_TRANSFORM_DATA_DIR) +
                     "/traceback_corpus.jsonl");
    ASSERT_TRUE(in.good()) << "missing traceback corpus at "
                           << AVUI_TRANSFORM_DATA_DIR;
    std::string line;
    std::size_t cases = 0;
    while (std::getline(in, line)) {
        if (line.empty()) {
            continue;
        }
        ++cases;
        const json c = json::parse(line);
        const std::string name = c.at("name").get<std::string>();
        const TransformResult r =
            kRegistry->apply("traceback", c.at("chain"));
        ASSERT_TRUE(r.ok) << name << ": " << r.error;
        ASSERT_TRUE(r.value.is_string()) << name;
        EXPECT_EQ(r.value.get<std::string>(),
                  c.at("expect").get<std::string>())
            << name;
    }
    EXPECT_GE(cases, 12u);
}

TEST(RenderTransforms, PrettyRootScalarsAndLockedShape) {
    EXPECT_EQ(kRegistry->apply("pretty", json(42)).value,
              json("int 42"));
    EXPECT_EQ(kRegistry->apply("pretty", json(nullptr)).value, json("null"));
    EXPECT_EQ(kRegistry->apply("pretty", json(true)).value,
              json("bool true"));
    EXPECT_EQ(kRegistry->apply("pretty", json(3.5)).value,
              json("float 3.5"));
    EXPECT_EQ(kRegistry->apply("pretty", json("x")).value,
              json("string \"x\""));
    const json nested = json{
        {"a", 1}, {"b", json{1, 2}}, {"c", "x"},
        {"d", nullptr}, {"e", true}, {"f", 3.5}};
    EXPECT_EQ(kRegistry->apply("pretty", nested).value,
              json("object (6)\n"
                   "  a: int 1\n"
                   "  b: array (2)\n"
                   "    [0] int 1\n"
                   "    [1] int 2\n"
                   "  c: string \"x\"\n"
                   "  d: null\n"
                   "  e: bool true\n"
                   "  f: float 3.5"));
}

TEST(RenderTransforms, PrettyBreadthAndDepthMarkersAreVisible) {
    json wide = json::object();
    for (std::size_t index = 0; index < 37; ++index) {
        const std::string pad = index < 10 ? "0" : "";
        wide["key" + pad + std::to_string(index)] = index;
    }
    const std::string rendered =
        kRegistry->apply("pretty", wide).value.get<std::string>();
    EXPECT_NE(rendered.find("… +5 more"), std::string::npos);
    EXPECT_NE(rendered.find("key31: int 31"), std::string::npos);
    EXPECT_EQ(rendered.find("key32: int 32"), std::string::npos);

    json deep = json::object();
    json *cursor = &deep;
    for (int level = 0; level < 9; ++level) {
        cursor->operator[]("child") = json::object();
        cursor = &cursor->at("child");
    }
    cursor->operator[]("leaf") = 1;
    const std::string deep_text =
        kRegistry->apply("pretty", deep).value.get<std::string>();
    EXPECT_NE(deep_text.find("object …"), std::string::npos);
    EXPECT_EQ(deep_text.find("object (1)\n"), std::size_t(0));
}

TEST(RenderTransforms, TracebackElisionAndLocalBounds) {
    json frames = json::array();
    for (std::size_t index = 0; index < 40; ++index) {
        frames.push_back(json{
            {"location", "f" + std::to_string(index) + ".c"},
            {"function", "fn" + std::to_string(index)}});
    }
    json frame_record = traceback_record(1);
    frame_record["frames"] = frames;
    json frame_chain = json::array();
    frame_chain.push_back(frame_record);
    const std::string rendered =
        kRegistry->apply("traceback", frame_chain).value.get<std::string>();
    EXPECT_NE(rendered.find("… 8 frames elided"), std::string::npos);
    EXPECT_NE(rendered.find("frame 16:"), std::string::npos);
    EXPECT_EQ(rendered.find("frame 17:"), std::string::npos);
    EXPECT_NE(rendered.find("frame 25:"), std::string::npos);
    EXPECT_NE(rendered.find("frame 40:"), std::string::npos);

    json locals = json::object();
    for (std::size_t index = 0; index < 14; ++index) {
        const std::string pad = index < 10 ? "0" : "";
        locals["v" + pad + std::to_string(index)] =
            "value-" + std::to_string(index);
    }
    json wide_frame = json{{"location", "a.c"},
                          {"function", "af"},
                          {"locals", locals}};
    json wide_record = traceback_record(1);
    wide_record["frames"] = json::array();
    wide_record["frames"].push_back(wide_frame);
    json wide_chain = json::array();
    wide_chain.push_back(wide_record);
    const std::string wide_locals =
        kRegistry->apply("traceback", wide_chain).value.get<std::string>();
    EXPECT_NE(wide_locals.find("v09 = \"value-9\""), std::string::npos);
    EXPECT_NE(wide_locals.find("… +4 more"), std::string::npos);
}

void expect_traceback_failure(const json &chain,
                             const std::string &fragment) {
    const TransformResult r = kRegistry->apply("traceback", chain);
    ASSERT_FALSE(r.ok);
    EXPECT_NE(r.error.find(fragment), std::string::npos) << r.error;
}

TEST(RenderTransforms, TracebackFailurePathsAreStable) {
    expect_traceback_failure(json(17),
        "transform.type: traceback expects an array of exception records");
    expect_traceback_failure(json::array({json(1)}),
        "transform.type: traceback record 1 must be an object");
    json unknown = traceback_record(0);
    unknown["bogus"] = 1;
    expect_traceback_failure(json::array({traceback_record(0), unknown}),
        "transform.type: traceback record 2 has unknown key 'bogus'");
    json unsanitized = traceback_record(1);
    unsanitized["sanitized"] = false;
    expect_traceback_failure(json::array({unsanitized}),
        "transform.type: traceback record 1 is not marked sanitized");
    json bad_summary = traceback_record(1);
    bad_summary["summary"] = 5;
    expect_traceback_failure(json::array({bad_summary}),
        "transform.type: traceback record 1 key 'summary' must be a string");
    json bad_retry = traceback_record(1);
    bad_retry["retrySafe"] = "yes";
    expect_traceback_failure(json::array({bad_retry}),
        "key 'retrySafe' must be a boolean");
    json missing = json::object();
    missing["type"] = "ValueError";
    expect_traceback_failure(json::array({missing}),
        "transform.type: traceback record 1 is missing key 'code'");
    json missing_context = traceback_record(1);
    missing_context.erase("context");
    expect_traceback_failure(json::array({missing_context}),
        "KeyError: 'context'");
    json scalar_context = traceback_record(1);
    scalar_context["context"] = json{{"k", json::array({1})}};
    expect_traceback_failure(json::array({scalar_context}),
        "transform.type: traceback record 1 'context' values must be "
        "scalars");
    json bad_frames = traceback_record(1);
    bad_frames["frames"] = json::array({json{{"nope", 1}}});
    expect_traceback_failure(json::array({bad_frames}),
        "transform.type: traceback frame of record 1 has unknown key "
        "'nope'");
    json seventeen = json::array();
    for (std::size_t index = 0; index < 17; ++index) {
        seventeen.push_back(traceback_record(index));
    }
    expect_traceback_failure(seventeen,
        "transform.bounds: traceback chain exceeds 16 records");
    // The boundary itself stays accepted.
    json sixteen = json::array();
    for (std::size_t index = 0; index < 16; ++index) {
        sixteen.push_back(traceback_record(index));
    }
    const TransformResult boundary = kRegistry->apply("traceback", sixteen);
    EXPECT_TRUE(boundary.ok);
    EXPECT_NE(boundary.value.get<std::string>()
                  .find("exception 16/16"),
              std::string::npos);
}

TEST(RenderTransforms, CrashSeamEquivalenceAndRedaction) {
    const std::string secret = "sk-live-topsecret";
    const std::runtime_error error(
        "connection failed with token=" + secret);
    persistence::CrashReportContext context;
    context.application_id = "demo";
    context.application_version = "1.2.3";
    context.lifecycle_state = "terminated";
    context.created_at = "2026-12-14T12:00:00.000Z";
    context.platform = {{"system", "test"}, {"machine", "fixture"}};
    context.redaction_policy.secret_values = {secret};
    const json report = persistence::build_crash_report(context, error);

    const std::string rendered = persistence::render_crash_chain(report);
    const TransformResult direct =
        kRegistry->apply("traceback", report.at("exceptionChain"));
    ASSERT_TRUE(direct.ok) << direct.error;
    EXPECT_EQ(rendered, direct.value.get<std::string>());
    EXPECT_EQ(rendered.find(secret), std::string::npos);
    EXPECT_NE(rendered.find("***REDACTED***"), std::string::npos);

    // write_crash_text_export chmods the target directory to 0700; give
    // it a directory this run owns (temp_directory_path() itself is not
    // chmoddable by an unprivileged process).
    const auto directory =
        std::filesystem::temp_directory_path() /
        ("r5d-crash-seam-" +
         std::to_string(std::chrono::steady_clock::now()
                            .time_since_epoch()
                            .count()));
    std::filesystem::create_directories(directory);
    const auto text_path = persistence::write_crash_text_export(
        directory / "chain.txt", report);
    const auto markdown_path = persistence::write_crash_text_export(
        directory / "chain.md", report,
        persistence::ExportFormat::Markdown);
    std::ifstream text_in(text_path, std::ios::binary);
    std::stringstream text_buffer;
    text_buffer << text_in.rdbuf();
    EXPECT_EQ(text_buffer.str(), rendered);
    std::ifstream markdown_in(markdown_path, std::ios::binary);
    std::stringstream markdown_buffer;
    markdown_buffer << markdown_in.rdbuf();
    EXPECT_EQ(markdown_buffer.str(), rendered);
    std::filesystem::remove_all(directory);
}

} // namespace
} // namespace avui::data::test
