// Typed plugin registries over the shared Table 14.9 entry core (spec file
// 13 §14.3.1/§14.3.2; AVUI-PLG-001…006).
//
// One bounded registry per extension kind; every kind view shares the entry
// core of entry.hpp. Registration is explicit, atomic, and fail-fast:
//
// - a duplicate name fails with an error naming both origins unless the
//   incoming entry carries `overrideAcknowledged` (AVUI-PLG-005);
// - an acknowledged override never passes silently: it produces a diagnostic
//   record identifying the replaced entry (name, version, origin) and the
//   replacing entry — the audit intent the runtime audit pipeline records
//   when the registration occurs at runtime (AVUI-PLG-006);
// - the registry is bounded; overflow is a visible structured refusal and
//   the registry is unchanged;
// - reentrant registration (registering while an add is in progress) is a
//   structured refusal, never a deadlock or a partial insertion;
// - factories never run during registration (AVUI-PLG-003/004, ADR-0004 §8).
//
// A registry is a writer-affined object (single-writer invariant,
// AVUI-RUN-007): callers register from the application writer. `close()`
// releases every contribution in exact reverse registration order — the
// factory callable first, the module keepalive second — so a native module
// is unloaded only after every callable produced from it is destroyed
// (exact-build module retention and safe unload).
#pragma once

#include <any>
#include <cstddef>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <avui/plugins/entry.hpp>

namespace avui::plugins {

// Default per-registry bound (bounded ownership, explicit and visible).
inline constexpr std::size_t kDefaultMaxEntriesPerRegistry = 256;

// One registered implementation: an optional in-code factory (type-erased;
// the owning typed view defines the callable type and casts it back), plus
// the exact module keepalive that must outlive every callable produced from
// the module.
//
// Member order is load-bearing: members are destroyed in reverse
// declaration order, so `factory` (declared last) is destroyed BEFORE
// `module_keepalive` — the module is never unloaded while a factory
// callable from it may still exist.
struct PluginContribution {
  std::shared_ptr<void> module_keepalive; // may be null (in-code factories)
  std::any factory; // empty for `inert` entries (metadata-only, safe mode)
};

// Deterministic registration outcome; failures carry a stable code and a
// bounded user-safe diagnostic. Structured `avui.error/v1` projections are
// produced by the manager layer, which owns admission policy.
struct RegistrationResult {
  bool ok = false;
  std::string code;       // empty on success
  std::string diagnostic; // bounded; never echoes hostile input
};

// Audit-intent record for an acknowledged override (AVUI-PLG-006): the
// replaced and replacing entries, both with version and origin spelled as
// `<package>@<path-or-uri>` so the two sides are always distinguishable.
struct OverrideRecord {
  std::string name;
  std::string kind;
  // Replaced entry.
  std::string replaced_version;
  std::string replaced_origin;
  // Replacing entry.
  std::string replacing_version;
  std::string replacing_origin;
};

// Lifecycle state of a registered entry (application-scoped; ADR-0006 D7).
enum class EntryRuntimeState : std::uint8_t {
  Active,
  Disabled,
  Quarantined,
};

std::string entry_runtime_state_spelling(EntryRuntimeState state);

// One registered slot. `contribution.typed_factory` must be destroyed before
// `contribution.module_keepalive` is released (member order above).
struct RegisteredEntry {
  RegistryEntry entry;
  PluginContribution contribution;
  EntryRuntimeState state = EntryRuntimeState::Active;
  std::string state_reason; // bounded, user-safe
  std::size_t registration_order = 0;
};

class PluginRegistry {
public:
  explicit PluginRegistry(RegistryKind kind);

  PluginRegistry(const PluginRegistry &) = delete;
  PluginRegistry &operator=(const PluginRegistry &) = delete;

  RegistryKind kind() const noexcept { return kind_; }

  // Register a validated entry. The entry's kind and name prefix must match
  // this registry's kind. Atomic: on any refusal the registry is unchanged.
  RegistrationResult add(RegistryEntry entry,
                         PluginContribution contribution = {});

  // Replace an already-registered name; the caller must have verified the
  // duplicate case and set `entry.override_acknowledged`. Returns the
  // override record on success.
  RegistrationResult override_existing(RegistryEntry entry,
                                       PluginContribution contribution,
                                       OverrideRecord &record);

  // Lifecycle transitions. `disable` is reversible; `quarantine` is final
  // for the remainder of the run (ADR-0006 D7). Both name the reason.
  RegistrationResult disable(std::string_view name, std::string_view reason);
  RegistrationResult enable(std::string_view name);
  RegistrationResult quarantine(std::string_view name, std::string_view reason);

  // Remove one entry (rollback path). Releases its contribution in safe
  // order (factory first, keepalive second). False when absent.
  bool remove(std::string_view name);

  const RegisteredEntry *lookup(std::string_view name) const;
  // Contribution access refuses disabled/quarantined entries (returns
  // nullptr with the state available through `state_of`).
  const PluginContribution *contribution(std::string_view name) const;
  EntryRuntimeState state_of(std::string_view name) const;
  bool is_registered(std::string_view name) const;

  // Deterministic enumeration: sorted by (priority, lexicographic name) —
  // the frozen listing order of the shared schema.
  std::vector<const RegisteredEntry *> entries() const;
  std::vector<std::string> names() const;
  std::size_t size() const noexcept { return slots_.size(); }
  std::size_t max_entries() const noexcept { return max_entries_; }
  void set_max_entries(std::size_t max_entries);
  std::size_t overflow_refusals() const noexcept { return overflow_refusals_; }

  // True while an `add` is in progress (reentrancy guard).
  bool registration_in_progress() const noexcept {
    return registration_in_progress_;
  }

  // Exception-safe scoped reentrancy flag (defined in registry.cpp).
  friend class ReentrancyGuard;

  // Release everything in exact reverse registration order (factory first,
  // keepalive second). Idempotent; after close the registry is empty and
  // refuses further registration with code `registry.closed`.
  void close();

  bool is_closed() const noexcept { return closed_; }

private:
  RegistrationResult refuse(const char *code, std::string diagnostic) const;

  RegistryKind kind_;
  std::size_t max_entries_ = kDefaultMaxEntriesPerRegistry;
  std::vector<RegisteredEntry> slots_; // name-sorted (RegistryEntry.name)
  std::size_t next_order_ = 0;
  std::size_t overflow_refusals_ = 0;
  bool registration_in_progress_ = false;
  bool closed_ = false;
};

// The nine typed views over the shared entry core (AVUI-PLG-001). Each view
// is a distinct bounded registry; the kind is fixed at construction and the
// kind/name correspondence is enforced on every registration.
class PluginRegistrySet {
public:
  PluginRegistrySet();

  PluginRegistrySet(const PluginRegistrySet &) = delete;
  PluginRegistrySet &operator=(const PluginRegistrySet &) = delete;

  PluginRegistry &registry(RegistryKind kind);
  const PluginRegistry &registry(RegistryKind kind) const;

  // Named typed views (Table 14.9 nine-kind set).
  PluginRegistry &widgets() { return registry(RegistryKind::Widgets); }
  PluginRegistry &providers() { return registry(RegistryKind::Providers); }
  PluginRegistry &commands() { return registry(RegistryKind::Commands); }
  PluginRegistry &transforms() { return registry(RegistryKind::Transforms); }
  PluginRegistry &themes() { return registry(RegistryKind::Themes); }
  PluginRegistry &backends() { return registry(RegistryKind::Backends); }
  PluginRegistry &serializers() { return registry(RegistryKind::Serializers); }
  PluginRegistry &config_extensions() {
    return registry(RegistryKind::ConfigExtensions);
  }
  PluginRegistry &dev_tools() { return registry(RegistryKind::DevTools); }

  // Total registered entries across all nine views.
  std::size_t size() const noexcept;

private:
  // Order is the fixed registry-order contract used by close()/inspection.
  PluginRegistry widgets_{RegistryKind::Widgets};
  PluginRegistry providers_{RegistryKind::Providers};
  PluginRegistry commands_{RegistryKind::Commands};
  PluginRegistry transforms_{RegistryKind::Transforms};
  PluginRegistry themes_{RegistryKind::Themes};
  PluginRegistry backends_{RegistryKind::Backends};
  PluginRegistry serializers_{RegistryKind::Serializers};
  PluginRegistry config_extensions_{RegistryKind::ConfigExtensions};
  PluginRegistry dev_tools_{RegistryKind::DevTools};
};

// Releases one contribution in safe order: the factory callable first, the
// module keepalive second. Shared by add-rollback/remove/close.
void release_contribution(PluginContribution &contribution) noexcept;

} // namespace avui::plugins
