// Focused tests for the C++ doctor diagnostics (AVUI-OBS-006/009,
// AVUI-PLG-015, AVUI-CLI-011): read-only, bounded, offline, no plugin import
// or provider start, canonical JSON/text parity.

#include <gtest/gtest.h>

#include <filesystem>
#include <sstream>
#include <string>

#include "avui_doctor.hpp"

#include <avui/observability/metrics.hpp>
#include <avui/observability/telemetry.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/tags/index.hpp>
#include <avui/tags/predicate.hpp>

namespace {

nlohmann::json check_by_id(const nlohmann::json &report,
                           const std::string &id) {
  for (const auto &item : report.at("checks")) {
    if (item.at("id") == id) {
      return item;
    }
  }
  return nlohmann::json();
}

#ifdef _WIN32
void set_environment(const std::string &name, const std::string &value) {
  if (value.empty()) {
    ::_putenv_s(name.c_str(), "");
  } else {
    ::_putenv_s(name.c_str(), value.c_str());
  }
}
#else
void set_environment(const std::string &name, const std::string &value) {
  ::setenv(name.c_str(), value.c_str(), 1);
}
#endif

TEST(DoctorReport, DefaultReportHasStableCheckSetAndEnvironment) {
  const nlohmann::json report = avui::cli::build_doctor_report({});
  EXPECT_EQ(report.at("schema"), "avui.doctor/v1");
  ASSERT_EQ(report.at("checks").size(), 6U);
  EXPECT_EQ(report.at("status"), "degraded"); // no terminal in the harness
  const nlohmann::json &environment = report.at("environment");
  EXPECT_EQ(environment.at("schema"), "avui.doctor-environment/v1");
  EXPECT_EQ(environment.at("implementation").at("name"), "AVUI/C++");
  EXPECT_EQ(environment.at("implementation").at("unicode_version"), "15.1.0");
  EXPECT_FALSE(
      environment.at("platform").at("system").get<std::string>().empty());
  // Hostname is not part of the report (no utsname nodename).
  EXPECT_EQ(environment.at("platform").dump().find("nodename"),
            std::string::npos);
}

TEST(DoctorReport, TerminalCheckCarriesRealDimensions) {
  const nlohmann::json report = avui::cli::build_doctor_report({});
  const nlohmann::json dimensions = check_by_id(report, "terminal.capabilities")
                                        .at("details")
                                        .at("dimensions");
  EXPECT_TRUE(dimensions.contains("columns"));
  EXPECT_TRUE(dimensions.contains("rows"));
  EXPECT_TRUE(dimensions.contains("source"));
  // In the test harness there is no attached terminal: unknown is truthful.
  EXPECT_EQ(dimensions.at("source"), "unknown");
  EXPECT_TRUE(dimensions.at("columns").is_null());
}

TEST(DoctorReport, BackendCheckCarriesCapabilitiesAndCache) {
  const nlohmann::json report = avui::cli::build_doctor_report({});
  const nlohmann::json details =
      check_by_id(report, "backend.availability").at("details");
  EXPECT_EQ(details.at("capabilities").at("headless_deterministic"), true);
  EXPECT_EQ(details.at("profile_cache").at("environment_driven"), true);
  EXPECT_EQ(details.at("backends").at(0).at("name"), "headless");
  EXPECT_EQ(details.at("backends").at(0).at("usable"), true);
}

TEST(DoctorReport, PersistenceCheckCarriesCacheWritability) {
  const nlohmann::json report = avui::cli::build_doctor_report({});
  const nlohmann::json cache = check_by_id(report, "persistence.policy")
                                   .at("details")
                                   .at("cache_writability");
  EXPECT_TRUE(cache.contains("path"));
  EXPECT_TRUE(cache.contains("healthy"));
  EXPECT_TRUE(cache.at("healthy").is_boolean());
}

TEST(DoctorReport, RegistryCheckListsOriginTrustStatusAndLints) {
  nlohmann::json inspection = {
      {"schema", "avui.registry-inspection/v1"},
      {"entries", nlohmann::json::array({
                      {{"name", "provider:http-json"},
                       {"kind", "providers"},
                       {"version", "1.0.0"},
                       {"origin", {{"package", "avui-core"}, {"path", "/x"}}},
                       {"trust_isolation", "in-process-trusted"},
                       {"status", "active"}},
                      {{"name", "widget:sparkline"},
                       {"kind", "widgets"},
                       {"version", "0.1.0"},
                       {"origin", {{"package", "badvendor"}, {"path", "/z"}}},
                       {"trust_isolation", "in-process-trusted"},
                       {"status", "active"}},
                      {{"name", "tool:future"},
                       {"kind", "dev-tools"},
                       {"version", "1.0.0"},
                       {"origin", {{"package", "future"}, {"path", "/w"}}},
                       {"trust_isolation", "out-of-process-isolated"},
                       {"status", "refused"}},
                  })}};
  const nlohmann::json report =
      avui::cli::build_doctor_report({}, nullptr, inspection);
  const nlohmann::json check = check_by_id(report, "plugins.registry");
  ASSERT_FALSE(check.is_null());
  EXPECT_EQ(check.at("status"), "ok");
  EXPECT_EQ(check.at("details").at("entry_count"), 3U);
  const nlohmann::json &entries = check.at("details").at("entries");
  EXPECT_EQ(entries.at(0).at("origin_package"), "avui-core");
  EXPECT_EQ(entries.at(0).at("trust"), "in-process-trusted");
  const nlohmann::json &warnings = check.at("details").at("warnings");
  bool linted = false;
  bool refused = false;
  for (const auto &warning : warnings) {
    const std::string text = warning.get<std::string>();
    if (text.find("widget:sparkline") != std::string::npos &&
        text.find("reverse-domain") != std::string::npos) {
      linted = true;
    }
    if (text.find("tool:future") != std::string::npos &&
        text.find("refused") != std::string::npos) {
      refused = true;
    }
  }
  EXPECT_TRUE(linted);
  EXPECT_TRUE(refused);
  // Default reports stay inert.
  EXPECT_TRUE(
      check_by_id(avui::cli::build_doctor_report({}), "plugins.registry")
          .is_null());
}

TEST(DoctorReport, RegistryCheckBoundsEntriesVisibly) {
  nlohmann::json entries = nlohmann::json::array();
  for (int index = 0; index < 3000; ++index) {
    entries.push_back({{"name", "dev-tools:test-" + std::to_string(index)},
                       {"kind", "dev-tools"}});
  }
  const nlohmann::json report =
      avui::cli::build_doctor_report({}, nullptr, {{"entries", entries}});
  const nlohmann::json check = check_by_id(report, "plugins.registry");
  EXPECT_EQ(check.at("status"), "warning");
  EXPECT_EQ(check.at("details").at("entry_count"), 2048U);
}

TEST(DoctorReport, ProviderHealthIsProjectedWhenAttached) {
  nlohmann::json diagnostics = {
      {"schema", "avui.runtime.diagnostics/v1"},
      {"application", {{"state", "running"}}},
      {"queue", {{"totalDepth", 0}}},
      {"providerManager",
       {{"providers", nlohmann::json::array({
                          {{"id", "provider:http-json"},
                           {"state", "ready"},
                           {"latencyMs", 12},
                           {"errorCount", 0},
                           {"stale", false},
                           {"retryCount", 0}},
                          {{"id", "provider:degraded"},
                           {"state", "error"},
                           {"errorCount", 3},
                           {"stale", true},
                           {"retryCount", 2}},
                      })}}}};
  const nlohmann::json report = avui::cli::build_doctor_report(
      {}, nullptr, nlohmann::json(), diagnostics);
  EXPECT_EQ(check_by_id(report, "runtime.diagnostics").at("status"), "ok");
  const nlohmann::json health = check_by_id(report, "providers.health");
  EXPECT_EQ(health.at("status"), "warning");
  EXPECT_EQ(health.at("details").at("providers").size(), 2U);
  EXPECT_EQ(health.at("details").at("providers").at(1).at("errors"), 3);
  EXPECT_EQ(health.at("details").at("truncated"), 0U);
  // No attached providers -> no invented health check.
  EXPECT_TRUE(
      check_by_id(avui::cli::build_doctor_report({}, nullptr, nlohmann::json(),
                                                 {{"schema", "x/v1"}}),
                  "providers.health")
          .is_null());
}

TEST(DoctorReport, TelemetrySummaryProjectsTheEngineSnapshot) {
  avui::VirtualClock clock;
  avui::tags::TagIndex index;
  index.types().register_type("Panel");
  avui::observability::MetricRegistry registry{clock};
  avui::observability::TagTelemetryEngine engine{index, registry};

  // A minimal tagged subject attributed through the live engine.
  struct HotNode final : avui::tags::TaggableNode {
    std::string_view id() const override { return "hot"; }
    std::string_view type_name() const override { return "Panel"; }
    const std::vector<avui::tags::TagAssignment> &tag_assignments() const
        override {
      static const std::vector<avui::tags::TagAssignment> tags{
          avui::tags::TagAssignment{
              avui::tags::Tag::parse("prod"),
              avui::tags::Provenance::Code}};
      return tags;
    }
    bool pseudo_state(std::string_view) const override { return false; }
    const TaggableNode *parent() const override { return nullptr; }
    std::size_t child_count() const override { return 0; }
    const TaggableNode *child(std::size_t) const override { return nullptr; }
  } hot;
  index.notify_mounted(hot);
  ASSERT_TRUE(engine.activate("q1", "prod"));
  engine.emit_invalidation(hot);
  engine.emit_event(hot, 2);

  const nlohmann::json report =
      avui::cli::build_doctor_report({}, nullptr, nlohmann::json(),
                                     nlohmann::json(), engine.snapshot());
  const nlohmann::json projected = check_by_id(report, "telemetry");
  EXPECT_EQ(projected.at("status"), "ok");
  EXPECT_EQ(projected.at("summary"), "tag telemetry projection is available");
  EXPECT_EQ(projected.at("details").at("active_queries"), 1U);
  EXPECT_EQ(projected.at("details").at("overlay_labels"),
            (nlohmann::json::array({
                "q1 avui.telemetry.events=2",
                "q1 avui.telemetry.invalidations=1"})));
  EXPECT_EQ(projected.at("details").at("query_errors"), 0U);
  engine.close();

  // Non-canonical injection degrades to a bounded warning; the default
  // report invents no telemetry check.
  const nlohmann::json hostile = avui::cli::build_doctor_report(
      {}, nullptr, nlohmann::json(), nlohmann::json(), {{"schema", "x/v1"}});
  EXPECT_EQ(check_by_id(hostile, "telemetry").at("status"), "warning");
  EXPECT_TRUE(check_by_id(avui::cli::build_doctor_report({}, nullptr),
                          "telemetry")
                  .is_null());
}

TEST(DoctorReport, HostileInputsAreBoundedAndNonFatal) {
  nlohmann::json hostile = {
      {"entries", nlohmann::json::array({
                      {{"name", nullptr}, {"origin", nullptr}},
                  })}};
  const nlohmann::json report =
      avui::cli::build_doctor_report({}, nullptr, hostile);
  const nlohmann::json check = check_by_id(report, "plugins.registry");
  EXPECT_EQ(check.at("details").at("entries").at(0).at("name"), "unknown");
  // A broken diagnostics snapshot stays a warning, never a crash.
  EXPECT_EQ(
      check_by_id(avui::cli::build_doctor_report({}, nullptr, nlohmann::json(),
                                                 {{"schema", "not-a-schema"}}),
                  "runtime.diagnostics")
          .at("status"),
      "warning");
}

TEST(DoctorReport, TextAndJsonOutputsAreInCanonicalParity) {
  nlohmann::json inspection = {
      {"entries", nlohmann::json::array({
                      {{"name", "dev-tools:x"},
                       {"kind", "dev-tools"},
                       {"version", "1.0.0"},
                       {"origin", {{"package", "avui-core"}, {"path", "/x"}}},
                       {"status", "active"}},
                  })}};
  const nlohmann::json report =
      avui::cli::build_doctor_report({}, nullptr, inspection);
  std::ostringstream human;
  avui::cli::write_doctor_report(human, report, false);
  const std::string rendered = human.str();
  EXPECT_EQ(rendered.rfind("AVUI doctor: ", 0), 0U);
  EXPECT_NE(rendered.find("environment:"), std::string::npos);
  for (const auto &item : report.at("checks")) {
    EXPECT_NE(rendered.find(item.at("id").get<std::string>()),
              std::string::npos)
        << item.at("id").get<std::string>();
    EXPECT_NE(rendered.find(item.at("summary").get<std::string>()),
              std::string::npos);
    EXPECT_NE(rendered.find(item.at("details").dump()), std::string::npos);
  }
  std::ostringstream as_json;
  avui::cli::write_doctor_report(as_json, report, true);
  EXPECT_EQ(nlohmann::json::parse(as_json.str()), report);
}

TEST(DoctorReport, ReportIsReadOnly) {
  const std::filesystem::path state_dir =
      std::filesystem::temp_directory_path() / "avui-doctor-readonly-check";
  std::filesystem::remove_all(state_dir);
  std::filesystem::create_directories(state_dir);
  const std::string previous = ::getenv("XDG_STATE_HOME") == nullptr
                                   ? std::string()
                                   : ::getenv("XDG_STATE_HOME");
  set_environment("XDG_STATE_HOME", state_dir.string());
  (void)avui::cli::build_doctor_report({});
  set_environment("XDG_STATE_HOME", previous);
  // Nothing was created under the state root by building the report.
  EXPECT_TRUE(std::filesystem::is_empty(state_dir));
  std::filesystem::remove_all(state_dir);
}

} // namespace
