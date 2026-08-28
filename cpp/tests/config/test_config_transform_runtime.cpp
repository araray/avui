// Declarative named-transform graph tests (AVUI-CFG-027/028,
// AVUI-DAT-035/036).
#include <gtest/gtest.h>

#include <string_view>

#include <avui/config/binding_runtime.hpp>
#include <avui/config/model_runtime.hpp>
#include <avui/config/runtime.hpp>
#include <avui/config/transform_runtime.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/widgets/builtins.hpp>
#include <avui/widgets/progress_bar.hpp>

namespace avui::config::test {
namespace {

ConstructionPlan plan_from(std::string_view source) {
    SourceResult parsed =
        parse_app_source(source, "transform-runtime-test.yaml");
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

TEST(ConfigTransformRuntime, CompilesNamedExpressionsIntoSharedRegistry) {
    const ConstructionPlan plan = plan_from(R"yaml(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
transforms:
  floor.ten: "max(value, 10)"
  positive: "value > 0"
models:
  count: {type: scalar, value_type: int, value: 3}
bindings:
  - id: show
    source: model:count
    target: widget:progress.value
    transform: [floor.ten]
views:
  main:
    children: [{type: progress-bar, id: progress}]
)yaml");
    auto transforms = instantiate_transform_graph(plan);
    EXPECT_EQ(transforms->transform_order(),
              (std::vector<std::string>{"floor.ten", "positive"}));
    ASSERT_TRUE(transforms->registry()->contains("floor.ten"));
    ASSERT_TRUE(transforms->registry()->contains("positive"));
    EXPECT_TRUE(transforms->registry()->contains("round"));
    const data::TransformResult positive =
        transforms->registry()->apply("positive", 2);
    ASSERT_TRUE(positive.ok) << positive.error;
    EXPECT_EQ(positive.value, true);

    VirtualClock clock;
    Application application("transform-runtime", clock);
    auto models = instantiate_model_graph(plan, application);
    WidgetRegistry registry = builtins();
    RuntimeWidgetForest forest = instantiate_widget_forest(plan, registry);
    auto bindings = instantiate_binding_graph(
        plan, application, models->registry(), forest, nullptr,
        transforms->registry());
    application.drain(4096);
    auto* progress =
        dynamic_cast<widgets::ProgressBar*>(forest.find("progress"));
    ASSERT_NE(progress, nullptr);
    EXPECT_EQ(progress->value(), 10.0);
    EXPECT_EQ(bindings->engine().lookup("show")->counters().errors, 0u);
}

TEST(ConfigTransformRuntime, RejectsBuiltinShadowAndMalformedPlanExpression) {
    ConstructionPlan plan = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views: {}
)");
    plan.value["declarations"]["transforms"] = {{"round", "value"}};
    try {
        (void)instantiate_transform_graph(plan);
        FAIL() << "expected a built-in shadow failure";
    } catch (const TransformConstructionError& error) {
        EXPECT_EQ(error.transform_id(), "round");
        EXPECT_EQ(error.object_path(), "/declarations/transforms/round");
    }

    plan.value["declarations"]["transforms"] = {{"broken", "value +"}};
    EXPECT_THROW(instantiate_transform_graph(plan),
                 TransformConstructionError);
}

} // namespace
} // namespace avui::config::test
