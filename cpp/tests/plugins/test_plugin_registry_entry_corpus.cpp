// Native conformance against the shared nine-kind registry-entry corpus
// (tests/plugins/, frozen by B03-P0; AVUI-PLG-001…007, 012…015, 022;
// AVUI-MAINT-002; ADR-0006 D1).
//
// The corpus is implementation-neutral: both realizations (P2/P3) consume
// this exact set. These tests prove the native validator accepts every
// valid fixture, rejects every hostile fixture naming at least the declared
// violation classes, reproduces canonical bytes for accepted entries, and
// replays the frozen duplicate/override scenario with the required
// both-origin and replaced/replacing diagnostics.
//
// This file is NOT CMake-registered (integrator-owned central list); it is
// built and run with the manual focused-test link:
//   g++ -std=c++17 -I cpp/include $(pkg-config --cflags nlohmann_json)
//     cpp/tests/plugins/test_plugin_registry_entry_corpus.cpp
//     cpp/src/plugins/entry.cpp cpp/src/plugins/semver.cpp
//     build-P3-scratch/libavui_core.a -lgtest -lgtest_main -pthread
//
// The explicit -std=c++17 link is the C++17-floor witness (AVUI-CPP-001):
// core headers and libavui_core.a stay C++17-buildable, with newer
// language facilities available only as gated optional extensions.
#include <avui/plugins/entry.hpp>
#include <avui/plugins/manager.hpp>
#include <avui/plugins/registry.hpp>

#include <gtest/gtest.h>

#ifndef AVUI_PLUGINS_CORPUS_DIR
#define AVUI_PLUGINS_CORPUS_DIR "../../tests/plugins"
#endif

#include <fstream>
#include <optional>
#include <set>
#include <sstream>
#include <string>
#include <vector>

namespace {

nlohmann::json read_json(const std::string &path) {
  std::ifstream stream(path, std::ios::binary);
  if (!stream) {
    throw std::runtime_error("missing corpus file: " + path);
  }
  std::ostringstream buffer;
  buffer << stream.rdbuf();
  return nlohmann::json::parse(buffer.str());
}

std::string read_bytes(const std::string &path) {
  std::ifstream stream(path, std::ios::binary);
  if (!stream) {
    throw std::runtime_error("missing corpus file: " + path);
  }
  std::ostringstream buffer;
  buffer << stream.rdbuf();
  return buffer.str();
}

const char *corpus_root() { return AVUI_PLUGINS_CORPUS_DIR; }

std::string corpus_path(const std::string &relative) {
  return std::string(corpus_root()) + "/" + relative;
}

std::vector<nlohmann::json> manifest_cases(const char *expect) {
  const nlohmann::json manifest = read_json(corpus_path("manifest.json"));
  std::vector<nlohmann::json> cases;
  for (const auto &entry : manifest.at("cases")) {
    if (entry.at("expect").get<std::string>() == expect) {
      cases.push_back(entry);
    }
  }
  return cases;
}

using avui::plugins::registry_kind_from_spelling;
using avui::plugins::RegistryKind;
using avui::plugins::validate_entry_document;

} // namespace

TEST(RegistryEntryCorpus, EveryValidCaseIsAcceptedAndRoundTripsCanonically) {
  for (const auto &case_entry : manifest_cases("valid")) {
    const std::string path =
        corpus_path(case_entry.at("path").get<std::string>());
    const nlohmann::json document = read_json(path);
    const std::vector<std::string> violations =
        validate_entry_document(document);
    ASSERT_TRUE(violations.empty())
        << path << " rejected as: "
        << (violations.empty() ? std::string() : violations.front());
    const avui::plugins::RegistryEntry entry =
        avui::plugins::entry_from_json(document);
    // Canonical byte parity: the accepted entry re-serializes to exactly
    // the corpus bytes (sorted keys, compact separators, closed members).
    const nlohmann::json projected = avui::plugins::entry_to_json(entry);
    EXPECT_EQ(projected.dump() + "\n", read_bytes(path)) << path;
  }
}

TEST(RegistryEntryCorpus, ValidCasesCoverAllNineKinds) {
  std::set<std::string> kinds;
  for (const auto &case_entry : manifest_cases("valid")) {
    for (const auto &kind_spelling : case_entry.at("kinds")) {
      kinds.insert(kind_spelling.get<std::string>());
    }
  }
  EXPECT_EQ(kinds.size(), 9u)
      << "the corpus valid set must cover the normative nine kinds";
  RegistryKind kind = RegistryKind::Widgets;
  for (const std::string &spelling : kinds) {
    EXPECT_TRUE(registry_kind_from_spelling(spelling, kind)) << spelling;
  }
}

TEST(RegistryEntryCorpus, EveryInvalidCaseIsRejectedWithDeclaredClasses) {
  const nlohmann::json manifest = read_json(corpus_path("manifest.json"));
  std::set<std::string> declared_rules;
  for (const std::string &rule : manifest.at("ruleIds")) {
    declared_rules.insert(rule);
  }
  const auto invalid = manifest_cases("invalid");
  ASSERT_FALSE(invalid.empty()) << "corpus must carry hostile fixtures";
  for (const auto &case_entry : invalid) {
    const std::string path =
        corpus_path(case_entry.at("path").get<std::string>());
    const nlohmann::json document = read_json(path);
    const std::vector<std::string> violations =
        validate_entry_document(document);
    ASSERT_FALSE(violations.empty())
        << path << " unexpectedly validated against the closed rules";
    // Every declared violation class is named by the native rejection.
    std::set<std::string> reported(violations.begin(), violations.end());
    for (const std::string &declared : case_entry.at("ruleIds")) {
      EXPECT_TRUE(reported.count(declared) > 0)
          << path << " did not report declared violation class " << declared;
      EXPECT_TRUE(declared_rules.count(declared) > 0)
          << path << " declares an unknown rule id " << declared;
    }
    // entry_from_json refuses every invalid document.
    EXPECT_THROW(avui::plugins::entry_from_json(document),
                 std::invalid_argument)
        << path;
  }
}

TEST(RegistryEntryCorpus, DuplicateOverrideScenarioFreezesOutcomes) {
  const nlohmann::json manifest = read_json(corpus_path("manifest.json"));
  bool ran_scenario = false;
  for (const auto &scenario_ref : manifest.at("scenarios")) {
    ASSERT_EQ(scenario_ref.at("id").get<std::string>(), "duplicate-override");
    const nlohmann::json scenario =
        read_json(corpus_path(scenario_ref.at("path").get<std::string>()));
    ASSERT_EQ(scenario.at("schema").get<std::string>(),
              "avui.plugin-scenario/v1");
    avui::plugins::PluginRegistry registry(RegistryKind::Widgets);
    std::optional<avui::plugins::OverrideRecord> override_record;
    for (const auto &step : scenario.at("steps")) {
      const std::string outcome = step.at("outcome").get<std::string>();
      const std::string case_path =
          corpus_path(step.at("case").get<std::string>());
      const nlohmann::json document = read_json(case_path);
      ASSERT_TRUE(validate_entry_document(document).empty()) << case_path;
      avui::plugins::RegistryEntry entry =
          avui::plugins::entry_from_json(document);
      if (outcome == "registered") {
        const avui::plugins::RegistrationResult result = registry.add(entry);
        ASSERT_TRUE(result.ok) << case_path << ": " << result.diagnostic;
        EXPECT_TRUE(result.code.empty());
        EXPECT_TRUE(registry.is_registered(entry.name));
      } else if (outcome == "duplicate-rejected") {
        const avui::plugins::RegistrationResult result = registry.add(entry);
        ASSERT_FALSE(result.ok) << case_path;
        EXPECT_EQ(result.code, "registry.duplicate");
        // The failure must name both origins, and the scenario guarantees
        // the two origins are distinguishable.
        const nlohmann::json existing = read_json(
            corpus_path(scenario.at("steps")[0].at("case").get<std::string>()));
        EXPECT_NE(existing.at("origin"), document.at("origin"));
        EXPECT_NE(result.diagnostic.find("com.acme.avui.sparkline"),
                  std::string::npos)
            << result.diagnostic;
        EXPECT_NE(result.diagnostic.find("/opt/acme/plugins"),
                  std::string::npos)
            << result.diagnostic;
        // A rejected registration leaves the registry unchanged.
        const avui::plugins::RegisteredEntry *slot =
            registry.lookup(entry.name);
        ASSERT_NE(slot, nullptr);
        EXPECT_EQ(
            slot->entry.version,
            read_json(
                corpus_path(
                    scenario.at("steps")[0].at("case").get<std::string>()))
                .at("version")
                .get<std::string>());
      } else if (outcome == "overridden") {
        ASSERT_TRUE(entry.override_acknowledged) << case_path;
        avui::plugins::OverrideRecord record;
        const avui::plugins::RegistrationResult result =
            registry.override_existing(entry, {}, record);
        ASSERT_TRUE(result.ok) << case_path << ": " << result.diagnostic;
        EXPECT_EQ(result.code, "registry.overridden");
        // The diagnostic identifies the replaced and the replacing entry
        // (name, version, origin) — AVUI-PLG-006. The rejected duplicate
        // left the registry holding the first registration (1.0.0), so the
        // override replaces 1.0.0 -> 1.1.0 with both origins spelled.
        EXPECT_NE(result.diagnostic.find("1.0.0"), std::string::npos)
            << result.diagnostic;
        EXPECT_NE(result.diagnostic.find("1.1.0"), std::string::npos)
            << result.diagnostic;
        EXPECT_NE(result.diagnostic.find("/opt/acme/plugins/updated"),
                  std::string::npos)
            << result.diagnostic;
        EXPECT_EQ(record.replaced_version, "1.0.0");
        EXPECT_EQ(record.replacing_version, "1.1.0");
        EXPECT_EQ(record.replaced_origin,
                  "com.acme.avui.sparkline@/opt/acme/plugins");
        EXPECT_EQ(record.replacing_origin,
                  "com.acme.avui.sparkline@/opt/acme/plugins/updated");
        override_record = record;
      } else {
        FAIL() << "unknown scenario outcome " << outcome;
      }
    }
    ASSERT_TRUE(override_record.has_value());
    ran_scenario = true;
  }
  EXPECT_TRUE(ran_scenario);
}

TEST(RegistryEntryCorpus, IsolatedClaimRegistersAsDocumentButIsRefusedAtLoad) {
  // ADR-0006 D1: `out-of-process-isolated` is a qualification claim. The
  // document itself is valid (the schema reserves the classification), but
  // a conformant 1.0 build refuses the registration with a structured error
  // naming the entry, its origin, and the reason, while still listing the
  // refused entry through inspection.
  const auto valid = manifest_cases("valid");
  const nlohmann::json *isolated = nullptr;
  for (const auto &case_entry : valid) {
    if (case_entry.at("id").get<std::string>() ==
        "provider-example-agent-bridge-isolated") {
      isolated = &case_entry;
    }
  }
  ASSERT_NE(isolated, nullptr);
  const nlohmann::json document =
      read_json(corpus_path(isolated->at("path").get<std::string>()));
  ASSERT_TRUE(validate_entry_document(document).empty());

  avui::plugins::AdmissionPolicy policy;
  policy.framework_version = "1.0.0";
  policy.granted_capabilities = {"network.http"};
  policy.trusted_packages = {"com.example.avui.bridge"};
  avui::plugins::PluginManager manager(policy);
  const avui::plugins::RegistrationOutcome outcome =
      manager.register_document(document);
  ASSERT_FALSE(outcome.ok);
  EXPECT_EQ(outcome.code, "plugin.out-of-process-unsupported");
  ASSERT_TRUE(outcome.error.has_value());
  EXPECT_EQ(outcome.error->code(), "plugin.out-of-process-unsupported");
  // Names the entry, its origin, and the reason; bounded safe context.
  EXPECT_NE(outcome.diagnostic.find("provider:com.example.agent-bridge"),
            std::string::npos);
  EXPECT_NE(outcome.diagnostic.find("com.example.avui.bridge"),
            std::string::npos);
  const nlohmann::json record = outcome.error->to_error_record();
  ASSERT_TRUE(record.is_object());
  EXPECT_NE(record.dump().find("provider:com.example.agent-bridge"),
            std::string::npos);
  // Still listed: the refused entry is retained with its metadata so
  // doctor/inspector surfaces can show what was refused and why.
  ASSERT_EQ(manager.refused_entries().size(), 1u);
  EXPECT_EQ(manager.refused_entries().front().entry.name,
            "provider:com.example.agent-bridge");
  const nlohmann::json projection = manager.inspection();
  EXPECT_NE(projection.dump().find("provider:com.example.agent-bridge"),
            std::string::npos);
  EXPECT_NE(projection.dump().find("out-of-process-isolated"),
            std::string::npos);
  // Nothing was registered.
  EXPECT_EQ(manager.registries().providers().size(), 0u);
}
