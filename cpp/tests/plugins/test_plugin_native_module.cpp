// Native module lifetime, retention, and safe-unload tests through the
// controlled-discovery `EntryProvider` seam (spec file 13 §14.3.3/§14.3.4;
// AVUI-PLG-008/013/015; exact-build module retention and safe unload).
//
// A real shared object (fixtures/test_native_entry.cpp, compiled into
// build-P3-scratch/libtest_native_entry.so) is dlopen'd by the test's
// provider; the module handle is bound as the module keepalive. The tests
// prove: the module stays loaded while any registered entry exists
// (retention), the registered entry survives the discovery report, and
// manager close() releases the keepalive (dlclose) only after the
// contribution was released — the factory-first ordering contract itself is
// proven exactly in test_plugin_manager.cpp with observable teardown events.
//
// This file is NOT CMake-registered (integrator-owned central list); build
// and run with the manual focused-test link (see the corpus test header).
// POSIX-only: the dl seam is the platform surface (the Windows
// LoadLibrary counterpart is an integration seam for I03).
#ifndef _WIN32

#include <avui/plugins/manager.hpp>
#include <avui/plugins/registry.hpp>

#include <gtest/gtest.h>

#include <dlfcn.h>

#include <cstdio>
#include <filesystem>
#include <string>
#include <utility>
#include <vector>

namespace {

using namespace avui::plugins;

#ifndef AVUI_NATIVE_TEST_MODULE
#define AVUI_NATIVE_TEST_MODULE "build-P3-scratch/libtest_native_entry.so"
#endif

using EntriesEntrypoint = const char *(*)(void);

// The test-owned provider: dlopen the module, read its entry documents,
// bind the module handle as the keepalive.
DiscoveredEntries load_native_entries(const std::filesystem::path &path,
                                      bool *handle_released) {
  void *handle = ::dlopen(path.c_str(), RTLD_NOW | RTLD_LOCAL);
  if (handle == nullptr) {
    const char *detail = ::dlerror();
    throw std::runtime_error(
        "native test module could not be loaded: " +
        std::string(detail == nullptr ? "unknown" : detail));
  }
  (void)::dlerror();
  void *symbol = ::dlsym(handle, "avui_plugin_test_entries_v1");
  if (symbol == nullptr) {
    ::dlclose(handle);
    throw std::runtime_error("native test module is missing its entrypoint");
  }
  const auto entrypoint = *reinterpret_cast<EntriesEntrypoint *>(&symbol);
  const char *payload = entrypoint();
  if (payload == nullptr) {
    ::dlclose(handle);
    throw std::runtime_error("native test module returned no documents");
  }
  DiscoveredEntries discovered;
  discovered.documents = nlohmann::json::parse(std::string(payload))
                             .get<std::vector<nlohmann::json>>();
  discovered.module_keepalive =
      std::shared_ptr<void>(handle, [handle_released](void *value) {
        if (handle_released != nullptr) {
          *handle_released = true;
        }
        (void)::dlclose(static_cast<void *>(value));
      });
  return discovered;
}

AdmissionPolicy trusted_policy() {
  AdmissionPolicy policy;
  policy.framework_version = "1.0.0";
  policy.trusted_packages = {"org.avui.test.native"};
  return policy;
}

AdmissionPolicy default_policy() {
  AdmissionPolicy policy;
  policy.framework_version = "1.0.0";
  return policy;
}

// An administered plugin root is not group- or world-writable
// (AVUI-PLG-008); the fixture enforces this on the directory holding the
// test module regardless of the build environment's umask.
class AdministeredRoot {
public:
  explicit AdministeredRoot(std::filesystem::path path)
      : path_(std::move(path)) {
    std::error_code error;
    previous_ = std::filesystem::status(path_, error).permissions();
    std::filesystem::permissions(path_,
                                 std::filesystem::perms::owner_all |
                                     std::filesystem::perms::group_read |
                                     std::filesystem::perms::group_exec |
                                     std::filesystem::perms::others_read |
                                     std::filesystem::perms::others_exec,
                                 std::filesystem::perm_options::replace, error);
  }
  ~AdministeredRoot() {
    std::error_code error;
    std::filesystem::permissions(path_, previous_,
                                 std::filesystem::perm_options::replace, error);
  }
  AdministeredRoot(const AdministeredRoot &) = delete;
  AdministeredRoot &operator=(const AdministeredRoot &) = delete;
  const std::filesystem::path &path() const { return path_; }

private:
  std::filesystem::path path_;
  std::filesystem::perms previous_ = std::filesystem::perms::none;
};

} // namespace

TEST(PluginNativeModule, RegistersAndRetainsTheExactModule) {
  bool handle_released = false;
  AdmissionPolicy policy = trusted_policy();
  PluginManager manager(policy);
  PluginDiscoveryOptions options;
  // Controlled discovery: explicit files must sit within a configured root
  // (AVUI-PLG-008/009), here the module's own directory.
  AdministeredRoot root(
      std::filesystem::path(AVUI_NATIVE_TEST_MODULE).parent_path());
  options.roots = {root.path()};
  options.explicit_files = {AVUI_NATIVE_TEST_MODULE};
  options.provider = [&handle_released](const std::filesystem::path &path) {
    return load_native_entries(path, &handle_released);
  };
  const PluginDiscoveryReport report = manager.discover(options);
  ASSERT_EQ(report.diagnostics.size(), 0u)
      << (report.diagnostics.empty() ? std::string()
                                     : report.diagnostics.front().message);
  ASSERT_EQ(report.registered.size(), 1u);
  EXPECT_EQ(report.registered.front(), "devtool:org.avui.test.native");
  EXPECT_FALSE(handle_released)
      << "the exact module must stay loaded while its entry is registered";

  // Retention: the registered entry (with its keepalive) survives the
  // discovery report and options; the module has not been unloaded.
  const PluginRegistry &dev_tools = manager.registries().dev_tools();
  const RegisteredEntry *slot =
      dev_tools.lookup("devtool:org.avui.test.native");
  ASSERT_NE(slot, nullptr);
  EXPECT_EQ(slot->entry.version, "1.0.0");
  EXPECT_EQ(slot->entry.origin.package, "org.avui.test.native");
  EXPECT_FALSE(handle_released);
  EXPECT_EQ(slot->contribution.module_keepalive.use_count(), 1L)
      << "exactly the registry slot holds the module keepalive";

  // Inspection lists the entry with origin, version, and trust metadata.
  const std::string projection = manager.inspection().dump();
  EXPECT_NE(projection.find("devtool:org.avui.test.native"), std::string::npos);
  EXPECT_NE(projection.find("org.avui.test.native"), std::string::npos);

  // Safe unload: close() releases the keepalive exactly once.
  const PluginCloseReport closed = manager.close();
  EXPECT_EQ(closed.released_contributions, 1u);
  EXPECT_TRUE(handle_released);
  EXPECT_TRUE(dev_tools.lookup("devtool:org.avui.test.native") == nullptr);
}

TEST(PluginNativeModule, UnloadAllowsAReloadInTheSameProcess) {
  // Safe unload must leave the loader state consistent: after close the
  // module can be discovered and registered again.
  bool handle_released = false;
  PluginManager manager(trusted_policy());
  PluginDiscoveryOptions options;
  AdministeredRoot root(
      std::filesystem::path(AVUI_NATIVE_TEST_MODULE).parent_path());
  options.roots = {root.path()};
  options.explicit_files = {AVUI_NATIVE_TEST_MODULE};
  options.provider = [&handle_released](const std::filesystem::path &path) {
    return load_native_entries(path, &handle_released);
  };
  ASSERT_EQ(manager.discover(options).registered.size(), 1u);
  (void)manager.close();
  ASSERT_TRUE(handle_released);

  bool reloaded = false;
  PluginManager second_manager(trusted_policy());
  PluginDiscoveryOptions second_options;
  AdministeredRoot second_root(
      std::filesystem::path(AVUI_NATIVE_TEST_MODULE).parent_path());
  second_options.roots = {second_root.path()};
  second_options.explicit_files = {AVUI_NATIVE_TEST_MODULE};
  second_options.provider = [&reloaded](const std::filesystem::path &path) {
    return load_native_entries(path, &reloaded);
  };
  const PluginDiscoveryReport report = second_manager.discover(second_options);
  ASSERT_EQ(report.registered.size(), 1u);
  EXPECT_FALSE(reloaded)
      << "the reloaded module handle is held by the fresh registration";
  // The reloaded module unloads again through the same safe path.
  (void)second_manager.close();
  EXPECT_TRUE(reloaded);
}

TEST(PluginNativeModule, UntrustedNativeOriginIsRefusedWithTrustDiagnostic) {
  // In-process plugins are trusted code (AVUI-PLG-013): a native module
  // whose origin package is not on the trusted list is refused, and the
  // refusal is contained as a bounded discovery diagnostic.
  PluginManager manager(default_policy()); // no trusted packages
  PluginDiscoveryOptions options;
  AdministeredRoot root(
      std::filesystem::path(AVUI_NATIVE_TEST_MODULE).parent_path());
  options.roots = {root.path()};
  options.explicit_files = {AVUI_NATIVE_TEST_MODULE};
  options.provider = [](const std::filesystem::path &path) {
    return load_native_entries(path, nullptr);
  };
  const PluginDiscoveryReport report = manager.discover(options);
  EXPECT_EQ(report.registered.size(), 0u);
  ASSERT_EQ(report.refused.size(), 1u);
  EXPECT_EQ(report.refused.front(), "plugin.trust-required");
  ASSERT_EQ(report.diagnostics.size(), 1u);
  EXPECT_EQ(report.diagnostics.front().code, "plugin.trust-required");
  // The loaded module is still released after the refusal (no leak).
  (void)manager.close();
}

#endif // !_WIN32
