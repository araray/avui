// Native plugin manager unit tests: admission, trust, discovery, lifecycle
// state, bounded ownership, reentrant registration, and safe teardown
// (spec file 13 §14.3.2–§14.3.4; AVUI-PLG-004…015; ADR-0006 D1/D7).
//
// This file is NOT CMake-registered (integrator-owned central list); it is
// built and run with the manual focused-test link (see the corpus test
// header).
#include <avui/plugins/manager.hpp>
#include <avui/plugins/registry.hpp>
#include <avui/plugins/semver.hpp>

#include <gtest/gtest.h>


#include "../portable_env.hpp"

#include <atomic>
#include <filesystem>
#include <fstream>
#include <memory>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

namespace {

using namespace avui::plugins;

nlohmann::json entry_document(const std::string &name, const char *kind,
                              const std::string &version = "1.0.0",
                              const char *framework = ">=1.0.0 <2.0.0") {
  nlohmann::json document = nlohmann::json::object();
  document["schema"] = "avui.registry-entry/v1";
  document["kind"] = kind;
  document["name"] = name;
  document["version"] = version;
  document["framework"] = framework;
  document["capabilities"] = nlohmann::json::array();
  document["origin"] = {{"package", "org.example.test"},
                        {"publisher", "Example Test Works"},
                        {"path", "/opt/example/plugins"}};
  document["configSchema"] = "avui:empty";
  document["factoryStatus"] = "in-process";
  document["apiStability"] = "stable";
  document["trustIsolation"] = "in-process-trusted";
  document["priority"] = 0;
  document["summary"] = "Test entry.";
  document["status"] = "active";
  return document;
}

AdmissionPolicy default_policy() {
  AdmissionPolicy policy;
  policy.framework_version = "1.0.0";
  return policy;
}

// Observable module keepalive: the release event fires exactly when the
// last contribution reference drops (safe-unload observability).
struct TrackedModule {
  std::vector<std::string> *events = nullptr;
  std::string label;
  ~TrackedModule() {
    if (events != nullptr) {
      events->push_back("module-released:" + label);
    }
  }
};

// Observable factory cell: the destroy event must fire before the module
// release event (factory-first teardown order).
struct FactoryCell {
  std::vector<std::string> *events = nullptr;
  std::string label;
  ~FactoryCell() {
    if (events != nullptr) {
      events->push_back("factory-destroyed:" + label);
    }
  }
};

std::shared_ptr<void> tracked_keepalive(std::vector<std::string> &events,
                                        std::string label) {
  auto module = std::make_shared<TrackedModule>();
  module->events = &events;
  module->label = std::move(label);
  return std::shared_ptr<void>(module.get(), [module](void *) {});
}

class TempRoot {
public:
  TempRoot() {
    const auto base = std::filesystem::temp_directory_path() /
                      ("avui-plugins-test-" + std::to_string(avui_test::current_process_id()));
    root_ = base / std::to_string(counter_++);
    std::filesystem::create_directories(root_);
    // An administered plugin root is owner-writable only (AVUI-PLG-008);
    // the fixture enforces this regardless of the environment umask.
    std::error_code permission_error;
    std::filesystem::permissions(
        root_,
        std::filesystem::perms::owner_all | std::filesystem::perms::group_read |
            std::filesystem::perms::others_exec,
        std::filesystem::perm_options::replace, permission_error);
  }
  ~TempRoot() {
    std::error_code error;
    std::filesystem::permissions(root_, std::filesystem::perms::owner_all,
                                 std::filesystem::perm_options::replace, error);
    std::filesystem::remove_all(root_, error);
  }
  TempRoot(const TempRoot &) = delete;
  TempRoot &operator=(const TempRoot &) = delete;
  const std::filesystem::path &path() const { return root_; }

private:
  static std::atomic<int> counter_;
  std::filesystem::path root_;
};

std::atomic<int> TempRoot::counter_{0};

void write_file(const std::filesystem::path &path,
                const nlohmann::json &document) {
  std::filesystem::create_directories(path.parent_path());
  std::ofstream stream(path, std::ios::binary);
  stream << document.dump() << "\n";
}

} // namespace

TEST(PluginSemver, EvaluatesTheFrozenRangeGrammar) {
  EXPECT_TRUE(framework_version_satisfies("1.2.0", ">=1.0.0 <2.0.0"));
  EXPECT_FALSE(framework_version_satisfies("2.0.0", ">=1.0.0 <2.0.0"));
  EXPECT_TRUE(framework_version_satisfies("1.2.9", "^1.2.0"));
  EXPECT_FALSE(framework_version_satisfies("2.0.0", "^1.2.0"));
  EXPECT_TRUE(framework_version_satisfies("1.2.9", "~1.2"));
  EXPECT_FALSE(framework_version_satisfies("1.3.0", "~1.2"));
  EXPECT_TRUE(framework_version_satisfies("2.1.0", "~1.2 || >=2.0.0 <2.4.0"));
  EXPECT_TRUE(framework_version_satisfies("1.5.0", "1.5.x"));
  EXPECT_TRUE(framework_version_satisfies("1.0.0", "*"));
  EXPECT_FALSE(framework_version_satisfies("1.0.0-alpha", ">=1.0.0"));
  EXPECT_TRUE(framework_version_satisfies("1.0.0-alpha", ">=1.0.0-alpha"));
  EXPECT_FALSE(framework_version_satisfies("1.0.0", "latest"));
  EXPECT_FALSE(framework_version_satisfies("1.0.0", ">="));
  EXPECT_FALSE(framework_version_satisfies("1.0.0", "^1.2.0 ||"));
  EXPECT_TRUE(framework_range_valid(">=1.0.0 <2.0.0"));
  EXPECT_FALSE(framework_range_valid(""));
  EXPECT_FALSE(framework_range_valid("^1.2.0 ||"));
  EXPECT_FALSE(framework_range_valid("latest"));
}

TEST(PluginManager, AcceptsAValidDocumentForEveryTypedView) {
  PluginManager manager(default_policy());
  const std::pair<const char *, const char *> kinds[] = {
      {"widgets", "widget"},         {"providers", "provider"},
      {"commands", "command"},       {"transforms", "transform"},
      {"themes", "theme"},           {"backends", "backend"},
      {"serializers", "serializer"}, {"config-extensions", "config-extension"},
      {"dev-tools", "devtool"}};
  int index = 0;
  for (const auto &kind : kinds) {
    const std::string name =
        std::string(kind.second) + ":com.example.entry" + std::to_string(index);
    const RegistrationOutcome outcome =
        manager.register_document(entry_document(name, kind.first));
    ASSERT_TRUE(outcome.ok) << kind.first << ": " << outcome.diagnostic;
    ++index;
  }
  EXPECT_EQ(manager.registries().size(), 9u);
  // Deterministic inspection: two projections are byte-identical.
  EXPECT_EQ(manager.inspection().dump(), manager.inspection().dump());
}

TEST(PluginManager, RefusesCapabilitiesOutsideTheTrustStance) {
  PluginManager manager(default_policy());
  nlohmann::json document =
      entry_document("provider:com.example.http", "providers");
  document["capabilities"] = nlohmann::json::array({"network.http"});
  const RegistrationOutcome outcome = manager.register_document(document);
  ASSERT_FALSE(outcome.ok);
  EXPECT_EQ(outcome.code, "plugin.capability-denied");
  EXPECT_NE(outcome.diagnostic.find("network.http"), std::string::npos);
  ASSERT_TRUE(outcome.error.has_value());
  // Structured context rides the Error root's context() accessor (the
  // avui.error/v1 record projection is closed without a context member).
  const nlohmann::json &context = outcome.error->context();
  ASSERT_TRUE(context.is_object());
  ASSERT_TRUE(context.contains("missingCapabilities"));
  EXPECT_EQ(context.at("missingCapabilities"),
            nlohmann::json::array({"network.http"}));
  // Atomic: nothing registered, refusal retained and visible.
  EXPECT_EQ(manager.registries().providers().size(), 0u);
  EXPECT_EQ(manager.refused_entries().size(), 1u);
  // Granting the capability admits the registration.
  AdmissionPolicy policy = default_policy();
  policy.granted_capabilities = {"network.http"};
  PluginManager granting_manager(policy);
  EXPECT_TRUE(granting_manager.register_document(document).ok);
}

TEST(PluginManager, RefusesIncompatibleFrameworkRangesNamingAllInputs) {
  PluginManager manager(default_policy());
  const RegistrationOutcome outcome = manager.register_document(entry_document(
      "widget:com.example.old", "widgets", "0.9.0", ">=2.0.0 <3.0.0"));
  ASSERT_FALSE(outcome.ok);
  EXPECT_EQ(outcome.code, "plugin.framework-incompatible");
  EXPECT_NE(outcome.diagnostic.find("widget:com.example.old"),
            std::string::npos);
  EXPECT_NE(outcome.diagnostic.find(">=2.0.0 <3.0.0"), std::string::npos);
  EXPECT_NE(outcome.diagnostic.find("1.0.0"), std::string::npos);
  EXPECT_EQ(manager.registries().widgets().size(), 0u);
}

TEST(PluginManager, RequiresExplicitTrustForDiscoveredRegistrations) {
  PluginManager manager(default_policy());
  const RegistrationOutcome outcome = manager.register_document(
      entry_document("devtool:com.example.pane", "dev-tools"), {}, false);
  ASSERT_FALSE(outcome.ok);
  EXPECT_EQ(outcome.code, "plugin.trust-required");
  EXPECT_EQ(manager.refused_entries().size(), 1u);
  // Adding the origin package to the trusted list is the explicit decision.
  AdmissionPolicy policy = default_policy();
  policy.trusted_packages = {"org.example.test"};
  PluginManager trusting_manager(policy);
  const RegistrationOutcome trusted = trusting_manager.register_document(
      entry_document("devtool:com.example.pane", "dev-tools"), {}, false);
  EXPECT_TRUE(trusted.ok);
  // Revoking the programmatic trust decision refuses in-code registrations.
  AdmissionPolicy untrusting = default_policy();
  untrusting.trust_programmatic_registrations = false;
  PluginManager untrusting_manager(untrusting);
  EXPECT_EQ(untrusting_manager
                .register_document(
                    entry_document("devtool:com.example.x", "dev-tools"))
                .code,
            "plugin.trust-required");
}

TEST(PluginManager, RefusesWithdrawnEntriesWithTheDeprecationRecord) {
  PluginManager manager(default_policy());
  nlohmann::json document =
      entry_document("provider:com.example.dead", "providers");
  document["status"] = "withdrawn";
  document["deprecation"] = {
      {"code", "AVL-PROVIDER-RETIRED"},
      {"migrationNote", "Use provider:http-json instead."},
      {"removalVersion", "2.0.0"}};
  const RegistrationOutcome outcome = manager.register_document(document);
  ASSERT_FALSE(outcome.ok);
  EXPECT_EQ(outcome.code, "plugin.withdrawn");
  EXPECT_NE(outcome.diagnostic.find("Use provider:http-json instead."),
            std::string::npos);
  EXPECT_EQ(manager.registries().providers().size(), 0u);
  // Deprecated entries register and are surfaced with their record.
  nlohmann::json deprecated =
      entry_document("provider:com.example.old", "providers");
  deprecated["status"] = "deprecated";
  deprecated["deprecation"] = {
      {"code", "AVL-PROVIDER-LEGACY"},
      {"migrationNote", "Migrate to the current provider."},
      {"removalVersion", "2.0.0"}};
  EXPECT_TRUE(manager.register_document(deprecated).ok);
  EXPECT_NE(manager.inspection().dump().find("AVL-PROVIDER-LEGACY"),
            std::string::npos);
}

TEST(PluginManager, OverridesEmitTheAuditIntentNamingBothEntries) {
  PluginManager manager(default_policy());
  nlohmann::json first =
      entry_document("theme:com.example.dark", "themes", "1.0.0");
  first["origin"] = {{"package", "org.example.first"},
                     {"publisher", "First Works"},
                     {"path", "/opt/first/plugins"}};
  ASSERT_TRUE(manager.register_document(first).ok);

  nlohmann::json second =
      entry_document("theme:com.example.dark", "themes", "1.1.0");
  second["origin"] = {{"package", "org.example.second"},
                      {"publisher", "Second Works"},
                      {"path", "/opt/second/plugins"}};
  // Without the acknowledgement: duplicate refusal naming both origins.
  const RegistrationOutcome duplicate = manager.register_document(second);
  ASSERT_FALSE(duplicate.ok);
  EXPECT_EQ(duplicate.code, "registry.duplicate");
  EXPECT_NE(duplicate.diagnostic.find("org.example.first@/opt/first/plugins"),
            std::string::npos);
  EXPECT_NE(duplicate.diagnostic.find("org.example.second@/opt/second/plugins"),
            std::string::npos);
  // The registry is unchanged by the refused duplicate.
  ASSERT_NE(manager.registries().themes().lookup("theme:com.example.dark"),
            nullptr);
  EXPECT_EQ(manager.registries()
                .themes()
                .lookup("theme:com.example.dark")
                ->entry.version,
            "1.0.0");

  // With the acknowledgement: override plus retained audit intent.
  second["overrideAcknowledged"] = true;
  const RegistrationOutcome override_result = manager.register_document(second);
  ASSERT_TRUE(override_result.ok);
  EXPECT_EQ(override_result.code, "registry.overridden");
  ASSERT_TRUE(override_result.override.has_value());
  EXPECT_EQ(override_result.override->replaced_version, "1.0.0");
  EXPECT_EQ(override_result.override->replaced_origin,
            "org.example.first@/opt/first/plugins");
  EXPECT_EQ(override_result.override->replacing_version, "1.1.0");
  ASSERT_EQ(manager.override_records().size(), 1u);
  EXPECT_EQ(manager.override_records().front().name, "theme:com.example.dark");
  const std::string projection = manager.inspection().dump();
  EXPECT_NE(projection.find("plugin.registry.override"), std::string::npos);
  EXPECT_NE(projection.find("org.example.first@/opt/first/plugins"),
            std::string::npos);
}

TEST(PluginManager, EnforcesTheBoundedRegistryWithVisibleOverflow) {
  AdmissionPolicy policy = default_policy();
  policy.max_entries_per_registry = 2;
  PluginManager manager(policy);
  EXPECT_TRUE(
      manager
          .register_document(entry_document("widget:com.example.a", "widgets"))
          .ok);
  EXPECT_TRUE(
      manager
          .register_document(entry_document("widget:com.example.b", "widgets"))
          .ok);
  const RegistrationOutcome overflow = manager.register_document(
      entry_document("widget:com.example.c", "widgets"));
  ASSERT_FALSE(overflow.ok);
  EXPECT_EQ(overflow.code, "registry.limit");
  EXPECT_EQ(manager.registries().widgets().size(), 2u);
  EXPECT_EQ(manager.registries().widgets().overflow_refusals(), 1u);
  EXPECT_NE(manager.inspection().dump().find("\"overflowRefusals\":1"),
            std::string::npos);
}

TEST(PluginManager, DetectsReentrantRegistrationWithAnUnchangedRegistry) {
  PluginManager manager(default_policy());
  // A hostile module keepalive re-enters the registry from its release
  // deleter while an acknowledged override is in progress; the nested
  // registration is refused and the outer override completes uncorrupted.
  nlohmann::json first =
      entry_document("transform:com.example.r", "transforms", "1.0.0");
  PluginContribution hostile;
  auto registry = &manager.registries().transforms();
  std::string nested_code;
  auto module = std::make_shared<TrackedModule>();
  hostile.module_keepalive = std::shared_ptr<void>(
      module.get(), [module, registry, &nested_code](void *) {
        const RegistrationResult nested = registry->add(entry_from_json(
            entry_document("transform:com.example.r", "transforms", "9.9.9")));
        nested_code = nested.code;
      });
  ASSERT_TRUE(
      manager.register_entry(entry_from_json(first), std::move(hostile)).ok);

  nlohmann::json second =
      entry_document("transform:com.example.r", "transforms", "1.1.0");
  second["overrideAcknowledged"] = true;
  const RegistrationOutcome override_result = manager.register_document(second);
  ASSERT_TRUE(override_result.ok) << override_result.diagnostic;
  EXPECT_EQ(nested_code, "registry.reentrant");
  ASSERT_NE(registry->lookup("transform:com.example.r"), nullptr);
  EXPECT_EQ(registry->lookup("transform:com.example.r")->entry.version,
            "1.1.0");
  EXPECT_EQ(registry->size(), 1u);
}

TEST(PluginManager, LifecycleStatesFollowQuarantineFinality) {
  PluginManager manager(default_policy());
  const std::string name = "command:com.example.greet";
  ASSERT_TRUE(manager.register_document(entry_document(name, "commands")).ok);

  // Disabled entries keep their metadata but refuse contribution access.
  EXPECT_TRUE(manager.disable(RegistryKind::Commands, name, "maintenance").ok);
  EXPECT_EQ(manager.registries().commands().state_of(name),
            EntryRuntimeState::Disabled);
  EXPECT_EQ(manager.registries().commands().contribution(name), nullptr);
  EXPECT_NE(manager.inspection().dump().find("\"state\":\"disabled\""),
            std::string::npos);
  EXPECT_TRUE(manager.enable(RegistryKind::Commands, name).ok);
  EXPECT_NE(manager.registries().commands().contribution(name), nullptr);

  // Quarantine is final for the remainder of the run (ADR-0006 D7).
  EXPECT_TRUE(
      manager.quarantine(RegistryKind::Commands, name, "repeated violations")
          .ok);
  EXPECT_EQ(manager.registries().commands().contribution(name), nullptr);
  const RegistrationResult reenable =
      manager.enable(RegistryKind::Commands, name);
  EXPECT_FALSE(reenable.ok);
  EXPECT_EQ(reenable.code, "registry.quarantined");
  const RegistrationResult disable_after =
      manager.disable(RegistryKind::Commands, name, "again");
  EXPECT_FALSE(disable_after.ok);
  EXPECT_EQ(disable_after.code, "registry.quarantined");
  // Unknown names refuse with a structured missing result.
  EXPECT_EQ(
      manager.enable(RegistryKind::Commands, "command:com.example.void").code,
      "registry.missing");
}

TEST(PluginManager, CloseReleasesInReverseOrderAndIsIdempotent) {
  PluginManager manager(default_policy());
  std::vector<std::string> events;
  const std::string first_name = "widget:com.example.one";
  const std::string second_name = "widget:com.example.two";

  PluginContribution first;
  first.module_keepalive = tracked_keepalive(events, "first");
  first.factory =
      std::shared_ptr<FactoryCell>(new FactoryCell{&events, "first"});
  ASSERT_TRUE(manager
                  .register_entry(
                      entry_from_json(entry_document(first_name, "widgets")),
                      std::move(first))
                  .ok);
  PluginContribution second;
  second.module_keepalive = tracked_keepalive(events, "second");
  second.factory =
      std::shared_ptr<FactoryCell>(new FactoryCell{&events, "second"});
  ASSERT_TRUE(manager
                  .register_entry(
                      entry_from_json(entry_document(second_name, "widgets")),
                      std::move(second))
                  .ok);

  const PluginCloseReport report = manager.close();
  EXPECT_EQ(report.released_contributions, 2u);
  // Exact reverse registration order; each release is factory-first,
  // keepalive-second (safe unload).
  ASSERT_EQ(events.size(), 4u);
  EXPECT_EQ(events[0], "factory-destroyed:second");
  EXPECT_EQ(events[1], "module-released:second");
  EXPECT_EQ(events[2], "factory-destroyed:first");
  EXPECT_EQ(events[3], "module-released:first");
  // Idempotent; post-close registration and discovery refuse.
  const PluginCloseReport again = manager.close();
  EXPECT_EQ(again.released_contributions, 0u);
  const RegistrationOutcome refused = manager.register_document(
      entry_document("widget:com.example.three", "widgets"));
  EXPECT_FALSE(refused.ok);
  EXPECT_EQ(refused.code, "registry.closed");
  ASSERT_TRUE(refused.error.has_value());
  const PluginDiscoveryReport discovery =
      manager.discover(PluginDiscoveryOptions{});
  ASSERT_EQ(discovery.diagnostics.size(), 1u);
  EXPECT_EQ(discovery.diagnostics.front().code, "discovery.closed");
  EXPECT_TRUE(manager.is_closed());
}

TEST(PluginManager, InertCatalogSnapshotsNeverExecuteFactories) {
  PluginManager manager(default_policy());
  nlohmann::json inert = entry_document("theme:com.example.inert", "themes");
  inert["factoryStatus"] = "inert";
  PluginContribution hostile;
  // A factory that would fail the test if invoked; inspection and lookups
  // must never call it (ADR-0004 §8; safe-mode posture).
  hostile.factory = []() -> int { throw std::runtime_error("factory ran"); };
  ASSERT_TRUE(
      manager.register_entry(entry_from_json(inert), std::move(hostile)).ok);
  const std::string projection = manager.inspection().dump();
  EXPECT_NE(projection.find("theme:com.example.inert"), std::string::npos);
  EXPECT_NE(manager.registries().themes().lookup("theme:com.example.inert"),
            nullptr);
  SUCCEED() << "inspection and lookup completed without executing factories";
}

TEST(PluginManager, DiscoveryIsControlledBoundedAndDeterministic) {
  TempRoot root;
  const auto root_path = root.path();
  write_file(root_path / "one.avui-entry.json",
             entry_document("provider:com.example.one", "providers"));
  write_file(root_path / "two.avui-entry.json",
             entry_document("provider:com.example.two", "providers"));
  write_file(root_path / "nested" / "three.avui-entry.json",
             entry_document("widget:com.example.three", "widgets"));
  write_file(root_path / "ignored.txt", nlohmann::json::object());

  AdmissionPolicy policy = default_policy();
  policy.trusted_packages = {"org.example.test"};
  PluginManager manager(policy);
  PluginDiscoveryOptions options;
  options.roots = {root_path};
  const PluginDiscoveryReport report = manager.discover(options);
  EXPECT_EQ(report.discovered_files, 3u);
  ASSERT_EQ(report.diagnostics.size(), 0u);
  ASSERT_EQ(report.registered.size(), 3u);
  // Deterministic path-sorted candidate order
  // (nested/three < one < two).
  EXPECT_EQ(report.registered[0], "widget:com.example.three");
  EXPECT_EQ(report.registered[1], "provider:com.example.one");
  EXPECT_EQ(report.registered[2], "provider:com.example.two");
  EXPECT_EQ(manager.registries().providers().size(), 2u);
  EXPECT_EQ(manager.registries().widgets().size(), 1u);
}

TEST(PluginManager, DiscoveryRejectsWorldWritableRoots) {
  TempRoot root;
  write_file(root.path() / "one.avui-entry.json",
             entry_document("provider:com.example.one", "providers"));
  std::filesystem::permissions(root.path(),
                               std::filesystem::perms::owner_all |
                                   std::filesystem::perms::group_write |
                                   std::filesystem::perms::others_write);
  AdmissionPolicy policy = default_policy();
  policy.trusted_packages = {"org.example.test"};
  PluginManager manager(policy);
  PluginDiscoveryOptions options;
  options.roots = {root.path()};
  const PluginDiscoveryReport report = manager.discover(options);
  EXPECT_EQ(report.discovered_files, 0u);
  ASSERT_EQ(report.diagnostics.size(), 1u);
  EXPECT_EQ(report.diagnostics.front().code, "discovery.root");
  EXPECT_EQ(manager.registries().providers().size(), 0u);
}

TEST(PluginManager, HardenedModeLoadsOnlyExplicitFiles) {
  TempRoot root;
  write_file(root.path() / "scanned.avui-entry.json",
             entry_document("provider:com.example.scanned", "providers"));
  const auto explicit_file = root.path() / "explicit.avui-entry.json";
  write_file(explicit_file,
             entry_document("provider:com.example.explicit", "providers"));

  AdmissionPolicy policy = default_policy();
  policy.trusted_packages = {"org.example.test"};
  PluginManager manager(policy);
  PluginDiscoveryOptions options;
  options.roots = {root.path()};
  options.explicit_files = {explicit_file};
  options.hardened = true;
  const PluginDiscoveryReport report = manager.discover(options);
  EXPECT_EQ(report.discovered_files, 1u);
  ASSERT_EQ(report.registered.size(), 1u);
  EXPECT_EQ(report.registered.front(), "provider:com.example.explicit");
  EXPECT_FALSE(manager.registries().providers().is_registered(
      "provider:com.example.scanned"));

  // An explicit file outside every configured root is refused.
  TempRoot other;
  PluginDiscoveryOptions outside;
  outside.roots = {root.path()};
  outside.explicit_files = {other.path() / "outside.avui-entry.json"};
  outside.hardened = true;
  const PluginDiscoveryReport outside_report = manager.discover(outside);
  ASSERT_EQ(outside_report.diagnostics.size(), 1u);
  EXPECT_EQ(outside_report.diagnostics.front().code, "discovery.explicit");
}

TEST(PluginManager, AllowlistAndContainmentDuringDiscovery) {
  TempRoot root;
  write_file(root.path() / "wanted.avui-entry.json",
             entry_document("provider:com.example.wanted", "providers"));
  write_file(root.path() / "unwanted.avui-entry.json",
             entry_document("provider:com.example.unwanted", "providers"));
  write_file(root.path() / "broken.avui-entry.json",
             nlohmann::json{{"schema", "nope"}});
  {
    std::ofstream stream(root.path() / "invalid.avui-entry.json",
                         std::ios::binary);
    stream << "{not json";
  }

  AdmissionPolicy policy = default_policy();
  policy.trusted_packages = {"org.example.test"};
  PluginManager manager(policy);
  PluginDiscoveryOptions options;
  options.roots = {root.path()};
  options.allowlist = {"provider:com.example.wanted"};
  const PluginDiscoveryReport report = manager.discover(options);
  EXPECT_EQ(report.discovered_files, 4u);
  ASSERT_EQ(report.registered.size(), 1u);
  EXPECT_EQ(report.registered.front(), "provider:com.example.wanted");
  // The non-conforming and hostile files are contained as diagnostics.
  EXPECT_GE(report.diagnostics.size(), 2u);
  bool saw_allowlist = false;
  bool saw_invalid = false;
  for (const PluginDiagnostic &diagnostic : report.diagnostics) {
    saw_allowlist = saw_allowlist || diagnostic.code == "discovery.allowlist";
    saw_invalid = saw_invalid || diagnostic.code == "discovery.load";
  }
  EXPECT_TRUE(saw_allowlist);
  EXPECT_TRUE(saw_invalid);
  // Provider failure containment: a throwing provider cannot escape.
  PluginDiscoveryOptions hostile_options;
  hostile_options.roots = {root.path()};
  hostile_options.provider =
      [](const std::filesystem::path &) -> DiscoveredEntries {
    throw std::runtime_error("hostile provider failure");
  };
  const PluginDiscoveryReport hostile_report =
      manager.discover(hostile_options);
  EXPECT_EQ(hostile_report.registered.size(), 0u);
  ASSERT_EQ(hostile_report.diagnostics.size(), 4u);
  EXPECT_EQ(hostile_report.diagnostics.front().code, "discovery.load");
}

TEST(PluginManager, DiscoveryOptionBoundsAreRefused) {
  PluginManager manager(default_policy());
  PluginDiscoveryOptions too_many_roots;
  for (std::size_t index = 0; index < kMaxDiscoveryRoots + 1; ++index) {
    too_many_roots.roots.push_back("/tmp");
  }
  EXPECT_EQ(manager.discover(too_many_roots).diagnostics.front().code,
            "discovery.options");
  PluginDiscoveryOptions zero_files;
  zero_files.roots = {"/tmp"};
  zero_files.max_files = 0;
  EXPECT_EQ(manager.discover(zero_files).diagnostics.front().code,
            "discovery.options");
  PluginDiscoveryOptions huge_files;
  huge_files.roots = {"/tmp"};
  huge_files.max_files = kMaxDiscoveryFiles + 1;
  EXPECT_EQ(manager.discover(huge_files).diagnostics.front().code,
            "discovery.options");
}
