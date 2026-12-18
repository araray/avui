// Progress sample ring, detail composition, and progress.* transform
// contracts.
//
// Mirrors python/tests/test_progress_engine.py step for step over the shared
// fixture corpus tests/golden/progress/progress_fixtures.jsonl
// (AVUI-OBS-025, AVUI-OBS-026, AVUI-OBS-027, AVUI-OBS-028).
#include <gtest/gtest.h>

#include <algorithm>
#include <cstdint>
#include <fstream>
#include <memory>
#include <string>
#include <vector>

#ifndef AVUI_SOURCE_DIR
#define AVUI_SOURCE_DIR "../.."
#endif

#include <avui/config/validation.hpp>
#include <avui/data/transforms.hpp>
#include <avui/render/canvas.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/text/grapheme.hpp>
#include <avui/text/width.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widget/property.hpp>
#include <avui/widgets/progress_bar.hpp>
#include <avui/widgets/text_util.hpp>

namespace avui::widgets::test {
namespace {

const char* const kSixNames[] = {"progress.count", "progress.ratio",
                                 "progress.elapsed", "progress.eta",
                                 "progress.speed", "progress.size"};

const char* const kPreexistingNames[] = {
    "to_number", "round",   "scale",      "clamp",  "format_fixed",
    "percent",   "format_bytes", "format_time", "path", "coalesce",
    "map",       "filter", "project",    "not"};

WidgetConfig make_config(std::string id) {
    WidgetConfig c;
    c.id = std::move(id);
    return c;
}

std::string paint_row(ProgressBar& bar, std::int32_t width) {
    layout::LayoutContext layout;
    bar.measure(layout, Size{width, 1});
    bar.arrange(layout, Rect{0, 0, width, 1});
    Canvas canvas(Size{width, 1});
    Painter painter(canvas, Rect{0, 0, width, 1});
    bar.paint(painter);
    std::string out;
    for (std::int32_t x = 0; x < width; ++x) {
        out += canvas.cell(Point{x, 0}).grapheme;
    }
    return out;
}

std::string expected_row(const std::string& line, std::int32_t filled,
                        std::int32_t width) {
    std::vector<std::string> cells(static_cast<std::size_t>(width), "-");
    const std::int32_t capped = std::min(filled, width);
    for (std::int32_t index = 0; index < capped; ++index) {
        cells[static_cast<std::size_t>(index)] = "#";
    }
    const std::string text =
        ellipsize(line, width, layout::EllipsisPlacement::End);
    const std::int32_t text_width =
        static_cast<std::int32_t>(text::text_width(text));
    const std::size_t start = static_cast<std::size_t>(
        std::max<std::int32_t>(0, (width - text_width) / 2));
    const std::vector<std::string_view> glyphs = text::graphemes(text);
    for (std::size_t index = 0; index < glyphs.size(); ++index) {
        cells[start + index] = std::string(glyphs[index]);
    }
    std::string out;
    for (const std::string& cell : cells) {
        out += cell;
    }
    return out;
}

struct ProgressEngineFixture : ::testing::Test {
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler{clock, queue};
    std::shared_ptr<data::TransformRegistry> transforms =
        data::TransformRegistry::with_builtins();
    WidgetTree::Config tree_config;
    std::unique_ptr<WidgetTree> tree;

    void SetUp() override {
        tree_config.queue = &queue;
        tree_config.scheduler = &scheduler;
        tree_config.transforms = transforms.get();
        tree = std::make_unique<WidgetTree>(tree_config);
    }

    ProgressBar& mount(std::unique_ptr<ProgressBar> owner) {
        ProgressBar& bar =
            static_cast<ProgressBar&>(tree->mount_root(std::move(owner)));
        queue.drain();
        return bar;
    }

    void unmount(const std::string& id) {
        tree->unmount(id);
        queue.drain();
    }

    void replay_ops(ProgressBar& bar, const nlohmann::json& ops) {
        for (const auto& op : ops) {
            const std::string kind = op.at(0).get<std::string>();
            if (kind == "set_value") {
                bar.set_value(op.at(1).get<double>());
            } else if (kind == "set_range") {
                bar.set_range(op.at(1).get<double>(),
                              op.at(2).get<double>());
            } else if (kind == "set_min") {
                bar.set_min(op.at(1).get<double>());
            } else if (kind == "set_max") {
                bar.set_max(op.at(1).get<double>());
            } else if (kind == "set_indeterminate") {
                bar.set_indeterminate(op.at(1).get<bool>());
            } else if (kind == "set_detail_fields") {
                std::vector<std::string> fields;
                for (const auto& item : op.at(1)) {
                    fields.push_back(item.get<std::string>());
                }
                bar.set_detail_fields(std::move(fields));
            } else if (kind == "advance") {
                clock.advance_ms(op.at(1).get<std::int64_t>());
                scheduler.run_due();
                queue.drain();
            } else {
                ADD_FAILURE() << kind;
            }
        }
    }
};

TEST_F(ProgressEngineFixture, SampleRingIsBoundedAndEvictionIsVisible) {
    auto owner = std::make_unique<ProgressBar>(make_config("ring"));
    ProgressBar& bar = mount(std::move(owner));
    for (int step = 0; step < 70; ++step) {
        clock.advance_ms(1);
        bar.set_value(static_cast<double>(step + 1));
    }
    nlohmann::json detail = bar.inspect()["progress_bar"];
    EXPECT_EQ(detail["sample_count"], 64u);
    EXPECT_EQ(detail["samples_evicted"], 6u);
    // The surviving ring spans samples 7..70, so the record derives its speed
    // and elapsed from those first/last entries (OBS-025/028).
    nlohmann::json record = bar.progress_record();
    EXPECT_EQ(record["value"], 70.0);
    EXPECT_EQ(record["elapsed_ms"], 70.0);
    EXPECT_EQ(record["speed"], 1.0);

    clock.advance_ms(1);
    bar.set_value(80.0);
    detail = bar.inspect()["progress_bar"];
    EXPECT_EQ(detail["sample_count"], 64u);
    EXPECT_EQ(detail["samples_evicted"], 7u);
    record = bar.progress_record();
    EXPECT_EQ(record["value"], 80.0);
    // The ring now spans (8, 8.0)..(71, 80.0): speed is (80-8)/(71-8).
    EXPECT_EQ(record["speed"], 72.0 / 63.0);
}

TEST_F(ProgressEngineFixture, PremountSetsNeverSampleWithoutAClock) {
    auto owner = std::make_unique<ProgressBar>(make_config("cold"));
    ProgressBar& bar = *owner;
    bar.set_value(30.0);
    bar.set_value(60.0);
    nlohmann::json detail = bar.inspect()["progress_bar"];
    EXPECT_EQ(detail["sample_count"], 0u);
    EXPECT_EQ(detail["samples_evicted"], 0u);
    nlohmann::json record = bar.progress_record();
    EXPECT_EQ(record["elapsed_ms"], 0.0);
    EXPECT_EQ(record["speed"], 0.0);
    EXPECT_TRUE(record["eta_ms"].is_null());

    mount(std::move(owner));
    bar.set_value(70.0);
    EXPECT_EQ(bar.inspect()["progress_bar"]["sample_count"], 1u);
}

TEST_F(ProgressEngineFixture, BoundsChangeResetsRingAndStartButNotEvictions) {
    auto owner = std::make_unique<ProgressBar>(make_config("bounds"));
    ProgressBar& bar = mount(std::move(owner));
    for (int step = 0; step < 70; ++step) {
        clock.advance_ms(1);
        bar.set_value(static_cast<double>(step + 1));
    }
    EXPECT_EQ(bar.inspect()["progress_bar"]["samples_evicted"], 6u);

    clock.advance_ms(1000);
    bar.set_range(0.0, 200.0);
    nlohmann::json detail = bar.inspect()["progress_bar"];
    EXPECT_EQ(detail["sample_count"], 0u);
    EXPECT_EQ(detail["samples_evicted"], 6u);
    EXPECT_EQ(bar.progress_record()["elapsed_ms"], 0.0);

    clock.advance_ms(1000);
    EXPECT_EQ(bar.progress_record()["elapsed_ms"], 1000.0);
    for (int step = 0; step < 65; ++step) {
        clock.advance_ms(1);
        bar.set_value(150.0 - static_cast<double>(step));
    }
    detail = bar.inspect()["progress_bar"];
    EXPECT_EQ(detail["sample_count"], 64u);
    EXPECT_EQ(detail["samples_evicted"], 7u);
}

TEST_F(ProgressEngineFixture, SpeedStaysZeroWithFewerThanTwoSamplesOrZeroSpan) {
    auto owner = std::make_unique<ProgressBar>(make_config("edges-a"));
    ProgressBar& bar = mount(std::move(owner));
    bar.set_value(50.0);
    nlohmann::json record = bar.progress_record();
    EXPECT_EQ(record["speed"], 0.0);
    EXPECT_TRUE(record["eta_ms"].is_null());

    // Second sample at the same stamp: zero span still yields zero speed.
    bar.set_value(60.0);
    record = bar.progress_record();
    EXPECT_EQ(record["speed"], 0.0);
}

TEST_F(ProgressEngineFixture, SpeedIntegratesRiseAndFallToZero) {
    auto owner = std::make_unique<ProgressBar>(make_config("edges-b"));
    ProgressBar& bar = mount(std::move(owner));
    bar.set_value(50.0);
    clock.advance_ms(1024);
    bar.set_value(60.0);
    clock.advance_ms(1024);
    bar.set_value(50.0);
    const nlohmann::json record = bar.progress_record();
    EXPECT_EQ(record["speed"], 0.0);
    EXPECT_TRUE(record["eta_ms"].is_null());
}

TEST_F(ProgressEngineFixture, ForwardSlopeDrivesSpeedAndEta) {
    auto owner = std::make_unique<ProgressBar>(make_config("edges-c"));
    ProgressBar& bar = mount(std::move(owner));
    bar.set_value(10.0);
    clock.advance_ms(1024);
    bar.set_value(12.0);
    const nlohmann::json record = bar.progress_record();
    EXPECT_EQ(record["speed"], 2.0 / 1024.0);
    EXPECT_EQ(record["eta_ms"], (100.0 - 12.0) / (2.0 / 1024.0));
}

TEST_F(ProgressEngineFixture, ReverseSlopeDrivesNegativeSpeedAndNullEta) {
    auto owner = std::make_unique<ProgressBar>(make_config("edges-d"));
    ProgressBar& bar = mount(std::move(owner));
    bar.set_value(12.0);
    clock.advance_ms(1024);
    bar.set_value(10.0);
    const nlohmann::json record = bar.progress_record();
    EXPECT_EQ(record["speed"], -(2.0 / 1024.0));
    EXPECT_TRUE(record["eta_ms"].is_null());
}

TEST_F(ProgressEngineFixture, ProgressRecordShapeIsExactAndClockDerivesElapsed) {
    auto owner = std::make_unique<ProgressBar>(make_config("shape"));
    ProgressBar& bar = mount(std::move(owner));
    bar.set_value(10.0);
    clock.advance_ms(1024);
    bar.set_value(12.0);
    clock.advance_ms(1024);
    bar.set_value(14.0);
    const nlohmann::json record = bar.progress_record();
    ASSERT_EQ(record.size(), 7u);
    for (const char* key :
         {"value", "minimum", "maximum", "indeterminate", "elapsed_ms",
          "speed", "eta_ms"}) {
        EXPECT_TRUE(record.contains(key)) << key;
    }
    EXPECT_EQ(record["value"], 14.0);
    EXPECT_EQ(record["minimum"], 0.0);
    EXPECT_EQ(record["maximum"], 100.0);
    EXPECT_EQ(record["indeterminate"], false);
    EXPECT_EQ(record["elapsed_ms"], 2048.0);
    EXPECT_EQ(record["speed"], 4.0 / 2048.0);
    EXPECT_EQ(record["eta_ms"], 44032.0);
    EXPECT_EQ(nlohmann::json::parse(record.dump()), record);

    bar.set_value(100.0);
    EXPECT_TRUE(bar.progress_record()["eta_ms"].is_null());
    bar.set_indeterminate(true);
    const nlohmann::json indeterminate = bar.progress_record();
    EXPECT_EQ(indeterminate["indeterminate"], true);
    EXPECT_TRUE(indeterminate["eta_ms"].is_null());
}

TEST(ProgressTransformCatalog, RegistrationConformanceAndScalarNamesUntouched) {
    const auto registry = data::TransformRegistry::with_builtins();
    const std::vector<std::string> names = registry->names();
    for (const char* name : kSixNames) {
        EXPECT_NE(std::find(names.begin(), names.end(), std::string(name)),
                  names.end())
            << name;
    }
    const avui::config::DeclarativeCatalog catalog =
        avui::config::core_declarative_catalog();
    for (const char* name : kSixNames) {
        EXPECT_GT(catalog.transform_types.count(name), 0u) << name;
    }
    for (const char* name : kPreexistingNames) {
        EXPECT_GT(catalog.transform_types.count(name), 0u) << name;
    }
}

TEST(ProgressTransformCatalog, FailuresAreTypedNeverExceptions) {
    const auto registry = data::TransformRegistry::with_builtins();
    nlohmann::json record = nlohmann::json::object();
    record["value"] = 0.0;
    record["minimum"] = 0.0;
    record["maximum"] = 0.0;
    record["indeterminate"] = false;
    record["elapsed_ms"] = 0.0;
    record["speed"] = 0.0;
    record["eta_ms"] = nullptr;

    data::TransformResult result =
        registry->apply("progress.count", nlohmann::json(5));
    EXPECT_FALSE(result.ok);
    EXPECT_NE(result.error.find("transform.type: progress.count expects a "
                               "progress record"),
              std::string::npos);

    nlohmann::json partial = record;
    partial.erase("eta_ms");
    result = registry->apply("progress.ratio", partial);
    EXPECT_FALSE(result.ok);
    EXPECT_NE(result.error.find("expects a progress record with eta_ms"),
              std::string::npos);

    nlohmann::json bad_type = record;
    bad_type["indeterminate"] = 1;
    result = registry->apply("progress.speed", bad_type);
    EXPECT_FALSE(result.ok);
    EXPECT_NE(
        result.error.find("boolean at progress record key 'indeterminate'"),
        std::string::npos);

    result = registry->apply("progress.eta", record);
    EXPECT_TRUE(result.ok);
    EXPECT_EQ(result.value, nlohmann::json("--"));

    result = registry->apply("nope.progress", record);
    EXPECT_FALSE(result.ok);
    EXPECT_NE(result.error.find("transform.unknown"), std::string::npos);
}

TEST_F(ProgressEngineFixture, FixtureCorpusReplaysWithParityAndDeterminism) {
    std::ifstream stream(std::string(AVUI_SOURCE_DIR) +
                         "/tests/golden/progress/progress_fixtures.jsonl");
    ASSERT_TRUE(stream.good());
    const auto registry = data::TransformRegistry::with_builtins();
    std::string line;
    std::size_t entries = 0;
    nlohmann::json first_scenario;
    while (std::getline(stream, line)) {
        if (line.empty()) {
            continue;
        }
        const nlohmann::json entry = nlohmann::json::parse(line);
        ++entries;
        const std::string name = entry.at("name").get<std::string>();
        const nlohmann::json& record = entry.at("record");
        const nlohmann::json& expect = entry.at("expect");
        for (const char* transform : kSixNames) {
            const data::TransformResult result =
                registry->apply(transform, record);
            ASSERT_TRUE(result.ok) << name << ' ' << transform << ' '
                                    << result.error;
            EXPECT_EQ(result.value, expect.at(transform)) << name;
        }

        auto owner = std::make_unique<ProgressBar>(make_config("replay"));
        ProgressBar& bar = mount(std::move(owner));
        replay_ops(bar, entry.at("scenario"));
        EXPECT_EQ(bar.progress_record(), record) << name;
        if (entry.contains("detail_fields")) {
            std::string segments_line;
            for (const auto& field : entry.at("detail_fields")) {
                const data::TransformResult result = registry->apply(
                    field.get<std::string>(), bar.progress_record());
                if (!segments_line.empty()) {
                    segments_line += ' ';
                }
                segments_line += result.ok
                                     ? result.value.get<std::string>()
                                     : std::string("(format error)");
            }
            EXPECT_EQ(segments_line,
                      entry.at("expect_line").get<std::string>())
                << name;
        }
        unmount("replay");
        if (first_scenario.is_null()) {
            first_scenario = entry.at("scenario");
        }
    }
    EXPECT_GT(entries, 0u);

    // Determinism: replaying the first scenario reproduces the record.
    nlohmann::json once;
    {
        auto owner = std::make_unique<ProgressBar>(make_config("replay"));
        ProgressBar& bar = mount(std::move(owner));
        replay_ops(bar, first_scenario);
        once = bar.progress_record();
        unmount("replay");
    }
    {
        auto owner = std::make_unique<ProgressBar>(make_config("replay"));
        ProgressBar& bar = mount(std::move(owner));
        replay_ops(bar, first_scenario);
        EXPECT_EQ(once, bar.progress_record());
        unmount("replay");
    }
}

TEST_F(ProgressEngineFixture, EmptyDetailFieldsReproduceTodaysRendering) {
    auto owner = std::make_unique<ProgressBar>(make_config("plain"));
    owner->set_value(25.0);
    owner->set_formatter("percent");
    ProgressBar& bar = mount(std::move(owner));
    EXPECT_TRUE(bar.detail_fields().empty());
    EXPECT_EQ(paint_row(bar, 10), "##-25%----");
    EXPECT_EQ(bar.accessible_value_text(), "25% (range 0 to 100)");
    EXPECT_TRUE(bar.inspect()["progress_bar"]["detail_errors"].is_null());
}

TEST_F(ProgressEngineFixture, DetailCompositionReplacesValueTextAndKeepsLabel) {
    auto owner = std::make_unique<ProgressBar>(make_config("detailed"));
    owner->set_label("Copying");
    owner->set_formatter("percent");
    owner->set_detail_fields({"progress.count"});
    ProgressBar& bar = mount(std::move(owner));
    bar.set_value(40.0);
    clock.advance_ms(1024);
    bar.set_value(46.0);
    const std::string row = paint_row(bar, 24);
    EXPECT_NE(row.find("Copying 46 of 100"), std::string::npos);
    EXPECT_EQ(row.find("46%"), std::string::npos);
    EXPECT_EQ(row, expected_row("Copying 46 of 100", 11, 24));
    EXPECT_EQ(bar.accessible_value_text(),
             "Copying: 46% (range 0 to 100)");

    const nlohmann::json inspected = bar.inspect()["progress_bar"];
    EXPECT_EQ(inspected["detail_fields"],
              nlohmann::json::array({"progress.count"}));
    EXPECT_TRUE(inspected["detail_errors"].is_null());
}

TEST_F(ProgressEngineFixture, DetailSegmentsUseTheFormatErrorFallback) {
    auto owner = std::make_unique<ProgressBar>(make_config("fallback"));
    owner->set_detail_fields({"progress.count", "bogus.name"});
    ProgressBar& bar = mount(std::move(owner));
    bar.set_value(14.0);
    clock.advance_ms(1024);
    bar.set_value(16.0);
    EXPECT_EQ(paint_row(bar, 24),
              expected_row("16 of 100 (format error)", 3, 24));
    const nlohmann::json errors =
        bar.inspect()["progress_bar"]["detail_errors"];
    ASSERT_TRUE(errors.is_array());
    EXPECT_EQ(errors.size(), 1u);
    EXPECT_NE(errors.at(0).get<std::string>().find("transform.unknown"),
              std::string::npos);
}

TEST_F(ProgressEngineFixture, IndeterminateDetailFieldsRenderTodaysPulse) {
    auto owner = std::make_unique<ProgressBar>(make_config("busy"));
    owner->set_detail_fields({"progress.count", "progress.eta"});
    owner->set_indeterminate(true);
    ProgressBar& bar = mount(std::move(owner));
    EXPECT_EQ(paint_row(bar, 12), "*-----------");
    EXPECT_EQ(bar.accessible_value_text(), "working");
    EXPECT_TRUE(bar.inspect()["progress_bar"]["detail_errors"].is_null());
}

TEST_F(ProgressEngineFixture, DetailLineEllipsizesToTheAvailableWidth) {
    auto owner = std::make_unique<ProgressBar>(make_config("narrow"));
    owner->set_detail_fields({"progress.count", "progress.eta"});
    ProgressBar& bar = mount(std::move(owner));
    bar.set_value(10.0);
    clock.advance_ms(1024);
    bar.set_value(12.0);
    clock.advance_ms(1024);
    bar.set_value(14.0);
    EXPECT_EQ(paint_row(bar, 8), expected_row("14 of 100 0:44", 1, 8));
}

TEST(ProgressDetailPolicy, DetailFieldsValidationIsTypedAndBounded) {
    ProgressBar bar(make_config("policy"));
    try {
        bar.set_detail_fields({"a", "b", "c", "d", "e"});
        FAIL() << "expected PropertyError";
    } catch (const PropertyError& error) {
        EXPECT_NE(std::string(error.what()).find("at most 4"),
                 std::string::npos);
    }
    try {
        bar.detail_fields_property().set(
            nlohmann::json("progress.count"));
        FAIL() << "expected PropertyError";
    } catch (const PropertyError& error) {
        EXPECT_NE(std::string(error.what())
                      .find("expected a list of transform names"),
                 std::string::npos);
    }
    try {
        bar.set_detail_fields({"progress.count", ""});
        FAIL() << "expected PropertyError";
    } catch (const PropertyError& error) {
        EXPECT_NE(std::string(error.what()).find("non-empty"),
                 std::string::npos);
    }
    EXPECT_TRUE(
        bar.set_detail_fields({"progress.count", "progress.count"}));
    EXPECT_EQ(bar.detail_fields(),
              (std::vector<std::string>{"progress.count", "progress.count"}));

    EXPECT_TRUE(bar.set_detail_fields({}));
    EXPECT_TRUE(bar.detail_fields().empty());
    EXPECT_TRUE(bar.detail_fields_property().assign_config(
        nlohmann::json::array({"progress.ratio"})));
    EXPECT_EQ(bar.detail_fields(),
              (std::vector<std::string>{"progress.ratio"}));
}

avui::config::ConstructionResult
construct_plan(std::string_view source) {
    avui::config::SourceResult parsed =
        avui::config::parse_app_source(source, "progress-engine-test.yaml");
    if (!parsed.document.has_value()) {
        avui::config::ConstructionResult result;
        result.source = std::move(parsed);
        return result;
    }
    avui::config::ConstructionResult result =
        avui::config::build_app_construction_plan(std::move(*parsed.document));
    result.source.diagnostics.insert(result.source.diagnostics.begin(),
                                     parsed.diagnostics.begin(),
                                     parsed.diagnostics.end());
    return result;
}

bool any_message(const avui::config::ConstructionResult& result,
                std::string_view needle) {
    return std::any_of(result.source.diagnostics.begin(),
                       result.source.diagnostics.end(),
                       [needle](const auto& diagnostic) {
                           return diagnostic.message.find(std::string(needle)) !=
                                  std::string::npos;
                       });
}

TEST(ProgressDeclarative, DetailFieldsValidateThroughThePlan) {
    const auto construct = [](const std::string& fields) {
        const std::string source =
            "schema: avui.app/v1\n"
            "application: {name: Demo, id: com.example.demo, profile: core}\n"
            "models:\n"
            "  progress: {type: scalar}\n"
            "views:\n"
            "  main:\n"
            "    children:\n"
            "      - id: bar\n"
            "        type: progress-bar\n"
            "        model: model:progress\n"
            "        detail_fields: " + fields + "\n";
        return construct_plan(source);
    };

    const avui::config::ConstructionResult ok =
        construct("[progress.count, progress.eta]");
    EXPECT_TRUE(ok.ok());

    const avui::config::ConstructionResult over_limit =
        construct("[a-one, b-two, c-three, d-four, e-five]");
    EXPECT_TRUE(over_limit.has_errors());
    EXPECT_TRUE(any_message(over_limit, "detail_fields"));

    const avui::config::ConstructionResult unregistered =
        construct("[progress.count, bogus.name]");
    EXPECT_TRUE(unregistered.has_errors());
    EXPECT_TRUE(any_message(
        unregistered,
        "progress-bar detail_fields names an unregistered transform "
        "'bogus.name'"));
}

} // namespace
} // namespace avui::widgets::test
