// Internal shared surface of the native CLI tooling commands. Not installed;
// apps/cli only.
#pragma once

#include <cstddef>
#include <filesystem>
#include <fstream>
#include <map>
#include <memory>
#include <optional>
#include <ostream>
#include <set>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/config/validation.hpp>
#include <avui/core/error.hpp>

#include "cli.hpp"

namespace avui::cli {

enum class OutputFormat { Text, Json };
enum class LogLevel { Debug, Info, Warning, Error };

OutputFormat parse_format(std::string_view value); // UsageError on junk
LogLevel parse_log_level(std::string_view value);  // UsageError on junk
std::string_view to_string(LogLevel level) noexcept;

using CommandArguments = std::map<std::string, nlohmann::json>;

// `--log`/`--log-level` are accepted by every command (Table 8.11). The sink
// is a bounded sanitized file mirror: every diagnostic line is sanitized,
// truncated to 512 bytes, and capped at 4096 lines with one visible overflow
// marker; stdout never carries log content.
struct GlobalOptions {
  std::optional<std::filesystem::path> log;
  LogLevel log_level = LogLevel::Info;
};

class LogSink {
public:
  explicit LogSink(const GlobalOptions &options);
  ~LogSink();

  LogSink(const LogSink &) = delete;
  LogSink &operator=(const LogSink &) = delete;

  // Explicit, bounded diagnostic record: `<severity> <code>: <message>
  // [<object_path>] (<file>:<line>:<column>)`. Filtered by `--log-level`.
  void write_diagnostic(std::string_view severity, std::string_view code,
                        std::string_view message, std::string_view object_path,
                        std::string_view file, std::size_t line,
                        std::size_t column);
  // Raw sanitized single-line record (stderr mirror, warning-class).
  void write_line(std::string_view line);

  // Installs/uninstalls the stderr mirror for delegated commands. Exhaustive
  // and exception-safe: the previous streambuf is always restored.
  void install_stderr_mirror();

private:
  struct StderrMirror;

  void emit(std::string_view line);
  bool level_admits(std::string_view severity) const;

  GlobalOptions options_;
  std::ofstream file_;
  std::streambuf *previous_stderr_ = nullptr;
  std::unique_ptr<std::streambuf> mirror_;
  std::size_t lines_ = 0;
  bool overflowed_ = false;
};

// Document-loading flag bundle shared by the inert tooling commands
// (validate/check, config normalize, inspect). Loading runs the complete
// Table 8.8 pipeline and never touches a terminal, provider, plugin, or
// control transport (AVUI-CLI-002, AVUI-CFG-028).
struct DocumentOptions {
  std::filesystem::path config;
  CommandArguments arguments;
  std::optional<std::string> profile;
  std::optional<config::TrustStance> trust;
  bool no_shell = false;
  bool strict = false;
};

config::ConstructionResult load_validated(const DocumentOptions &options,
                                          config::TrustStance trust);

std::set<std::string> trusted_capability_grants();

// `--plugin-path` hygiene at the point of use (AVUI-SEC-007): each path must
// be an existing directory owned by the invoking user and never group- or
// world-writable. UsageError (exit 2) on the first violation.
void check_plugin_paths(const std::vector<std::filesystem::path> &paths);

std::string safe_cli_text(std::string_view value);

std::string child_pointer(std::string_view parent, std::string_view key);
std::string index_pointer(std::string_view parent, std::size_t index);

int exit_code_for(const config::ConstructionResult &result) noexcept;

// Deterministic diagnostic line writer shared by validate/inspect text
// output (`file:line:column: severity code: message [path]`).
void write_diagnostics(const std::vector<config::Diagnostic> &diagnostics,
                       const std::filesystem::path &config,
                       std::ostream &stream, LogSink *log);

// Command bodies. Each writes report text/JSON to stdout, diagnostics to
// stderr, and returns one of the stable exit codes.
struct ValidateOptions {
  DocumentOptions document;
  GlobalOptions global;
  std::vector<std::filesystem::path> plugin_paths;
  OutputFormat format = OutputFormat::Text;
};
int run_validate(const ValidateOptions &options, LogSink *log);

struct InspectOptions {
  DocumentOptions document; // trust is fixed to inspect-only by the posture
  GlobalOptions global;
  std::vector<std::filesystem::path> plugin_paths;
  OutputFormat format = OutputFormat::Text;
};
int run_inspect(const InspectOptions &options, LogSink *log);

struct NormalizeOptions {
  std::filesystem::path config;
  std::optional<std::filesystem::path> out;
  OutputFormat format = OutputFormat::Json;
  GlobalOptions global;
};
int run_normalize(const NormalizeOptions &options, LogSink *log);

struct VersionOptions {
  OutputFormat format = OutputFormat::Text;
  GlobalOptions global;
};
int run_version(const VersionOptions &options, LogSink *log);

struct SchemaOptions {
  std::string kind = "app";
  OutputFormat format = OutputFormat::Json;
  GlobalOptions global;
};
int run_schema(const SchemaOptions &options, LogSink *log);

struct DoctorOptions {
  std::vector<std::filesystem::path> plugin_paths;
  OutputFormat format = OutputFormat::Text;
  GlobalOptions global;
};
int run_doctor(const DoctorOptions &options, LogSink *log);

} // namespace avui::cli