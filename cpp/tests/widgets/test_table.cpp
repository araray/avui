// Table column/filter/sort/selection/virtualization contract
// (AVUI-WID-020, AVUI-WID-021).
#include <gtest/gtest.h>

#include <chrono>
#include <condition_variable>
#include <filesystem>
#include <fstream>
#include <functional>
#include <iterator>
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#include <avui/control/audit.hpp>
#include <avui/focus/focus_manager.hpp>
#include <avui/persistence/export.hpp>
#include <avui/render/canvas.hpp>
#include <avui/runtime/executor.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/list_view.hpp>
#include <avui/widgets/table.hpp>

#include "eviction_corpus.hpp"

namespace avui::widgets::test {
namespace {

WidgetConfig config(std::string id) {
    WidgetConfig value;
    value.id = std::move(id);
    return value;
}

std::vector<data::ColumnMeta> standard_columns() {
    return {{"id", "string", "fixed(3)", true, true},
            {"name", "string", "fixed(8)", true, true},
            {"score", "int", "fixed(5)", true, true}};
}

nlohmann::json row(std::string id, std::string name, nlohmann::json score) {
    return {{"id", std::move(id)},
            {"name", std::move(name)},
            {"score", std::move(score)}};
}

void replace(data::TableModel& model,
             const std::vector<nlohmann::json>& records) {
    const data::MergeOutcome outcome =
        model.apply_merge(records, data::MergePolicy::Replace);
    ASSERT_TRUE(outcome.ok());
    ASSERT_EQ(outcome.applied, records.size());
}

std::vector<std::string> paint_rows(Table& table, std::int32_t width,
                                    std::int32_t height) {
    layout::LayoutContext layout;
    table.measure(layout, Size{width, height});
    table.arrange(layout, Rect{0, 0, width, height});
    Canvas canvas(Size{width, height});
    Painter painter(canvas, Rect{0, 0, width, height});
    table.paint(painter);
    std::vector<std::string> out;
    for (std::int32_t y = 0; y < height; ++y) {
        std::string text;
        for (std::int32_t x = 0; x < width; ++x) {
            text += canvas.cell(Point{x, y}).grapheme;
        }
        out.push_back(std::move(text));
    }
    return out;
}

std::filesystem::path export_path(std::string_view name) {
    return std::filesystem::temp_directory_path() /
           ("avui-table-export-" + std::string(name) + "-" +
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

struct TableFixture : ::testing::Test {
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler{clock, queue};
    std::uint64_t sequence = 0;
    EventEmitter emitter{[this] { return ++sequence; }, clock, "table-test"};
    commands::CommandRegistry commands{emitter};
    focus::FocusManager focus{emitter};
    events::Router router{emitter, commands};
    ItemRendererRegistry renderers;
    std::vector<Event> widget_events;
    std::vector<std::string> diagnostics;
    // External models outlive the widgets that subscribe to them.
    std::unique_ptr<data::TableModel> model;
    std::unique_ptr<WidgetTree> tree;
    Table* table = nullptr;

    void SetUp() override {
        router.set_focus_manager(&focus);
        model = std::make_unique<data::TableModel>("rows", "id",
                                                   standard_columns(), 100000);
        replace(*model, {row("a", "apple", 2), row("b", "banana", nullptr),
                         row("c", "cherry", 1), row("d", "date", 1)});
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

    Table& mount(const std::function<void(Table&)>& configure = nullptr,
                 std::int32_t width = 16, std::int32_t height = 4) {
        auto owner = std::make_unique<Table>(config("table"), *model);
        if (configure) {
            configure(*owner);
        }
        table = static_cast<Table*>(&tree->mount_root(std::move(owner)));
        layout::LayoutContext layout;
        table->measure(layout, Size{width, height});
        table->arrange(layout, Rect{0, 0, width, height});
        router.set_roots({table});
        focus.push_scope(focus::ScopeConfig{"main", table});
        queue.drain();
        EXPECT_TRUE(focus.request_focus(*table, "test"));
        return *table;
    }

    Event key(std::string value) {
        return emitter.emit("input.key.pressed",
                            {{"key", std::move(value)}, {"repeat", false}});
    }

    Event mouse(std::string type, std::int32_t x, std::int32_t y,
                std::int32_t dx = 0, std::int32_t dy = 0) {
        return emitter.emit(std::move(type), {{"x", x},
                                              {"y", y},
                                              {"button", "left"},
                                              {"delta_x", dx},
                                              {"delta_y", dy},
                                              {"capture", false}});
    }
};

TEST(TableGolden, HeaderRowsCursorSelectionAndGridAreExact) {
    data::TableModel model("golden", "id",
                           {{"id", "string", "fixed(3)", true, true},
                            {"name", "string", "fixed(5)", true, true}});
    replace(model, {{{"id", "a"}, {"name", "apple"}},
                    {{"id", "b"}, {"name", "pear"}}});
    Table table(config("golden"), model);
    ASSERT_TRUE(table.toggle_selection());
    EXPECT_EQ(paint_rows(table, 8, 3),
              (std::vector<std::string>{"id name ", "a  apple", "b  pear "}));

    layout::LayoutContext layout;
    table.measure(layout, Size{8, 3});
    table.arrange(layout, Rect{0, 0, 8, 3});
    Canvas canvas(Size{8, 3});
    Painter painter(canvas, Rect{0, 0, 8, 3});
    table.paint(painter);
    EXPECT_TRUE(canvas.cell(Point{0, 0}).style.attrs.has(Attr::Bold));
    EXPECT_TRUE(canvas.cell(Point{0, 1}).style.attrs.has(Attr::Reverse));
    EXPECT_TRUE(canvas.cell(Point{0, 1}).style.attrs.has(Attr::Underline));

    table.grid_property().set(true);
    EXPECT_EQ(paint_rows(table, 9, 3)[0], "id \xE2\x94\x82name ");
}

TEST(Table, CountsFooterAndInspectionSurfaceModelLoss) {
    data::TableModel model("bounded", "id", standard_columns(), 2,
                           data::EvictionPolicy::DropOldest);
    const data::MergeOutcome outcome = model.apply_merge(
        nlohmann::json::array(
            {row("a", "alpha", 1), row("b", "beta", 2),
             row("c", "gamma", 3), nlohmann::json::object()}),
        data::MergePolicy::Upsert);
    EXPECT_EQ(outcome.malformed, 1u);
    EXPECT_EQ(model.buffer().dropped(), 1u);
    Table table(config("bounded-table"), model);
    table.show_counts_property().set(true);

    const auto rows = paint_rows(table, 48, 4);
    EXPECT_NE(rows.back().find("1 dropped"), std::string::npos);
    EXPECT_NE(rows.back().find("1 malformed"), std::string::npos);
    const auto counters = table.inspect()["table"]["model_counters"];
    EXPECT_EQ(counters["capacity"], 2);
    EXPECT_EQ(counters["dropped"], 1);
    EXPECT_EQ(counters["malformed"], 1);
}

TEST(TablePersistence, ColumnWidthsUseTheNormativeDomainDeclaration) {
    data::TableModel model("table-model", "id", standard_columns());
    replace(model, {{{"id", "a"}, {"name", "alpha"}, {"score", 1}},
                    {{"id", "b"}, {"name", "beta"}, {"score", 2}}});
    Table table(config("table"), model);
    const auto& fields = table.persistence_fields();
    const auto found = std::find_if(
        fields.begin(), fields.end(),
        [](const PersistenceField& field) { return field.key == "columns"; });
    ASSERT_NE(found, fields.end());
    EXPECT_EQ(found->type, "column-widths");
    EXPECT_EQ(found->default_value, "auto");

    ASSERT_TRUE(table.resize_column("name", 17));
    EXPECT_EQ(table.capture_persistence_field("columns"),
              (nlohmann::json{{"name", 17}}));
    table.restore_persistence_field("columns", "auto");
    EXPECT_EQ(table.capture_persistence_field("columns"), "auto");

    table.restore_persistence_field("column_order",
                                    nlohmann::json::array({"score", "id"}));
    ASSERT_EQ(table.columns().size(), 3u);
    EXPECT_EQ(table.columns()[0].key, "score");
    EXPECT_EQ(table.columns()[1].key, "id");
    EXPECT_EQ(table.columns()[2].key, "name");

    table.restore_persistence_field(
        "sort",
        nlohmann::json::array(
            {{{"column", "score"}, {"direction", "desc"}, {"nulls", "last"}}}));
    ASSERT_EQ(table.sorting().size(), 1u);
    EXPECT_EQ(table.sorting()[0].column, "score");
    EXPECT_EQ(table.sorting()[0].direction, TableSortDirection::Desc);

    table.restore_persistence_field("selection_keys",
                                    nlohmann::json::array({"b", "missing"}));
    EXPECT_EQ(table.capture_persistence_field("selection_keys"),
              nlohmann::json::array({"b"}));
}

TEST_F(TableFixture, MultiKeySortNullPolicyAndSelectionUseStableRowKeys) {
    Table& mounted = mount([](Table& value) {
        value.set_selection_mode(TableSelectionMode::MultiRow);
    });
    mounted.move_cursor(0, 1);
    ASSERT_TRUE(mounted.toggle_selection());
    ASSERT_TRUE(mounted.set_sort(
        {{"score", TableSortDirection::Asc, TableNulls::Last},
         {"name", TableSortDirection::Desc, TableNulls::Last}}));
    EXPECT_TRUE(mounted.inspect()["table"]["sorting_active"]);
    EXPECT_TRUE(drain_until(queue, [&mounted] {
        return !mounted.inspect()["table"]["sorting_active"].get<bool>();
    }));
    EXPECT_FALSE(mounted.inspect()["table"]["sorting_active"]);
    EXPECT_EQ(model->buffer().at(mounted.index_vector()[0]).record["id"], "d");
    EXPECT_EQ(model->buffer().at(mounted.index_vector()[1]).record["id"], "c");
    EXPECT_EQ(model->buffer().at(mounted.index_vector()[2]).record["id"], "a");
    EXPECT_EQ(model->buffer().at(mounted.index_vector()[3]).record["id"], "b");
    EXPECT_TRUE(mounted.row_selection().contains("b"));
    ASSERT_FALSE(widget_events.empty());
    EXPECT_EQ(widget_events.back().type, "table.sort_changed");
}

TEST_F(TableFixture, SortingRunsOffWriterAndCompletesAsynchronously) {
    auto executor = std::make_shared<ThreadExecutor>(1, 2);
    std::mutex mutex;
    std::condition_variable condition;
    bool worker_entered = false;
    bool release_worker = false;
    ASSERT_TRUE(executor->try_submit([&] {
        std::unique_lock lock(mutex);
        worker_entered = true;
        condition.notify_all();
        condition.wait(lock, [&] { return release_worker; });
    }));
    {
        std::unique_lock lock(mutex);
        if (!condition.wait_for(lock, std::chrono::seconds(2),
                                [&] { return worker_entered; })) {
            release_worker = true;
            lock.unlock();
            condition.notify_all();
            executor->shutdown();
            FAIL() << "sort worker did not enter its blocking probe";
        }
    }

    Table& mounted =
        mount([executor](Table& value) { value.set_sort_executor(executor); });
    EXPECT_TRUE(mounted.set_sort(
        {{"name", TableSortDirection::Desc, TableNulls::Last}}));
    EXPECT_TRUE(mounted.inspect()["table"]["sorting_active"]);

    bool writer_message_ran = false;
    Message message;
    message.lane = Lane::Internal;
    message.fn = [&] { writer_message_ran = true; };
    queue.post(std::move(message));
    queue.drain();
    EXPECT_TRUE(writer_message_ran);
    EXPECT_TRUE(mounted.inspect()["table"]["sorting_active"]);

    {
        std::lock_guard lock(mutex);
        release_worker = true;
    }
    condition.notify_all();
    EXPECT_TRUE(drain_until(queue, [&mounted] {
        return !mounted.inspect()["table"]["sorting_active"].get<bool>();
    }));
    executor->shutdown();

    EXPECT_EQ(model->buffer().at(mounted.index_vector()[0]).record["id"], "d");
    EXPECT_EQ(model->buffer().at(mounted.index_vector()[1]).record["id"], "c");
    EXPECT_EQ(model->buffer().at(mounted.index_vector()[2]).record["id"], "b");
    EXPECT_EQ(model->buffer().at(mounted.index_vector()[3]).record["id"], "a");
}

TEST_F(TableFixture, RenderersRetainTheirActiveCallbacksAcrossOverride) {
    auto cell_lifetime = std::make_shared<int>(1);
    std::weak_ptr<int> cell_weak = cell_lifetime;
    ASSERT_TRUE(renderers.add("app.cell_replace", [this, held = cell_lifetime,
                                                   &cell_weak](
                                                      const nlohmann::json&) {
        EXPECT_TRUE(renderers.add(
            "app.cell_replace",
            [](const nlohmann::json&) { return std::string("later"); }, true));
        EXPECT_FALSE(cell_weak.expired());
        return std::string("first");
    }));
    auto row_lifetime = std::make_shared<int>(1);
    std::weak_ptr<int> row_weak = row_lifetime;
    ASSERT_TRUE(
        renderers.add("app.row_replace", [this, held = row_lifetime,
                                          &row_weak](const nlohmann::json&) {
            EXPECT_TRUE(renderers.add(
                "app.row_replace",
                [](const nlohmann::json&) { return std::string("later-row"); },
                true));
            EXPECT_FALSE(row_weak.expired());
            return std::string("first-row");
        }));
    cell_lifetime.reset();
    row_lifetime.reset();

    Table& mounted = mount([](Table& value) {
        auto columns = value.columns();
        columns[1].cell_renderer = "app.cell_replace";
        value.set_columns(std::move(columns));
    });
    paint_rows(mounted, 20, 3);
    EXPECT_TRUE(cell_weak.expired());
    mounted.row_renderer_property().set("app.row_replace");
    paint_rows(mounted, 20, 3);
    EXPECT_TRUE(row_weak.expired());
}

TEST_F(TableFixture, SortWorkerSaturationNeverFallsBackToWriter) {
    auto executor = std::make_shared<ThreadExecutor>(1, 1);
    std::mutex mutex;
    std::condition_variable condition;
    bool worker_entered = false;
    bool release_worker = false;
    ASSERT_TRUE(executor->try_submit([&] {
        std::unique_lock lock(mutex);
        worker_entered = true;
        condition.notify_all();
        condition.wait(lock, [&] { return release_worker; });
    }));
    {
        std::unique_lock lock(mutex);
        if (!condition.wait_for(lock, std::chrono::seconds(2),
                                [&] { return worker_entered; })) {
            release_worker = true;
            lock.unlock();
            condition.notify_all();
            executor->shutdown();
            FAIL() << "sort worker did not enter its saturation probe";
        }
    }
    bool filler_ran = false;
    if (!executor->try_submit([&] { filler_ran = true; })) {
        {
            std::lock_guard lock(mutex);
            release_worker = true;
        }
        condition.notify_all();
        executor->shutdown();
        FAIL() << "sort worker queue could not be saturated";
    }

    Table& mounted =
        mount([executor](Table& value) { value.set_sort_executor(executor); });
    const std::vector<std::size_t> before = mounted.index_vector();
    EXPECT_FALSE(mounted.set_sort(
        {{"name", TableSortDirection::Desc, TableNulls::Last}}));
    EXPECT_EQ(mounted.index_vector(), before);
    EXPECT_FALSE(mounted.inspect()["table"]["sorting_active"]);
    EXPECT_TRUE(mounted.sorting().empty());
    EXPECT_NE(mounted.sort_error().find("busy"), std::string::npos);
    commands::CommandContext context;
    context.target = &mounted;
    const commands::CommandResult rejected = commands.invoke(
        "table.sort", {{"column", "name"}, {"direction", "desc"}}, context);
    EXPECT_EQ(rejected.status, commands::CommandStatus::Failed);
    EXPECT_NE(rejected.error.find("busy"), std::string::npos);

    {
        std::lock_guard lock(mutex);
        release_worker = true;
    }
    condition.notify_all();
    executor->shutdown();
    EXPECT_TRUE(filler_ran);
}

TEST_F(TableFixture, SortTimeoutFailsPendingCommandAndDiscardsLateCompletion) {
    auto executor = std::make_shared<ThreadExecutor>(1, 2);
    std::mutex mutex;
    std::condition_variable condition;
    bool worker_entered = false;
    bool release_worker = false;
    ASSERT_TRUE(executor->try_submit([&] {
        std::unique_lock lock(mutex);
        worker_entered = true;
        condition.notify_all();
        condition.wait(lock, [&] { return release_worker; });
    }));
    {
        std::unique_lock lock(mutex);
        if (!condition.wait_for(lock, std::chrono::seconds(2),
                                [&] { return worker_entered; })) {
            release_worker = true;
            lock.unlock();
            condition.notify_all();
            executor->shutdown();
            FAIL() << "sort worker did not enter its timeout probe";
            return;
        }
    }

    Table& mounted = mount([executor](Table& value) {
        value.set_sort_executor(executor);
        value.set_sort_timeout_ms(25);
    });
    const std::vector<std::size_t> before = mounted.index_vector();
    commands::CommandContext context;
    context.target = &mounted;
    const commands::CommandResult sorting = commands.invoke(
        "table.sort", {{"column", "name"}, {"direction", "desc"}}, context);
    EXPECT_EQ(sorting.status, commands::CommandStatus::Pending);
    EXPECT_EQ(commands.pending_count(), 1u);
    EXPECT_TRUE(mounted.inspect()["table"]["sorting_active"]);

    clock.advance_ms(25);
    scheduler.run_due();
    queue.drain();
    EXPECT_FALSE(mounted.inspect()["table"]["sorting_active"]);
    EXPECT_EQ(commands.pending_count(), 0u);
    EXPECT_TRUE(mounted.sorting().empty());
    EXPECT_NE(mounted.sort_error().find("timed out"), std::string::npos);
    EXPECT_EQ(mounted.sort_counters().submitted, 1u);
    EXPECT_EQ(mounted.sort_counters().timed_out, 1u);
    EXPECT_EQ(mounted.sort_counters().late_discarded, 1u);

    {
        std::lock_guard lock(mutex);
        release_worker = true;
    }
    condition.notify_all();
    const bool worker_finished = drain_until(
        queue, [&executor] { return executor->counters().completed == 2; });
    queue.drain();
    EXPECT_TRUE(worker_finished);
    EXPECT_EQ(mounted.index_vector(), before);
    EXPECT_EQ(mounted.sort_counters().completed, 0u);
    executor->shutdown();
}

TEST_F(TableFixture, RejectedSortCompletionRecoversAtDeadline) {
    auto executor = std::make_shared<ThreadExecutor>(1, 2);
    std::mutex mutex;
    std::condition_variable condition;
    bool worker_entered = false;
    bool release_worker = false;
    ASSERT_TRUE(executor->try_submit([&] {
        std::unique_lock lock(mutex);
        worker_entered = true;
        condition.notify_all();
        condition.wait(lock, [&] { return release_worker; });
    }));
    {
        std::unique_lock lock(mutex);
        if (!condition.wait_for(lock, std::chrono::seconds(2),
                                [&] { return worker_entered; })) {
            release_worker = true;
            lock.unlock();
            condition.notify_all();
            executor->shutdown();
            FAIL() << "sort worker did not enter its queue probe";
            return;
        }
    }

    Table& mounted = mount([executor](Table& value) {
        value.set_sort_executor(executor);
        value.set_sort_timeout_ms(25);
    });
    EXPECT_TRUE(mounted.set_sort(
        {{"name", TableSortDirection::Desc, TableNulls::Last}}));
    queue.set_shutdown_admission(true);
    {
        std::lock_guard lock(mutex);
        release_worker = true;
    }
    condition.notify_all();
    const auto deadline =
        std::chrono::steady_clock::now() + std::chrono::seconds(2);
    while (mounted.sort_counters().queue_rejected != 1u &&
           std::chrono::steady_clock::now() < deadline) {
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    EXPECT_EQ(mounted.sort_counters().queue_rejected, 1u);
    EXPECT_TRUE(mounted.inspect()["table"]["sorting_active"]);

    queue.set_shutdown_admission(false);
    clock.advance_ms(25);
    scheduler.run_due();
    queue.drain();
    EXPECT_FALSE(mounted.inspect()["table"]["sorting_active"]);
    EXPECT_EQ(mounted.sort_counters().timed_out, 1u);
    EXPECT_NE(mounted.sort_error().find("timed out"), std::string::npos);
    executor->shutdown();
}

TEST_F(TableFixture, GlobalAndColumnFiltersAndRegexErrorsStayInline) {
    Table& mounted = mount();
    ASSERT_TRUE(mounted.set_column_filter("name", "a"));
    EXPECT_EQ(mounted.visible_row_count(), 3u);
    mounted.set_filter("1");
    ASSERT_EQ(mounted.visible_row_count(), 1u);
    EXPECT_EQ(model->buffer().at(mounted.index_vector()[0]).record["id"], "d");

    mounted.set_filter("");
    mounted.set_filter_mode(TableFilterMode::Regex);
    ASSERT_TRUE(mounted.set_column_filter("name", "!^b"));
    EXPECT_EQ(mounted.visible_row_count(), 3u);
    EXPECT_EQ(widget_events.back().type, "table.filter_changed");

    EXPECT_FALSE(mounted.set_column_filter("name", "[unterminated"));
    EXPECT_FALSE(mounted.filter_error().empty());
    EXPECT_EQ(mounted.presentation_state(), PresentationState::Error);
    EXPECT_NE(paint_rows(mounted, 20, 1)[0].find("(error)"), std::string::npos);
}

TEST_F(TableFixture,
       TwoDimensionalKeyboardPointerSelectionAndActivationConverge) {
    Table& mounted = mount(
        [](Table& value) {
            value.set_selection_mode(TableSelectionMode::Cell);
        },
        20, 4);
    router.dispatch_input(key("Down"));
    router.dispatch_input(key("Right"));
    EXPECT_EQ(*mounted.cursor_key(), "b");
    EXPECT_EQ(mounted.cursor_column(), "name");
    router.dispatch_input(key("Space"));
    EXPECT_EQ(widget_events.back().type, "table.selection_changed");
    EXPECT_EQ(mounted.cell_selection().count({"b", "name"}), 1u);
    router.dispatch_input(key("Enter"));
    EXPECT_EQ(widget_events.back().type, "table.cell_activated");
    EXPECT_EQ(widget_events.back().payload["value"], "banana");

    router.dispatch_input(mouse("input.mouse.pressed", 5, 0));
    EXPECT_TRUE(mounted.inspect()["table"]["sorting_active"]);
    EXPECT_TRUE(drain_until(queue, [&mounted] {
        return !mounted.inspect()["table"]["sorting_active"].get<bool>();
    }));
    EXPECT_EQ(widget_events.back().type, "table.sort_changed");
    router.dispatch_input(mouse("input.mouse.pressed", 12, 2));
    EXPECT_EQ(mounted.cursor_column(), "score");

    const std::int32_t old_name_width = mounted.resolved_widths().at("name");
    router.dispatch_input(mouse("input.mouse.pressed", 11, 0));
    router.dispatch_input(mouse("input.mouse.moved", 13, 0));
    router.dispatch_input(mouse("input.mouse.released", 13, 0));
    EXPECT_EQ(mounted.resolved_widths().at("name"), old_name_width + 2);
}

TEST(Table, BindingFilterObserverMayRemoveItselfDuringDelivery) {
    data::TableModel model("binding", "id", standard_columns());
    replace(model, {row("a", "apple", 1)});
    Table table(config("binding"), model);
    std::size_t calls = 0;
    std::uint64_t observer_id = 0;
    auto lifetime = std::make_shared<int>(1);
    const std::weak_ptr<int> weak_lifetime = lifetime;
    observer_id = table.add_binding_filter_observer(
        [&table, &calls, &observer_id, held = lifetime, weak_lifetime] {
            ++calls;
            EXPECT_TRUE(table.remove_binding_filter_observer(observer_id));
            EXPECT_FALSE(weak_lifetime.expired());
            EXPECT_EQ(*held, 1);
        });
    lifetime.reset();

    std::string error;
    EXPECT_TRUE(table.assign_binding_filter("apple", error));
    EXPECT_TRUE(error.empty());
    EXPECT_EQ(calls, 1u);
    EXPECT_TRUE(weak_lifetime.expired());
    EXPECT_TRUE(table.assign_binding_filter("banana", error));
    EXPECT_EQ(calls, 1u);
}

TEST(Table, SampledAutowidthIsStickyUntilDebouncedVisibleOverflow) {
    data::TableModel model("auto", "id",
                           {{"id", "string", "fixed(3)", true, true},
                            {"name", "string", "auto", true, true}},
                           10000);
    std::vector<nlohmann::json> initial;
    initial.reserve(2000);
    for (int index = 0; index < 2000; ++index) {
        initial.push_back({{"id", std::to_string(index)}, {"name", "row"}});
    }
    replace(model, initial);
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler(clock, queue);
    WidgetTree::Config tree_config;
    tree_config.queue = &queue;
    tree_config.scheduler = &scheduler;
    WidgetTree tree(tree_config);
    auto owner = std::make_unique<Table>(config("auto"), model);
    Table& table = static_cast<Table&>(tree.mount_root(std::move(owner)));
    queue.drain();
    paint_rows(table, 30, 3);
    EXPECT_EQ(table.sampled_row_count(), Table::kDefaultAutoSampleBound);
    const std::int32_t before = table.resolved_widths().at("name");

    ASSERT_TRUE(
        model
            .apply_merge({{{"id", "z"}, {"name", "a-very-long-new-value"}}},
                         data::MergePolicy::Append)
            .ok());
    EXPECT_EQ(table.resolved_widths().at("name"), before);
    table.move_cursor_edge(true, true);
    EXPECT_TRUE(table.inspect()["table"]["overflow_recompute_pending"]);
    clock.advance_ms(120);
    EXPECT_EQ(scheduler.run_due(), 1u);
    queue.drain();
    EXPECT_GT(table.resolved_widths().at("name"), before);
    EXPECT_LE(table.sampled_row_count(), Table::kDefaultAutoSampleBound);
}

TEST(Table, WidestFirstShrinkStopsAtMinimaThenPinnedColumnsStayFrozen) {
    data::TableModel model("wide", "a",
                           {{"a", "string", "fixed(6)", true, true},
                            {"b", "string", "fixed(6)", true, true},
                            {"c", "string", "fixed(6)", true, true}});
    replace(model, {{{"a", "A"}, {"b", "B"}, {"c", "C"}}});
    Table table(config("wide"), model);
    auto columns = table.columns();
    for (TableColumnSpec& column : columns) {
        column.min_width = 4;
    }
    table.set_columns(std::move(columns));
    table.pin_columns_property().set(1);
    paint_rows(table, 10, 2);
    EXPECT_EQ(table.resolved_widths().at("a"), 4);
    EXPECT_EQ(table.resolved_widths().at("b"), 4);
    EXPECT_EQ(table.resolved_widths().at("c"), 4);
    table.move_cursor_edge(false, true);
    EXPECT_GT(table.horizontal_scroll(), 0);
    EXPECT_EQ(paint_rows(table, 10, 2)[1].substr(0, 4), "A   ");
}

TEST(Table, LargeModelPaintInvokesCellRendererForViewportOnly) {
    data::TableModel model("large", "id",
                           {{"id", "int", "fixed(6)", true, true},
                            {"label", "string", "fixed(10)", true, true}},
                           100000);
    std::vector<nlohmann::json> records;
    records.reserve(100000);
    for (int index = 0; index < 100000; ++index) {
        records.push_back(
            {{"id", index}, {"label", "row-" + std::to_string(index)}});
    }
    replace(model, records);
    int rendered = 0;
    ItemRendererRegistry renderers;
    ASSERT_TRUE(renderers.add("app.cell", [&](const nlohmann::json& context) {
        ++rendered;
        return context.at("value").get<std::string>();
    }));
    Queue queue;
    WidgetTree::Config tree_config;
    tree_config.queue = &queue;
    tree_config.item_renderers = &renderers;
    WidgetTree tree(tree_config);
    auto owner = std::make_unique<Table>(config("large"), model);
    auto columns = owner->columns();
    columns[1].cell_renderer = "app.cell";
    owner->set_columns(std::move(columns));
    Table& table = static_cast<Table&>(tree.mount_root(std::move(owner)));
    queue.drain();
    EXPECT_EQ(rendered, 0);
    paint_rows(table, 16, 6);
    EXPECT_EQ(rendered, 5);
    EXPECT_EQ(table.visible_range().count, 5u);
    EXPECT_EQ(table.visible_range().overscan_count, 7u);
}

TEST_F(TableFixture, MissingExtraAndFormatFailuresAreCellLocal) {
    replace(*model, {{{"id", "x"}, {"score", "not-an-int"}, {"extra", 1}}});
    Table& mounted = mount([](Table& value) {
        value.extra_cells_property().set("surface");
        Style highlight;
        highlight.attrs = highlight.attrs.with(Attr::Bold);
        value.set_conditional_styles(
            {{"score", TablePredicateOp::Equal, "not-an-int", highlight}});
    });
    const std::vector<std::string> rows = paint_rows(mounted, 16, 2);
    EXPECT_NE(rows[1].find("\xE2\x80\x94"), std::string::npos);
    EXPECT_NE(rows[1].find("!"), std::string::npos);
    EXPECT_EQ(mounted.presentation_state(), PresentationState::Normal);
    EXPECT_TRUE(
        mounted.inspect()["accessibility"]["rows"][0]["cells"][2]["error"]);
}

TEST_F(TableFixture, ResizeAutowidthExportAndHandlersDetachCleanly) {
    Table& mounted = mount();
    ASSERT_TRUE(mounted.resize_column("name", 4));
    EXPECT_EQ(mounted.resolved_widths().at("name"), 4);
    ASSERT_TRUE(mounted.request_autowidth("name"));
    EXPECT_GE(mounted.resolved_widths().at("name"), 6);
    mounted.set_filter("a");

    commands::CommandContext context;
    context.target = &mounted;
    const commands::CommandResult sorting = commands.invoke(
        "table.sort", {{"column", "name"}, {"direction", "desc"}}, context);
    ASSERT_EQ(sorting.status, commands::CommandStatus::Pending);
    EXPECT_EQ(commands.pending_count(), 1u);
    EXPECT_TRUE(
        drain_until(queue, [this] { return commands.pending_count() == 0; }));
    EXPECT_EQ(commands.pending_count(), 0u);
    const std::filesystem::path destination = export_path("visible.json");
    const commands::CommandResult result = commands.invoke(
        "model.export",
        {{"format", "json"},
         {"destination", destination.string()},
         {"scope", "export-what-I-see"}},
        context);
    ASSERT_EQ(result.status, commands::CommandStatus::Pending);
    std::optional<commands::CommandResult> terminal;
    ASSERT_TRUE(commands.observe_pending(
        result.correlation_id,
        [&terminal](const commands::CommandResult& completed) {
            terminal = completed;
        }));
    ASSERT_TRUE(drain_until(queue, [&terminal] { return terminal.has_value(); }));
    ASSERT_EQ(terminal->status, commands::CommandStatus::Completed);
    EXPECT_EQ(terminal->value["rowCount"], 3);
    const nlohmann::json records = nlohmann::json::parse(read_file(destination));
    ASSERT_EQ(records.size(), 3u);
    EXPECT_EQ(records[0]["name"], "date");
    EXPECT_EQ(records[1]["name"], "banana");
    EXPECT_EQ(records[2]["name"], "apple");
    const auto audit = tree->operator_audit_log()->records();
    ASSERT_FALSE(audit.empty());
    EXPECT_EQ(audit.back().event, "data.export");
    EXPECT_EQ(audit.back().operation, "model.export");
    EXPECT_EQ(audit.back().target, mounted.address());
    EXPECT_EQ(audit.back().status, "succeeded");

    const std::string original = read_file(destination);
    const commands::CommandResult denied = commands.invoke(
        "model.export",
        {{"format", "json"},
         {"destination", destination.string()},
         {"scope", "export-all"}},
        context);
    ASSERT_EQ(denied.status, commands::CommandStatus::Pending);
    terminal.reset();
    ASSERT_TRUE(commands.observe_pending(
        denied.correlation_id,
        [&terminal](const commands::CommandResult& completed) {
            terminal = completed;
        }));
    ASSERT_TRUE(drain_until(queue, [&terminal] { return terminal.has_value(); }));
    EXPECT_EQ(terminal->status, commands::CommandStatus::Failed);
    EXPECT_NE(terminal->error.find("force"), std::string::npos);
    EXPECT_EQ(read_file(destination), original);
    EXPECT_EQ(tree->operator_audit_log()->records().back().status, "failed");

    const commands::CommandResult forced = commands.invoke(
        "model.export",
        {{"format", "json"},
         {"destination", destination.string()},
         {"scope", "export-all"},
         {"force", true}},
        context);
    ASSERT_EQ(forced.status, commands::CommandStatus::Pending);
    terminal.reset();
    ASSERT_TRUE(commands.observe_pending(
        forced.correlation_id,
        [&terminal](const commands::CommandResult& completed) {
            terminal = completed;
        }));
    ASSERT_TRUE(drain_until(queue, [&terminal] { return terminal.has_value(); }));
    ASSERT_EQ(terminal->status, commands::CommandStatus::Completed);
    const nlohmann::json all_records =
        nlohmann::json::parse(read_file(destination));
    ASSERT_EQ(all_records.size(), 4u);
    EXPECT_EQ(all_records[0]["name"], "apple");
    EXPECT_EQ(all_records[1]["name"], "banana");
    EXPECT_EQ(all_records[2]["name"], "cherry");
    EXPECT_EQ(all_records[3]["name"], "date");
    std::error_code ignored;
    std::filesystem::remove(destination, ignored);

    std::unique_ptr<Widget> detached = tree->unmount("table");
    queue.drain();
    EXPECT_FALSE(commands.is_enabled("table.cursor_move", context));
    detached.reset();
}

TEST_F(TableFixture, ExportRecoversWhenProviderCompletionIsEvicted) {
    Table& mounted = mount();
    const std::filesystem::path destination = export_path("recovered.json");
    commands::CommandContext context;
    context.target = &mounted;
    const commands::CommandResult result = commands.invoke(
        "model.export",
        {{"format", "json"},
         {"destination", destination.string()},
         {"scope", "export-all"}},
        context);
    ASSERT_EQ(result.status, commands::CommandStatus::Pending);
    std::optional<commands::CommandResult> terminal;
    ASSERT_TRUE(commands.observe_pending(
        result.correlation_id,
        [&terminal](const commands::CommandResult& completed) {
            terminal = completed;
        }));

    const auto deadline =
        std::chrono::steady_clock::now() + std::chrono::seconds(2);
    while (queue.depth(Lane::Provider) != 1u &&
           std::chrono::steady_clock::now() < deadline) {
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    ASSERT_EQ(queue.depth(Lane::Provider), 1u);
    for (std::size_t index = 0; index < lane_capacity(Lane::Provider);
         ++index) {
        Message filler;
        filler.lane = Lane::Provider;
        filler.coalesce_key = "export-recovery-filler:" + std::to_string(index);
        filler.fn = [] {};
        EXPECT_NE(queue.post(std::move(filler)), PostResult::Rejected);
    }
    EXPECT_EQ(queue.counters(Lane::Provider).dropped, 1u);

    clock.advance_ms(50);
    EXPECT_EQ(scheduler.run_due(), 1u);
    queue.drain();
    ASSERT_TRUE(terminal.has_value());
    EXPECT_EQ(terminal->status, commands::CommandStatus::Completed);
    EXPECT_EQ(commands.pending_count(), 0u);
    EXPECT_EQ(tree->operator_audit_log()->records().back().status,
              "succeeded");
    EXPECT_TRUE(std::filesystem::exists(destination));

    std::error_code ignored;
    std::filesystem::remove(destination, ignored);
    std::unique_ptr<Widget> detached = tree->unmount("table");
    queue.drain();
    detached.reset();
}

TEST(Table, UnmountCancelsPendingWidgetExportAndCleansTemporaryOutput) {
    auto executor = std::make_shared<ThreadExecutor>(1, 8);
    std::mutex blocker_mutex;
    std::condition_variable blocker_cv;
    bool blocker_started = false;
    bool release_blocker = false;
    ASSERT_TRUE(executor->try_submit([&] {
        std::unique_lock<std::mutex> lock(blocker_mutex);
        blocker_started = true;
        blocker_cv.notify_all();
        (void)blocker_cv.wait_for(lock, std::chrono::seconds(2),
                                  [&] { return release_blocker; });
    }));
    {
        std::unique_lock<std::mutex> lock(blocker_mutex);
        ASSERT_TRUE(blocker_cv.wait_for(lock, std::chrono::seconds(1),
                                        [&] { return blocker_started; }));
    }

    persistence::ExportService exports(executor);
    control::AuditLog audit;
    Queue queue;
    VirtualClock clock;
    std::uint64_t sequence = 0;
    EventEmitter emitter{[&sequence] { return ++sequence; }, clock,
                         "table-export-cancel-test"};
    commands::CommandRegistry commands{emitter};
    WidgetTree::Config tree_config;
    tree_config.queue = &queue;
    tree_config.commands = &commands;
    tree_config.exports = &exports;
    tree_config.operator_audit = &audit;
    WidgetTree tree(std::move(tree_config));
    data::TableModel model("rows", "id", standard_columns(), 100000);
    replace(model, {row("a", "apple", 2)});
    Table& table = static_cast<Table&>(
        tree.mount_root(std::make_unique<Table>(config("table"), model)));
    queue.drain();

    const std::filesystem::path destination = export_path("cancelled.json");
    commands::CommandContext context;
    context.target = &table;
    const commands::CommandResult result = commands.invoke(
        "model.export",
        {{"format", "json"},
         {"destination", destination.string()},
         {"scope", "export-all"}},
        context);
    ASSERT_EQ(result.status, commands::CommandStatus::Pending);
    std::optional<commands::CommandResult> terminal;
    ASSERT_TRUE(commands.observe_pending(
        result.correlation_id,
        [&terminal](const commands::CommandResult& completed) {
            terminal = completed;
        }));

    std::unique_ptr<Widget> detached = tree.unmount("table");
    queue.drain();
    ASSERT_NE(detached, nullptr);
    ASSERT_TRUE(terminal.has_value());
    EXPECT_EQ(terminal->status, commands::CommandStatus::Failed);
    EXPECT_NE(terminal->error.find("unmounted"), std::string::npos);
    EXPECT_EQ(commands.pending_count(), 0u);
    const auto records = audit.records();
    ASSERT_FALSE(records.empty());
    EXPECT_EQ(records.back().event, "data.export");
    EXPECT_EQ(records.back().status, "failed");
    EXPECT_FALSE(std::filesystem::exists(destination));

    detached.reset();
    {
        std::lock_guard<std::mutex> lock(blocker_mutex);
        release_blocker = true;
    }
    blocker_cv.notify_all();
    executor->shutdown();
    exports.close();
    EXPECT_FALSE(std::filesystem::exists(destination));
    EXPECT_EQ(export_temporary_count(destination), 0u);
}

TEST_F(TableFixture, AccessibilityUsesLogicalPositionsAndSortMetadata) {
    Table& mounted = mount(nullptr, 16, 3);
    ASSERT_TRUE(mounted.set_sort(
        {{"name", TableSortDirection::Asc, TableNulls::Last}}));
    EXPECT_TRUE(drain_until(queue, [&mounted] {
        return !mounted.inspect()["table"]["sorting_active"].get<bool>();
    }));
    mounted.move_cursor_edge(true, true);
    const nlohmann::json inspected = mounted.inspect();
    EXPECT_EQ(inspected["accessibility"]["role"], "grid");
    EXPECT_EQ(inspected["accessibility"]["row_count"], 4);
    ASSERT_EQ(inspected["accessibility"]["rows"].size(), 2u);
    EXPECT_EQ(inspected["accessibility"]["rows"][0]["position_in_set"], 3);
    EXPECT_EQ(inspected["accessibility"]["rows"][1]["position_in_set"], 4);
    EXPECT_EQ(inspected["accessibility"]["headers"][1]["sort"], "ascending");
}

TEST(Table, EmptyAndLoadingPresentationStatesRemainDistinct) {
    data::TableModel model("empty", "id",
                           {{"id", "string", "fixed(8)", true, true}});
    Table table(config("empty"), model);
    EXPECT_EQ(table.presentation_state(), PresentationState::Empty);
    EXPECT_EQ(paint_rows(table, 10, 1)[0], "(empty)   ");
    table.set_presentation_state(PresentationState::Loading);
    EXPECT_EQ(paint_rows(table, 10, 1)[0], "loading\xE2\x80\xA6  ");
}

TEST(Table, CursorIdentitySurvivesFilteringIncludingFalseyKey) {
    data::TableModel model("identity", "id",
                           {{"id", "int", "fixed(3)", true, true},
                            {"name", "string", "fixed(8)", true, true}});
    replace(model, {{{"id", 0}, {"name", "target"}},
                    {{"id", 1}, {"name", "visible"}}});
    Table table(config("identity"), model);

    ASSERT_TRUE(table.cursor_key().has_value());
    EXPECT_EQ(*table.cursor_key(), 0);
    table.set_filter("visible");
    ASSERT_TRUE(table.cursor_key().has_value());
    EXPECT_EQ(*table.cursor_key(), 1);
    ASSERT_TRUE(table.cursor_identity().has_value());
    EXPECT_EQ(*table.cursor_identity(), 0);

    table.set_filter("");
    ASSERT_TRUE(table.cursor_key().has_value());
    EXPECT_EQ(*table.cursor_key(), 0);
    EXPECT_EQ(table.cursor_identity(), table.cursor_key());
}

TEST(TableEviction, CorpusScenariosStayByteStable) {
    const nlohmann::json corpus = load_eviction_corpus();
    for (const nlohmann::json& scenario : corpus["scenarios"]) {
        if (scenario["kind"] == "table") {
            run_table_scenario(scenario);
        }
    }
}

} // namespace
} // namespace avui::widgets::test
