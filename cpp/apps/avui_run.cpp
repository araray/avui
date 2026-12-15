// Native declarative runner for `avui run` (AVUI-CLI-002/003/008,
// AVUI-CFG-026). Validation and construction remain off-terminal; the ANSI/VT
// backend is acquired only after a clean plan and visible trust classification.
#include "avui_doctor.hpp"
#include "cli/cli_l10n.hpp"
#include "terminal_recovery.hpp"

#include <algorithm>
#include <charconv>
#include <cstdint>
#include <filesystem>
#include <iostream>
#include <map>
#include <memory>
#include <optional>
#include <set>
#include <sstream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <system_error>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/backend/headless.hpp>
#include <avui/config/repl_adapter_plugins.hpp>
#include <avui/config/runtime_host.hpp>
#include <avui/config/schema.hpp>
#include <avui/config/validation.hpp>
#include <avui/persistence/crash_report.hpp>
#include <avui/render/pipeline.hpp>
#include <avui/style/selector.hpp>
#include <avui/text/sanitize.hpp>
#include <avui/widget/widget.hpp>
#include <avui/widget/widget_tree.hpp>

#ifndef AVUI_RUN_HAS_ANSI_VT
#define AVUI_RUN_HAS_ANSI_VT 0
#endif

#if AVUI_RUN_HAS_ANSI_VT
#include <avui/backend/ansi_vt.hpp>
#endif

namespace {

using avui::ColorLevel;
using avui::cli::l10n::translate;
using avui::config::TrustStance;
using avui::i18n::Argument;

enum class RunnerMode { Run, ExplainLayout, Doctor, ResetTerminal };
enum class OutputFormat { Text, Json };

class UsageError : public std::runtime_error {
public:
  using std::runtime_error::runtime_error;
};

class ContentError : public std::runtime_error {
public:
  using std::runtime_error::runtime_error;
};

std::string safe_cli_text(std::string_view value) {
  avui::text::SanitizeOptions options;
  options.control = avui::text::ControlPolicy::Drop;
  std::string safe = avui::text::sanitize(value, options);
  std::replace(safe.begin(), safe.end(), '\n', ' ');
  std::replace(safe.begin(), safe.end(), '\r', ' ');
  return safe;
}

struct Options {
  std::filesystem::path config;
  std::map<std::string, nlohmann::json> arguments;
  std::optional<std::string> profile;
  std::optional<TrustStance> trust;
  std::optional<std::uint32_t> fps;
  std::optional<std::string> theme;
  std::optional<std::filesystem::path> state;
  std::optional<std::filesystem::path> crash_report;
  std::optional<std::filesystem::path> diagnostics_export;
  std::optional<ColorLevel> colors;
  std::optional<OutputFormat> format;
  std::optional<std::string> widget_selector;
  std::vector<std::filesystem::path> plugin_paths;
  RunnerMode mode = RunnerMode::Run;
  bool no_shell = false;
  bool strict = false;
  bool ascii = false;
  bool render_once = false;
  bool safe_mode = false;
  bool no_persist = false;
  bool hardened_plugins = false;
  bool help = false;
};

void print_usage(std::ostream &stream) {
  stream << "usage: avui-run CONFIG [--set KEY=VALUE] [--no-shell] "
            "[--profile NAME]\n"
            "                [--trust {inspect-only,restricted,trusted}] "
            "[--strict]\n"
            "                [--fps N] [--ascii] "
            "[--theme NAME|PATH] "
            "[--colors {auto,truecolor,256,16,8,mono}]\n"
            "                [--state PATH] [--no-persist]\n"
            "                [--plugin-path PATH]... [--hardened-plugins]\n"
            "                [--render-once | --safe-mode]"
            " [--crash-report PATH] [--export-diagnostics PATH]\n"
            "       avui-run --reset-terminal\n"
            "       avui-run CONFIG --explain-layout "
            "[--widget SELECTOR] [--format {text,json}]\n"
            "       avui-run --doctor [--plugin-path PATH]... "
            "[--format {text,json}]\n";
}

std::string take_value(int &index, int argc, char **argv,
                       std::string_view option,
                       const std::optional<std::string> &attached) {
  if (attached.has_value()) {
    if (attached->empty()) {
      throw UsageError(translate(
          "cli.dispatch.option_value_required",
          {{"option", Argument::text(std::string(option))}}));
    }
    return *attached;
  }
  if (index + 1 >= argc) {
    throw UsageError(translate(
        "cli.dispatch.option_value_required",
        {{"option", Argument::text(std::string(option))}}));
  }
  ++index;
  return argv[index];
}

void require_boolean_option(std::string_view option,
                            const std::optional<std::string> &attached) {
  if (attached.has_value()) {
    throw UsageError(translate(
        "cli.dispatch.option_no_value",
        {{"option", Argument::text(std::string(option))}}));
  }
}

TrustStance parse_trust(std::string_view value) {
  if (value == "inspect-only") {
    return TrustStance::InspectOnly;
  }
  if (value == "restricted") {
    return TrustStance::Restricted;
  }
  if (value == "trusted") {
    return TrustStance::Trusted;
  }
  throw UsageError(translate("cli.dispatch.trust_invalid"));
}

std::optional<ColorLevel> parse_colors(std::string_view value) {
  if (value == "auto") {
    return std::nullopt;
  }
  if (value == "truecolor") {
    return ColorLevel::TrueColor;
  }
  if (value == "256") {
    return ColorLevel::Colors256;
  }
  if (value == "16") {
    return ColorLevel::Colors16;
  }
  if (value == "8") {
    return ColorLevel::Colors8;
  }
  if (value == "mono") {
    return ColorLevel::Mono;
  }
  throw UsageError(translate("cli.run.colors_invalid"));
}

OutputFormat parse_format(std::string_view value) {
  if (value == "text") {
    return OutputFormat::Text;
  }
  if (value == "json") {
    return OutputFormat::Json;
  }
  throw UsageError(translate("cli.format.invalid"));
}

std::uint32_t parse_fps(std::string_view spelling) {
  std::uint32_t value = 0;
  const char *first = spelling.data();
  const char *last = first + spelling.size();
  const auto parsed = std::from_chars(first, last, value);
  if (parsed.ec != std::errc{} || parsed.ptr != last || value < 1 ||
      value > 120) {
    throw UsageError(translate("cli.run.fps_invalid"));
  }
  return value;
}

void add_assignment(Options &options, std::string assignment) {
  const std::size_t separator = assignment.find('=');
  if (separator == std::string::npos || separator == 0) {
    throw UsageError(translate("cli.set.invalid"));
  }
  std::string name = assignment.substr(0, separator);
  const std::string spelling = assignment.substr(separator + 1);
  nlohmann::json value = nlohmann::json::parse(spelling, nullptr, false, true);
  if (value.is_discarded()) {
    value = spelling;
  }
  options.arguments[std::move(name)] = std::move(value);
}

Options parse_options(int argc, char **argv) {
  Options options;
  bool positional_only = false;
  bool mode_selected = false;
  for (int index = 1; index < argc; ++index) {
    const std::string argument = argv[index];
    if (!positional_only && argument == "--") {
      positional_only = true;
      continue;
    }
    if (!positional_only && argument.rfind("--", 0) == 0) {
      const std::size_t separator = argument.find('=');
      const std::string name = argument.substr(0, separator);
      const std::optional<std::string> attached =
          separator == std::string::npos
              ? std::nullopt
              : std::optional<std::string>(argument.substr(separator + 1));
      if (name == "--help") {
        require_boolean_option(name, attached);
        options.help = true;
      } else if (name == "--set") {
        add_assignment(options, take_value(index, argc, argv, name, attached));
      } else if (name == "--no-shell") {
        require_boolean_option(name, attached);
        options.no_shell = true;
      } else if (name == "--profile") {
        options.profile = take_value(index, argc, argv, name, attached);
      } else if (name == "--trust") {
        options.trust =
            parse_trust(take_value(index, argc, argv, name, attached));
      } else if (name == "--strict") {
        require_boolean_option(name, attached);
        options.strict = true;
      } else if (name == "--fps") {
        options.fps = parse_fps(take_value(index, argc, argv, name, attached));
      } else if (name == "--theme") {
        options.theme = take_value(index, argc, argv, name, attached);
      } else if (name == "--state") {
        options.state =
            std::filesystem::path(take_value(index, argc, argv, name, attached));
      } else if (name == "--no-persist") {
        require_boolean_option(name, attached);
        options.no_persist = true;
      } else if (name == "--ascii") {
        require_boolean_option(name, attached);
        options.ascii = true;
      } else if (name == "--colors") {
        options.colors =
            parse_colors(take_value(index, argc, argv, name, attached));
      } else if (name == "--render-once") {
        require_boolean_option(name, attached);
        options.render_once = true;
      } else if (name == "--safe-mode") {
        require_boolean_option(name, attached);
        options.safe_mode = true;
      } else if (name == "--crash-report") {
        options.crash_report = std::filesystem::path(
            take_value(index, argc, argv, name, attached));
      } else if (name == "--export-diagnostics") {
        options.diagnostics_export = std::filesystem::path(
            take_value(index, argc, argv, name, attached));
      } else if (name == "--explain-layout") {
        require_boolean_option(name, attached);
        if (mode_selected) {
          throw UsageError(translate("cli.run.modes_mutually_exclusive"));
        }
        mode_selected = true;
        options.mode = RunnerMode::ExplainLayout;
      } else if (name == "--doctor") {
        require_boolean_option(name, attached);
        if (mode_selected) {
          throw UsageError(translate("cli.run.modes_mutually_exclusive"));
        }
        mode_selected = true;
        options.mode = RunnerMode::Doctor;
      } else if (name == "--reset-terminal") {
        require_boolean_option(name, attached);
        if (mode_selected) {
          throw UsageError("runner modes are mutually exclusive");
        }
        mode_selected = true;
        options.mode = RunnerMode::ResetTerminal;
      } else if (name == "--format") {
        options.format =
            parse_format(take_value(index, argc, argv, name, attached));
      } else if (name == "--widget") {
        options.widget_selector = take_value(index, argc, argv, name, attached);
      } else if (name == "--plugin-path") {
        options.plugin_paths.emplace_back(
            take_value(index, argc, argv, name, attached));
      } else if (name == "--hardened-plugins") {
        require_boolean_option(name, attached);
        options.hardened_plugins = true;
      } else {
        throw UsageError(translate(
            "cli.dispatch.unknown_option", {{"option", Argument::text(name)}}));
      }
      continue;
    }
    if (!options.config.empty()) {
      throw UsageError(translate("cli.dispatch.config_exactly_one"));
    }
    options.config = argument;
  }
  if (!options.help) {
    if ((options.mode == RunnerMode::Doctor ||
         options.mode == RunnerMode::ResetTerminal) &&
        !options.config.empty()) {
      throw UsageError(translate(
          "cli.dispatch.config_refused",
          {{"command", Argument::text(options.mode == RunnerMode::Doctor
                                          ? "--doctor"
                                          : "--reset-terminal")}}));
    }
    if (options.mode != RunnerMode::Doctor &&
        options.mode != RunnerMode::ResetTerminal && options.config.empty()) {
      throw UsageError(translate("cli.run.config_required"));
    }
  }
  if (options.mode == RunnerMode::Run &&
      (options.format.has_value() || options.widget_selector.has_value())) {
    throw UsageError(translate("cli.run.tooling_flags_required"));
  }
  if (options.safe_mode &&
      (options.mode != RunnerMode::Run || options.render_once ||
       options.fps.has_value() || options.theme.has_value() || options.ascii ||
       options.colors.has_value() || options.trust.has_value() ||
       options.state.has_value() || options.no_persist)) {
    throw UsageError(translate("cli.run.safe_mode_conflict"));
  }
  if (!options.safe_mode &&
      (options.crash_report.has_value() ||
       options.diagnostics_export.has_value())) {
    throw UsageError(translate("cli.run.crash_flags_require_safe_mode"));
  }
  if (options.mode == RunnerMode::ExplainLayout &&
      (options.render_once || options.safe_mode || options.fps.has_value() ||
       options.ascii || options.colors.has_value() ||
       options.theme.has_value() || options.profile.has_value() ||
       options.trust.has_value() || options.no_shell || options.strict ||
       options.state.has_value() || options.no_persist ||
       !options.arguments.empty() || !options.plugin_paths.empty() ||
       options.hardened_plugins)) {
    throw UsageError(translate("cli.run.explain_layout_flags"));
  }
  if (options.mode == RunnerMode::Doctor &&
      (options.render_once || options.safe_mode || options.fps.has_value() ||
       options.ascii || options.colors.has_value() ||
       options.theme.has_value() || options.profile.has_value() ||
       options.trust.has_value() || options.no_shell || options.strict ||
       options.state.has_value() || options.no_persist ||
       !options.arguments.empty() || options.widget_selector.has_value() ||
       options.hardened_plugins)) {
    throw UsageError(translate("cli.run.doctor_flags"));
  }
  if (options.mode == RunnerMode::ResetTerminal &&
      (options.render_once || options.safe_mode || options.fps.has_value() ||
       options.ascii || options.colors.has_value() ||
       options.theme.has_value() || options.profile.has_value() ||
       options.trust.has_value() || options.no_shell || options.strict ||
       options.state.has_value() || options.no_persist ||
       !options.arguments.empty() || options.widget_selector.has_value() ||
       options.format.has_value() || options.crash_report.has_value() ||
       options.diagnostics_export.has_value() || options.hardened_plugins ||
       !options.plugin_paths.empty())) {
    throw UsageError("--reset-terminal takes no other options");
  }
  return options;
}

std::set<std::string> trusted_capabilities() {
  std::set<std::string> grants;
  const nlohmann::json &profiles =
      avui::config::profile_matrix_document().at("profiles");
  for (const auto &profile : profiles) {
    const auto capabilities = profile.find("capabilities");
    if (capabilities == profile.end() || !capabilities->is_object()) {
      continue;
    }
    for (auto capability = capabilities->begin();
         capability != capabilities->end(); ++capability) {
      if (capability.value().is_string() &&
          capability.value().get<std::string>() == "allowlisted") {
        grants.insert(capability.key());
      }
    }
  }
  return grants;
}

bool has_repl_manifest_suffix(const std::filesystem::path &path) {
  const std::string name = path.filename().string();
  return name.size() >= avui::config::kReplAdapterPluginSuffix.size() &&
         name.compare(name.size() -
                          avui::config::kReplAdapterPluginSuffix.size(),
                      avui::config::kReplAdapterPluginSuffix.size(),
                      avui::config::kReplAdapterPluginSuffix) == 0;
}

std::filesystem::path
resolve_plugin_path(const Options &options,
                    const avui::config::SourceDocument &document,
                    std::size_t index, const std::string &spelling) {
  std::filesystem::path selected(spelling);
  if (selected.is_absolute()) {
    return selected;
  }
  const std::string source =
      document.location_for("/plugins/" + std::to_string(index) + "/path").file;
  std::filesystem::path base = options.config.parent_path();
  if (!source.empty() && source.front() != '<') {
    base = std::filesystem::path(source).parent_path();
  }
  return base / selected;
}

void load_repl_adapter_plugins(
    const Options &options, const avui::config::SourceDocument &document,
    TrustStance trust, avui::config::ReplAdapterRegistry &registry,
    avui::widgets::AgentCompletionRegistry &completions) {
  const auto declarations = document.value.find("plugins");
  if (declarations == document.value.end() || !declarations->is_array() ||
      declarations->empty()) {
    return;
  }

  avui::config::ReplAdapterDiscoveryOptions discovery;
  discovery.roots = options.plugin_paths;
  discovery.hardened = options.hardened_plugins;
  for (std::size_t index = 0; index < declarations->size(); ++index) {
    const auto &declaration = (*declarations)[index];
    if (!declaration.is_object()) {
      continue;
    }
    const auto name = declaration.find("name");
    if (name == declaration.end() || !name->is_string()) {
      continue;
    }
    const std::string package = name->get<std::string>();
    if (!discovery.allowlist.insert(package).second) {
      std::cerr << "avui: "
                << translate("cli.run.adapter_declared_twice",
                             {{"package", Argument::text(package)}})
                << '\n';
      return;
    }
    if (trust == TrustStance::Trusted) {
      discovery.trusted_plugins.insert(package);
    }
    const auto version = declaration.find("version");
    if (version != declaration.end() && version->is_string()) {
      discovery.selected_versions[package] = version->get<std::string>();
    }
    std::set<std::string> capabilities;
    const auto declared_capabilities = declaration.find("capabilities");
    if (declared_capabilities != declaration.end() &&
        declared_capabilities->is_array()) {
      for (const auto &capability : *declared_capabilities) {
        if (capability.is_string()) {
          capabilities.insert(capability.get<std::string>());
        }
      }
    }
    discovery.declared_capabilities[package] = std::move(capabilities);

    const auto path = declaration.find("path");
    if (path == declaration.end() || !path->is_string()) {
      continue;
    }
    const std::filesystem::path resolved =
        resolve_plugin_path(options, document, index, path->get<std::string>());
    std::error_code error;
    const bool regular = std::filesystem::is_regular_file(resolved, error);
    if (has_repl_manifest_suffix(resolved) || (!error && regular)) {
      discovery.explicit_manifests.push_back(resolved);
      discovery.roots.push_back(resolved.parent_path());
    } else {
      discovery.roots.push_back(resolved);
    }
  }
  if (trust == TrustStance::Trusted) {
    discovery.granted_capabilities = trusted_capabilities();
  }

  avui::config::ReplAdapterPackageCatalog packages;
  avui::config::ReplAdapterDiscoveryReport report;
  try {
    report = avui::config::ReplAdapterPluginLoader(registry, packages)
                 .discover(discovery);
  } catch (const std::exception &error) {
    std::cerr << "avui: "
              << translate("cli.run.adapter_disabled",
                           {{"message", Argument::text(error.what())},
                            {"path", Argument::text("")}})
              << '\n';
    return;
  }
  for (const auto &diagnostic : report.diagnostics) {
    std::cerr << "avui: "
              << translate(
                     "cli.run.adapter_disabled",
                     {{"message", Argument::text(diagnostic.message)},
                      {"path", Argument::text(" [" +
                                              diagnostic.path.string() + "]")}})
              << '\n';
  }
  for (const std::string &package : discovery.allowlist) {
    if (std::find(report.loaded_plugins.begin(), report.loaded_plugins.end(),
                  package) == report.loaded_plugins.end()) {
      std::cerr << "avui: "
                << translate("cli.run.adapter_not_loaded",
                             {{"package", Argument::text(package)}})
                << '\n';
    }
  }
  for (const std::string &name : report.loaded_adapters) {
    const auto *registration = registry.lookup(name);
    if (registration == nullptr ||
        registration->descriptor.kind !=
            avui::config::ReplAdapterKind::Completion) {
      continue;
    }
    try {
      registry.install_completion(name, nlohmann::json::object(), completions);
    } catch (const std::exception &error) {
      std::cerr << "avui: "
                << translate("cli.run.adapter_completion_failed",
                             {{"name", Argument::text(name)},
                              {"reason", Argument::text(error.what())}})
                << '\n';
    }
  }
}

void configure_theme_override(const Options &options,
                              const avui::config::SourceDocument &document,
                              avui::config::RuntimeHostConfig &host_config) {
  if (!options.theme.has_value()) {
    return;
  }

  const nlohmann::json *selected = nullptr;
  std::size_t selected_index = 0;
  const auto themes = document.value.find("themes");
  if (themes != document.value.end() && themes->is_array()) {
    for (std::size_t index = 0; index < themes->size(); ++index) {
      const nlohmann::json &candidate = (*themes)[index];
      if (!candidate.is_object()) {
        continue;
      }
      const auto name = candidate.find("name");
      if (name != candidate.end() && name->is_string() &&
          name->get_ref<const std::string &>() == *options.theme) {
        selected = &candidate;
        selected_index = index;
        break;
      }
    }
  }

  if (selected == nullptr) {
    host_config.theme_path = std::filesystem::path(*options.theme);
    return;
  }

  const auto path = selected->find("path");
  if (path != selected->end() && path->is_string()) {
    std::filesystem::path resolved(path->get<std::string>());
    if (resolved.is_relative()) {
      const std::string source =
          document
              .location_for("/themes/" + std::to_string(selected_index) +
                            "/path")
              .file;
      const std::filesystem::path base =
          !source.empty() && source.front() != '<'
              ? std::filesystem::path(source).parent_path()
              : options.config.parent_path();
      resolved = base / resolved;
    }
    host_config.theme_path = resolved.lexically_normal();
    return;
  }

  nlohmann::json theme_document = nlohmann::json::object();
  const auto styles = selected->find("styles");
  if (styles != selected->end()) {
    if (!styles->is_object()) {
      throw ContentError(translate("cli.run.theme_styles_not_object"));
    }
    theme_document = *styles;
  }
  theme_document["schema"] = std::string(avui::style::Theme::kSchema);
  theme_document["name"] = *options.theme;
  theme_document["version"] = selected->value("version", "1.0.0");
  const auto tokens = selected->find("tokens");
  if (tokens != selected->end()) {
    theme_document["tokens"] = *tokens;
  }
  try {
    host_config.theme = avui::style::Theme::from_json(theme_document);
  } catch (const std::exception &error) {
    throw ContentError(translate(
        "cli.run.theme_invalid",
        {{"theme", Argument::text(*options.theme)},
         {"reason", Argument::text(error.what())}}));
  }
}

void configure_persistence(const Options &options,
                           const avui::config::SourceDocument &document,
                           avui::config::RuntimeHostConfig &host_config) {
  if (options.no_persist) {
    host_config.persistence_enabled = false;
  }
  if (options.state.has_value()) {
    host_config.state_path = options.state;
    return;
  }

  const auto persistence = document.value.find("persistence");
  if (persistence == document.value.end() || !persistence->is_object()) {
    return;
  }
  const auto path = persistence->find("path");
  if (path == persistence->end() || !path->is_string()) {
    return;
  }
  std::filesystem::path resolved(path->get<std::string>());
  if (resolved.is_relative()) {
    const std::string source = document.location_for("/persistence/path").file;
    const std::filesystem::path base =
        !source.empty() && source.front() != '<'
            ? std::filesystem::path(source).parent_path()
            : options.config.parent_path();
    resolved = base / resolved;
  }
  host_config.state_path = resolved.lexically_normal();
}

void write_diagnostics(const avui::config::ConstructionResult &result,
                       const std::filesystem::path &config) {
  for (const auto &diagnostic : result.source.diagnostics) {
    const std::string file = diagnostic.location.file.empty()
                                 ? config.string()
                                 : diagnostic.location.file;
    std::cerr << file << ':' << diagnostic.location.line << ':'
              << diagnostic.location.column << ": "
              << avui::config::to_string(diagnostic.severity) << ' '
              << diagnostic.code << ": " << diagnostic.message;
    if (!diagnostic.object_path.empty()) {
      std::cerr << " [" << diagnostic.object_path << ']';
    }
    std::cerr << '\n';
    if (diagnostic.suggestion.has_value()) {
      std::cerr << translate(
                       "cli.diagnostic.suggestion",
                       {{"detail", Argument::text(*diagnostic.suggestion)}})
                << '\n';
    }
  }
}

void write_set(std::ostream &stream, const std::set<std::string> &values) {
  if (values.empty()) {
    stream << "none";
    return;
  }
  bool first = true;
  for (const auto &value : values) {
    if (!first) {
      stream << ',';
    }
    stream << value;
    first = false;
  }
}

std::size_t declared_count(const nlohmann::json &plan, std::string_view key) {
  const auto found = plan.find(std::string(key));
  return found != plan.end() && (found->is_array() || found->is_object())
             ? found->size()
             : 0;
}

void write_safe_mode_report(const Options &options,
                            const avui::config::ConstructionPlan &plan,
                            bool executable_artifact) {
  const nlohmann::json &application = plan.value.at("application");
  const std::string application_id = application.at("id").get<std::string>();
  const std::filesystem::path crash_path = options.crash_report.value_or(
      avui::persistence::resolve_crash_report_path(application_id));
  std::optional<nlohmann::json> crash_report;
  std::string crash_line = translate("cli.safe_mode.crash_report_absent");
  std::string crash_summary_line =
      translate("cli.safe_mode.crash_summary_absent");
  if (std::filesystem::exists(crash_path)) {
    try {
      crash_report = avui::persistence::load_crash_report(crash_path);
      const auto summary =
          avui::persistence::summarize_crash_report(crash_path, *crash_report);
      crash_line = translate(
          "cli.safe_mode.crash_report",
          {{"path", Argument::text(safe_cli_text(summary.path.string()))}});
      crash_summary_line = translate(
          "cli.safe_mode.crash_summary",
          {{"kind", Argument::text(summary.type)},
           {"summary", Argument::text(summary.summary)}});
    } catch (const std::exception &) {
      crash_line = translate("cli.safe_mode.crash_report_unreadable");
      crash_summary_line = translate("cli.safe_mode.crash_summary_unavailable");
    }
  }
  std::string diagnostics_line =
      translate("cli.safe_mode.diagnostics_not_requested");
  if (options.diagnostics_export.has_value()) {
    const nlohmann::json configuration = {
        {"valid", true},
        {"profile", application.at("profile")},
        {"classification", executable_artifact ? "executable" : "inert"},
        {"views", declared_count(plan.value, "views")},
        {"widgets", declared_count(plan.value, "widgets")},
        {"providers", declared_count(plan.value, "provider_order")},
        {"commands", declared_count(plan.value, "command_order")},
        {"plugins", declared_count(plan.value.at("declarations"), "plugins")},
    };
    const auto exported = avui::persistence::write_diagnostics_export(
        *options.diagnostics_export, application, configuration, crash_report);
    diagnostics_line = translate(
        "cli.safe_mode.diagnostics_export",
        {{"path", Argument::text(safe_cli_text(exported.string()))}});
  }
  std::cout
      << translate("cli.safe_mode.header") << '\n'
      << translate("cli.safe_mode.configuration") << '\n'
      << translate("cli.safe_mode.application",
                   {{"id", Argument::text(
                              application.at("id").get<std::string>())}})
      << '\n'
      << translate(
             "cli.safe_mode.profile",
             {{"profile", Argument::text(
                              application.at("profile").get<std::string>())}})
      << '\n'
      << translate("cli.validation.classification",
                   {{"artifact", Argument::text(executable_artifact
                                                    ? "executable"
                                                    : "inert")}})
      << '\n'
      << translate(
             "cli.safe_mode.views",
             {{"count", Argument::number(static_cast<double>(
                            declared_count(plan.value, "views")))}})
      << '\n'
      << translate(
             "cli.safe_mode.widgets",
             {{"count", Argument::number(static_cast<double>(
                            declared_count(plan.value, "widgets")))}})
      << '\n'
      << translate(
             "cli.safe_mode.providers",
             {{"count", Argument::number(static_cast<double>(
                            declared_count(plan.value, "provider_order")))}})
      << '\n'
      << translate(
             "cli.safe_mode.commands",
             {{"count", Argument::number(static_cast<double>(
                            declared_count(plan.value, "command_order")))}})
      << '\n'
      << translate(
             "cli.safe_mode.plugins",
             {{"count", Argument::number(static_cast<double>(declared_count(
                            plan.value.at("declarations"), "plugins")))}})
      << '\n'
      << translate("cli.safe_mode.transports") << '\n'
      << translate("cli.safe_mode.terminal") << '\n'
      << crash_line << '\n'
      << crash_summary_line << '\n'
      << diagnostics_line << '\n';
  if (!std::cout) {
    throw std::runtime_error(translate("cli.write.safe_mode_failed"));
  }
}

using WidgetSources = std::map<std::string, nlohmann::json>;
using LayoutRecords = std::map<std::string, const avui::layout::LayoutRecord *>;

WidgetSources
planned_widget_sources(const avui::config::ConstructionPlan &plan) {
  WidgetSources sources;
  const auto widgets = plan.value.find("widgets");
  if (widgets == plan.value.end() || !widgets->is_array()) {
    return sources;
  }
  for (const auto &widget : *widgets) {
    if (!widget.is_object()) {
      continue;
    }
    const auto id = widget.find("id");
    const auto source = widget.find("source");
    if (id != widget.end() && id->is_string() && source != widget.end() &&
        source->is_object()) {
      sources[id->get<std::string>()] = *source;
    }
  }
  return sources;
}

LayoutRecords
index_layout_records(const avui::layout::LayoutRecorder &recorder) {
  LayoutRecords records;
  for (const avui::layout::LayoutRecord &record : recorder.records()) {
    records[record.node_id] = &record;
  }
  return records;
}

std::optional<nlohmann::json>
layout_derivation(const avui::Widget &widget, const LayoutRecords &records,
                  const WidgetSources &sources,
                  const std::set<std::string> &selected, bool filter_active,
                  bool selected_ancestor = false) {
  const std::string id(widget.id());
  const bool matched = !filter_active || selected.count(id) != 0;
  const bool include_descendants = selected_ancestor || matched;

  nlohmann::json children = nlohmann::json::array();
  for (std::size_t index = 0; index < widget.child_count(); ++index) {
    const avui::Widget *child = widget.child_widget(index);
    if (child == nullptr) {
      continue;
    }
    auto derivation = layout_derivation(*child, records, sources, selected,
                                        filter_active, include_descendants);
    if (derivation.has_value()) {
      children.push_back(std::move(*derivation));
    }
  }

  const auto record = records.find(id);
  if (record == records.end() ||
      (filter_active && !matched && !selected_ancestor && children.empty())) {
    return std::nullopt;
  }

  const nlohmann::json raw = avui::layout::to_json(*record->second);
  const auto source = sources.find(id);
  return nlohmann::json{{"id", id},
                        {"type", std::string(widget.type_name())},
                        {"selected", filter_active && selected.count(id) != 0},
                        {"requested",
                         {{"arranged_by", raw.at("arranged_by")},
                          {"unit", raw.at("requested_unit")},
                          {"constraint", raw.at("constraint")}}},
                        {"measured", raw.at("measured")},
                        {"arranged", raw.at("arranged")},
                        {"overflow",
                         {{"decision", raw.at("overflow")},
                          {"content", raw.at("content")},
                          {"clipped", raw.at("clipped")},
                          {"too_small", raw.at("too_small")}}},
                        {"source", source == sources.end()
                                       ? nlohmann::json(nullptr)
                                       : source->second},
                        {"children", std::move(children)}};
}

std::set<std::string> select_widgets(const std::optional<std::string> &selector,
                                     avui::WidgetTree &tree) {
  std::set<std::string> selected;
  if (!selector.has_value()) {
    return selected;
  }
  const avui::tags::TypeRegistry *types =
      tree.tag_index() != nullptr ? &tree.tag_index()->types() : nullptr;
  avui::style::SelectorResult compiled =
      avui::style::compile_selector(*selector, types);
  if (!compiled.ok()) {
    const std::string detail =
        compiled.diagnostics.empty()
            ? translate("cli.run.selector_invalid")
            : compiled.diagnostics.front().message;
    throw UsageError(translate("cli.run.widget_selector_invalid",
                               {{"detail", Argument::text(detail)}}));
  }
  for (avui::Widget *widget : tree.preorder()) {
    if (widget != nullptr && compiled.selector->matches(*widget)) {
      selected.emplace(widget->id());
    }
  }
  return selected;
}

nlohmann::json build_layout_report(const Options &options,
                                   avui::config::DeclarativeRuntimeHost &host,
                                   const WidgetSources &sources) {
  const auto &metrics = host.pipeline().last_metrics();
  if (!metrics.has_value() || !metrics->commit_succeeded) {
    throw std::runtime_error(translate("cli.run.layout_no_frame"));
  }
  const LayoutRecords records =
      index_layout_records(host.pipeline().layout_recorder());
  const bool filter_active = options.widget_selector.has_value();
  const std::set<std::string> selected =
      select_widgets(options.widget_selector, host.tree());
  if (filter_active && selected.empty()) {
    throw ContentError(translate("cli.run.selector_no_match"));
  }

  nlohmann::json roots = nlohmann::json::array();
  for (const auto &root : host.tree().roots()) {
    if (root == nullptr) {
      continue;
    }
    auto derivation =
        layout_derivation(*root, records, sources, selected, filter_active);
    if (derivation.has_value()) {
      roots.push_back(std::move(*derivation));
    }
  }
  if (roots.empty()) {
    throw ContentError(translate("cli.run.layout_no_widgets"));
  }

  const avui::Size viewport = host.pipeline().viewport();
  return nlohmann::json{
      {"schema", "avui.layout-explanation/v1"},
      {"config", options.config.string()},
      {"view", host.selected_view_id()},
      {"viewport", {{"width", viewport.width}, {"height", viewport.height}}},
      {"epoch", metrics->epoch},
      {"pass", metrics->layout_passes},
      {"settled", !metrics->layout_oscillated},
      {"selector", options.widget_selector.has_value()
                       ? nlohmann::json(*options.widget_selector)
                       : nlohmann::json(nullptr)},
      {"roots", std::move(roots)}};
}

void write_layout_rows(const nlohmann::json &node, std::size_t depth) {
  std::cout << std::string(depth * 2, ' ') << node.at("id").get<std::string>()
            << " (" << node.at("type").get<std::string>() << ") | "
            << node.at("requested").dump() << " | "
            << node.at("measured").dump() << " | " << node.at("arranged").dump()
            << " | " << node.at("overflow").dump() << " | "
            << node.at("source").dump() << '\n';
  for (const auto &child : node.at("children")) {
    write_layout_rows(child, depth + 1);
  }
}

void write_layout_report(const nlohmann::json &report, OutputFormat format) {
  if (format == OutputFormat::Json) {
    std::cout << report.dump(2) << '\n';
    return;
  }
  const auto &viewport = report.at("viewport");
  std::cout << translate(
                   "cli.layout.header",
                   {{"config", Argument::text(
                                   report.at("config").get<std::string>())}})
            << '\n'
            << translate(
                   "cli.layout.summary",
                   {{"view", Argument::text(
                                 report.at("view").get<std::string>())},
                    {"width",
                     Argument::number(viewport.at("width").get<double>())},
                    {"height",
                     Argument::number(viewport.at("height").get<double>())},
                    {"epoch", Argument::number(report.at("epoch").get<double>())},
                    {"pass", Argument::number(report.at("pass").get<double>())},
                    {"settled",
                     Argument::text(report.at("settled").get<bool>() ? "yes"
                                                                     : "no")}})
            << '\n'
            << translate("cli.layout.columns") << '\n';
  for (const auto &root : report.at("roots")) {
    write_layout_rows(root, 0);
  }
}

void shutdown_host(avui::config::DeclarativeRuntimeHost &host,
                   std::string reason) {
  if (host.request_shutdown(std::move(reason)) == avui::PostResult::Rejected) {
    throw std::runtime_error(translate("cli.run.shutdown_rejected"));
  }
  while (host.application().state() == avui::AppState::RUNNING) {
    (void)host.run_cycle();
  }
}

std::string plan_application_version(const nlohmann::json &application) {
  const auto version = application.find("version");
  return version != application.end() && version->is_string()
             ? version->get<std::string>()
             : "0.0.0";
}

// AVUI-REL-013/014: the interactive lifetime of the runner is covered by the
// emergency restoration handlers. Installation happens before the terminal is
// acquired (so the descriptor is still pristine) and the handlers are removed
// on every exit path — restoration-before-diagnostics ordering stays with the
// in-process owner (RuntimeSession), while the emergency layer only covers
// what in-process restoration cannot reach: fatal signals and teardown that
// never returns (watchdog).
class EmergencyRestoreGuard {
public:
  EmergencyRestoreGuard() {
    avui::cli::recovery::EmergencyRestoreOptions emergency;
    emergency.output_fd = 1;
    installed_ = avui::cli::recovery::install_emergency_terminal_restore(
        emergency);
    if (!installed_) {
      std::cerr << "avui: emergency terminal restoration could not be "
                   "installed\n";
    }
  }
  ~EmergencyRestoreGuard() {
    avui::cli::recovery::disarm_emergency_watchdog();
    if (installed_) {
      avui::cli::recovery::remove_emergency_terminal_restore();
    }
  }
  EmergencyRestoreGuard(const EmergencyRestoreGuard &) = delete;
  EmergencyRestoreGuard &operator=(const EmergencyRestoreGuard &) = delete;

  bool installed() const { return installed_; }
  static void arm_watchdog() {
    (void)avui::cli::recovery::arm_emergency_watchdog();
  }
  static void disarm_watchdog() {
    avui::cli::recovery::disarm_emergency_watchdog();
  }

private:
  bool installed_ = false;
};

int write_fatal_crash_report(
    const Options &options, const nlohmann::json &application,
    const std::exception &error, int exit_code, std::string lifecycle_state,
    const std::vector<std::string> &diagnostics = {}) {
  try {
    const std::string application_id =
        application.at("id").get<std::string>();
    avui::persistence::CrashReportContext context;
    context.application_id = application_id;
    context.application_version = plan_application_version(application);
    context.lifecycle_state = std::move(lifecycle_state);
    context.terminal_profile = "ansi-vt";
    context.recent_events.reserve(diagnostics.size());
    for (const std::string &diagnostic : diagnostics) {
      context.recent_events.push_back(
          {{"type", "diagnostic"}, {"summary", diagnostic}});
    }
    const auto report = avui::persistence::build_crash_report(context, error);
    const auto path = avui::persistence::resolve_crash_report_path(
        application_id, options.state);
    const auto written = avui::persistence::write_crash_report(path, report);
    std::cerr << "avui: "
              << translate(
                     "cli.crash.report_written",
                     {{"path", Argument::text(safe_cli_text(written.string()))}})
              << '\n';
  } catch (...) {
    std::cerr << "avui: " << translate("cli.crash.report_unavailable") << '\n';
  }
  return exit_code;
}

int run(const Options &options) {
  if (options.mode == RunnerMode::ResetTerminal) {
    // AVUI-REL-014: explicit repair path for a terminal left corrupted when
    // in-process restoration failed or was never reached. Side-effect
    // bounded: sane termios plus the restoration sequence, nothing else.
    const avui::cli::recovery::TerminalResetResult result =
        avui::cli::recovery::reset_terminal_fds(/*input_fd=*/0,
                                                /*output_fd=*/1);
    if (!result.ok) {
      std::cerr << "avui: terminal reset failed: " << result.detail << '\n';
      return 2;
    }
    std::cout << "avui: terminal reset: " << result.detail << '\n';
    return 0;
  }
  if (options.mode == RunnerMode::Doctor) {
    const nlohmann::json report =
        avui::cli::build_doctor_report(options.plugin_paths);
    avui::cli::write_doctor_report(
        std::cout, report,
        options.format.value_or(OutputFormat::Text) == OutputFormat::Json);
    if (!std::cout) {
      throw std::runtime_error(translate("cli.write.doctor_failed"));
    }
    return 0;
  }
  const bool explain_layout = options.mode == RunnerMode::ExplainLayout;
  const bool safe_mode = options.safe_mode;
  const bool explicit_trust = options.trust.has_value();
  const TrustStance trust = options.trust.value_or(
      explain_layout || safe_mode ? TrustStance::InspectOnly
                                  : TrustStance::Restricted);
  const std::optional<std::string> effective_profile =
      explain_layout || safe_mode
          ? options.profile
          : (explicit_trust ? options.profile
                            : std::optional<std::string>("restricted"));

  if (!explain_layout && !safe_mode && !explicit_trust &&
      options.profile.has_value() && *options.profile != "restricted") {
    std::cerr << "avui: "
              << translate("cli.run.profile_requires_trust",
                           {{"profile",
                             Argument::text("'" + *options.profile + "'")}})
              << '\n';
  }

  avui::config::CompositionOptions composition;
  composition.arguments = options.arguments;
  avui::config::StructuralValidationOptions structural;
  structural.strict_unknown_keys = options.strict;
  avui::config::RegistryValidationOptions registry;
  registry.profile_override = effective_profile;
  registry.allow_optional_plugin_declarations = !explain_layout;
  avui::config::SemanticValidationOptions semantic;
  semantic.strict = options.strict;
  avui::config::SecurityValidationOptions security;
  security.trust = trust;
  security.profile_override = effective_profile;
  security.no_shell = options.no_shell;
  if (trust == TrustStance::Trusted) {
    security.granted_capabilities = trusted_capabilities();
  }
  avui::config::ConstructionPlanOptions construction;
  construction.profile_override = effective_profile;
  construction.strict_unknown_keys = options.strict;

  avui::config::ConstructionResult result =
      avui::config::load_fully_validated_app(
          options.config, std::move(composition), std::move(structural),
          std::move(registry), std::move(semantic), std::move(security),
          std::move(construction));
  write_diagnostics(result, options.config);
  if (!result.ok()) {
    return result.source.environment_error ? 2 : 1;
  }

  const auto classification =
      avui::config::classify_app_security(*result.source.document);
  const std::string profile =
      result.plan->value.at("application").at("profile").get<std::string>();
  std::ostringstream capabilities;
  write_set(capabilities, classification.required_capabilities);
  std::cerr << "avui: "
            << translate(
                   safe_mode ? "cli.run.trust_banner_safe_mode"
                             : (explicit_trust
                                    ? "cli.run.trust_banner_explicit"
                                    : "cli.run.trust_banner_default"),
                   {{"trust",
                     Argument::text(std::string(avui::config::to_string(trust)))},
                    {"profile", Argument::text(profile)},
                    {"classification",
                     Argument::text(classification.executable_artifact
                                        ? "executable"
                                        : "inert")},
                    {"capabilities", Argument::text(capabilities.str())}})
            << '\n';

  if (safe_mode) {
    write_safe_mode_report(options, *result.plan,
                           classification.executable_artifact);
    return 0;
  }

  if (!explain_layout && trust == TrustStance::InspectOnly) {
    std::cerr << "avui: " << translate("cli.run.inspect_only_notice") << '\n';
    return 1;
  }

  const avui::backend::EnvHints environment =
      avui::backend::EnvHints::from_process_env();
  const bool dumb_terminal =
      environment.term == std::optional<std::string>("dumb");
  // AVUI-BCK-010: a dumb terminal never enters interactive acquisition; the
  // explicit spelling makes the same validated headless path useful to pipes.
  const bool render_once =
      !explain_layout && (options.render_once || dumb_terminal);

  // Optional code is discovered and compatibility-checked while the terminal
  // is still pristine. Safe mode returned above and one-frame/tooling paths do
  // not import plugins.
  avui::config::ReplAdapterRegistry repl_adapters;
  avui::widgets::AgentCompletionRegistry agent_completions;
  if (!explain_layout && !render_once) {
    load_repl_adapter_plugins(options, *result.source.document, trust,
                              repl_adapters, agent_completions);
  }

  const WidgetSources sources =
      explain_layout ? planned_widget_sources(*result.plan) : WidgetSources{};

  std::unique_ptr<avui::backend::Backend> backend;
  avui::backend::HeadlessBackend *plain_backend = nullptr;
  if (explain_layout) {
    backend = std::make_unique<avui::backend::HeadlessBackend>();
  } else if (render_once) {
    avui::backend::HeadlessBackend::Config plain_config;
    avui::backend::DiscoveryRequest discovery;
    discovery.env = environment;
    discovery.size = plain_config.size;
    discovery.backend_name = "headless";
    discovery.backend_version = plain_config.backend_version;
    discovery.terminal_cache_key = "render-once";
    auto plain = std::make_unique<avui::backend::HeadlessBackend>(
        plain_config, avui::backend::discover_profile(discovery));
    plain_backend = plain.get();
    backend = std::move(plain);
  } else {
#if AVUI_RUN_HAS_ANSI_VT
    avui::backend::ansi_vt::AnsiVtBackend::Config backend_config;
    // BCK-020: the application settings channel opts into the bounded
    // OSC52 clipboard producer. Schema validation fixed the spelling, and an
    // absent setting keeps the backend's "off" default.
    backend_config.clipboard_write =
        result.plan->value.at("effective_settings")
            .value("clipboard_write", std::string("off"));
    backend_config.enable_active_probes = true;
    backend_config.color_level_override =
        options.ascii ? std::optional<ColorLevel>(ColorLevel::Colors8)
                      : options.colors;
    backend = avui::backend::ansi_vt::make_native_terminal_backend(
        std::move(backend_config));
#else
    std::cerr << "avui: " << translate("cli.run.ansi_backend_absent") << '\n';
    return 2;
#endif
  }
  avui::SystemClock clock;
  avui::config::RuntimeHostConfig host_config;
  host_config.target_fps = options.fps;
  host_config.activate_providers = !explain_layout && !render_once;
  host_config.force_ascii = options.ascii;
  host_config.approval_trusted = trust == TrustStance::Trusted;
  host_config.agent_completions = &agent_completions;
  // The construction plan is moved into the host. Retain only inert metadata
  // required by a post-restoration fatal report.
  const nlohmann::json crash_application =
      result.plan->value.at("application");

  // AVUI-REL-013/014: emergency restoration covers the interactive lifetime
  // only; tooling modes never touch the terminal.
  std::optional<EmergencyRestoreGuard> emergency_guard;
  if (!explain_layout && !render_once) {
    emergency_guard.emplace();
  }
  const auto arm_exit_watchdog = [&emergency_guard] {
    if (emergency_guard.has_value()) {
      EmergencyRestoreGuard::arm_watchdog();
    }
  };
  const auto disarm_exit_watchdog = [&emergency_guard] {
    if (emergency_guard.has_value()) {
      EmergencyRestoreGuard::disarm_watchdog();
    }
  };

  std::unique_ptr<avui::config::DeclarativeRuntimeHost> host;
  try {
    configure_theme_override(options, *result.source.document, host_config);
    configure_persistence(options, *result.source.document, host_config);
    host = std::make_unique<avui::config::DeclarativeRuntimeHost>(
        std::move(*result.plan), *backend, clock, std::move(host_config));
  } catch (const ContentError &error) {
    std::cerr << "avui: "
              << translate("cli.run.theme_select_failed",
                           {{"reason", Argument::text(error.what())}})
              << '\n';
    return 1;
  } catch (const avui::config::RuntimeHostError &error) {
    std::cerr << "avui: "
              << translate("cli.run.construct_failed",
                           {{"reason", Argument::text(error.what())}})
              << '\n';
    return error.environment_error() ? 2 : 1;
  } catch (const std::exception &error) {
    std::cerr << "avui: "
              << translate("cli.run.construct_failed",
                           {{"reason", Argument::text(error.what())}})
              << '\n';
    return 1;
  }

  try {
    if (explain_layout) {
      host->start();
      const nlohmann::json report =
          build_layout_report(options, *host, sources);
      shutdown_host(*host, "layout explanation captured");
      write_layout_report(report, options.format.value_or(OutputFormat::Text));
      if (!std::cout) {
        throw std::runtime_error(translate("cli.write.layout_failed"));
      }
    } else if (render_once) {
      std::cerr << "avui: "
                << translate(dumb_terminal ? "cli.run.render_once_notice_dumb"
                                           : "cli.run.render_once_notice")
                << '\n';
      host->start();
      const std::string frame = plain_backend->plain_text();
      shutdown_host(*host, "render-once frame committed");
      std::cout << frame << '\n';
      if (!std::cout) {
        throw std::runtime_error(translate("cli.write.plain_text_failed"));
      }
    } else {
      host->run();
      // Exit path: the watchdog bounds orderly teardown (scope teardown,
      // worker/process/plugin/transport shutdown, backend restoration) by
      // the ceiling; a stuck teardown is abandoned by the emergency path
      // (AVUI-REL-015 last resort). Restoration completes before any
      // further output leaves the process.
      arm_exit_watchdog();
      host.reset();
      disarm_exit_watchdog();
      return 0;
    }
  } catch (const UsageError &) {
    throw;
  } catch (const ContentError &error) {
    std::cerr << "avui: "
              << translate("cli.run.layout_failed",
                           {{"reason", Argument::text(error.what())}})
              << '\n';
    return 1;
  } catch (const std::exception &error) {
    if (!explain_layout && !render_once) {
      const std::string lifecycle_state =
          host == nullptr ? "unknown"
                          : avui::to_string(host->application().state());
      const std::vector<std::string> diagnostics =
          host == nullptr ? std::vector<std::string>{} : host->diagnostics();
      // RuntimeSession restores on the throwing path; destroying the host here
      // completes all remaining cleanup before diagnostics touch stderr. The
      // watchdog bounds that teardown (AVUI-REL-015 last resort).
      arm_exit_watchdog();
      host.reset();
      const int exit_code = write_fatal_crash_report(
          options, crash_application, error, 2, lifecycle_state, diagnostics);
      disarm_exit_watchdog();
      return exit_code;
    }
    std::cerr << "avui: "
              << translate("cli.run.runtime_environment_failure",
                           {{"reason", Argument::text(error.what())}})
              << '\n';
    return 2;
  }
  return 0;
}

} // namespace

int avui_runner_entry(int argc, char **argv) {
  try {
    const Options options = parse_options(argc, argv);
    if (options.help) {
      print_usage(std::cout);
      return 0;
    }
    return run(options);
  } catch (const UsageError &error) {
    std::cerr << "avui: " << error.what() << '\n';
    print_usage(std::cerr);
    return 2;
  } catch (const std::filesystem::filesystem_error &error) {
    std::cerr << "avui: "
              << translate("cli.run.environment_failure",
                           {{"reason", Argument::text(error.what())}})
              << '\n';
    return 2;
  } catch (const std::exception &error) {
    std::cerr << "avui: "
              << translate("cli.dispatch.internal_failure",
                           {{"reason", Argument::text(error.what())}})
              << '\n';
    return 2;
  }
}
