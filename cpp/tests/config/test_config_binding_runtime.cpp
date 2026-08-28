// Declarative binding-graph construction tests (AVUI-CFG-027/028,
// AVUI-DAT-032/033/034/037).
#include <gtest/gtest.h>

#include <string_view>

#include <avui/config/binding_runtime.hpp>
#include <avui/config/model_runtime.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/widgets/builtins.hpp>
#include <avui/widgets/label.hpp>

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

TEST(ConfigBindingRuntime, GenericPropertyObservationSupportsTwoWayFlow) {
    LiveConfig live(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
models:
  message: {type: scalar, value_type: string, value: Initial}
bindings:
  - id: edit
    source: model:message
    target: widget:title.text
    direction: two-way
views:
  main:
    children:
      - {type: label, id: title, text: Waiting}
)");
    auto* label = dynamic_cast<widgets::Label*>(live.forest.find("title"));
    auto* message =
        dynamic_cast<data::ScalarModel*>(live.models->find("message"));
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

} // namespace
} // namespace avui::config::test
