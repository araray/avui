// Native declarative runner for `avui run` (AVUI-CLI-002/003/008,
// AVUI-CFG-026). Validation and construction remain off-terminal; the ANSI/VT
// backend is acquired only after a clean plan and visible trust classification.
#include <charconv>
#include <cstdint>
#include <filesystem>
#include <iostream>
#include <map>
#include <memory>
#include <optional>
#include <set>
#include <stdexcept>
#include <string>
#include <string_view>
#include <system_error>
#include <utility>

#include <nlohmann/json.hpp>

#include <avui/backend/ansi_vt.hpp>
#include <avui/backend/headless.hpp>
#include <avui/config/runtime_host.hpp>
#include <avui/config/schema.hpp>
#include <avui/config/validation.hpp>
#include <avui/render/pipeline.hpp>

namespace {

using avui::ColorLevel;
using avui::config::TrustStance;

class UsageError : public std::runtime_error {
public:
  using std::runtime_error::runtime_error;
};

struct Options {
  std::filesystem::path config;
  std::map<std::string, nlohmann::json> arguments;
  std::optional<std::string> profile;
  std::optional<TrustStance> trust;
  std::optional<std::uint32_t> fps;
  std::optional<ColorLevel> colors;
  bool no_shell = false;
  bool strict = false;
  bool ascii = false;
  bool render_once = false;
  bool help = false;
};

void print_usage(std::ostream &stream) {
  stream << "usage: avui-run CONFIG [--set KEY=VALUE] [--no-shell] "
            "[--profile NAME]\n"
            "                [--trust {inspect-only,restricted,trusted}] "
            "[--strict]\n"
            "                [--fps N] [--ascii] "
            "[--colors {auto,truecolor,256,16,8,mono}]\n"
            "                [--render-once]\n";
}

std::string take_value(int &index, int argc, char **argv,
                       std::string_view option,
                       const std::optional<std::string> &attached) {
  if (attached.has_value()) {
    if (attached->empty()) {
      throw UsageError(std::string(option) + " requires a value");
    }
    return *attached;
  }
  if (index + 1 >= argc) {
    throw UsageError(std::string(option) + " requires a value");
  }
  ++index;
  return argv[index];
}

void require_boolean_option(std::string_view option,
                            const std::optional<std::string> &attached) {
  if (attached.has_value()) {
    throw UsageError(std::string(option) + " does not take a value");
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
  throw UsageError("--trust must be inspect-only, restricted, or trusted");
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
  throw UsageError("--colors must be auto, truecolor, 256, 16, 8, or mono");
}

std::uint32_t parse_fps(std::string_view spelling) {
  std::uint32_t value = 0;
  const char *first = spelling.data();
  const char *last = first + spelling.size();
  const auto parsed = std::from_chars(first, last, value);
  if (parsed.ec != std::errc{} || parsed.ptr != last || value < 1 ||
      value > 120) {
    throw UsageError("--fps must be an integer in [1, 120]");
  }
  return value;
}

void add_assignment(Options &options, std::string assignment) {
  const std::size_t separator = assignment.find('=');
  if (separator == std::string::npos || separator == 0) {
    throw UsageError("--set requires a non-empty KEY=VALUE");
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
      } else if (name == "--ascii") {
        require_boolean_option(name, attached);
        options.ascii = true;
      } else if (name == "--colors") {
        options.colors =
            parse_colors(take_value(index, argc, argv, name, attached));
      } else if (name == "--render-once") {
        require_boolean_option(name, attached);
        options.render_once = true;
      } else {
        throw UsageError("unknown option '" + name + "'");
      }
      continue;
    }
    if (!options.config.empty()) {
      throw UsageError("exactly one CONFIG path is required");
    }
    options.config = argument;
  }
  if (!options.help && options.config.empty()) {
    throw UsageError("CONFIG path is required");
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
      std::cerr << "  suggestion: " << *diagnostic.suggestion << '\n';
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

int run(const Options &options) {
  const bool explicit_trust = options.trust.has_value();
  const TrustStance trust = options.trust.value_or(TrustStance::Restricted);
  const std::optional<std::string> effective_profile =
      explicit_trust ? options.profile
                     : std::optional<std::string>("restricted");

  if (!explicit_trust && options.profile.has_value() &&
      *options.profile != "restricted") {
    std::cerr << "avui: --profile '" << *options.profile
              << "' requires explicit --trust; using restricted\n";
  }

  avui::config::CompositionOptions composition;
  composition.arguments = options.arguments;
  avui::config::StructuralValidationOptions structural;
  structural.strict_unknown_keys = options.strict;
  avui::config::RegistryValidationOptions registry;
  registry.profile_override = effective_profile;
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
  std::cerr << "avui: trust=" << avui::config::to_string(trust)
            << (explicit_trust ? " (explicit)" : " (default)")
            << " profile=" << profile << " classification="
            << (classification.executable_artifact ? "executable" : "inert")
            << " required-capabilities=";
  write_set(std::cerr, classification.required_capabilities);
  std::cerr << '\n';

  if (trust == TrustStance::InspectOnly) {
    std::cerr << "avui: inspect-only trust validates metadata but does not "
                 "permit execution\n";
    return 1;
  }

  const avui::backend::EnvHints environment =
      avui::backend::EnvHints::from_process_env();
  const bool dumb_terminal =
      environment.term == std::optional<std::string>("dumb");
  // AVUI-BCK-010: a dumb terminal never enters interactive acquisition; the
  // explicit spelling makes the same validated headless path useful to pipes.
  const bool render_once = options.render_once || dumb_terminal;

  std::unique_ptr<avui::backend::Backend> backend;
  avui::backend::HeadlessBackend *plain_backend = nullptr;
  if (render_once) {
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
    avui::backend::ansi_vt::AnsiVtBackend::Config backend_config;
    backend_config.enable_active_probes = true;
    backend_config.color_level_override =
        options.ascii ? std::optional<ColorLevel>(ColorLevel::Colors8)
                      : options.colors;
    backend = avui::backend::ansi_vt::make_native_terminal_backend(
        std::move(backend_config));
  }
  avui::SystemClock clock;
  avui::config::RuntimeHostConfig host_config;
  host_config.target_fps = options.fps;
  if (options.ascii) {
    avui::style::Theme theme;
    theme.name = "avui-cli-ascii";
    theme.version = "1.0.0";
    theme.requested_glyph_set = avui::style::GlyphSetKind::Ascii;
    host_config.theme = std::move(theme);
  }

  std::unique_ptr<avui::config::DeclarativeRuntimeHost> host;
  try {
    host = std::make_unique<avui::config::DeclarativeRuntimeHost>(
        std::move(*result.plan), *backend, clock, std::move(host_config));
  } catch (const std::exception &error) {
    std::cerr << "avui: cannot construct application: " << error.what() << '\n';
    return 1;
  }

  try {
    if (render_once) {
      std::cerr << "avui: " << (dumb_terminal ? "TERM=dumb; " : "")
                << "using render-once/plain-text mode\n";
      host->start();
      const std::string frame = plain_backend->plain_text();
      if (host->request_shutdown("render-once frame committed") ==
          avui::PostResult::Rejected) {
        throw std::runtime_error("render-once shutdown request was rejected");
      }
      while (host->application().state() == avui::AppState::RUNNING) {
        (void)host->run_cycle();
      }
      std::cout << frame << '\n';
      if (!std::cout) {
        throw std::runtime_error("plain-text output write failed");
      }
    } else {
      host->run();
    }
  } catch (const std::exception &error) {
    std::cerr << "avui: runtime environment failure: " << error.what() << '\n';
    return 2;
  }
  return 0;
}

} // namespace

int main(int argc, char **argv) {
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
    std::cerr << "avui: environment failure: " << error.what() << '\n';
    return 2;
  } catch (const std::exception &error) {
    std::cerr << "avui: internal failure: " << error.what() << '\n';
    return 2;
  }
}
