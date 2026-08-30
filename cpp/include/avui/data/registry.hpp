// Provider type registry — Table 7.7 (AVUI-DAT-010). Each provider type is
// registered under a stable type name independent of its implementation
// class name (AVUI-WID-002's rule applies to providers identically),
// declares pull/push mode and its Table 7.13 kind-default merge, and
// carries its release applicability: the core-1.0 set is
// static/callable/timer/file/command/command-stream/system/channel/
// combined/test. `http` and `stream-socket` are extension providers with
// optional-capability applicability [RAT §8]; they are absent until an
// embedding registers a real capability-gated implementation.
//
// The registry mirrors the M3a WidgetRegistry shape (the canonical
// Registry term, AVUI-DOM-001). Factories take the generic ProviderConfig
// plus a type-specific JSON document whose schema is PROVISIONAL pending
// the M4 declarative loader (file 07 owns `avui.provider/<type>.config/v1`
// documents). Factories also receive the narrow runtime service bundle so
// extension providers can resolve opaque secret references at their own use
// sites without expanding the declarative document.
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstdint>
#include <functional>
#include <map>
#include <memory>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/data/provider.hpp>
#include <avui/data/command.hpp>
#include <avui/secrets/provider.hpp>

namespace avui::data {

struct ProviderFactoryServices {
    // Plugins receive the opaque declarative references unchanged and this
    // injected service so they can resolve only at their own point of use.
    std::shared_ptr<secrets::SecretProvider> secrets;
    // File acquisition is blocking work and must use a bounded executor.
    // Embeddings can inject one for ownership, tuning, and deterministic
    // saturation tests; null selects the shared default.
    std::shared_ptr<ThreadExecutor> file_executor;
};

// Registration metadata (Table 7.7 columns).
struct ProviderRegistration {
    // Stable external type name ("static", "command-stream", …).
    std::string name;
    // Declared acquisition mode; when `mode_per_instance` is set the
    // instance config decides (combined, test — Table 7.7).
    ProviderMode mode = ProviderMode::Pull;
    bool mode_per_instance = false;
    // Table 7.13 kind-default merge ("replace" | "append" | "declared").
    std::string default_merge = "replace";
    // optional-capability applicability (http, stream-socket): the type is
    // valid only when the declared capability profile enables it.
    bool optional_capability = false;
    // Registering authority for diagnostics ("core", "plugin:<id>", …).
    std::string origin = "core";
    // Human-readable implementation status for registry introspection.
    std::string status = "implemented";
    // Config-driven factory; may be empty for types that require trusted or
    // application-owned services supplied by config::RuntimeProviderGraph
    // (callable, channel, combined).
    std::function<std::unique_ptr<Provider>(ProviderConfig,
                                            const nlohmann::json&,
                                            ProviderFactoryServices)>
        factory;
    bool override_existing = false;
};

struct ProviderRegistrationResult {
    bool ok = false;
    std::string diagnostic;
};

// Config-name validation: lowercase ASCII, hyphen-separated segments (the
// AVUI-WID-002 rule applied to providers, Table 7.7).
bool valid_provider_type_name(std::string_view name) noexcept;

class ProviderRegistry {
  public:
    // Duplicate names fail with a diagnostic identifying both origins
    // unless override_existing is set (the §6.5.1 rule, applied to
    // providers).
    ProviderRegistrationResult add(ProviderRegistration registration);
    const ProviderRegistration* lookup(std::string_view name) const;
    bool is_registered(std::string_view name) const {
        return lookup(name) != nullptr;
    }
    // Factory access used by the declarative loader. Throws ProviderError for
    // unregistered or code-only names.
    std::unique_ptr<Provider> create(std::string_view name,
                                     ProviderConfig config,
                                     const nlohmann::json& type_config,
                                     ProviderFactoryServices services = {}) const;
    // Deterministic enumeration (sorted names).
    std::vector<std::string> names() const;
    std::size_t size() const noexcept { return by_name_.size(); }

  private:
    std::map<std::string, ProviderRegistration> by_name_;
};

// The Table 7.7 core-1.0 registry: the ten mandatory types are registered
// under stable names. Every declarative core type is constructible;
// callable/channel/combined are code/service-injected. Optional-capability
// extension types are never advertised without a real registered factory.
ProviderRegistry make_core_provider_registry();

// Shared strict parser for the declarative command/command-stream execution
// surface. `config.overlap` is updated from the declaration.
CommandSpec command_spec_from_provider_config(const nlohmann::json&,
                                              ProviderConfig&,
                                              const char* provider_type);

} // namespace avui::data
