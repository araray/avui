// Controlled optional REPL adapter package tests (AVUI-AGT-022).
#include <gtest/gtest.h>

#include <atomic>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <stdexcept>
#include <string>
#include <system_error>
#include <utility>
#include <vector>

#ifndef _WIN32
#include <sys/stat.h>
#endif

#include <avui/config/repl_adapter_plugins.hpp>
#include <avui/widget/widget.hpp>

namespace avui::config::test {
namespace {

class TempAdapterRoot {
public:
  TempAdapterRoot() {
    static std::atomic<std::uint64_t> counter{0};
    while (true) {
      path_ = std::filesystem::temp_directory_path() /
              ("avui-repl-adapters-" + std::to_string(++counter));
      std::error_code error;
      if (std::filesystem::create_directory(path_, error)) {
        break;
      }
      if (error && error != std::make_error_code(std::errc::file_exists)) {
        throw std::filesystem::filesystem_error(
            "cannot create adapter test directory", path_, error);
      }
    }
#ifndef _WIN32
    if (::chmod(path_.c_str(), 0700) != 0) {
      throw std::runtime_error("cannot secure adapter test directory");
    }
#endif
  }

  ~TempAdapterRoot() {
    std::error_code error;
    std::filesystem::remove_all(path_, error);
  }

  const std::filesystem::path &path() const { return path_; }

  std::filesystem::path
  write_manifest(std::string package = "com.example.repl",
                 std::string publisher = "com.example",
                 std::string framework = ">=0.0.0 <1.0.0",
                 std::set<std::string> capabilities = {},
                 std::string sha256 = {},
                 std::string module = "registered") const {
    const std::filesystem::path directory = path_ / package;
    std::filesystem::create_directories(directory);
#ifndef _WIN32
    if (::chmod(directory.c_str(), 0700) != 0) {
      throw std::runtime_error("cannot secure adapter package directory");
    }
#endif
    nlohmann::json adapters = nlohmann::json::array(
        {{{"name", "example.line"},
          {"kind", "line-editing"},
          {"schema", {{"type", "object"}, {"additionalProperties", false}}}},
         {{"name", "example.complete"},
          {"kind", "completion"},
          {"schema", {{"type", "object"}, {"additionalProperties", false}}}},
         {{"name", "example.history"},
          {"kind", "history-import"},
          {"schema",
           {{"type", "object"},
            {"properties", {{"entry", {{"type", "string"}}}}},
            {"additionalProperties", false}}}},
         {{"name", "example.events"},
          {"kind", "event-stream"},
          {"schema", {{"type", "object"}, {"additionalProperties", false}}}}});
    nlohmann::json manifest = {
        {"schema", kReplAdapterPluginSchema},
        {"name", package},
        {"version", "1.2.3"},
        {"publisher", publisher},
        {"framework", framework},
        {"module", std::move(module)},
        {"capabilities", capabilities},
        {"adapters", std::move(adapters)},
    };
    if (!sha256.empty()) {
      manifest["sha256"] = std::move(sha256);
    }
    const std::filesystem::path result =
        directory / (package + ".avui-repl-plugin.json");
    std::ofstream stream(result, std::ios::binary | std::ios::trunc);
    stream << manifest.dump();
    stream.close();
    if (!stream.good()) {
      throw std::runtime_error("cannot write adapter manifest");
    }
#ifndef _WIN32
    if (::chmod(result.c_str(), 0600) != 0) {
      throw std::runtime_error("cannot secure adapter manifest");
    }
#endif
    return result;
  }

private:
  std::filesystem::path path_;
};

ReplAdapterPackageRegistration
package_registration(bool complete = true,
                     std::set<std::string> capabilities = {},
                     std::string hash = {}) {
  return ReplAdapterPackageRegistration{
      "com.example.repl",
      "com.example",
      "1.2.3",
      std::move(capabilities),
      std::move(hash),
      [complete](ReplAdapterPluginRegistrar &registrar) {
        registrar.add("example.line", [](const nlohmann::json &) {
          return ReplAdapterValue{ReplLineEditingBridge{
              [](widgets::AgentComposer &) { return true; }}};
        });
        registrar.add("example.complete", [](const nlohmann::json &) {
          return ReplAdapterValue{
              ReplCompletionAdapter{[](const widgets::AgentCompletionRequest &,
                                       widgets::AgentCompletionRegistry::Sink) {
                return widgets::AgentCompletionRegistry::Cancel{};
              }}};
        });
        registrar.add("example.history", [](const nlohmann::json &config) {
          const std::string entry =
              config.value("entry", std::string("from-plugin"));
          return ReplAdapterValue{ReplHistoryImportAdapter{
              [entry] { return std::vector<std::string>{entry}; }}};
        });
        if (complete) {
          registrar.add("example.events", [](const nlohmann::json &) {
            return ReplAdapterValue{
                ReplEventStreamAdapter{[](const nlohmann::json &) {}}};
          });
        }
      }};
}

ReplAdapterDiscoveryOptions options(const TempAdapterRoot &root) {
  ReplAdapterDiscoveryOptions result;
  result.roots = {root.path()};
  result.allowlist = {"com.example.repl"};
  result.trusted_plugins = {"com.example"};
  result.granted_capabilities = {"plugins.load"};
  return result;
}

WidgetConfig widget_config(std::string id) {
  WidgetConfig result;
  result.id = std::move(id);
  return result;
}

TEST(ReplAdapterPlugins, DiscoversAllKindsAndBridgesCompletionAndHistory) {
  TempAdapterRoot root;
  const auto manifest = root.write_manifest();
  ReplAdapterPackageCatalog packages;
  const auto package = packages.add(package_registration());
  ASSERT_TRUE(package.ok) << package.diagnostic;
  ReplAdapterRegistry registry;

  const ReplAdapterDiscoveryReport report =
      ReplAdapterPluginLoader(registry, packages).discover(options(root));
  EXPECT_EQ(report.discovered_manifests, 1u);
  EXPECT_TRUE(report.diagnostics.empty());
  EXPECT_EQ(report.loaded_plugins,
            (std::vector<std::string>{"com.example.repl"}));
  EXPECT_EQ(report.loaded_adapters,
            (std::vector<std::string>{"example.line", "example.complete",
                                      "example.history", "example.events"}));
  EXPECT_EQ(registry.size(), 4u);
  ASSERT_NE(registry.lookup("example.line"), nullptr);
  EXPECT_EQ(registry.lookup("example.line")->descriptor.kind,
            ReplAdapterKind::LineEditing);

  widgets::AgentCompletionRegistry completions;
  EXPECT_NO_THROW(registry.install_completion(
      "example.complete", nlohmann::json::object(), completions));
  EXPECT_NE(completions.lookup("example.complete"), nullptr);

  widgets::AgentComposer composer(widget_config("composer"));
  std::vector<std::string> diagnostics;
  EXPECT_EQ(registry.import_history("example.history",
                                    {{"entry", "safe history"}}, composer,
                                    [&diagnostics](std::string value) {
                                      diagnostics.push_back(std::move(value));
                                    }),
            1u);
  ASSERT_EQ(composer.history().size(), 1u);
  EXPECT_EQ(composer.history().front(), "safe history");
  EXPECT_TRUE(diagnostics.empty());

  std::filesystem::remove(manifest);
  EXPECT_TRUE(std::holds_alternative<ReplEventStreamAdapter>(
      registry.create("example.events", nlohmann::json::object())));
}

TEST(ReplAdapterPlugins, HardenedModeLoadsOnlyExplicitManifest) {
  TempAdapterRoot root;
  const auto manifest = root.write_manifest();
  ReplAdapterPackageCatalog packages;
  ASSERT_TRUE(packages.add(package_registration()).ok);
  ReplAdapterRegistry registry;
  ReplAdapterPluginLoader loader(registry, packages);

  ReplAdapterDiscoveryOptions selected = options(root);
  selected.hardened = true;
  auto report = loader.discover(selected);
  EXPECT_EQ(report.discovered_manifests, 0u);
  EXPECT_EQ(registry.size(), 0u);

  selected.explicit_manifests = {manifest};
  report = loader.discover(selected);
  EXPECT_TRUE(report.diagnostics.empty());
  EXPECT_EQ(report.loaded_plugins.size(), 1u);
  EXPECT_EQ(registry.size(), 4u);
}

TEST(ReplAdapterPlugins, LoadsExactRootNativeModuleAndRetainsItsCallbacks) {
  TempAdapterRoot root;
  const std::filesystem::path source = AVUI_REPL_ADAPTER_TEST_PLUGIN;
  const std::filesystem::path package_dir = root.path() / "com.example.repl";
  const auto manifest =
      root.write_manifest("com.example.repl", "com.example", ">=0.0.0 <1.0.0",
                          {}, {}, source.filename().string());
  const std::filesystem::path module = package_dir / source.filename();
  std::error_code error;
  ASSERT_TRUE(std::filesystem::copy_file(
      source, module, std::filesystem::copy_options::overwrite_existing, error))
      << error.message();
#ifndef _WIN32
  ASSERT_EQ(::chmod(module.c_str(), 0500), 0);
#endif
  ReplAdapterPackageCatalog packages;
  ReplAdapterRegistry registry;
  ReplAdapterDiscoveryOptions selected = options(root);
  selected.hardened = true;
  selected.explicit_manifests = {manifest};
  const auto report =
      ReplAdapterPluginLoader(registry, packages).discover(selected);
  ASSERT_TRUE(report.diagnostics.empty())
      << (report.diagnostics.empty() ? "" : report.diagnostics.front().message);
  EXPECT_EQ(report.loaded_plugins,
            (std::vector<std::string>{"com.example.repl"}));
  EXPECT_EQ(registry.size(), 4u);

  // The temporary loader is gone. Registry-produced functions retain the
  // module independently and remain callable.
  widgets::AgentComposer composer(widget_config("composer"));
  std::vector<std::string> diagnostics;
  EXPECT_EQ(registry.import_history(
                "example.history", {{"entry", "from dynamic module"}}, composer,
                [&diagnostics](std::string value) {
                  diagnostics.push_back(std::move(value));
                }),
            1u);
  ASSERT_EQ(composer.history().size(), 1u);
  EXPECT_EQ(composer.history().front(), "from dynamic module");
  EXPECT_TRUE(diagnostics.empty());

  auto completion = std::get<ReplCompletionAdapter>(
      registry.create("example.complete", nlohmann::json::object()));
  auto cancel = completion(widgets::AgentCompletionRequest{},
                           [](widgets::AgentCompletionResult) {});
  completion = {};
  for (const std::string &name : registry.names()) {
    EXPECT_TRUE(registry.remove(name));
  }
  ASSERT_TRUE(cancel);
  EXPECT_NO_THROW(cancel());
}

TEST(ReplAdapterPlugins, AuthorizationAndLoadFailuresAreTransactional) {
  TempAdapterRoot root;
  root.write_manifest("com.example.repl", "com.example", ">=0.0.0 <1.0.0",
                      {"network.http"});
  ReplAdapterPackageCatalog packages;
  ASSERT_TRUE(packages.add(package_registration(true, {"network.http"})).ok);
  ReplAdapterRegistry registry;
  ReplAdapterPluginLoader loader(registry, packages);

  ReplAdapterDiscoveryOptions selected = options(root);
  auto report = loader.discover(selected);
  ASSERT_EQ(report.diagnostics.size(), 1u);
  EXPECT_NE(report.diagnostics.front().message.find("network.http"),
            std::string::npos);
  EXPECT_EQ(registry.size(), 0u);

  selected.granted_capabilities.insert("network.http");
  selected.trusted_plugins.clear();
  report = loader.discover(selected);
  ASSERT_EQ(report.diagnostics.size(), 1u);
  EXPECT_NE(report.diagnostics.front().message.find("trust decision"),
            std::string::npos);
  EXPECT_EQ(registry.size(), 0u);

  selected.trusted_plugins.insert("com.example");
  selected.declared_capabilities["com.example.repl"] = {"network.http"};
  ReplAdapterPackageCatalog incomplete_packages;
  ASSERT_TRUE(
      incomplete_packages.add(package_registration(false, {"network.http"}))
          .ok);
  report =
      ReplAdapterPluginLoader(registry, incomplete_packages).discover(selected);
  ASSERT_EQ(report.diagnostics.size(), 1u);
  EXPECT_NE(report.diagnostics.front().message.find("omitted"),
            std::string::npos);
  EXPECT_EQ(registry.size(), 0u);
}

TEST(ReplAdapterPlugins, AllowlistVersionAndHashMetadataFailClosed) {
  {
    TempAdapterRoot root;
    root.write_manifest();
    ReplAdapterPackageCatalog packages;
    ASSERT_TRUE(packages.add(package_registration()).ok);
    ReplAdapterRegistry registry;
    ReplAdapterDiscoveryOptions selected = options(root);
    selected.allowlist.clear();
    const auto report =
        ReplAdapterPluginLoader(registry, packages).discover(selected);
    ASSERT_EQ(report.diagnostics.size(), 1u);
    EXPECT_NE(report.diagnostics.front().message.find("allowlist"),
              std::string::npos);
    EXPECT_EQ(registry.size(), 0u);
  }
  {
    TempAdapterRoot root;
    root.write_manifest("com.example.repl", "com.example", ">=2.0.0");
    ReplAdapterPackageCatalog packages;
    ASSERT_TRUE(packages.add(package_registration()).ok);
    ReplAdapterRegistry registry;
    const auto report =
        ReplAdapterPluginLoader(registry, packages).discover(options(root));
    ASSERT_EQ(report.diagnostics.size(), 1u);
    EXPECT_NE(report.diagnostics.front().message.find("excludes"),
              std::string::npos);
    EXPECT_EQ(registry.size(), 0u);
  }
  {
    TempAdapterRoot root;
    root.write_manifest("com.example.repl", "com.example", ">=0.0.0 <1.0.0", {},
                        std::string(64, 'b'));
    ReplAdapterPackageCatalog packages;
    ASSERT_TRUE(
        packages.add(package_registration(true, {}, std::string(64, 'a'))).ok);
    ReplAdapterRegistry registry;
    const auto report =
        ReplAdapterPluginLoader(registry, packages).discover(options(root));
    ASSERT_EQ(report.diagnostics.size(), 1u);
    EXPECT_NE(report.diagnostics.front().message.find("SHA-256"),
              std::string::npos);
    EXPECT_EQ(registry.size(), 0u);
  }
}

TEST(ReplAdapterPlugins, RegistryValidatesSchemaAndFailsSoftOnHistoryError) {
  ReplAdapterRegistry registry;
  ReplAdapterDescriptor descriptor{
      "local.events",
      ReplAdapterKind::EventStream,
      {{"type", "object"},
       {"properties", {{"limit", {{"type", "integer"}, {"minimum", 1}}}}},
       {"required", nlohmann::json::array({"limit"})},
       {"additionalProperties", false}},
      "1.0.0",
      {},
      {"local.one", "local", "memory://one", ""},
      "^0.0.0"};
  ReplAdapterRegistration registration{
      descriptor, [](const nlohmann::json &) {
        return ReplAdapterValue{
            ReplEventStreamAdapter{[](const nlohmann::json &) {}}};
      }};
  ASSERT_TRUE(registry.add(registration).ok);
  const auto duplicate = registry.add(registration);
  EXPECT_FALSE(duplicate.ok);
  EXPECT_NE(duplicate.diagnostic.find("local.one"), std::string::npos);
  EXPECT_NE(
      registry.add(std::move(registration), true).diagnostic.find("override"),
      std::string::npos);
  EXPECT_THROW(registry.create("local.events", nlohmann::json::object()),
               std::invalid_argument);
  EXPECT_NO_THROW(registry.create("local.events", {{"limit", 2}}));

  ReplAdapterDescriptor history_descriptor{
      "local.history",
      ReplAdapterKind::HistoryImport,
      {{"type", "object"}},
      "1.0.0",
      {},
      {"local.one", "local", "memory://one", ""},
      "*"};
  ASSERT_TRUE(registry
                  .add({std::move(history_descriptor),
                        [](const nlohmann::json &) {
                          return ReplAdapterValue{ReplHistoryImportAdapter{
                              []() -> std::vector<std::string> {
                                throw std::runtime_error("history unavailable");
                              }}};
                        }})
                  .ok);
  widgets::AgentComposer composer(widget_config("composer"));
  std::vector<std::string> diagnostics;
  EXPECT_EQ(registry.import_history("local.history", nlohmann::json::object(),
                                    composer,
                                    [&diagnostics](std::string value) {
                                      diagnostics.push_back(std::move(value));
                                    }),
            0u);
  EXPECT_EQ(diagnostics, (std::vector<std::string>{
                             "agent-adapter.history: history unavailable"}));
  EXPECT_TRUE(composer.insert("editing still works"));
  EXPECT_EQ(composer.value(), "editing still works");
}

#ifndef _WIN32
TEST(ReplAdapterPlugins, GroupOrWorldWritableRootIsRejected) {
  TempAdapterRoot root;
  root.write_manifest();
  ASSERT_EQ(::chmod(root.path().c_str(), 0777), 0);
  ReplAdapterPackageCatalog packages;
  ASSERT_TRUE(packages.add(package_registration()).ok);
  ReplAdapterRegistry registry;
  const auto report =
      ReplAdapterPluginLoader(registry, packages).discover(options(root));
  ASSERT_EQ(report.diagnostics.size(), 1u);
  EXPECT_EQ(report.diagnostics.front().code, "agent-adapter.root");
  EXPECT_NE(report.diagnostics.front().message.find("world-writable"),
            std::string::npos);
  EXPECT_EQ(report.discovered_manifests, 0u);
  EXPECT_EQ(registry.size(), 0u);
}
#endif

} // namespace
} // namespace avui::config::test
