// Widget registry — typed registry of named widget factories (AVUI-WID-002,
// file 05 §6.5.1). Widget type names used in configuration are registered
// stable names independent of implementation class names; an unregistered
// name is a validation error and never triggers arbitrary module import.
//
// This is the first instance of the canonical Registry term (AVUI-DOM-001);
// providers/transforms registries follow the same shape where cheap (the
// commands registry of M2d predates it and keeps its own API — no premature
// abstraction forced, documented alignment decision).
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstdint>
#include <functional>
#include <map>
#include <memory>
#include <set>
#include <string>
#include <string_view>
#include <type_traits>
#include <utility>
#include <vector>

#include <avui/widget/widget.hpp>

namespace avui {

// Registration metadata (§6.5.1 item 1): factory, config schema, state
// version, capabilities, origin. Aggregate; members assigned explicitly
// (C++17 — no designated initializers, per the §6.5.2 sketch).
struct WidgetRegistration {
    // Stable external name usable as `type: <name>` in configuration
    // (lowercase hyphenated, e.g. "text-input"; AVUI-WID-002).
    std::string name;
    // Registered tag/type-registry spelling (§9.2.1: uppercase-leading);
    // derived from `name` when empty ("text-input" → "Text-input",
    // interpretation decision recorded in AGENTS_CONTEXT.md).
    std::string type_name;
    // Required bounded config-schema identifier
    // (normally "avui.widget/<name>.config/v1").
    std::string config_schema;
    // Self-contained JSON Schema fragment for the complete declarative widget
    // object. Null retains source compatibility for in-code-only registrations;
    // declarative stage 10 rejects a missing document (AVUI-WID-001/032).
    nlohmann::json config_schema_document;
    // Integer state version for avui.snapshot/v1 persistence (§6.5.1 item 3).
    // Version 0 declares "no persisted state"; per-widget payload versioning
    // and migration are governed by AVUI-WID-033 (ADR-0004).
    std::uint32_t state_version = 0;
    // Capability declarations (§6.5.1 item 5): name → "required" /
    // "preferred"; a preferred capability may name a fallback via a
    // "<name>_fallback" entry (e.g. {"unicode_fallback", "ascii"}).
    std::map<std::string, std::string> capabilities;
    // Persisted-state metadata (§6.5.1 item 7, ADR-0004): declared field
    // entries, the lowest supported payload version (default 1; 0 accepts the
    // pre-envelope legacy spelling via a registered migration step), and the
    // adjacent version-to-version migration chain. The chain is validated for
    // adjacency and completeness at registration — never at restore time.
    std::vector<WidgetPersistedField> persisted_fields;
    std::uint32_t minimum_state_version = 1;
    std::map<std::uint32_t,
             std::function<nlohmann::json(const nlohmann::json&)>>
        state_migrations;
    // Declarative tree metadata. These flags let an inert catalog snapshot
    // validate a custom type exactly as it validates a built-in without
    // invoking the factory (AVUI-WID-032/035).
    bool child_container = false;
    bool focusable = false;
    std::set<std::string> slots;
    // Registering authority for duplicate diagnostics ("core", "plugin:<id>",
    // "app", …).
    std::string origin;
    // Backward-compatible zero-argument prototype factory (the §6.5.2
    // custom-widget sketch). Built-ins use `configured_factory` so the M4
    // loader can preserve the validated widget ID, tags, and constraints.
    std::function<std::unique_ptr<Widget>()> factory;
    std::function<std::unique_ptr<Widget>(WidgetConfig)> configured_factory;
    // Explicit override request (§6.5.1: duplicate registration fails unless
    // an explicit override is requested).
    bool override_existing = false;
};

struct RegistrationResult {
    bool ok = false;
    std::string diagnostic; // empty on plain success; override notes land here
};

// Config-name validation: lowercase ASCII, hyphen-separated segments
// (`label`, `text-input`, `sparkline`).
bool valid_widget_name(std::string_view name) noexcept;
// Derive the tag/type-registry spelling (§9.2.1) from a config name.
std::string registered_type_spelling(std::string_view name);

class WidgetRegistry {
  public:
    // Register; duplicate names fail with a diagnostic identifying both
    // origins unless override_existing is set (§6.5.1, AVUI-WID-035). The
    // `type_name` spelling is derived when empty.
    RegistrationResult add(WidgetRegistration registration);
    const WidgetRegistration* lookup(std::string_view name) const;
    bool is_registered(std::string_view name) const {
        return lookup(name) != nullptr;
    }
    // Registration owning a tag/type-registry spelling; nullptr when no
    // registration declares that spelling (used by the widget-state capture
    // path to resolve the registered metadata of a mounted widget).
    const WidgetRegistration* lookup_by_type_name(
        std::string_view type_name) const;
    // Factory access for the future declarative loader (M4); nullptr when
    // the name is unregistered (the AVUI-WID-002 validation error case is
    // the loader's diagnostic).
    std::unique_ptr<Widget> create(std::string_view name) const;
    // Config-aware construction seam used by built-ins and the M4 loader.
    // A legacy zero-argument factory is still accepted and ignores config.
    std::unique_ptr<Widget> create(std::string_view name,
                                   WidgetConfig config) const;
    // Deterministic enumeration (sorted names).
    std::vector<std::string> names() const;
    std::size_t size() const noexcept { return by_name_.size(); }

  private:
    std::map<std::string, WidgetRegistration> by_name_; // sorted = deterministic
    std::map<std::string, WidgetRegistration> by_type_name_;
};

// The §6.5.2 sketch shape: `avui::registry::register_widget<T>(reg)`.
namespace registry {

// Process-default registry — the M4 declarative loader's entry point. Tests
// should prefer instance registries.
WidgetRegistry& default_widget_registry();

template <typename T>
RegistrationResult register_widget(WidgetRegistry& reg,
                                   WidgetRegistration registration) {
    static_assert(std::is_base_of<Widget, T>::value,
                  "register_widget<T>: T must derive from avui::Widget");
    if (!registration.factory && !registration.configured_factory) {
        if constexpr (std::is_constructible<T, WidgetConfig>::value) {
            const std::string type_name =
                registration.type_name.empty()
                    ? registered_type_spelling(registration.name)
                    : registration.type_name;
            registration.configured_factory =
                [type_name](WidgetConfig config) {
                    if (config.type_name.empty() ||
                        config.type_name == "Widget") {
                        config.type_name = type_name;
                    }
                    return std::make_unique<T>(std::move(config));
                };
        } else {
            static_assert(std::is_default_constructible<T>::value,
                          "register_widget<T>: T must accept WidgetConfig or "
                          "be default constructible");
            registration.factory = [] { return std::make_unique<T>(); };
        }
    }
    return reg.add(std::move(registration));
}

template <typename T>
RegistrationResult register_widget(WidgetRegistration registration) {
    return register_widget<T>(default_widget_registry(),
                              std::move(registration));
}

} // namespace registry

} // namespace avui
