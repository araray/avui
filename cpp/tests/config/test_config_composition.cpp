// Include composition and interpolation tests (AVUI-CFG-016…020/027).
#include <gtest/gtest.h>

#include <algorithm>
#include <atomic>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <string>
#include <string_view>
#include <system_error>

#include <avui/config/composition.hpp>

namespace avui::config::test {
namespace {

class TempTree {
  public:
    TempTree() {
        static std::atomic<std::uint64_t> counter{0};
        while (true) {
            const std::filesystem::path candidate =
                std::filesystem::temp_directory_path() /
                ("avui-m4-config-" + std::to_string(++counter));
            std::error_code error;
            if (std::filesystem::create_directory(candidate, error)) {
                root_ = candidate;
                break;
            }
            if (error &&
                error != std::make_error_code(std::errc::file_exists)) {
                throw std::filesystem::filesystem_error(
                    "cannot create AVUI config test directory", candidate,
                    error);
            }
        }
    }

    ~TempTree() {
        std::error_code error;
        std::filesystem::remove_all(root_, error);
    }

    std::filesystem::path path(std::string_view relative) const {
        return root_ / std::filesystem::path(relative);
    }

    std::filesystem::path write(std::string_view relative,
                                const std::string& contents) const {
        const std::filesystem::path destination = path(relative);
        std::filesystem::create_directories(destination.parent_path());
        std::ofstream stream(destination, std::ios::binary | std::ios::trunc);
        stream.write(contents.data(),
                     static_cast<std::streamsize>(contents.size()));
        stream.close();
        EXPECT_TRUE(stream.good());
        return destination;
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

TEST(ConfigComposition, ImportsDeepMergeReplaceAndNamespaceDeclarations) {
    TempTree tree;
    const std::filesystem::path child = tree.write("child.yaml", R"(
schema: avui.app/v1
application: {name: Child, id: com.example.child, profile: core}
providers:
  source: {type: static}
models:
  rows: {type: table, source: "provider:source"}
bindings:
  - {id: feed, source: "provider:source", target: "widget:status.text"}
themes:
  - {name: slate, styles: {}}
views:
  main:
    children:
      - {type: label, id: status, text: "provider:source"}
x-list: [child]
x-map: {from-child: true}
)");
    const std::filesystem::path root = tree.write("app.yaml", R"(
schema: avui.app/v1
application: {name: Root, id: com.example.root, profile: core}
imports:
  - {from: "file:child.yaml", as: metrics}
x-list: [root]
x-map: {from-root: true}
)");

    const SourceResult result = load_composed_app(root);
    ASSERT_TRUE(result.ok());
    const nlohmann::json& value = result.document->value;
    EXPECT_EQ(value["application"]["name"], "Root");
    EXPECT_TRUE(value["providers"].contains("metrics/source"));
    EXPECT_EQ(value["models"]["metrics/rows"]["source"],
              "provider:metrics/source");
    EXPECT_EQ(value["bindings"][0]["id"], "metrics/feed");
    EXPECT_EQ(value["bindings"][0]["source"], "provider:metrics/source");
    EXPECT_EQ(value["bindings"][0]["target"], "widget:metrics/status.text");
    EXPECT_EQ(value["themes"][0]["name"], "metrics/slate");
    EXPECT_EQ(value["views"]["metrics/main"]["children"][0]["id"],
              "metrics/status");
    EXPECT_EQ(value["x-list"], nlohmann::json::array({"root"}));
    EXPECT_EQ(value["x-map"],
              nlohmann::json({{"from-child", true}, {"from-root", true}}));

    const std::string provider_path = "/providers/metrics~1source/type";
    EXPECT_EQ(result.document->location_for(provider_path).file,
              child.string());
    ASSERT_EQ(result.document->import_chain_for(provider_path).size(), 1u);
    EXPECT_EQ(result.document->import_chain_for(provider_path)[0].file,
              root.string());
}

TEST(ConfigComposition, AppendTagConcatenatesAtEitherOverlayBoundary) {
    TempTree tree;
    tree.write("base.yaml", R"(
schema: avui.app/v1
application: {name: Base, id: com.example.base, profile: core}
x-values: [base]
)");
    tree.write("extra.yaml", R"(
schema: avui.app/v1
application: {name: Extra, id: com.example.extra, profile: core}
x-values: !append [extra]
)");
    const std::filesystem::path root = tree.write("app.yaml", R"(
schema: avui.app/v1
application: {name: Root, id: com.example.root, profile: core}
imports:
  - {from: base.yaml}
  - {from: extra.yaml}
x-values: !append [root]
)");

    const SourceResult result = load_composed_app(root);
    ASSERT_TRUE(result.ok());
    EXPECT_EQ(result.document->value["x-values"],
              nlohmann::json::array({"base", "extra", "root"}));
}

TEST(ConfigComposition, MergeTypeMismatchNamesBothSourceLocations) {
    TempTree tree;
    const std::filesystem::path child = tree.write("child.yaml", R"(
schema: avui.app/v1
application: {name: Child, id: com.example.child, profile: core}
x-shape: [one]
)");
    const std::filesystem::path root = tree.write("app.yaml", R"(
schema: avui.app/v1
application: {name: Root, id: com.example.root, profile: core}
imports: [{from: child.yaml}]
x-shape: {two: true}
)");

    const SourceResult result = load_composed_app(root);
    const Diagnostic* mismatch = diagnostic(result, "AVC-IMPORT-TYPE");
    ASSERT_NE(mismatch, nullptr);
    EXPECT_EQ(mismatch->object_path, "/x-shape");
    EXPECT_NE(mismatch->message.find(child.string()), std::string::npos);
    EXPECT_NE(mismatch->message.find(root.string()), std::string::npos);
}

TEST(ConfigComposition, ImportCycleReportsFullPathAndImportChain) {
    TempTree tree;
    const std::filesystem::path first = tree.write("first.yaml", R"(
schema: avui.app/v1
application: {name: First, id: com.example.first, profile: core}
imports: [{from: second.yaml}]
)");
    const std::filesystem::path second = tree.write("second.yaml", R"(
schema: avui.app/v1
application: {name: Second, id: com.example.second, profile: core}
imports: [{from: first.yaml}]
)");

    const SourceResult result = load_composed_app(first);
    const Diagnostic* cycle = diagnostic(result, "AVC-IMPORT-CYCLE");
    ASSERT_NE(cycle, nullptr);
    EXPECT_NE(cycle->message.find(first.string()), std::string::npos);
    EXPECT_NE(cycle->message.find(second.string()), std::string::npos);
    ASSERT_EQ(cycle->import_chain.size(), 2u);
    EXPECT_EQ(cycle->import_chain[0].file, first.string());
    EXPECT_EQ(cycle->import_chain[1].file, second.string());
    EXPECT_EQ(cycle->to_json()["import_chain"].size(), 2u);
}

TEST(ConfigComposition, ImportSourcesAndRootsAreClosedByDefault) {
    TempTree tree;
    const std::filesystem::path root = tree.write("nested/app.yaml", R"(
schema: avui.app/v1
application: {name: Root, id: com.example.root, profile: core}
imports:
  - {from: ../../outside.yaml}
  - {from: ""}
  - {from: "https://example.invalid/config.yaml"}
  - {from: "pkg:charts@^1.4", as: charts}
)");
    CompositionOptions options;
    options.file_roots = {tree.path("nested")};

    const SourceResult result = load_composed_app(root, options);
    EXPECT_EQ(diagnostic_count(result, "AVC-IMPORT-PATH"), 2u);
    EXPECT_NE(diagnostic(result, "AVC-IMPORT-NETWORK"), nullptr);
    EXPECT_NE(diagnostic(result, "AVC-IMPORT-PACKAGE"), nullptr);
}

TEST(ConfigComposition, ImportGraphHasIndependentDepthAndAggregateBounds) {
    TempTree tree;
    tree.write("child.yaml", R"(
schema: avui.app/v1
application: {name: Child, id: com.example.child, profile: core}
x-child: true
)");
    const std::filesystem::path root = tree.write("app.yaml", R"(
schema: avui.app/v1
application: {name: Root, id: com.example.root, profile: core}
imports: [{from: child.yaml}]
)");

    CompositionOptions depth_options;
    depth_options.max_import_depth = 0;
    const SourceResult depth = load_composed_app(root, depth_options);
    ASSERT_NE(diagnostic(depth, "AVC-IMPORT-LIMIT"), nullptr);
    EXPECT_NE(
        diagnostic(depth, "AVC-IMPORT-LIMIT")->message.find("depth ceiling"),
        std::string::npos);

    CompositionOptions byte_options;
    byte_options.max_expanded_bytes =
        std::filesystem::file_size(root) +
        std::filesystem::file_size(tree.path("child.yaml")) - 1;
    const SourceResult bytes = load_composed_app(root, byte_options);
    ASSERT_NE(diagnostic(bytes, "AVC-IMPORT-LIMIT"), nullptr);
    EXPECT_NE(diagnostic(bytes, "AVC-IMPORT-LIMIT")->message.find("bytes"),
              std::string::npos);
    ASSERT_TRUE(bytes.document.has_value());
    EXPECT_FALSE(bytes.document->value.contains("x-child"));
}

TEST(ConfigComposition, InterpolationIsTypedExplicitAndNonRecursive) {
    TempTree tree;
    const std::filesystem::path root = tree.write("app.yaml", R"(
schema: avui.app/v1
application: {name: Interpolation, id: com.example.interpolation, profile: core}
x-values:
  env_whole: "${env:USER_NAME}"
  arg_whole: "${arg:answer}"
  arg_object: "${arg:structured}"
  cfg_whole: "${cfg:x-values.arg_whole}"
  cfg_pointer: "${cfg:/x-values/arg_whole}"
  cfg_secret: "${cfg:x-values.secret}"
  cfg_secret_embedded: "copy ${cfg:x-values.secret}"
  copied_object: "${cfg:x-values.original_object}"
  embedded: "hello ${env:USER_NAME}; answer=${arg:answer}"
  fallback: "${env:ABSENT:-safe-default}"
  non_recursive: "${env:LITERAL_EXPRESSION}"
  original_object:
    nested: "${secret:vault/object-key}"
  secret: "${secret:vault/database/password}"
  secret_embedded: "token ${secret:vault/api-token}"
)");
    CompositionOptions options;
    options.arguments["answer"] = 42;
    options.arguments["structured"] = {{"nested", true}};
    options.environment =
        [](std::string_view name) -> std::optional<std::string> {
        if (name == "USER_NAME") {
            return "Ada";
        }
        if (name == "LITERAL_EXPRESSION") {
            return "${arg:answer}";
        }
        return std::nullopt;
    };

    const SourceResult result = load_composed_app(root, options);
    ASSERT_TRUE(result.ok());
    const nlohmann::json& values = result.document->value["x-values"];
    EXPECT_EQ(values["env_whole"], "Ada");
    EXPECT_EQ(values["arg_whole"], 42);
    EXPECT_TRUE(values["arg_whole"].is_number_integer());
    EXPECT_EQ(values["arg_object"], nlohmann::json({{"nested", true}}));
    EXPECT_EQ(values["cfg_whole"], 42);
    EXPECT_TRUE(values["cfg_whole"].is_number_integer());
    EXPECT_EQ(values["cfg_pointer"], 42);
    EXPECT_EQ(values["embedded"], "hello Ada; answer=42");
    EXPECT_EQ(values["fallback"], "safe-default");
    EXPECT_EQ(values["non_recursive"], "${arg:answer}");
    EXPECT_EQ(values["cfg_secret"], "${secret:vault/database/password}");
    EXPECT_EQ(values["cfg_secret_embedded"],
              "copy ${secret:vault/database/password}");
    EXPECT_EQ(values["copied_object"], values["original_object"]);
    EXPECT_EQ(values["secret"], "${secret:vault/database/password}");
    EXPECT_EQ(values["secret_embedded"], "token ${secret:vault/api-token}");
    EXPECT_EQ(result.document->secret_paths,
              (std::set<std::string>{
                  "/x-values/cfg_secret", "/x-values/cfg_secret_embedded",
                  "/x-values/copied_object/nested",
                  "/x-values/original_object/nested", "/x-values/secret",
                  "/x-values/secret_embedded"}));
    EXPECT_EQ(result.document->location_for("/x-values/arg_object/nested").file,
              root.string());
}

TEST(ConfigComposition, CfgInterpolationCycleReportsTheReferencePath) {
    TempTree tree;
    const std::filesystem::path root = tree.write("app.yaml", R"(
schema: avui.app/v1
application: {name: Cycle, id: com.example.cycle, profile: core}
x-a: "${cfg:x-b}"
x-b: "${cfg:x-a}"
)");

    const SourceResult result = load_composed_app(root);
    const Diagnostic* cycle = diagnostic(result, "AVC-INTERPOLATION-CYCLE");
    ASSERT_NE(cycle, nullptr);
    EXPECT_NE(cycle->message.find("/x-a -> /x-b -> /x-a"), std::string::npos);
}

TEST(ConfigComposition, FileInterpolationUsesOriginAndEnforcesItsBound) {
    TempTree tree;
    tree.write("component/payload.txt", "${arg:answer}");
    const std::filesystem::path child = tree.write("component/child.yaml", R"(
schema: avui.app/v1
application: {name: Child, id: com.example.child, profile: core}
x-file: "${file:payload.txt}"
)");
    const std::filesystem::path root = tree.write("app.yaml", R"(
schema: avui.app/v1
application: {name: Root, id: com.example.root, profile: core}
imports: [{from: component/child.yaml}]
)");
    CompositionOptions options;
    options.arguments["answer"] = 42;

    const SourceResult result = load_composed_app(root, options);
    ASSERT_TRUE(result.ok());
    EXPECT_EQ(result.document->value["x-file"], "${arg:answer}");
    EXPECT_EQ(std::filesystem::path(result.document->location_for("/x-file").file)
                  .make_preferred()
                  .string(),
              std::filesystem::path(child).make_preferred().string());

    options.max_interpolation_file_bytes = 4;
    const SourceResult bounded = load_composed_app(root, options);
    ASSERT_NE(diagnostic(bounded, "AVC-INTERPOLATION-FILE"), nullptr);
    EXPECT_FALSE(bounded.environment_error);

    std::string invalid_utf8;
    invalid_utf8.push_back(static_cast<char>(0xC0));
    invalid_utf8.push_back(static_cast<char>(0xAF));
    tree.write("component/payload.txt", invalid_utf8);
    options.max_interpolation_file_bytes = 64u * 1024u;
    const SourceResult invalid = load_composed_app(root, options);
    ASSERT_NE(diagnostic(invalid, "AVC-INTERPOLATION-FILE"), nullptr);
    EXPECT_NE(
        diagnostic(invalid, "AVC-INTERPOLATION-FILE")->message.find("UTF-8"),
        std::string::npos);
}

TEST(ConfigComposition, InterpolationFaultsAccumulateWithoutReadingSecrets) {
    TempTree tree;
    const std::filesystem::path root = tree.write("nested/app.yaml", R"(
schema: avui.app/v1
application: {name: Faults, id: com.example.faults, profile: core}
x-missing-env: "${env:ABSENT}"
x-missing-arg: "${arg:absent}"
x-missing-cfg: "${cfg:no.such.path}"
x-unknown: "${network:anywhere}"
x-traversal: "${file:../../outside.txt}"
x-secret: "${secret:missing-separator}"
x-syntax: "${env:}"
)");
    CompositionOptions options;
    options.environment = [](std::string_view) -> std::optional<std::string> {
        return std::nullopt;
    };

    const SourceResult result = load_composed_app(root, options);
    EXPECT_EQ(diagnostic_count(result, "AVC-INTERPOLATION-UNRESOLVED"), 3u);
    EXPECT_EQ(diagnostic_count(result, "AVC-INTERPOLATION-SOURCE"), 1u);
    EXPECT_EQ(diagnostic_count(result, "AVC-INTERPOLATION-PATH"), 1u);
    EXPECT_EQ(diagnostic_count(result, "AVC-INTERPOLATION-SYNTAX"), 2u);
    EXPECT_TRUE(result.document->secret_paths.empty());
    EXPECT_FALSE(result.environment_error);
}

} // namespace
} // namespace avui::config::test
