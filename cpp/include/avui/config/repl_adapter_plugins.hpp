// Controlled optional REPL adapter packages (AVUI-AGT-022).
#pragma once

#include <cstddef>
#include <filesystem>
#include <functional>
#include <map>
#include <memory>
#include <optional>
#include <set>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>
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
  // Dynamic packages keep their exact module alive through every produced
  // adapter callback. This member precedes the factory so the factory's
  // type-erased callable is destroyed before the native module is unloaded.
  std::shared_ptr<void> module_keepalive = nullptr;
  ReplAdapterFactory factory;

  ReplAdapterRegistration() = default;
  ReplAdapterRegistration(ReplAdapterDescriptor selected_descriptor,
                          ReplAdapterFactory selected_factory,
                          std::shared_ptr<void> selected_keepalive = nullptr)
      : descriptor(std::move(selected_descriptor)),
        module_keepalive(std::move(selected_keepalive)),
        factory(std::move(selected_factory)) {}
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
  explicit ReplAdapterPluginRegistrar(std::set<std::string> expected)
      : expected_(std::move(expected)) {}
  void add(std::string name, ReplAdapterFactory factory) {
    if (expected_.count(name) == 0) {
      throw std::invalid_argument(
          "plugin attempted undeclared adapter registration '" + name + "'");
    }
    if (!factory) {
      throw std::invalid_argument("plugin adapter factory is empty");
    }
    if (!factories_.emplace(std::move(name), std::move(factory)).second) {
      throw std::invalid_argument("plugin registered an adapter twice");
    }
  }
  const std::map<std::string, ReplAdapterFactory, std::less<>> &
  factories() const noexcept {
    return factories_;
  }

private:
  std::set<std::string> expected_;
  std::map<std::string, ReplAdapterFactory, std::less<>> factories_;
};

// Exact-version in-process entrypoint for native adapter modules. This is an
// internal plugin ABI tied to the matching AVUI C++ build and framework range;
// it is not the separately planned stable language-neutral AVUI C ABI.
using NativeReplAdapterPluginEntrypoint =
    void (*)(ReplAdapterPluginRegistrar &registrar);
inline constexpr std::string_view kNativeReplAdapterPluginEntrypoint =
    "avui_repl_adapter_plugin_v1";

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
  std::map<std::string, std::string, std::less<>> selected_versions;
  std::map<std::string, std::set<std::string>, std::less<>>
      declared_capabilities;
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
