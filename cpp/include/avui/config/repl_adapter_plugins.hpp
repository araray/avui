// Controlled optional REPL adapter packages (AVUI-AGT-022).
#pragma once

#include <cstddef>
#include <filesystem>
#include <functional>
#include <map>
#include <optional>
#include <set>
#include <string>
#include <string_view>
#include <variant>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/widgets/agent_composer.hpp>

namespace avui::config {

inline constexpr std::string_view kReplAdapterPluginSchema =
    "avui.repl-adapter-plugin/v1";
inline constexpr std::string_view kReplAdapterPluginSuffix =
    ".avui-repl-plugin.json";
inline constexpr std::size_t kMaxReplAdapters = 256;
inline constexpr std::size_t kMaxReplAdapterPluginRoots = 32;
inline constexpr std::size_t kMaxReplAdapterPluginManifests = 128;
inline constexpr std::size_t kMaxReplAdapterPluginAdapters = 64;
inline constexpr std::size_t kMaxReplAdapterManifestBytes = 256u * 1024u;

enum class ReplAdapterKind {
  LineEditing,
  Completion,
  HistoryImport,
  EventStream,
};

std::string_view to_string(ReplAdapterKind kind) noexcept;
std::optional<ReplAdapterKind>
repl_adapter_kind_from_string(std::string_view spelling) noexcept;

struct ReplAdapterOrigin {
  std::string package;
  std::string publisher;
  std::string path_or_uri;
  std::string content_hash;
};

struct ReplAdapterDescriptor {
  std::string name;
  ReplAdapterKind kind = ReplAdapterKind::LineEditing;
  nlohmann::json schema = nlohmann::json::object();
  std::string version;
  std::set<std::string> capabilities;
  ReplAdapterOrigin origin;
  std::string framework;
};

using ReplLineEditingBridge =
    std::function<bool(widgets::AgentComposer &composer)>;
using ReplCompletionAdapter = widgets::AgentCompletionRegistry::Adapter;
using ReplHistoryImportAdapter = std::function<std::vector<std::string>()>;
using ReplEventStreamAdapter = std::function<void(const nlohmann::json &event)>;
using ReplAdapterValue =
    std::variant<ReplLineEditingBridge, ReplCompletionAdapter,
                 ReplHistoryImportAdapter, ReplEventStreamAdapter>;
using ReplAdapterFactory =
    std::function<ReplAdapterValue(const nlohmann::json &config)>;

struct ReplAdapterRegistration {
  ReplAdapterDescriptor descriptor;
  ReplAdapterFactory factory;
};

struct ReplAdapterRegistrationResult {
  bool ok = false;
  std::string diagnostic;
};

class ReplAdapterRegistry {
public:
  ReplAdapterRegistrationResult add(ReplAdapterRegistration registration,
                                    bool override_existing = false);
  ReplAdapterRegistrationResult
  add_all(std::vector<ReplAdapterRegistration> registrations);
  bool remove(std::string_view name);
  const ReplAdapterRegistration *lookup(std::string_view name) const;
  std::vector<std::string> names() const;
  std::size_t size() const noexcept { return entries_.size(); }

  ReplAdapterValue create(std::string_view name,
                          const nlohmann::json &config) const;
  void install_completion(std::string_view name, const nlohmann::json &config,
                          widgets::AgentCompletionRegistry &completions) const;
  std::size_t import_history(
      std::string_view name, const nlohmann::json &config,
      widgets::AgentComposer &composer,
      const std::function<void(std::string)> &diagnose) const noexcept;

private:
  std::map<std::string, ReplAdapterRegistration, std::less<>> entries_;
};

class ReplAdapterPluginRegistrar {
public:
  explicit ReplAdapterPluginRegistrar(std::set<std::string> expected);
  void add(std::string name, ReplAdapterFactory factory);
  const std::map<std::string, ReplAdapterFactory, std::less<>> &
  factories() const noexcept {
    return factories_;
  }

private:
  std::set<std::string> expected_;
  std::map<std::string, ReplAdapterFactory, std::less<>> factories_;
};

using ReplAdapterPackageEntrypoint =
    std::function<void(ReplAdapterPluginRegistrar &registrar)>;

struct ReplAdapterPackageRegistration {
  std::string name;
  std::string publisher;
  std::string version;
  std::set<std::string> capabilities;
  std::string content_hash;
  ReplAdapterPackageEntrypoint entrypoint;
};

class ReplAdapterPackageCatalog {
public:
  ReplAdapterRegistrationResult add(ReplAdapterPackageRegistration package);
  const ReplAdapterPackageRegistration *lookup(std::string_view name) const;
  std::vector<std::string> names() const;

private:
  std::map<std::string, ReplAdapterPackageRegistration, std::less<>> packages_;
};

struct ReplAdapterDiscoveryOptions {
  std::vector<std::filesystem::path> roots;
  std::set<std::string> allowlist;
  std::set<std::string> trusted_plugins;
  std::set<std::string> granted_capabilities;
  bool hardened = false;
  std::vector<std::filesystem::path> explicit_manifests;
  std::string framework_version = "0.0.0";
  std::size_t max_manifests = kMaxReplAdapterPluginManifests;
};

struct ReplAdapterDiagnostic {
  std::string code;
  std::string message;
  std::filesystem::path path;
};

struct ReplAdapterDiscoveryReport {
  std::vector<std::string> loaded_plugins;
  std::vector<std::string> loaded_adapters;
  std::vector<ReplAdapterDiagnostic> diagnostics;
  std::size_t discovered_manifests = 0;
};

class ReplAdapterPluginLoader {
public:
  ReplAdapterPluginLoader(ReplAdapterRegistry &registry,
                          const ReplAdapterPackageCatalog &packages);

  ReplAdapterDiscoveryReport
  discover(const ReplAdapterDiscoveryOptions &options) const;

private:
  ReplAdapterRegistry *registry_;
  const ReplAdapterPackageCatalog *packages_;
};

} // namespace avui::config
