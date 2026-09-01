#include "avui_doctor.hpp"

#include <algorithm>
#include <cstdlib>
#include <optional>
#include <ostream>
#include <string>
#include <string_view>
#include <system_error>
#include <utility>

#ifdef _WIN32
#include <io.h>
#else
#include <sys/stat.h>
#include <unistd.h>
#endif

#include <avui/backend/capabilities.hpp>
#include <avui/control/capability_profile.hpp>
#include <avui/persistence/storage.hpp>
#include <avui/text/utf8.hpp>

#ifndef AVUI_RUN_HAS_ANSI_VT
#define AVUI_RUN_HAS_ANSI_VT 0
#endif

#if AVUI_RUN_HAS_ANSI_VT
#include <avui/backend/ansi_vt.hpp>
#endif

namespace avui::cli {
namespace {

#if AVUI_RUN_HAS_ANSI_VT
using backend::ansi_vt::NativeTerminalInspection;
#else
struct BackendAvailability {
  std::string name;
  bool compiled = false;
  bool usable = false;
  std::string detail;
};

struct NativeTerminalInspection {
  bool input_is_terminal = false;
  bool output_is_terminal = false;
  bool interactive = false;
  backend::CapabilityProfile capabilities;
  std::vector<BackendAvailability> backends;
  std::string detail;
};

NativeTerminalInspection inspect_native_terminal_environment() {
  NativeTerminalInspection inspection;
#ifdef _WIN32
  inspection.input_is_terminal = ::_isatty(0) == 1;
  inspection.output_is_terminal = ::_isatty(1) == 1;
#else
  inspection.input_is_terminal = ::isatty(STDIN_FILENO) == 1;
  inspection.output_is_terminal = ::isatty(STDOUT_FILENO) == 1;
#endif
  backend::DiscoveryRequest discovery;
  discovery.env = backend::EnvHints::from_process_env();
  discovery.backend_name = "headless";
  discovery.backend_version = "1.0";
  inspection.capabilities = backend::discover_profile(discovery);
  inspection.backends = {
      {"headless", true, true, "deterministic in-memory backend"},
      {"ansi-vt", false, false,
       "interactive ANSI/VT backend was disabled at build time"},
  };
  inspection.detail =
      "interactive ANSI/VT backend was disabled at build time";
  return inspection;
}
#endif

struct PathTarget {
  std::string name;
  std::optional<std::filesystem::path> path;
  std::string source;
  std::optional<std::string> warning;
};

std::optional<std::string> environment(std::string_view name) {
  const std::string owned(name);
  const char *value = std::getenv(owned.c_str());
  if (value == nullptr || *value == '\0') {
    return std::nullopt;
  }
  return std::string(value);
}

std::string path_text(const std::filesystem::path &path) {
  return path.u8string();
}

std::filesystem::path absolute_normalized(const std::filesystem::path &path) {
  std::error_code error;
  std::filesystem::path result = std::filesystem::absolute(path, error);
  return (error ? path : result).lexically_normal();
}

#ifndef _WIN32
PathTarget posix_target(std::string name, std::string_view xdg_name,
                        std::filesystem::path fallback_suffix) {
  if (const auto xdg = environment(xdg_name)) {
    const std::filesystem::path root(*xdg);
    if (root.is_absolute()) {
      return {std::move(name), root / "avui", std::string(xdg_name),
              std::nullopt};
    }
    if (const auto home = environment("HOME")) {
      return {std::move(name),
              std::filesystem::path(*home) / fallback_suffix / "avui",
              "HOME fallback",
              std::string(xdg_name) + " is relative and was ignored"};
    }
    return {std::move(name), std::nullopt, std::string(xdg_name),
            std::string(xdg_name) + " is relative and HOME is unavailable"};
  }
  if (const auto home = environment("HOME")) {
    return {std::move(name),
            std::filesystem::path(*home) / fallback_suffix / "avui",
            "HOME fallback", std::nullopt};
  }
  return {std::move(name), std::nullopt, "environment",
          "neither the XDG base directory nor HOME is available"};
}
#endif

std::vector<PathTarget> default_paths() {
#ifdef _WIN32
  std::vector<PathTarget> paths;
  const auto profile = environment("USERPROFILE");
  if (const auto appdata = environment("APPDATA")) {
    paths.push_back({"config", std::filesystem::path(*appdata) / "avui",
                     "APPDATA", std::nullopt});
  } else if (profile.has_value()) {
    paths.push_back(
        {"config",
         std::filesystem::path(*profile) / "AppData" / "Roaming" / "avui",
         "USERPROFILE fallback", std::nullopt});
  } else {
    paths.push_back({"config", std::nullopt, "environment",
                     "neither APPDATA nor USERPROFILE is available"});
  }
  if (const auto local = environment("LOCALAPPDATA")) {
    paths.push_back({"state", std::filesystem::path(*local) / "avui",
                     "LOCALAPPDATA", std::nullopt});
  } else if (profile.has_value()) {
    paths.push_back(
        {"state",
         std::filesystem::path(*profile) / "AppData" / "Local" / "avui",
         "USERPROFILE fallback", std::nullopt});
  } else {
    paths.push_back({"state", std::nullopt, "environment",
                     "neither LOCALAPPDATA nor USERPROFILE is available"});
  }
  return paths;
#else
  return {posix_target("config", "XDG_CONFIG_HOME", ".config"),
          posix_target("state", "XDG_STATE_HOME", ".local/state")};
#endif
}

bool path_accessible(const std::filesystem::path &path, int mode) {
#ifdef _WIN32
  return ::_waccess(path.c_str(), mode) == 0;
#else
  return ::access(path.c_str(), mode) == 0;
#endif
}

std::optional<std::filesystem::path>
nearest_existing_ancestor(std::filesystem::path path) {
  while (!path.empty()) {
    std::error_code error;
    const auto status = std::filesystem::status(path, error);
    if (!error && std::filesystem::exists(status)) {
      return path;
    }
    const std::filesystem::path parent = path.parent_path();
    if (parent == path) {
      break;
    }
    path = parent;
  }
  return std::nullopt;
}

nlohmann::json path_permissions(const PathTarget &target) {
  const bool target_valid = !target.warning.has_value();
  nlohmann::json result{{"name", target.name},
                        {"source", target.source},
                        {"path", nullptr},
                        {"exists", false},
                        {"directory", false},
                        {"readable", false},
                        {"writable", false},
                        {"searchable", false},
                        {"creatable", false},
                        {"nearest_existing_ancestor", nullptr},
                        {"owned_by_invoker", nullptr},
                        {"group_or_world_writable", nullptr},
                        {"healthy", false}};
  if (target.warning.has_value()) {
    result["warning"] = *target.warning;
  }
  if (!target.path.has_value()) {
    return result;
  }

  const std::filesystem::path path = absolute_normalized(*target.path);
  result["path"] = path_text(path);
  std::error_code error;
  const auto status = std::filesystem::status(path, error);
  const bool exists = !error && std::filesystem::exists(status);
  const bool directory = exists && std::filesystem::is_directory(status);
  result["exists"] = exists;
  result["directory"] = directory;

  if (exists) {
    const bool readable = path_accessible(path, 4);
    const bool writable = path_accessible(path, 2);
#ifdef _WIN32
    const bool searchable = directory;
#else
    const bool searchable = path_accessible(path, X_OK);
#endif
    result["readable"] = readable;
    result["writable"] = writable;
    result["searchable"] = searchable;

    bool controlled = true;
#ifndef _WIN32
    struct stat metadata {};
    if (::stat(path.c_str(), &metadata) == 0) {
      const bool owned = metadata.st_uid == ::geteuid();
      const bool broad_write = (metadata.st_mode & (S_IWGRP | S_IWOTH)) != 0;
      result["owned_by_invoker"] = owned;
      result["group_or_world_writable"] = broad_write;
      controlled = owned && !broad_write;
    }
#endif
    result["healthy"] = target_valid && directory && readable && writable &&
                        searchable && controlled;
    return result;
  }

  const auto ancestor = nearest_existing_ancestor(path.parent_path());
  if (!ancestor.has_value()) {
    return result;
  }
  result["nearest_existing_ancestor"] = path_text(*ancestor);
  std::error_code ancestor_error;
  const bool directory_ancestor = std::filesystem::is_directory(
      std::filesystem::status(*ancestor, ancestor_error));
#ifdef _WIN32
  const bool creatable =
      !ancestor_error && directory_ancestor && path_accessible(*ancestor, 2);
#else
  const bool creatable = !ancestor_error && directory_ancestor &&
                         path_accessible(*ancestor, W_OK | X_OK);
#endif
  result["creatable"] = creatable;
  result["healthy"] = target_valid && creatable;
  return result;
}

nlohmann::json check(std::string id, std::string status, std::string summary,
                     nlohmann::json details,
                     std::vector<std::string> remediations = {}) {
  return {{"id", std::move(id)},
          {"status", std::move(status)},
          {"summary", std::move(summary)},
          {"details", std::move(details)},
          {"remediations", std::move(remediations)}};
}

nlohmann::json terminal_check(const NativeTerminalInspection &inspection) {
  std::vector<std::string> remediations;
  if (!inspection.interactive) {
    remediations.push_back(
        "run from a terminal with usable input/output, or use "
        "--render-once for plain text");
  }
  return check("terminal.capabilities",
               inspection.interactive ? "ok" : "warning", inspection.detail,
               {{"input_is_terminal", inspection.input_is_terminal},
                {"output_is_terminal", inspection.output_is_terminal},
                {"interactive", inspection.interactive},
                {"capabilities", inspection.capabilities.to_json()}},
               std::move(remediations));
}

nlohmann::json backend_check(const NativeTerminalInspection &inspection) {
  nlohmann::json backends = nlohmann::json::array();
  bool interactive_available = false;
  for (const auto &backend : inspection.backends) {
    backends.push_back({{"name", backend.name},
                        {"compiled", backend.compiled},
                        {"usable", backend.usable},
                        {"detail", backend.detail}});
    if (backend.name != "headless" && backend.usable) {
      interactive_available = true;
    }
  }
  std::vector<std::string> remediations;
  if (!interactive_available) {
    remediations.push_back(
        "use the headless/render-once backend or attach standard input "
        "and output to a supported terminal");
  }
  return check(
      "backend.availability", interactive_available ? "ok" : "warning",
      interactive_available
          ? "an interactive backend and the headless backend are usable"
          : "only the headless backend is currently usable",
      {{"backends", std::move(backends)}}, std::move(remediations));
}

nlohmann::json paths_check() {
  nlohmann::json paths = nlohmann::json::array();
  bool healthy = true;
  for (const PathTarget &target : default_paths()) {
    nlohmann::json observation = path_permissions(target);
    healthy = healthy && observation.at("healthy").get<bool>();
    paths.push_back(std::move(observation));
  }
  std::vector<std::string> remediations;
  if (!healthy) {
    remediations.push_back(
        "set valid user-owned config/state base directories with read, "
        "write, and directory-search permission");
  }
  return check("paths.permissions", healthy ? "ok" : "warning",
               healthy ? "config and state paths are usable"
                       : "one or more config/state paths are unusable",
               {{"paths", std::move(paths)}}, std::move(remediations));
}

nlohmann::json persistence_check() {
#ifdef _WIN32
  constexpr bool private_modes = false;
#else
  constexpr bool private_modes = true;
#endif
  return check(
      "persistence.policy", private_modes ? "ok" : "warning",
      private_modes
          ? "snapshot bounds and private POSIX storage policy are available"
          : "snapshot bounds are available but private POSIX modes have no equivalent",
      {{"schema", persistence::kSnapshotSchema},
       {"default_max_size_bytes", persistence::kDefaultMaxSnapshotBytes},
       {"minimum_max_size_bytes", persistence::kMinimumMaxSnapshotBytes},
       {"default_write_interval_ms", persistence::kDefaultWriteIntervalMs},
       {"minimum_write_interval_ms", persistence::kMinimumWriteIntervalMs},
       {"atomic_replace", true},
       {"last_known_good_backup", true},
       {"advisory_lock", true},
       {"state_override_flag", "--state"},
       {"disable_flag", "--no-persist"},
       {"private_file_mode", private_modes ? nlohmann::json("0600")
                                            : nlohmann::json(nullptr)},
       {"private_directory_mode", private_modes ? nlohmann::json("0700")
                                                 : nlohmann::json(nullptr)},
       {"permission_equivalent_supported", private_modes},
       {"permission_gap_recorded", !private_modes}},
      private_modes
          ? std::vector<std::string>{}
          : std::vector<std::string>{
                "treat snapshot permissions as a documented platform capability gap"});
}

nlohmann::json plugin_path(const std::filesystem::path &spelling) {
  const std::filesystem::path path = absolute_normalized(spelling);
  std::error_code error;
  const auto status = std::filesystem::status(path, error);
  const bool exists = !error && std::filesystem::exists(status);
  const bool directory = exists && std::filesystem::is_directory(status);
  const bool readable = exists && path_accessible(path, 4);
#ifdef _WIN32
  const bool searchable = directory;
#else
  const bool searchable = exists && path_accessible(path, X_OK);
#endif
  nlohmann::json broad_write = nullptr;
  bool safe_mode = true;
#ifndef _WIN32
  struct stat metadata {};
  if (exists && ::stat(path.c_str(), &metadata) == 0) {
    const bool value = (metadata.st_mode & (S_IWGRP | S_IWOTH)) != 0;
    broad_write = value;
    safe_mode = !value;
  }
#endif
  return {
      {"path", path_text(path)},
      {"exists", exists},
      {"directory", directory},
      {"readable", readable},
      {"searchable", searchable},
      {"group_or_world_writable", std::move(broad_write)},
      {"healthy", exists && directory && readable && searchable && safe_mode}};
}

nlohmann::json
plugins_check(const std::vector<std::filesystem::path> &plugin_paths) {
  if (plugin_paths.empty()) {
    return check("plugins.hygiene", "not-configured",
                 "no plugin paths are configured",
                 {{"paths", nlohmann::json::array()}},
                 {"pass --plugin-path only for user-controlled plugin "
                  "directories"});
  }
  nlohmann::json paths = nlohmann::json::array();
  bool healthy = true;
  for (const auto &path : plugin_paths) {
    nlohmann::json observation = plugin_path(path);
    healthy = healthy && observation.at("healthy").get<bool>();
    paths.push_back(std::move(observation));
  }
  std::vector<std::string> remediations;
  if (!healthy) {
    remediations.push_back(
        "use existing readable directories and remove group/world write "
        "permission from every plugin path");
  }
  return check("plugins.hygiene", healthy ? "ok" : "warning",
               healthy ? "all configured plugin paths are hygienic"
                       : "one or more plugin paths are unsafe or unusable",
               {{"paths", std::move(paths)}}, std::move(remediations));
}

nlohmann::json
secrets_check(const std::shared_ptr<secrets::SecretProvider> &provider) {
  if (!provider) {
    return check(
        "secrets.reachability", "not-configured",
        "no process-wide secret provider is configured for the standalone CLI",
        {{"configured", false},
         {"reachable", false},
         {"providers", nlohmann::json::array()},
         {"probe_performed", false}},
        {"inject and configure a secret provider before running documents "
         "that contain ${secret:provider/path} references"});
  }

  constexpr std::size_t kMaxProviders = 64;
  std::vector<std::string> names;
  try {
    names = provider->configured_providers();
  } catch (...) {
    return check(
        "secrets.reachability", "warning",
        "the configured secret integration could not enumerate providers",
        {{"configured", true},
         {"reachable", false},
         {"providers", nlohmann::json::array()},
         {"probe_performed", false},
         {"error", "internal"}},
        {"check the injected secret-provider integration"});
  }
  std::sort(names.begin(), names.end());
  names.erase(std::unique(names.begin(), names.end()), names.end());
  const bool truncated = names.size() > kMaxProviders;
  if (truncated) {
    names.resize(kMaxProviders);
  }
  if (names.empty()) {
    return check(
        "secrets.reachability", "not-configured",
        "the injected secret integration has no configured providers",
        {{"configured", false},
         {"reachable", false},
         {"providers", nlohmann::json::array()},
         {"probe_performed", false}},
        {"configure at least one provider in the injected secret integration"});
  }

  nlohmann::json probes = nlohmann::json::array();
  bool all_reachable = !truncated;
  for (const std::string &name : names) {
    secrets::SecretProbeResult result =
        secrets::SecretProbeResult::failure(secrets::SecretError::Internal);
    bool valid_name = name.size() <= 128 &&
                      name.find('\0') == std::string::npos &&
                      text::is_valid_utf8(name);
    if (valid_name) {
      try {
        result = provider->probe(name);
      } catch (...) {
        result =
            secrets::SecretProbeResult::failure(secrets::SecretError::Internal);
      }
    } else {
      result = secrets::SecretProbeResult::failure(
          secrets::SecretError::InvalidReference);
    }
    all_reachable = all_reachable && result.reachable();
    probes.push_back({{"name", valid_name ? nlohmann::json(name)
                                          : nlohmann::json("<invalid>")},
                      {"reachable", result.reachable()},
                      {"error", secrets::to_string(result.error)}});
  }
  nlohmann::json details{{"configured", true},
                         {"reachable", all_reachable},
                         {"providers", std::move(probes)},
                         {"probe_performed", true}};
  if (truncated) {
    details["truncated"] = true;
  }
  std::vector<std::string> remediations;
  if (!all_reachable) {
    remediations.push_back(
        "restore access to every configured secret provider before running "
        "documents that reference secrets");
  }
  return check("secrets.reachability", all_reachable ? "ok" : "warning",
               all_reachable
                   ? "all configured secret providers are reachable"
                   : "one or more configured secret providers are unreachable",
               std::move(details), std::move(remediations));
}

std::string overall_status(const nlohmann::json &checks) {
  for (const auto &item : checks) {
    if (item.at("status") == "error") {
      return "error";
    }
  }
  for (const auto &item : checks) {
    if (item.at("status") == "warning") {
      return "degraded";
    }
  }
  return "ok";
}

} // namespace

nlohmann::json
build_doctor_report(const std::vector<std::filesystem::path> &plugin_paths,
                    std::shared_ptr<secrets::SecretProvider> secret_provider) {
#if AVUI_RUN_HAS_ANSI_VT
  const NativeTerminalInspection inspection =
      backend::ansi_vt::inspect_native_terminal_environment();
#else
  const NativeTerminalInspection inspection =
      inspect_native_terminal_environment();
#endif
  nlohmann::json checks = nlohmann::json::array();
  checks.push_back(terminal_check(inspection));
  checks.push_back(backend_check(inspection));
  checks.push_back(paths_check());
  checks.push_back(persistence_check());
  checks.push_back(plugins_check(plugin_paths));
  checks.push_back(secrets_check(secret_provider));
  const std::string status = overall_status(checks);
  return {{"schema", "avui.doctor/v1"},
          {"status", status},
          {"capability_profile",
           control::current_implementation_capability_profile().to_json()},
          {"checks", std::move(checks)}};
}

void write_doctor_report(std::ostream &stream, const nlohmann::json &report,
                         bool json_format) {
  if (json_format) {
    stream << report.dump(2) << '\n';
    return;
  }
  stream << "AVUI doctor: " << report.at("status").get<std::string>() << '\n';
  for (const auto &item : report.at("checks")) {
    stream << '[' << item.at("status").get<std::string>() << "] "
           << item.at("id").get<std::string>() << ": "
           << item.at("summary").get<std::string>() << '\n'
           << "  details: " << item.at("details").dump() << '\n';
    for (const auto &remediation : item.at("remediations")) {
      stream << "  remediation: " << remediation.get<std::string>() << '\n';
    }
  }
}

} // namespace avui::cli
