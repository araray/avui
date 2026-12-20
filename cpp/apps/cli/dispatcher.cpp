// Stable native CLI dispatcher (Table 8.10/8.11 of spec file 07). Commands
// and flags are closed sets; unknown spellings are usage errors (exit 2).
// Inert tooling commands run the complete validation pipeline off-terminal
// and never execute document content (AVUI-CLI-002, AVUI-CFG-028); the
// interactive runner is reached only through the explicitly installed hook
// for `run` and `explain-layout`, and never ambiently.
#include <cstdint>
#include <fstream>
#include <iostream>
#include <memory>
#include <optional>
#include <set>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <avui/text/sanitize.hpp>

#include <avui/cli/migrate_command.hpp>
#include <avui/cli/recording_adapter.hpp>
#include <avui/cli/reload_command.hpp>
#include <avui/control/reload_client.hpp>

#include "cli.hpp"
#include "cli_l10n.hpp"
#include "tooling.hpp"

namespace avui::cli {

using i18n::Argument;
using l10n::translate;

namespace {

CommandEntry &runner_entry() {
  static CommandEntry entry = nullptr;
  return entry;
}

void print_usage(std::ostream &stream) {
  stream
      << "usage: avui <command> [arguments]\n"
      << "\n"
      << "stable commands:\n"
      << "  run CONFIG [flags]       validate, then build and enter the "
         "terminal UI\n"
      << "                           [--fps N] target frame rate override "
         "(1..120)\n"
      << "  record CONFIG PATH [flags]\n"
      << "                           capture a recording of CONFIG (exactly\n"
      << "                           `run CONFIG --record PATH`; takes the\n"
      << "                           full run flag surface: [--set KEY=VALUE],\n"
      << "                           --no-shell, --profile, --trust, --theme,\n"
      << "                           --state, --no-persist, --plugin-path,\n"
      << "                           --hardened-plugins, --strict,\n"
      << "                           --strict-stdio, --ascii, --colors, --fps,\n"
      << "                           --format, --force; --crash-report and\n"
      << "                           --export-diagnostics require\n"
      << "                           --safe-mode;\n"
      << "                           --render-once and --safe-mode are\n"
      << "                           refused)\n"
      << "  replay PATH [--replay-mode MODE] [--interactive]\n"
      << "                           verify or scrub a stored recording\n"
      << "  reload CONFIG [--control ENDPOINT] [--format json|text]\n"
      << "                           apply a configuration reload through\n"
      << "                           the control endpoint (AVUI-CLI-006)\n"
      << "  validate CONFIG          run the full validation pipeline "
         "off-terminal\n"
      << "  check CONFIG             alias of validate\n"
      << "  config normalize CONFIG [--out PATH]\n"
      << "                           emit the canonical document form "
         "(JSON)\n"
      << "  config migrate CONFIG --to VERSION [--out PATH] [--dry-run]\n"
      << "                           migrate a legacy configuration "
         "document\n"
      << "  inspect CONFIG           dump the resolved document "
         "(sections, references,\n"
      << "                           provenance, graphs, control "
         "enablement)\n"
      << "  explain-layout CONFIG [--view ID] [--widget SELECTOR]\n"
      << "                           emit the layout derivation\n"
      << "  doctor                   diagnose the environment "
         "(read-only)\n"
      << "  reset-terminal           restore a terminal left corrupted by a\n"
      << "                           crash (AVUI-REL-014)\n"
      << "  version                  print tool and artifact versions\n"
      << "  schema [--kind app|profiles|lints]\n"
      << "                           emit a published generated artifact\n"
      << "\n"
      << "not available in this native CLI stage (exit 2):\n"
      << "  theme preview, new\n"
      << "\n"
      << "common flags: --format {text,json}  --log PATH  --log-level "
         "{debug,info,warning,error}\n"
      << "document flags: --set KEY=VALUE  --no-shell  --profile NAME  "
         "--trust STANCE\n"
      << "                --plugin-path PATH  --strict\n";
}

std::string take_value(int &index, int argc, char **argv,
                       std::string_view option) {
  if (index + 1 >= argc) {
    throw UsageError(translate(
        "cli.dispatch.option_value_required",
        {{"option", Argument::text(std::string(option))}}));
  }
  ++index;
  return argv[index];
}

std::filesystem::path take_path(int &index, int argc, char **argv,
                                std::string_view option) {
  const std::string value = take_value(index, argc, argv, option);
  if (value.empty()) {
    throw UsageError(std::string(option) + " requires a non-empty path");
  }
  return std::filesystem::path(value);
}

std::optional<std::string> attached_value(const std::string &argument,
                                          std::string &name) {
  const std::size_t separator = argument.find('=');
  if (separator == std::string::npos) {
    return std::nullopt;
  }
  name = argument.substr(0, separator);
  return argument.substr(separator + 1);
}

void require_boolean(std::string_view option,
                     const std::optional<std::string> &attached) {
  if (attached.has_value()) {
    throw UsageError(translate(
        "cli.dispatch.option_no_value",
        {{"option", Argument::text(std::string(option))}}));
  }
}

config::TrustStance parse_trust(std::string_view value) {
  if (value == "inspect-only") {
    return config::TrustStance::InspectOnly;
  }
  if (value == "restricted") {
    return config::TrustStance::Restricted;
  }
  if (value == "trusted") {
    return config::TrustStance::Trusted;
  }
  throw UsageError(translate("cli.dispatch.trust_invalid"));
}

bool is_global_flag(const std::string &name) {
  return name == "--log" || name == "--log-level";
}

void scan_global_flag(int &index, int argc, char **argv,
                      const std::string &name,
                      const std::optional<std::string> &attached,
                      GlobalOptions &global) {
  if (name == "--log") {
    global.log = take_path(index, argc, argv, name);
    return;
  }
  const std::string value =
      attached.has_value() ? *attached : take_value(index, argc, argv, name);
  global.log_level = parse_log_level(value);
}

// Scans leading `--log`/`--log-level` spellings so every command accepts the
// common diagnostic flags (Table 8.11) before its own flags and positionals.
GlobalOptions scan_leading_globals(int &index, int argc, char **argv) {
  GlobalOptions global;
  while (index < argc) {
    const std::string argument = argv[index];
    if (argument == "--") {
      ++index;
      continue;
    }
    if (argument.rfind("--", 0) != 0) {
      break;
    }
    std::string name = argument;
    const std::optional<std::string> attached = attached_value(argument, name);
    if (!is_global_flag(name)) {
      break;
    }
    scan_global_flag(index, argc, argv, name, attached, global);
    ++index;
  }
  return global;
}

void add_assignment(CommandArguments &arguments, const std::string &assignment,
                    std::string_view option) {
  const std::size_t separator = assignment.find('=');
  if (separator == std::string::npos || separator == 0) {
    throw UsageError(translate(
        "cli.dispatch.assignment_required",
        {{"option", Argument::text(std::string(option))}}));
  }
  const std::string name = assignment.substr(0, separator);
  const std::string spelling = assignment.substr(separator + 1);
  nlohmann::json value = nlohmann::json::parse(spelling, nullptr, false, true);
  if (value.is_discarded()) {
    value = spelling;
  }
  arguments[name] = std::move(value);
}

int invoke_runner(std::vector<char *> forwarded, std::string_view command) {
  CommandEntry entry = runner_entry();
  if (entry == nullptr) {
    throw UsageError(translate(
        "cli.dispatch.runner_not_installed",
        {{"command", Argument::text(std::string(command))}}));
  }
  return entry(static_cast<int>(forwarded.size()), forwarded.data());
}

bool wrote_ok(std::ostream &stream) {
  stream.flush();
  return static_cast<bool>(stream);
}

// ---------------------------------------------------------------------------
// LogSink: bounded sanitized `--log` file sink plus stderr mirror.
// ---------------------------------------------------------------------------

constexpr std::size_t kMaxLogLineBytes = 512;
constexpr std::size_t kMaxLogLines = 4096;

} // namespace

class LogSink::StderrMirror final : public std::streambuf {
public:
  StderrMirror(LogSink *sink, std::streambuf *downstream)
      : sink_(sink), downstream_(downstream) {}
  // Destructor flushes a partial final line as-is; only newline-terminated
  // flushes re-emit the newline downstream.
  ~StderrMirror() override { flush_line(false); }

protected:
  int_type overflow(int_type ch) override {
    if (ch == traits_type::eof()) {
      return traits_type::eof();
    }
    if (traits_type::to_char_type(ch) == '\n') {
      flush_line(true);
    } else {
      buffer_.push_back(traits_type::to_char_type(ch));
    }
    return traits_type::not_eof(ch);
  }

  std::streamsize xsputn(const char *data, std::streamsize count) override {
    for (std::streamsize offset = 0; offset < count; ++offset) {
      const char ch = data[offset];
      if (ch == '\n') {
        flush_line(true);
      } else {
        buffer_.push_back(ch);
      }
    }
    return count;
  }

  // std::cerr is unit-buffered: every insertion flushes. Only the
  // downstream mirror must honor that; the log record stays open until the
  // line is complete so mirrored lines stay whole.
  int sync() override {
    return downstream_ != nullptr ? downstream_->pubsync() : 0;
  }

private:
  void flush_line(bool newline) {
    if (buffer_.empty()) {
      return;
    }
    if (downstream_ != nullptr) {
      downstream_->sputn(buffer_.data(),
                         static_cast<std::streamsize>(buffer_.size()));
      if (newline) {
        downstream_->sputn("\n", 1);
      }
    }
    sink_->write_line(buffer_);
    buffer_.clear();
  }

  LogSink *sink_;
  std::streambuf *downstream_;
  std::string buffer_;
};

LogSink::LogSink(const GlobalOptions &options) : options_(options) {
  if (options_.log.has_value()) {
    file_.open(*options_.log, std::ios::app);
    if (!file_.is_open()) {
      throw EnvironmentError(translate(
          "cli.log.unopenable",
          {{"path", Argument::text(safe_cli_text(options_.log->string()))}}));
    }
  }
}

LogSink::~LogSink() {
  if (previous_stderr_ != nullptr) {
    std::cerr.rdbuf(previous_stderr_);
    previous_stderr_ = nullptr;
  }
  if (file_.is_open()) {
    file_.flush();
  }
}

void LogSink::install_stderr_mirror() {
  if (mirror_ != nullptr) {
    return;
  }
  previous_stderr_ = std::cerr.rdbuf();
  mirror_ = std::make_unique<StderrMirror>(this, previous_stderr_);
  std::cerr.rdbuf(mirror_.get());
}

bool LogSink::level_admits(std::string_view severity) const {
  // `error` level keeps only error records; `warning` keeps warnings and
  // errors; `info` and `debug` keep everything the tooling emits.
  if (severity == "error") {
    return true;
  }
  if (severity == "warning") {
    return options_.log_level != LogLevel::Error;
  }
  return options_.log_level != LogLevel::Error;
}

void LogSink::emit(std::string_view line) {
  if (!file_.is_open() || file_.bad()) {
    return;
  }
  if (lines_ >= kMaxLogLines) {
    if (!overflowed_) {
      overflowed_ = true;
      file_ << "[avui log truncated after " << kMaxLogLines << " lines]\n";
    }
    return;
  }
  std::string bounded(line.substr(0, kMaxLogLineBytes));
  file_ << safe_cli_text(bounded) << '\n';
  ++lines_;
}

void LogSink::write_line(std::string_view line) {
  // Mirrored stderr output is warning-class human-facing diagnostics; it is
  // suppressed only at `--log-level error`.
  if (options_.log_level == LogLevel::Error) {
    return;
  }
  emit(line);
}

void LogSink::write_diagnostic(std::string_view severity, std::string_view code,
                               std::string_view message,
                               std::string_view object_path,
                               std::string_view file, std::size_t line,
                               std::size_t column) {
  if (!level_admits(severity)) {
    return;
  }
  std::string record(severity);
  record += ' ';
  record += code;
  record += ": ";
  record += message;
  if (!object_path.empty()) {
    record += " [";
    record += object_path;
    record += ']';
  }
  if (!file.empty()) {
    record += " (";
    record += file;
    record += ':';
    record += std::to_string(line);
    record += ':';
    record += std::to_string(column);
    record += ')';
  }
  emit(record);
}

namespace {

// ---------------------------------------------------------------------------
// Command implementations. Flag sets are the closed Table 8.11 spellings
// restricted to each command's "Applies to" column.
// ---------------------------------------------------------------------------

// Splits a delegated `run`/`explain-layout` argument list into the
// dispatcher-owned global diagnostic flags (recognized anywhere, with their
// values) and the remaining arguments forwarded to the runner entry.
std::vector<char *> split_forwarded(int argc, char **argv, int first,
                                    GlobalOptions &global) {
  std::vector<char *> forwarded;
  forwarded.push_back(argv[0]);
  int index = first;
  while (index < argc) {
    const std::string argument = argv[index];
    if (argument.rfind("--log=", 0) == 0 ||
        argument.rfind("--log-level=", 0) == 0) {
      const std::string name = argument.substr(0, argument.find('='));
      const std::string value = argument.substr(argument.find('=') + 1);
      if (value.empty()) {
        throw UsageError(name + " requires a non-empty value");
      }
      if (name == "--log") {
        global.log = std::filesystem::path(value);
      } else {
        global.log_level = parse_log_level(value);
      }
      ++index;
      continue;
    }
    if (argument == "--log" || argument == "--log-level") {
      const std::string value = take_value(index, argc, argv, argument);
      if (argument == "--log") {
        if (value.empty()) {
          throw UsageError(translate("cli.dispatch.log_path_required"));
        }
        global.log = std::filesystem::path(value);
      } else {
        global.log_level = parse_log_level(value);
      }
      ++index;
      continue;
    }
    forwarded.push_back(argv[index]);
    ++index;
  }
  return forwarded;
}

// True when the forwarded `run` argument list names the recording surface
// (`--record PATH` / `--replay PATH`), which the recording adapter owns
// (Table 8.10): such invocations route to the adapter with the command
// respelled `run`, so the adapter's own closed flag set governs them and
// the interactive runner entry is never reached.
bool requests_recording_surface(const std::vector<char *> &forwarded) {
  for (std::size_t index = 1; index < forwarded.size(); ++index) {
    const std::string argument = forwarded[index];
    if (argument == "--record" || argument == "--replay" ||
        argument.rfind("--record=", 0) == 0 ||
        argument.rfind("--replay=", 0) == 0) {
      return true;
    }
  }
  return false;
}

int run_command(int argc, char **argv) {
  GlobalOptions global;
  const std::vector<char *> forwarded = split_forwarded(argc, argv, 2, global);
  LogSink log(global);
  log.install_stderr_mirror();
  if (requests_recording_surface(forwarded)) {
    static char run_spelling[] = "run";
    std::vector<char *> recording_argv{forwarded[0], run_spelling};
    recording_argv.insert(recording_argv.end(), forwarded.begin() + 1,
                          forwarded.end());
    return recording::run_recording_command(
        static_cast<int>(recording_argv.size()), recording_argv.data());
  }
  return invoke_runner(forwarded, "run");
}

int explain_layout_command(int argc, char **argv) {
  std::optional<std::string> config;
  bool help = false;
  int index = 2;
  GlobalOptions global = scan_leading_globals(index, argc, argv);
  for (; index < argc; ++index) {
    const std::string argument = argv[index];
    if (argument == "--") {
      continue;
    }
    if (argument.rfind("--", 0) != 0) {
      if (config.has_value()) {
        throw UsageError(translate("cli.dispatch.config_exactly_one"));
      }
      config = argument;
      continue;
    }
    std::string name = argument;
    const std::optional<std::string> attached = attached_value(argument, name);
    if (name == "--help") {
      help = true;
    } else if (name == "--widget" || name == "--view") {
      if (!attached) (void)take_value(index, argc, argv, name);
    } else if (name == "--format") {
      (void)parse_format(attached ? *attached : take_value(index, argc, argv, name));
    } else if (is_global_flag(name)) {
      scan_global_flag(index, argc, argv, name, attached, global);
    } else {
      throw UsageError(translate(
          "cli.dispatch.unknown_option_accepted",
          {{"option", Argument::text(name)},
           {"command", Argument::text("explain-layout")},
           {"accepted", Argument::text("--view, --widget, --format")}}));
    }
  }
  if (help) {
    print_usage(std::cout);
    return kExitSuccess;
  }
  if (!config.has_value()) {
    throw UsageError(translate(
        "cli.dispatch.config_required",
        {{"command", Argument::text("explain-layout")}}));
  }
  std::vector<char *> forwarded = split_forwarded(argc, argv, 2, global);
  forwarded.push_back(const_cast<char *>("--explain-layout"));
  LogSink log(global);
  log.install_stderr_mirror();
  return invoke_runner(forwarded, "explain-layout");
}

int doctor_command(int argc, char **argv) {
  DoctorOptions options;
  int index = 2;
  options.global = scan_leading_globals(index, argc, argv);
  for (; index < argc; ++index) {
    const std::string argument = argv[index];
    if (argument == "--") {
      continue;
    }
    if (argument.rfind("--", 0) != 0) {
      throw UsageError(translate(
          "cli.dispatch.config_refused",
          {{"command", Argument::text("doctor")}}));
    }
    std::string name = argument;
    const std::optional<std::string> attached = attached_value(argument, name);
    if (name == "--help") {
      print_usage(std::cout);
      return kExitSuccess;
    }
    if (name == "--plugin-path") {
      options.plugin_paths.push_back(take_path(index, argc, argv, name));
    } else if (name == "--format") {
      options.format = parse_format(take_value(index, argc, argv, name));
    } else if (is_global_flag(name)) {
      scan_global_flag(index, argc, argv, name, attached, options.global);
    } else {
      throw UsageError(translate(
          "cli.dispatch.unknown_option_accepted",
          {{"option", Argument::text(name)},
           {"command", Argument::text("doctor")},
           {"accepted", Argument::text("--plugin-path, --format")}}));
    }
  }
  LogSink log(options.global);
  log.install_stderr_mirror();
  return run_doctor(options, &log);
}

// AVUI-REL-014: the explicit terminal-reset tool path. Delegated to the
// runner entry so there is exactly one implementation of the reset (and of
// its "takes no other options" closed flag set); the runner performs it
// before any terminal acquisition, so it repairs a terminal left raw by an
// earlier crash without entering the interactive session.
int reset_terminal_command(int argc, char **argv) {
  GlobalOptions global;
  const std::vector<char *> forwarded = split_forwarded(argc, argv, 2, global);
  std::vector<char *> runner_arguments = forwarded;
  runner_arguments.push_back(const_cast<char *>("--reset-terminal"));
  LogSink log(global);
  log.install_stderr_mirror();
  return invoke_runner(runner_arguments, "reset-terminal");
}

int validate_command(int argc, char **argv) {
  ValidateOptions options;
  int index = 2;
  options.global = scan_leading_globals(index, argc, argv);
  for (; index < argc; ++index) {
    const std::string argument = argv[index];
    if (argument == "--") {
      continue;
    }
    if (argument.rfind("--", 0) != 0) {
      if (!options.document.config.empty()) {
        throw UsageError(translate("cli.dispatch.config_exactly_one"));
      }
      options.document.config = argument;
      continue;
    }
    std::string name = argument;
    const std::optional<std::string> attached = attached_value(argument, name);
    if (name == "--help") {
      print_usage(std::cout);
      return kExitSuccess;
    }
    if (name == "--set") {
      add_assignment(options.document.arguments,
                     take_value(index, argc, argv, name), name);
    } else if (name == "--no-shell") {
      require_boolean(name, attached);
      options.document.no_shell = true;
    } else if (name == "--profile") {
      options.document.profile = take_value(index, argc, argv, name);
    } else if (name == "--trust") {
      options.document.trust = parse_trust(take_value(index, argc, argv, name));
    } else if (name == "--strict") {
      require_boolean(name, attached);
      options.document.strict = true;
    } else if (name == "--format") {
      options.format = parse_format(take_value(index, argc, argv, name));
    } else if (name == "--plugin-path") {
      options.plugin_paths.push_back(take_path(index, argc, argv, name));
    } else if (is_global_flag(name)) {
      scan_global_flag(index, argc, argv, name, attached, options.global);
    } else {
      throw UsageError(translate(
          "cli.dispatch.unknown_option_for",
          {{"option", Argument::text(name)},
           {"command", Argument::text("validate")}}));
    }
  }
  if (options.document.config.empty()) {
    throw UsageError(translate(
        "cli.dispatch.config_required",
        {{"command", Argument::text("validate")}}));
  }
  LogSink log(options.global);
  log.install_stderr_mirror();
  return run_validate(options, &log);
}

int inspect_command(int argc, char **argv) {
  InspectOptions options;
  int index = 2;
  options.global = scan_leading_globals(index, argc, argv);
  for (; index < argc; ++index) {
    const std::string argument = argv[index];
    if (argument == "--") {
      continue;
    }
    if (argument.rfind("--", 0) != 0) {
      if (!options.document.config.empty()) {
        throw UsageError(translate("cli.dispatch.config_exactly_one"));
      }
      options.document.config = argument;
      continue;
    }
    std::string name = argument;
    const std::optional<std::string> attached = attached_value(argument, name);
    if (name == "--help") {
      print_usage(std::cout);
      return kExitSuccess;
    }
    if (name == "--set") {
      add_assignment(options.document.arguments,
                     take_value(index, argc, argv, name), name);
    } else if (name == "--no-shell") {
      require_boolean(name, attached);
      options.document.no_shell = true;
    } else if (name == "--format") {
      options.format = parse_format(take_value(index, argc, argv, name));
    } else if (name == "--plugin-path") {
      options.plugin_paths.push_back(take_path(index, argc, argv, name));
    } else if (is_global_flag(name)) {
      scan_global_flag(index, argc, argv, name, attached, options.global);
    } else {
      throw UsageError(translate(
          "cli.dispatch.unknown_option_for",
          {{"option", Argument::text(name)},
           {"command", Argument::text("inspect")}}));
    }
  }
  if (options.document.config.empty()) {
    throw UsageError(translate(
        "cli.dispatch.config_required",
        {{"command", Argument::text("inspect")}}));
  }
  LogSink log(options.global);
  log.install_stderr_mirror();
  return run_inspect(options, &log);
}

int version_command(int argc, char **argv) {
  VersionOptions options;
  int index = 2;
  options.global = scan_leading_globals(index, argc, argv);
  for (; index < argc; ++index) {
    const std::string argument = argv[index];
    if (argument == "--") {
      continue;
    }
    if (argument.rfind("--", 0) != 0) {
      throw UsageError(translate(
          "cli.dispatch.config_refused",
          {{"command", Argument::text("version")}}));
    }
    std::string name = argument;
    const std::optional<std::string> attached = attached_value(argument, name);
    if (name == "--help") {
      print_usage(std::cout);
      return kExitSuccess;
    }
    if (name == "--format") {
      options.format = parse_format(take_value(index, argc, argv, name));
    } else if (is_global_flag(name)) {
      scan_global_flag(index, argc, argv, name, attached, options.global);
    } else {
      throw UsageError(translate(
          "cli.dispatch.unknown_option_for",
          {{"option", Argument::text(name)},
           {"command", Argument::text("version")}}));
    }
  }
  LogSink log(options.global);
  log.install_stderr_mirror();
  return run_version(options, &log);
}

int schema_command(int argc, char **argv) {
  SchemaOptions options;
  int index = 2;
  options.global = scan_leading_globals(index, argc, argv);
  for (; index < argc; ++index) {
    const std::string argument = argv[index];
    if (argument == "--") {
      continue;
    }
    if (argument.rfind("--", 0) != 0) {
      throw UsageError(translate(
          "cli.dispatch.config_refused",
          {{"command", Argument::text("schema")}}));
    }
    std::string name = argument;
    const std::optional<std::string> attached = attached_value(argument, name);
    if (name == "--help") {
      print_usage(std::cout);
      return kExitSuccess;
    }
    if (name == "--kind") {
      const std::string kind = take_value(index, argc, argv, name);
      if (kind != "app" && kind != "profiles" && kind != "lints") {
        throw UsageError(translate("cli.dispatch.kind_invalid"));
      }
      options.kind = kind;
    } else if (name == "--format") {
      options.format = parse_format(take_value(index, argc, argv, name));
    } else if (is_global_flag(name)) {
      scan_global_flag(index, argc, argv, name, attached, options.global);
    } else {
      throw UsageError(translate(
          "cli.dispatch.unknown_option_accepted",
          {{"option", Argument::text(name)},
           {"command", Argument::text("schema")},
           {"accepted", Argument::text("--kind, --format")}}));
    }
  }
  LogSink log(options.global);
  log.install_stderr_mirror();
  return run_schema(options, &log);
}

int normalize_command(int argc, char **argv) {
  NormalizeOptions options;
  int index = 3;
  options.global = scan_leading_globals(index, argc, argv);
  for (; index < argc; ++index) {
    const std::string argument = argv[index];
    if (argument == "--") {
      continue;
    }
    if (argument.rfind("--", 0) != 0) {
      if (!options.config.empty()) {
        throw UsageError(translate("cli.dispatch.config_exactly_one"));
      }
      options.config = argument;
      continue;
    }
    std::string name = argument;
    const std::optional<std::string> attached = attached_value(argument, name);
    if (name == "--help") {
      print_usage(std::cout);
      return kExitSuccess;
    }
    if (name == "--out") {
      options.out = take_path(index, argc, argv, name);
    } else if (name == "--format") {
      options.format = parse_format(take_value(index, argc, argv, name));
    } else if (is_global_flag(name)) {
      scan_global_flag(index, argc, argv, name, attached, options.global);
    } else {
      throw UsageError(translate(
          "cli.dispatch.unknown_option_accepted",
          {{"option", Argument::text(name)},
           {"command", Argument::text("config normalize")},
           {"accepted", Argument::text("--out, --format")}}));
    }
  }
  if (options.config.empty()) {
    throw UsageError(translate(
        "cli.dispatch.config_required",
        {{"command", Argument::text("config normalize")}}));
  }
  LogSink log(options.global);
  log.install_stderr_mirror();
  return run_normalize(options, &log);
}

int migrate_command(int argc, char **argv);

int config_command(int argc, char **argv) {
  if (argc < 3 || argv[2] == nullptr || argv[2][0] == '\0') {
    throw UsageError(translate("cli.dispatch.config_subcommand_required"));
  }
  const std::string subcommand = argv[2];
  if (subcommand == "normalize") {
    return normalize_command(argc, argv);
  }
  if (subcommand == "migrate") {
    return migrate_command(argc, argv);
  }
  throw UsageError(translate(
      "cli.dispatch.unknown_config_subcommand",
      {{"subcommand", Argument::text(subcommand)}}));
}

void report_not_available(std::string_view command, std::string_view clause) {
  std::cerr << "avui: "
            << translate("cli.dispatch.not_available",
                         {{"command", Argument::text(safe_cli_text(command))},
                          {"clause", Argument::text(std::string(clause))}})
            << '\n';
}

// ---------------------------------------------------------------------------
// Registered wave adapters (B02 R4/L3/M3). Each wrapper strips the leading
// global diagnostic flags the way every other command does, installs the
// log sink, and delegates to the adapter's own closed option model.
// ---------------------------------------------------------------------------

std::vector<std::string> forwarded_arguments(int argc, char **argv, int first) {
  std::vector<std::string> arguments;
  for (int index = first; index < argc; ++index) {
    arguments.emplace_back(argv[index]);
  }
  return arguments;
}

// The production reload transport is host wiring (ADR-0002 D6.3): until an
// executable wires it, transmission fails closed at the connect step with
// the step-named D10 diagnostic. Local validation and endpoint resolution
// run before the transport is ever touched (D3/D6).
class UninstalledReloadTransport final : public control::ConfigReloadTransport {
public:
  void connect(const std::string &endpoint) override {
    (void)endpoint;
    throw control::ConfigReloadTransportError(
        control::ConfigReloadClientStep::Connect,
        translate("cli.reload.transport_uninstalled"));
  }
  std::string request(std::string_view framed_request,
                      std::uint32_t timeout_ms) override {
    (void)framed_request;
    (void)timeout_ms;
    throw control::ConfigReloadTransportError(
        control::ConfigReloadClientStep::Connect,
        translate("cli.reload.transport_uninstalled"));
  }
  void close() noexcept override {}
};

bool migrate_json_format(const std::vector<std::string> &arguments) {
  for (std::size_t index = 0; index + 1 < arguments.size(); ++index) {
    if (arguments[index] == "--format" && arguments[index + 1] == "json") {
      return true;
    }
  }
  return false;
}

int migrate_command(int argc, char **argv) {
  int index = 3;
  GlobalOptions global = scan_leading_globals(index, argc, argv);
  std::vector<std::string> arguments = forwarded_arguments(argc, argv, 3);
  LogSink log(global);
  log.install_stderr_mirror();
  const ConfigMigrateCommandReport report =
      dispatch_config_migrate_command(arguments);
  // Mirror avui.cli_migration.surface_report exactly: the document stream
  // always goes to stdout; the report goes to the caller's report stream
  // (stderr only for the stdin document routing).
  std::cout << report.document_text;
  std::ostream &target = report.report_to_stderr ? std::cerr : std::cout;
  if (migrate_json_format(arguments) && report.machine.has_value()) {
    target << report.machine->dump(2) << '\n';
  } else if (!migrate_json_format(arguments)) {
    target << report.human;
  }
  return report.exit_code;
}

bool reload_json_format(const std::vector<std::string> &arguments) {
  for (std::size_t index = 0; index + 1 < arguments.size(); ++index) {
    if (arguments[index] == "--format" && arguments[index + 1] == "json") {
      return true;
    }
  }
  return false;
}

int reload_dispatch(int argc, char **argv) {
  int index = 2;
  GlobalOptions global = scan_leading_globals(index, argc, argv);
  std::vector<std::string> arguments;
  arguments.emplace_back(argv[1]);
  for (; index < argc; ++index) {
    arguments.emplace_back(argv[index]);
  }
  LogSink log(global);
  log.install_stderr_mirror();
  UninstalledReloadTransport transport;
  const ConfigReloadCommandReport report =
      dispatch_config_reload_command(arguments, transport);
  const bool json_format = reload_json_format(arguments);
  // D10: the machine report (or human result) goes to stdout; every
  // failure carries its step-named diagnostic on stderr only.
  if (report.exit_code == kExitSuccess) {
    if (json_format) {
      std::cout << report.machine.dump(2) << '\n';
    } else {
      std::cout << report.human;
    }
  } else if (json_format) {
    std::cerr << report.machine.dump(2) << '\n';
  } else {
    std::cerr << report.human;
  }
  return report.exit_code;
}

int record_dispatch(int argc, char **argv) {
  int index = 2;
  GlobalOptions global = scan_leading_globals(index, argc, argv);
  std::vector<char *> forwarded{argv[0], argv[1]};
  for (; index < argc; ++index) {
    forwarded.push_back(argv[index]);
  }
  LogSink log(global);
  log.install_stderr_mirror();
  return recording::record_command(static_cast<int>(forwarded.size()),
                                   forwarded.data());
}

int replay_dispatch(int argc, char **argv) {
  int index = 2;
  GlobalOptions global = scan_leading_globals(index, argc, argv);
  std::vector<char *> forwarded{argv[0], argv[1]};
  for (; index < argc; ++index) {
    forwarded.push_back(argv[index]);
  }
  LogSink log(global);
  log.install_stderr_mirror();
  return recording::replay_command(static_cast<int>(forwarded.size()),
                                   forwarded.data());
}

} // namespace

void install_runner_entry(CommandEntry entry) { runner_entry() = entry; }

int dispatch(int argc, char **argv) {
  if (argc < 2 || argv[1] == nullptr || argv[1][0] == '\0') {
    print_usage(std::cerr);
    return kExitUsageFailure;
  }
  const std::string command = argv[1];
  if (command == "--help" || command == "-h") {
    print_usage(std::cout);
    return wrote_ok(std::cout) ? kExitSuccess : kExitUsageFailure;
  }
  try {
    if (command == "run") {
      return run_command(argc, argv);
    }
    if (command == "validate" || command == "check") {
      return validate_command(argc, argv);
    }
    if (command == "config") {
      return config_command(argc, argv);
    }
    if (command == "inspect") {
      return inspect_command(argc, argv);
    }
    if (command == "explain-layout") {
      return explain_layout_command(argc, argv);
    }
    if (command == "doctor") {
      return doctor_command(argc, argv);
    }
    if (command == "reset-terminal") {
      return reset_terminal_command(argc, argv);
    }
    if (command == "version") {
      return version_command(argc, argv);
    }
    if (command == "schema") {
      return schema_command(argc, argv);
    }
    if (command == "record") {
      return record_dispatch(argc, argv);
    }
    if (command == "replay") {
      return replay_dispatch(argc, argv);
    }
    if (command == "reload") {
      return reload_dispatch(argc, argv);
    }
    if (command == "theme" || command == "new") {
      report_not_available(command, "optional-capability");
      return kExitUsageFailure;
    }
    throw UsageError(translate(
        "cli.dispatch.unknown_command",
        {{"command", Argument::text(command)}}));
  } catch (const UsageError &error) {
    std::cerr << "avui: " << error.what() << '\n';
    print_usage(std::cerr);
    return kExitUsageFailure;
  } catch (const EnvironmentError &error) {
    std::cerr << "avui: " << error.what() << '\n';
    return kExitUsageFailure;
  } catch (const std::exception &error) {
    std::cerr << "avui: "
              << translate("cli.dispatch.internal_failure",
                           {{"reason", Argument::text(error.what())}})
              << '\n';
    return kExitUsageFailure;
  }
}

} // namespace avui::cli