// Semantic/lint validation tests (Table 8.8 stage 8, AVUI-CFG-031).
#include <gtest/gtest.h>

#include <algorithm>
#include <string>
#include <string_view>

#include <avui/config/validation.hpp>

namespace avui::config::test {
namespace {

SourceResult semantic_validate(std::string_view source,
                               SemanticValidationOptions options = {}) {
    SourceResult parsed = parse_app_source(source, "semantic-test.yaml");
    if (!parsed.document.has_value()) {
        return parsed;
    }
    return validate_app_semantics(std::move(*parsed.document),
                                  std::move(options));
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

TEST(ConfigSemantic, SuppressionsAndStrictPromotionComeFromCatalogIds) {
    constexpr std::string_view source = R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
settings: {lint: {disable: [AVL-PROVIDER-UNUSED]}}
providers: {unused: {type: static, value: 1}}
views: {main: {children: [{type: label, id: status}]}}
)";
    const SourceResult ordinary = semantic_validate(source);
    EXPECT_EQ(diagnostic_count(ordinary, "AVL-PROVIDER-UNUSED"), 0u);
    ASSERT_EQ(diagnostic_count(ordinary, "AVL-FOCUS-NONE"), 1u);
    EXPECT_EQ(diagnostic(ordinary, "AVL-FOCUS-NONE")->severity,
              DiagnosticSeverity::Warning);
    EXPECT_TRUE(ordinary.ok());

    SemanticValidationOptions strict;
    strict.strict = true;
    const SourceResult promoted = semantic_validate(source, strict);
    ASSERT_EQ(diagnostic_count(promoted, "AVL-FOCUS-NONE"), 1u);
    EXPECT_EQ(diagnostic(promoted, "AVL-FOCUS-NONE")->severity,
              DiagnosticSeverity::Error);
    EXPECT_FALSE(promoted.ok());
}

TEST(ConfigSemantic, ProviderUsageAndStalePairingAreDistinguished) {
    const SourceResult result = semantic_validate(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers:
  used: {type: static, value: 1}
  unused: {type: static, value: 2}
models: {state: {type: scalar}}
bindings: [{id: feed, source: "provider:used", target: "model:state"}]
)");
    ASSERT_EQ(diagnostic_count(result, "AVL-PROVIDER-UNUSED"), 1u);
    EXPECT_NE(diagnostic(result, "AVL-PROVIDER-UNUSED")->message.find("unused"),
              std::string::npos);
    ASSERT_EQ(diagnostic_count(result, "AVL-PROVIDER-NO-STALE-POLICY"), 1u);
    EXPECT_EQ(diagnostic(result, "AVL-PROVIDER-NO-STALE-POLICY")->severity,
              DiagnosticSeverity::Info);
}

TEST(ConfigSemantic, DuplicateHotkeysRequireOverlappingScope) {
    const SourceResult disjoint = semantic_validate(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
keymaps:
  - {key: s, command: "command:table.sort", when: "state:enabled"}
  - {key: s, command: "command:text.copy", when: "state:disabled"}
)");
    EXPECT_EQ(diagnostic_count(disjoint, "AVL-HOTKEY-DUPLICATE"), 0u);

    const SourceResult overlap = semantic_validate(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
keymaps:
  - {key: s, command: "command:table.sort", when: "state:focused"}
  - {key: s, command: "command:text.cut", when: "state:focused"}
)");
    EXPECT_EQ(diagnostic_count(overlap, "AVL-HOTKEY-DUPLICATE"), 1u);
}

TEST(ConfigSemantic, CommandChainsMustReachARegisteredHandler) {
    const SourceResult result = semantic_validate(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
commands:
  good: {command: "command:table.sort"}
  alias: {command: "command:good"}
  cycle-a: {command: "command:cycle-b"}
  cycle-b: {command: "command:cycle-a"}
)");
    EXPECT_EQ(diagnostic_count(result, "AVL-COMMAND-NO-HANDLER"), 2u);
}

TEST(ConfigSemantic, CommandFormsAndBoundedParallelismAreValidated) {
    const SourceResult result = semantic_validate(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers:
  missing: {type: command}
  ambiguous: {type: command, argv: [/bin/true], cmd: /bin/true}
  shell-mix: {type: command, shell: true, argv: [/bin/true], cmd: /bin/true}
  unbounded: {type: command, argv: [/bin/true], overlap: parallel}
  bad-tokenization: {type: command, cmd: "echo value > output"}
)");
    EXPECT_EQ(diagnostic_count(result, "AVC-SEMANTIC-EXECUTION"), 5u);
    EXPECT_EQ(diagnostic_count(result, "AVL-COMMAND-SHELL"), 1u);
}

TEST(ConfigSemantic, BindingCrossFieldRulesAccumulate) {
    const SourceResult result = semantic_validate(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers: {source: {type: static, value: []}}
models: {rows: {type: table}}
bindings:
  - {id: duplicate, source: "provider:source", target: "model:rows", on_null: fallback}
  - id: duplicate
    source: "provider:source"
    target: "model:rows"
    merge: upsert
    update: {mode: sample-every-N}
)");
    EXPECT_EQ(diagnostic_count(result, "AVC-SEMANTIC-DUPLICATE"), 1u);
    EXPECT_EQ(diagnostic_count(result, "AVC-SEMANTIC-BINDING"), 3u);
}

TEST(ConfigSemantic, TableWithoutStableModelKeyUsesCatalogWarning) {
    const SourceResult result = semantic_validate(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: dashboard}
models: {rows: {type: table}}
views:
  main:
    children: [{type: table, id: grid, model: "model:rows"}]
)");
    EXPECT_EQ(diagnostic_count(result, "AVL-TABLE-NO-KEY"), 1u);
    EXPECT_EQ(diagnostic_count(result, "AVL-FOCUS-NONE"), 0u);
}

TEST(ConfigSemantic, InlineSecretHeuristicSkipsReferencesAndExtensions) {
    const SourceResult result = semantic_validate(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers:
  source:
    type: static
    value: 1
    env:
      API_TOKEN: inline-value
      PASSWORD: "${secret:vault/password}"
x-vendor: {access_token: intentionally-opaque}
)");
    ASSERT_EQ(diagnostic_count(result, "AVL-SECRET-INLINE"), 1u);
    EXPECT_EQ(diagnostic(result, "AVL-SECRET-INLINE")->object_path,
              "/providers/source/env/API_TOKEN");

    SourceResult parsed = parse_app_source(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers:
  source: {type: static, value: 1, env: {AUTH_TOKEN: "Bearer ${secret:vault/token}"}}
)");
    ASSERT_TRUE(parsed.document.has_value());
    parsed.document->secret_paths.insert("/providers/source/env/AUTH_TOKEN");
    const SourceResult marked =
        validate_app_semantics(std::move(*parsed.document));
    EXPECT_EQ(diagnostic_count(marked, "AVL-SECRET-INLINE"), 0u);
}

TEST(ConfigSemantic, UnknownLintSuppressionIsAStableError) {
    const SourceResult result = semantic_validate(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
settings: {lint: {disable: [AVL-NOT-REAL]}}
)");
    EXPECT_EQ(diagnostic_count(result, "AVC-SEMANTIC-LINT"), 1u);
}

TEST(ConfigSemantic, ViewCompositionIsExclusive) {
    const SourceResult result = semantic_validate(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views:
  main:
    children: [{type: button, id: action}]
    slots:
      body:
        type: scroll-view
        id: scroller
        children:
          - {type: button, id: one}
          - {type: button, id: two}
)");
    EXPECT_EQ(diagnostic_count(result, "AVC-SEMANTIC-TREE"), 2u);
}

TEST(ConfigSemantic, StructurallyInvalidValuesDoNotCrashLaterStage) {
    const SourceResult result = semantic_validate(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers:
  job: {type: command, shell: wrong, overlap: 42, argv: nope}
bindings: [{id: b, source: 42, target: false, on_null: 7}]
keymaps: [{key: 7, command: false}]
)");
    EXPECT_TRUE(result.document.has_value());
}

} // namespace
} // namespace avui::config::test
