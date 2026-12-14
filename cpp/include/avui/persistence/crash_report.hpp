// Bounded, sanitized fatal crash reports and inert safe-mode diagnostics.
// AVUI-AGT-024, AVUI-OBS-007, Table 14.20.
#pragma once

#include <cstddef>
#include <exception>
#include <filesystem>
#include <map>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/data/redaction.hpp>
#include <avui/data/transforms.hpp>
#include <avui/persistence/export.hpp>

namespace avui::persistence {

inline constexpr const char *kCrashReportSchema = "avui.crash/v1";
inline constexpr const char *kDiagnosticsExportSchema = "avui.diagnostics/v1";
inline constexpr std::size_t kDefaultMaxCrashReportBytes = 256 * 1024;
inline constexpr std::size_t kMaxExceptionChain = 16;
inline constexpr std::size_t kMaxRecentEvents = 64;

struct CrashReportContext {
  std::string application_id;
  std::string application_version = "0.0.0";
  std::string lifecycle_state = "unknown";
  std::string terminal_profile = "unknown";
  std::vector<nlohmann::json> recent_events;
  data::RedactionPolicy redaction_policy;
  std::optional<std::string> created_at;
  std::map<std::string, std::string> platform;
};

struct CrashReportSummary {
  std::filesystem::path path;
  std::string type;
  std::string summary;
  std::string created_at;
};

std::filesystem::path resolve_crash_report_path(
    std::string_view app,
    std::optional<std::filesystem::path> state_path = std::nullopt);

nlohmann::json build_crash_report(const CrashReportContext &context,
                                  const std::exception &error);

std::filesystem::path write_crash_report(
    const std::filesystem::path &path, const nlohmann::json &report,
    std::size_t max_size_bytes = kDefaultMaxCrashReportBytes);

nlohmann::json load_crash_report(
    const std::filesystem::path &path,
    std::size_t max_size_bytes = kDefaultMaxCrashReportBytes);

CrashReportSummary summarize_crash_report(const std::filesystem::path &path,
                                          const nlohmann::json &report);

std::filesystem::path write_diagnostics_export(
    const std::filesystem::path &path, const nlohmann::json &application,
    const nlohmann::json &configuration,
    const std::optional<nlohmann::json> &crash_report);

// The transform name the crash text/markdown export routes its exception
// chain through (OBS-037): one renderer serves both the exported
// artifact and the displayed safe-mode surface, byte-for-byte.
inline constexpr const char *kCrashTracebackTransform = "traceback";

// Render the report's exceptionChain through the registered traceback
// transform. There is no local fallback: an unregistered name surfaces
// the registry's typed transform.unknown failure as std::runtime_error.
std::string render_crash_chain(const nlohmann::json &report,
                               const data::TransformRegistry &registry);
std::string render_crash_chain(const nlohmann::json &report);

// Write the rendered chain as text or markdown: the artifact carries
// exactly the render_crash_chain bytes, with no added newline. The
// default-registry overloads resolve the builtin set at call time.
std::filesystem::path write_crash_text_export(
    const std::filesystem::path &path, const nlohmann::json &report,
    const data::TransformRegistry &registry,
    ExportFormat format = ExportFormat::Text,
    std::size_t max_size_bytes = kDefaultMaxCrashReportBytes);
std::filesystem::path write_crash_text_export(
    const std::filesystem::path &path, const nlohmann::json &report,
    ExportFormat format = ExportFormat::Text,
    std::size_t max_size_bytes = kDefaultMaxCrashReportBytes);

} // namespace avui::persistence
