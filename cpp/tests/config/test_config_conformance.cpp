// Shared C++/Python config diagnostic corpus (AVUI-CFG-006).
#include <gtest/gtest.h>

#include <algorithm>
#include <fstream>
#include <iterator>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/config/schema.hpp>

namespace avui::config::test {
namespace {

TEST(ConfigConformance, SharedStagesOneThroughFiveDiagnosticCodes) {
    const std::string path =
        std::string(AVUI_CONFIG_CONFORMANCE_DIR) + "/stages_1_5.json";
    std::ifstream stream(path, std::ios::binary);
    ASSERT_TRUE(stream.good()) << path;
    const nlohmann::json corpus = nlohmann::json::parse(
        std::string{std::istreambuf_iterator<char>(stream),
                    std::istreambuf_iterator<char>()});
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

} // namespace
} // namespace avui::config::test
