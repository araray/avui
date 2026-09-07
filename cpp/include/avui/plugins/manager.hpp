// Application-scoped plugin manager: registration admission, controlled
// discovery, trust admission, lifecycle state, and deterministic inspection
// (spec file 13 §14.3.2–§14.3.4; AVUI-PLG-004…015; ADR-0006 D1).
//
// Admission pipeline (every registration, in order, all before any registry
// mutation — partial-bootstrap rollback is therefore structural):
//   1. closed-manager refusal;
//   2. closed document validation (`avui.registry-entry/v1` violation
//      classes from the shared corpus rule-id set);
//   3. withdrawn entries refused with their deprecation record (Table 14.9
//      `status`);
//   4. trust-isolation admission: an `out-of-process-isolated` claim is a
//      qualification call this 1.0 build cannot honor — refused with a
//      structured error naming the entry, its origin, and the reason, and
//      retained in the bounded refused list so `doctor`/inspector surfaces
//      still list the entry with its metadata (ADR-0006 D1);
//   5. capability admission: declared capabilities checked against the
//      active trust stance before instantiation (AVUI-PLG-004);
//   6. framework-range admission: declared range checked against the
//      running version with a diagnostic naming entry, range, and running
//      version (AVUI-PLG-012);
//   7. trust decision: in-process plugins are trusted code, so loading one
//      requires the explicit trust decision — programmatic registrations
//      through the manager, or a discovered origin package on the policy's
//      trusted list (AVUI-PLG-013);
//   8. registry registration: bounded, atomic, duplicate/override rules
//      (AVUI-PLG-005/006), with the override audit intent retained.
//
// Discovery is controlled, never ambient (AVUI-PLG-008): configured roots
// only, allowlist-filtered, safe-directory checked (world-writable roots
// rejected), bounded file count and file size, deterministic ordering, and
// a hardened mode that disables root scanning entirely (AVUI-PLG-009).
// Native modules are bound through the `EntryProvider` seam: the manager
// never maps documents to module paths itself (AVUI-PLG-003 — declarative
// documents never spell module paths) and holds the provider's module
// keepalive for safe ordered unload.
#pragma once

#include <cstddef>
#include <filesystem>
#include <functional>
#include <memory>
#include <optional>
#include <set>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/core/error.hpp>
#include <avui/plugins/entry.hpp>
#include <avui/plugins/registry.hpp>

namespace avui::plugins {

// Deterministic discovery of registry-entry documents.
inline constexpr std::string_view kPluginEntryFileSuffix = ".avui-entry.json";
inline constexpr std::size_t kMaxDiscoveryRoots = 32;
inline constexpr std::size_t kMaxDiscoveryFiles = 128;
inline constexpr std::size_t kMaxEntryFileBytes = 256u * 1024u;
inline constexpr std::size_t kMaxDiscoveryDiagnostics = 256;
inline constexpr std::size_t kMaxRefusedEntries = 256;
inline constexpr std::size_t kMaxOverrideRecords = 256;

// Active trust stance for admission (AVUI-PLG-004/013). Capabilities are
// rechecked at the final sensitive action by the consuming mechanism; this
// stance is the registration-time check plus the advertised posture.
struct AdmissionPolicy {
  std::string framework_version = "0.0.0"; // running framework version
  std::set<std::string> granted_capabilities;
  std::set<std::string> trusted_packages; // explicit trust decision
  bool trust_programmatic_registrations = true;
  std::size_t max_entries_per_registry = kDefaultMaxEntriesPerRegistry;
};

// One refused registration (bounded retention; doctor/inspector surface).
struct RefusedEntry {
  RegistryEntry entry; // only set when the document itself was valid
  std::string code;
  std::string reason; // bounded, user-safe
};

struct RegistrationOutcome {
  bool ok = false;
  std::string code;       // stable failure code; empty on success
  std::string diagnostic; // bounded, user-safe
  // Structured `avui.error/v1` projection for public failures
  // (AVUI-PLG-023/024): stable code, category, bounded safe context, source
  // provenance, remediation. Present whenever `code` is non-empty.
  std::optional<Error> error;
  // Set on an acknowledged override (AVUI-PLG-006 audit intent).
  std::optional<OverrideRecord> override;
};

struct PluginDiagnostic {
  std::string code;    // stable discovery-stage code
  std::string message; // bounded, user-safe
  std::string path;    // discovery file, empty for option-level diagnostics
};

struct PluginDiscoveryReport {
  std::vector<std::string> registered;       // entry names, deterministic order
  std::vector<std::string> refused;          // admission-refused entry names
  std::vector<PluginDiagnostic> diagnostics; // bounded
  std::size_t diagnostics_dropped = 0;       // visible overflow count
  std::size_t discovered_files = 0;
};

// The controlled-discovery loader seam. Given one candidate file, returns
// the registry-entry documents it contributes plus the exact module
// keepalive that must outlive every factory produced from them. The default
// provider reads one bounded registry-entry document per file and binds no
// module. Providers never receive terminal handles and their diagnostics
// are contained by the manager.
struct DiscoveredEntries {
  std::vector<nlohmann::json> documents;
  std::shared_ptr<void> module_keepalive;
};
using EntryProvider =
    std::function<DiscoveredEntries(const std::filesystem::path &)>;

struct PluginDiscoveryOptions {
  std::vector<std::filesystem::path> roots;          // configured roots only
  std::vector<std::filesystem::path> explicit_files; // within a root
  // Entry names or origin packages; empty admits every discovered entry.
  std::set<std::string> allowlist;
  bool hardened = false; // disable root scanning entirely (AVUI-PLG-009)
  std::size_t max_files = kMaxDiscoveryFiles;
  EntryProvider provider;
  // Trust stance: the manager's own AdmissionPolicy governs discovery
  // admission (one stance per application); discovered entries are
  // therefore programmatic=false registrations under that stance.
};

struct PluginCloseReport {
  std::size_t released_contributions = 0;
  std::size_t refused_entries_retained = 0;
  std::size_t override_records_retained = 0;
};

class PluginManager {
public:
  explicit PluginManager(AdmissionPolicy policy = {});

  PluginManager(const PluginManager &) = delete;
  PluginManager &operator=(const PluginManager &) = delete;

  const AdmissionPolicy &policy() const noexcept { return policy_; }
  PluginRegistrySet &registries() noexcept { return registries_; }
  const PluginRegistrySet &registries() const noexcept { return registries_; }

  // Register from a serialized document. `programmatic` marks a direct
  // in-code registration (the explicit trust decision is the call itself
  // under the policy); a discovered registration must come from a trusted
  // origin package (AVUI-PLG-013).
  RegistrationOutcome register_document(const nlohmann::json &document,
                                        PluginContribution contribution = {},
                                        bool programmatic = true);

  // Register an already-parsed entry (same admission pipeline).
  RegistrationOutcome register_entry(RegistryEntry entry,
                                     PluginContribution contribution = {},
                                     bool programmatic = true);

  // Controlled discovery pass (AVUI-PLG-008/009). Deterministic; contains
  // provider failures as diagnostics; bounded everywhere.
  PluginDiscoveryReport discover(const PluginDiscoveryOptions &options);

  // Lifecycle state transitions (application-scoped, ADR-0006 D7).
  RegistrationResult disable(RegistryKind kind, std::string_view name,
                             std::string_view reason);
  RegistrationResult enable(RegistryKind kind, std::string_view name);
  RegistrationResult quarantine(RegistryKind kind, std::string_view name,
                                std::string_view reason);

  const std::vector<RefusedEntry> &refused_entries() const noexcept {
    return refused_;
  }
  const std::vector<OverrideRecord> &override_records() const noexcept {
    return overrides_;
  }
  // Visible overflow counters for the bounded retention lists.
  std::size_t refusals_dropped() const noexcept { return refusals_dropped_; }
  std::size_t overrides_dropped() const noexcept { return overrides_dropped_; }

  // Deterministic canonical inspection projection (AVUI-PLG-015; the
  // registry origin/version/trust/capability surface consumed by `doctor`,
  // the inspector, and P7 artifacts): all nine registries in fixed order,
  // entries sorted by (priority, name), refused entries and override audit
  // intents retained. Pure: never invokes factories (inert snapshots are
  // safe in validation/safe mode, ADR-0004 §8).
  nlohmann::json inspection() const;

  // Application-scoped close: releases every contribution in fixed registry
  // order and exact reverse registration order (factory first, module
  // keepalive second — safe unload). Idempotent; after close, registration
  // and discovery refuse with structured `registry.closed` outcomes.
  PluginCloseReport close();
  bool is_closed() const noexcept { return closed_; }

private:
  RegistrationOutcome refuse(const std::string &code, std::string diagnostic,
                             const RegistryEntry *entry) const;
  void retain_refusal(RegistryEntry entry, const std::string &code,
                      const std::string &reason);
  void retain_override(const OverrideRecord &record);
  void add_diagnostic(PluginDiscoveryReport &report, std::string code,
                      std::string message, std::string path) const;

  AdmissionPolicy policy_;
  PluginRegistrySet registries_;
  std::vector<RefusedEntry> refused_;
  std::vector<OverrideRecord> overrides_;
  std::size_t refusals_dropped_ = 0;
  std::size_t overrides_dropped_ = 0;
  bool closed_ = false;
};

// Default provider: read one bounded registry-entry document per file.
DiscoveredEntries read_single_entry_file(const std::filesystem::path &path);

// Safe-directory check for configured roots (world-writable and
// non-owned directories are rejected; AVUI-PLG-008, file 14 path policy).
void require_safe_plugin_root(const std::filesystem::path &path);

} // namespace avui::plugins
