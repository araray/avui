// Generated structural schema tests (AVUI-CFG-003/006/007/014/015/027).
#include <gtest/gtest.h>

#include <algorithm>
#include <atomic>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <string>
#include <string_view>
#include <system_error>

#include <avui/config/schema.hpp>
#include <avui/widgets/builtins.hpp>

namespace avui::config::test {
namespace {

class TempTree {
  public:
    TempTree() {
        static std::atomic<std::uint64_t> counter{0};
        while (true) {
            const std::filesystem::path candidate =
                std::filesystem::temp_directory_path() /
                ("avui-m4-schema-" + std::to_string(++counter));
            std::error_code error;
            if (std::filesystem::create_directory(candidate, error)) {
                root_ = candidate;
                break;
            }
            if (error &&
                error != std::make_error_code(std::errc::file_exists)) {
                throw std::filesystem::filesystem_error(
                    "cannot create AVUI schema test directory", candidate,
                    error);
            }
        }
    }

    ~TempTree() {
        std::error_code error;
        std::filesystem::remove_all(root_, error);
    }

    std::filesystem::path write(std::string_view relative,
                                std::string_view contents) const {
        const std::filesystem::path path =
            root_ / std::filesystem::path(relative);
        std::filesystem::create_directories(path.parent_path());
        std::ofstream stream(path, std::ios::binary | std::ios::trunc);
        stream.write(contents.data(),
                     static_cast<std::streamsize>(contents.size()));
        stream.close();
        EXPECT_TRUE(stream.good());
        return path;
    }

  private:
    std::filesystem::path root_;
};

const Diagnostic* diagnostic(const SourceResult& result,
                             std::string_view code) {
    const auto found = std::find_if(
        result.diagnostics.begin(), result.diagnostics.end(),
        [code](const Diagnostic& value) { return value.code == code; });
    return found == result.diagnostics.end() ? nullptr : &*found;
}

std::size_t diagnostic_count(const SourceResult& result,
                             std::string_view code) {
    return static_cast<std::size_t>(std::count_if(
        result.diagnostics.begin(), result.diagnostics.end(),
        [code](const Diagnostic& value) { return value.code == code; }));
}

SourceResult structurally_validate(std::string_view source) {
    SourceResult parsed = parse_app_source(source, "schema-test.yaml");
    if (!parsed.document.has_value()) {
        return parsed;
    }
    SourceResult structural =
        validate_app_structure(std::move(*parsed.document));
    structural.diagnostics.insert(structural.diagnostics.begin(),
                                  parsed.diagnostics.begin(),
                                  parsed.diagnostics.end());
    return structural;
}

TEST(ConfigSchema, EmbeddedArtifactExactlyMatchesPublishedGeneratedFile) {
    const std::filesystem::path path =
        std::filesystem::path(AVUI_SCHEMA_DATA_DIR) / "avui.app.v1.schema.json";
    std::ifstream stream(path, std::ios::binary);
    ASSERT_TRUE(stream.good());
    const std::string published{std::istreambuf_iterator<char>(stream),
                                std::istreambuf_iterator<char>()};
    EXPECT_EQ(app_schema_json(), published);
    EXPECT_EQ(app_schema_document()["x-avui-schema"], "avui.app/v1");
    EXPECT_EQ(app_schema_document()["$schema"],
              "https://json-schema.org/draft/2020-12/schema");
}

TEST(ConfigSchema, EmbeddedProfilesExactlyMatchPublishedGeneratedFile) {
    const std::filesystem::path path =
        std::filesystem::path(AVUI_SCHEMA_DATA_DIR) / "avui.profiles.v1.json";
    std::ifstream stream(path, std::ios::binary);
    ASSERT_TRUE(stream.good());
    const std::string published{std::istreambuf_iterator<char>(stream),
                                std::istreambuf_iterator<char>()};
    EXPECT_EQ(profile_matrix_json(), published);
    EXPECT_EQ(profile_matrix_document()["schema"], "avui.profiles/v1");
    EXPECT_EQ(profile_matrix_document()["profiles"].size(), 6u);
}

TEST(ConfigSchema, EmbeddedLintsExactlyMatchPublishedGeneratedFile) {
    const std::filesystem::path path =
        std::filesystem::path(AVUI_SCHEMA_DATA_DIR) / "avui.lints.v1.json";
    std::ifstream stream(path, std::ios::binary);
    ASSERT_TRUE(stream.good());
    const std::string published{std::istreambuf_iterator<char>(stream),
                                std::istreambuf_iterator<char>()};
    EXPECT_EQ(lint_catalog_json(), published);
    EXPECT_EQ(lint_catalog_document()["schema"], "avui.lints/v1");
    EXPECT_EQ(lint_catalog_document()["lints"].size(), 9u);
}

TEST(ConfigSchema, RegisteredWidgetFragmentsReuseStructuralDiagnostics) {
    SourceResult parsed = parse_app_source(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views:
  main:
    children:
      - {type: label, id: title, align: sideways, marquee_speed: 0, max_lenght: 3}
)",
                                           "widget-fragment.yaml");
    ASSERT_TRUE(parsed.document.has_value());
    const nlohmann::json& widget =
        parsed.document->value.at("views").at("main").at("children").at(0);
    const auto& schema =
        widgets::builtin_widget_config_schemas().at("label");
    const std::vector<Diagnostic> diagnostics = validate_schema_fragment(
        *parsed.document, widget, schema, "/views/main/children/0");
    EXPECT_EQ(std::count_if(diagnostics.begin(), diagnostics.end(),
                            [](const Diagnostic& value) {
                                return value.code == "AVC-STRUCTURE-ENUM";
                            }),
              1);
    EXPECT_EQ(std::count_if(diagnostics.begin(), diagnostics.end(),
                            [](const Diagnostic& value) {
                                return value.code == "AVC-STRUCTURE-RANGE";
                            }),
              1);
    const auto unknown = std::find_if(
        diagnostics.begin(), diagnostics.end(), [](const Diagnostic& value) {
            return value.code == "AVC-STRUCTURE-UNKNOWN";
        });
    ASSERT_NE(unknown, diagnostics.end());
    EXPECT_EQ(unknown->location.file, "widget-fragment.yaml");
    ASSERT_TRUE(unknown->suggestion.has_value());
    EXPECT_NE(unknown->suggestion->find("max_length"), std::string::npos);
}

TEST(ConfigSchema, WorkedModelPassesTheGeneratedStructuralSchema) {
    const SourceResult result = structurally_validate(R"(
schema: avui.app/v1
application:
  name: Metrics
  id: com.example.metrics
  profile: dashboard
settings: {target_fps: 30, colors: truecolor, unknown_keys: error}
providers:
  clock: {type: timer, interval: 1.0}
  host-metrics:
    type: command
    argv: [/usr/bin/vmstat, "1"]
    interval: 2.0
    parser: {kind: jsonl}
    stale_after: 5.0
models:
  metrics:
    type: table
    key: ts
    buffer: {capacity: 1000, eviction: drop-oldest}
bindings:
  - id: clock_text
    source: provider:clock
    target: widget:clock-label.text
  - id: metrics_feed
    source: provider:host-metrics
    target: model:metrics.rows
    merge: upsert
    on_error: keep-last-good
views:
  main:
    children:
      - {type: label, id: clock-label}
      - {type: table, id: metrics-table, model: "model:metrics"}
commands:
  sort-newest:
    command: command:table.sort
    args: {widget: metrics-table, key: ts, direction: descending}
keymaps: [{key: s, command: "command:sort-newest"}]
persistence:
  fields:
    - {key: metrics-table.columns, type: column-widths, default: auto, sensitivity: public}
x-acme-runbook: {url: "https://example.invalid/runbook"}
)");
    EXPECT_TRUE(result.ok());
    EXPECT_TRUE(result.document->value.contains("x-acme-runbook"));
}

TEST(ConfigSchema, ProviderSchedulingRejectsZeroRuntimeDurations) {
    for (const std::string field : {"interval", "timeout", "stale_after"}) {
        const SourceResult result = structurally_validate(
            "schema: avui.app/v1\n"
            "application: {name: Demo, id: com.example.demo, profile: core}\n"
            "providers:\n"
            "  source: {type: command, argv: [/bin/true], " + field +
            ": 0}\n"
            "views: {}\n");
        EXPECT_FALSE(result.ok()) << field;
    }
    for (const std::string field : {"max", "base", "cap"}) {
        const SourceResult result = structurally_validate(
            "schema: avui.app/v1\n"
            "application: {name: Demo, id: com.example.demo, profile: core}\n"
            "providers:\n"
            "  source: {type: command, argv: [/bin/true], retry: {" + field +
            ": 0}}\n"
            "views: {}\n");
        EXPECT_FALSE(result.ok()) << field;
    }
}

TEST(ConfigSchema, PersistenceRequiresExplicitDefaultAndSensitivity) {
    const SourceResult valid = structurally_validate(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
persistence:
  fields:
    - {key: layout.state, type: layout-state, default: null, sensitivity: internal}
)");
    EXPECT_TRUE(valid.ok());

    for (const std::string field : {"default", "sensitivity"}) {
        const std::string declaration =
            field == "default"
                ? "{key: layout.state, type: layout-state, sensitivity: internal}"
                : "{key: layout.state, type: layout-state, default: null}";
        const SourceResult result = structurally_validate(
            "schema: avui.app/v1\n"
            "application: {name: Demo, id: com.example.demo, profile: core}\n"
            "persistence:\n"
            "  fields: [" + declaration + "]\n");
        EXPECT_FALSE(result.ok()) << field;
        EXPECT_GE(diagnostic_count(result, "AVC-STRUCTURE-REQUIRED"), 1u)
            << field;
    }
}

TEST(ConfigSchema, PersistenceStoragePolicyIsClosedTypedAndBounded) {
    const SourceResult valid = structurally_validate(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
persistence:
  fields: []
  path: ./state.json
  max_size_bytes: 16777216
  write_interval: 5.0
  multi_instance: per-instance
)");
    EXPECT_TRUE(valid.ok());

    const SourceResult invalid = structurally_validate(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
persistence:
  fields: []
  max_size_bytes: 1023
  write_interval: 0.5
  multi_instance: shared
  extra: forbidden
)");
    EXPECT_GE(diagnostic_count(invalid, "AVC-STRUCTURE-RANGE"), 2u);
    EXPECT_GE(diagnostic_count(invalid, "AVC-STRUCTURE-ENUM"), 1u);
    EXPECT_GE(diagnostic_count(invalid, "AVC-STRUCTURE-UNKNOWN"), 1u);
}

TEST(ConfigSchema, TypeRequiredEnumPatternAndRangeErrorsAccumulate) {
    const SourceResult result = structurally_validate(R"(
schema: avui.app/v1
application: {name: "", id: not-a-domain, profile: unknown}
settings: {target_fps: 0}
bindings:
  - {id: broken, source: not-a-reference}
)");
    EXPECT_GE(diagnostic_count(result, "AVC-STRUCTURE-REQUIRED"), 1u);
    EXPECT_GE(diagnostic_count(result, "AVC-STRUCTURE-ENUM"), 1u);
    EXPECT_GE(diagnostic_count(result, "AVC-STRUCTURE-PATTERN"), 2u);
    EXPECT_GE(diagnostic_count(result, "AVC-STRUCTURE-RANGE"), 2u);
}

TEST(ConfigSchema, InterruptPolicyIsClosedTypedAndBounded) {
    const SourceResult valid = structurally_validate(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
settings:
  interrupt:
    enabled: true
    double_press_window_ms: 750
    idle_hint: Press again to quit
    confirmation_prompt: Really quit?
    last_resort_shutdown_when_confirmation_unavailable: false
)");
    EXPECT_TRUE(valid.ok());

    const SourceResult invalid = structurally_validate(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
settings:
  interrupt:
    enabled: 1
    double_press_window_ms: 0
    idle_hint: ""
    extra: forbidden
)");
    EXPECT_GE(diagnostic_count(invalid, "AVC-STRUCTURE-TYPE"), 1u);
    EXPECT_GE(diagnostic_count(invalid, "AVC-STRUCTURE-RANGE"), 2u);
    EXPECT_GE(diagnostic_count(invalid, "AVC-STRUCTURE-UNKNOWN"), 1u);
}

TEST(ConfigSchema, AgentModelSettingsAreClosedTypedAndBounded) {
    const SourceResult valid = structurally_validate(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: agent-repl}
settings:
  agent_model:
    provider: provider:agent-primary
    parameters: {temperature: 0.2, max_tokens: 1024}
)");
    EXPECT_TRUE(valid.ok());

    const SourceResult invalid = structurally_validate(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: agent-repl}
settings:
  agent_model:
    provider: model:agent-primary
    extra: true
)");
    EXPECT_GE(diagnostic_count(invalid, "AVC-STRUCTURE-PATTERN"), 1u);
    EXPECT_GE(diagnostic_count(invalid, "AVC-STRUCTURE-UNKNOWN"), 1u);
}

TEST(ConfigSchema, ControlEndpointsOwnProtocolSpecificTransportAndChannelKeys) {
    const SourceResult valid = structurally_validate(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
control:
  mcp:
    enabled: true
    transport: stdio
    capabilities: [state.read, command.invoke]
  ahp:
    enabled: false
    transport: message-port
    channels: [agent-session]
)");
    EXPECT_TRUE(valid.ok());

    const SourceResult invalid = structurally_validate(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
control:
  mcp: {transport: ipc, channels: [agent-session]}
  ahp: {transport: streamable-http, channels: [""]}
)");
    EXPECT_GE(diagnostic_count(invalid, "AVC-STRUCTURE-ENUM"), 2u);
    EXPECT_GE(diagnostic_count(invalid, "AVC-STRUCTURE-RANGE"), 1u);
    EXPECT_GE(diagnostic_count(invalid, "AVC-STRUCTURE-UNKNOWN"), 1u);
}

TEST(ConfigSchema, ApprovalPolicyIsClosedTypedAndBoundedByRequestClass) {
    const SourceResult valid = structurally_validate(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
settings:
  approvals:
    remembered: true
    remembered_ttl_ms: 86400000
    timeouts:
      default: {timeout_ms: 60000, on_timeout: deny}
      model.export: {timeout_ms: 12000, on_timeout: allow}
)");
    EXPECT_TRUE(valid.ok());

    const SourceResult invalid = structurally_validate(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
settings:
  approvals:
    remembered: "yes"
    remembered_ttl_ms: 3
    timeouts:
      default: {timeout_ms: 60000, on_timeout: ask}
      unknown.operation: {timeout_ms: 0, on_timeout: ask}
      model.export: {timeout_ms: 999, extra: true}
)");
    EXPECT_GE(diagnostic_count(invalid, "AVC-STRUCTURE-TYPE"), 1u);
    EXPECT_GE(diagnostic_count(invalid, "AVC-STRUCTURE-RANGE"), 2u);
    EXPECT_GE(diagnostic_count(invalid, "AVC-STRUCTURE-ENUM"), 1u);
    EXPECT_GE(diagnostic_count(invalid, "AVC-STRUCTURE-REQUIRED"), 1u);
    EXPECT_GE(diagnostic_count(invalid, "AVC-STRUCTURE-UNKNOWN"), 2u);
}

TEST(ConfigSchema, UnknownKeysSuggestKnownSpellingsAndExtensionsRemainOpen) {
    const SourceResult result = structurally_validate(R"(
schema: avui.app/v1
application:
  name: Demo
  id: com.example.demo
  profiel: core
  x-team-note: owned
settngs: {target_fps: 30}
x-vendor-data: {arbitrary: [shape, 1, true]}
)");
    EXPECT_GE(diagnostic_count(result, "AVC-STRUCTURE-UNKNOWN"), 2u);
    const Diagnostic* unknown = diagnostic(result, "AVC-STRUCTURE-UNKNOWN");
    ASSERT_NE(unknown, nullptr);
    EXPECT_TRUE(unknown->suggestion.has_value());
    EXPECT_NE(unknown->suggestion->find("did you mean"), std::string::npos);
    EXPECT_NE(diagnostic(result, "AVC-STRUCTURE-REQUIRED"), nullptr);
}

TEST(ConfigSchema,
     DocumentMayDowngradeUnknownKeysToWarningsExceptInStrictMode) {
    SourceResult parsed = parse_app_source(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
settings: {unknown_keys: warn, target_fpz: 30}
)");
    ASSERT_TRUE(parsed.document.has_value());

    const SourceResult warning = validate_app_structure(*parsed.document);
    ASSERT_EQ(diagnostic_count(warning, "AVC-STRUCTURE-UNKNOWN"), 1u);
    EXPECT_EQ(diagnostic(warning, "AVC-STRUCTURE-UNKNOWN")->severity,
              DiagnosticSeverity::Warning);
    EXPECT_TRUE(warning.ok());

    StructuralValidationOptions strict;
    strict.strict_unknown_keys = true;
    const SourceResult error =
        validate_app_structure(std::move(*parsed.document), strict);
    ASSERT_EQ(diagnostic_count(error, "AVC-STRUCTURE-UNKNOWN"), 1u);
    EXPECT_EQ(diagnostic(error, "AVC-STRUCTURE-UNKNOWN")->severity,
              DiagnosticSeverity::Error);
    EXPECT_FALSE(error.ok());
}

TEST(ConfigSchema, DeclarationAndRecursiveWidgetShapesAreValidated) {
    const SourceResult result = structurally_validate(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers: {"bad name": {type: 42}}
models: {bad: {type: unknown-model}}
bindings: [{id: b, source: nowhere, target: "widget:ok.text"}]
views:
  main:
    children:
      - type: label
        id: ok
        children: [{type: label}]
)");
    EXPECT_GE(diagnostic_count(result, "AVC-STRUCTURE-TYPE"), 1u);
    EXPECT_GE(diagnostic_count(result, "AVC-STRUCTURE-ENUM"), 1u);
    EXPECT_GE(diagnostic_count(result, "AVC-STRUCTURE-PATTERN"), 2u);
    EXPECT_GE(diagnostic_count(result, "AVC-STRUCTURE-REQUIRED"), 1u);
}

TEST(ConfigSchema, StageFiveDiagnosticsRetainIncludedSourceAndImportChain) {
    TempTree tree;
    const std::filesystem::path child = tree.write("child.yaml", R"(
schema: avui.app/v1
application: {name: Child, id: com.example.child, profile: core}
providers:
  source: {type: static, value: 1, valu: 2}
)");
    const std::filesystem::path root = tree.write("app.yaml", R"(
schema: avui.app/v1
application: {name: Root, id: com.example.root, profile: core}
imports: [{from: child.yaml, as: metrics}]
)");

    const SourceResult result = load_structurally_validated_app(root);
    const Diagnostic* unknown = diagnostic(result, "AVC-STRUCTURE-UNKNOWN");
    ASSERT_NE(unknown, nullptr);
    EXPECT_EQ(unknown->object_path, "/providers/metrics~1source/valu");
    EXPECT_EQ(unknown->location.file, child.string());
    ASSERT_EQ(unknown->import_chain.size(), 1u);
    EXPECT_EQ(unknown->import_chain[0].file, root.string());
}

TEST(ConfigSchema, StructuralDiagnosticAccumulationIsBounded) {
    std::string source = R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
)";
    SourceResult parsed = parse_app_source(source);
    ASSERT_TRUE(parsed.document.has_value());
    for (int index = 0; index < 20; ++index) {
        (*parsed.document).value["bad-" + std::to_string(index)] = index;
        (*parsed.document).provenance["/bad-" + std::to_string(index)] =
            SourceLocation{"bounded.yaml", 1, 1};
    }
    StructuralValidationOptions options;
    options.max_diagnostics = 4;
    const SourceResult result =
        validate_app_structure(std::move(*parsed.document), options);
    EXPECT_EQ(result.diagnostics.size(), 5u);
    EXPECT_NE(diagnostic(result, "AVC-DIAGNOSTIC-LIMIT"), nullptr);
}

TEST(ConfigSchema, FragmentSizeBoundsMatchJsonSchemaSemantics) {
    const nlohmann::json schema = {
        {"type", "object"},
        {"properties",
         {{"text", {{"type", "string"}, {"minLength", 2}, {"maxLength", 1}}},
          {"items", {{"type", "array"}, {"minItems", 1}, {"maxItems", 1}}},
          {"object",
           {{"type", "object"},
            {"minProperties", 1},
            {"maxProperties", 0}}}}},
        {"additionalProperties", false}};
    const auto count_ranges = [](const std::vector<Diagnostic>& values) {
        return std::count_if(values.begin(), values.end(),
                             [](const Diagnostic& value) {
                                 return value.code == "AVC-STRUCTURE-RANGE";
                             });
    };

    SourceDocument over;
    over.value = {{"text", "\xc3\xa9\xc3\xa9"},
                  {"items", {1, 2}},
                  {"object", {{"key", true}}}};
    // JSON Schema string lengths count Unicode scalar values, not UTF-8
    // bytes: two `é` characters exceed maxLength:1 exactly once.
    EXPECT_EQ(count_ranges(
                  validate_schema_fragment(over, over.value, schema, "")),
              3);

    SourceDocument under;
    under.value = {{"text", "\xc3\xa9"},
                   {"items", nlohmann::json::array()},
                   {"object", nlohmann::json::object()}};
    EXPECT_EQ(
        count_ranges(validate_schema_fragment(under, under.value, schema, "")),
        3);
}

} // namespace
} // namespace avui::config::test
