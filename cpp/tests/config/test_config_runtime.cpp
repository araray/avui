// Live ConstructionPlan -> Widget forest tests (AVUI-CFG-027/028).
#include <gtest/gtest.h>

#include <algorithm>
#include <cstdint>
#include <set>
#include <string_view>
#include <vector>

#include <avui/config/runtime.hpp>
#include <avui/style/theme.hpp>
#include <avui/widgets/builtins.hpp>
#include <avui/widgets/canvas_widget.hpp>
#include <avui/widgets/containers.hpp>
#include <avui/widgets/dialog.hpp>
#include <avui/widgets/form_controls.hpp>
#include <avui/widgets/label.hpp>
#include <avui/widgets/progress_bar.hpp>
#include <avui/widgets/status_surfaces.hpp>
#include <avui/widgets/table.hpp>
#include <avui/widgets/text_area.hpp>

namespace avui::config::test {
namespace {

ConstructionPlan plan_from(std::string_view source) {
    SourceResult parsed = parse_app_source(source, "runtime-test.yaml");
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

bool has_config_tag(const Widget& widget, std::string_view text) {
    return std::any_of(
        widget.tag_assignments().begin(), widget.tag_assignments().end(),
        [text](const tags::TagAssignment& assignment) {
            return assignment.tag.text() == text &&
                   assignment.provenance == tags::Provenance::Config;
        });
}

class DeclarativeProbe final : public Widget {
  public:
    explicit DeclarativeProbe(WidgetConfig config)
        : Widget(std::move(config)),
          max_points_(&properties(), "max_points", [] {
              PropertyDeclaration<std::int64_t> declaration;
              declaration.initial = 2;
              declaration.config_eligible = true;
              return declaration;
          }()) {}

    std::int64_t max_points() const noexcept { return max_points_.get(); }

  private:
    Property<std::int64_t> max_points_;
};

nlohmann::json probe_schema() {
    return {
        {"$id", "avui.widget/sparkline.config/v1"},
        {"type", "object"},
        {"required", {"type", "id"}},
        {"additionalProperties", false},
        {"properties",
         {{"type", {{"const", "sparkline"}}},
          {"id", {{"type", "string"}}},
          {"max_points",
           {{"type", "integer"},
            {"minimum", 2},
            {"maximum", 1024},
            {"default", 64}}}}},
    };
}

TEST(ConfigRuntime, BuildsOwnedPreorderForestAndAppliesLiveProperties) {
    const ConstructionPlan plan = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views:
  main:
    children:
      - type: stack
        id: layout
        axis: horizontal
        gap: 2
        cross_fill: false
        tracks: [cells(8), "*"]
        tags: [User.Panel]
        classes: [metrics]
        children:
          - {type: label, id: status, text: Ready, align: right, selectable: true, x-note: retained}
          - {type: button, id: apply, text: Apply, variant: primary}
)");
    WidgetRegistry registry = builtins();
    RuntimeWidgetForest forest = instantiate_widget_forest(plan, registry);

    ASSERT_EQ(forest.views().size(), 1u);
    ASSERT_EQ(forest.views()[0].roots.size(), 1u);
    EXPECT_EQ(forest.widget_count(), 3u);
    EXPECT_EQ(forest.views()[0].focus_entry, "status");

    auto* layout = dynamic_cast<widgets::Stack*>(forest.find("layout"));
    auto* status = dynamic_cast<widgets::Label*>(forest.find("status"));
    ASSERT_NE(layout, nullptr);
    ASSERT_NE(status, nullptr);
    ASSERT_NE(forest.find("apply"), nullptr);
    EXPECT_EQ(layout->axis(), layout::Axis::Horizontal);
    EXPECT_EQ(layout->gap(), 2);
    EXPECT_FALSE(layout->cross_fill());
    EXPECT_EQ(layout->child_count(), 2u);
    EXPECT_EQ(layout->child_widget(0), status);
    EXPECT_EQ(status->parent_widget(), layout);
    EXPECT_EQ(status->text_property().get(), "Ready");
    EXPECT_EQ(status->properties().config_values().at("align"), "right");
    EXPECT_TRUE(status->focusable());
    EXPECT_TRUE(has_config_tag(*layout, "user.panel"));
    EXPECT_TRUE(has_config_tag(*layout, "metrics"));
    EXPECT_EQ(layout->id_provenance(), tags::Provenance::Config);
    EXPECT_EQ(layout->source_location(), "runtime-test.yaml:7:9");
}

TEST(ConfigRuntime, RegisteredCustomWidgetValidatesPlansAndConstructs) {
    WidgetRegistry registry;
    std::size_t factory_calls = 0;
    WidgetRegistration registration;
    registration.name = "sparkline";
    registration.type_name = "Sparkline";
    registration.config_schema = "avui.widget/sparkline.config/v1";
    registration.config_schema_document = probe_schema();
    registration.state_version = 1;
    registration.capabilities = {{"unicode", "preferred"},
                                 {"unicode_fallback", "ascii"}};
    registration.focusable = true;
    registration.origin = "app:test";
    registration.configured_factory = [&factory_calls](WidgetConfig config) {
        ++factory_calls;
        return std::make_unique<DeclarativeProbe>(std::move(config));
    };
    ASSERT_TRUE(registry.add(std::move(registration)).ok);

    const DeclarativeCatalog catalog = declarative_catalog(registry);
    EXPECT_EQ(catalog.widget_types, (std::set<std::string>{"sparkline"}));
    EXPECT_TRUE(catalog.focusable_widget_types.count("sparkline"));
    EXPECT_TRUE(catalog.profile_independent_widget_types.count("sparkline"));
    EXPECT_EQ(factory_calls, 0u);

    constexpr std::string_view source = R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views:
  main:
    focus: chart
    children: [{type: sparkline, id: chart}]
)";
    SourceResult parsed = parse_app_source(source, "custom-widget.yaml");
    ASSERT_TRUE(parsed.document.has_value());
    RegistryValidationOptions registry_options;
    registry_options.catalog = catalog;
    SourceResult validated = validate_app_registry(std::move(*parsed.document),
                                                   std::move(registry_options));
    EXPECT_TRUE(validated.ok());
    EXPECT_EQ(factory_calls, 0u);

    parsed = parse_app_source(source, "custom-widget.yaml");
    ASSERT_TRUE(parsed.document.has_value());
    ConstructionPlanOptions plan_options;
    plan_options.catalog = catalog;
    ConstructionResult built = build_app_construction_plan(
        std::move(*parsed.document), std::move(plan_options));
    ASSERT_TRUE(built.ok());
    ASSERT_TRUE(built.plan.has_value());
    EXPECT_EQ(factory_calls, 0u);
    ASSERT_EQ(built.plan->value.at("widgets").size(), 1u);
    EXPECT_TRUE(built.plan->value.at("widgets")[0].at("focusable"));
    EXPECT_EQ(built.plan->value.at("widgets")[0].at("config").at("max_points"),
              64);

    RuntimeWidgetForest forest =
        instantiate_widget_forest(*built.plan, registry);
    EXPECT_EQ(factory_calls, 1u);
    auto* probe = dynamic_cast<DeclarativeProbe*>(forest.find("chart"));
    ASSERT_NE(probe, nullptr);
    EXPECT_EQ(probe->max_points(), 64);
    EXPECT_TRUE(probe->focusable());

    parsed = parse_app_source(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views: {main: {children: [{type: sparkline, id: chart, max_points: 1}]}}
)",
                              "custom-widget-invalid.yaml");
    ASSERT_TRUE(parsed.document.has_value());
    plan_options.catalog = catalog;
    built = build_app_construction_plan(std::move(*parsed.document),
                                        std::move(plan_options));
    EXPECT_EQ(std::count_if(built.source.diagnostics.begin(),
                            built.source.diagnostics.end(),
                            [](const Diagnostic& item) {
                                return item.code == "AVC-STRUCTURE-RANGE";
                            }),
              1);
    EXPECT_EQ(factory_calls, 1u);
}

TEST(ConfigRuntime, ProgressAssignmentHandlesValidDisjointRangeAtomically) {
    const ConstructionPlan plan = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views:
  main:
    children:
      - {type: progress-bar, id: progress, min: 200, max: 300, value: 250, clamp_policy: error}
)");
    WidgetRegistry registry = builtins();
    RuntimeWidgetForest forest = instantiate_widget_forest(plan, registry);
    auto* progress =
        dynamic_cast<widgets::ProgressBar*>(forest.find("progress"));
    ASSERT_NE(progress, nullptr);
    EXPECT_DOUBLE_EQ(progress->min_property().get(), 200.0);
    EXPECT_DOUBLE_EQ(progress->max_property().get(), 300.0);
    EXPECT_DOUBLE_EQ(progress->value_property().get(), 250.0);
    EXPECT_EQ(progress->clamp_policy_property().get(), "error");
}

TEST(ConfigRuntime, ConstructsStagedFormControlsThroughLiveProperties) {
    const ConstructionPlan plan = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
views:
  main:
    children:
      - {type: checkbox, id: agree, checked: true, label: Agree, invalid: true}
      - type: radio-group
        id: mode
        label: Mode
        options:
          - {value: safe, label: Safe}
          - {value: fast, label: Fast, disabled: true}
        value: safe
      - {type: toggle, id: power, checked: true, label: Power, disabled: true}
)");
    WidgetRegistry registry = builtins();
    RuntimeWidgetForest forest = instantiate_widget_forest(plan, registry);

    auto* checkbox = dynamic_cast<widgets::Checkbox*>(forest.find("agree"));
    auto* radio = dynamic_cast<widgets::RadioGroup*>(forest.find("mode"));
    auto* toggle = dynamic_cast<widgets::Toggle*>(forest.find("power"));
    ASSERT_NE(checkbox, nullptr);
    ASSERT_NE(radio, nullptr);
    ASSERT_NE(toggle, nullptr);
    EXPECT_TRUE(checkbox->checked());
    EXPECT_TRUE(checkbox->invalid());
    EXPECT_EQ(checkbox->label(), "Agree");
    EXPECT_EQ(radio->value(), "safe");
    ASSERT_EQ(radio->radio_options().size(), 2u);
    EXPECT_TRUE(radio->radio_options()[1].disabled);
    EXPECT_TRUE(toggle->checked());
    EXPECT_EQ(toggle->enablement(), Enablement::DISABLED);
}

TEST(ConfigRuntime, ConstructsStatusAndNotificationSurfacesFromDashboard) {
    const ConstructionPlan plan = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: dashboard}
views:
  main:
    children:
      - type: status-bar
        id: status
        fields:
          - {id: mode, text: Ready, width: 12, align: right}
          - {id: feed, text: cached, width: flex, state: stale}
      - type: notification-center
        id: notices
        max_visible: 4
        duration: 2.5
        position: bottom-left
        muted_severities: [info]
        severity_styles: {warning: custom-warning}
)");
    WidgetRegistry registry = builtins();
    RuntimeWidgetForest forest = instantiate_widget_forest(plan, registry);

    auto* status = dynamic_cast<widgets::StatusBar*>(forest.find("status"));
    auto* notices =
        dynamic_cast<widgets::NotificationCenter*>(forest.find("notices"));
    ASSERT_NE(status, nullptr);
    ASSERT_NE(notices, nullptr);
    ASSERT_EQ(status->field_specs().size(), 2u);
    EXPECT_EQ(status->field_specs()[0].width, 12);
    EXPECT_EQ(status->field_specs()[1].state, PresentationState::Stale);
    EXPECT_EQ(notices->max_visible(), 4);
    EXPECT_DOUBLE_EQ(notices->duration_seconds(), 2.5);
    EXPECT_EQ(notices->position(), "bottom-left");
    EXPECT_EQ(notices->muted_severities(), nlohmann::json::array({"info"}));
    EXPECT_EQ(notices->severity_styles().at("warning"), "custom-warning");
    EXPECT_EQ(notices->severity_styles().at("critical"),
              "notification-critical");
    EXPECT_FALSE(status->focusable());
    EXPECT_FALSE(notices->focusable());
}

TEST(ConfigRuntime, ConstructsCanvasWithRegisteredRendererNameOnly) {
    const ConstructionPlan plan = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: dashboard}
views:
  main:
    children:
      - {type: canvas, id: chart, renderer: request-rate}
)");
    WidgetRegistry registry = builtins();
    RuntimeWidgetForest forest = instantiate_widget_forest(plan, registry);

    auto* canvas = dynamic_cast<widgets::CanvasWidget*>(forest.find("chart"));
    ASSERT_NE(canvas, nullptr);
    EXPECT_EQ(canvas->renderer(), "request-rate");
    EXPECT_FALSE(canvas->focusable());
    EXPECT_EQ(canvas->properties().property_names(),
              (std::vector<std::string>{"animated_loading", "renderer",
                                         "series", "spinner"}));
}

TEST(ConfigRuntime, ConstructsDialogBodySubtreeThroughItsNamedRelation) {
    const ConstructionPlan plan = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
views:
  main:
    children:
      - type: stack
        id: root
        children:
          - {type: button, id: launch, text: Launch}
          - type: dialog
            id: confirm
            title: Confirm action
            modal: true
            dismiss_policy: dismiss
            actions:
              - {label: Cancel, role: cancel}
              - {label: Continue, role: default, variant: primary}
            body: {type: label, id: prompt, text: "Continue now?"}
)");
    WidgetRegistry registry = builtins();
    RuntimeWidgetForest forest = instantiate_widget_forest(plan, registry);

    auto* dialog = dynamic_cast<widgets::Dialog*>(forest.find("confirm"));
    auto* prompt = dynamic_cast<widgets::Label*>(forest.find("prompt"));
    ASSERT_NE(dialog, nullptr);
    ASSERT_NE(prompt, nullptr);
    EXPECT_EQ(forest.widget_count(), 4u);
    EXPECT_EQ(dialog->body_widget(), prompt);
    EXPECT_EQ(prompt->parent_widget(), dialog);
    EXPECT_EQ(dialog->title(), "Confirm action");
    EXPECT_TRUE(dialog->modal());
    EXPECT_EQ(dialog->dismiss_policy(), "dismiss");
    ASSERT_EQ(dialog->action_specs().size(), 2u);
    EXPECT_EQ(dialog->action_specs()[1].role,
              widgets::DialogActionRole::Default);
    EXPECT_EQ(prompt->text_property().get(), "Continue now?");
}

TEST(ConfigRuntime, AppliesExplicitHighlightTableAndScrollAdapters) {
    const ConstructionPlan plan = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views:
  main:
    children:
      - type: text-area
        id: editor
        highlight:
          - {name: warning, needle: WARN, case_sensitive: false}
      - type: table
        id: rows
        columns:
          - {key: name, header: Name, width: cells(12), min_width: 3}
        conditional_styles:
          - {column: name, op: contains, value: porto, style: {fg: {n: 3}}}
          - {column: name, op: isnull, style: {attrs: [bold]}}
        sort:
          - {column: name, direction: desc, nulls: first}
      - {type: scroll-view, id: viewport, scroll_x: true, scroll_y: false, offset_x: 4, offset_y: 0}
)");
    WidgetRegistry registry = builtins();
    const std::map<std::string, nlohmann::json> builder_persistence{
        {"rows", {{"columns", {{"name", 17}}}}}};
    RuntimeWidgetForest forest = instantiate_widget_forest(
        plan, registry, {nullptr, &builder_persistence});

    auto* editor = dynamic_cast<widgets::TextArea*>(forest.find("editor"));
    auto* table = dynamic_cast<widgets::Table*>(forest.find("rows"));
    auto* scroll = dynamic_cast<widgets::ScrollView*>(forest.find("viewport"));
    ASSERT_NE(editor, nullptr);
    ASSERT_NE(table, nullptr);
    ASSERT_NE(scroll, nullptr);
    ASSERT_EQ(editor->highlights().size(), 1u);
    EXPECT_EQ(editor->highlights()[0].name, "warning");
    EXPECT_FALSE(editor->highlights()[0].case_sensitive);
    ASSERT_EQ(table->columns().size(), 1u);
    EXPECT_EQ(table->columns()[0].key, "name");
    EXPECT_EQ(table->columns()[0].width, layout::Length::cells(12));
    EXPECT_EQ(table->inspect()["table"]["conditional_style_rules"], 2);
    EXPECT_EQ(table->capture_persistence_field("columns"),
              nlohmann::json({{"name", 17}}));
    ASSERT_EQ(table->sorting().size(), 1u);
    EXPECT_EQ(table->sorting()[0].direction, widgets::TableSortDirection::Desc);
    EXPECT_EQ(table->sorting()[0].nulls, widgets::TableNulls::First);
    EXPECT_TRUE(scroll->scroll_x());
    EXPECT_FALSE(scroll->scroll_y());
}

TEST(ConfigRuntime, ConstructsDeclarativeStagedLayoutContainers) {
    const ConstructionPlan plan = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views:
  main:
    children:
      - type: flex
        id: toolbar
        axis: vertical
        gap: 2
        justify: space-between
        align_items: center
        items:
          - {grow: 2, shrink: 3, align_self: end}
        children:
          - {type: label, id: flex-child, text: Flex}
      - type: grid
        id: matrix
        rows: [cells(1), "*"]
        columns: [cells(3), fill]
        row_gap: 1
        column_gap: 2
        placements:
          - {row: 0, column: 0, column_span: 2}
        children:
          - {type: label, id: grid-child, text: Grid}
      - type: frame
        id: panel
        title: Header
        footer: Footer
        padding: 2
        children:
          - {type: label, id: frame-child, text: Frame}
      - type: tabs
        id: pages
        active_index: 1
        children:
          - {type: label, id: tab-first, text: First}
          - {type: label, id: tab-second, text: Second}
      - type: split
        id: panes
        axis: vertical
        weights: [2, 1]
        minima: [3, 4]
        children:
          - {type: label, id: split-first, text: First}
          - {type: label, id: split-second, text: Second}
)");
    WidgetRegistry registry = builtins();
    RuntimeWidgetForest forest = instantiate_widget_forest(plan, registry);

    auto* flex = dynamic_cast<widgets::Flex*>(forest.find("toolbar"));
    auto* grid = dynamic_cast<widgets::Grid*>(forest.find("matrix"));
    auto* frame = dynamic_cast<widgets::Frame*>(forest.find("panel"));
    auto* tabs = dynamic_cast<widgets::Tabs*>(forest.find("pages"));
    auto* split = dynamic_cast<widgets::SplitPane*>(forest.find("panes"));
    ASSERT_NE(flex, nullptr);
    ASSERT_NE(grid, nullptr);
    ASSERT_NE(frame, nullptr);
    ASSERT_NE(tabs, nullptr);
    ASSERT_NE(split, nullptr);
    EXPECT_EQ(flex->axis(), layout::Axis::Vertical);
    EXPECT_EQ(flex->gap(), 2);
    EXPECT_EQ(flex->justify(), layout::FlexJustify::SpaceBetween);
    EXPECT_EQ(flex->align_items(), layout::FlexAlign::Center);
    ASSERT_EQ(flex->items().size(), 1u);
    EXPECT_EQ(flex->items()[0],
              (layout::FlexItem{2, 3, layout::FlexAlign::End}));
    EXPECT_EQ(flex->child_count(), 1u);

    EXPECT_EQ(grid->rows(),
              (std::vector<layout::Length>{layout::Length::cells(1),
                                           layout::Length::fr(1)}));
    EXPECT_EQ(grid->columns(),
              (std::vector<layout::Length>{layout::Length::cells(3),
                                           layout::Length::fill()}));
    EXPECT_EQ(grid->row_gap(), 1);
    EXPECT_EQ(grid->column_gap(), 2);
    ASSERT_EQ(grid->placements().size(), 1u);
    EXPECT_EQ(grid->placements()[0], (layout::GridPlacement{0, 0, 1, 2}));
    EXPECT_EQ(grid->child_count(), 1u);

    EXPECT_EQ(frame->title(), "Header");
    EXPECT_EQ(frame->footer(), "Footer");
    EXPECT_EQ(frame->padding(), 2);
    EXPECT_EQ(frame->box_model().border, layout::EdgeSizes::uniform(1));
    EXPECT_EQ(frame->box_model().padding, layout::EdgeSizes::uniform(2));
    EXPECT_EQ(frame->child_count(), 1u);

    EXPECT_EQ(tabs->active_index(), 1u);
    ASSERT_EQ(tabs->child_count(), 2u);
    EXPECT_EQ(tabs->child_widget(0)->visibility(), Visibility::HIDDEN);
    EXPECT_EQ(tabs->child_widget(1)->visibility(), Visibility::VISIBLE);
    EXPECT_EQ(split->axis(), layout::Axis::Vertical);
    EXPECT_EQ(split->weights(), (std::vector<std::int32_t>{2, 1}));
    EXPECT_EQ(split->minima(), (std::vector<std::int32_t>{3, 4}));
    EXPECT_EQ(split->child_count(), 2u);
}

TEST(ConfigRuntime, AppliesLocalStyleScopedThemeAndIntrinsicConstraints) {
    WidgetRegistry registry = builtins();
    auto plan = plan_from(R"yaml(
schema: avui.app/v1
application: {name: Style, id: com.example.avui, profile: trusted}
themes:
  - name: custom
    styles: {defaults: {bg: {n: 5}}}
views:
  main:
    children:
      - type: label
        id: title
        text: Trama
        style: {fg: {n: 2}, attrs: [bold]}
        constraints: {width: "cells(15)", min_height: 1}
        theme: theme:custom
)yaml");
    auto forest = instantiate_widget_forest(plan, registry);
    auto* title = forest.find("title");
    ASSERT_NE(title, nullptr);
    EXPECT_EQ(title->measure(Size{80, 8}).width, 15);
    ASSERT_NE(title->instance_style(), nullptr);
    ASSERT_NE(title->theme_scope(), nullptr);
    EXPECT_EQ(title->theme_scope()->name, "custom");
    auto& limits = plan.value["widgets"][0]["config"]["constraints"];
    limits["max_width"] = 3;
    EXPECT_THROW(instantiate_widget_forest(plan, registry), RuntimeConstructionError);
    limits = {{"min_height", "fill"}};
    EXPECT_THROW(instantiate_widget_forest(plan, registry), RuntimeConstructionError);
}

TEST(ConfigRuntime, RejectsEveryConfigMemberWithoutALiveAdapter) {
    WidgetRegistry registry = builtins();
    const ConstructionPlan style = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views: {main: {children: [{type: label, id: title, style: {fg: red}}]}}
)");
    try {
        (void)instantiate_widget_forest(style, registry);
        FAIL() << "expected a runtime construction failure";
    } catch (const RuntimeConstructionError& error) {
        EXPECT_EQ(error.widget_id(), "title");
        EXPECT_EQ(error.object_path(), "/views/main/children/0/style");
    }

    const ConstructionPlan model = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
models: {rows: {type: table, key: id}}
views: {main: {children: [{type: table, id: table, model: model:rows}]}}
)");
    try {
        (void)instantiate_widget_forest(model, registry);
        FAIL() << "expected a runtime construction failure";
    } catch (const RuntimeConstructionError& error) {
        EXPECT_EQ(error.widget_id(), "table");
        EXPECT_EQ(error.object_path(), "/views/main/children/0/model");
    }
}

TEST(ConfigRuntime, RequiresAConfigAwareFactoryAndPreorderParent) {
    WidgetRegistry registry;
    WidgetRegistration legacy;
    legacy.name = "legacy";
    legacy.type_name = "Legacy";
    legacy.config_schema = "avui.widget/legacy.config/v1";
    legacy.origin = "test";
    legacy.factory = [] {
        WidgetConfig config;
        config.id = "ignored";
        return std::make_unique<Widget>(std::move(config));
    };
    ASSERT_TRUE(registry.add(std::move(legacy)).ok);

    ConstructionPlan legacy_plan{{
        {"views", {{{"id", "main"}, {"focus_entry", nullptr}}}},
        {"widgets",
         {{{"id", "value"},
           {"type", "legacy"},
           {"view", "main"},
           {"parent", nullptr},
           {"relation", "root:0"},
           {"focusable", false},
           {"config", {{"type", "legacy"}, {"id", "value"}}},
           {"object_path", "/views/main/children/0"},
           {"source", {{"file", "manual"}, {"line", 1}, {"column", 1}}}}}},
    }};
    EXPECT_THROW(instantiate_widget_forest(legacy_plan, registry),
                 RuntimeConstructionError);

    registry = builtins();
    ConstructionPlan child_first{{
        {"views", {{{"id", "main"}, {"focus_entry", nullptr}}}},
        {"widgets",
         {{{"id", "child"},
           {"type", "label"},
           {"view", "main"},
           {"parent", "parent"},
           {"relation", "child:0"},
           {"focusable", false},
           {"config", {{"type", "label"}, {"id", "child"}}},
           {"object_path", "/child"},
           {"source", nlohmann::json::object()}},
          {{"id", "parent"},
           {"type", "stack"},
           {"view", "main"},
           {"parent", nullptr},
           {"relation", "root:0"},
           {"focusable", false},
           {"config",
            {{"type", "stack"},
             {"id", "parent"},
             {"axis", "vertical"},
             {"gap", 0},
             {"cross_fill", true},
             {"tracks", nlohmann::json::array()}}},
           {"object_path", "/parent"},
           {"source", nlohmann::json::object()}}}},
    }};
    EXPECT_THROW(instantiate_widget_forest(child_first, registry),
                 RuntimeConstructionError);
}

} // namespace
} // namespace avui::config::test
