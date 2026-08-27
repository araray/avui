// Provider type registry implementation — Table 7.7 (AVUI-DAT-010).
#include <avui/data/registry.hpp>

#include <utility>

#include <avui/data/providers.hpp>

namespace avui::data {

bool valid_provider_type_name(std::string_view name) noexcept {
    // Lowercase ASCII, hyphen-separated segments (the AVUI-WID-002 rule).
    if (name.empty() || name.front() == '-' || name.back() == '-') {
        return false;
    }
    for (const char c : name) {
        const bool lower = c >= 'a' && c <= 'z';
        const bool digit = c >= '0' && c <= '9';
        if (!lower && !digit && c != '-') {
            return false;
        }
    }
    return true;
}

ProviderRegistrationResult
ProviderRegistry::add(ProviderRegistration registration) {
    ProviderRegistrationResult result;
    if (!valid_provider_type_name(registration.name)) {
        result.diagnostic =
            "invalid provider type name '" + registration.name + "'";
        return result;
    }
    const auto it = by_name_.find(registration.name);
    if (it != by_name_.end() && !registration.override_existing) {
        // The §6.5.1 duplicate rule, applied to providers (Table 7.7).
        result.diagnostic = "provider type '" + registration.name +
                            "' already registered by '" + it->second.origin +
                            "' (duplicate origin '" + registration.origin +
                            "'); pass override_existing to replace";
        return result;
    }
    if (it != by_name_.end()) {
        result.diagnostic = "provider type '" + registration.name +
                            "' overridden (was '" + it->second.origin +
                            "', now '" + registration.origin + "')";
    }
    by_name_[registration.name] = std::move(registration);
    result.ok = true;
    return result;
}

const ProviderRegistration*
ProviderRegistry::lookup(std::string_view name) const {
    const auto it = by_name_.find(std::string(name));
    return it == by_name_.end() ? nullptr : &it->second;
}

std::unique_ptr<Provider>
ProviderRegistry::create(std::string_view name, ProviderConfig config,
                         const nlohmann::json& type_config) const {
    const ProviderRegistration* reg = lookup(name);
    if (reg == nullptr) {
        // Unregistered name = validation error (AVUI-WID-002 analogue);
        // never an arbitrary import.
        throw ProviderError("-", "create (unregistered provider type)",
                            std::string(name));
    }
    if (!reg->factory) {
        throw ProviderError(
            "-",
            "create (type '" + std::string(name) +
                "' is constructible only from code; status: " + reg->status +
                ")",
            std::string(name));
    }
    return reg->factory(std::move(config), type_config);
}

std::vector<std::string> ProviderRegistry::names() const {
    std::vector<std::string> out;
    out.reserve(by_name_.size());
    for (const auto& [name, reg] : by_name_) {
        out.push_back(name);
    }
    return out;
}

namespace {

[[noreturn]] void stub(const char* type, const char* why) {
    throw ProviderError("-", std::string("create (stub: ") + why + ")", type);
}

// Provisional type-config parsing (the M4 loader owns the real
// `avui.provider/<type>.config/v1` schemas, file 07). Required keys are
// validated here; unknown keys are ignored until the schema lands.

std::string require_config_string(const nlohmann::json& tc,
                                  const char* key, const char* type) {
    const auto it = tc.find(key);
    if (it == tc.end() || !it->is_string()) {
        throw ProviderError(
            "-", std::string("configure (missing string key '") + key + "')",
            type);
    }
    return it->get<std::string>();
}

TestStep::Kind test_step_kind_from_string(const std::string& s,
                                          const char* type) {
    static const std::pair<const char*, TestStep::Kind> kKinds[] = {
        {"value", TestStep::Kind::EmitValue},
        {"degraded", TestStep::Kind::EmitDegraded},
        {"error", TestStep::Kind::EmitError},
        {"timeout", TestStep::Kind::Timeout},
        {"mid-stream-kill", TestStep::Kind::MidStreamKill},
        {"overflow", TestStep::Kind::Overflow},
        {"flood", TestStep::Kind::Flood},
        {"gap", TestStep::Kind::SequenceGap},
        {"wait", TestStep::Kind::Wait},
    };
    for (const auto& [name, kind] : kKinds) {
        if (s == name) {
            return kind;
        }
    }
    throw ProviderError("-", "configure (unknown test step kind '" + s + "')",
                        type);
}

} // namespace

ProviderRegistry make_core_provider_registry() {
    ProviderRegistry reg;
    const auto add = [&reg](ProviderRegistration r) {
        reg.add(std::move(r)); // core registration never conflicts
    };

    add(ProviderRegistration{
        "static", ProviderMode::Pull, false, "replace", false, "core",
        "implemented",
        [](ProviderConfig config, const nlohmann::json& tc) {
            if (!tc.contains("value")) {
                throw ProviderError(
                    "-", "configure (static requires a 'value' key)",
                    "static");
            }
            return std::make_unique<StaticProvider>(std::move(config),
                                                    tc.at("value"));
        }});

    add(ProviderRegistration{
        "callable", ProviderMode::Pull, false, "replace", false, "core",
        "code-only (serialized callables are never accepted, AVUI-DAT-010)",
        nullptr});

    add(ProviderRegistration{
        "timer", ProviderMode::Push, false, "replace", false, "core",
        "implemented",
        [](ProviderConfig config, const nlohmann::json&) {
            return std::make_unique<TimerProvider>(std::move(config));
        }});

    add(ProviderRegistration{
        "file", ProviderMode::Pull, true, "replace", false, "core",
        "implemented",
        [](ProviderConfig config, const nlohmann::json& tc) {
            const std::string path =
                require_config_string(tc, "path", "file");
            const std::string mode =
                tc.contains("mode") ? require_config_string(tc, "mode", "file")
                                    : "read";
            std::uint64_t max_bytes = FileProvider::kDefaultMaxBytes;
            if (const auto it = tc.find("max_bytes");
                it != tc.end() && it->is_number_unsigned()) {
                max_bytes = it->get<std::uint64_t>();
            }
            if (mode == "read") {
                return std::make_unique<FileProvider>(
                    std::move(config), path, FileProvider::Mode::Read,
                    max_bytes);
            }
            if (mode == "tail") {
                return std::make_unique<FileProvider>(
                    std::move(config), path, FileProvider::Mode::Tail,
                    max_bytes);
            }
            throw ProviderError(
                "-", "configure (file mode must be 'read' or 'tail')",
                "file");
        }});

    add(ProviderRegistration{"command", ProviderMode::Pull, false, "replace",
                             false, "core",
                             "stub: requires the process layer (M3c, "
                             "AVUI-DAT-012…020)",
                             [](ProviderConfig, const nlohmann::json&)
                                 -> std::unique_ptr<Provider> {
                                 stub("command",
                                      "requires the process layer (M3c)");
                             }});

    add(ProviderRegistration{"command-stream", ProviderMode::Push, false,
                             "append", false, "core",
                             "stub: requires the process layer (M3c, "
                             "AVUI-DAT-012…020)",
                             [](ProviderConfig, const nlohmann::json&)
                                 -> std::unique_ptr<Provider> {
                                 stub("command-stream",
                                      "requires the process layer (M3c)");
                             }});

    add(ProviderRegistration{"system", ProviderMode::Pull, false, "replace",
                             false, "core",
                             "stub: platform counter API surface is staged "
                             "for M3c",
                             [](ProviderConfig, const nlohmann::json&)
                                 -> std::unique_ptr<Provider> {
                                 stub("system",
                                      "platform API surface staged for M3c");
                             }});

    // optional-capability rows [RAT §8]: registered as TODO stubs; valid
    // only when the declared capability profile enables them.
    add(ProviderRegistration{"http", ProviderMode::Pull, false, "replace",
                             true, "core",
                             "stub: optional-capability provider not "
                             "implemented (TODO spec files 10/14)",
                             [](ProviderConfig, const nlohmann::json&)
                                 -> std::unique_ptr<Provider> {
                                 stub("http",
                                      "optional-capability, not implemented");
                             }});
    add(ProviderRegistration{"stream-socket", ProviderMode::Push, false,
                             "append", true, "core",
                             "stub: optional-capability provider not "
                             "implemented (TODO spec files 10/14)",
                             [](ProviderConfig, const nlohmann::json&)
                                 -> std::unique_ptr<Provider> {
                                 stub("stream-socket",
                                      "optional-capability, not implemented");
                             }});

    add(ProviderRegistration{
        "channel", ProviderMode::Push, false, "append", false, "core",
        "code-only (needs the application ChannelHub; config wiring M4)",
        nullptr});

    add(ProviderRegistration{
        "combined", ProviderMode::Push, true, "declared", false, "core",
        "code-only (needs provider-manager access; config wiring M4)",
        nullptr});

    add(ProviderRegistration{
        "test", ProviderMode::Push, true, "declared", false, "core",
        "implemented",
        [](ProviderConfig config, const nlohmann::json& tc) {
            std::vector<TestStep> steps;
            const auto it = tc.find("steps");
            if (it != tc.end()) {
                if (!it->is_array()) {
                    throw ProviderError(
                        "-", "configure (test 'steps' must be an array)",
                        "test");
                }
                for (const auto& js : *it) {
                    TestStep step;
                    if (const auto d = js.find("delay_ms");
                        d != js.end() && d->is_number_integer()) {
                        step.delay_ms = d->get<std::int64_t>();
                    }
                    step.kind = test_step_kind_from_string(
                        js.contains("kind") && js.at("kind").is_string()
                            ? js.at("kind").get<std::string>()
                            : "value",
                        "test");
                    if (const auto v = js.find("value"); v != js.end()) {
                        step.value = *v;
                    }
                    if (const auto e = js.find("error");
                        e != js.end() && e->is_string()) {
                        step.error = e->get<std::string>();
                    }
                    if (const auto c = js.find("count");
                        c != js.end() && c->is_number_unsigned()) {
                        step.count = c->get<std::uint64_t>();
                    }
                    if (const auto x = js.find("exit_code");
                        x != js.end() && x->is_number_integer()) {
                        step.exit_code = x->get<int>();
                    }
                    steps.push_back(std::move(step));
                }
            }
            const bool repeat = tc.contains("repeat") && tc.at("repeat").is_boolean()
                                    ? tc.at("repeat").get<bool>()
                                    : false;
            return std::make_unique<TestProvider>(std::move(config),
                                                  std::move(steps), repeat);
        }});

    return reg;
}

} // namespace avui::data
