// Custom-widget conformance kit tests — AVUI-WID-035 (file 05 §6.5.1).
//
// Two build modes over one fixture:
//   - default: a GoogleTest suite that validates each conformance clause and
//     the aggregate canonical result document (registered by the integrator
//     in cpp/tests/CMakeLists.txt);
//   - `-DAVUI_WIDGET_CONFORMANCE_STANDALONE`: a command binary whose main()
//     runs the full fixture and emits the canonical machine-readable result
//     `avui.widget-conformance/v1` on stdout (exit 0 pass / 1 fail) — the
//     "one command" acceptance path while the suite is unregistered.
//
// The shared ordered check catalog is validated against
// tests/widget/widget_conformance_checks.json (AVUI_CONFORMANCE_DATA_DIR).
#include <gtest/gtest.h>

#include <iostream>
#include <string>
#include <vector>

#include "widget_conformance.hpp"

namespace {

using namespace avui;
using namespace avui::widget::conformance;

TEST(WidgetConformance, SharedCheckCatalogMatchesTheCrossRuntimeFixture) {
  EXPECT_NO_THROW(validate_catalog());
}

TEST(WidgetConformance, RegistrationAndConstructionMetadata) {
  WidgetRegistry registry = make_registry();
  ConformanceSparkline *widget = nullptr;
  const auto result = registry.create(kWidgetName, make_widget_config());
  ASSERT_NE(result, nullptr);
  widget = static_cast<ConformanceSparkline *>(result.get());
  EXPECT_EQ(widget->id(), kStableId);
  EXPECT_EQ(widget->type_name(), kWidgetTypeName);
  const RegistrationResult duplicate =
      registry.add(make_registration("plugin:other"));
  EXPECT_FALSE(duplicate.ok);
  EXPECT_NE(duplicate.diagnostic.find("plugin:other"), std::string::npos);
  EXPECT_NE(duplicate.diagnostic.find("app"), std::string::npos);
}

TEST(WidgetConformance, FullFixturePasses) {
  const nlohmann::json result = run_widget_conformance();
  EXPECT_EQ(result["schema"], kSchemaId);
  EXPECT_EQ(result["runtime"], kRuntime);
  EXPECT_EQ(result["status"], "pass") << result.dump(2);
  EXPECT_EQ(result["failed"], 0);
  const auto &checks = result["checks"];
  const auto &catalog = check_catalog();
  ASSERT_EQ(checks.size(), catalog.size());
  for (std::size_t index = 0; index < catalog.size(); ++index) {
    EXPECT_EQ(checks[index]["id"], catalog[index].first);
    EXPECT_TRUE(checks[index]["passed"].get<bool>())
        << catalog[index].first << ": "
        << checks[index]["detail"].get<std::string>();
  }
}

TEST(WidgetConformance, ResultDocumentIsCanonicalMachineReadable) {
  const nlohmann::json result = run_widget_conformance();
  // nlohmann objects iterate in key (std::map) order, so dump() is the
  // canonical form: sorted keys, no insignificant whitespace.
  const std::string canonical = result.dump();
  EXPECT_EQ(canonical, nlohmann::json::parse(canonical).dump());
  const auto &catalog = check_catalog();
  const auto &checks = result["checks"];
  ASSERT_EQ(checks.size(), catalog.size());
  for (std::size_t index = 0; index < catalog.size(); ++index) {
    EXPECT_EQ(checks[index]["description"], catalog[index].second);
  }
}

} // namespace

#if defined(AVUI_WIDGET_CONFORMANCE_STANDALONE)

// The "one command" acceptance path: emit the canonical result document.
int main() {
  try {
    const nlohmann::json result = run_widget_conformance();
    std::cout << result.dump() << "\n";
    return result["status"] == "pass" ? 0 : 1;
  } catch (const std::exception &error) {
    std::cerr << "avui widget-conformance: " << error.what() << "\n";
    return 2;
  }
}

#endif
