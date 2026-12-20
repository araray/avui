// Shared REPL-adapter plugin discovery (Table 8.10, AVUI-CFG-026) —
// `load_repl_adapter_plugins` factored verbatim out of the `avui run` entry
// (apps/avui_run.cpp) so the standalone record adapter
// (src/cli/recording_adapter.cpp) runs byte-identical discovery: the
// document's `plugins` declarations build the allowlist (declaration paths
// resolve against the source location, falling back to the configuration's
// parent), `--plugin-path` roots and `--hardened-plugins` feed the
// discovery posture, the trusted stance alone grants the
// trusted-capability set, and every diagnostic reaches stderr through the
// canonical catalog sentences (cli.run.adapter_declared_twice,
// cli.run.adapter_disabled, cli.run.adapter_not_loaded,
// cli.run.adapter_completion_failed) exactly as the run entry prints them.
// Completion-kind adapters install into the caller's registry.
//
// This header lives beside cli_l10n.hpp (not under include/avui) because
// the diagnostics localize through the CLI l10n seam; both consumers —
// the run entry and the record adapter — build with the apps directory on
// their include path.
#ifndef AVUI_APPS_CLI_RUN_PLUGINS_HPP
#define AVUI_APPS_CLI_RUN_PLUGINS_HPP

#include <algorithm>
#include <filesystem>
#include <iostream>
#include <set>
#include <string>
#include <system_error>
#include <vector>

#include <nlohmann/json.hpp>

#include "cli/cli_l10n.hpp"

#include <avui/cli/run_overrides.hpp>
#include <avui/config/repl_adapter_plugins.hpp>
#include <avui/config/source.hpp>

namespace avui::cli {

using l10n::translate;
using avui::i18n::Argument;

inline bool has_repl_manifest_suffix(const std::filesystem::path &path) {
  const std::string name = path.filename().string();
  return name.size() >= avui::config::kReplAdapterPluginSuffix.size() &&
         name.compare(name.size() -
                          avui::config::kReplAdapterPluginSuffix.size(),
                      avui::config::kReplAdapterPluginSuffix.size(),
                      avui::config::kReplAdapterPluginSuffix) == 0;
}

inline std::filesystem::path
resolve_repl_plugin_path(const std::filesystem::path &config_path,
                         const avui::config::SourceDocument &document,
                         std::size_t index, const std::string &spelling) {
  std::filesystem::path selected(spelling);
  if (selected.is_absolute()) {
    return selected;
  }
  const std::string source =
      document.location_for("/plugins/" + std::to_string(index) + "/path").file;
  std::filesystem::path base = config_path.parent_path();
  if (!source.empty() && source.front() != '<') {
    base = std::filesystem::path(source).parent_path();
  }
  return base / selected;
}

inline void load_repl_adapter_plugins(
    const std::vector<std::filesystem::path> &plugin_paths,
    bool hardened_plugins, const std::filesystem::path &config_path,
    const avui::config::SourceDocument &document,
    avui::config::TrustStance trust,
    avui::config::ReplAdapterRegistry &registry,
    avui::widgets::AgentCompletionRegistry &completions) {
  const auto declarations = document.value.find("plugins");
  if (declarations == document.value.end() || !declarations->is_array() ||
      declarations->empty()) {
    return;
  }

  avui::config::ReplAdapterDiscoveryOptions discovery;
  discovery.roots = plugin_paths;
  discovery.hardened = hardened_plugins;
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
    if (trust == avui::config::TrustStance::Trusted) {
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
    const std::filesystem::path resolved = resolve_repl_plugin_path(
        config_path, document, index, path->get<std::string>());
    std::error_code error;
    const bool regular = std::filesystem::is_regular_file(resolved, error);
    if (has_repl_manifest_suffix(resolved) || (!error && regular)) {
      discovery.explicit_manifests.push_back(resolved);
      discovery.roots.push_back(resolved.parent_path());
    } else {
      discovery.roots.push_back(resolved);
    }
  }
  if (trust == avui::config::TrustStance::Trusted) {
    discovery.granted_capabilities =
        avui::cli::trusted_capabilities();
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

} // namespace avui::cli

#endif // AVUI_APPS_CLI_RUN_PLUGINS_HPP
