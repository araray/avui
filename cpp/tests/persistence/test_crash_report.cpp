#include <gtest/gtest.h>

#include <atomic>
#include <filesystem>
#include <fstream>
#include <optional>
#include <iterator>
#include <stdexcept>
#include <string>

#if !defined(_WIN32)
#include <sys/stat.h>
#endif

#include <avui/persistence/crash_report.hpp>

namespace {

class TempTree final {
public:
  TempTree() {
    static std::atomic<std::uint64_t> counter{0};
    while (true) {
      const auto candidate = std::filesystem::temp_directory_path() /
                             ("avui-crash-report-" +
                              std::to_string(++counter));
      std::error_code error;
      if (std::filesystem::create_directory(candidate, error)) {
        root_ = candidate;
        return;
      }
      if (error && error != std::make_error_code(std::errc::file_exists)) {
        throw std::filesystem::filesystem_error(
            "cannot create crash report test directory", candidate, error);
      }
    }
  }

  ~TempTree() {
    std::error_code ignored;
    std::filesystem::remove_all(root_, ignored);
  }

  const std::filesystem::path &root() const noexcept { return root_; }

private:
  std::filesystem::path root_;
};

TEST(CrashReport, BuildIsBoundedRedactedAndPayloadFree) {
  avui::persistence::CrashReportContext context;
  context.application_id = "demo";
  context.application_version = "1.2.3";
  context.lifecycle_state = "TERMINATED";
  context.terminal_profile = "ansi\x1b]52;c;bad\a-vt";
  context.created_at = "2026-09-01T12:00:00.000Z";
  context.platform = {{"system", "test"}, {"machine", "fixture"}};
  for (std::size_t index = 0; index < 70; ++index) {
    context.recent_events.push_back(
        {{"type", "diagnostic"},
         {"summary", "event " + std::to_string(index)},
         {"payload", "must-not-survive"}});
  }
  context.redaction_policy.secret_values = {"ultra-secret"};

  const std::runtime_error error(
      "token=ultra-secret failed\x1b]0;terminal-injection\a");
  const nlohmann::json report =
      avui::persistence::build_crash_report(context, error);

  EXPECT_EQ(report.at("schema"), "avui.crash/v1");
  EXPECT_EQ(report.at("recentEvents").size(), 64U);
  EXPECT_EQ(report.at("retention").at("payloadPolicy"), "metadata-only");
  const auto &record = report.at("exceptionChain").front();
  EXPECT_EQ(record.size(), 10U);
  EXPECT_TRUE(record.contains("code"));
  EXPECT_TRUE(record.contains("category"));
  EXPECT_TRUE(record.contains("context"));
  EXPECT_TRUE(record.contains("source"));
  EXPECT_TRUE(record.contains("retrySafe"));
  EXPECT_TRUE(record.contains("remediation"));
  const std::string serialized = report.dump();
  EXPECT_EQ(serialized.find("ultra-secret"), std::string::npos);
  EXPECT_EQ(serialized.find("terminal-injection"), std::string::npos);
  EXPECT_EQ(serialized.find("must-not-survive"), std::string::npos);
  EXPECT_NE(serialized.find("***REDACTED***"), std::string::npos);
}

TEST(CrashReport, AtomicPrivateRoundTripAndDiagnosticsExport) {
  TempTree tree;
  const auto path = tree.root() / "state" / "demo.crash.json";
  avui::persistence::CrashReportContext context;
  context.application_id = "demo";
  context.lifecycle_state = "FAILED";
  context.created_at = "2026-09-01T12:00:00.000Z";
  const std::runtime_error error("boom");
  const auto report = avui::persistence::build_crash_report(context, error);

  EXPECT_EQ(avui::persistence::write_crash_report(path, report),
            std::filesystem::absolute(path));
  EXPECT_EQ(avui::persistence::write_crash_report(path, report),
            std::filesystem::absolute(path));
  const auto loaded = avui::persistence::load_crash_report(path);
  const auto summary =
      avui::persistence::summarize_crash_report(path, loaded);
  EXPECT_EQ(summary.path, path);
  EXPECT_EQ(summary.summary, "boom");
#if !defined(_WIN32)
  struct stat status {};
  ASSERT_EQ(::stat(path.c_str(), &status), 0);
  EXPECT_EQ(status.st_mode & 0777, 0600);
#endif

  const auto exported = tree.root() / "export" / "diagnostics.json";
  const std::filesystem::path written =
      avui::persistence::write_diagnostics_export(
          exported, nlohmann::json{{"id", "demo"}},
          nlohmann::json{{"valid", true}},
          std::optional<nlohmann::json>(loaded));
  EXPECT_EQ(written, std::filesystem::absolute(exported));
  std::ifstream input(exported, std::ios::binary);
  const std::string payload{std::istreambuf_iterator<char>(input),
                            std::istreambuf_iterator<char>()};
  const auto document = nlohmann::json::parse(payload);
  EXPECT_EQ(document.at("schema"), "avui.diagnostics/v1");
  EXPECT_EQ(document.at("runtimeServices"), "disabled");
  EXPECT_EQ(document.at("crashReport").at("schema"), "avui.crash/v1");
}

TEST(CrashReport, ResolvesAdjacentToExplicitStatePath) {
  TempTree tree;
  const auto state = tree.root() / "custom" / "state.json";
  EXPECT_EQ(avui::persistence::resolve_crash_report_path("demo", state),
            state.parent_path() / "demo.crash.json");
}

} // namespace
