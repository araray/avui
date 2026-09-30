#include "avui_doctor.hpp"

#include <algorithm>
#include <cstdlib>
#include <locale>
#include <optional>
#include <ostream>
#include <string>
#include <string_view>
#include <system_error>
#include <utility>

#ifdef _WIN32
#include <io.h>
#else
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <sys/utsname.h>
#include <termios.h>
#include <unistd.h>
#endif

#include <avui/backend/capabilities.hpp>
#include <avui/control/capability_profile.hpp>
#include <avui/i18n/format.hpp>
#include <avui/persistence/storage.hpp>
#include <avui/observability/telemetry.hpp>
#include <avui/text/unicode_impl.hpp>
#include <avui/text/utf8.hpp>

#include "cli/cli_l10n.hpp"

#ifndef AVUI_RUN_HAS_ANSI_VT
#define AVUI_RUN_HAS_ANSI_VT 0
#endif

#if AVUI_RUN_HAS_ANSI_VT
#include <avui/backend/ansi_vt.hpp>
#endif

namespace avui::cli {

using i18n::Argument;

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
  inspection.detail = "interactive ANSI/VT backend was disabled at build time";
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

// Read-only real terminal dimensions: the window-size ioctl on an attached
// stdout/stderr, then COLUMNS/LINES, then "unknown" — never a resize or an
// acquisition.
nlohmann::json terminal_dimensions() {
  long columns = 0;
  long rows = 0;
  std::string source = "unknown";
#ifndef _WIN32
  for (int fd : {STDOUT_FILENO, STDERR_FILENO}) {
    if (::isatty(fd) != 1) {
      continue;
    }
    struct winsize size {};
    if (::ioctl(fd, TIOCGWINSZ, &size) == 0 && size.ws_col > 0 &&
        size.ws_row > 0) {
      columns = size.ws_col;
      rows = size.ws_row;
      source = "window-size ioctl";
      break;
    }
  }
#endif
  if (columns == 0 || rows == 0) {
    const auto env_columns = environment("COLUMNS");
    const auto env_rows = environment("LINES");
    if (env_columns.has_value() && env_rows.has_value()) {
      char *end = nullptr;
      const long parsed_columns = std::strtol(env_columns->c_str(), &end, 10);
      if (end != nullptr && *end == '\0' && parsed_columns > 0) {
        char *end_rows = nullptr;
        const long parsed_rows = std::strtol(env_rows->c_str(), &end_rows, 10);
        if (end_rows != nullptr && *end_rows == '\0' && parsed_rows > 0) {
          columns = parsed_columns;
          rows = parsed_rows;
          source = "COLUMNS/LINES environment";
        }
      }
    }
  }
  nlohmann::json result{
      {"columns", nullptr},
      {"rows", nullptr},
      {"source", source},
      {"size_env_overridden",
       environment("COLUMNS").has_value() || environment("LINES").has_value()}};
  if (columns > 0 && rows > 0) {
    result["columns"] = columns;
    result["rows"] = rows;
  }
  return result;
}

// Exact implementation/framework/OS/locale/Unicode identity. Read-only
// standard facilities only: no environment values beyond the terminal
// identifiers, no hostname, no user data.
nlohmann::json environment_section() {
  std::string system = "unknown";
  std::string release;
  std::string machine;
#ifndef _WIN32
  struct utsname identity {};
  if (::uname(&identity) == 0) {
    system = identity.sysname;
    release = identity.release;
    machine = identity.machine;
  }
#else
  system = "Windows";
#endif
  std::string preferred_encoding;
  try {
    preferred_encoding = std::locale("").name();
  } catch (...) {
    preferred_encoding = "";
  }
  // The pinned Unicode Character Database version of the width/grapheme
  // tables (`kUnicodeVersion` in the generated text tables). The data source
  // and implementation version come from the active provider declaration
  // (AVUI-CPP-015), so an ICU build reports itself truthfully.
  const text::UnicodeImplementationInfo &unicode_implementation =
      text::unicode_implementation_info();
  return {{"schema", "avui.doctor-environment/v1"},
          {"implementation",
           {{"name", "AVUI/C++"},
            {"unicode_version", unicode_implementation.unicode_version},
            {"unicode_data_source", std::string(unicode_implementation.name)},
            {"unicode_implementation_version",
             std::string(unicode_implementation.implementation_version)}}},
          {"platform",
           {{"system", system},
            {"release", release},
            {"machine", machine},
            {"standard", "c++17"}}},
          {"locale",
           {{"preferred_encoding", preferred_encoding.empty()
                                       ? nlohmann::json(nullptr)
                                       : nlohmann::json(preferred_encoding)}}},
          {"terminal_environment",
           {{"term", environment("TERM").value_or("")},
            {"colorterm", environment("COLORTERM").value_or("")}}}};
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
                {"dimensions", terminal_dimensions()},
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
      {{"backends", std::move(backends)},
       {"capabilities",
        {{"headless_deterministic", true},
         {"render_once", true},
         {"ansi_vt", AVUI_RUN_HAS_ANSI_VT != 0}}},
       {"profile_cache", {{"environment_driven", true}}}},
      std::move(remediations));
}

// Cache-path writability, projected from the same read-only observation the
// paths check performs (never created or repaired).
nlohmann::json cache_writability() {
#ifdef _WIN32
  PathTarget target{"cache", std::nullopt, "environment",
                    "cache locations are host-defined on this platform"};
  if (const auto local = environment("LOCALAPPDATA")) {
    target = {"cache", std::filesystem::path(*local) / "avui" / "cache",
              "LOCALAPPDATA", std::nullopt};
  }
#else
  PathTarget target = posix_target("cache", "XDG_CACHE_HOME", ".cache");
#endif
  nlohmann::json observation = path_permissions(target);
  return {{"path", observation.at("path")},
          {"writable", observation.at("writable")},
          {"creatable", observation.at("creatable")},
          {"healthy", observation.at("healthy")},
          {"warning", observation.contains("warning")
                          ? observation.at("warning")
                          : nlohmann::json(nullptr)}};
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
          : "snapshot bounds are available but private POSIX modes have no "
            "equivalent",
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
       {"private_file_mode",
        private_modes ? nlohmann::json("0600") : nlohmann::json(nullptr)},
       {"private_directory_mode",
        private_modes ? nlohmann::json("0700") : nlohmann::json(nullptr)},
       {"permission_equivalent_supported", private_modes},
       {"permission_gap_recorded", !private_modes},
       {"cache_writability", cache_writability()}},
      private_modes
          ? std::vector<std::string>{}
          : std::vector<std::string>{"treat snapshot permissions as a "
                                     "documented platform capability gap"});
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

// Hostile-sourced JSON fields are read defensively: a null/wrong-typed
// value falls back instead of throwing (missing/unreadable/hostile inputs).
std::string safe_string(const nlohmann::json &object, const char *key,
                        const std::string &fallback = std::string()) {
  if (!object.is_object() || !object.contains(key)) {
    return fallback;
  }
  const nlohmann::json &value = object.at(key);
  if (value.is_string()) {
    return value.get<std::string>();
  }
  return fallback;
}

std::string safe_string_or(const nlohmann::json &object, const char *first,
                           const char *second, const std::string &fallback) {
  const std::string value = safe_string(object, first);
  if (!value.empty()) {
    return value;
  }
  return safe_string(object, second, fallback);
}

// All registry entries with origins/trust/status (AVUI-PLG-015), consumed
// from an injected projection. Data only: no plugin import, no factory
// execution. Third-party names outside the reverse-domain convention and
// out-of-process-isolated claims are linted as bounded warnings.
nlohmann::json registry_check(const nlohmann::json &registry_inspection) {
  if (!registry_inspection.is_object() || registry_inspection.empty()) {
    return nlohmann::json();
  }
  constexpr std::size_t kMaxEntries = 2048;
  nlohmann::json raw_entries = nlohmann::json::array();
  if (registry_inspection.contains("entries") &&
      registry_inspection.at("entries").is_array()) {
    raw_entries = registry_inspection.at("entries");
  } else {
    for (auto it = registry_inspection.begin(); it != registry_inspection.end();
         ++it) {
      if (!it.value().is_object()) {
        continue;
      }
      for (auto entry = it.value().begin(); entry != it.value().end();
           ++entry) {
        if (entry.value().is_object()) {
          raw_entries.push_back(entry.value());
        }
      }
    }
  }
  nlohmann::json entries = nlohmann::json::array();
  nlohmann::json warnings = nlohmann::json::array();
  const std::size_t total = raw_entries.size();
  for (std::size_t index = 0; index < total && index < kMaxEntries; ++index) {
    const nlohmann::json &item = raw_entries[index];
    if (!item.is_object()) {
      continue;
    }
    const std::string name =
        safe_string_or(item, "name", "id", std::string("unknown"));
    std::string package;
    if (item.contains("origin") && item.at("origin").is_object()) {
      package = safe_string(item.at("origin"), "package");
    } else if (item.contains("origin") && item.at("origin").is_string()) {
      package = item.at("origin").get<std::string>();
    }
    const std::string trust = safe_string_or(item, "trust_isolation",
                                             "trustIsolation", std::string());
    entries.push_back({{"name", name},
                       {"kind", safe_string(item, "kind")},
                       {"version", safe_string(item, "version")},
                       {"origin_package", package},
                       {"trust", trust},
                       {"status", safe_string(item, "status")}});
    const bool third_party = !package.empty() && package != "avui-core";
    const auto colon = name.find(':');
    const std::string name_segment =
        colon == std::string::npos ? name : name.substr(colon + 1);
    if (third_party && name_segment.find('.') == std::string::npos) {
      warnings.push_back(name + ": third-party origin '" + package +
                         "' should use the reverse-domain name convention");
    }
    if (trust == "out-of-process-isolated") {
      warnings.push_back(
          name + ": out-of-process isolation is an unimplemented optional "
                 "absence (ADR-0006); loading is refused");
    }
  }
  const bool truncated = total > entries.size();
  if (truncated) {
    warnings.push_back(std::to_string(total - entries.size()) +
                       " registry entries omitted by the report bound");
  }
  return check(
      "plugins.registry", truncated ? "warning" : "ok",
      truncated ? "registry listing exceeded the report bound"
                : "registry entries listed with origin, trust, and status",
      {{"schema", "avui.registry-inspection/v1"},
       {"entry_count", entries.size()},
       {"entries", std::move(entries)},
       {"warnings", std::move(warnings)}},
      truncated ? std::vector<std::string>{"reduce the number of registered "
                                           "entries or raise the "
                                           "bound"}
                : std::vector<std::string>{});
}

// Bounded structural summary of an injected runtime diagnostics snapshot
// (AVUI-OBS-006); the full snapshot stays queryable through the control
// plane and the check stays strictly diagnostic-only.
nlohmann::json runtime_diagnostics_check(const nlohmann::json &diagnostics) {
  const bool healthy =
      diagnostics.is_object() &&
      safe_string(diagnostics, "schema") == "avui.runtime.diagnostics/v1" &&
      diagnostics.contains("application") && diagnostics.contains("queue");
  return check(
      "runtime.diagnostics", healthy ? "ok" : "warning",
      healthy ? "runtime diagnostics snapshot is available"
              : "runtime diagnostics snapshot is unavailable or not "
                "schema-versioned",
      {{"schema", safe_string(diagnostics, "schema")},
       {"application_state",
        diagnostics.is_object() && diagnostics.contains("application") &&
                diagnostics.at("application").is_object()
            ? safe_string(diagnostics.at("application"), "state")
            : std::string()},
       {"provider_count",
        diagnostics.is_object() && diagnostics.contains("providerManager") &&
                diagnostics.at("providerManager").is_object() &&
                diagnostics.at("providerManager").contains("providers") &&
                diagnostics.at("providerManager").at("providers").is_array()
            ? diagnostics.at("providerManager").at("providers").size()
            : 0}},
      healthy ? std::vector<std::string>{}
              : std::vector<std::string>{
                    "attach an observability-enabled runtime diagnostics "
                    "collector to the embedding host"});
}

// Live provider health where attached (AVUI-OBS-009): projected from the
// injected runtime diagnostics snapshot, bounded with visible truncation.
nlohmann::json provider_health_check(const nlohmann::json &diagnostics) {
  if (!diagnostics.is_object() || !diagnostics.contains("providerManager")) {
    return nlohmann::json();
  }
  const nlohmann::json &manager = diagnostics.at("providerManager");
  if (!manager.is_object() || !manager.contains("providers") ||
      !manager.at("providers").is_array() || manager.at("providers").empty()) {
    return nlohmann::json();
  }
  constexpr std::size_t kMaxProviders = 64;
  const nlohmann::json &providers = manager.at("providers");
  nlohmann::json projected = nlohmann::json::array();
  bool degraded = false;
  for (std::size_t index = 0; index < providers.size() && index < kMaxProviders;
       ++index) {
    const nlohmann::json &provider = providers[index];
    if (!provider.is_object()) {
      continue;
    }
    const std::string state = safe_string(provider, "state");
    if (!state.empty() && state != "ready" && state != "ok" &&
        state != "idle") {
      degraded = true;
    }
    projected.push_back(
        {{"id", safe_string_or(provider, "id", "name", std::string("unknown"))},
         {"state", state},
         {"latency_ms", provider.contains("latencyMs")
                            ? provider.at("latencyMs")
                            : nlohmann::json(nullptr)},
         {"errors", provider.contains("errorCount") ? provider.at("errorCount")
                                                    : nlohmann::json(nullptr)},
         {"stale", provider.contains("stale") ? provider.at("stale")
                                              : nlohmann::json(nullptr)},
         {"retries", provider.contains("retryCount")
                         ? provider.at("retryCount")
                         : nlohmann::json(nullptr)}});
  }
  const std::size_t truncated = providers.size() - projected.size();
  return check(
      "providers.health", degraded ? "warning" : "ok",
      truncated > 0 ? "provider health projected with visible truncation"
                    : "provider health projected from the attached runtime",
      {{"providers", std::move(projected)}, {"truncated", truncated}},
      degraded ? std::vector<std::string>{"inspect the degraded providers "
                                          "through the control "
                                          "plane"}
               : std::vector<std::string>{});
}

// Bounded summary of an injected tag-telemetry snapshot (AVUI-OBS-017 /
// AVUI-TAG-026): the same projection the dev-inspector tags view renders,
// so doctor, the inspector, and the control plane read one projection.
// Strictly diagnostic-only: nothing is emitted and no engine state is
// touched.
nlohmann::json telemetry_check(const nlohmann::json &telemetry) {
  nlohmann::json summary;
  try {
    summary = observability::projection_summary(telemetry);
  } catch (const observability::ObservabilityError &) {
    return check(
        "telemetry", "warning",
        "telemetry snapshot is not the canonical avui.telemetry/v1 shape",
        {{"schema", telemetry.is_object() ? safe_string(telemetry, "schema")
                                          : std::string()}},
        std::vector<std::string>{
            "pass the engine's avui.telemetry/v1 snapshot document"});
  }
  const std::uint64_t query_errors =
      summary.value("query_errors", nlohmann::json(0))
          .is_number_unsigned()
          ? summary.at("query_errors").get<std::uint64_t>()
          : 0;
  const bool healthy =
      summary.value("schema", std::string()) ==
      "avui.telemetry-projection/v1";
  return check(
      "telemetry",
      healthy && query_errors == 0 ? "ok" : "warning",
      healthy && query_errors == 0
          ? "tag telemetry projection is available"
          : healthy ? "tag telemetry projection reports query errors"
                    : "tag telemetry projection is unavailable",
      summary,
      healthy && query_errors == 0
          ? std::vector<std::string>{}
          : std::vector<std::string>{
                "inspect the engine's bounded query error history through "
                "the control plane"});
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
                    std::shared_ptr<secrets::SecretProvider> secret_provider,
                    const nlohmann::json &registry_inspection,
                    const nlohmann::json &runtime_diagnostics,
                    const nlohmann::json &telemetry_snapshot) {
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
  if (nlohmann::json registry = registry_check(registry_inspection);
      !registry.is_null()) {
    checks.push_back(std::move(registry));
  }
  if (!runtime_diagnostics.is_null()) {
    checks.push_back(runtime_diagnostics_check(runtime_diagnostics));
    if (nlohmann::json health = provider_health_check(runtime_diagnostics);
        !health.is_null()) {
      checks.push_back(std::move(health));
    }
  }
  if (!telemetry_snapshot.is_null()) {
    checks.push_back(telemetry_check(telemetry_snapshot));
  }
  const std::string status = overall_status(checks);
  return {{"schema", "avui.doctor/v1"},
          {"status", status},
          {"environment", environment_section()},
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
  stream << l10n::translate("doctor.report.header",
                            {{"status",
                              i18n::Argument::text(
                                  report.at("status").get<std::string>())}})
         << '\n';
  if (report.contains("environment")) {
    stream << l10n::translate("doctor.report.environment",
                              {{"body", i18n::Argument::text(
                                            report.at("environment").dump())}})
           << '\n';
  }
  for (const auto &item : report.at("checks")) {
    stream << l10n::translate(
                  "doctor.report.check",
                  {{"status", i18n::Argument::text(
                                  item.at("status").get<std::string>())},
                   {"id", i18n::Argument::text(item.at("id").get<std::string>())},
                   {"summary",
                    i18n::Argument::text(item.at("summary").get<std::string>())}})
           << '\n'
           << l10n::translate("doctor.report.details",
                              {{"body", i18n::Argument::text(
                                            item.at("details").dump())}})
           << '\n';
    for (const auto &remediation : item.at("remediations")) {
      stream << l10n::translate(
                        "doctor.report.remediation",
                        {{"detail", i18n::Argument::text(
                                        remediation.get<std::string>())}})
             << '\n';
    }
  }
}

} // namespace avui::cli
