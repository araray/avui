// Off-terminal declarative construction planning tests (Table 8.8 stage 10).
#include <gtest/gtest.h>

#include <algorithm>
#include <atomic>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <system_error>

#ifndef _WIN32
#include <sys/stat.h>
#endif

#include <avui/config/validation.hpp>

namespace avui::config::test {
namespace {

std::size_t diagnostic_count(const ConstructionResult& result,
                             std::string_view code) {
    return static_cast<std::size_t>(std::count_if(
        result.source.diagnostics.begin(), result.source.diagnostics.end(),
        [code](const Diagnostic& diagnostic) {
            return diagnostic.code == code;
        }));
}

ConstructionResult construct(std::string_view source,
                             ConstructionPlanOptions options = {}) {
    SourceResult parsed = parse_app_source(source, "construction-test.yaml");
    if (!parsed.document.has_value()) {
        ConstructionResult result;
        result.source = std::move(parsed);
        return result;
    }
    ConstructionResult result = build_app_construction_plan(
        std::move(*parsed.document), std::move(options));
    result.source.diagnostics.insert(result.source.diagnostics.begin(),
                                     parsed.diagnostics.begin(),
                                     parsed.diagnostics.end());
    return result;
}

const nlohmann::json* planned_widget(const ConstructionResult& result,
                                     std::string_view id) {
    if (!result.plan.has_value()) {
        return nullptr;
    }
    const auto widgets = result.plan->value.find("widgets");
    if (widgets == result.plan->value.end() || !widgets->is_array()) {
        return nullptr;
    }
    const auto found = std::find_if(widgets->begin(), widgets->end(),
                                    [id](const nlohmann::json& widget) {
                                        return widget.value("id", "") == id;
                                    });
    return found == widgets->end() ? nullptr : &*found;
}

class TempConfig {
  public:
    explicit TempConfig(std::string_view source) {
        static std::atomic<std::uint64_t> counter{0};
        while (true) {
            directory_ = std::filesystem::temp_directory_path() /
                         ("avui-stage-ten-" + std::to_string(++counter));
            std::error_code error;
            if (std::filesystem::create_directory(directory_, error)) {
                break;
            }
            if (error &&
                error != std::make_error_code(std::errc::file_exists)) {
                throw std::filesystem::filesystem_error(
                    "cannot create temporary AVUI directory", directory_,
                    error);
            }
        }
        path_ = directory_ / "app.yaml";
        std::ofstream stream(path_, std::ios::binary | std::ios::trunc);
        stream.write(source.data(),
                     static_cast<std::streamsize>(source.size()));
        stream.close();
        if (!stream.good()) {
            throw std::runtime_error("cannot write temporary AVUI config");
        }
#ifndef _WIN32
        if (::chmod(path_.c_str(), 0600) != 0) {
            throw std::runtime_error(
                "cannot secure temporary AVUI config permissions");
        }
#endif
    }

    ~TempConfig() {
        std::error_code error;
        std::filesystem::remove_all(directory_, error);
    }

    const std::filesystem::path& path() const { return path_; }
    const std::filesystem::path& directory() const { return directory_; }

  private:
    std::filesystem::path directory_;
    std::filesystem::path path_;
};

TEST(ConfigConstruction, PlanIsDeterministicAndMaterializesEffectiveDefaults) {
    constexpr std::string_view source = R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
settings: {target_fps: 60}
x-plan: {keep: true}
persistence:
  fields:
    - {key: status.text, type: string, default: Ready, sensitivity: public}
  path: state/demo.snapshot.json
providers:
  base: {type: static, value: 1}
  other: {type: static, value: 2}
  combined:
    type: combined
    sources: [provider:other, provider:base]
models:
  host: {type: scalar}
  child: {type: selection, host: model:host}
bindings:
  - {id: show, source: model:child.value, target: widget:status.text}
views:
  main:
    children:
      - type: stack
        id: root
        children:
          - {type: label, id: status, text: Ready, x-note: retained}
          - {type: button, id: apply, text: Apply}
)";
    const ConstructionResult first = construct(source);
    const ConstructionResult second = construct(source);
    ASSERT_TRUE(first.ok());
    ASSERT_TRUE(second.ok());
    EXPECT_EQ(first.plan->value.dump(), second.plan->value.dump());

    const nlohmann::json& plan = first.plan->value;
    EXPECT_EQ(plan.at("provider_order"),
              nlohmann::json({"base", "other", "combined"}));
    EXPECT_EQ(plan.at("model_order"), nlohmann::json({"host", "child"}));
    EXPECT_EQ(plan.at("binding_order"), nlohmann::json({"show"}));
    EXPECT_EQ(plan.at("effective_settings").at("target_fps"), 60);
    EXPECT_EQ(plan.at("effective_settings").at("unknown_keys"), "error");
    EXPECT_EQ(plan.at("persistence").at("fields").at(0).at("key"),
              "status.text");
    EXPECT_EQ(plan.at("persistence").at("path"),
              "state/demo.snapshot.json");
    EXPECT_EQ(plan.at("views").at(0).at("focus_entry"), "apply");
    EXPECT_EQ(plan.at("declarations")
                  .at("providers")
                  .at("combined")
                  .at("sources")
                  .size(),
              2u);
    EXPECT_EQ(plan.at("declarations").at("bindings").at(0).at("source"),
              "model:child.value");
    EXPECT_TRUE(
        plan.at("declarations").at("extensions").at("x-plan").at("keep"));

    const nlohmann::json* status = planned_widget(first, "status");
    ASSERT_NE(status, nullptr);
    EXPECT_EQ(status->at("config").at("align"), "left");
    EXPECT_EQ(status->at("config").at("ellipsis"), "end");
    EXPECT_EQ(status->at("config").at("x-note"), "retained");
    EXPECT_EQ(status->at("parent"), "root");
    EXPECT_EQ(status->at("object_path"), "/views/main/children/0/children/0");
    EXPECT_EQ(status->at("source").at("file"), "construction-test.yaml");
    EXPECT_TRUE(status->at("source").at("import_chain").empty());
}

TEST(ConfigConstruction, WidgetSchemasPublishBindingAccessMetadata) {
    const DeclarativeCatalog catalog = core_declarative_catalog();
    const auto property =
        [&catalog](std::string_view type,
                   std::string_view name) -> const nlohmann::json& {
        return catalog.widget_config_schemas.at(std::string(type))
            .at("properties")
            .at(std::string(name));
    };
    EXPECT_EQ(property("label", "text").at("x-avui-binding"), "read-write");
    EXPECT_EQ(property("table", "columns").at("x-avui-binding"), "write");
    EXPECT_EQ(property("stack", "axis").at("x-avui-binding"), "write");
    EXPECT_EQ(property("flex", "items").at("x-avui-binding"), "write");
    EXPECT_EQ(property("frame", "title").at("x-avui-binding"),
              "read-write");
    EXPECT_EQ(property("grid", "placements").at("x-avui-binding"), "write");
    EXPECT_EQ(property("split", "weights").at("x-avui-binding"), "write");
    EXPECT_EQ(property("tabs", "active_index").at("x-avui-binding"),
              "read-write");
    EXPECT_FALSE(property("label", "id").contains("x-avui-binding"));
}

TEST(ConfigConstruction, StagedLayoutContainersMaterializeDefaults) {
    const ConstructionResult result = construct(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views:
  main:
    children:
      - type: flex
        id: row
        items: [{}]
        children: [{type: label, id: flex-child}]
      - type: grid
        id: cells
        placements: [{row: 0, column: 1}]
        children: [{type: label, id: grid-child}]
      - type: frame
        id: panel
        title: Status
        children: [{type: label, id: frame-child}]
      - type: tabs
        id: pages
        children:
          - {type: label, id: tab-first}
          - {type: label, id: tab-second}
      - type: split
        id: panes
        minima: [3, 4]
        children:
          - {type: label, id: split-first}
          - {type: label, id: split-second}
)");
    ASSERT_TRUE(result.ok());
    const nlohmann::json* flex = planned_widget(result, "row");
    const nlohmann::json* grid = planned_widget(result, "cells");
    const nlohmann::json* frame = planned_widget(result, "panel");
    const nlohmann::json* tabs = planned_widget(result, "pages");
    const nlohmann::json* split = planned_widget(result, "panes");
    ASSERT_NE(flex, nullptr);
    ASSERT_NE(grid, nullptr);
    ASSERT_NE(frame, nullptr);
    ASSERT_NE(tabs, nullptr);
    ASSERT_NE(split, nullptr);
    const nlohmann::json& flex_config = flex->at("config");
    EXPECT_EQ(flex_config.at("axis"), "horizontal");
    EXPECT_EQ(flex_config.at("justify"), "start");
    EXPECT_EQ(flex_config.at("align_items"), "stretch");
    EXPECT_EQ(flex_config.at("items").at(0),
              nlohmann::json({{"grow", 0},
                              {"shrink", 1},
                              {"align_self", "auto"}}));
    const nlohmann::json& grid_config = grid->at("config");
    EXPECT_TRUE(grid_config.at("rows").empty());
    EXPECT_TRUE(grid_config.at("columns").empty());
    EXPECT_EQ(grid_config.at("placements").at(0),
              nlohmann::json({{"row", 0},
                              {"column", 1},
                              {"row_span", 1},
                              {"column_span", 1}}));
    EXPECT_EQ(frame->at("config").at("title"), "Status");
    EXPECT_EQ(frame->at("config").at("footer"), "");
    EXPECT_EQ(frame->at("config").at("padding"), 0);
    EXPECT_EQ(tabs->at("config").at("active_index"), 0);
    EXPECT_EQ(split->at("config").at("axis"), "horizontal");
    EXPECT_TRUE(split->at("config").at("weights").empty());
    EXPECT_EQ(split->at("config").at("minima"), nlohmann::json({3, 4}));
}

TEST(ConfigConstruction, TabsActiveIndexMustSelectAChild) {
    const ConstructionResult result = construct(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views:
  main:
    children:
      - type: tabs
        id: pages
        active_index: 2
        children:
          - {type: label, id: first}
          - {type: label, id: second}
)");
    EXPECT_EQ(diagnostic_count(result, "AVC-PLAN-WIDGET-CONFIG"), 1u);
}

TEST(ConfigConstruction, FrameRequiresExactlyOneDeclarativeContentChild) {
    const ConstructionResult result = construct(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views:
  main:
    children:
      - {type: frame, id: empty}
      - type: frame
        id: crowded
        children:
          - {type: label, id: first}
          - {type: label, id: second}
)");
    EXPECT_EQ(diagnostic_count(result, "AVC-STRUCTURE-REQUIRED"), 1u);
    EXPECT_EQ(diagnostic_count(result, "AVC-STRUCTURE-RANGE"), 1u);
}

TEST(ConfigConstruction, SplitRequiresTwoChildrenAndBoundedPerChildVectors) {
    const ConstructionResult result = construct(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views:
  main:
    children:
      - type: split
        id: one
        children: [{type: label, id: only}]
      - type: split
        id: vectors
        weights: [1, 2, 3]
        minima: [1, 1]
        children:
          - {type: label, id: left}
          - {type: label, id: right}
)");
    EXPECT_EQ(diagnostic_count(result, "AVC-STRUCTURE-RANGE"), 1u);
    EXPECT_EQ(diagnostic_count(result, "AVC-PLAN-WIDGET-CONFIG"), 1u);
}

TEST(ConfigConstruction, WidgetSchemasRejectTyposEnumsAndRanges) {
    const ConstructionResult result = construct(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views:
  main:
    children:
      - {type: label, id: title, align: sideways, marquee_speed: 0, max_lenght: 3, x-note: kept}
)");
    EXPECT_EQ(diagnostic_count(result, "AVC-STRUCTURE-ENUM"), 1u);
    EXPECT_EQ(diagnostic_count(result, "AVC-STRUCTURE-RANGE"), 1u);
    EXPECT_EQ(diagnostic_count(result, "AVC-STRUCTURE-UNKNOWN"), 1u);
    const nlohmann::json* title = planned_widget(result, "title");
    ASSERT_NE(title, nullptr);
    EXPECT_EQ(title->at("config").at("x-note"), "kept");
}

TEST(ConfigConstruction, RegisteredWidgetTypesRequireConfigSchemas) {
    ConstructionPlanOptions options;
    options.catalog.widget_types.insert("custom-chart");
    const ConstructionResult result = construct(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views: {main: {children: [{type: custom-chart, id: chart}]}}
)",
                                                std::move(options));
    EXPECT_EQ(diagnostic_count(result, "AVC-PLAN-WIDGET-SCHEMA"), 1u);
}

TEST(ConfigConstruction, FocusTargetsMustBeFocusableAndStayInTheirView) {
    const ConstructionResult result = construct(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views:
  first:
    focus: later
    children: [{type: button, id: first-button}]
  second:
    focus: plain
    children:
      - {type: button, id: later}
      - {type: label, id: plain}
)");
    EXPECT_EQ(diagnostic_count(result, "AVC-PLAN-FOCUS"), 2u);
}

TEST(ConfigConstruction, ProviderAndModelDependencyCyclesAreRejected) {
    const ConstructionResult result = construct(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers:
  alpha: {type: combined, sources: [provider:beta]}
  beta: {type: combined, sources: [provider:alpha]}
models:
  left: {type: scalar, host: model:right}
  right: {type: scalar, host: model:left}
)");
    EXPECT_EQ(diagnostic_count(result, "AVC-PLAN-PROVIDER-CYCLE"), 1u);
    EXPECT_EQ(diagnostic_count(result, "AVC-PLAN-MODEL-CYCLE"), 1u);
}

TEST(ConfigConstruction, BindingEndpointsHonorRuntimeAccessAndDirection) {
    const ConstructionResult invalid = construct(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers: {source: {type: static, value: 1}}
models: {state: {type: scalar}}
bindings:
  - {id: provider-target, source: model:state, target: provider:source}
  - {id: common-field, source: widget:title.id, target: model:state}
  - {id: missing-field, source: model:state, target: widget:title.text.nested}
  - {id: reverse-provider, source: provider:source, target: widget:title.text, direction: two-way}
views: {main: {children: [{type: label, id: title}]}}
)");
    EXPECT_EQ(diagnostic_count(invalid, "AVC-PLAN-BINDING"), 4u);

    const ConstructionResult valid_to_source = construct(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
bindings:
  - {id: write-back, source: widget:layout.axis, target: widget:title.text, direction: one-way-to-source}
views:
  main:
    children:
      - {type: stack, id: layout}
      - {type: label, id: title}
)");
    EXPECT_EQ(diagnostic_count(valid_to_source, "AVC-PLAN-BINDING"), 0u);
}

TEST(ConfigConstruction, CrossBindingCyclesRejectDistinctBindingsOnly) {
    const ConstructionResult cycle = construct(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
bindings:
  - {id: forward, source: widget:first.text, target: widget:second.text}
  - {id: backward, source: widget:second.text, target: widget:first.text}
views:
  main:
    children:
      - {type: label, id: first}
      - {type: label, id: second}
)");
    EXPECT_EQ(diagnostic_count(cycle, "AVC-PLAN-BINDING-CYCLE"), 1u);

    const ConstructionResult two_way = construct(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
bindings:
  - {id: sync, source: widget:first.text, target: widget:second.text, direction: two-way}
views:
  main:
    children:
      - {type: label, id: first}
      - {type: label, id: second}
)");
    EXPECT_EQ(diagnostic_count(two_way, "AVC-PLAN-BINDING-CYCLE"), 0u);
}

TEST(ConfigConstruction, CrossFieldWidgetInvariantsAreChecked) {
    const ConstructionResult result = construct(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views:
  main:
    children:
      - {type: progress-bar, id: progress, min: 10, max: 5}
      - type: stack
        id: stack
        tracks: [auto, auto]
        children: [{type: label, id: only}]
)");
    EXPECT_EQ(diagnostic_count(result, "AVC-PLAN-WIDGET-CONFIG"), 2u);
}

TEST(ConfigConstruction, StructurallyMalformedNodesRemainSafeAndBounded) {
    ConstructionPlanOptions options;
    options.max_diagnostics = 1;
    const ConstructionResult result = construct(R"(
schema: avui.app/v1
application: broken
views:
  bad: 7
  main:
    children:
      - {type: label, id: title, align: nowhere, marquee_speed: 0}
)",
                                                std::move(options));
    ASSERT_TRUE(result.plan.has_value());
    EXPECT_LE(result.source.diagnostics.size(), 2u);
    EXPECT_EQ(result.plan->value.at("widgets").size(), 1u);
}

TEST(ConfigConstruction, FullLoaderRunsAllTenStagesWithOneProfileOverride) {
    TempConfig config(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views:
  main:
    children:
      - {type: label, id: title, text: Ready}
)");
    ConstructionPlanOptions construction;
    construction.profile_override = "dashboard";
    const ConstructionResult first = load_fully_validated_app(
        config.path(), {}, {}, {}, {}, {}, construction);
    const ConstructionResult second = load_fully_validated_app(
        config.path(), {}, {}, {}, {}, {}, construction);
    ASSERT_TRUE(first.ok());
    ASSERT_TRUE(second.ok());
    EXPECT_EQ(first.plan->value.at("application").at("profile"), "dashboard");
    EXPECT_EQ(first.plan->value.dump(), second.plan->value.dump());
}

TEST(ConfigConstruction, FullLoaderUsesOneCatalogSnapshotAcrossStages) {
    TempConfig config(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views: {main: {children: [{type: label, id: title}]}}
)");
    RegistryValidationOptions registry;
    registry.catalog.widget_config_schemas.erase("label");
    const ConstructionResult result =
        load_fully_validated_app(config.path(), {}, {}, std::move(registry));
    EXPECT_EQ(diagnostic_count(result, "AVC-PLAN-WIDGET-SCHEMA"), 1u);
}

TEST(ConfigConstruction, FullLoaderNeverExecutesDeclaredProviders) {
    TempConfig empty("");
    const std::filesystem::path marker = empty.directory() / "must-not-exist";
    const std::string source =
        "schema: avui.app/v1\n"
        "application: {name: Demo, id: com.example.demo, profile: trusted}\n"
        "providers:\n"
        "  inert: {type: command, argv: [/usr/bin/touch, " +
        marker.string() + "]}\n";
    TempConfig config(source);
    SecurityValidationOptions security;
    security.trust = TrustStance::Trusted;
    security.granted_capabilities.insert("process.execute");
    const ConstructionResult result = load_fully_validated_app(
        config.path(), {}, {}, {}, {}, std::move(security), {});
    EXPECT_TRUE(result.ok());
    EXPECT_FALSE(std::filesystem::exists(marker));
}

} // namespace
} // namespace avui::config::test
