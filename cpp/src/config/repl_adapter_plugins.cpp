// Controlled optional REPL adapter packages (AVUI-AGT-022).
#include <avui/config/repl_adapter_plugins.hpp>

#include <algorithm>
#include <cctype>
#include <cstdint>
#include <cstring>
#include <fstream>
#include <iterator>
#include <regex>
#include <sstream>
#include <stdexcept>
#include <tuple>
#include <utility>

#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#else
#include <dlfcn.h>
#endif

#ifndef _WIN32
#include <sys/stat.h>
#include <unistd.h>
#endif

#include <avui/config/schema.hpp>
#include <avui/config/source.hpp>
#include <avui/persistence/snapshot.hpp>

namespace avui::config {
namespace {

constexpr std::size_t kMaxText = 512;

bool valid_name(std::string_view value) {
  if (value.empty() || value.size() > 128 ||
      !std::isalpha(static_cast<unsigned char>(value.front()))) {
    return false;
  }
  return std::all_of(value.begin() + 1, value.end(), [](char item) {
    const auto code = static_cast<unsigned char>(item);
    return std::isalnum(code) || item == '.' || item == '_' || item == '/' ||
           item == '-';
  });
}

bool valid_capability(std::string_view value) {
  if (value.empty() || value.size() > 64 || value.front() == '.' ||
      value.back() == '.') {
    return false;
  }
  bool segment = false;
  for (const char item : value) {
    if (item == '.') {
      if (!segment) {
        return false;
      }
      segment = false;
      continue;
    }
    const auto code = static_cast<unsigned char>(item);
    if (!(std::islower(code) || std::isdigit(code) || item == '_' ||
          item == '-')) {
      return false;
    }
    segment = true;
  }
  return segment;
}

bool valid_hash(std::string_view value) {
  return value.empty() ||
         (value.size() == 64 &&
          std::all_of(value.begin(), value.end(), [](char item) {
            return std::isdigit(static_cast<unsigned char>(item)) ||
                   (item >= 'a' && item <= 'f');
          }));
}

struct Semver {
  std::uint64_t major = 0;
  std::uint64_t minor = 0;
  std::uint64_t patch = 0;
  std::vector<std::string> prerelease;
};

Semver parse_semver(std::string_view value) {
  static const std::regex pattern(
      R"(^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$)");
  std::match_results<std::string_view::const_iterator> match;
  if (!std::regex_match(value.begin(), value.end(), match, pattern)) {
    throw std::invalid_argument("invalid semantic version '" +
                                std::string(value) + "'");
  }
  Semver result;
  try {
    result.major = std::stoull(match[1].str());
    result.minor = std::stoull(match[2].str());
    result.patch = std::stoull(match[3].str());
  } catch (const std::exception &) {
    throw std::invalid_argument("semantic version component is out of range");
  }
  if (match[4].matched) {
    std::istringstream stream(match[4].str());
    std::string item;
    while (std::getline(stream, item, '.')) {
      if (item.size() > 1 && item.front() == '0' &&
          std::all_of(item.begin(), item.end(), [](char value) {
            return std::isdigit(static_cast<unsigned char>(value));
          })) {
        throw std::invalid_argument(
            "semantic version numeric prerelease has a leading zero");
      }
      result.prerelease.push_back(std::move(item));
    }
  }
  return result;
}

bool numeric_identifier(std::string_view value) {
  return !value.empty() &&
         std::all_of(value.begin(), value.end(), [](char item) {
           return std::isdigit(static_cast<unsigned char>(item));
         });
}

int compare_semver(const Semver &left, const Semver &right) {
  const auto left_core = std::tie(left.major, left.minor, left.patch);
  const auto right_core = std::tie(right.major, right.minor, right.patch);
  if (left_core != right_core) {
    return left_core < right_core ? -1 : 1;
  }
  if (left.prerelease.empty() || right.prerelease.empty()) {
    if (left.prerelease.empty() == right.prerelease.empty()) {
      return 0;
    }
    return left.prerelease.empty() ? 1 : -1;
  }
  const std::size_t common =
      std::min(left.prerelease.size(), right.prerelease.size());
  for (std::size_t index = 0; index < common; ++index) {
    const std::string &lhs = left.prerelease[index];
    const std::string &rhs = right.prerelease[index];
    if (lhs == rhs) {
      continue;
    }
    const bool left_number = numeric_identifier(lhs);
    const bool right_number = numeric_identifier(rhs);
    if (left_number && right_number) {
      const std::uint64_t left_value = std::stoull(lhs);
      const std::uint64_t right_value = std::stoull(rhs);
      return left_value < right_value ? -1 : 1;
    }
    if (left_number != right_number) {
      return left_number ? -1 : 1;
    }
    return lhs < rhs ? -1 : 1;
  }
  if (left.prerelease.size() == right.prerelease.size()) {
    return 0;
  }
  return left.prerelease.size() < right.prerelease.size() ? -1 : 1;
}

std::vector<std::string> split_words(std::string value) {
  std::replace(value.begin(), value.end(), ',', ' ');
  std::istringstream stream(std::move(value));
  return {std::istream_iterator<std::string>(stream),
          std::istream_iterator<std::string>()};
}

std::vector<std::pair<std::string, std::string>>
range_parts(std::string value) {
  if (value.empty()) {
    throw std::invalid_argument("semantic version range must not be empty");
  }
  if (value == "*" || value == "x" || value == "X") {
    return {};
  }
  if (value.front() == '^' || value.front() == '~') {
    const char selector = value.front();
    const std::string lower = value.substr(1);
    const Semver parsed = parse_semver(lower);
    std::string upper;
    if (selector == '~') {
      upper = std::to_string(parsed.major) + "." +
              std::to_string(parsed.minor + 1) + ".0";
    } else if (parsed.major > 0) {
      upper = std::to_string(parsed.major + 1) + ".0.0";
    } else if (parsed.minor > 0) {
      upper = "0." + std::to_string(parsed.minor + 1) + ".0";
    } else {
      upper = "0.0." + std::to_string(parsed.patch + 1);
    }
    return {{">=", lower}, {"<", upper}};
  }
  static const std::regex comparator(R"(^(<=|>=|<|>|=|==)?(.+)$)");
  static const std::regex major_wildcard(R"(^(0|[1-9][0-9]*)\.(x|X|\*)$)");
  static const std::regex minor_wildcard(
      R"(^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(x|X|\*)$)");
  std::vector<std::pair<std::string, std::string>> result;
  for (const std::string &token : split_words(std::move(value))) {
    std::smatch match;
    if (std::regex_match(token, match, major_wildcard)) {
      const std::uint64_t major = std::stoull(match[1].str());
      result.emplace_back(">=", std::to_string(major) + ".0.0");
      result.emplace_back("<", std::to_string(major + 1) + ".0.0");
      continue;
    }
    if (std::regex_match(token, match, minor_wildcard)) {
      const std::uint64_t major = std::stoull(match[1].str());
      const std::uint64_t minor = std::stoull(match[2].str());
      result.emplace_back(">=", std::to_string(major) + "." +
                                    std::to_string(minor) + ".0");
      result.emplace_back("<", std::to_string(major) + "." +
                                   std::to_string(minor + 1) + ".0");
      continue;
    }
    if (!std::regex_match(token, match, comparator)) {
      throw std::invalid_argument("invalid semantic version range");
    }
    const std::string target = match[2].str();
    parse_semver(target);
    result.emplace_back(match[1].matched ? match[1].str() : "=", target);
  }
  if (result.empty()) {
    throw std::invalid_argument("semantic version range must not be empty");
  }
  return result;
}

std::vector<std::string> split_alternatives(std::string_view value) {
  std::vector<std::string> result;
  std::size_t offset = 0;
  while (offset <= value.size()) {
    const std::size_t next = value.find("||", offset);
    const std::size_t end =
        next == std::string_view::npos ? value.size() : next;
    std::string item(value.substr(offset, end - offset));
    const std::size_t first = item.find_first_not_of(" \t\r\n");
    const std::size_t last = item.find_last_not_of(" \t\r\n");
    if (first == std::string::npos) {
      throw std::invalid_argument("semantic version range has empty branch");
    }
    result.push_back(item.substr(first, last - first + 1));
    if (next == std::string_view::npos) {
      break;
    }
    offset = next + 2;
  }
  return result;
}

bool version_satisfies(std::string_view version, std::string_view range) {
  const Semver selected = parse_semver(version);
  for (const std::string &alternative : split_alternatives(range)) {
    bool accepted = true;
    for (const auto &part : range_parts(alternative)) {
      const int compared = compare_semver(selected, parse_semver(part.second));
      if (part.first == "=" || part.first == "==") {
        accepted = accepted && compared == 0;
      } else if (part.first == ">") {
        accepted = accepted && compared > 0;
      } else if (part.first == ">=") {
        accepted = accepted && compared >= 0;
      } else if (part.first == "<") {
        accepted = accepted && compared < 0;
      } else if (part.first == "<=") {
        accepted = accepted && compared <= 0;
      } else {
        throw std::invalid_argument("unknown semantic version comparator");
      }
    }
    if (accepted) {
      return true;
    }
  }
  return false;
}

std::string bounded(std::string value) {
  value.erase(std::remove_if(value.begin(), value.end(),
                             [](char item) {
                               return static_cast<unsigned char>(item) < 0x20 &&
                                      item != ' ';
                             }),
              value.end());
  if (value.empty()) {
    value = "unknown adapter plugin failure";
  }
  if (value.size() > kMaxText) {
    value.resize(kMaxText);
  }
  return value;
}

bool value_matches_kind(const ReplAdapterValue &value, ReplAdapterKind kind) {
  switch (kind) {
  case ReplAdapterKind::LineEditing:
    return std::holds_alternative<ReplLineEditingBridge>(value) &&
           static_cast<bool>(std::get<ReplLineEditingBridge>(value));
  case ReplAdapterKind::Completion:
    return std::holds_alternative<ReplCompletionAdapter>(value) &&
           static_cast<bool>(std::get<ReplCompletionAdapter>(value));
  case ReplAdapterKind::HistoryImport:
    return std::holds_alternative<ReplHistoryImportAdapter>(value) &&
           static_cast<bool>(std::get<ReplHistoryImportAdapter>(value));
  case ReplAdapterKind::EventStream:
    return std::holds_alternative<ReplEventStreamAdapter>(value) &&
           static_cast<bool>(std::get<ReplEventStreamAdapter>(value));
  }
  return false;
}

template <typename Callback> struct ModuleCallbackState {
  // Declared first so reverse member destruction destroys plugin-defined
  // callback storage while the module is still resident.
  std::shared_ptr<void> module;
  Callback callback;

  ModuleCallbackState(std::shared_ptr<void> selected_module,
                      Callback selected_callback)
      : module(std::move(selected_module)),
        callback(std::move(selected_callback)) {}
};

template <typename Callback>
std::shared_ptr<ModuleCallbackState<Callback>>
module_callback_state(const std::shared_ptr<void> &module, Callback callback) {
  return std::make_shared<ModuleCallbackState<Callback>>(module,
                                                         std::move(callback));
}

ReplAdapterValue keep_module_alive(ReplAdapterValue value,
                                   const std::shared_ptr<void> &module) {
  if (!module) {
    return value;
  }
  if (auto *selected = std::get_if<ReplLineEditingBridge>(&value)) {
    auto state = module_callback_state(module, std::move(*selected));
    return ReplLineEditingBridge{
        [state = std::move(state)](widgets::AgentComposer &composer) {
          return state->callback(composer);
        }};
  }
  if (auto *selected = std::get_if<ReplCompletionAdapter>(&value)) {
    auto state = module_callback_state(module, std::move(*selected));
    return ReplCompletionAdapter{
        [state =
             std::move(state)](const widgets::AgentCompletionRequest &request,
                               widgets::AgentCompletionRegistry::Sink sink)
            -> widgets::AgentCompletionRegistry::Cancel {
          auto cancel = state->callback(request, std::move(sink));
          if (!cancel) {
            return {};
          }
          auto cancel_state =
              module_callback_state(state->module, std::move(cancel));
          return [cancel_state = std::move(cancel_state)] {
            cancel_state->callback();
          };
        }};
  }
  if (auto *selected = std::get_if<ReplHistoryImportAdapter>(&value)) {
    auto state = module_callback_state(module, std::move(*selected));
    return ReplHistoryImportAdapter{
        [state = std::move(state)] { return state->callback(); }};
  }
  auto state = module_callback_state(
      module, std::move(std::get<ReplEventStreamAdapter>(value)));
  return ReplEventStreamAdapter{
      [state = std::move(state)](const nlohmann::json &event) {
        state->callback(event);
      }};
}

std::string validate_registration(const ReplAdapterRegistration &registration) {
  const ReplAdapterDescriptor &descriptor = registration.descriptor;
  if (!valid_name(descriptor.name)) {
    return "adapter descriptor requires a stable name";
  }
  if (!descriptor.schema.is_object()) {
    return "adapter descriptor schema must be an object";
  }
  try {
    parse_semver(descriptor.version);
    split_alternatives(descriptor.framework);
    for (const std::string &branch : split_alternatives(descriptor.framework)) {
      range_parts(branch);
    }
  } catch (const std::exception &error) {
    return error.what();
  }
  if (descriptor.capabilities.size() > 64 ||
      std::any_of(
          descriptor.capabilities.begin(), descriptor.capabilities.end(),
          [](const std::string &value) { return !valid_capability(value); })) {
    return "adapter capability ID is invalid";
  }
  if (!valid_name(descriptor.origin.package) ||
      !valid_name(descriptor.origin.publisher) ||
      descriptor.origin.path_or_uri.empty() ||
      descriptor.origin.path_or_uri.size() > kMaxText ||
      !valid_hash(descriptor.origin.content_hash)) {
    return "adapter origin metadata is invalid";
  }
  if (!registration.factory) {
    return "adapter factory is required";
  }
  return {};
}

void validate_config(const ReplAdapterDescriptor &descriptor,
                     const nlohmann::json &config) {
  SourceDocument document;
  document.value = config;
  document.provenance.emplace("", SourceLocation{"<adapter-config>", 1, 1});
  const auto diagnostics =
      validate_schema_fragment(document, config, descriptor.schema, "",
                               StructuralValidationOptions{true, 32});
  const auto error = std::find_if(
      diagnostics.begin(), diagnostics.end(), [](const Diagnostic &value) {
        return value.severity == DiagnosticSeverity::Error;
      });
  if (error != diagnostics.end()) {
    throw std::invalid_argument("agent-adapter.config: '" + descriptor.name +
                                "': " + error->message);
  }
}

bool path_within(const std::filesystem::path &path,
                 const std::filesystem::path &root) {
  auto relative = path.lexically_relative(root);
  return !relative.empty() && !relative.is_absolute() &&
         *relative.begin() != "..";
}

void require_safe_directory(const std::filesystem::path &path) {
  std::error_code error;
  const auto status = std::filesystem::status(path, error);
  if (error || !std::filesystem::is_directory(status)) {
    throw std::invalid_argument("plugin path is not a directory");
  }
#ifndef _WIN32
  struct stat details {};
  if (::stat(path.c_str(), &details) != 0) {
    throw std::runtime_error("plugin directory metadata is unavailable");
  }
  if (details.st_uid != ::geteuid()) {
    throw std::runtime_error(
        "plugin directory is not owned by the invoking user");
  }
  if ((details.st_mode & (S_IWGRP | S_IWOTH)) != 0) {
    throw std::runtime_error("plugin directory is group- or world-writable");
  }
#endif
}

void require_safe_file(const std::filesystem::path &path) {
  std::error_code error;
  const auto status = std::filesystem::status(path, error);
  if (error || !std::filesystem::is_regular_file(status)) {
    throw std::invalid_argument("plugin artifact is not a regular file");
  }
#ifndef _WIN32
  struct stat details {};
  if (::stat(path.c_str(), &details) != 0) {
    throw std::runtime_error("plugin artifact metadata is unavailable");
  }
  if (details.st_uid != ::geteuid()) {
    throw std::runtime_error(
        "plugin artifact is not owned by the invoking user");
  }
  if ((details.st_mode & (S_IWGRP | S_IWOTH)) != 0) {
    throw std::runtime_error("plugin artifact is group- or world-writable");
  }
#endif
}

void require_safe_directory_chain(const std::filesystem::path &root,
                                  const std::filesystem::path &directory) {
  require_safe_directory(root);
  const auto relative = directory.lexically_relative(root);
  if (relative.empty() && directory != root) {
    throw std::runtime_error("plugin directory escapes its configured root");
  }
  std::filesystem::path current = root;
  for (const auto &component : relative) {
    if (component == "..") {
      throw std::runtime_error("plugin directory escapes its configured root");
    }
    current /= component;
    require_safe_directory(current);
  }
}

std::string read_bounded_file(const std::filesystem::path &path) {
  std::ifstream input(path, std::ios::binary);
  if (!input) {
    throw std::runtime_error("plugin manifest cannot be opened");
  }
  input.seekg(0, std::ios::end);
  const auto end = input.tellg();
  if (end < 0 ||
      static_cast<std::uintmax_t>(end) > kMaxReplAdapterManifestBytes) {
    throw std::runtime_error("plugin manifest exceeds the byte bound");
  }
  input.seekg(0, std::ios::beg);
  return {std::istreambuf_iterator<char>(input),
          std::istreambuf_iterator<char>()};
}

void exact_keys(const nlohmann::json &value,
                const std::set<std::string> &required,
                const std::set<std::string> &optional) {
  if (!value.is_object()) {
    throw std::invalid_argument("plugin manifest node must be an object");
  }
  for (const std::string &key : required) {
    if (!value.contains(key)) {
      throw std::invalid_argument("plugin manifest is missing key '" + key +
                                  "'");
    }
  }
  for (auto item = value.begin(); item != value.end(); ++item) {
    if (required.count(item.key()) == 0 && optional.count(item.key()) == 0) {
      throw std::invalid_argument("plugin manifest has unknown key '" +
                                  item.key() + "'");
    }
  }
}

std::string manifest_string(const nlohmann::json &value, std::string_view key) {
  const auto found = value.find(std::string(key));
  if (found == value.end() || !found->is_string()) {
    throw std::invalid_argument("plugin manifest key '" + std::string(key) +
                                "' must be text");
  }
  const std::string result = found->get<std::string>();
  if (result.empty() || result.size() > kMaxText) {
    throw std::invalid_argument("plugin manifest text is unbounded");
  }
  return result;
}

std::set<std::string> manifest_capabilities(const nlohmann::json &value) {
  if (value.is_null()) {
    return {};
  }
  if (!value.is_array() || value.size() > 64) {
    throw std::invalid_argument("plugin capabilities must be a bounded array");
  }
  std::set<std::string> result;
  for (const auto &item : value) {
    if (!item.is_string() || !valid_capability(item.get<std::string>()) ||
        !result.insert(item.get<std::string>()).second) {
      throw std::invalid_argument(
          "plugin capabilities must contain unique capability IDs");
    }
  }
  return result;
}

struct ManifestAdapter {
  std::string name;
  ReplAdapterKind kind = ReplAdapterKind::LineEditing;
  nlohmann::json schema;
  std::set<std::string> capabilities;
};

struct PluginManifest {
  std::string name;
  std::string version;
  std::string publisher;
  std::string framework;
  std::string module;
  std::set<std::string> capabilities;
  std::string sha256;
  std::vector<ManifestAdapter> adapters;
};

PluginManifest read_manifest(const std::filesystem::path &spelling,
                             const std::filesystem::path &root) {
  std::error_code error;
  const auto path = std::filesystem::canonical(spelling, error);
  if (error || !path_within(path, root) ||
      !std::filesystem::is_regular_file(path)) {
    throw std::runtime_error(
        "plugin manifest must be a regular file inside its configured root");
  }
  require_safe_directory_chain(root, path.parent_path());
  require_safe_file(path);
  nlohmann::json document;
  try {
    document = nlohmann::json::parse(read_bounded_file(path));
  } catch (const nlohmann::json::exception &parse_error) {
    throw std::invalid_argument("plugin manifest is invalid JSON: " +
                                std::string(parse_error.what()));
  }
  exact_keys(document,
             {"schema", "name", "version", "publisher", "framework", "module",
              "adapters"},
             {"capabilities", "sha256"});
  if (manifest_string(document, "schema") != kReplAdapterPluginSchema) {
    throw std::invalid_argument("plugin manifest schema is unsupported");
  }
  PluginManifest manifest;
  manifest.name = manifest_string(document, "name");
  manifest.version = manifest_string(document, "version");
  manifest.publisher = manifest_string(document, "publisher");
  manifest.framework = manifest_string(document, "framework");
  manifest.module = manifest_string(document, "module");
  if (manifest.module != "registered" &&
      std::filesystem::path(manifest.module).is_absolute()) {
    throw std::invalid_argument(
        "native adapter module path must be relative to its manifest");
  }
  if (!valid_name(manifest.name) || !valid_name(manifest.publisher)) {
    throw std::invalid_argument(
        "plugin name and publisher must be stable names");
  }
  parse_semver(manifest.version);
  for (const std::string &branch : split_alternatives(manifest.framework)) {
    range_parts(branch);
  }
  manifest.capabilities = manifest_capabilities(
      document.value("capabilities", nlohmann::json::array()));
  manifest.sha256 = document.value("sha256", std::string());
  if (!valid_hash(manifest.sha256)) {
    throw std::invalid_argument("plugin sha256 must be lowercase hexadecimal");
  }
  const auto &adapters = document.at("adapters");
  if (!adapters.is_array() || adapters.empty() ||
      adapters.size() > kMaxReplAdapterPluginAdapters) {
    throw std::invalid_argument(
        "plugin adapters must be a non-empty bounded array");
  }
  std::set<std::string> names;
  for (std::size_t index = 0; index < adapters.size(); ++index) {
    const auto &value = adapters[index];
    exact_keys(value, {"name", "kind", "schema"}, {"capabilities"});
    ManifestAdapter adapter;
    adapter.name = manifest_string(value, "name");
    if (!valid_name(adapter.name) || !names.insert(adapter.name).second) {
      throw std::invalid_argument(
          "plugin adapter has an invalid or duplicate name");
    }
    const auto kind =
        repl_adapter_kind_from_string(manifest_string(value, "kind"));
    if (!kind.has_value()) {
      throw std::invalid_argument("plugin adapter kind is unknown");
    }
    adapter.kind = *kind;
    adapter.schema = value.at("schema");
    if (!adapter.schema.is_object()) {
      throw std::invalid_argument("plugin adapter schema must be an object");
    }
    adapter.capabilities = manifest_capabilities(
        value.value("capabilities", nlohmann::json::array()));
    manifest.adapters.push_back(std::move(adapter));
  }
  return manifest;
}

bool selected_identity(const std::set<std::string> &values,
                       const PluginManifest &manifest) {
  return values.count(manifest.name) != 0 ||
         values.count(manifest.publisher) != 0 ||
         values.count(manifest.publisher + "/" + manifest.name) != 0;
}

void authorize(const PluginManifest &manifest,
               const ReplAdapterDiscoveryOptions &options) {
  if (!selected_identity(options.allowlist, manifest)) {
    throw std::runtime_error("plugin '" + manifest.name +
                             "' is not selected by the discovery allowlist");
  }
  if (!selected_identity(options.trusted_plugins, manifest)) {
    throw std::runtime_error(
        "plugin '" + manifest.name +
        "' is in-process trusted code and lacks an explicit trust decision");
  }
  std::set<std::string> required = manifest.capabilities;
  required.insert("plugins.load");
  for (const ManifestAdapter &adapter : manifest.adapters) {
    required.insert(adapter.capabilities.begin(), adapter.capabilities.end());
  }
  std::vector<std::string> missing;
  std::set_difference(
      required.begin(), required.end(), options.granted_capabilities.begin(),
      options.granted_capabilities.end(), std::back_inserter(missing));
  if (!missing.empty()) {
    std::ostringstream detail;
    for (std::size_t index = 0; index < missing.size(); ++index) {
      detail << (index == 0 ? "" : ", ") << missing[index];
    }
    throw std::runtime_error("plugin '" + manifest.name +
                             "' lacks granted capabilities: " + detail.str());
  }
  const auto selected_version = options.selected_versions.find(manifest.name);
  if (selected_version != options.selected_versions.end() &&
      !version_satisfies(manifest.version, selected_version->second)) {
    throw std::runtime_error(
        "plugin '" + manifest.name + "' version '" + manifest.version +
        "' is outside the selected range '" + selected_version->second + "'");
  }
  const auto declared = options.declared_capabilities.find(manifest.name);
  const std::set<std::string> empty;
  const std::set<std::string> &declared_values =
      declared == options.declared_capabilities.end() ? empty
                                                      : declared->second;
  std::set<std::string> adapter_requirements = required;
  adapter_requirements.erase("plugins.load");
  std::vector<std::string> undeclared;
  std::set_difference(adapter_requirements.begin(), adapter_requirements.end(),
                      declared_values.begin(), declared_values.end(),
                      std::back_inserter(undeclared));
  if (!undeclared.empty()) {
    std::ostringstream detail;
    for (std::size_t index = 0; index < undeclared.size(); ++index) {
      detail << (index == 0 ? "" : ", ") << undeclared[index];
    }
    throw std::runtime_error("plugin '" + manifest.name +
                             "' has undeclared capabilities: " + detail.str());
  }
  if (!version_satisfies(options.framework_version, manifest.framework)) {
    throw std::runtime_error("plugin '" + manifest.name +
                             "' framework range '" + manifest.framework +
                             "' excludes running version '" +
                             options.framework_version + "'");
  }
}

void validate_registered_package(
    const PluginManifest &manifest,
    const ReplAdapterPackageRegistration &package) {
  if (package.publisher != manifest.publisher ||
      package.version != manifest.version ||
      package.capabilities != manifest.capabilities) {
    throw std::runtime_error(
        "registered package metadata does not match its manifest");
  }
  if (!manifest.sha256.empty() && package.content_hash != manifest.sha256) {
    throw std::runtime_error(
        "registered package does not match its declared SHA-256");
  }
}

std::vector<ReplAdapterRegistration>
registrations_from(const PluginManifest &manifest,
                   const std::filesystem::path &path,
                   const ReplAdapterPackageEntrypoint &entrypoint,
                   std::shared_ptr<void> module_keepalive = {}) {
  std::set<std::string> expected;
  for (const ManifestAdapter &adapter : manifest.adapters) {
    expected.insert(adapter.name);
  }
  ReplAdapterPluginRegistrar registrar(expected);
  entrypoint(registrar);
  if (registrar.factories().size() != expected.size()) {
    throw std::runtime_error("plugin omitted one or more declared adapters");
  }
  std::vector<ReplAdapterRegistration> result;
  result.reserve(manifest.adapters.size());
  for (const ManifestAdapter &adapter : manifest.adapters) {
    const auto factory = registrar.factories().find(adapter.name);
    if (factory == registrar.factories().end()) {
      throw std::runtime_error("plugin omitted declared adapter '" +
                               adapter.name + "'");
    }
    std::set<std::string> capabilities = manifest.capabilities;
    capabilities.insert(adapter.capabilities.begin(),
                        adapter.capabilities.end());
    result.push_back(ReplAdapterRegistration{
        ReplAdapterDescriptor{adapter.name, adapter.kind, adapter.schema,
                              manifest.version, std::move(capabilities),
                              ReplAdapterOrigin{manifest.name,
                                                manifest.publisher,
                                                path.string(), manifest.sha256},
                              manifest.framework},
        factory->second, module_keepalive});
  }
  return result;
}

std::string read_module_file(const std::filesystem::path &path) {
  constexpr std::uintmax_t maximum = 64u * 1024u * 1024u;
  std::ifstream input(path, std::ios::binary);
  if (!input) {
    throw std::runtime_error("native adapter module cannot be opened");
  }
  input.seekg(0, std::ios::end);
  const auto end = input.tellg();
  if (end < 0 || static_cast<std::uintmax_t>(end) > maximum) {
    throw std::runtime_error("native adapter module exceeds the byte bound");
  }
  input.seekg(0, std::ios::beg);
  return {std::istreambuf_iterator<char>(input),
          std::istreambuf_iterator<char>()};
}

void require_bounded_module_file(const std::filesystem::path &path) {
  constexpr std::uintmax_t maximum = 64u * 1024u * 1024u;
  std::error_code error;
  const std::uintmax_t size = std::filesystem::file_size(path, error);
  if (error || size > maximum) {
    throw std::runtime_error("native adapter module exceeds the byte bound");
  }
}

struct NativeModule {
  std::shared_ptr<void> handle;
  NativeReplAdapterPluginEntrypoint entrypoint = nullptr;
};

NativeModule load_native_module(const std::filesystem::path &path) {
#ifdef _WIN32
  HMODULE raw = ::LoadLibraryW(path.wstring().c_str());
  if (raw == nullptr) {
    throw std::runtime_error("native adapter module could not be loaded");
  }
  std::shared_ptr<void> handle(raw, [](void *value) {
    if (value != nullptr) {
      ::FreeLibrary(static_cast<HMODULE>(value));
    }
  });
  const FARPROC symbol = ::GetProcAddress(
      raw, std::string(kNativeReplAdapterPluginEntrypoint).c_str());
  if (symbol == nullptr) {
    throw std::runtime_error("native adapter module is missing entrypoint '" +
                             std::string(kNativeReplAdapterPluginEntrypoint) +
                             "'");
  }
  NativeReplAdapterPluginEntrypoint entrypoint = nullptr;
  static_assert(sizeof(entrypoint) == sizeof(symbol),
                "Windows function pointer has an unexpected representation");
  std::memcpy(&entrypoint, &symbol, sizeof(entrypoint));
#else
  void *raw = ::dlopen(path.c_str(), RTLD_NOW | RTLD_LOCAL);
  if (raw == nullptr) {
    const char *detail = ::dlerror();
    throw std::runtime_error(
        "native adapter module could not be loaded: " +
        std::string(detail == nullptr ? "unknown loader failure" : detail));
  }
  std::shared_ptr<void> handle(raw, [](void *value) {
    if (value != nullptr) {
      (void)::dlclose(value);
    }
  });
  (void)::dlerror();
  void *symbol =
      ::dlsym(raw, std::string(kNativeReplAdapterPluginEntrypoint).c_str());
  const char *detail = ::dlerror();
  if (detail != nullptr || symbol == nullptr) {
    throw std::runtime_error("native adapter module is missing entrypoint '" +
                             std::string(kNativeReplAdapterPluginEntrypoint) +
                             "'");
  }
  NativeReplAdapterPluginEntrypoint entrypoint = nullptr;
  static_assert(sizeof(entrypoint) == sizeof(symbol),
                "POSIX function pointer has an unexpected representation");
  std::memcpy(&entrypoint, &symbol, sizeof(entrypoint));
#endif
  return {std::move(handle), entrypoint};
}

} // namespace

std::string_view to_string(ReplAdapterKind kind) noexcept {
  switch (kind) {
  case ReplAdapterKind::LineEditing:
    return "line-editing";
  case ReplAdapterKind::Completion:
    return "completion";
  case ReplAdapterKind::HistoryImport:
    return "history-import";
  case ReplAdapterKind::EventStream:
    return "event-stream";
  }
  return "unknown";
}

std::optional<ReplAdapterKind>
repl_adapter_kind_from_string(std::string_view spelling) noexcept {
  if (spelling == "line-editing") {
    return ReplAdapterKind::LineEditing;
  }
  if (spelling == "completion") {
    return ReplAdapterKind::Completion;
  }
  if (spelling == "history-import") {
    return ReplAdapterKind::HistoryImport;
  }
  if (spelling == "event-stream") {
    return ReplAdapterKind::EventStream;
  }
  return std::nullopt;
}

ReplAdapterRegistrationResult
ReplAdapterRegistry::add(ReplAdapterRegistration registration,
                         bool override_existing) {
  const std::string problem = validate_registration(registration);
  if (!problem.empty()) {
    return {false, "agent-adapter.registration: " + problem};
  }
  auto existing = entries_.find(registration.descriptor.name);
  if (existing != entries_.end()) {
    const std::string origins =
        "existing origin '" + existing->second.descriptor.origin.package +
        "', incoming origin '" + registration.descriptor.origin.package + "'";
    if (!override_existing) {
      return {false, "agent-adapter.duplicate: '" +
                         registration.descriptor.name +
                         "' is already registered (" + origins + ")"};
    }
    const std::string name = registration.descriptor.name;
    existing->second = std::move(registration);
    return {true, "agent-adapter.override: '" + name + "' replaced (" +
                      origins + ")"};
  }
  if (entries_.size() >= kMaxReplAdapters) {
    return {false, "agent-adapter.limit: registry is full"};
  }
  entries_.emplace(registration.descriptor.name, std::move(registration));
  return {true, {}};
}

ReplAdapterRegistrationResult ReplAdapterRegistry::add_all(
    std::vector<ReplAdapterRegistration> registrations) {
  if (entries_.size() + registrations.size() > kMaxReplAdapters) {
    return {false, "agent-adapter.limit: registry would exceed its bound"};
  }
  std::set<std::string> names;
  for (const auto &registration : registrations) {
    const std::string problem = validate_registration(registration);
    if (!problem.empty()) {
      return {false, "agent-adapter.registration: " + problem};
    }
    if (!names.insert(registration.descriptor.name).second) {
      return {false, "agent-adapter.duplicate: plugin repeats adapter '" +
                         registration.descriptor.name + "'"};
    }
    const auto existing = entries_.find(registration.descriptor.name);
    if (existing != entries_.end()) {
      return {false, "agent-adapter.duplicate: adapter '" +
                         registration.descriptor.name +
                         "' conflicts with existing origin '" +
                         existing->second.descriptor.origin.package +
                         "'; incoming origin '" +
                         registration.descriptor.origin.package + "'"};
    }
  }
  for (auto &registration : registrations) {
    entries_.emplace(registration.descriptor.name, std::move(registration));
  }
  return {true, {}};
}

bool ReplAdapterRegistry::remove(std::string_view name) {
  return entries_.erase(std::string(name)) != 0;
}

const ReplAdapterRegistration *
ReplAdapterRegistry::lookup(std::string_view name) const {
  const auto found = entries_.find(name);
  return found == entries_.end() ? nullptr : &found->second;
}

std::vector<std::string> ReplAdapterRegistry::names() const {
  std::vector<std::string> result;
  result.reserve(entries_.size());
  for (const auto &entry : entries_) {
    result.push_back(entry.first);
  }
  return result;
}

ReplAdapterValue
ReplAdapterRegistry::create(std::string_view name,
                            const nlohmann::json &config) const {
  const ReplAdapterRegistration *registration = lookup(name);
  if (registration == nullptr) {
    throw std::invalid_argument("agent-adapter.unknown: '" + std::string(name) +
                                "'");
  }
  validate_config(registration->descriptor, config);
  ReplAdapterValue result = registration->factory(config);
  if (!value_matches_kind(result, registration->descriptor.kind)) {
    throw std::runtime_error("agent-adapter.factory: '" + std::string(name) +
                             "' returned the wrong adapter kind");
  }
  return keep_module_alive(std::move(result), registration->module_keepalive);
}

void ReplAdapterRegistry::install_completion(
    std::string_view name, const nlohmann::json &config,
    widgets::AgentCompletionRegistry &completions) const {
  const ReplAdapterRegistration *registration = lookup(name);
  if (registration == nullptr ||
      registration->descriptor.kind != ReplAdapterKind::Completion) {
    throw std::invalid_argument("agent-adapter.kind: completion required");
  }
  ReplAdapterValue value = create(name, config);
  std::string error;
  if (!completions.add({std::string(name),
                        registration->descriptor.origin.package,
                        std::get<ReplCompletionAdapter>(std::move(value))},
                       &error)) {
    throw std::runtime_error(error);
  }
}

std::size_t ReplAdapterRegistry::import_history(
    std::string_view name, const nlohmann::json &config,
    widgets::AgentComposer &composer,
    const std::function<void(std::string)> &diagnose) const noexcept {
  try {
    const ReplAdapterRegistration *registration = lookup(name);
    if (registration == nullptr ||
        registration->descriptor.kind != ReplAdapterKind::HistoryImport) {
      throw std::invalid_argument("history import adapter is unavailable");
    }
    ReplAdapterValue value = create(name, config);
    return composer.import_history(
        std::get<ReplHistoryImportAdapter>(std::move(value))());
  } catch (const std::exception &error) {
    if (diagnose) {
      try {
        diagnose("agent-adapter.history: " + bounded(error.what()));
      } catch (...) {
      }
    }
    return 0;
  } catch (...) {
    if (diagnose) {
      try {
        diagnose("agent-adapter.history: unknown adapter failure");
      } catch (...) {
      }
    }
    return 0;
  }
}

ReplAdapterRegistrationResult
ReplAdapterPackageCatalog::add(ReplAdapterPackageRegistration package) {
  if (!valid_name(package.name) || !valid_name(package.publisher) ||
      !valid_hash(package.content_hash) || !package.entrypoint ||
      package.capabilities.size() > 64 ||
      std::any_of(
          package.capabilities.begin(), package.capabilities.end(),
          [](const std::string &value) { return !valid_capability(value); })) {
    return {false, "agent-adapter.package: registration is invalid"};
  }
  try {
    parse_semver(package.version);
  } catch (const std::exception &error) {
    return {false, "agent-adapter.package: " + std::string(error.what())};
  }
  const auto existing = packages_.find(package.name);
  if (existing != packages_.end()) {
    return {false, "agent-adapter.package-duplicate: '" + package.name +
                       "' existing publisher '" + existing->second.publisher +
                       "', incoming publisher '" + package.publisher + "'"};
  }
  packages_.emplace(package.name, std::move(package));
  return {true, {}};
}

const ReplAdapterPackageRegistration *
ReplAdapterPackageCatalog::lookup(std::string_view name) const {
  const auto found = packages_.find(name);
  return found == packages_.end() ? nullptr : &found->second;
}

std::vector<std::string> ReplAdapterPackageCatalog::names() const {
  std::vector<std::string> result;
  result.reserve(packages_.size());
  for (const auto &package : packages_) {
    result.push_back(package.first);
  }
  return result;
}

ReplAdapterPluginLoader::ReplAdapterPluginLoader(
    ReplAdapterRegistry &registry, const ReplAdapterPackageCatalog &packages)
    : registry_(&registry), packages_(&packages) {}

ReplAdapterDiscoveryReport ReplAdapterPluginLoader::discover(
    const ReplAdapterDiscoveryOptions &options) const {
  ReplAdapterDiscoveryReport report;
  if (options.roots.size() > kMaxReplAdapterPluginRoots ||
      options.max_manifests == 0 ||
      options.max_manifests > kMaxReplAdapterPluginManifests) {
    report.diagnostics.push_back(
        {"agent-adapter.options", "adapter discovery bounds are invalid", {}});
    return report;
  }
  try {
    parse_semver(options.framework_version);
  } catch (const std::exception &error) {
    report.diagnostics.push_back(
        {"agent-adapter.options", bounded(error.what()), {}});
    return report;
  }
  std::vector<std::filesystem::path> roots;
  for (const auto &spelling : options.roots) {
    try {
      std::error_code error;
      const auto root = std::filesystem::canonical(spelling, error);
      if (error) {
        throw std::runtime_error("configured plugin root is unavailable");
      }
      require_safe_directory(root);
      if (std::find(roots.begin(), roots.end(), root) == roots.end()) {
        roots.push_back(root);
      }
    } catch (const std::exception &error) {
      report.diagnostics.push_back(
          {"agent-adapter.root", bounded(error.what()), spelling});
    }
  }
  std::map<std::filesystem::path, std::filesystem::path> candidates;
  if (!options.hardened) {
    for (const auto &root : roots) {
      std::error_code error;
      std::filesystem::recursive_directory_iterator iterator(
          root, std::filesystem::directory_options::skip_permission_denied,
          error);
      const std::filesystem::recursive_directory_iterator end;
      for (; !error && iterator != end; iterator.increment(error)) {
        if (!iterator->is_regular_file(error)) {
          error.clear();
          continue;
        }
        const std::string name = iterator->path().filename().string();
        if (name.size() >= kReplAdapterPluginSuffix.size() &&
            name.compare(name.size() - kReplAdapterPluginSuffix.size(),
                         kReplAdapterPluginSuffix.size(),
                         kReplAdapterPluginSuffix) == 0) {
          candidates.emplace(iterator->path(), root);
          if (candidates.size() >= options.max_manifests) {
            break;
          }
        }
      }
      if (error) {
        report.diagnostics.push_back(
            {"agent-adapter.scan", bounded(error.message()), root});
      }
      if (candidates.size() >= options.max_manifests) {
        break;
      }
    }
  }
  for (const auto &spelling : options.explicit_manifests) {
    std::error_code error;
    const auto path = std::filesystem::weakly_canonical(spelling, error);
    const auto root = std::find_if(roots.begin(), roots.end(),
                                   [&path](const auto &candidate) {
                                     return path_within(path, candidate);
                                   });
    if (error || root == roots.end()) {
      report.diagnostics.push_back(
          {"agent-adapter.root",
           "explicit manifest is outside every configured plugin root",
           spelling});
      continue;
    }
    if (candidates.size() >= options.max_manifests &&
        candidates.count(path) == 0) {
      report.diagnostics.push_back(
          {"agent-adapter.limit", "adapter manifest limit exceeded", path});
      continue;
    }
    candidates[path] = *root;
  }
  report.discovered_manifests = candidates.size();
  for (const auto &candidate : candidates) {
    try {
      const PluginManifest manifest =
          read_manifest(candidate.first, candidate.second);
      authorize(manifest, options);
      std::vector<ReplAdapterRegistration> registrations;
      if (manifest.module == "registered") {
        const ReplAdapterPackageRegistration *package =
            packages_->lookup(manifest.name);
        if (package == nullptr) {
          throw std::runtime_error("registered adapter package '" +
                                   manifest.name + "' is unavailable");
        }
        validate_registered_package(manifest, *package);
        registrations =
            registrations_from(manifest, candidate.first, package->entrypoint);
      } else {
        std::error_code module_error;
        const auto module_path = std::filesystem::canonical(
            candidate.first.parent_path() / manifest.module, module_error);
        if (module_error || !path_within(module_path, candidate.second)) {
          throw std::runtime_error(
              "native adapter module escapes its configured plugin root");
        }
        require_safe_directory_chain(candidate.second,
                                     module_path.parent_path());
        require_safe_file(module_path);
        require_bounded_module_file(module_path);
        if (!manifest.sha256.empty()) {
          const std::string digest =
              persistence::sha256_digest(read_module_file(module_path));
          if (digest.substr(std::string("sha256:").size()) != manifest.sha256) {
            throw std::runtime_error(
                "native adapter module does not match its declared SHA-256");
          }
        }
        NativeModule module = load_native_module(module_path);
        const NativeReplAdapterPluginEntrypoint entrypoint = module.entrypoint;
        registrations = registrations_from(
            manifest, candidate.first,
            [entrypoint](ReplAdapterPluginRegistrar &registrar) {
              entrypoint(registrar);
            },
            std::move(module.handle));
      }
      const ReplAdapterRegistrationResult added =
          registry_->add_all(registrations);
      if (!added.ok) {
        throw std::runtime_error(added.diagnostic);
      }
      report.loaded_plugins.push_back(manifest.name);
      for (const auto &registration : registrations) {
        report.loaded_adapters.push_back(registration.descriptor.name);
      }
    } catch (const std::exception &error) {
      report.diagnostics.push_back(
          {"agent-adapter.load", bounded(error.what()), candidate.first});
    } catch (...) {
      report.diagnostics.push_back({"agent-adapter.load",
                                    "unknown adapter plugin failure",
                                    candidate.first});
    }
  }
  return report;
}

} // namespace avui::config
