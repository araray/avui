// Declarative binding-graph construction tests (AVUI-CFG-027/028,
// AVUI-DAT-032/033/034/037).
#include <gtest/gtest.h>

#include <string_view>
#include <vector>

#include <avui/config/binding_runtime.hpp>
#include <avui/config/model_runtime.hpp>
#include <avui/config/provider_runtime.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/widgets/builtins.hpp>
#include <avui/widgets/containers.hpp>
#include <avui/widgets/label.hpp>
#include <avui/widgets/markdown_view.hpp>
#include <avui/widgets/progress_bar.hpp>
#include <avui/widgets/table.hpp>
#include <avui/widgets/text_view.hpp>

namespace avui::config::test {
namespace {

ConstructionPlan plan_from(std::string_view source) {
    SourceResult parsed =
        parse_app_source(source, "binding-runtime-test.yaml");
    if (!parsed.document.has_value()) {
        throw std::runtime_error("test source did not parse");
    }
    ConstructionResult built =
        build_app_construction_plan(std::move(*parsed.document));
    if (!built.ok()) {
        throw std::runtime_error("test source did not produce a clean plan");
    }
    return std::move(*built.plan);
}

WidgetRegistry builtins() {
    WidgetRegistry registry;
    const RegistrationResult registered =
        widgets::register_builtin_widgets(registry);
    if (!registered.ok) {
        throw std::runtime_error(registered.diagnostic);
    }
    return registry;
}

struct LiveConfig {
    VirtualClock clock;
    Application application{"binding-runtime", clock};
    ConstructionPlan plan;
    std::unique_ptr<RuntimeModelGraph> models;
    WidgetRegistry registry;
    RuntimeWidgetForest forest;
    std::unique_ptr<RuntimeBindingGraph> bindings;

    explicit LiveConfig(std::string_view source)
        : plan(plan_from(source)),
          models(instantiate_model_graph(plan, application)),
          registry(builtins()),
          forest(instantiate_widget_forest(
              plan, registry, RuntimeWidgetServices{&models->registry()})),
          bindings(instantiate_binding_graph(
              plan, application, models->registry(), forest)) {}

    void pump() { application.drain(4096); }
};

constexpr std::string_view kOneWayApp = R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
models:
  message: {type: scalar, value_type: string, value: Hello}
bindings:
  - {id: show, source: model:message, target: widget:title.text}
views:
  main:
    children:
      - {type: label, id: title, text: Waiting}
)";

TEST(ConfigBindingRuntime, SynchronizesInitialValueThenTracksModelChanges) {
    LiveConfig live(kOneWayApp);
    auto* label = dynamic_cast<widgets::Label*>(live.forest.find("title"));
    auto* message =
        dynamic_cast<data::ScalarModel*>(live.models->find("message"));
    ASSERT_NE(label, nullptr);
    ASSERT_NE(message, nullptr);

    // Graph construction queues, rather than performs, initial delivery.
    EXPECT_EQ(label->text_property().get(), "Waiting");
    live.pump();
    EXPECT_EQ(label->text_property().get(), "Hello");

    std::string error;
    ASSERT_TRUE(message->set("Updated", error)) << error;
    live.pump();
    EXPECT_EQ(label->text_property().get(), "Updated");
    EXPECT_EQ(live.bindings->engine().lookup("show")->counters().updates, 2u);
}

TEST(ConfigBindingRuntime, MarkdownSourceProjectsAndEvictsParsedBlocks) {
    LiveConfig live(R"yaml(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
models:
  report:
    type: stream
    buffer: {capacity: 2, eviction: drop-oldest}
    values: [{text: "# Serra"}, "Visit [Orla](https://example.org)"]
views:
  main:
    children:
      - {type: markdown-view, id: report, source: model:report, toc: true}
      - {type: markdown-view, id: blank}
)yaml");
    auto* report = dynamic_cast<widgets::markdown_view*>(live.forest.find("report"));
    auto* blank = dynamic_cast<widgets::markdown_view*>(live.forest.find("blank"));
    auto* stream = dynamic_cast<data::StreamModel*>(live.models->find("report"));
    ASSERT_NE(report, nullptr);
    ASSERT_NE(blank, nullptr);
    ASSERT_NE(stream, nullptr);
    live.pump();
    EXPECT_TRUE(blank->buffer().empty());
    ASSERT_EQ(report->toc_entries().size(), 1u);
    EXPECT_EQ(report->toc_entries().front().slug, "serra");
    ASSERT_EQ(report->links().size(), 1u);
    EXPECT_NE(report->export_text().find("Visit Orla"), std::string::npos);
    EXPECT_EQ(stream->append("# Pampa"), data::IngestResult::AppendedWithEviction);
    live.pump();
    ASSERT_EQ(report->toc_entries().size(), 1u);
    EXPECT_EQ(report->toc_entries().front().slug, "pampa");
    EXPECT_EQ(report->links().size(), 1u);
    EXPECT_EQ(stream->append("Sunset"), data::IngestResult::AppendedWithEviction);
    live.pump();
    EXPECT_TRUE(report->links().empty());
    EXPECT_EQ(report->export_text().find("Orla"), std::string::npos);
}

TEST(ConfigBindingRuntime, WidgetModelShorthandsUseBindingLifecycle) {
    LiveConfig live(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
models:
  progress.value: {type: scalar, value_type: float, value: 25}
  logs.live:
    type: stream
    buffer: {capacity: 2, eviction: drop-oldest}
    values: [one, two]
views:
  main:
    children:
      - {type: progress-bar, id: progress, model: model:progress.value}
      - {type: text-view, id: logs, model: model:logs.live, follow: false}
)");
    auto* progress =
        dynamic_cast<widgets::ProgressBar*>(live.forest.find("progress"));
    auto* logs = dynamic_cast<widgets::TextView*>(live.forest.find("logs"));
    auto* value =
        dynamic_cast<data::ScalarModel*>(live.models->find("progress.value"));
    auto* stream =
        dynamic_cast<data::StreamModel*>(live.models->find("logs.live"));
    ASSERT_NE(progress, nullptr);
    ASSERT_NE(logs, nullptr);
    ASSERT_NE(value, nullptr);
    ASSERT_NE(stream, nullptr);

    EXPECT_EQ(progress->value(), 0.0);
    EXPECT_TRUE(logs->buffer().empty());
    live.pump();
    EXPECT_EQ(progress->value(), 25.0);
    EXPECT_EQ(logs->buffer().text(), "one\ntwo\n");
    ASSERT_EQ(logs->buffer().size(), 3u);
    const std::uint64_t retained_two = logs->buffer().line(1).id;

    std::string error;
    ASSERT_TRUE(value->set(50.0, error)) << error;
    EXPECT_EQ(stream->append("three"),
              data::IngestResult::AppendedWithEviction);
    live.pump();
    EXPECT_EQ(progress->value(), 50.0);
    EXPECT_EQ(logs->buffer().text(), "two\nthree\n");
    ASSERT_EQ(logs->buffer().size(), 3u);
    EXPECT_EQ(logs->buffer().line(0).id, retained_two);

    // A direct buffer edit invalidates the projection's record accounting;
    // the next model delivery repairs it from the authoritative window.
    logs->set_text("intruder");
    EXPECT_EQ(stream->append("four"),
              data::IngestResult::AppendedWithEviction);
    live.pump();
    EXPECT_EQ(logs->buffer().text(), "three\nfour\n");
    EXPECT_EQ(live.bindings->engine()
                  .lookup("widget-model/progress")
                  ->counters()
                  .updates,
              2u);
    EXPECT_EQ(live.bindings->engine()
                  .lookup("widget-model/logs")
                  ->counters()
                  .errors,
              0u);
}

TEST(ConfigBindingRuntime, WidgetModelShorthandsRequireCompatibleModelKinds) {
    const auto expect_runtime_error = [](std::string_view source,
                                         std::string_view widget_id) {
        const ConstructionPlan plan = plan_from(source);
        VirtualClock clock;
        Application application("binding-shorthand-kind", clock);
        auto models = instantiate_model_graph(plan, application);
        WidgetRegistry registry = builtins();
        try {
            (void)instantiate_widget_forest(
                plan, registry,
                RuntimeWidgetServices{&models->registry()});
            FAIL() << "expected an incompatible model-kind failure";
        } catch (const RuntimeConstructionError& error) {
            EXPECT_EQ(error.widget_id(), widget_id);
            EXPECT_NE(std::string(error.what()).find("requires"),
                      std::string::npos);
        }
    };

    expect_runtime_error(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
models: {logs: {type: stream}}
views: {main: {children: [{type: progress-bar, id: progress, model: model:logs}]}}
)", "progress");
    expect_runtime_error(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
models: {value: {type: scalar, value: text}}
views: {main: {children: [{type: text-view, id: logs, model: model:value}]}}
)", "logs");
    expect_runtime_error(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
models: {value: {type: scalar, value: text}}
views: {main: {children: [{type: markdown-view, id: report, source: model:value}]}}
)", "report");
}

TEST(ConfigBindingRuntime, RejectsTwoWritersForWidgetModelShorthand) {
    const ConstructionPlan plan = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
models:
  first: {type: scalar, value: 1}
  second: {type: scalar, value: 2}
bindings:
  - {id: explicit, source: model:second, target: widget:progress.value}
views:
  main:
    children:
      - {type: progress-bar, id: progress, model: model:first}
)");
    VirtualClock clock;
    Application application("binding-shorthand-conflict", clock);
    auto models = instantiate_model_graph(plan, application);
    WidgetRegistry registry = builtins();
    RuntimeWidgetForest forest = instantiate_widget_forest(
        plan, registry, RuntimeWidgetServices{&models->registry()});

    try {
        (void)instantiate_binding_graph(plan, application, models->registry(),
                                        forest);
        FAIL() << "expected a shorthand writer conflict";
    } catch (const BindingConstructionError& error) {
        EXPECT_EQ(error.binding_id(), "widget-model/progress");
        EXPECT_NE(std::string(error.what()).find("both write"),
                  std::string::npos);
    }
}

TEST(ConfigBindingRuntime, GenericPropertyObservationSupportsTwoWayFlow) {
    LiveConfig live(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
models:
  message.state: {type: scalar, value_type: string, value: Initial}
bindings:
  - id: edit
    source: model:message.state
    target: widget:title.text
    direction: two-way
views:
  main:
    children:
      - {type: label, id: title, text: Waiting}
)");
    auto* label = dynamic_cast<widgets::Label*>(live.forest.find("title"));
    auto* message =
        dynamic_cast<data::ScalarModel*>(live.models->find("message.state"));
    ASSERT_NE(label, nullptr);
    ASSERT_NE(message, nullptr);

    live.pump();
    EXPECT_EQ(label->text_property().get(), "Initial");
    label->text_property().set("Edited");
    live.pump();
    EXPECT_EQ(message->value(), "Edited");
    EXPECT_EQ(label->text_property().get(), "Edited");
    EXPECT_EQ(live.bindings->engine().lookup("edit")->counters().errors, 0u);
}

TEST(ConfigBindingRuntime, BindingGraphDetachesBeforeWidgetForestTeardown) {
    VirtualClock clock;
    Application application("binding-lifetime", clock);
    ConstructionPlan plan = plan_from(kOneWayApp);
    auto models = instantiate_model_graph(plan, application);
    WidgetRegistry registry = builtins();
    RuntimeWidgetForest forest = instantiate_widget_forest(
        plan, registry, RuntimeWidgetServices{&models->registry()});
    auto graph = instantiate_binding_graph(plan, application,
                                           models->registry(), forest);
    application.drain(4096);
    graph.reset();

    auto* message = dynamic_cast<data::ScalarModel*>(models->find("message"));
    ASSERT_NE(message, nullptr);
    std::string error;
    EXPECT_TRUE(message->set("Detached", error)) << error;
    EXPECT_EQ(application.drain(4096), 0u);
}

TEST(ConfigBindingRuntime, RequiresExactUniqueBindingOrderCoverage) {
    ConstructionPlan plan = plan_from(kOneWayApp);
    plan.value["binding_order"] = nlohmann::json::array();
    VirtualClock clock;
    Application application("binding-order", clock);
    auto models = instantiate_model_graph(plan, application);
    WidgetRegistry registry = builtins();
    RuntimeWidgetForest forest = instantiate_widget_forest(
        plan, registry, RuntimeWidgetServices{&models->registry()});
    try {
        (void)instantiate_binding_graph(plan, application, models->registry(),
                                        forest);
        FAIL() << "expected a binding construction failure";
    } catch (const BindingConstructionError& error) {
        EXPECT_EQ(error.binding_id(), "show");
        EXPECT_EQ(error.object_path(), "/declarations/bindings/0");
    }

    plan.value["binding_order"] = {"show", "show"};
    EXPECT_THROW(instantiate_binding_graph(plan, application,
                                           models->registry(), forest),
                 BindingConstructionError);
}

TEST(ConfigBindingRuntime, AppliesEveryWriteOnlyBuiltinAdapterAndUnionFilter) {
    LiveConfig live(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
models:
  ui:
    type: object
    values:
      axis: horizontal
      gap: 3
      cross_fill: false
      tracks: [cells(4), "*"]
      flex_axis: vertical
      flex_gap: 2
      flex_justify: end
      flex_align: center
      flex_items: [{grow: 2, shrink: 3, align_self: start}]
      frame_title: Live title
      frame_footer: Live footer
      frame_padding: 2
      tabs_active: 1
      split_axis: vertical
      split_weights: [3, 1]
      split_minima: [2, 4]
      grid_rows: [cells(1), "*"]
      grid_columns: [cells(3), fill]
      grid_row_gap: 1
      grid_column_gap: 2
      grid_placements: [{row: 0, column: 0, column_span: 2}]
      edges: [left, fill]
      extents: [cells(5), auto]
      placements: [{x: 2, y: 3, width: 10, height: 4}]
      scroll_x: true
      scroll_y: false
      offset_x: 7
      offset_y: 9
      columns:
        - {key: name, header: Name, width: cells(8)}
        - {key: score, type: int, sortable: true}
      sort: [{column: score, direction: desc, nulls: first}]
      filter: {name: Ada}
bindings:
  - {id: stack-axis, source: model:ui.axis, target: widget:stack.axis}
  - {id: stack-gap, source: model:ui.gap, target: widget:stack.gap}
  - {id: stack-fill, source: model:ui.cross_fill, target: widget:stack.cross_fill}
  - {id: stack-tracks, source: model:ui.tracks, target: widget:stack.tracks}
  - {id: flex-axis, source: model:ui.flex_axis, target: widget:flex.axis}
  - {id: flex-gap, source: model:ui.flex_gap, target: widget:flex.gap}
  - {id: flex-justify, source: model:ui.flex_justify, target: widget:flex.justify}
  - {id: flex-align, source: model:ui.flex_align, target: widget:flex.align_items}
  - {id: flex-items, source: model:ui.flex_items, target: widget:flex.items}
  - {id: frame-title, source: model:ui.frame_title, target: widget:frame.title}
  - {id: frame-footer, source: model:ui.frame_footer, target: widget:frame.footer}
  - {id: frame-padding, source: model:ui.frame_padding, target: widget:frame.padding}
  - {id: tabs-active, source: model:ui.tabs_active, target: widget:tabs.active_index}
  - {id: split-axis, source: model:ui.split_axis, target: widget:split.axis}
  - {id: split-weights, source: model:ui.split_weights, target: widget:split.weights}
  - {id: split-minima, source: model:ui.split_minima, target: widget:split.minima}
  - {id: grid-rows, source: model:ui.grid_rows, target: widget:grid.rows}
  - {id: grid-columns, source: model:ui.grid_columns, target: widget:grid.columns}
  - {id: grid-row-gap, source: model:ui.grid_row_gap, target: widget:grid.row_gap}
  - {id: grid-column-gap, source: model:ui.grid_column_gap, target: widget:grid.column_gap}
  - {id: grid-placements, source: model:ui.grid_placements, target: widget:grid.placements}
  - {id: dock-edges, source: model:ui.edges, target: widget:dock.edges}
  - {id: dock-extents, source: model:ui.extents, target: widget:dock.extents}
  - {id: overlay-placements, source: model:ui.placements, target: widget:overlay.placements}
  - {id: scroll-x, source: model:ui.scroll_x, target: widget:scroll.scroll_x}
  - {id: scroll-y, source: model:ui.scroll_y, target: widget:scroll.scroll_y}
  - {id: offset-x, source: model:ui.offset_x, target: widget:scroll.offset_x}
  - {id: offset-y, source: model:ui.offset_y, target: widget:scroll.offset_y}
  - {id: table-columns, source: model:ui.columns, target: widget:table.columns}
  - {id: table-sort, source: model:ui.sort, target: widget:table.sort}
  - {id: table-filter, source: model:ui.filter, target: widget:table.filter, direction: two-way}
views:
  main:
    children:
      - type: stack
        id: stack
        children:
          - {type: label, id: stack-a, text: A}
          - {type: label, id: stack-b, text: B}
      - type: dock
        id: dock
        children:
          - {type: label, id: dock-a, text: A}
          - {type: label, id: dock-b, text: B}
      - type: flex
        id: flex
        children:
          - {type: label, id: flex-a, text: A}
      - type: grid
        id: grid
        children:
          - {type: label, id: grid-a, text: A}
      - type: frame
        id: frame
        children:
          - {type: label, id: frame-a, text: A}
      - type: tabs
        id: tabs
        children:
          - {type: label, id: tabs-a, text: A}
          - {type: label, id: tabs-b, text: B}
      - type: split
        id: split
        children:
          - {type: label, id: split-a, text: A}
          - {type: label, id: split-b, text: B}
      - type: overlay
        id: overlay
        children:
          - {type: label, id: overlay-a, text: A}
      - type: scroll-view
        id: scroll
        children:
          - {type: label, id: scroll-a, text: A}
      - {type: table, id: table}
)");
    auto* stack = dynamic_cast<widgets::Stack*>(live.forest.find("stack"));
    auto* dock = dynamic_cast<widgets::Dock*>(live.forest.find("dock"));
    auto* flex = dynamic_cast<widgets::Flex*>(live.forest.find("flex"));
    auto* grid = dynamic_cast<widgets::Grid*>(live.forest.find("grid"));
    auto* frame = dynamic_cast<widgets::Frame*>(live.forest.find("frame"));
    auto* tabs = dynamic_cast<widgets::Tabs*>(live.forest.find("tabs"));
    auto* split =
        dynamic_cast<widgets::SplitPane*>(live.forest.find("split"));
    auto* overlay =
        dynamic_cast<widgets::Overlay*>(live.forest.find("overlay"));
    auto* scroll =
        dynamic_cast<widgets::ScrollView*>(live.forest.find("scroll"));
    auto* table = dynamic_cast<widgets::Table*>(live.forest.find("table"));
    auto* ui = dynamic_cast<data::ObjectModel*>(live.models->find("ui"));
    ASSERT_NE(stack, nullptr);
    ASSERT_NE(dock, nullptr);
    ASSERT_NE(flex, nullptr);
    ASSERT_NE(grid, nullptr);
    ASSERT_NE(frame, nullptr);
    ASSERT_NE(tabs, nullptr);
    ASSERT_NE(split, nullptr);
    ASSERT_NE(overlay, nullptr);
    ASSERT_NE(scroll, nullptr);
    ASSERT_NE(table, nullptr);
    ASSERT_NE(ui, nullptr);

    live.pump();
    EXPECT_EQ(stack->axis(), layout::Axis::Horizontal);
    EXPECT_EQ(stack->gap(), 3);
    EXPECT_FALSE(stack->cross_fill());
    ASSERT_EQ(stack->tracks().size(), 2u);
    EXPECT_EQ(stack->tracks()[0], layout::Length::cells(4));
    EXPECT_EQ(stack->tracks()[1], layout::Length::fr(1));
    EXPECT_EQ(flex->axis(), layout::Axis::Vertical);
    EXPECT_EQ(flex->gap(), 2);
    EXPECT_EQ(flex->justify(), layout::FlexJustify::End);
    EXPECT_EQ(flex->align_items(), layout::FlexAlign::Center);
    ASSERT_EQ(flex->items().size(), 1u);
    EXPECT_EQ(flex->items()[0],
              (layout::FlexItem{2, 3, layout::FlexAlign::Start}));
    EXPECT_EQ(grid->rows(),
              (std::vector<layout::Length>{layout::Length::cells(1),
                                           layout::Length::fr(1)}));
    EXPECT_EQ(grid->columns(),
              (std::vector<layout::Length>{layout::Length::cells(3),
                                           layout::Length::fill()}));
    EXPECT_EQ(grid->row_gap(), 1);
    EXPECT_EQ(grid->column_gap(), 2);
    ASSERT_EQ(grid->placements().size(), 1u);
    EXPECT_EQ(grid->placements()[0],
              (layout::GridPlacement{0, 0, 1, 2}));
    EXPECT_EQ(frame->title(), "Live title");
    EXPECT_EQ(frame->footer(), "Live footer");
    EXPECT_EQ(frame->padding(), 2);
    EXPECT_EQ(tabs->active_index(), 1u);
    EXPECT_EQ(split->axis(), layout::Axis::Vertical);
    EXPECT_EQ(split->weights(), (std::vector<std::int32_t>{3, 1}));
    EXPECT_EQ(split->minima(), (std::vector<std::int32_t>{2, 4}));
    ASSERT_EQ(dock->edges().size(), 2u);
    EXPECT_EQ(dock->edges()[0], layout::DockEdge::Left);
    EXPECT_EQ(dock->edges()[1], layout::DockEdge::Fill);
    ASSERT_EQ(dock->extents().size(), 2u);
    EXPECT_EQ(dock->extents()[0], layout::Length::cells(5));
    ASSERT_EQ(overlay->placements().size(), 1u);
    EXPECT_EQ(overlay->placements()[0].origin, (Point{2, 3}));
    EXPECT_EQ(overlay->placements()[0].size, (Size{10, 4}));
    EXPECT_TRUE(scroll->scroll_x());
    EXPECT_FALSE(scroll->scroll_y());
    EXPECT_EQ(scroll->requested_offset_x(), 7);
    EXPECT_EQ(scroll->requested_offset_y(), 9);
    ASSERT_EQ(table->columns().size(), 2u);
    EXPECT_EQ(table->columns()[0].key, "name");
    EXPECT_EQ(table->columns()[1].type, "int");
    ASSERT_EQ(table->sorting().size(), 1u);
    EXPECT_EQ(table->sorting()[0].column, "score");
    EXPECT_EQ(table->sorting()[0].direction,
              widgets::TableSortDirection::Desc);
    EXPECT_EQ(table->column_filters().at("name"), "Ada");

    // Whole-array assignment replaces stale trailing values.
    EXPECT_TRUE(ui->set_field("tracks", nlohmann::json::array()));
    EXPECT_TRUE(ui->set_field("edges", nlohmann::json::array()));
    EXPECT_TRUE(ui->set_field("flex_items", nlohmann::json::array()));
    EXPECT_TRUE(ui->set_field("grid_placements", nlohmann::json::array()));
    EXPECT_TRUE(ui->set_field("split_weights", nlohmann::json::array()));
    live.pump();
    EXPECT_TRUE(stack->tracks().empty());
    EXPECT_TRUE(dock->edges().empty());
    EXPECT_TRUE(flex->items().empty());
    EXPECT_TRUE(grid->placements().empty());
    EXPECT_TRUE(split->weights().empty());

    // The union-shaped Table filter observes column-filter edits and writes
    // them back through the same two-way declaration.
    ASSERT_TRUE(table->set_column_filter("name", "Grace"));
    live.pump();
    ASSERT_NE(ui->field("filter"), nullptr);
    EXPECT_EQ(*ui->field("filter"), nlohmann::json({{"name", "Grace"}}));
    table->set_filter("global");
    live.pump();
    ASSERT_NE(ui->field("filter"), nullptr);
    EXPECT_EQ(*ui->field("filter"), "global");

    // Runtime adapter validation retains the last good target state.
    EXPECT_TRUE(ui->set_field("gap", -1));
    live.pump();
    EXPECT_EQ(stack->gap(), 3);
    EXPECT_EQ(live.bindings->engine().lookup("stack-gap")->counters().errors,
              1u);
    EXPECT_TRUE(ui->set_field("frame_padding", -1));
    live.pump();
    EXPECT_EQ(frame->padding(), 2);
    EXPECT_EQ(
        live.bindings->engine().lookup("frame-padding")->counters().errors,
        1u);
    EXPECT_TRUE(ui->set_field("tabs_active", 2));
    live.pump();
    EXPECT_EQ(tabs->active_index(), 1u);
    EXPECT_EQ(live.bindings->engine().lookup("tabs-active")->counters().errors,
              1u);
    EXPECT_TRUE(ui->set_field("split_minima", nlohmann::json({0, 2})));
    live.pump();
    EXPECT_EQ(split->minima(), (std::vector<std::int32_t>{2, 4}));
    EXPECT_EQ(
        live.bindings->engine().lookup("split-minima")->counters().errors,
        1u);
}

TEST(ConfigBindingRuntime, ProviderGraphStartsOnlyAfterBindingsSubscribe) {
    const ConstructionPlan plan = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers: {message.live: {type: static, value: Live}}
bindings:
  - {id: show, source: provider:message.live, target: widget:title.main.text}
views:
  main:
    children:
      - {type: label, id: title.main, text: Waiting}
)");
    VirtualClock clock;
    Application application("provider-binding", clock);
    auto providers = instantiate_provider_graph(plan, application);
    auto models = instantiate_model_graph(plan, application);
    WidgetRegistry registry = builtins();
    RuntimeWidgetForest forest = instantiate_widget_forest(plan, registry);
    auto bindings = instantiate_binding_graph(
        plan, application, models->registry(), forest,
        &providers->manager());
    auto* title = dynamic_cast<widgets::Label*>(forest.find("title.main"));
    ASSERT_NE(title, nullptr);
    EXPECT_EQ(title->text_property().get(), "Waiting");

    providers->start();
    application.drain(4096);
    EXPECT_EQ(title->text_property().get(), "Live");
    EXPECT_EQ(bindings->engine().lookup("show")->counters().updates, 1u);
}

TEST(ConfigBindingRuntime, EmptyTableColumnsBindingDerivesFromModelMetadata) {
    LiveConfig live(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
models:
  rows:
    type: table
    key: id
    columns:
      - {key: id, type: int, width: 'cells(3)'}
      - {key: name, name: Display, type: string, width: 'cells(12)'}
      - {key: status, type: string, width: 'cells(10)', hidden: true, sortable: false, filterable: false}
    buffer: {capacity: 64, eviction: drop-oldest}
  ui: {type: object, values: {columns: []}}
bindings:
  - {id: table-columns, source: model:ui.columns, target: widget:table.columns}
views:
  main:
    children:
      - {type: table, id: table, model: model:rows, row_key: id}
)");
    auto* table = dynamic_cast<widgets::Table*>(live.forest.find("table"));
    ASSERT_NE(table, nullptr);

    live.pump();
    ASSERT_EQ(table->columns().size(), 3u);
    EXPECT_EQ(table->columns()[0].key, "id");
    EXPECT_EQ(table->columns()[0].header, "id");
    EXPECT_EQ(table->columns()[0].type, "int");
    EXPECT_EQ(table->columns()[0].width, layout::Length::cells(3));
    EXPECT_FALSE(table->columns()[0].hidden);
    EXPECT_TRUE(table->columns()[0].sortable);
    EXPECT_TRUE(table->columns()[0].filterable);
    EXPECT_EQ(table->columns()[1].key, "name");
    EXPECT_EQ(table->columns()[1].header, "Display");
    EXPECT_EQ(table->columns()[1].type, "string");
    EXPECT_EQ(table->columns()[1].width, layout::Length::cells(12));
    EXPECT_EQ(table->columns()[2].key, "status");
    EXPECT_EQ(table->columns()[2].header, "status");
    EXPECT_EQ(table->columns()[2].width, layout::Length::cells(10));
    EXPECT_TRUE(table->columns()[2].hidden);
    EXPECT_FALSE(table->columns()[2].sortable);
    EXPECT_FALSE(table->columns()[2].filterable);

    // The exposed columns adapter is the binding write path: an explicit
    // array replaces the derived list, then an empty array re-derives the
    // model's ColumnMeta mapping.
    const data::PropertyAdapter* adapter =
        live.bindings->widgets().property("table", "columns");
    ASSERT_NE(adapter, nullptr);
    std::string error;
    const nlohmann::json explicit_columns = nlohmann::json::array(
        {nlohmann::json{{"key", "id"}, {"header", "Identifier"}}});
    ASSERT_TRUE(adapter->assign(explicit_columns, error)) << error;
    ASSERT_EQ(table->columns().size(), 1u);
    EXPECT_EQ(table->columns()[0].key, "id");
    EXPECT_EQ(table->columns()[0].header, "Identifier");
    ASSERT_TRUE(adapter->assign(nlohmann::json::array(), error)) << error;
    ASSERT_EQ(table->columns().size(), 3u);
    EXPECT_EQ(table->columns()[1].header, "Display");
    EXPECT_TRUE(table->columns()[2].hidden);
    EXPECT_FALSE(table->columns()[2].sortable);
    EXPECT_FALSE(table->columns()[2].filterable);
}

} // namespace
} // namespace avui::config::test
