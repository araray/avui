// Implementation of the standalone record/replay CLI command adapters. See
// recording_adapter.hpp for the contract; the behavior, messages, output
// shapes, and exit categories mirror python/avui/cli_recording.py so the
// shared record/replay command matrix (tests/cli/
// avui_cli_record_replay_matrix_v1.json) stays executable against both
// runtimes. The record path consumes the full run-flag surface (Table
// 8.10): `record CONFIG PATH <flags>` is exactly `run CONFIG --record
// PATH <flags>`, applying the same posture `run` derives from its flags.

#include <avui/cli/recording_adapter.hpp>
#include <avui/cli/run_overrides.hpp>

#include "cli/cli_l10n.hpp"
#include "cli/run_plugins.hpp"

#ifdef _WIN32
#include <avui/portable/windows.hpp>
#include <io.h>
#endif

#include <avui/backend/capabilities.hpp>
#include <avui/backend/headless.hpp>
#include <avui/config/composition.hpp>
#include <avui/config/runtime_host.hpp>
#include <avui/config/schema.hpp>
#include <avui/config/source.hpp>
#include <avui/config/validation.hpp>
#include <avui/persistence/replay.hpp>
#include <avui/render/pipeline.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/scheduler.hpp>

#include <algorithm>
#include <array>
#include <cctype>
#include <charconv>
#include <filesystem>
#include <iostream>
#include <stdexcept>
#include <system_error>
#include <utility>

#include <nlohmann/json.hpp>

#if !defined(_WIN32)
#include <unistd.h>
#else
#include <io.h>
#endif

namespace avui::cli::recording {
namespace {

using avui::cli::l10n::translate;
using avui::persistence::ApplicationRecorder;
using avui::persistence::load_recording;
using avui::persistence::LoadedRecording;
using avui::persistence::ReconstructionSpec;
using avui::persistence::RecordingError;
using avui::persistence::RecordingErrorCode;
using avui::persistence::RecordingIOError;
using avui::persistence::RecordingMetadata;
using avui::persistence::RecordingOptions;
using avui::persistence::RecordingScrubber;
using avui::persistence::replay_mode_from_string;
using avui::persistence::replay_recording;
using avui::persistence::ReplayConstruction;
using avui::persistence::ReplayMode;
using avui::persistence::ReplayResult;
using avui::persistence::replay_outcome::kVerified;
using avui::persistence::replay_outcome::kVerifiedStored;

constexpr std::array<const char *, 3> kReplayModes{"auto", "stored",
                                                   "reconstruct"};
constexpr std::array<const char *, 3> kTrustStances{"inspect-only",
                                                    "restricted", "trusted"};
constexpr std::array<const char *, 6> kColorChoices{
    "auto", "truecolor", "256", "16", "8", "mono"};
constexpr std::array<const char *, 2> kFormats{"text", "json"};

// Headless-capture bounds, mirroring the repo record harnesses: at most
// kMaxHeadlessCycles cycles after start(), ending early once
// kQuietHeadlessCycles consecutive cycles do no work.
constexpr std::size_t kMaxHeadlessCycles = 4096;
constexpr std::size_t kQuietHeadlessCycles = 64;

RecordingRunner &installed_runner() {
  static RecordingRunner runner;
  return runner;
}

// A rejected application has not started capture. Preserve the public
// runner's exception categories, but keep load errors out of the writer
// diagnostics shared by record and run --record.
struct RecordingSetupError : RecordingError {
  using RecordingError::RecordingError;
};
struct RecordingSetupIOError : RecordingIOError {
  using RecordingIOError::RecordingIOError;
};

// Internal fault carrying a stable AVUI-CLI-003 exit category. The public
// command entries convert it into the stderr diagnostic and the exit code;
// nothing in this module terminates the process.
struct CommandFault {
  int code;
  std::string message;
};

[[noreturn]] void raise_fault(int code, std::string message) {
  throw CommandFault{code, std::move(message)};
}

[[noreturn]] void usage_fault(std::string message) {
  raise_fault(kExitUsageFailure, std::move(message));
}

[[noreturn]] void content_fault(std::string message) {
  raise_fault(kExitContentFailure, std::move(message));
}

int guarded(const std::function<int()> &body) {
  try {
    return body();
  } catch (const CommandFault &fault) {
    std::cerr << "avui: " << fault.message << '\n';
    return fault.code;
  }
}

bool is_flag(const std::string &argument) {
  return argument.rfind("--", 0) == 0;
}

bool ascii_equals_lower(const std::string &value, const char *expected) {
  const std::size_t length = std::char_traits<char>::length(expected);
  if (value.size() != length) {
    return false;
  }
  for (std::size_t index = 0; index < length; ++index) {
    if (std::tolower(static_cast<unsigned char>(value[index])) !=
        expected[index]) {
      return false;
    }
  }
  return true;
}

template <std::size_t N>
bool in_list(const std::array<const char *, N> &list, const std::string &value,
             std::size_t count) {
  for (std::size_t index = 0; index < count && index < N; ++index) {
    if (value == list[index]) {
      return true;
    }
  }
  return false;
}

struct ParsedArguments {
  std::vector<std::string> positionals;
  // Boolean flags, full-string matched: --force, --interactive, --ascii and
  // the run-surface switches.
  std::vector<std::string> switches;
  std::vector<std::pair<std::string, std::string>> values; // flag=value pairs
  // Repeatable run flags keep their argument order in dedicated vectors
  // (the generic `values` list is first-wins).
  std::vector<std::string> assignments; // --set KEY=VALUE
  std::vector<std::string> plugin_paths;  // --plugin-path PATH
};

// Parses the closed flag set of the recording commands. Unknown flags are
// usage errors (AVUI-CLI-008) — for `run`, the central entry owns them.
// `record` shares `run`'s flag surface (Table 8.10): single-value run
// flags ride the generic valued list, boolean run flags the switch list,
// and `--set`/`--plugin-path` their own ordered vectors. `--fps` is the
// run/record frame-rate override; the replay spellings reject it before
// anything executes (reject_replay_fps).
ParsedArguments parse_arguments(int argc, char **argv, int offset) {
  constexpr std::array<const char *, 12> kValuedFlags{
      "--format", "--replay-mode", "--trust", "--colors", "--record",
      "--replay", "--fps", "--profile", "--theme", "--state",
      "--crash-report", "--export-diagnostics"};
  ParsedArguments parsed;
  for (int index = offset; index < argc; ++index) {
    const std::string argument = argv[index];
    if (!is_flag(argument)) {
      parsed.positionals.push_back(argument);
      continue;
    }
    // Full-string switch match first, so an attached form (`--strict=1`)
    // keeps the plain `unknown flag` fault of the pre-expansion parse.
    if (argument == "--force" || argument == "--interactive" ||
        argument == "--ascii" || argument == "--no-shell" ||
        argument == "--no-persist" || argument == "--strict" ||
        argument == "--strict-stdio" || argument == "--hardened-plugins" ||
        argument == "--render-once" || argument == "--safe-mode") {
      parsed.switches.push_back(argument);
      continue;
    }
    std::string name = argument;
    std::string value;
    bool has_value = false;
    const std::size_t equals = argument.find('=');
    if (equals != std::string::npos) {
      name = argument.substr(0, equals);
      value = argument.substr(equals + 1);
      has_value = true;
    }
    if (name == "--set" || name == "--plugin-path") {
      if (!has_value) {
        if (index + 1 >= argc) {
          usage_fault("flag " + name + " requires a value");
        }
        value = argv[++index];
      }
      if (name == "--set") {
        parsed.assignments.push_back(value);
      } else {
        parsed.plugin_paths.push_back(value);
      }
      continue;
    }
    if (!in_list(kValuedFlags, name, kValuedFlags.size())) {
      usage_fault("unknown flag " + name);
    }
    if (!has_value) {
      if (index + 1 >= argc) {
        usage_fault("flag " + name + " requires a value");
      }
      value = argv[++index];
    }
    parsed.values.emplace_back(name, value);
  }
  return parsed;
}

bool has_switch(const ParsedArguments &parsed, const char *name) {
  return std::find(parsed.switches.begin(), parsed.switches.end(), name) !=
         parsed.switches.end();
}

std::optional<std::string> flag_value(const ParsedArguments &parsed,
                                      const char *name) {
  for (const auto &entry : parsed.values) {
    if (entry.first == name) {
      return entry.second;
    }
  }
  return std::nullopt;
}

template <std::size_t N>
std::string validated_choice(const ParsedArguments &parsed, const char *name,
                             const std::array<const char *, N> &choices,
                             std::size_t count, const std::string &fallback) {
  const auto value = flag_value(parsed, name);
  if (!value.has_value()) {
    return fallback;
  }
  if (!in_list(choices, *value, count)) {
    usage_fault(std::string("unknown ") + name + " " + *value);
  }
  return *value;
}

// The `--fps` override of the run/record surface: the same [1, 120] bounds
// the runtime host enforces against render::PipelineConfig, so a bad value
// is a usage fault here instead of ever reaching the host (python parity:
// `target_fps=args.fps`).
std::optional<std::uint32_t> validated_fps(const ParsedArguments &parsed) {
  const auto spelling = flag_value(parsed, "--fps");
  if (!spelling.has_value()) {
    return std::nullopt;
  }
  std::uint32_t value = 0;
  const char *first = spelling->data();
  const char *last = first + spelling->size();
  const auto result = std::from_chars(first, last, value);
  if (result.ec != std::errc{} || result.ptr != last ||
      value < render::PipelineConfig::kMinTargetFps ||
      value > render::PipelineConfig::kMaxTargetFps) {
    usage_fault("--fps must be an integer in [1, 120]");
  }
  return value;
}

// Replay keeps rejecting the run-only `--fps` override (the python run-flag
// rejection list of cli_recording.py). Both replay spellings fault before
// any other validation, exactly as they did before `--fps` joined the
// parse set.
void reject_replay_fps(const ParsedArguments &parsed) {
  if (flag_value(parsed, "--fps").has_value()) {
    usage_fault("unknown flag --fps");
  }
}

// Replay also keeps rejecting every run flag that joined the record surface
// (python parity: the replay spelling accepts only the replay flags).
// The same closed-set fault fires before any other validation, so the
// text and exit category are identical to the pre-expansion parse, where
// these spellings faulted as unknown flags at parse time.
void reject_replay_run_flags(const ParsedArguments &parsed) {
  if (!parsed.assignments.empty()) {
    usage_fault("unknown flag --set");
  }
  if (!parsed.plugin_paths.empty()) {
    usage_fault("unknown flag --plugin-path");
  }
  constexpr std::array<const char *, 7> kRunSwitches{
      "--no-shell", "--no-persist", "--strict", "--strict-stdio",
      "--hardened-plugins", "--render-once", "--safe-mode"};
  for (const char *name : kRunSwitches) {
    if (has_switch(parsed, name)) {
      usage_fault(std::string("unknown flag ") + name);
    }
  }
  constexpr std::array<const char *, 5> kRunValued{
      "--profile", "--theme", "--state", "--crash-report",
      "--export-diagnostics"};
  for (const char *name : kRunValued) {
    if (flag_value(parsed, name).has_value()) {
      usage_fault(std::string("unknown flag ") + name);
    }
  }
}

bool stdin_is_terminal() {
#if !defined(_WIN32)
  return ::isatty(0) == 1;
#else
  // _isatty() is true for any character device (NUL included); only a
  // real console accepts console modes.
  DWORD mode = 0;
  return ::GetConsoleMode(
             reinterpret_cast<HANDLE>(::_get_osfhandle(0)), &mode) != 0;
#endif
}

bool stdout_is_terminal() {
#if !defined(_WIN32)
  return ::isatty(1) == 1;
#else
  DWORD mode = 0;
  return ::GetConsoleMode(
             reinterpret_cast<HANDLE>(::_get_osfhandle(1)), &mode) != 0;
#endif
}

// Safe overwrite gate: never silently replace an existing recording.
// Scripted contexts require --force; terminal UI contexts may confirm
// interactively (the confirmation rule of spec file 13, §14.1.3).
void confirm_overwrite(const std::filesystem::path &recording_path,
                       bool force) {
  std::error_code error;
  if (!std::filesystem::exists(recording_path, error) || error) {
    return;
  }
  if (force) {
    std::cerr << "avui: recording " << recording_path.string()
              << " overwritten (--force)\n";
    return;
  }
  if (stdin_is_terminal() && stdout_is_terminal()) {
    std::cout << "overwrite " << recording_path.string() << "? [y/N] "
              << std::flush;
    std::string line;
    if (!std::getline(std::cin, line)) {
      line.clear();
    }
    if (ascii_equals_lower(line, "y") || ascii_equals_lower(line, "yes")) {
      return;
    }
    content_fault("recording target exists: " + recording_path.string());
  }
  usage_fault("recording target exists: " + recording_path.string() +
              " (pass --force to confirm the overwrite)");
}

void validate_explicit_recording_path(const std::filesystem::path &path) {
  if (path.string() == "-") {
    usage_fault("recordings are filesystem artifacts; stdin/stdout streams "
                "are not recording targets");
  }
}

bool will_execute_reconstruction(const LoadedRecording &recording,
                                 ReplayMode mode) {
  const auto &reconstruction = recording.reconstruction;
  return reconstruction.has_value() &&
         reconstruction->kind ==
             avui::persistence::ReconstructionSection::Kind::Declarative &&
         mode != ReplayMode::Stored;
}

// The executable-artifact classification of AVUI-CFG-026, displayed before
// execution on the human (text) surface; `--format json` leaves stdout as
// the single machine-readable document (the replay metadata itself carries
// `reconstructable`/`strategy`). The recording's own header trust data is
// never a grant.
void write_classification(const LoadedRecording &recording, ReplayMode mode,
                          const std::string &trust, bool text_mode) {
  if (!text_mode) {
    return;
  }
  std::cout << "classification: "
            << (will_execute_reconstruction(recording, mode) ? "executable"
                                                             : "inert")
            << '\n';
  if (!trust.empty()) {
    std::cout << "trust stance: " << trust
              << " (--trust grant attributed to this invocation)\n";
  } else {
    std::cout << "trust stance: restricted (no --trust grant)\n";
  }
}

ReplayConstruction build_construction(const std::string &trust) {
  ReplayConstruction construction;
  if (trust.empty()) {
    return construction;
  }
  avui::config::SecurityValidationOptions security;
  if (trust == "inspect-only") {
    security.trust = avui::config::TrustStance::InspectOnly;
  } else if (trust == "restricted") {
    security.trust = avui::config::TrustStance::Restricted;
  } else {
    security.trust = avui::config::TrustStance::Trusted;
  }
  construction.security_options = security;
  return construction;
}

void write_recording_metadata(const RecordingMetadata &metadata,
                              const std::string &output_format) {
  if (output_format == "json") {
    std::cout << metadata.to_json().dump(2) << '\n';
    return;
  }
  const std::string suffix =
      metadata.truncated ? " (truncated at the configured size limit)" : "";
  std::cout << "recording: "
            << (metadata.path.has_value() ? metadata.path->string() : "")
            << '\n'
            << "frames: " << metadata.frames
            << "; input events: " << metadata.input_events
            << "; provider samples: " << metadata.provider_samples << suffix
            << '\n'
            << "redaction applied: "
            << (metadata.redaction_applied ? "yes" : "no") << '\n';
}

void write_replay_metadata(const ReplayResult &result,
                           const std::string &output_format) {
  if (output_format == "json") {
    std::cout << result.to_json().dump(2) << '\n';
    return;
  }
  const bool verified =
      result.outcome == kVerified || result.outcome == kVerifiedStored;
  std::cout << "replay: " << (verified ? "verified" : "diverged") << '\n'
            << "recording: " << result.recording_metadata.value("path", "")
            << '\n'
            << "frames verified: " << result.frames_verified << '\n'
            << "outcome: " << result.outcome << '\n';
  if (result.truncated) {
    std::cout << "recording truncated: yes\n";
  }
  if (result.reason.has_value()) {
    std::cout << "reason: " << *result.reason << '\n';
  }
}

bool outcome_is_verified(const std::string &outcome) {
  return outcome == kVerified || outcome == kVerifiedStored;
}

ScrubHooks default_scrub_hooks() {
  ScrubHooks hooks;
  hooks.acquire = [] { return stdin_is_terminal() && stdout_is_terminal(); };
  hooks.read_key = [] {
#if !defined(_WIN32)
    const int character = ::getchar();
    if (character == EOF) {
      return std::string();
    }
    return std::string(1, static_cast<char>(character));
#else
    return std::string();
#endif
  };
  hooks.present = [](std::size_t index, std::size_t count,
                     const std::string &plain_text) {
    std::cout << "frame " << (index + 1) << '/' << count << '\n'
              << plain_text << "\n---\n"
              << std::flush;
  };
  return hooks;
}

// The shared verification/scrub body behind `replay PATH` and
// `run --replay PATH`.
int replay_main(const std::filesystem::path &recording_path,
                const ParsedArguments &parsed, const ScrubHooks *hooks) {
  validate_explicit_recording_path(recording_path);
  const std::string mode_text =
      validated_choice(parsed, "--replay-mode", kReplayModes, 3, "auto");
  const std::string trust =
      validated_choice(parsed, "--trust", kTrustStances, 3, "");
  (void)validated_choice(parsed, "--colors", kColorChoices, 6, "auto");
  const std::string output_format =
      validated_choice(parsed, "--format", kFormats, 2, "text");
  const bool interactive = has_switch(parsed, "--interactive");

  ReplayMode mode = ReplayMode::Auto;
  try {
    mode = replay_mode_from_string(mode_text);
  } catch (const std::invalid_argument &) {
    usage_fault("unknown --replay-mode " + mode_text +
                "; expected one of auto, stored, reconstruct");
  }

  LoadedRecording recording = [&]() -> LoadedRecording {
    try {
      return load_recording(recording_path);
    } catch (const RecordingIOError &error) {
      usage_fault("cannot read recording: " + std::string(error.what()));
    } catch (const RecordingError &error) {
      content_fault("invalid recording: " + std::string(error.what()));
    }
  }();

  if (interactive) {
    // Interactive replay scrubs stored frames on a live terminal and
    // produces no conformance verdict (spec file 13, §14.2.1). This is the
    // only code path that touches the terminal.
    const ScrubHooks effective =
        hooks != nullptr ? *hooks : default_scrub_hooks();
    if (!effective.acquire || !effective.read_key || !effective.present) {
      usage_fault("interactive scrub hooks are not installed");
    }
    RecordingScrubber scrubber(std::move(recording));
    if (!effective.acquire()) {
      scrubber.close();
      usage_fault("interactive scrub requires a live terminal");
    }
    for (std::size_t index = 0; index < scrubber.size(); ++index) {
      effective.present(index, scrubber.size(), scrubber.plain_text(index));
      const std::string key = effective.read_key();
      if (key.empty() || key == "q" || key == "\x03" || key == "\x04") {
        break;
      }
    }
    scrubber.close();
    std::cout << "scrub ended\n";
    return kExitSuccess;
  }

  write_classification(recording, mode, trust, output_format == "text");
  const ReplayResult result =
      replay_recording(recording, mode, build_construction(trust));
  write_replay_metadata(result, output_format);
  return outcome_is_verified(result.outcome) ? kExitSuccess
                                             : kExitContentFailure;
}

// First error-severity diagnostic of a failed load, for the stable
// exit-category text (bounded; the validation pipeline's own message).
std::string first_error_diagnostic(const avui::config::SourceResult &source) {
  for (const avui::config::Diagnostic &diagnostic :
       source.diagnostics) {
    if (diagnostic.severity == avui::config::DiagnosticSeverity::Error) {
      return diagnostic.code + ": " + diagnostic.message;
    }
  }
  return "validation failed";
}

// The built-in headless runner body (ADR-0003 §6): load under the same
// posture `run` derives from its flags, execute on the deterministic
// in-memory backend under a virtual clock, and capture frames, capabilities,
// and provider samples exactly like the repo record harnesses. No input is
// injected and no terminal is touched: the session settles into its startup
// frame, then the shutdown handshake ends it. The run-flag surface is
// applied exactly as `run`'s own headless paths do — assignments and the
// strict switches into validation, trust/profile/no-shell into security
// (the allowlisted grant only under an explicit trusted stance),
// fps/ascii/theme/persistence and strict-stdio into the host config
// (strict-stdio rides inertly here: the runtime skips the guard for a
// headless backend, exactly like `run --render-once`), colors into the
// headless backend's capability discovery (`run`'s override precedence:
// --ascii forces Colors8 first), and plugin discovery through the same
// loader `run` uses (same stderr diagnostics).
RecordingMetadata headless_record_run(const RecordInvocation &invocation) {
  const std::filesystem::path &config_path = invocation.config;
  const std::filesystem::path &recording_path = invocation.recording_path;

  avui::config::TrustStance trust = avui::config::TrustStance::Restricted;
  if (invocation.trust.has_value()) {
    if (*invocation.trust == "inspect-only") {
      trust = avui::config::TrustStance::InspectOnly;
    } else if (*invocation.trust == "trusted") {
      trust = avui::config::TrustStance::Trusted;
    }
  }
  const bool explicit_trust = invocation.trust.has_value();
  const std::optional<std::string> effective_profile =
      avui::cli::effective_run_profile(explicit_trust, invocation.profile);
  if (!explicit_trust && invocation.profile.has_value() &&
      *invocation.profile != "restricted") {
    std::cerr << "avui: --profile '" << *invocation.profile
              << "' requires explicit --trust; using restricted\n";
  }

  avui::config::CompositionOptions composition;
  composition.arguments = invocation.assignments;
  avui::config::StructuralValidationOptions structural;
  structural.strict_unknown_keys = invocation.strict;
  avui::config::RegistryValidationOptions registry;
  registry.profile_override = effective_profile;
  registry.allow_optional_plugin_declarations = true;
  avui::config::SemanticValidationOptions semantic;
  semantic.strict = invocation.strict;
  avui::config::SecurityValidationOptions security;
  security.trust = trust;
  security.profile_override = effective_profile;
  security.no_shell = invocation.no_shell;
  if (trust == avui::config::TrustStance::Trusted) {
    security.granted_capabilities = avui::cli::trusted_capabilities();
  }
  avui::config::ConstructionPlanOptions construction;
  construction.profile_override = effective_profile;
  construction.strict_unknown_keys = invocation.strict;
  const avui::config::ConstructionResult loaded =
      avui::config::load_fully_validated_app(
          config_path, std::move(composition), std::move(structural),
          std::move(registry), std::move(semantic), std::move(security),
          std::move(construction));
  if (!loaded.ok() || !loaded.plan.has_value() ||
      !loaded.source.document.has_value()) {
    const std::string detail =
        "cannot load " + config_path.string() + ": " +
        first_error_diagnostic(loaded.source);
    if (loaded.source.environment_error) {
      throw RecordingSetupIOError(detail);
    }
    throw RecordingSetupError(RecordingErrorCode::Malformed, detail);
  }

  // Optional code is discovered and compatibility-checked exactly like
  // `run`'s interactive path (same loader, same stderr diagnostics); with
  // no `plugins` declarations the loader returns before any discovery.
  // The registries must outlive the host below, so they are declared here.
  avui::config::ReplAdapterRegistry repl_adapters;
  avui::widgets::AgentCompletionRegistry agent_completions;
  avui::cli::load_repl_adapter_plugins(
      invocation.plugin_paths, invocation.hardened_plugins, config_path,
      *loaded.source.document, trust, repl_adapters, agent_completions);

  RecordingOptions options;
  const nlohmann::json &application = loaded.plan->value.at("application");
  options.application_id = application.value("id", "avui");
  options.application_version = application.value("version", "0");
  options.configuration = loaded.source.document->value;
  options.reconstruction.kind = ReconstructionSpec::Kind::Declarative;
  ApplicationRecorder recorder(std::move(options));

  avui::VirtualClock clock;
  // The headless backend mirrors `run`'s own headless path (render-once):
  // discovery over the process environment with the backend identity
  // fixed, and the explicit --colors/--ascii override winning over every
  // discovered layer (run's precedence: --ascii forces Colors8 first).
  avui::backend::HeadlessBackend::Config plain_config;
  avui::backend::DiscoveryRequest discovery;
  discovery.env = avui::backend::EnvHints::from_process_env();
  discovery.size = plain_config.size;
  discovery.backend_name = "headless";
  discovery.backend_version = plain_config.backend_version;
  discovery.terminal_cache_key = "record";
  discovery.color_level_override =
      invocation.ascii
          ? std::optional<avui::ColorLevel>(avui::ColorLevel::Colors8)
          : invocation.colors;
  backend::HeadlessBackend backend(plain_config,
                                   avui::backend::discover_profile(discovery));
  avui::config::RuntimeHostConfig host_config;
  host_config.activate_providers = true;
  host_config.watch_theme = false;
  host_config.target_fps = invocation.target_fps;
  host_config.force_ascii = invocation.ascii;
  host_config.approval_trusted = trust == avui::config::TrustStance::Trusted;
  host_config.agent_completions = &agent_completions;
  // AVUI-PLG-026/027/028: the strict-stdio guard is installed by the
  // runtime session while a non-headless backend owns the terminal; this
  // headless runner carries the flag inertly (the runtime skips headless),
  // exactly like `run --render-once` — live for an integrator's
  // terminal-owning runner through the same host-config seam.
  host_config.session.strict_stdio = invocation.strict_stdio;
  // Theme and persistence follow `run`'s override semantics (a theme fault
  // is the same content failure `run` reports); without --no-persist the
  // enablement derives from the document, settings exactly like `run`.
  try {
    avui::cli::apply_theme_override(invocation.theme, config_path,
                                   *loaded.source.document, host_config);
    avui::cli::apply_persistence(invocation.no_persist, invocation.state,
                                  config_path, *loaded.source.document,
                                  host_config);
  } catch (const avui::cli::ThemeOverrideError &error) {
    throw RecordingSetupError(RecordingErrorCode::Malformed,
                              "cannot select theme: " + std::string(error.what()));
  }
  avui::config::DeclarativeRuntimeHost host(*loaded.plan, backend, clock,
                                            host_config);

  host.pipeline().set_frame_observer([&](const DisplayList &frame) {
    const backend::CapabilityProfile *capabilities =
        host.session().capabilities();
    if (capabilities != nullptr) {
      (void)recorder.capture_capabilities(frame.seq, *capabilities);
    }
    (void)recorder.capture_frame(clock.now_ms(), frame);
  });
  for (const std::string &provider_id : host.providers().provider_order()) {
    host.providers().manager().subscribe(
        provider_id, [&recorder](const avui::data::Sample &sample) {
          (void)recorder.capture_provider(sample);
        });
  }

  host.start();
  std::size_t quiet = 0;
  for (std::size_t iteration = 0; iteration < kMaxHeadlessCycles; ++iteration) {
    const avui::RuntimeCycle cycle = host.run_cycle();
    if (cycle.did_work()) {
      quiet = 0;
      continue;
    }
    if (++quiet >= kQuietHeadlessCycles) {
      break;
    }
  }
  (void)host.request_shutdown("record complete");
  while (host.application().state() != avui::AppState::TERMINATED) {
    (void)host.run_cycle();
  }
  return recorder.finalize(recording_path);
}

// `--set` parsing of the run surface (python parity: cli.py's
// add_assignment): KEY=VALUE with a JSON-typed value falling back to the
// plain string; repeat assignments of one key keep the last value.
void add_assignment(RecordInvocation &invocation,
                    const std::string &assignment) {
  const std::size_t separator = assignment.find('=');
  if (separator == std::string::npos || separator == 0) {
    usage_fault("--set requires a non-empty KEY=VALUE");
  }
  std::string name = assignment.substr(0, separator);
  const std::string spelling = assignment.substr(separator + 1);
  nlohmann::json value = nlohmann::json::parse(spelling, nullptr, false, true);
  if (value.is_discarded()) {
    value = spelling;
  }
  invocation.assignments[std::move(name)] = std::move(value);
}

int record_main(const std::filesystem::path &config,
               const std::filesystem::path &recording_path,
               const ParsedArguments &parsed,
               const RecordingRunner *runner_override) {
  if (config.empty()) {
    usage_fault("record requires CONFIG");
  }
  if (recording_path.empty()) {
    usage_fault("record requires an explicit recording PATH");
  }
  validate_explicit_recording_path(recording_path);
  const bool force = has_switch(parsed, "--force");
  const std::string output_format =
      validated_choice(parsed, "--format", kFormats, 2, "text");
  const std::optional<std::uint32_t> fps = validated_fps(parsed);
  // The run-flag surface validates at the same precedence the python
  // surface uses: parser-level value checks first, then the mode
  // rejection, then the overwrite gate.
  const std::string trust =
      validated_choice(parsed, "--trust", kTrustStances, 3, "");
  // The run surface's colors vocabulary: the same closed set `run` parses,
  // with run's exact colors-invalid fault (python parity: parser-level
  // value checks fire before the mode rejections below).
  std::optional<avui::ColorLevel> colors;
  const auto colors_spelling = flag_value(parsed, "--colors");
  if (colors_spelling.has_value() &&
      !avui::cli::parse_run_colors(*colors_spelling, colors)) {
    usage_fault(translate("cli.run.colors_invalid"));
  }

  RecordInvocation invocation;
  invocation.config = config;
  invocation.recording_path = recording_path;
  invocation.target_fps = fps;
  invocation.no_shell = has_switch(parsed, "--no-shell");
  invocation.profile = flag_value(parsed, "--profile");
  invocation.trust =
      trust.empty() ? std::nullopt : std::optional<std::string>(trust);
  invocation.theme = flag_value(parsed, "--theme");
  const auto state = flag_value(parsed, "--state");
  if (state.has_value()) {
    invocation.state = std::filesystem::path(*state);
  }
  invocation.no_persist = has_switch(parsed, "--no-persist");
  for (const std::string &spelling : parsed.plugin_paths) {
    invocation.plugin_paths.emplace_back(spelling);
  }
  invocation.hardened_plugins = has_switch(parsed, "--hardened-plugins");
  invocation.strict = has_switch(parsed, "--strict");
  invocation.strict_stdio = has_switch(parsed, "--strict-stdio");
  invocation.ascii = has_switch(parsed, "--ascii");
  invocation.colors = colors;
  for (const std::string &assignment : parsed.assignments) {
    add_assignment(invocation, assignment);
  }

  // Crash artifacts fault first with run's --safe-mode requirement; a
  // crash flag riding on --safe-mode then hits the recording refusal
  // below — exactly python's precedence, where the
  // cli.run.crash_flags_require_safe_mode check fires before the
  // cli.run.recording_incompatible one.
  const bool safe_mode = has_switch(parsed, "--safe-mode");
  const bool crash_artifacts =
      flag_value(parsed, "--crash-report").has_value() ||
      flag_value(parsed, "--export-diagnostics").has_value();
  if (crash_artifacts && !safe_mode) {
    usage_fault(translate("cli.run.crash_flags_require_safe_mode"));
  }
  // Recognized-then-rejected modes, with run's exact sentence (python
  // parity: cli.run.recording_incompatible).
  if (has_switch(parsed, "--render-once") || safe_mode) {
    usage_fault(
        "recording cannot be combined with --render-once or --safe-mode");
  }

  confirm_overwrite(recording_path, force);

  const RecordingRunner &runner =
      runner_override != nullptr ? *runner_override : installed_runner();
  if (!runner) {
    usage_fault("no recording runner is installed for the record command");
  }
  RecordingMetadata metadata = [&]() -> RecordingMetadata {
    try {
      return runner(invocation);
    } catch (const RecordingSetupIOError &error) {
      usage_fault(error.what());
    } catch (const RecordingSetupError &error) {
      content_fault(error.what());
    } catch (const RecordingIOError &error) {
      const std::string message = error.what();
      usage_fault(message.rfind("cannot write recording", 0) == 0
                      ? message : "cannot write recording: " + message);
    } catch (const RecordingError &error) {
      content_fault("cannot finalize recording: " + std::string(error.what()));
    }
  }();
  metadata.path = recording_path;
  write_recording_metadata(metadata, output_format);
  return kExitSuccess;
}

} // namespace

void install_recording_runner(RecordingRunner runner) {
  installed_runner() = std::move(runner);
}

void clear_recording_runner() { installed_runner() = nullptr; }

RecordingMetadata headless_recording_runner(
    const RecordInvocation &invocation) {
  return headless_record_run(invocation);
}

int record_command(int argc, char **argv, const RecordingRunner *runner) {
  return guarded([&] {
    const ParsedArguments parsed = parse_arguments(argc, argv, 2);
    if (parsed.positionals.size() < 1) {
      usage_fault("record requires CONFIG");
    }
    if (parsed.positionals.size() < 2) {
      usage_fault("record requires an explicit recording PATH");
    }
    if (parsed.positionals.size() > 2) {
      usage_fault("record accepts exactly CONFIG and PATH");
    }
    return record_main(std::filesystem::path(parsed.positionals[0]),
                       std::filesystem::path(parsed.positionals[1]), parsed,
                       runner);
  });
}

int replay_command(int argc, char **argv, const ScrubHooks *hooks) {
  return guarded([&] {
    const ParsedArguments parsed = parse_arguments(argc, argv, 2);
    reject_replay_fps(parsed);
    reject_replay_run_flags(parsed);
    if (parsed.positionals.empty()) {
      usage_fault("replay requires an explicit recording PATH");
    }
    if (parsed.positionals.size() > 1) {
      usage_fault("replay accepts exactly one recording PATH");
    }
    return replay_main(std::filesystem::path(parsed.positionals[0]), parsed,
                       hooks);
  });
}

int run_recording_command(int argc, char **argv,
                          const RecordingRunner *runner_override,
                          const ScrubHooks *hooks) {
  return guarded([&] {
    const ParsedArguments parsed = parse_arguments(argc, argv, 2);
    const auto replay_path = flag_value(parsed, "--replay");
    const auto record_path = flag_value(parsed, "--record");
    // The replay spelling rejects `--fps` and every other run flag before
    // the mixing checks so the faults keep their exact pre-expansion
    // messages and precedence.
    if (replay_path.has_value()) {
      reject_replay_fps(parsed);
      reject_replay_run_flags(parsed);
    }
    if (parsed.positionals.size() > 1) {
      usage_fault("run accepts at most one CONFIG");
    }
    if (replay_path.has_value() && record_path.has_value()) {
      usage_fault("run --replay cannot be combined with --record");
    }
    if (replay_path.has_value()) {
      if (!parsed.positionals.empty()) {
        usage_fault("run --replay does not load a configuration document");
      }
      return replay_main(std::filesystem::path(*replay_path), parsed, hooks);
    }
    if (record_path.has_value()) {
      if (parsed.positionals.empty()) {
        usage_fault("run requires CONFIG unless --replay is used");
      }
      return record_main(std::filesystem::path(parsed.positionals[0]),
                         std::filesystem::path(*record_path), parsed,
                         runner_override);
    }
    usage_fault("run recording surface requires --record PATH or "
                "--replay PATH");
  });
}

} // namespace avui::cli::recording
