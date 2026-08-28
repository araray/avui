// Shared C++/Python config diagnostic corpus (AVUI-CFG-006).
#include <gtest/gtest.h>

#include <algorithm>
#include <atomic>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <map>
#include <optional>
#include <set>
#include <string>
#include <string_view>
#include <system_error>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/config/composition.hpp>
#include <avui/config/schema.hpp>
#include <avui/config/validation.hpp>

namespace avui::config::test {
namespace {

class ConformanceTree {
  public:
    ConformanceTree() {
        static std::atomic<std::uint64_t> counter{0};
        while (true) {
            const std::filesystem::path candidate =
                std::filesystem::temp_directory_path() /
                ("avui-config-conformance-" + std::to_string(++counter));
            std::error_code error;
            if (std::filesystem::create_directory(candidate, error)) {
                root_ = candidate;
                break;
            }
            if (error &&
                error != std::make_error_code(std::errc::file_exists)) {
                throw std::filesystem::filesystem_error(
                    "cannot create AVUI conformance directory", candidate,
                    error);
            }
        }
    }

    ~ConformanceTree() {
        std::error_code error;
        std::filesystem::remove_all(root_, error);
    }

    std::filesystem::path path(std::string_view relative) const {
        return root_ / std::filesystem::path(relative);
    }

    void write(std::string_view relative, const std::string& contents) const {
        const std::filesystem::path destination = path(relative);
        std::filesystem::create_directories(destination.parent_path());
        std::ofstream stream(destination, std::ios::binary | std::ios::trunc);
        stream.write(contents.data(),
                     static_cast<std::streamsize>(contents.size()));
        stream.close();
        ASSERT_TRUE(stream.good());
    }

  private:
    std::filesystem::path root_;
};

nlohmann::json read_corpus(std::string_view name) {
    const std::string path = std::string(AVUI_CONFIG_CONFORMANCE_DIR) + "/" +
                             std::string(name);
    std::ifstream stream(path, std::ios::binary);
    EXPECT_TRUE(stream.good()) << path;
    return nlohmann::json::parse(
        std::string{std::istreambuf_iterator<char>(stream),
                    std::istreambuf_iterator<char>()});
}

TEST(ConfigConformance, SharedStagesOneThroughFiveDiagnosticCodes) {
    const nlohmann::json corpus = read_corpus("stages_1_5.json");
    ASSERT_EQ(corpus.at("schema"), "avui.config-conformance/v1");

    for (const auto& test_case : corpus.at("cases")) {
        SCOPED_TRACE(test_case.at("name").get<std::string>());
        SourceResult parsed =
            parse_app_source(test_case.at("source").get<std::string>(),
                             test_case.at("name").get<std::string>() + ".yaml");
        std::vector<std::string> actual;
        for (const Diagnostic& diagnostic : parsed.diagnostics) {
            actual.push_back(diagnostic.code);
        }
        if (parsed.document.has_value()) {
            SourceResult structural =
                validate_app_structure(std::move(*parsed.document));
            for (const Diagnostic& diagnostic : structural.diagnostics) {
                actual.push_back(diagnostic.code);
            }
        }
        std::vector<std::string> expected =
            test_case.at("codes").get<std::vector<std::string>>();
        std::sort(actual.begin(), actual.end());
        std::sort(expected.begin(), expected.end());
        EXPECT_EQ(actual, expected);
    }
}

TEST(ConfigConformance, SharedStagesThreeAndFourCompositionBehavior) {
    const nlohmann::json corpus = read_corpus("stages_3_4.json");
    ASSERT_EQ(corpus.at("schema"), "avui.config-conformance/v1");

    for (const auto& test_case : corpus.at("cases")) {
        SCOPED_TRACE(test_case.at("name").get<std::string>());
        ConformanceTree tree;
        for (const auto& [relative, contents] :
             test_case.at("files").items()) {
            tree.write(relative, contents.get<std::string>());
        }

        CompositionOptions options;
        if (test_case.contains("arguments")) {
            options.arguments = test_case.at("arguments")
                                    .get<std::map<std::string,
                                                  nlohmann::json>>();
        }
        const std::map<std::string, std::string> environment =
            test_case.value("environment",
                            nlohmann::json::object())
                .get<std::map<std::string, std::string>>();
        options.environment =
            [environment](std::string_view name)
            -> std::optional<std::string> {
            const auto found = environment.find(std::string(name));
            return found == environment.end()
                       ? std::nullopt
                       : std::optional<std::string>(found->second);
        };

        const SourceResult result = load_composed_app(
            tree.path(test_case.at("root").get<std::string>()), options);
        std::vector<std::string> actual;
        for (const Diagnostic& diagnostic : result.diagnostics) {
            actual.push_back(diagnostic.code);
        }
        std::vector<std::string> expected =
            test_case.at("codes").get<std::vector<std::string>>();
        std::sort(actual.begin(), actual.end());
        std::sort(expected.begin(), expected.end());
        EXPECT_EQ(actual, expected);

        if (test_case.contains("values")) {
            ASSERT_TRUE(result.document.has_value());
            for (const auto& [object_path, value] :
                 test_case.at("values").items()) {
                EXPECT_EQ(result.document->value.at(
                              nlohmann::json::json_pointer(object_path)),
                          value);
            }
            std::vector<std::string> actual_secrets{
                result.document->secret_paths.begin(),
                result.document->secret_paths.end()};
            std::vector<std::string> expected_secrets =
                test_case.value("secret_paths",
                                nlohmann::json::array())
                    .get<std::vector<std::string>>();
            std::sort(actual_secrets.begin(), actual_secrets.end());
            std::sort(expected_secrets.begin(), expected_secrets.end());
            EXPECT_EQ(actual_secrets, expected_secrets);
        }
    }
}

TEST(ConfigConformance, SharedStagesSixAndSevenRegistryReferenceBehavior) {
    const nlohmann::json corpus = read_corpus("stages_6_7.json");
    ASSERT_EQ(corpus.at("schema"), "avui.config-conformance/v1");

    for (const auto& test_case : corpus.at("cases")) {
        SCOPED_TRACE(test_case.at("name").get<std::string>());
        SourceResult parsed =
            parse_app_source(test_case.at("source").get<std::string>(),
                             test_case.at("name").get<std::string>() +
                                 ".yaml");
        ASSERT_TRUE(parsed.document.has_value());

        RegistryValidationOptions options;
        if (test_case.contains("profile_override")) {
            options.profile_override =
                test_case.at("profile_override").get<std::string>();
        }
        options.max_diagnostics =
            test_case.value("max_diagnostics", 256u);
        if (test_case.contains("plugin_names")) {
            for (const auto& name : test_case.at("plugin_names")) {
                options.catalog.plugin_names.insert(name.get<std::string>());
            }
        }
        if (test_case.contains("widget_slots")) {
            for (const auto& [type, slots] :
                 test_case.at("widget_slots").items()) {
                options.catalog.widget_types.insert(type);
                options.catalog.widget_slots[type] =
                    slots.get<std::set<std::string>>();
            }
        }

        SourceResult registry =
            validate_app_registry(std::move(*parsed.document), options);
        ASSERT_TRUE(registry.document.has_value());
        SourceResult references =
            validate_app_references(std::move(*registry.document), options);
        std::vector<std::string> actual;
        for (const Diagnostic& diagnostic : registry.diagnostics) {
            actual.push_back(diagnostic.code);
        }
        for (const Diagnostic& diagnostic : references.diagnostics) {
            actual.push_back(diagnostic.code);
        }
        std::vector<std::string> expected =
            test_case.at("codes").get<std::vector<std::string>>();
        std::sort(actual.begin(), actual.end());
        std::sort(expected.begin(), expected.end());
        EXPECT_EQ(actual, expected);
    }
}

TEST(ConfigConformance, SharedStageEightSemanticBehavior) {
    const nlohmann::json corpus = read_corpus("stage_8.json");
    ASSERT_EQ(corpus.at("schema"), "avui.config-conformance/v1");

    for (const auto& test_case : corpus.at("cases")) {
        SCOPED_TRACE(test_case.at("name").get<std::string>());
        SourceResult parsed =
            parse_app_source(test_case.at("source").get<std::string>(),
                             test_case.at("name").get<std::string>() +
                                 ".yaml");
        ASSERT_TRUE(parsed.document.has_value());
        SemanticValidationOptions options;
        options.strict = test_case.value("strict", false);
        options.max_diagnostics =
            test_case.value("max_diagnostics", 256u);
        const SourceResult result = validate_app_semantics(
            std::move(*parsed.document), options);
        std::vector<std::string> actual;
        for (const Diagnostic& diagnostic : result.diagnostics) {
            actual.push_back(diagnostic.code);
        }
        std::vector<std::string> expected =
            test_case.at("codes").get<std::vector<std::string>>();
        std::sort(actual.begin(), actual.end());
        std::sort(expected.begin(), expected.end());
        EXPECT_EQ(actual, expected);
    }
}

TEST(ConfigConformance, SharedStageNineSecurityBehavior) {
    const nlohmann::json corpus = read_corpus("stage_9.json");
    ASSERT_EQ(corpus.at("schema"), "avui.config-conformance/v1");

    for (const auto& test_case : corpus.at("cases")) {
        SCOPED_TRACE(test_case.at("name").get<std::string>());
        SourceResult parsed =
            parse_app_source(test_case.at("source").get<std::string>(),
                             test_case.at("name").get<std::string>() +
                                 ".yaml");
        ASSERT_TRUE(parsed.document.has_value());
        if (test_case.contains("secret_paths")) {
            for (const auto& path : test_case.at("secret_paths")) {
                parsed.document->secret_paths.insert(path.get<std::string>());
            }
        }
        if (test_case.contains("classification")) {
            EXPECT_EQ(classify_app_security(*parsed.document).to_json(),
                      test_case.at("classification"));
        }

        SecurityValidationOptions options;
        const std::string trust =
            test_case.value("trust", std::string("inspect-only"));
        if (trust == "restricted") {
            options.trust = TrustStance::Restricted;
        } else if (trust == "trusted") {
            options.trust = TrustStance::Trusted;
        }
        if (test_case.contains("profile_override")) {
            options.profile_override =
                test_case.at("profile_override").get<std::string>();
        }
        if (test_case.contains("granted_capabilities")) {
            options.granted_capabilities =
                test_case.at("granted_capabilities")
                    .get<std::set<std::string>>();
        }
        options.no_shell = test_case.value("no_shell", false);
        options.check_file_permissions = false;
        options.max_diagnostics =
            test_case.value("max_diagnostics", 256u);

        const SourceResult result = validate_app_security(
            std::move(*parsed.document), options);
        std::vector<std::string> actual;
        for (const Diagnostic& diagnostic : result.diagnostics) {
            actual.push_back(diagnostic.code);
        }
        std::vector<std::string> expected =
            test_case.at("codes").get<std::vector<std::string>>();
        std::sort(actual.begin(), actual.end());
        std::sort(expected.begin(), expected.end());
        EXPECT_EQ(actual, expected);
    }
}

TEST(ConfigConformance, SharedStageTenConstructionBehavior) {
    const nlohmann::json corpus = read_corpus("stage_10.json");
    ASSERT_EQ(corpus.at("schema"), "avui.config-conformance/v1");

    for (const auto& test_case : corpus.at("cases")) {
        SCOPED_TRACE(test_case.at("name").get<std::string>());
        SourceResult parsed =
            parse_app_source(test_case.at("source").get<std::string>(),
                             test_case.at("name").get<std::string>() +
                                 ".yaml");
        ASSERT_TRUE(parsed.document.has_value());

        ConstructionPlanOptions options;
        if (test_case.contains("profile_override")) {
            options.profile_override =
                test_case.at("profile_override").get<std::string>();
        }
        options.strict_unknown_keys =
            test_case.value("strict_unknown_keys", false);
        options.max_diagnostics =
            test_case.value("max_diagnostics", 256u);
        if (test_case.contains("add_widget_types")) {
            for (const auto& type : test_case.at("add_widget_types")) {
                options.catalog.widget_types.insert(type.get<std::string>());
            }
        }
        if (test_case.contains("remove_widget_schemas")) {
            for (const auto& type :
                 test_case.at("remove_widget_schemas")) {
                options.catalog.widget_config_schemas.erase(
                    type.get<std::string>());
            }
        }

        const ConstructionResult result = build_app_construction_plan(
            std::move(*parsed.document), options);
        std::vector<std::string> actual;
        for (const Diagnostic& diagnostic : result.source.diagnostics) {
            actual.push_back(diagnostic.code);
        }
        std::vector<std::string> expected =
            test_case.at("codes").get<std::vector<std::string>>();
        std::sort(actual.begin(), actual.end());
        std::sort(expected.begin(), expected.end());
        EXPECT_EQ(actual, expected);

        ASSERT_TRUE(result.plan.has_value());
        if (test_case.contains("plan_values")) {
            for (const auto& [object_path, value] :
                 test_case.at("plan_values").items()) {
                EXPECT_EQ(result.plan->value.at(
                              nlohmann::json::json_pointer(object_path)),
                          value);
            }
        }
    }
}

} // namespace
} // namespace avui::config::test
