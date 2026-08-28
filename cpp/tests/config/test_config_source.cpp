// Safe YAML/JSON source-stage tests (AVUI-CFG-003/004/005/016/027).
#include <gtest/gtest.h>

#include <algorithm>
#include <filesystem>
#include <fstream>
#include <string>

#include <avui/config/source.hpp>

namespace avui::config::test {
namespace {

const Diagnostic* diagnostic(const SourceResult& result,
                             std::string_view code) {
    const auto found = std::find_if(
        result.diagnostics.begin(), result.diagnostics.end(),
        [code](const Diagnostic& value) { return value.code == code; });
    return found == result.diagnostics.end() ? nullptr : &*found;
}

TEST(ConfigSource, YamlAndJsonProduceTheSameAbstractModel) {
    const SourceResult yaml = parse_app_source(R"(
schema: avui.app/v1
application:
  name: Demo
  id: com.example.demo
  profile: core
settings: {target_fps: 30, persist: false}
views:
  main:
    children: [{type: label, id: greeting}]
)",
                                               "demo.yaml");
    const SourceResult json = parse_app_source(R"({
  "schema": "avui.app/v1",
  "application": {
    "name": "Demo", "id": "com.example.demo", "profile": "core"
  },
  "settings": {"target_fps": 30, "persist": false},
  "views": {"main": {"children": [{"type": "label", "id": "greeting"}]}}
})",
                                               "demo.json");

    ASSERT_TRUE(yaml.ok());
    ASSERT_TRUE(json.ok());
    EXPECT_EQ(yaml.document->value, json.document->value);
    EXPECT_EQ(yaml.document->location_for("/application/name"),
              (SourceLocation{"demo.yaml", 4, 9}));
    EXPECT_EQ(json.document->location_for("/application/name").file,
              "demo.json");
}

TEST(ConfigSource, GenericDataDocumentsReuseSafetyWithoutAppSchemaPolicy) {
    const std::string first =
        "schema: avui.theme/v1\nname: night\nversion: 1.0.0\n";
    const SourceResult data = parse_data_source(first, "night.yaml");
    ASSERT_TRUE(data.ok());
    EXPECT_EQ(data.document->value.at("schema"), "avui.theme/v1");
    EXPECT_NE(data.source_fingerprint, 0u);

    const SourceResult same = parse_data_source(first, "copy.yaml");
    EXPECT_EQ(same.source_fingerprint, data.source_fingerprint);
    const SourceResult changed = parse_data_source(
        "schema: avui.theme/v1\nname: dawn\nversion: 1.0.0\n",
        "dawn.yaml");
    EXPECT_NE(changed.source_fingerprint, data.source_fingerprint);

    const SourceResult app = parse_app_source(first, "night.yaml");
    EXPECT_FALSE(app.ok());
    EXPECT_NE(diagnostic(app, "AVC-SCHEMA-UNKNOWN"), nullptr);
}

TEST(ConfigSource, Yaml12CoreScalarsAndQuotedStringsStayDistinct) {
    const SourceResult result = parse_app_source(R"(
schema: avui.app/v1
application: {name: Scalars, id: com.example.scalars, profile: core}
x-values:
  legacy_yes: yes
  legacy_on: ON
  boolean: true
  integer: 42
  hex: 0x2a
  octal: 0o52
  floating: 4.2e1
  null_value: null
  quoted_integer: "42"
)");
    ASSERT_TRUE(result.ok());
    const auto& values = result.document->value["x-values"];
    EXPECT_EQ(values["legacy_yes"], "yes");
    EXPECT_EQ(values["legacy_on"], "ON");
    EXPECT_EQ(values["boolean"], true);
    EXPECT_EQ(values["integer"], 42);
    EXPECT_EQ(values["hex"], 42);
    EXPECT_EQ(values["octal"], 42);
    EXPECT_EQ(values["floating"], 42.0);
    EXPECT_TRUE(values["null_value"].is_null());
    EXPECT_EQ(values["quoted_integer"], "42");
}

TEST(ConfigSource, SchemaIdentifierIsRequiredAndNeverInferred) {
    const SourceResult missing =
        parse_app_source("application: {name: Demo}\n", "missing.yaml");
    ASSERT_NE(diagnostic(missing, "AVC-SCHEMA-MISSING"), nullptr);
    EXPECT_EQ(diagnostic(missing, "AVC-SCHEMA-MISSING")->suggestion,
              "add schema: avui.app/v1");

    const SourceResult wrong = parse_app_source(
        "schema: avui.app/v2\napplication: {name: Demo}\n", "wrong.yaml");
    ASSERT_NE(diagnostic(wrong, "AVC-SCHEMA-UNKNOWN"), nullptr);
    EXPECT_EQ(diagnostic(wrong, "AVC-SCHEMA-UNKNOWN")->object_path, "/schema");
}

TEST(ConfigSource, SyntaxDiagnosticsCarryStableLocationAndShape) {
    const SourceResult result = parse_app_source(
        "schema: avui.app/v1\napplication: [unterminated\n", "broken.yaml");
    ASSERT_FALSE(result.ok());
    ASSERT_EQ(result.diagnostics.size(), 1u);
    const nlohmann::json encoded = result.diagnostics[0].to_json();
    EXPECT_EQ(encoded["code"], "AVC-SYNTAX");
    EXPECT_EQ(encoded["severity"], "error");
    EXPECT_EQ(encoded["location"]["file"], "broken.yaml");
    EXPECT_GT(encoded["location"]["line"].get<std::size_t>(), 0u);
    EXPECT_TRUE(encoded["suggestion"].is_null());
}

TEST(ConfigSource, EmptyAndMultiDocumentSourcesNeverInferAConfiguration) {
    const SourceResult empty = parse_app_source("", "empty.yaml");
    EXPECT_FALSE(empty.ok());
    EXPECT_NE(diagnostic(empty, "AVC-SCHEMA-MISSING"), nullptr);

    const SourceResult multiple =
        parse_app_source("schema: avui.app/v1\napplication: {}\n---\nschema: "
                         "avui.app/v1\napplication: {}\n",
                         "multiple.yaml");
    EXPECT_FALSE(multiple.ok());
    EXPECT_NE(diagnostic(multiple, "AVC-SYNTAX"), nullptr);
}

TEST(ConfigSource, ExplicitCoreTagsMustCarryCoreSchemaValues) {
    const SourceResult invalid_bool = parse_app_source(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
x-value: !!bool yes
)");
    EXPECT_FALSE(invalid_bool.ok());
    ASSERT_NE(diagnostic(invalid_bool, "AVC-SYNTAX"), nullptr);
    EXPECT_NE(diagnostic(invalid_bool, "AVC-SYNTAX")->message.find("!!bool"),
              std::string::npos);

    const SourceResult invalid_int = parse_app_source(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
x-value: !!int not-a-number
)");
    EXPECT_FALSE(invalid_int.ok());
    ASSERT_NE(diagnostic(invalid_int, "AVC-SYNTAX"), nullptr);
    EXPECT_NE(diagnostic(invalid_int, "AVC-SYNTAX")->message.find("numeric"),
              std::string::npos);
}

TEST(ConfigSource, OnlyAppendCustomTagIsAccepted) {
    const SourceResult append = parse_app_source(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
imports: !append [{from: child.yaml, as: child}]
)");
    ASSERT_TRUE(append.ok());
    EXPECT_EQ(append.document->append_sequences,
              (std::set<std::string>{"/imports"}));
    EXPECT_TRUE(append.document->value["imports"].is_array());

    const SourceResult hostile = parse_app_source(R"(
schema: avui.app/v1
application: !!python/object/apply:os.system [echo, unsafe]
)");
    ASSERT_FALSE(hostile.ok());
    const Diagnostic* error = diagnostic(hostile, "AVC-SYNTAX");
    ASSERT_NE(error, nullptr);
    EXPECT_NE(error->message.find("not registered"), std::string::npos);
}

TEST(ConfigSource, DuplicateAndNonScalarMappingKeysAreRejected) {
    const SourceResult duplicate = parse_app_source(R"(
schema: avui.app/v1
application: {name: One, name: Two}
)");
    ASSERT_FALSE(duplicate.ok());
    ASSERT_NE(diagnostic(duplicate, "AVC-SYNTAX"), nullptr);
    EXPECT_NE(diagnostic(duplicate, "AVC-SYNTAX")->message.find("duplicate"),
              std::string::npos);

    const SourceResult complex = parse_app_source(R"(
schema: avui.app/v1
application: {name: Demo}
? [not, scalar]
: value
)");
    ASSERT_FALSE(complex.ok());
    ASSERT_NE(diagnostic(complex, "AVC-SYNTAX"), nullptr);
    EXPECT_NE(diagnostic(complex, "AVC-SYNTAX")->message.find("mapping keys"),
              std::string::npos);
}

TEST(ConfigSource, SourceBoundsFailAsContentDiagnostics) {
    SourceLimits bytes;
    bytes.max_bytes = 8;
    const SourceResult too_large =
        parse_app_source("schema: avui.app/v1\n", "large.yaml", bytes);
    EXPECT_FALSE(too_large.ok());
    EXPECT_FALSE(too_large.environment_error);
    EXPECT_NE(diagnostic(too_large, "AVC-SOURCE-LIMIT"), nullptr);

    SourceLimits depth;
    depth.max_depth = 2;
    const SourceResult too_deep = parse_app_source(
        "schema: avui.app/v1\napplication: {nested: {again: value}}\n",
        "deep.yaml", depth);
    EXPECT_FALSE(too_deep.ok());
    EXPECT_NE(diagnostic(too_deep, "AVC-SOURCE-LIMIT"), nullptr);

    SourceLimits nodes;
    nodes.max_nodes = 3;
    const SourceResult too_many =
        parse_app_source("schema: avui.app/v1\napplication: {name: Demo}\n",
                         "nodes.yaml", nodes);
    EXPECT_FALSE(too_many.ok());
    EXPECT_NE(diagnostic(too_many, "AVC-SOURCE-LIMIT"), nullptr);
}

TEST(ConfigSource, InvalidUtf8IsRejectedBeforeYamlConversion) {
    std::string bytes = "schema: avui.app/v1\nx-value: ";
    bytes.push_back(static_cast<char>(0xC0));
    bytes.push_back(static_cast<char>(0xAF));
    const SourceResult result = parse_app_source(bytes, "invalid-utf8.yaml");
    EXPECT_FALSE(result.ok());
    ASSERT_NE(diagnostic(result, "AVC-SYNTAX"), nullptr);
    EXPECT_NE(diagnostic(result, "AVC-SYNTAX")->message.find("UTF-8"),
              std::string::npos);
}

TEST(ConfigSource, FileIoFaultsAreSeparatedFromContentFailures) {
    const std::filesystem::path missing =
        std::filesystem::temp_directory_path() /
        "avui-config-source-definitely-missing.yaml";
    const SourceResult result = load_app_source(missing.string());
    EXPECT_TRUE(result.environment_error);
    EXPECT_FALSE(result.document.has_value());
    EXPECT_NE(diagnostic(result, "AVC-IO-READ"), nullptr);
}

TEST(ConfigSource, JsonPointerProvenanceEscapesObjectKeys) {
    const SourceResult result = parse_app_source(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
x-paths: {"a/b~c": value}
)",
                                                 "paths.yaml");
    ASSERT_TRUE(result.ok());
    EXPECT_EQ(result.document->location_for("/x-paths/a~1b~0c").file,
              "paths.yaml");
    EXPECT_EQ(
        result.document->location_for("/x-paths/a~1b~0c/generated-child"),
        result.document->location_for("/x-paths/a~1b~0c"));
}

} // namespace
} // namespace avui::config::test
