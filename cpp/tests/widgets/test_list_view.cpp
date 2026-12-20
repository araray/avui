// ListView keyed identity/filter/sort/virtualization contract (AVUI-WID-017).
#include <gtest/gtest.h>

#include <chrono>
#include <condition_variable>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <limits>
#include <memory>
#include <mutex>
#include <optional>
#include <stdexcept>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#include "eviction_corpus.hpp"

#include <avui/control/audit.hpp>
#include <avui/focus/focus_manager.hpp>
#include <avui/persistence/export.hpp>
#include <avui/render/canvas.hpp>
#include <avui/runtime/executor.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/list_view.hpp>

namespace avui::widgets::test {
namespace {

WidgetConfig config(std::string id) {
    WidgetConfig value;
    value.id = std::move(id);
    return value;
}

nlohmann::json record(std::string id, std::string label) {
    return {{"id", std::move(id)}, {"label", std::move(label)}};
}

std::vector<std::string> paint_rows(ListView& list, std::int32_t width,
                                    std::int32_t height) {
    layout::LayoutContext layout;
    list.measure(layout, Size{width, height});
    list.arrange(layout, Rect{0, 0, width, height});
    Canvas canvas(Size{width, height});
    Painter painter(canvas, Rect{0, 0, width, height});
    list.paint(painter);
    std::vector<std::string> out;
    for (std::int32_t y = 0; y < height; ++y) {
        std::string row;
        for (std::int32_t x = 0; x < width; ++x) {
            row += canvas.cell(Point{x, y}).grapheme;
        }
        out.push_back(std::move(row));
    }
    return out;
}

std::filesystem::path export_path(std::string_view name) {
    return std::filesystem::temp_directory_path() /
           ("avui-list-export-" + std::string(name) + "-" +
            std::to_string(
                std::chrono::steady_clock::now().time_since_epoch().count()));
}

std::string read_file(const std::filesystem::path& path) {
    std::ifstream input(path, std::ios::binary);
    return {std::istreambuf_iterator<char>(input),
            std::istreambuf_iterator<char>()};
}

std::size_t export_temporary_count(const std::filesystem::path& target) {
    const std::string prefix = "." + target.filename().string() + ".tmp-";
    std::size_t count = 0;
    for (const auto& entry :
         std::filesystem::directory_iterator(target.parent_path())) {
        if (entry.path().filename().string().rfind(prefix, 0) == 0) {
            ++count;
        }
    }
    return count;
}

template <typename Predicate>
bool drain_until(Queue& queue, Predicate predicate) {
    const auto deadline =
        std::chrono::steady_clock::now() + std::chrono::seconds(2);
    do {
        queue.drain();
        if (predicate()) {
            return true;
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    } while (std::chrono::steady_clock::now() < deadline);
    queue.drain();
    return predicate();
}

struct ListViewFixture : ::testing::Test {
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler{clock, queue};
    std::uint64_t sequence = 0;
    EventEmitter emitter{[this] { return ++sequence; }, clock,
                         "list-view-test"};
    commands::CommandRegistry commands{emitter};
    focus::FocusManager focus{emitter};
    events::Router router{emitter, commands};
    ItemRendererRegistry renderers;
    std::vector<Event> widget_events;
    std::vector<std::string> diagnostics;
    // External models outlive the widgets that subscribe to them.
    std::unique_ptr<data::KeyedListModel> model;
    std::unique_ptr<WidgetTree> tree;
    ListView* list = nullptr;

    void SetUp() override {
        router.set_focus_manager(&focus);
        model = std::make_unique<data::KeyedListModel>("items", "id");
        model->replace_all({record("a", "apple"), record("b", "banana"),
                            record("c", "cherry"), record("d", "date")});
        WidgetTree::Config tree_config;
        tree_config.queue = &queue;
        tree_config.scheduler = &scheduler;
        tree_config.commands = &commands;
        tree_config.router = &router;
        tree_config.focus = &focus;
        tree_config.item_renderers = &renderers;
        tree_config.emitter = &emitter;
        tree_config.widget_event_sink = [this](const Event& event) {
            widget_events.push_back(event);
        };
        tree_config.diagnostic_sink = [this](std::string message) {
            diagnostics.push_back(std::move(message));
        };
        tree = std::make_unique<WidgetTree>(std::move(tree_config));
    }

    ListView& mount(const std::function<void(ListView&)>& configure = nullptr,
                    std::int32_t width = 8, std::int32_t height = 3) {
        auto owner = std::make_unique<ListView>(config("list"), *model);
        if (configure) {
            configure(*owner);
        }
        list = static_cast<ListView*>(&tree->mount_root(std::move(owner)));
        layout::LayoutContext layout;
        list->measure(layout, Size{width, height});
        list->arrange(layout, Rect{0, 0, width, height});
        router.set_roots({list});
        focus.push_scope(focus::ScopeConfig{"main", list});
        queue.drain();
        EXPECT_TRUE(focus.request_focus(*list, "test"));
        return *list;
    }

    Event key(std::string value) {
        return emitter.emit("input.key.pressed",
                            {{"key", std::move(value)}, {"repeat", false}});
    }

    Event text(std::string value) {
        return emitter.emit("input.text", {{"text", std::move(value)}});
    }

    Event mouse(std::string type, std::int32_t y, std::int32_t delta_y = 0) {
        return emitter.emit(std::move(type), {{"x", 0},
                                              {"y", y},
                                              {"button", "left"},
                                              {"delta_x", 0},
                                              {"delta_y", delta_y},
                                              {"capture", false}});
    }
};

TEST(ListView, NaturalSortAndAllFilterModesUseAnIndexVector) {
    data::KeyedListModel model("files", "id");
    model.replace_all({record("2", u8"éclair2"), record("10", u8"éclair10"),
                       record("1", u8"éclair1"), record("02", u8"éclair02")});
    ListView list(config("natural"), model);
    list.set_sort_mode(ListSortMode::Natural);
    ASSERT_EQ(list.visible_item_count(), 4u);
    EXPECT_EQ(model.at(list.index_vector()[0])["id"], "1");
    EXPECT_EQ(model.at(list.index_vector()[1])["id"], "2");
    EXPECT_EQ(model.at(list.index_vector()[2])["id"], "02");
    EXPECT_EQ(model.at(list.index_vector()[3])["id"], "10");

    list.set_filter_case(ListFilterCase::Insensitive);
    list.set_filter("CLAIR10");
    EXPECT_EQ(list.visible_item_count(), 1u);
    EXPECT_EQ(model.at(list.index_vector()[0])["id"], "10");
    list.set_filter_mode(ListFilterMode::Fuzzy);
    list.set_filter("cl10");
    EXPECT_EQ(list.visible_item_count(), 1u);
    EXPECT_EQ(model.at(list.index_vector()[0])["id"], "10");
    list.set_filter_mode(ListFilterMode::Regex);
    list.set_filter("[unterminated");
    EXPECT_FALSE(list.filter_error().empty());
    EXPECT_EQ(list.presentation_state(), PresentationState::Error);
}

TEST(ListView, PublicModesTextAndProjectionResourcesAreBounded) {
    data::KeyedListModel model("bounded", "id");
    model.replace_all({record("a", "apple"), record("b", "banana")});
    ListView list(config("bounded-list"), model);

    EXPECT_THROW(
        list.set_selection_mode(static_cast<ListSelectionMode>(255)),
        std::invalid_argument);
    EXPECT_THROW(list.set_sort_mode(static_cast<ListSortMode>(255)),
                 std::invalid_argument);
    EXPECT_THROW(list.set_filter_mode(static_cast<ListFilterMode>(255)),
                 std::invalid_argument);
    EXPECT_THROW(list.set_filter_case(static_cast<ListFilterCase>(255)),
                 std::invalid_argument);

    list.set_filter(std::string(kMaxListFilterBytes + 10, 'x'));
    EXPECT_EQ(list.filter().size(), kMaxListFilterBytes);
    EXPECT_EQ(list.inspect()["list_view"]["resource_counters"]
                            ["truncated_filter_inputs"],
              1);
    list.set_filter(std::string(kMaxListFilterBytes - 2, 'a') + "\x1b]" +
                    "secret\x07");
    EXPECT_EQ(list.filter().find("secret"), std::string::npos);

    list.clear_filter();
    EXPECT_TRUE(list.move_cursor(std::numeric_limits<std::int64_t>::max()));
    EXPECT_EQ(*list.cursor_key(), "b");
    EXPECT_TRUE(list.move_cursor(std::numeric_limits<std::int64_t>::min()));
    EXPECT_EQ(*list.cursor_key(), "a");
    EXPECT_TRUE(list.scroll_rows(std::numeric_limits<std::int64_t>::max()));
    EXPECT_EQ(list.scroll_row(), 1u);
    EXPECT_TRUE(list.scroll_rows(std::numeric_limits<std::int64_t>::min()));
    EXPECT_EQ(list.scroll_row(), 0u);

    nlohmann::json oversized = nlohmann::json::array();
    for (std::size_t index = 0; index <= SelectionSet::kMaxSelections; ++index) {
        oversized.push_back("a");
    }
    EXPECT_THROW(list.restore_persistence_field("selection_keys", oversized),
                 WidgetError);
}

TEST(ItemRendererRegistry, CapacityNamesAndRejectionsAreBounded) {
    ItemRendererRegistry registry;
    const auto renderer = [](const nlohmann::json&) {
        return std::string("row");
    };
    for (std::size_t index = 0; index < kMaxItemRenderers; ++index) {
        ASSERT_TRUE(
            registry.add("app.r" + std::to_string(index), renderer));
    }
    EXPECT_FALSE(registry.add("app.overflow", renderer));
    EXPECT_FALSE(registry.add(
        "app." + std::string(kMaxItemRendererNameBytes, 'x'), renderer));
    EXPECT_EQ(registry.size(), kMaxItemRenderers);
    EXPECT_EQ(registry.rejected(), 2u);
    EXPECT_EQ(registry.lookup(
                  "app." + std::string(kMaxItemRendererNameBytes, 'x')),
              nullptr);
}

TEST(ListView, RegexBudgetFailureIsVisible) {
    data::KeyedListModel model("slow", "id");
    model.replace_all({record("slow", std::string(20'000, 'a'))});
    ListView list(config("slow-list"), model);
    list.set_filter_mode(ListFilterMode::Regex);
    list.set_filter("(a?){256}z");
    EXPECT_NE(list.filter_error().find("budget"), std::string::npos);
    EXPECT_EQ(list.presentation_state(), PresentationState::Error);
}

TEST(ListView, SortProjectionHasAnAggregateByteCeiling) {
    data::KeyedListModel model("projection", "id");
    std::vector<nlohmann::json> records;
    const std::size_t rows =
        kMaxListIndexTextBytes / kMaxListRenderedItemBytes + 1;
    records.reserve(rows);
    const std::string label(kMaxListRenderedItemBytes, 'x');
    for (std::size_t index = 0; index < rows; ++index) {
        records.push_back({{"id", index}, {"label", label}});
    }
    model.replace_all(records);
    ListView list(config("projection-list"), model);
    list.set_sort_mode(ListSortMode::Asc);
    EXPECT_EQ(list.visible_item_count(), 0u);
    EXPECT_NE(list.filter_error().find("projection"), std::string::npos);
    EXPECT_EQ(list.inspect()["list_view"]["resource_counters"]
                            ["index_rejections"],
              1);
}

TEST_F(ListViewFixture, CursorAndSelectionStayDistinctAndKeyStable) {
    ListView& mounted = mount([](ListView& value) {
        value.set_selection_mode(ListSelectionMode::Multi);
    });
    EXPECT_EQ(*mounted.cursor_key(), "a");
    router.dispatch_input(key("Down"));
    EXPECT_EQ(*mounted.cursor_key(), "b");
    EXPECT_TRUE(mounted.selection().empty());
    router.dispatch_input(key("Space"));
    ASSERT_TRUE(mounted.selection().contains("b"));

    mounted.set_filter("zzz");
    EXPECT_EQ(mounted.visible_item_count(), 0u);
    EXPECT_TRUE(mounted.selection().contains("b"));
    EXPECT_FALSE(mounted.cursor_key().has_value());
    ASSERT_TRUE(mounted.cursor_identity().has_value());
    EXPECT_EQ(*mounted.cursor_identity(), "b");
    mounted.clear_filter();
    ASSERT_TRUE(mounted.cursor_key().has_value());
    EXPECT_EQ(*mounted.cursor_key(), "b");
    EXPECT_TRUE(mounted.selection().contains("b"));

    mounted.set_sort_mode(ListSortMode::Desc);
    EXPECT_TRUE(mounted.selection().contains("b"));
    const auto cursor_state = mounted.capture_persistence_field("cursor_key");
    const auto selection_state =
        mounted.capture_persistence_field("selection_keys");
    ListView restored(config("restored"), *model);
    restored.set_selection_mode(ListSelectionMode::Multi);
    restored.restore_persistence_field("cursor_key", cursor_state);
    restored.restore_persistence_field("selection_keys", selection_state);
    ASSERT_TRUE(restored.cursor_identity().has_value());
    EXPECT_EQ(*restored.cursor_identity(), "b");
    EXPECT_TRUE(restored.selection().contains("b"));
    model->remove("a");
    EXPECT_TRUE(mounted.selection().contains("b"));
    model->remove("b");
    EXPECT_FALSE(mounted.selection().contains("b"));
}

TEST_F(ListViewFixture, CanonicalCursorCommandsNavigateAndReportEnablement) {
    ListView& mounted = mount();
    const auto invoke = [this, &mounted](std::string_view id,
                                        nlohmann::json args) {
        commands::CommandContext context;
        context.target = &mounted;
        return commands.invoke(id, std::move(args), std::move(context));
    };

    EXPECT_EQ(invoke("list.cursor_next", {{"count", 2}}).status,
              commands::CommandStatus::Completed);
    EXPECT_EQ(*mounted.cursor_key(), "c");
    EXPECT_EQ(invoke("list.cursor_prev", nlohmann::json::object()).status,
              commands::CommandStatus::Completed);
    EXPECT_EQ(*mounted.cursor_key(), "b");
    EXPECT_EQ(invoke("list.cursor_end", nlohmann::json::object()).status,
              commands::CommandStatus::Completed);
    EXPECT_EQ(*mounted.cursor_key(), "d");
    EXPECT_EQ(invoke("list.cursor_home", nlohmann::json::object()).status,
              commands::CommandStatus::Completed);
    EXPECT_EQ(*mounted.cursor_key(), "a");
    EXPECT_EQ(invoke("list.cursor_next", {{"count", -1}}).status,
              commands::CommandStatus::Failed);

    model->replace_all({});
    commands::CommandContext empty;
    empty.target = &mounted;
    EXPECT_FALSE(commands.is_enabled("list.cursor_next", empty));
    EXPECT_FALSE(commands.is_enabled("list.cursor_move", empty));
}

TEST(ListView, FalseyCursorIdentitySurvivesFiltering) {
    const std::vector<nlohmann::json> keys = {0, false, ""};
    for (const nlohmann::json& key : keys) {
        data::KeyedListModel model("falsey", "id");
        model.replace_all({{{"id", key}, {"label", "target"}},
                           {{"id", "other"}, {"label", "visible"}}});
        ListView list(config("falsey-list"), model);

        ASSERT_TRUE(list.cursor_key().has_value());
        EXPECT_EQ(*list.cursor_key(), key);
        list.set_filter("visible");
        ASSERT_TRUE(list.cursor_key().has_value());
        EXPECT_EQ(*list.cursor_key(), "other");
        ASSERT_TRUE(list.cursor_identity().has_value());
        EXPECT_EQ(*list.cursor_identity(), key);

        list.clear_filter();
        ASSERT_TRUE(list.cursor_key().has_value());
        EXPECT_EQ(*list.cursor_key(), key);
        EXPECT_EQ(*list.cursor_identity(), key);
    }
}

TEST_F(ListViewFixture, KeyboardPointerActivationAndEventsConverge) {
    ListView& mounted = mount();
    router.dispatch_input(mouse("input.mouse.pressed", 1));
    ASSERT_TRUE(mounted.cursor_key().has_value());
    EXPECT_EQ(*mounted.cursor_key(), "b");
    ASSERT_TRUE(mounted.selection().contains("b"));
    ASSERT_FALSE(widget_events.empty());
    EXPECT_EQ(widget_events.back().type, "list.selection_changed");

    router.dispatch_input(key("Enter"));
    EXPECT_EQ(widget_events.back().type, "list.item_activated");
    EXPECT_EQ(widget_events.back().payload["key"], "b");
    EXPECT_EQ(widget_events.back().payload["position"], 2);

    commands::CommandContext context;
    context.target = &mounted;
    const commands::CommandResult filtered =
        commands.invoke("list.filter", {{"query", "an"}}, context);
    ASSERT_EQ(filtered.status, commands::CommandStatus::Completed);
    EXPECT_EQ(filtered.value["matched"], 1);
    EXPECT_EQ(widget_events.back().type, "list.filter_changed");
}

TEST_F(ListViewFixture, TypeAheadWrapsAndResetsOnMonotonicTimer) {
    ListView& mounted = mount();
    router.dispatch_input(text("c"));
    EXPECT_EQ(*mounted.cursor_key(), "c");
    EXPECT_EQ(mounted.inspect()["list_view"]["typeahead"], "c");
    clock.advance_ms(1000);
    EXPECT_EQ(scheduler.run_due(), 1u);
    queue.drain();
    EXPECT_EQ(mounted.inspect()["list_view"]["typeahead"], "");
    router.dispatch_input(text("b"));
    EXPECT_EQ(*mounted.cursor_key(), "b");
}

TEST(ListViewGolden, RowsCountCursorAndSelectionAreExact) {
    data::KeyedListModel model("items", "id");
    model.replace_all(
        {record("a", "apple"), record("b", "banana"), record("c", "cherry")});
    ListView list(config("golden"), model);
    list.set_show_count(true);
    list.toggle_selection();
    EXPECT_EQ(paint_rows(list, 8, 3),
              (std::vector<std::string>{"apple   ", "banana  ", "3/3     "}));
    layout::LayoutContext layout;
    list.measure(layout, Size{8, 3});
    list.arrange(layout, Rect{0, 0, 8, 3});
    Canvas canvas(Size{8, 3});
    Painter painter(canvas, Rect{0, 0, 8, 3});
    list.paint(painter);
    EXPECT_TRUE(canvas.cell(Point{0, 0}).style.attrs.has(Attr::Reverse));
    EXPECT_TRUE(canvas.cell(Point{0, 0}).style.attrs.has(Attr::Underline));
}

TEST(ListView, CountFooterAndInspectionSurfaceModelLoss) {
    data::KeyedListModel model("bounded", "id", 2,
                               data::EvictionPolicy::DropOldest);
    model.replace_all({{{"id", 1}}, {{"id", 2}}, {{"id", 3}}});
    EXPECT_FALSE(model.upsert({{"missing", true}}));
    ListView list(config("bounded-list"), model);
    list.set_show_count(true);

    const auto rows = paint_rows(list, 48, 3);
    EXPECT_NE(rows.back().find("1 dropped"), std::string::npos);
    EXPECT_NE(rows.back().find("1 malformed"), std::string::npos);
    const auto counters = list.inspect()["list_view"]["model_counters"];
    EXPECT_EQ(counters["capacity"], 2);
    EXPECT_EQ(counters["eviction"], "drop-oldest");
    EXPECT_EQ(counters["dropped"], 1);
    EXPECT_EQ(counters["ingested"], 3);
    EXPECT_EQ(counters["malformed"], 1);
}

TEST(ListView, LargeModelPaintMaterializesOnlyViewportRows) {
    data::KeyedListModel model("large", "id", kMaxListIndexRows + 1);
    std::vector<nlohmann::json> records;
    records.reserve(100000);
    for (int index = 0; index < 100000; ++index) {
        records.push_back(
            {{"id", index}, {"label", "row-" + std::to_string(index)}});
    }
    model.replace_all(records);
    int rendered = 0;
    ItemRendererRegistry renderers;
    ASSERT_TRUE(renderers.add("app.row", [&](const nlohmann::json& value) {
        ++rendered;
        return value.at("label").get<std::string>();
    }));
    Queue queue;
    WidgetTree::Config tree_config;
    tree_config.queue = &queue;
    tree_config.item_renderers = &renderers;
    WidgetTree tree(tree_config);
    auto owner = std::make_unique<ListView>(config("large-list"), model);
    owner->set_item_renderer("app.row");
    ListView& list = static_cast<ListView&>(tree.mount_root(std::move(owner)));
    queue.drain();
    EXPECT_EQ(rendered, 0);
    paint_rows(list, 12, 5);
    EXPECT_EQ(rendered, 5);
    EXPECT_EQ(list.visible_range().count, 5u);
    EXPECT_EQ(list.visible_range().overscan_count, 7u);

    ASSERT_TRUE(model.upsert(record("overflow", "overflow")));
    EXPECT_EQ(list.visible_item_count(), 0u);
    EXPECT_NE(list.filter_error().find("ceiling"), std::string::npos);
    EXPECT_EQ(list.inspect()["list_view"]["resource_counters"]
                            ["index_rejections"],
              1);
}

TEST_F(ListViewFixture, RegisteredRendererAndFailuresStayVisible) {
    ASSERT_TRUE(renderers.add("app.upper", [](const nlohmann::json& value) {
        std::string out = value.at("label").get<std::string>();
        for (char& c : out) {
            c = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
        }
        return out;
    }));
    ListView& mounted =
        mount([](ListView& value) { value.set_item_renderer("app.upper"); });
    EXPECT_EQ(paint_rows(mounted, 8, 1)[0], "APPLE   ");
    EXPECT_EQ(mounted.inspect()["accessibility"]["options"][0]["label"],
              "APPLE");

    mounted.set_item_renderer("app.missing");
    EXPECT_EQ(mounted.presentation_state(), PresentationState::Error);
    EXPECT_NE(mounted.filter_error().find("not registered"), std::string::npos);
    EXPECT_EQ(paint_rows(mounted, 18, 1)[0], "(error) renderer '");
}

TEST_F(ListViewFixture, RendererOutputAndFailuresAreBoundedAndSanitized) {
    ASSERT_TRUE(renderers.add("app.large", [](const nlohmann::json&) {
        return std::string(kMaxListRenderedItemBytes + 10, 'x');
    }));
    ListView& mounted = mount(
        [](ListView& value) { value.set_item_renderer("app.large"); }, 8, 2);
    paint_rows(mounted, 8, 2);
    EXPECT_GE(mounted.inspect()["list_view"]["resource_counters"]
                               ["truncated_rendered_items"],
              2);

    ASSERT_TRUE(renderers.add("app.fail", [](const nlohmann::json&)
                                           -> std::string {
        throw std::runtime_error("\x1b]52;c;secret\x07");
    }));
    mounted.set_item_renderer("app.fail");
    mounted.set_sort_mode(ListSortMode::Asc);
    EXPECT_TRUE(mounted.inspect()["list_view"]["renderer_failed"]);
    EXPECT_NE(mounted.filter_error().find("failed"), std::string::npos);
    EXPECT_EQ(mounted.filter_error().find("secret"), std::string::npos);
}

TEST_F(ListViewFixture, RendererRetainsItsActiveCallbackAcrossOverride) {
    auto lifetime = std::make_shared<int>(1);
    std::weak_ptr<int> weak = lifetime;
    ASSERT_TRUE(renderers.add("app.replace", [this, held = lifetime,
                                              &weak](const nlohmann::json&) {
        EXPECT_TRUE(renderers.add(
            "app.replace",
            [](const nlohmann::json&) { return std::string("later"); }, true));
        EXPECT_FALSE(weak.expired());
        return std::string("first");
    }));
    lifetime.reset();
    ListView& mounted =
        mount([](ListView& value) { value.set_item_renderer("app.replace"); });
    const std::vector<std::string> rows = paint_rows(mounted, 8, 2);
    EXPECT_TRUE(weak.expired());
    EXPECT_EQ(rows[0], "first   ");
    EXPECT_EQ(rows[1], "later   ");
}

TEST_F(ListViewFixture, ExportUsesFilteredSortedViewAndHandlersDetach) {
    ListView& mounted = mount([](ListView& value) {
        value.set_filter("a");
        value.set_sort_mode(ListSortMode::Desc);
    });
    commands::CommandContext context;
    context.target = &mounted;
    const std::filesystem::path destination = export_path("visible.json");
    commands::CommandResult result = commands.invoke(
        "model.export",
        {{"format", "json"},
         {"destination", destination.string()},
         {"scope", "export-what-I-see"}},
        context);
    ASSERT_EQ(result.status, commands::CommandStatus::Pending);
    // The export worker writes with fsync, so its completion can miss the
    // drain window below (AV-04) and arrive during fixture teardown instead,
    // when the export controller's destructor completes the pending command
    // through this still-registered observer. The result slot must therefore
    // be held by shared ownership: a reference to this scope would dangle
    // the moment the test body returns (AV-01).
    const auto terminal =
        std::make_shared<std::optional<commands::CommandResult>>();
    ASSERT_TRUE(commands.observe_pending(
        result.correlation_id,
        [terminal](const commands::CommandResult& completed) {
            *terminal = completed;
        }));
    ASSERT_TRUE(
        drain_until(queue, [terminal] { return terminal->has_value(); }));
    ASSERT_EQ((*terminal)->status, commands::CommandStatus::Completed);
    const nlohmann::json records = nlohmann::json::parse(read_file(destination));
    ASSERT_EQ(records.size(), 3u);
    EXPECT_EQ(records[0]["label"], "date");
    EXPECT_EQ(records[1]["label"], "banana");
    EXPECT_EQ(records[2]["label"], "apple");
    const auto audit = tree->operator_audit_log()->records();
    ASSERT_FALSE(audit.empty());
    EXPECT_EQ(audit.back().event, "data.export");
    EXPECT_EQ(audit.back().target, mounted.address());
    EXPECT_EQ(audit.back().status, "succeeded");
    std::error_code ignored;
    std::filesystem::remove(destination, ignored);

    std::unique_ptr<Widget> detached = tree->unmount("list");
    queue.drain();
    EXPECT_FALSE(commands.is_enabled("list.cursor_move", context));
    detached.reset();
}

// AV-01 regression: an export whose worker completion cannot arrive inside
// the test body must still reach a safe terminal state when the owning
// widget is torn down. The single executor thread is pinned by a blocker
// task, so the export stays pending until teardown — deterministic, no
// timing luck. The observer keeps its result slot alive by shared
// ownership, so the teardown-time delivery (controller destructor cancels
// the operation and completes the pending command) writes valid memory
// instead of a dead stack slot.
TEST(ListViewExport, DelayedCompletionPastTeardownDeliversTerminalSafely) {
    const auto executor = std::make_shared<ThreadExecutor>(1, 8);
    // Shared blocker state: the worker thread outlives this scope on a
    // failed-assertion path, so it must never reference locals by
    // reference. The handshake is condition-variable exact; the wait
    // bounds only guard against a lost release.
    struct BlockerState {
        std::mutex mutex;
        std::condition_variable cv;
        bool started = false;
        bool release = false;
    };
    const auto blocker = std::make_shared<BlockerState>();
    ASSERT_TRUE(executor->try_submit([blocker] {
        std::unique_lock<std::mutex> lock(blocker->mutex);
        blocker->started = true;
        blocker->cv.notify_all();
        (void)blocker->cv.wait_for(lock, std::chrono::seconds(20),
                                   [&] { return blocker->release; });
    }));
    {
        std::unique_lock<std::mutex> lock(blocker->mutex);
        ASSERT_TRUE(blocker->cv.wait_for(lock, std::chrono::seconds(10),
                                        [&] { return blocker->started; }));
    }

    persistence::ExportService exports(executor);
    control::AuditLog audit;
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler{clock, queue};
    std::uint64_t sequence = 0;
    EventEmitter emitter{[&sequence] { return ++sequence; }, clock,
                         "list-view-export-teardown-test"};
    commands::CommandRegistry commands{emitter};
    // The model must be declared before the tree: reverse declaration
    // order frees the tree first, so the ListView unsubscribes while the
    // model still lives.
    data::KeyedListModel model("items", "id");
    model.replace_all({record("a", "apple"), record("b", "banana")});
    WidgetTree::Config tree_config;
    tree_config.queue = &queue;
    tree_config.scheduler = &scheduler;
    tree_config.commands = &commands;
    tree_config.exports = &exports;
    tree_config.operator_audit = &audit;
    auto tree = std::make_unique<WidgetTree>(std::move(tree_config));
    ListView& mounted = static_cast<ListView&>(tree->mount_root(
        std::make_unique<ListView>(config("list"), model)));
    queue.drain();
    const std::string target_address = mounted.address();

    const std::filesystem::path destination = export_path("teardown.json");
    commands::CommandContext context;
    context.target = &mounted;
    const commands::CommandResult result = commands.invoke(
        "model.export",
        {{"format", "json"},
         {"destination", destination.string()},
         {"scope", "export-all"}},
        context);
    ASSERT_EQ(result.status, commands::CommandStatus::Pending);
    const auto terminal =
        std::make_shared<std::optional<commands::CommandResult>>();
    ASSERT_TRUE(commands.observe_pending(
        result.correlation_id,
        [terminal](const commands::CommandResult& completed) {
            *terminal = completed;
        }));

    // Teardown with the export still pending: ~WidgetTree drops the
    // mounted ListView, whose export controller cancels the operation and
    // must deliver the terminal result through the still-live registry.
    tree.reset();
    queue.drain();
    ASSERT_TRUE(terminal->has_value());
    EXPECT_EQ((*terminal)->status, commands::CommandStatus::Failed);
    EXPECT_NE((*terminal)->error.find("unmounted"), std::string::npos);
    EXPECT_EQ(commands.pending_count(), 0u);
    const auto records = audit.records();
    ASSERT_FALSE(records.empty());
    EXPECT_EQ(records.back().event, "data.export");
    EXPECT_EQ(records.back().status, "failed");
    EXPECT_EQ(records.back().target, target_address);
    EXPECT_FALSE(std::filesystem::exists(destination));

    // The queued export still runs once the blocker releases: the
    // cancellation set at teardown must keep the destination absent and
    // remove the writer's temporary file.
    {
        std::lock_guard<std::mutex> lock(blocker->mutex);
        blocker->release = true;
    }
    blocker->cv.notify_all();
    executor->shutdown();
    exports.close();
    EXPECT_FALSE(std::filesystem::exists(destination));
    EXPECT_EQ(export_temporary_count(destination), 0u);
}

TEST_F(ListViewFixture, AccessibilityUsesLogicalPositionsNotFragments) {
    ListView& mounted = mount(nullptr, 8, 2);
    mounted.move_cursor_edge(true);
    const nlohmann::json inspected = mounted.inspect();
    EXPECT_EQ(inspected["accessibility"]["role"], "listbox");
    EXPECT_EQ(inspected["accessibility"]["set_size"], 4);
    ASSERT_EQ(inspected["accessibility"]["options"].size(), 2u);
    EXPECT_EQ(inspected["accessibility"]["options"][0]["position_in_set"], 3);
    EXPECT_EQ(inspected["accessibility"]["options"][0]["set_size"], 4);
    EXPECT_EQ(inspected["accessibility"]["options"][1]["position_in_set"], 4);
}

TEST_F(ListViewFixture, EmptyAndLoadingPresentationStatesAreDistinct) {
    ListView& mounted = mount();
    mounted.set_presentation_state(PresentationState::Loading);
    EXPECT_EQ(paint_rows(mounted, 10, 1)[0], "loading…  ");
    model->clear();
    EXPECT_EQ(mounted.presentation_state(), PresentationState::Empty);
    EXPECT_EQ(paint_rows(mounted, 10, 1)[0], "(empty)   ");
    EXPECT_TRUE(mounted.selection().empty());
}

TEST(ListViewEviction, CorpusScenariosStayByteStable) {
    const nlohmann::json corpus = load_eviction_corpus();
    for (const nlohmann::json& scenario : corpus["scenarios"]) {
        if (scenario["kind"] == "list") {
            run_list_scenario(scenario);
        }
    }
}

TEST(ListViewEviction, MarkerInspectSurfaceIsTruthful) {
    data::KeyedListModel model("items", "id", 5);
    model.replace_all({record("a", "row-a"), record("b", "row-b"),
                       record("c", "row-c"), record("d", "row-d"),
                       record("e", "row-e")});
    ListView view(config("inspect-list"), model);
    layout::LayoutContext layout;
    view.measure(layout, Size{24, 3});
    view.arrange(layout, Rect{0, 0, 24, 3});

    view.scroll_to(1);
    // Off-tail: viewport rows 1..2 of [a..e]; the next eviction passes above
    // the anchor without reaching it, the one after evicts the anchor.
    ASSERT_TRUE(model.upsert(record("f", "row-f")));
    EXPECT_EQ(view.inspect()["list_view"]["eviction_marker"]["active"], false);

    ASSERT_TRUE(model.upsert(record("g", "row-g")));
    const nlohmann::json marker = view.inspect()["list_view"]["eviction_marker"];
    EXPECT_EQ(marker["active"], true);
    EXPECT_EQ(marker["text"], kEvictionMarkerText);
    EXPECT_EQ(marker["anchor_key"], "b");
    EXPECT_EQ(marker["events"], 1u);
    EXPECT_EQ(marker["under_scroll"], 2u);
    const std::vector<std::string> rows = paint_rows(view, 24, 3);
    ASSERT_EQ(rows.size(), 3u);
    EXPECT_EQ(rows[0], "↑ older data evicted    ");
}

} // namespace
} // namespace avui::widgets::test
