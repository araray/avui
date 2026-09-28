// Shared runner for the cross-runtime eviction-under-scroll corpus
// (AVUI-DAT-026, DS:CMP-022). The JSON fixture lives at
// tests/data/eviction_under_scroll.json in the repository root and is
// consumed by the identical Python test, pinning byte-stable headless
// canvas rows and marker state for ListView and Table.
//
// Test-only helper (not part of avui_core).
#pragma once

#include <filesystem>
#include <fstream>
#include <map>
#include <string>
#include <vector>

#include <gtest/gtest.h>

#include <avui/data/models.hpp>
#include <avui/render/canvas.hpp>
#include <avui/widgets/list_view.hpp>
#include <avui/widgets/table.hpp>

#ifndef AVUI_GOLDEN_DIR
#define AVUI_GOLDEN_DIR "../../tests/golden/display-lists"
#endif

namespace avui::widgets::test {

// <repo>/tests/data — derived from the already-provided golden data dir
// (<repo>/tests/golden/display-lists) so no additional CMake definition is
// needed for this leaf task.
inline std::filesystem::path eviction_corpus_path() {
    return std::filesystem::path(AVUI_GOLDEN_DIR)
        .parent_path() // .../cpp/tests/golden
        .parent_path() // .../cpp/tests
        .parent_path() // .../cpp
        .parent_path() // repo root
        / "tests" / "data" / "eviction_under_scroll.json";
}

inline nlohmann::json load_eviction_corpus() {
    const std::filesystem::path path = eviction_corpus_path();
    std::ifstream input(path, std::ios::binary);
    EXPECT_TRUE(input.is_open()) << path.string();
    nlohmann::json document;
    input >> document;
    EXPECT_EQ(document["fixture"], "avui.eviction-under-scroll.v1");
    EXPECT_EQ(document["marker_text"], kEvictionMarkerText);
    return document;
}

inline WidgetConfig corpus_config() {
    WidgetConfig config;
    config.id = "eviction-fixture";
    return config;
}

inline data::EvictionPolicy corpus_policy(const nlohmann::json& scenario) {
    data::EvictionPolicy policy = data::EvictionPolicy::DropOldest;
    EXPECT_TRUE(data::eviction_policy_from_string(
        scenario["eviction"].get<std::string>(), policy));
    return policy;
}

inline std::vector<std::string> trim_rows(Canvas& canvas, std::int32_t width,
                                          std::int32_t height) {
    std::vector<std::string> rows;
    for (std::int32_t y = 0; y < height; ++y) {
        std::string row;
        for (std::int32_t x = 0; x < width; ++x) {
            row += canvas.cell(Point{x, y}).grapheme;
        }
        while (!row.empty() && row.back() == ' ') {
            row.pop_back();
        }
        rows.push_back(std::move(row));
    }
    return rows;
}

inline std::vector<std::string> paint_rows(ListView& view, std::int32_t width,
                                           std::int32_t height) {
    layout::LayoutContext layout;
    view.measure(layout, Size{width, height});
    view.arrange(layout, Rect{0, 0, width, height});
    Canvas canvas(Size{width, height});
    Painter painter(canvas, Rect{0, 0, width, height});
    view.paint(painter);
    return trim_rows(canvas, width, height);
}

inline std::vector<std::string> paint_rows(Table& view, std::int32_t width,
                                           std::int32_t height) {
    layout::LayoutContext layout;
    view.measure(layout, Size{width, height});
    view.arrange(layout, Rect{0, 0, width, height});
    Canvas canvas(Size{width, height});
    Painter painter(canvas, Rect{0, 0, width, height});
    view.paint(painter);
    return trim_rows(canvas, width, height);
}

inline void expect_state(const nlohmann::json& section,
                         const nlohmann::json& expected,
                         const nlohmann::json* selection,
                         std::string_view scenario, std::string_view step) {
    const nlohmann::json marker = section["eviction_marker"];
    std::map<std::string, nlohmann::json> actual{
        {"marker_active", marker["active"]},
        {"marker_anchor", marker["anchor_key"]},
        {"marker_events", marker["events"]},
        {"marker_under_scroll", marker["under_scroll"]},
        {"dropped", section["model_counters"]["dropped"]},
        {"scroll_row", section["scroll_row"]},
    };
    if (selection != nullptr) {
        actual["selected_keys"] = *selection;
    }
    for (auto it = expected.begin(); it != expected.end(); ++it) {
        const auto found = actual.find(it.key());
        ASSERT_TRUE(found != actual.end())
            << scenario << "/" << step << ": missing state " << it.key();
        EXPECT_EQ(found->second, it.value())
            << scenario << "/" << step << ": " << it.key();
    }
}

inline void apply_action(ListView& view, data::KeyedListModel& model,
                         const nlohmann::json& action) {
    if (action.contains("scroll_to")) {
        view.scroll_to(action["scroll_to"].get<RowIndex>());
        return;
    }
    if (action.contains("cursor_to")) {
        view.move_cursor(action["cursor_to"].get<std::int64_t>() -
                         static_cast<std::int64_t>(view.cursor_row()));
        return;
    }
    if (action.contains("merge")) {
        const data::MergeOutcome outcome =
            model.apply_merge(action["merge"], data::MergePolicy::Upsert);
        ASSERT_TRUE(outcome.ok()) << outcome.error;
        return;
    }
    if (action.contains("replace")) {
        model.replace_all(action["replace"].get<std::vector<nlohmann::json>>());
        return;
    }
    if (action.contains("clear")) {
        model.clear();
        return;
    }
    if (action.contains("select")) {
        ASSERT_TRUE(view.replace_selection(
            action["select"].get<std::vector<nlohmann::json>>()));
        return;
    }
    if (action.contains("filter")) {
        view.set_filter(action["filter"].get<std::string>());
        return;
    }
    if (action.contains("clear_filter")) {
        view.clear_filter();
        return;
    }
    if (action.contains("sort")) {
        const std::string sort = action["sort"].get<std::string>();
        view.set_sort_mode(sort == "desc"    ? ListSortMode::Desc
                           : sort == "asc"   ? ListSortMode::Asc
                           : sort == "natural" ? ListSortMode::Natural
                                               : ListSortMode::None);
        return;
    }
    FAIL() << "unsupported fixture action: " << action.dump();
}

inline void apply_action(Table& view, data::TableModel& model,
                         const nlohmann::json& action) {
    if (action.contains("scroll_to")) {
        view.scroll_to(action["scroll_to"].get<RowIndex>());
        return;
    }
    if (action.contains("cursor_to")) {
        view.move_cursor(0, action["cursor_to"].get<std::int64_t>() -
                                static_cast<std::int64_t>(view.cursor_row()));
        return;
    }
    if (action.contains("merge")) {
        const data::MergeOutcome outcome =
            model.apply_merge(action["merge"], data::MergePolicy::Append);
        ASSERT_TRUE(outcome.ok()) << outcome.error;
        return;
    }
    if (action.contains("replace")) {
        const data::MergeOutcome outcome =
            model.apply_merge(action["replace"], data::MergePolicy::Replace);
        ASSERT_TRUE(outcome.ok()) << outcome.error;
        return;
    }
    if (action.contains("clear")) {
        const data::MergeOutcome outcome =
            model.apply_merge(nlohmann::json::array(), data::MergePolicy::Replace);
        ASSERT_TRUE(outcome.ok()) << outcome.error;
        return;
    }
    FAIL() << "unsupported fixture action: " << action.dump();
}

inline void run_list_scenario(const nlohmann::json& scenario) {
    const std::string name = scenario["name"].get<std::string>();
    data::KeyedListModel model(
        "eviction-fixture", scenario["key_field"].get<std::string>(),
        static_cast<std::size_t>(scenario["capacity"].get<int>()),
        corpus_policy(scenario));
    model.replace_all(
        scenario["records"].get<std::vector<nlohmann::json>>());
    ListView view(corpus_config(), model);
    if (scenario.value("show_count", false)) {
        view.set_show_count(true);
    }
    if (scenario.contains("selection_mode")) {
        view.set_selection_mode(scenario["selection_mode"] == "multi"
                                    ? ListSelectionMode::Multi
                                    : ListSelectionMode::Single);
    }
    const std::int32_t width = scenario["width"].get<std::int32_t>();
    const std::int32_t height = scenario["height"].get<std::int32_t>();
    std::int32_t applied_width = width;
    std::int32_t applied_height = height;
    for (const nlohmann::json& step : scenario["steps"]) {
        const std::string step_name = step["name"].get<std::string>();
        for (const nlohmann::json& action : step["actions"]) {
            if (action.contains("width") || action.contains("height")) {
                if (action.contains("width")) {
                    applied_width = action["width"].get<std::int32_t>();
                }
                if (action.contains("height")) {
                    applied_height = action["height"].get<std::int32_t>();
                }
                continue;
            }
            apply_action(view, model, action);
        }
        EXPECT_EQ(paint_rows(view, applied_width, applied_height),
                  step["expect_rows"].get<std::vector<std::string>>())
            << name << "/" << step_name;
        const nlohmann::json selection = view.selection().keys();
        expect_state(view.inspect()["list_view"],
                     step.value("expect_state", nlohmann::json::object()),
                     &selection, name, step_name);
    }
}

inline void run_table_scenario(const nlohmann::json& scenario) {
    const std::string name = scenario["name"].get<std::string>();
    std::vector<data::ColumnMeta> columns;
    for (const nlohmann::json& column : scenario["columns"]) {
        data::ColumnMeta meta;
        meta.name = column["name"].get<std::string>();
        meta.type = column["type"].get<std::string>();
        meta.width_policy = column["width_policy"].get<std::string>();
        meta.sortable = column.value("sortable", true);
        meta.filterable = column.value("filterable", true);
        columns.push_back(std::move(meta));
    }
    data::TableModel model(
        "eviction-fixture", scenario["key_field"].get<std::string>(), columns,
        static_cast<std::size_t>(scenario["capacity"].get<int>()),
        corpus_policy(scenario));
    const data::MergeOutcome seeded =
        model.apply_merge(scenario["records"], data::MergePolicy::Replace);
    ASSERT_TRUE(seeded.ok()) << seeded.error;
    Table view(corpus_config(), model);
    view.header_property().set(scenario.value("header", false));
    const std::int32_t width = scenario["width"].get<std::int32_t>();
    const std::int32_t height = scenario["height"].get<std::int32_t>();
    std::int32_t applied_width = width;
    std::int32_t applied_height = height;
    for (const nlohmann::json& step : scenario["steps"]) {
        const std::string step_name = step["name"].get<std::string>();
        for (const nlohmann::json& action : step["actions"]) {
            if (action.contains("width") || action.contains("height")) {
                if (action.contains("width")) {
                    applied_width = action["width"].get<std::int32_t>();
                }
                if (action.contains("height")) {
                    applied_height = action["height"].get<std::int32_t>();
                }
                continue;
            }
            apply_action(view, model, action);
        }
        EXPECT_EQ(paint_rows(view, applied_width, applied_height),
                  step["expect_rows"].get<std::vector<std::string>>())
            << name << "/" << step_name;
        expect_state(view.inspect()["table"],
                     step.value("expect_state", nlohmann::json::object()),
                     nullptr, name, step_name);
    }
}

} // namespace avui::widgets::test
