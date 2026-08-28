// Declarative model graph construction tests (AVUI-CFG-027/028,
// AVUI-DAT-030/031).
#include <gtest/gtest.h>

#include <string_view>

#include <avui/config/model_runtime.hpp>
#include <avui/config/runtime.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/widgets/builtins.hpp>
#include <avui/widgets/list_view.hpp>
#include <avui/widgets/table.hpp>

namespace avui::config::test {
namespace {

ConstructionPlan plan_from(std::string_view source) {
    SourceResult parsed = parse_app_source(source, "model-runtime-test.yaml");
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

TEST(ConfigModelRuntime, ConstructsEveryCoreModelInDependencyOrder) {
    const ConstructionPlan plan = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
models:
  count: {type: scalar, value_type: int, value: 7}
  form: {type: object, values: {name: Ada, active: true}}
  items:
    type: keyed-list
    key: id
    values: [{id: a, text: Alpha}, {id: b, text: Beta}]
  chosen: {type: selection, host: model:items, keys: [b]}
  nodes:
    type: tree
    node_key: id
    parent_key: parent
    values: [{id: child, parent: root}, {id: root, parent: null}]
  rows:
    type: table
    key: id
    columns:
      - {key: id, name: Identifier, type: int, width: cells(4)}
      - {key: value, type: string, hidden: true}
    buffer: {capacity: 2, eviction: drop-oldest}
    values: [{id: 1, value: one}, {id: 2, value: two}, {id: 3, value: three}]
  checked: {type: validation, host: model:form}
  log:
    type: stream
    key: id
    buffer: {capacity: 3, eviction: summarize}
    values: [{id: 1}, {id: 2}, {id: 3}, {id: 4}]
views: {}
)");
    VirtualClock clock;
    Application application("com.example.demo", clock);
    std::unique_ptr<RuntimeModelGraph> graph =
        instantiate_model_graph(plan, application);

    EXPECT_EQ(graph->registry().size(), 8u);
    auto* count = dynamic_cast<data::ScalarModel*>(graph->find("count"));
    auto* form = dynamic_cast<data::ObjectModel*>(graph->find("form"));
    auto* items = dynamic_cast<data::KeyedListModel*>(graph->find("items"));
    auto* chosen =
        dynamic_cast<data::SelectionModel*>(graph->find("chosen"));
    auto* nodes = dynamic_cast<data::TreeModel*>(graph->find("nodes"));
    auto* rows = dynamic_cast<data::TableModel*>(graph->find("rows"));
    auto* checked =
        dynamic_cast<data::ValidationModel*>(graph->find("checked"));
    auto* log = dynamic_cast<data::StreamModel*>(graph->find("log"));
    ASSERT_NE(count, nullptr);
    ASSERT_NE(form, nullptr);
    ASSERT_NE(items, nullptr);
    ASSERT_NE(chosen, nullptr);
    ASSERT_NE(nodes, nullptr);
    ASSERT_NE(rows, nullptr);
    ASSERT_NE(checked, nullptr);
    ASSERT_NE(log, nullptr);

    EXPECT_EQ(count->value(), 7);
    ASSERT_NE(form->field("name"), nullptr);
    EXPECT_EQ(*form->field("name"), "Ada");
    EXPECT_EQ(items->size(), 2u);
    ASSERT_EQ(chosen->selected().size(), 1u);
    EXPECT_EQ(chosen->selected()[0], "b");
    EXPECT_TRUE(nodes->contains("root"));
    EXPECT_TRUE(nodes->contains("child"));
    EXPECT_EQ(*nodes->parent_of("child"), "root");
    ASSERT_EQ(rows->columns().size(), 2u);
    EXPECT_EQ(rows->columns()[0].header, "Identifier");
    EXPECT_EQ(rows->columns()[0].width_policy, "cells(4)");
    EXPECT_TRUE(rows->columns()[1].hidden);
    EXPECT_EQ(rows->row_count(), 2u);
    ASSERT_NE(rows->find_by_key(2), nullptr);
    ASSERT_NE(rows->find_by_key(3), nullptr);
    EXPECT_EQ(rows->buffer().dropped(), 1u);
    EXPECT_TRUE(checked->valid());
    EXPECT_EQ(log->size(), 3u);
    EXPECT_EQ(log->buffer().dropped(), 2u);
    EXPECT_EQ(log->buffer().summarized(), 2u);
    EXPECT_EQ(count->address(),
              "avui://app/com.example.demo/model/count");
}

TEST(ConfigModelRuntime, SuppliesTypedScalarDefaultsWithoutInventingNulls) {
    const ConstructionPlan plan = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
models:
  text: {type: scalar, value_type: string}
  integer: {type: scalar, value_type: int}
  number: {type: scalar, value_type: number}
  flag: {type: scalar, value_type: bool}
  object: {type: scalar, value_type: object}
  array: {type: scalar, value_type: array}
  anything: {type: scalar}
views: {}
)");
    VirtualClock clock;
    Application application("defaults", clock);
    auto graph = instantiate_model_graph(plan, application);
    EXPECT_EQ(dynamic_cast<data::ScalarModel*>(graph->find("text"))->value(),
              "");
    EXPECT_EQ(
        dynamic_cast<data::ScalarModel*>(graph->find("integer"))->value(), 0);
    EXPECT_EQ(dynamic_cast<data::ScalarModel*>(graph->find("number"))->value(),
              0.0);
    EXPECT_EQ(dynamic_cast<data::ScalarModel*>(graph->find("flag"))->value(),
              false);
    EXPECT_TRUE(
        dynamic_cast<data::ScalarModel*>(graph->find("object"))->value().is_object());
    EXPECT_TRUE(
        dynamic_cast<data::ScalarModel*>(graph->find("array"))->value().is_array());
    EXPECT_TRUE(dynamic_cast<data::ScalarModel*>(graph->find("anything"))
                    ->value()
                    .is_null());
}

TEST(ConfigModelRuntime, InjectsWholeCollectionModelsBeforeWidgetConstruction) {
    const ConstructionPlan plan = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
models:
  items:
    type: keyed-list
    key: slug
    values: [{slug: first, text: First}]
  rows:
    type: table
    key: id
    columns:
      - {key: id, name: Identifier, type: int}
      - {key: secret, type: string, hidden: true}
    values: [{id: 1, secret: hidden}]
views:
  main:
    children:
      - {type: list-view, id: list, model: model:items, row_key: slug}
      - {type: table, id: table, model: model:rows, row_key: id}
)");
    VirtualClock clock;
    Application application("injected", clock);
    auto graph = instantiate_model_graph(plan, application);
    WidgetRegistry registry = builtins();
    RuntimeWidgetServices services;
    services.models = &graph->registry();
    RuntimeWidgetForest forest =
        instantiate_widget_forest(plan, registry, services);

    auto* list = dynamic_cast<widgets::ListView*>(forest.find("list"));
    auto* table = dynamic_cast<widgets::Table*>(forest.find("table"));
    ASSERT_NE(list, nullptr);
    ASSERT_NE(table, nullptr);
    EXPECT_EQ(&list->model(), graph->find("items"));
    EXPECT_EQ(&table->model(), graph->find("rows"));
    EXPECT_EQ(list->model().size(), 1u);
    EXPECT_EQ(table->model().row_count(), 1u);
    ASSERT_EQ(table->columns().size(), 2u);
    EXPECT_EQ(table->columns()[0].header, "Identifier");
    EXPECT_TRUE(table->columns()[1].hidden);
}

TEST(ConfigModelRuntime, RejectsInapplicableOrUnrepresentableDeclarations) {
    VirtualClock clock;
    Application application("invalid-models", clock);
    const ConstructionPlan inapplicable = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
models: {value: {type: scalar, value: 1, buffer: {capacity: 3}}}
views: {}
)");
    try {
        (void)instantiate_model_graph(inapplicable, application);
        FAIL() << "expected a model construction failure";
    } catch (const ModelConstructionError& error) {
        EXPECT_EQ(error.model_id(), "value");
        EXPECT_EQ(error.object_path(),
                  "/declarations/models/value/buffer");
    }

    const ConstructionPlan wrong_host = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
models:
  value: {type: scalar, value: 1}
  selected: {type: selection, host: model:value}
views: {}
)");
    EXPECT_THROW(instantiate_model_graph(wrong_host, application),
                 ModelConstructionError);

    const ConstructionPlan no_columns = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
models: {rows: {type: table, key: id}}
views: {}
)");
    EXPECT_THROW(instantiate_model_graph(no_columns, application),
                 ModelConstructionError);
}

TEST(ConfigModelRuntime, VerifiesPlanOrderCoversDeclarationsExactlyOnce) {
    ConstructionPlan plan = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
models:
  first: {type: scalar, value: 1}
  second: {type: scalar, value: 2}
views: {}
)");
    plan.value["model_order"] = {"first", "first"};
    VirtualClock clock;
    Application application("bad-order", clock);
    EXPECT_THROW(instantiate_model_graph(plan, application),
                 ModelConstructionError);
}

} // namespace
} // namespace avui::config::test
