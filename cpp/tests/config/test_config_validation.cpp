// Registry/reference validation tests (Table 8.8 stages 6-7).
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

#include <avui/config/validation.hpp>
#include <avui/data/providers.hpp>
#include <avui/data/registry.hpp>
#include <avui/widgets/builtins.hpp>

namespace avui::config::test {
namespace {

SourceResult parse_document(std::string_view source) {
    return parse_app_source(source, "registry-test.yaml");
}

std::size_t diagnostic_count(const SourceResult& result,
                             std::string_view code) {
    return static_cast<std::size_t>(
        std::count_if(result.diagnostics.begin(), result.diagnostics.end(),
                      [code](const Diagnostic& diagnostic) {
                          return diagnostic.code == code;
                      }));
}

const Diagnostic* diagnostic(const SourceResult& result,
                             std::string_view code) {
    const auto found =
        std::find_if(result.diagnostics.begin(), result.diagnostics.end(),
                     [code](const Diagnostic& diagnostic) {
                         return diagnostic.code == code;
                     });
    return found == result.diagnostics.end() ? nullptr : &*found;
}

SourceResult registry_validate(std::string_view source,
                               RegistryValidationOptions options = {}) {
    SourceResult parsed = parse_document(source);
    if (!parsed.document.has_value()) {
        return parsed;
    }
    return validate_app_registry(std::move(*parsed.document),
                                 std::move(options));
}

SourceResult reference_validate(std::string_view source,
                                RegistryValidationOptions options = {}) {
    SourceResult parsed = parse_document(source);
    if (!parsed.document.has_value()) {
        return parsed;
    }
    return validate_app_references(std::move(*parsed.document),
                                   std::move(options));
}

class TempConfig {
  public:
    explicit TempConfig(std::string_view source) {
        static std::atomic<std::uint64_t> counter{0};
        while (true) {
            directory_ = std::filesystem::temp_directory_path() /
                         ("avui-stage-seven-" + std::to_string(++counter));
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
    }

    ~TempConfig() {
        std::error_code error;
        std::filesystem::remove_all(directory_, error);
    }

    const std::filesystem::path& path() const { return path_; }

  private:
    std::filesystem::path directory_;
    std::filesystem::path path_;
};

TEST(ConfigValidation, CoreCatalogIsDerivedFromImplementedTypedRegistries) {
    const DeclarativeCatalog catalog = core_declarative_catalog();
    EXPECT_TRUE(catalog.widget_types.count("label"));
    EXPECT_TRUE(catalog.widget_types.count("table"));
    EXPECT_TRUE(catalog.widget_types.count("checkbox"));
    EXPECT_TRUE(catalog.widget_types.count("canvas"));
    EXPECT_TRUE(catalog.widget_types.count("tree-view"));
    EXPECT_TRUE(catalog.widget_types.count("command-palette"));
    EXPECT_TRUE(catalog.widget_types.count("dialog"));
    EXPECT_TRUE(catalog.widget_types.count("notification-center"));
    EXPECT_TRUE(catalog.widget_types.count("status-bar"));
    EXPECT_TRUE(catalog.widget_types.count("menu"));
    EXPECT_TRUE(catalog.widget_types.count("select"));
    EXPECT_TRUE(catalog.widget_types.count("agent-transcript"));
    EXPECT_TRUE(catalog.widget_types.count("agent-tool-inspector"));
    EXPECT_TRUE(catalog.widget_types.count("agent-composer"));
    EXPECT_TRUE(catalog.widget_types.count("agent-diff-view"));
    EXPECT_TRUE(catalog.widget_types.count("agent-graph"));
    EXPECT_TRUE(catalog.provider_types.count("command-stream"));
    EXPECT_FALSE(catalog.provider_types.count("http"));
    EXPECT_FALSE(catalog.provider_types.count("stream-socket"));
    EXPECT_TRUE(catalog.model_types.count("selection"));
    EXPECT_TRUE(catalog.parser_types.count("jsonl"));
    EXPECT_TRUE(catalog.transform_types.count("clamp"));
    EXPECT_TRUE(catalog.command_names.count("table.sort"));
    EXPECT_TRUE(catalog.command_names.count("app.interrupt"));
    EXPECT_TRUE(
        catalog.command_names.count("app.force_quit_confirmation"));
    EXPECT_TRUE(catalog.command_names.count("app.suspend"));
    EXPECT_TRUE(catalog.command_names.count("form.toggle"));
    EXPECT_TRUE(catalog.command_names.count("tree.expand"));
    EXPECT_TRUE(catalog.command_names.count("palette.open"));
    EXPECT_TRUE(catalog.command_names.count("dialog.accept"));
    EXPECT_TRUE(catalog.command_names.count("notifications.open_history"));
    EXPECT_TRUE(catalog.command_names.count("session.new"));
    EXPECT_TRUE(catalog.command_names.count("status.refresh"));
    EXPECT_TRUE(catalog.command_names.count("transcript.block.toggle"));
    EXPECT_TRUE(catalog.command_names.count("transcript.timestamps.toggle"));
    EXPECT_TRUE(catalog.command_names.count("composer.submit"));
    EXPECT_TRUE(catalog.command_names.count("composer.external_editor"));
    EXPECT_TRUE(catalog.command_names.count("tool.cancel"));
    EXPECT_TRUE(catalog.command_names.count("tool.retry"));
    EXPECT_TRUE(catalog.command_names.count("diff.apply"));
    EXPECT_TRUE(catalog.command_names.count("diff.hunk.next"));
    EXPECT_TRUE(catalog.command_names.count("task.retry"));
    EXPECT_TRUE(catalog.command_names.count("task.approval.open"));
    EXPECT_TRUE(catalog.child_container_types.count("stack"));
    EXPECT_TRUE(catalog.child_container_types.count("tabs"));
    EXPECT_TRUE(catalog.child_container_types.count("split"));
    EXPECT_FALSE(catalog.child_container_types.count("label"));
    ASSERT_TRUE(catalog.widget_config_schemas.count("label"));
    EXPECT_EQ(catalog.widget_config_schemas.at("label").at("$id"),
              "avui.widget/label.config/v1");
}

TEST(ConfigValidation, AgentTranscriptIsGatedToAgentAndTrustedProfiles) {
    const SourceResult dashboard = registry_validate(R"YAML(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: dashboard}
views: {main: {children: [{type: agent-transcript, id: transcript}]}}
)YAML");
    EXPECT_EQ(diagnostic_count(dashboard, "AVC-REGISTRY-PROFILE-DENIED"),
              1u);

    const SourceResult agent = registry_validate(R"YAML(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: agent-repl}
views:
  main:
    children:
      - {type: agent-transcript, id: transcript, timestamp_mode: relative}
)YAML");
    EXPECT_TRUE(agent.ok());

    const SourceResult trusted = registry_validate(R"YAML(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
views: {main: {children: [{type: agent-transcript, id: transcript}]}}
)YAML");
    EXPECT_TRUE(trusted.ok());
}

TEST(ConfigValidation, AgentComposerIsGatedAndItsBoundsAreClosed) {
    const SourceResult dashboard = registry_validate(R"YAML(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: dashboard}
views: {main: {children: [{type: agent-composer, id: composer}]}}
)YAML");
    EXPECT_EQ(diagnostic_count(dashboard, "AVC-REGISTRY-PROFILE-DENIED"),
              1u);

    const SourceResult agent = registry_validate(R"YAML(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: agent-repl}
views:
  main:
    children:
      - {type: agent-composer, id: composer, history_capacity: 20, max_paste_bytes: 4096, completion_adapter: local.words}
)YAML");
    EXPECT_TRUE(agent.ok());

    SourceResult invalid = parse_document(R"YAML(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: agent-repl}
views:
  main:
    children:
      - {type: agent-composer, id: composer, max_paste_bytes: 1048576, surprise: true}
)YAML");
    ASSERT_TRUE(invalid.document.has_value());
    const DeclarativeCatalog catalog = core_declarative_catalog();
    const nlohmann::json& schema =
        catalog.widget_config_schemas.at("agent-composer");
    const auto diagnostics = validate_schema_fragment(
        *invalid.document,
        invalid.document->value.at("views").at("main").at("children").at(0),
        schema, "/views/main/children/0");
    EXPECT_EQ(diagnostics.size(), 2u);
}

TEST(ConfigValidation, AgentToolInspectorIsGatedToAgentAndTrustedProfiles) {
    const SourceResult dashboard = registry_validate(R"YAML(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: dashboard}
views: {main: {children: [{type: agent-tool-inspector, id: tools}]}}
)YAML");
    EXPECT_EQ(diagnostic_count(dashboard, "AVC-REGISTRY-PROFILE-DENIED"),
              1u);

    for (const std::string profile : {"agent-repl", "trusted"}) {
        const SourceResult selected = registry_validate(
            "schema: avui.app/v1\napplication: {name: Demo, id: "
            "com.example.demo, profile: " +
            profile +
            "}\nviews: {main: {children: [{type: agent-tool-inspector, "
            "id: tools}]}}\n");
        EXPECT_TRUE(selected.ok());
    }
}

TEST(ConfigValidation, AgentDiffViewIsGatedAndModeIsClosed) {
    const SourceResult dashboard = registry_validate(R"YAML(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: dashboard}
views: {main: {children: [{type: agent-diff-view, id: review}]}}
)YAML");
    EXPECT_EQ(diagnostic_count(dashboard, "AVC-REGISTRY-PROFILE-DENIED"),
              1u);

    for (const std::string profile : {"agent-repl", "trusted"}) {
        const SourceResult selected = registry_validate(
            "schema: avui.app/v1\napplication: {name: Demo, id: "
            "com.example.demo, profile: " +
            profile +
            "}\nviews: {main: {children: [{type: agent-diff-view, "
            "id: review, mode: side-by-side}]}}\n");
        EXPECT_TRUE(selected.ok());
    }
}

TEST(ConfigValidation, AgentGraphIsGatedToAgentAndTrustedProfiles) {
    const SourceResult dashboard = registry_validate(R"YAML(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: dashboard}
views: {main: {children: [{type: agent-graph, id: graph}]}}
)YAML");
    EXPECT_EQ(diagnostic_count(dashboard, "AVC-REGISTRY-PROFILE-DENIED"),
              1u);

    for (const std::string profile : {"agent-repl", "trusted"}) {
        const SourceResult selected = registry_validate(
            "schema: avui.app/v1\napplication: {name: Demo, id: "
            "com.example.demo, profile: " +
            profile +
            "}\nviews: {main: {children: [{type: agent-graph, "
            "id: graph}]}}\n");
        EXPECT_TRUE(selected.ok());
    }
}

TEST(ConfigValidation, SelectionSurfacesUseAgentReplAndTrustedProfiles) {
    const SourceResult dashboard = registry_validate(R"YAML(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: dashboard}
views: {main: {children: [{type: command-palette, id: commands}]}}
)YAML");
    EXPECT_EQ(diagnostic_count(dashboard, "AVC-REGISTRY-PROFILE-DENIED"), 1u);

    const SourceResult agent = registry_validate(R"YAML(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: agent-repl}
views:
  main:
    children:
      - {type: select, id: choice}
      - {type: menu, id: actions}
      - {type: command-palette, id: commands}
)YAML");
    EXPECT_EQ(diagnostic_count(agent, "AVC-REGISTRY-PROFILE-DENIED"), 0u);
    EXPECT_EQ(diagnostic_count(agent, "AVC-REGISTRY-TYPE"), 0u);
}

TEST(ConfigValidation, AgentModelProviderIsAResolvedProviderReference) {
    const SourceResult result = reference_validate(R"YAML(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: agent-repl}
settings:
  agent_model: {provider: provider:missing, parameters: {temperature: 0.2}}
providers:
  available: {type: static, value: ready}
views:
  main: {children: [{type: agent-composer, id: composer}]}
)YAML");
    EXPECT_EQ(diagnostic_count(result, "AVC-REFERENCE-DANGLING"), 1u);
    ASSERT_NE(diagnostic(result, "AVC-REFERENCE-DANGLING"), nullptr);
    EXPECT_EQ(diagnostic(result, "AVC-REFERENCE-DANGLING")->object_path,
              "/settings/agent_model/provider");
}

TEST(ConfigValidation, DialogUsesAgentProfileAndValidatesNestedActionCommands) {
    const SourceResult dashboard = registry_validate(R"YAML(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: dashboard}
views: {main: {children: [{type: dialog, id: confirm, body: "Confirm?"}]}}
)YAML");
    EXPECT_EQ(diagnostic_count(dashboard, "AVC-REGISTRY-PROFILE-DENIED"),
              1u);

    const SourceResult agent = reference_validate(R"YAML(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: agent-repl}
views:
  main:
    children:
      - type: dialog
        id: confirm
        body: {type: label, id: prompt, text: "Confirm?"}
        actions:
          - {label: OK, command: "command:missing", role: default}
)YAML");
    EXPECT_EQ(diagnostic_count(agent, "AVC-REFERENCE-DANGLING"), 1u);
    ASSERT_NE(diagnostic(agent, "AVC-REFERENCE-DANGLING"), nullptr);
    EXPECT_EQ(diagnostic(agent, "AVC-REFERENCE-DANGLING")->object_path,
              "/views/main/children/0/actions/0/command");
}

TEST(ConfigValidation, TreeViewUsesDashboardAndTrustedProfiles) {
    const SourceResult core = registry_validate(R"YAML(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views: {main: {children: [{type: tree-view, id: files}]}}
)YAML");
    EXPECT_EQ(diagnostic_count(core, "AVC-REGISTRY-PROFILE-DENIED"), 1u);

    const SourceResult dashboard = registry_validate(R"YAML(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: dashboard}
views: {main: {children: [{type: tree-view, id: files}]}}
)YAML");
    EXPECT_EQ(diagnostic_count(dashboard, "AVC-REGISTRY-PROFILE-DENIED"),
              0u);
    EXPECT_EQ(diagnostic_count(dashboard, "AVC-REGISTRY-TYPE"), 0u);
}

TEST(ConfigValidation, CanvasRequiresRegisteredRendererNameAndDashboardProfile) {
    const SourceResult core = registry_validate(R"YAML(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views: {main: {children: [{type: canvas, id: chart, renderer: request-rate}]}}
)YAML");
    EXPECT_EQ(diagnostic_count(core, "AVC-REGISTRY-PROFILE-DENIED"), 1u);

    const SourceResult dashboard = registry_validate(R"YAML(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: dashboard}
views: {main: {children: [{type: canvas, id: chart, renderer: request-rate}]}}
)YAML");
    EXPECT_TRUE(dashboard.ok());

    SourceResult missing = parse_document(R"YAML(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: dashboard}
views: {main: {children: [{type: canvas, id: chart}]}}
)YAML");
    ASSERT_TRUE(missing.document.has_value());
    const DeclarativeCatalog catalog = core_declarative_catalog();
    const nlohmann::json& canvas_schema =
        catalog.widget_config_schemas.at("canvas");
    const auto missing_diagnostics = validate_schema_fragment(
        *missing.document,
        missing.document->value.at("views").at("main").at("children").at(0),
        canvas_schema, "/views/main/children/0");
    EXPECT_EQ(std::count_if(missing_diagnostics.begin(),
                            missing_diagnostics.end(),
                            [](const Diagnostic& value) {
                                return value.code == "AVC-STRUCTURE-REQUIRED";
                            }),
              1);

    SourceResult callable = parse_document(R"YAML(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: dashboard}
views: {main: {children: [{type: canvas, id: chart, renderer: "lambda x: x"}]}}
)YAML");
    ASSERT_TRUE(callable.document.has_value());
    const auto callable_diagnostics = validate_schema_fragment(
        *callable.document,
        callable.document->value.at("views")
            .at("main")
            .at("children")
            .at(0),
        canvas_schema, "/views/main/children/0");
    EXPECT_EQ(std::count_if(callable_diagnostics.begin(),
                            callable_diagnostics.end(),
                            [](const Diagnostic& value) {
                                return value.code == "AVC-STRUCTURE-PATTERN";
                            }),
              1);
}

TEST(ConfigValidation, StatusSurfacesUseDashboardAndClosedSchemas) {
    const SourceResult core = registry_validate(R"YAML(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views: {main: {children: [{type: status-bar, id: status}]}}
)YAML");
    EXPECT_EQ(diagnostic_count(core, "AVC-REGISTRY-PROFILE-DENIED"), 1u);

    const SourceResult dashboard = registry_validate(R"YAML(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: dashboard}
views:
  main:
    children:
      - type: status-bar
        id: status
        fields: [{id: mode, width: flex, state: degraded}]
      - type: notification-center
        id: notices
        max_visible: 5
        duration: 2.5
        muted_severities: [info, warning]
)YAML");
    EXPECT_TRUE(dashboard.ok());

    const DeclarativeCatalog catalog = core_declarative_catalog();
    const nlohmann::json& status =
        catalog.widget_config_schemas.at("status-bar");
    EXPECT_FALSE(status.at("additionalProperties").get<bool>());
    EXPECT_EQ(status.at("properties").at("fields").at("maxItems"), 32);
    EXPECT_FALSE(status.at("properties")
                     .at("fields")
                     .at("items")
                     .at("additionalProperties")
                     .get<bool>());
    const nlohmann::json& notices =
        catalog.widget_config_schemas.at("notification-center");
    EXPECT_EQ(notices.at("properties").at("max_visible").at("minimum"), 1);
    EXPECT_EQ(notices.at("properties").at("max_visible").at("maximum"),
              32);
    EXPECT_FALSE(notices.at("properties")
                     .at("severity_styles")
                     .at("additionalProperties")
                     .get<bool>());
}

TEST(ConfigValidation, StagedFormControlsRequireFullCatalogProfile) {
    const SourceResult core = registry_validate(R"YAML(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views: {main: {children: [{type: checkbox, id: agree}]}}
)YAML");
    EXPECT_EQ(diagnostic_count(core, "AVC-REGISTRY-PROFILE-DENIED"), 1u);

    const SourceResult trusted = registry_validate(R"YAML(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
views: {main: {children: [{type: checkbox, id: agree}]}}
)YAML");
    EXPECT_EQ(diagnostic_count(trusted, "AVC-REGISTRY-PROFILE-DENIED"), 0u);
    EXPECT_EQ(diagnostic_count(trusted, "AVC-REGISTRY-TYPE"), 0u);
}

TEST(ConfigValidation, RegisteredTypesAndProfileDenialsAccumulate) {
    const SourceResult result = registry_validate(R"YAML(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers:
  code: {type: callable}
  net: {type: http, url: "https://example.invalid"}
  mystery: {type: invented}
models: {state: {type: invented}}
views:
  main:
    children: [{type: invented, id: mystery}]
)YAML");
    EXPECT_GE(diagnostic_count(result, "AVC-REGISTRY-TYPE"), 4u);
    EXPECT_EQ(diagnostic_count(result, "AVC-REGISTRY-PROFILE-DENIED"), 0u);
}

TEST(ConfigValidation, TrustedProfileAdmitsRegisteredOptionalProviderMetadata) {
    constexpr std::string_view source = R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
providers:
  net: {type: http, url: "https://example.invalid"}
)";
    const SourceResult absent = registry_validate(source);
    EXPECT_EQ(diagnostic_count(absent, "AVC-REGISTRY-TYPE"), 1u);

    WidgetRegistry widgets;
    ASSERT_TRUE(widgets::register_builtin_widgets(widgets).ok);
    data::ProviderRegistry providers = data::make_core_provider_registry();
    data::ProviderRegistration http;
    http.name = "http";
    http.mode = data::ProviderMode::Pull;
    http.default_merge = "replace";
    http.optional_capability = true;
    http.origin = "extension:test-http";
    http.factory = [](data::ProviderConfig config, const nlohmann::json& value,
                      data::ProviderFactoryServices) {
        return std::make_unique<data::StaticProvider>(std::move(config), value);
    };
    ASSERT_TRUE(providers.add(std::move(http)).ok);
    RegistryValidationOptions options;
    options.catalog = declarative_catalog(widgets, providers);
    const SourceResult result = registry_validate(source, std::move(options));
    EXPECT_TRUE(result.ok());
}

TEST(ConfigValidation, ProfileOverrideIsAppliedBeforeRuntimeConstruction) {
    RegistryValidationOptions options;
    options.profile_override = "restricted";
    const SourceResult result = registry_validate(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
providers: {job: {type: command, argv: [/bin/true]}}
)",
                                                  options);
    EXPECT_EQ(diagnostic_count(result, "AVC-REGISTRY-PROFILE-DENIED"), 1u);
}

TEST(ConfigValidation, PluginsResolveOnlyAgainstInjectedMetadata) {
    constexpr std::string_view source = R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
plugins: [{name: charts, version: "1.0.0"}]
)";
    EXPECT_EQ(
        diagnostic_count(registry_validate(source), "AVC-REGISTRY-PLUGIN"), 1u);

    RegistryValidationOptions optional;
    optional.allow_optional_plugin_declarations = true;
    EXPECT_TRUE(registry_validate(source, std::move(optional)).ok());

    RegistryValidationOptions options;
    options.catalog.plugin_names.insert("charts");
    EXPECT_TRUE(registry_validate(source, std::move(options)).ok());
}

TEST(ConfigValidation, TransformNamesOrRestrictedExpressionsOnly) {
    const SourceResult result = registry_validate(R"YAML(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers: {source: {type: static, value: 2}}
models: {target: {type: scalar}}
bindings:
  - id: valid
    source: provider:source
    target: model:target
    transform: [round, "value > 1"]
  - id: hostile
    source: provider:source
    target: model:target
    transform: ["__import__('os')"]
)YAML");
    ASSERT_EQ(diagnostic_count(result, "AVC-REGISTRY-TRANSFORM"), 1u);
    EXPECT_NE(diagnostic(result, "AVC-REGISTRY-TRANSFORM")
                  ->message.find("neither registered"),
              std::string::npos);
}

TEST(ConfigValidation, AllClosedReferenceNamespacesResolveFromOneSymbolTable) {
    const SourceResult result = reference_validate(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: dashboard}
providers: {source: {type: static, value: 1}}
models: {state: {type: scalar}}
transforms: {positive: "value > 0"}
bindings:
  - {id: feed, source: "provider:source.value", target: "model:state.value", transform: [positive]}
  - {id: paint, source: "model:state.value", target: "widget:grid.value"}
commands:
  sort: {command: "command:table.sort", args: {widget: grid}}
keymaps: [{key: s, command: "command:sort"}]
themes: [{name: night, styles: {}}]
views:
  main:
    children:
      - type: stack
        id: root
        children:
          - {type: table, id: grid, model: "model:state", theme: "theme:night"}
          - {type: label, id: status}
)");
    EXPECT_TRUE(result.ok());
}

TEST(ConfigValidation, DanglingReferencesAccumulateWithSuggestions) {
    const SourceResult result = reference_validate(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers: {source: {type: static, value: 1}}
models: {state: {type: scalar}}
bindings:
  - {id: broken, source: "provider:missing.value", target: "widget:nope.text"}
commands: {go: {command: "command:nope"}}
views: {main: {children: [{type: label, id: status}]}}
)");
    EXPECT_EQ(diagnostic_count(result, "AVC-REFERENCE-DANGLING"), 3u);
    const Diagnostic* dangling = diagnostic(result, "AVC-REFERENCE-DANGLING");
    ASSERT_NE(dangling, nullptr);
    EXPECT_TRUE(dangling->suggestion.has_value());
}

TEST(ConfigValidation, LiteralPayloadsAndExtensionTreesAreNotReferences) {
    const SourceResult result = reference_validate(R"(
schema: avui.app/v1
application:
  name: Demo
  id: com.example.demo
  profile: core
  metadata: {example: "provider:not-a-symbol"}
providers:
  source: {type: static, value: "model:not-a-symbol"}
commands:
  show: {command: "command:table.sort", args: {text: "widget:not-a-symbol"}}
views:
  main:
    children: [{type: label, id: status, text: "theme:not-a-symbol"}]
x-vendor: {source: "provider:not-a-symbol"}
)");
    EXPECT_TRUE(result.ok());
}

TEST(ConfigValidation, DuplicateWidgetIdsAndInvalidCompositionAreRejected) {
    const SourceResult result = reference_validate(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views:
  main:
    children:
      - {type: label, id: same, children: [{type: label, id: child}]}
      - {type: label, id: same, slots: {title: {type: label, id: slotted}}}
)");
    EXPECT_EQ(diagnostic_count(result, "AVC-REFERENCE-DUPLICATE"), 1u);
    EXPECT_EQ(diagnostic_count(result, "AVC-REFERENCE-CHILDREN"), 1u);
    EXPECT_EQ(diagnostic_count(result, "AVC-REFERENCE-SLOT"), 1u);
}

TEST(ConfigValidation, InjectedSlotMetadataValidatesExactSlotNames) {
    RegistryValidationOptions options;
    options.catalog.widget_types.insert("panel");
    options.catalog.widget_slots["panel"] = {"header", "body"};
    const SourceResult result = reference_validate(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
views:
  main:
    children:
      - type: panel
        id: panel
        slots:
          header: {type: label, id: header}
          footer: {type: label, id: footer}
)",
                                                   options);
    EXPECT_EQ(diagnostic_count(result, "AVC-REFERENCE-SLOT"), 1u);
    EXPECT_EQ(diagnostic(result, "AVC-REFERENCE-SLOT")->object_path,
              "/views/main/children/0/slots/footer");
}

TEST(ConfigValidation, RegistryAndReferenceAccumulationIsBounded) {
    RegistryValidationOptions options;
    options.max_diagnostics = 2;
    const SourceResult result = registry_validate(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers:
  one: {type: no-one}
  two: {type: no-two}
  three: {type: no-three}
)",
                                                  options);
    EXPECT_EQ(result.diagnostics.size(), 3u);
    EXPECT_NE(diagnostic(result, "AVC-DIAGNOSTIC-LIMIT"), nullptr);
}

TEST(ConfigValidation, IntegratedStagesOneThroughSevenAccumulateInOrder) {
    TempConfig config(R"(
schema: avui.app/v1
application: {id: com.example.demo, profile: core}
providers: {source: {type: invented}}
bindings:
  - {id: broken, source: "provider:missing", target: "model:missing"}
)");
    const SourceResult result = load_resolved_app(config.path());
    ASSERT_TRUE(result.document.has_value());
    EXPECT_NE(diagnostic(result, "AVC-STRUCTURE-REQUIRED"), nullptr);
    EXPECT_NE(diagnostic(result, "AVC-REGISTRY-TYPE"), nullptr);
    EXPECT_EQ(diagnostic_count(result, "AVC-REFERENCE-DANGLING"), 2u);
    for (const Diagnostic& value : result.diagnostics) {
        EXPECT_EQ(value.location.file, config.path().string());
    }
}

} // namespace
} // namespace avui::config::test
