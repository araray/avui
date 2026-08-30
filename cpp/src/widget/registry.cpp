// Widget registry implementation (AVUI-WID-002, file 05 §6.5.1).
#include <avui/widget/registry.hpp>

#include <cctype>
#include <optional>

namespace avui {
namespace {

constexpr std::size_t kMaxRegistrationText = 256;
constexpr std::size_t kMaxCapabilityDeclarations = 64;

bool valid_type_name(std::string_view name) noexcept {
    if (name.empty() || name.size() > kMaxRegistrationText ||
        name.front() < 'A' || name.front() > 'Z') {
        return false;
    }
    for (const char ch : name) {
        const bool alpha = (ch >= 'A' && ch <= 'Z') ||
                           (ch >= 'a' && ch <= 'z');
        if (!alpha && (ch < '0' || ch > '9') && ch != '-') {
            return false;
        }
    }
    return true;
}

bool valid_capability_name(std::string_view name) noexcept {
    if (name.empty() || name.size() > kMaxRegistrationText ||
        name.front() < 'a' || name.front() > 'z') {
        return false;
    }
    for (const char ch : name) {
        const bool alpha = ch >= 'a' && ch <= 'z';
        const bool digit = ch >= '0' && ch <= '9';
        if (!alpha && !digit && ch != '.' && ch != '_' && ch != '-') {
            return false;
        }
    }
    return true;
}

bool valid_slot_name(std::string_view name) noexcept {
    if (name.empty() || name.size() > 128 ||
        !((name.front() >= 'A' && name.front() <= 'Z') ||
          (name.front() >= 'a' && name.front() <= 'z'))) {
        return false;
    }
    for (const char ch : name) {
        const bool alpha = (ch >= 'A' && ch <= 'Z') ||
                           (ch >= 'a' && ch <= 'z');
        const bool digit = ch >= '0' && ch <= '9';
        if (!alpha && !digit && ch != '.' && ch != '_' && ch != '-' &&
            ch != '/') {
            return false;
        }
    }
    return true;
}

std::optional<std::string>
invalid_capability_declaration(
    const std::map<std::string, std::string>& capabilities) {
    if (capabilities.size() > kMaxCapabilityDeclarations) {
        return "declares more than " +
               std::to_string(kMaxCapabilityDeclarations) +
               " capability entries";
    }
    for (const auto& [name, requirement] : capabilities) {
        if (!valid_capability_name(name)) {
            return "has invalid capability name '" + name + "'";
        }
        constexpr std::string_view suffix = "_fallback";
        const bool fallback =
            name.size() > suffix.size() &&
            name.compare(name.size() - suffix.size(), suffix.size(), suffix) ==
                0;
        if (!fallback) {
            if (requirement != "required" && requirement != "preferred") {
                return "capability '" + name +
                       "' must be marked 'required' or 'preferred'";
            }
            continue;
        }
        const std::string primary = name.substr(0, name.size() - suffix.size());
        const auto declaration = capabilities.find(primary);
        if (declaration == capabilities.end() ||
            declaration->second != "preferred") {
            return "fallback '" + name +
                   "' requires a matching preferred capability '" + primary +
                   "'";
        }
        if (!valid_capability_name(requirement)) {
            return "fallback '" + name +
                   "' must name a stable degraded renderer";
        }
    }
    return std::nullopt;
}

} // namespace

bool valid_widget_name(std::string_view name) noexcept {
    // Lowercase ASCII, hyphen-separated segments, each starting alnum.
    if (name.empty() || name.size() > kMaxRegistrationText ||
        name.front() == '-' || name.back() == '-') {
        return false;
    }
    bool last_was_hyphen = false;
    for (const char ch : name) {
        const auto c = static_cast<unsigned char>(ch);
        if (ch == '-') {
            if (last_was_hyphen) {
                return false;
            }
            last_was_hyphen = true;
        } else if (std::islower(c) != 0 || std::isdigit(c) != 0) {
            last_was_hyphen = false;
        } else {
            return false;
        }
    }
    return true;
}

std::string registered_type_spelling(std::string_view name) {
    // §9.2.1 type-name = ALPHA-UPPER *( ALPHA / DIGIT / "-" ): uppercase
    // the first character of the config name (recorded interpretation).
    std::string out(name);
    if (!out.empty()) {
        out[0] = static_cast<char>(
            std::toupper(static_cast<unsigned char>(out[0])));
    }
    return out;
}

RegistrationResult WidgetRegistry::add(WidgetRegistration registration) {
    if (!valid_widget_name(registration.name)) {
        return {false, "widget.registry.name: '" + registration.name +
                           "' is not a valid widget type name (lowercase "
                           "hyphenated, e.g. 'text-input') (AVUI-WID-002)"};
    }
    if (registration.factory == nullptr &&
        registration.configured_factory == nullptr) {
        return {false, "widget.registry.factory: '" + registration.name +
                           "' registers no factory (AVUI-WID-002)"};
    }
    if (registration.type_name.empty()) {
        registration.type_name = registered_type_spelling(registration.name);
    }
    if (!valid_type_name(registration.type_name)) {
        return {false, "widget.registry.type-name: '" + registration.name +
                           "' has invalid registered type spelling '" +
                           registration.type_name + "'"};
    }
    if (registration.config_schema.empty() ||
        registration.config_schema.size() > kMaxRegistrationText) {
        return {false, "widget.registry.config-schema: '" +
                           registration.name +
                           "' must declare a bounded config-schema id"};
    }
    if (registration.origin.empty() ||
        registration.origin.size() > kMaxRegistrationText) {
        return {false, "widget.registry.origin: '" + registration.name +
                           "' must declare a bounded registration origin"};
    }
    if (const auto invalid =
            invalid_capability_declaration(registration.capabilities)) {
        return {false, "widget.registry.capabilities: '" +
                           registration.name + "' " + *invalid};
    }
    for (const std::string& slot : registration.slots) {
        if (!valid_slot_name(slot)) {
            return {false, "widget.registry.slot: '" + registration.name +
                               "' declares invalid slot name '" + slot + "'"};
        }
    }
    if (!registration.config_schema_document.is_null()) {
        if (!registration.config_schema_document.is_object()) {
            return {false, "widget.registry.config-schema: '" +
                               registration.name +
                               "' schema document must be an object"};
        }
        const auto identifier = registration.config_schema_document.find("$id");
        if (registration.config_schema.empty() ||
            identifier == registration.config_schema_document.end() ||
            !identifier->is_string() ||
            identifier->get<std::string>() != registration.config_schema) {
            return {false, "widget.registry.config-schema: '" +
                               registration.name +
                               "' document $id must equal registered id '" +
                               registration.config_schema + "'"};
        }
    }
    const auto it = by_name_.find(registration.name);
    if (it != by_name_.end()) {
        // Duplicate registration fails unless an explicit override is
        // requested; the diagnostics identify both origins (§6.5.1,
        // AVUI-WID-035).
        const std::string both = "existing origin '" + it->second.origin +
                                 "', incoming origin '" + registration.origin +
                                 "'";
        if (!registration.override_existing) {
            return {false, "widget.registry.duplicate: '" + registration.name +
                               "' is already registered (" + both + ")"};
        }
        RegistrationResult result{true, "widget.registry.override: '" +
                                           registration.name +
                                           "' registration replaced (" + both +
                                           ")"};
        it->second = std::move(registration);
        return result;
    }
    by_name_.emplace(registration.name, std::move(registration));
    return {true, {}};
}

const WidgetRegistration* WidgetRegistry::lookup(std::string_view name) const {
    const auto it = by_name_.find(std::string(name));
    return it == by_name_.end() ? nullptr : &it->second;
}

std::unique_ptr<Widget> WidgetRegistry::create(std::string_view name) const {
    const WidgetRegistration* r = lookup(name);
    if (r == nullptr) {
        return nullptr;
    }
    const auto factory = r->factory;
    const auto configured_factory = r->configured_factory;
    if (factory) {
        return factory();
    }
    WidgetConfig config;
    config.id = std::string(name) + "-prototype";
    return configured_factory(std::move(config));
}

std::unique_ptr<Widget> WidgetRegistry::create(std::string_view name,
                                               WidgetConfig config) const {
    const WidgetRegistration* r = lookup(name);
    if (r == nullptr) {
        return nullptr;
    }
    const auto configured_factory = r->configured_factory;
    const auto factory = r->factory;
    if (configured_factory) {
        return configured_factory(std::move(config));
    }
    return factory();
}

std::vector<std::string> WidgetRegistry::names() const {
    std::vector<std::string> out;
    out.reserve(by_name_.size());
    for (const auto& [name, unused] : by_name_) {
        (void)unused;
        out.push_back(name);
    }
    return out;
}

namespace registry {

WidgetRegistry& default_widget_registry() {
    static WidgetRegistry instance;
    return instance;
}

} // namespace registry

} // namespace avui
