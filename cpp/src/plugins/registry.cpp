// Typed plugin registry implementation. See registry.hpp for the contract.
#include <avui/plugins/registry.hpp>

#include <algorithm>
#include <utility>

namespace avui::plugins {

std::string entry_runtime_state_spelling(EntryRuntimeState state) {
  switch (state) {
  case EntryRuntimeState::Active:
    return "active";
  case EntryRuntimeState::Disabled:
    return "disabled";
  case EntryRuntimeState::Quarantined:
    return "quarantined";
  }
  return "active";
}

void release_contribution(PluginContribution &contribution) noexcept {
  // Safe-order teardown: the factory callable is destroyed first so a native
  // module keepalive is released only after every callable produced from it
  // is gone (exact-build module retention, safe unload).
  if (contribution.factory.has_value()) {
    contribution.factory.reset();
  }
  if (contribution.module_keepalive != nullptr) {
    contribution.module_keepalive.reset();
  }
}

namespace {

bool listing_before(const RegisteredEntry &left, const RegisteredEntry &right) {
  if (left.entry.priority != right.entry.priority) {
    return left.entry.priority < right.entry.priority;
  }
  return left.entry.name < right.entry.name;
}

std::vector<RegisteredEntry>::iterator
find_slot(std::vector<RegisteredEntry> &slots, std::string_view name) {
  return std::lower_bound(
      slots.begin(), slots.end(), name,
      [](const RegisteredEntry &slot, std::string_view key) {
        return slot.entry.name < key;
      });
}

std::vector<RegisteredEntry>::const_iterator
find_slot(const std::vector<RegisteredEntry> &slots, std::string_view name) {
  return std::lower_bound(
      slots.begin(), slots.end(), name,
      [](const RegisteredEntry &slot, std::string_view key) {
        return slot.entry.name < key;
      });
}

} // namespace

// Scoped reentrancy flag: while a registration mutates the slot vector, a
// nested `add` (only reachable from a pathological contribution destructor)
// is refused instead of corrupting the registry. Exception-safe.
class ReentrancyGuard {
public:
  explicit ReentrancyGuard(PluginRegistry &registry) : registry_(registry) {}
  ~ReentrancyGuard() { registry_.registration_in_progress_ = false; }
  ReentrancyGuard(const ReentrancyGuard &) = delete;
  ReentrancyGuard &operator=(const ReentrancyGuard &) = delete;

private:
  PluginRegistry &registry_;
};

PluginRegistry::PluginRegistry(RegistryKind kind) : kind_(kind) {}

void PluginRegistry::set_max_entries(std::size_t max_entries) {
  max_entries_ = max_entries == 0 ? 1 : max_entries;
}

RegistrationResult PluginRegistry::refuse(const char *code,
                                          std::string diagnostic) const {
  RegistrationResult result;
  result.ok = false;
  result.code = code;
  result.diagnostic = std::move(diagnostic);
  return result;
}

RegistrationResult PluginRegistry::add(RegistryEntry entry,
                                       PluginContribution contribution) {
  if (closed_) {
    return refuse("registry.closed",
                  "the registry is closed and refuses further registration");
  }
  if (registration_in_progress_) {
    return refuse("registry.reentrant",
                  "reentrant registration refused; a registration is already "
                  "in progress and the registry is unchanged");
  }
  if (entry.kind != kind_) {
    return refuse("registry.kind-mismatch",
                  "entry kind '" + registry_kind_spelling(entry.kind) +
                      "' does not match this registry's kind '" +
                      registry_kind_spelling(kind_) + "'");
  }
  if (!valid_entry_name_for_kind(entry.name, kind_)) {
    return refuse("registry.name-invalid",
                  "entry name is invalid or does not carry the required '" +
                      registry_kind_prefix(kind_) +
                      ":' prefix for this registry");
  }
  if (entry.trust_isolation == TrustIsolation::OutOfProcessIsolated) {
    // Classification-only check at the registry layer: the manager applies
    // the full ADR-0006 D1 refusal before reaching here; a direct registry
    // user gets the same structured refusal.
    return refuse(
        "plugin.out-of-process-unsupported",
        "entry '" + entry.name +
            "' claims out-of-process isolation; this build implements no "
            "external plugin boundary (ADR-0006 D1) and refuses the "
            "registration");
  }
  const auto existing = find_slot(slots_, entry.name);
  const bool duplicate =
      existing != slots_.end() && existing->entry.name == entry.name;
  if (duplicate && !entry.override_acknowledged) {
    return refuse("registry.duplicate",
                  "name '" + entry.name +
                      "' is already registered from origin '" +
                      origin_spelling(existing->entry.origin) +
                      "'; the incoming registration originates from origin " +
                      "'" + origin_spelling(entry.origin) +
                      "'; pass an explicit override acknowledgement to "
                      "replace it");
  }
  if (slots_.size() >= max_entries_ && !duplicate) {
    ++overflow_refusals_;
    return refuse("registry.limit",
                  "registry bound reached (" + std::to_string(max_entries_) +
                      " entries); the registration is refused and the "
                      "registry is unchanged");
  }
  registration_in_progress_ = true;
  ReentrancyGuard guard(*this);
  if (duplicate) {
    OverrideRecord discard;
    return override_existing(std::move(entry), std::move(contribution),
                             discard);
  }
  RegisteredEntry slot;
  slot.entry = std::move(entry);
  slot.contribution = std::move(contribution);
  slot.registration_order = next_order_++;
  slots_.insert(existing, std::move(slot));
  RegistrationResult result;
  result.ok = true;
  return result;
}

RegistrationResult
PluginRegistry::override_existing(RegistryEntry entry,
                                  PluginContribution contribution,
                                  OverrideRecord &record) {
  if (closed_) {
    return refuse("registry.closed",
                  "the registry is closed and refuses further registration");
  }
  if (entry.kind != kind_) {
    return refuse("registry.kind-mismatch",
                  "entry kind does not match this registry's kind");
  }
  const auto existing = find_slot(slots_, entry.name);
  if (existing == slots_.end() || existing->entry.name != entry.name) {
    return refuse("registry.missing",
                  "override requested for unregistered name '" + entry.name +
                      "'");
  }
  if (!entry.override_acknowledged) {
    return refuse("registry.duplicate",
                  "override requires the explicit override acknowledgement");
  }
  registration_in_progress_ = true;
  ReentrancyGuard guard(*this);
  record.name = existing->entry.name;
  record.kind = registry_kind_spelling(kind_);
  record.replaced_version = existing->entry.version;
  record.replaced_origin = origin_spelling(existing->entry.origin);
  record.replacing_version = entry.version;
  record.replacing_origin = origin_spelling(entry.origin);

  RegisteredEntry replacement;
  replacement.entry = std::move(entry);
  replacement.contribution = std::move(contribution);
  replacement.registration_order = next_order_++;
  // Safe-order release of the replaced contribution before the slot is
  // overwritten (the replaced factory/keepalive never outlive the swap).
  PluginContribution released = std::move(existing->contribution);
  release_contribution(released);
  *existing = std::move(replacement);
  RegistrationResult result;
  result.ok = true;
  result.code = "registry.overridden";
  result.diagnostic =
      "entry '" + record.name + "' overridden: replaced version " +
      record.replaced_version + " from origin package '" +
      record.replaced_origin + "' with version " + record.replacing_version +
      " from origin package '" + record.replacing_origin + "'";
  return result;
}

RegistrationResult PluginRegistry::disable(std::string_view name,
                                           std::string_view reason) {
  const auto slot = find_slot(slots_, name);
  if (slot == slots_.end() || slot->entry.name != name) {
    return refuse("registry.missing", "cannot disable unregistered name '" +
                                          std::string(name) + "'");
  }
  if (slot->state == EntryRuntimeState::Quarantined) {
    return refuse("registry.quarantined",
                  "entry '" + slot->entry.name +
                      "' is quarantined for the remainder of the run");
  }
  slot->state = EntryRuntimeState::Disabled;
  slot->state_reason = std::string(reason.substr(0, kMaxSafeTextBytes));
  RegistrationResult result;
  result.ok = true;
  return result;
}

RegistrationResult PluginRegistry::enable(std::string_view name) {
  const auto slot = find_slot(slots_, name);
  if (slot == slots_.end() || slot->entry.name != name) {
    return refuse("registry.missing", "cannot enable unregistered name '" +
                                          std::string(name) + "'");
  }
  if (slot->state == EntryRuntimeState::Quarantined) {
    return refuse("registry.quarantined",
                  "entry '" + slot->entry.name +
                      "' is quarantined for the remainder of the run and "
                      "cannot be re-enabled");
  }
  slot->state = EntryRuntimeState::Active;
  slot->state_reason.clear();
  RegistrationResult result;
  result.ok = true;
  return result;
}

RegistrationResult PluginRegistry::quarantine(std::string_view name,
                                              std::string_view reason) {
  const auto slot = find_slot(slots_, name);
  if (slot == slots_.end() || slot->entry.name != name) {
    return refuse("registry.missing", "cannot quarantine unregistered name '" +
                                          std::string(name) + "'");
  }
  slot->state = EntryRuntimeState::Quarantined;
  slot->state_reason = std::string(reason.substr(0, kMaxSafeTextBytes));
  RegistrationResult result;
  result.ok = true;
  return result;
}

bool PluginRegistry::remove(std::string_view name) {
  const auto slot = find_slot(slots_, name);
  if (slot == slots_.end() || slot->entry.name != name) {
    return false;
  }
  release_contribution(slot->contribution);
  slots_.erase(slot);
  return true;
}

const RegisteredEntry *PluginRegistry::lookup(std::string_view name) const {
  const auto slot = find_slot(slots_, name);
  if (slot == slots_.end() || slot->entry.name != name) {
    return nullptr;
  }
  return &*slot;
}

const PluginContribution *
PluginRegistry::contribution(std::string_view name) const {
  const RegisteredEntry *slot = lookup(name);
  if (slot == nullptr || slot->state != EntryRuntimeState::Active) {
    return nullptr;
  }
  return &slot->contribution;
}

EntryRuntimeState PluginRegistry::state_of(std::string_view name) const {
  const RegisteredEntry *slot = lookup(name);
  return slot == nullptr ? EntryRuntimeState::Active : slot->state;
}

bool PluginRegistry::is_registered(std::string_view name) const {
  return lookup(name) != nullptr;
}

std::vector<const RegisteredEntry *> PluginRegistry::entries() const {
  // slots_ is name-sorted; the listing order re-sorts by the frozen
  // (priority, name) key without mutating the stored order.
  std::vector<const RegisteredEntry *> listing;
  listing.reserve(slots_.size());
  for (const RegisteredEntry &slot : slots_) {
    listing.push_back(&slot);
  }
  std::sort(listing.begin(), listing.end(),
            [](const RegisteredEntry *left, const RegisteredEntry *right) {
              return listing_before(*left, *right);
            });
  return listing;
}

std::vector<std::string> PluginRegistry::names() const {
  std::vector<std::string> result;
  result.reserve(slots_.size());
  for (const RegisteredEntry &slot : slots_) {
    result.push_back(slot.entry.name);
  }
  return result;
}

void PluginRegistry::close() {
  // Reverse registration order: the most recently registered contribution is
  // released first, so a contribution can rely on its dependencies still
  // being registered during its own teardown (deterministic reverse
  // teardown). Contribution release itself is factory-first, keepalive-
  // second.
  std::vector<RegisteredEntry *> by_order;
  by_order.reserve(slots_.size());
  for (RegisteredEntry &slot : slots_) {
    by_order.push_back(&slot);
  }
  std::sort(by_order.begin(), by_order.end(),
            [](const RegisteredEntry *left, const RegisteredEntry *right) {
              return left->registration_order > right->registration_order;
            });
  for (RegisteredEntry *slot : by_order) {
    release_contribution(slot->contribution);
  }
  slots_.clear();
  next_order_ = 0;
  closed_ = true;
  registration_in_progress_ = false;
}

PluginRegistrySet::PluginRegistrySet() = default;

PluginRegistry &PluginRegistrySet::registry(RegistryKind kind) {
  switch (kind) {
  case RegistryKind::Widgets:
    return widgets_;
  case RegistryKind::Providers:
    return providers_;
  case RegistryKind::Commands:
    return commands_;
  case RegistryKind::Transforms:
    return transforms_;
  case RegistryKind::Themes:
    return themes_;
  case RegistryKind::Backends:
    return backends_;
  case RegistryKind::Serializers:
    return serializers_;
  case RegistryKind::ConfigExtensions:
    return config_extensions_;
  case RegistryKind::DevTools:
    return dev_tools_;
  }
  return widgets_;
}

const PluginRegistry &PluginRegistrySet::registry(RegistryKind kind) const {
  switch (kind) {
  case RegistryKind::Widgets:
    return widgets_;
  case RegistryKind::Providers:
    return providers_;
  case RegistryKind::Commands:
    return commands_;
  case RegistryKind::Transforms:
    return transforms_;
  case RegistryKind::Themes:
    return themes_;
  case RegistryKind::Backends:
    return backends_;
  case RegistryKind::Serializers:
    return serializers_;
  case RegistryKind::ConfigExtensions:
    return config_extensions_;
  case RegistryKind::DevTools:
    return dev_tools_;
  }
  return widgets_;
}

std::size_t PluginRegistrySet::size() const noexcept {
  std::size_t total = 0;
  for (const PluginRegistry *registry :
       {&widgets_, &providers_, &commands_, &transforms_, &themes_, &backends_,
        &serializers_, &config_extensions_, &dev_tools_}) {
    total += registry->size();
  }
  return total;
}

} // namespace avui::plugins
