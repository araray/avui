// Provider type registry implementation — Table 7.7 (AVUI-DAT-010).
#include <avui/data/registry.hpp>

#include <algorithm>
#include <limits>
#include <set>
#include <utility>

#include <avui/data/command.hpp>
#include <avui/data/providers.hpp>
#include <avui/text/sanitize.hpp>
#include <avui/text/utf8.hpp>

namespace avui::data {
namespace {

constexpr std::size_t kMaxProviderTypeNameBytes = 256;
constexpr std::size_t kMaxProviderRegistrationTextBytes = 256;
constexpr std::size_t kMaxProviderRegistrations = 256;
constexpr std::size_t kMaxProviderDiagnosticBytes = 1'024;
constexpr std::size_t kMaxProviderDiagnosticScanBytes = 4'096;
constexpr std::size_t kMaxTestSteps = 65'536;
constexpr std::uint64_t kMaxTestCount = 65'536;

bool bounded_registration_text(std::string_view value,
                               bool empty = false) noexcept {
    return (empty || !value.empty()) &&
           value.size() <= kMaxProviderRegistrationTextBytes &&
           value.find('\0') == std::string_view::npos &&
           text::is_valid_utf8(value);
}

std::string bounded_safe_diagnostic(std::string_view value) {
    const std::string_view prefix = value.substr(
        0, std::min(value.size(), kMaxProviderDiagnosticScanBytes));
    std::string output = text::sanitize(prefix);
    std::replace(output.begin(), output.end(), '\n', ' ');
    if (output.empty()) {
        return "provider factory failed";
    }
    if (output.size() <= kMaxProviderDiagnosticBytes) {
        return output;
    }
    constexpr std::string_view marker = "\xe2\x80\xa6";
    output.resize(kMaxProviderDiagnosticBytes - marker.size());
    while (!output.empty() && !text::is_valid_utf8(output)) {
        output.pop_back();
    }
    output.append(marker);
    return output;
}

bool valid_provider_mode(ProviderMode mode) noexcept {
    return mode == ProviderMode::Pull || mode == ProviderMode::Push;
}

} // namespace

bool valid_provider_type_name(std::string_view name) noexcept {
    // Lowercase ASCII, hyphen-separated segments (the AVUI-WID-002 rule).
    if (name.empty() || name.size() > kMaxProviderTypeNameBytes ||
        name.front() == '-' || name.back() == '-') {
        return false;
    }
    bool last_was_hyphen = false;
    for (const char c : name) {
        const bool lower = c >= 'a' && c <= 'z';
        const bool digit = c >= '0' && c <= '9';
        if (!lower && !digit && c != '-') {
            return false;
        }
        if (c == '-') {
            if (last_was_hyphen) {
                return false;
            }
            last_was_hyphen = true;
        } else {
            last_was_hyphen = false;
        }
    }
    return true;
}

ProviderRegistrationResult
ProviderRegistry::add(ProviderRegistration registration) {
    ProviderRegistrationResult result;
    if (!valid_provider_type_name(registration.name)) {
        result.diagnostic = "provider.registry.name: invalid bounded lowercase "
                            "hyphen-separated provider type name";
        return result;
    }
    if (!valid_provider_mode(registration.mode)) {
        result.diagnostic =
            "provider.registry.mode: provider mode must be pull or push";
        return result;
    }
    if (registration.default_merge != "replace" &&
        registration.default_merge != "append" &&
        registration.default_merge != "declared") {
        result.diagnostic = "provider.registry.merge: default merge must be "
                            "replace, append, or declared";
        return result;
    }
    if (!bounded_registration_text(registration.origin)) {
        result.diagnostic =
            "provider.registry.origin: origin must be bounded valid text";
        return result;
    }
    if (!bounded_registration_text(registration.status)) {
        result.diagnostic =
            "provider.registry.status: status must be bounded valid text";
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
    if (it == by_name_.end() && by_name_.size() >= kMaxProviderRegistrations) {
        result.diagnostic =
            "provider.registry.limit: registry is at its 256-entry bound";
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
    if (!valid_provider_type_name(name)) {
        return nullptr;
    }
    const auto it = by_name_.find(std::string(name));
    return it == by_name_.end() ? nullptr : &it->second;
}

std::unique_ptr<Provider>
ProviderRegistry::create(std::string_view name, ProviderConfig config,
                         const nlohmann::json& type_config,
                         ProviderFactoryServices services) const {
    const std::string requested_id = config.id;
    if (!valid_provider_type_name(name)) {
        throw ProviderError("-", "create (invalid provider type name)",
                            requested_id);
    }
    const ProviderRegistration* reg = lookup(name);
    if (reg == nullptr) {
        // Unregistered name = validation error (AVUI-WID-002 analogue);
        // never an arbitrary import.
        throw ProviderError("-", "create (unregistered provider type)",
                            std::string(name));
    }
    const auto factory = reg->factory;
    if (!factory) {
        throw ProviderError(
            "-",
            "create (type '" + std::string(name) +
                "' is constructible only from code; status: " + reg->status +
                ")",
            std::string(name));
    }
    try {
        std::unique_ptr<Provider> created =
            factory(std::move(config), type_config, std::move(services));
        if (!created) {
            throw ProviderError(
                "-", "create (provider factory returned null)", requested_id);
        }
        return created;
    } catch (const ProviderError&) {
        throw;
    } catch (const std::exception& error) {
        throw ProviderError(
            "-", "create (provider factory failed: " +
                     bounded_safe_diagnostic(error.what()) + ")",
            requested_id);
    } catch (...) {
        throw ProviderError("-", "create (provider factory failed)",
                            requested_id);
    }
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

// Low-level type-config construction. The declarative pipeline performs the
// complete shared schema pass first; these guards retain safe direct-API
// behavior and enforce the semantic fields needed by each factory.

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
        {"spawn-failure", TestStep::Kind::SpawnFailure},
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

std::uint64_t require_test_uint(const nlohmann::json& value,
                                const char* field,
                                std::uint64_t maximum) {
    std::uint64_t selected = 0;
    if (value.is_number_unsigned()) {
        selected = value.get<std::uint64_t>();
    } else if (value.is_number_integer()) {
        const std::int64_t signed_value = value.get<std::int64_t>();
        if (signed_value < 0) {
            throw ProviderError(
                "-", "configure (test step " + std::string(field) +
                         " must be a non-negative integer)",
                "test");
        }
        selected = static_cast<std::uint64_t>(signed_value);
    } else {
        throw ProviderError(
            "-", "configure (test step " + std::string(field) +
                     " must be a non-negative integer)",
            "test");
    }
    if (selected > maximum) {
        throw ProviderError(
            "-", "configure (test step " + std::string(field) +
                     " exceeds its supported range)",
            "test");
    }
    return selected;
}

std::int64_t require_test_int(const nlohmann::json& value,
                              const char* field,
                              std::int64_t minimum,
                              std::int64_t maximum) {
    std::int64_t selected = 0;
    if (value.is_number_unsigned()) {
        const std::uint64_t unsigned_value = value.get<std::uint64_t>();
        if (unsigned_value > static_cast<std::uint64_t>(maximum)) {
            throw ProviderError(
                "-", "configure (test step " + std::string(field) +
                         " exceeds its supported range)",
                "test");
        }
        selected = static_cast<std::int64_t>(unsigned_value);
    } else if (value.is_number_integer()) {
        selected = value.get<std::int64_t>();
    } else {
        throw ProviderError(
            "-", "configure (test step " + std::string(field) +
                     " must be an integer)",
            "test");
    }
    if (selected < minimum || selected > maximum) {
        throw ProviderError(
            "-", "configure (test step " + std::string(field) +
                     " exceeds its supported range)",
            "test");
    }
    return selected;
}

ParserSpec parser_spec_from_provider_config(const nlohmann::json& tc) {
    ParserSpec spec;
    const auto parser = tc.find("parser");
    if (parser == tc.end()) {
        return spec;
    }
    if (!parser->is_object()) {
        throw ProviderError("-", "configure ('parser' must be an object)",
                            "provider");
    }
    if (const auto kind = parser->find("kind"); kind != parser->end()) {
        if (!kind->is_string()) {
            throw ProviderError(
                "-", "configure ('parser.kind' must be a string)",
                "provider");
        }
        spec.kind = kind->get<std::string>();
    } else {
        spec.kind = "raw";
    }
    spec.options = *parser;
    spec.options.erase("kind");
    if (const auto keep_raw = parser->find("keep_raw");
        keep_raw != parser->end()) {
        if (!keep_raw->is_boolean()) {
            throw ProviderError(
                "-", "configure ('parser.keep_raw' must be boolean)",
                "provider");
        }
        spec.keep_raw = keep_raw->get<bool>();
        spec.options.erase("keep_raw");
    }
    return spec;
}

// Provisional command-spec parsing (the M4 loader owns the real
// `avui.provider/command.config/v1` schema, file 07). The three execution
// forms of §7.3.1: argv list (default), cmd string (shlex tokenized at
// config time — metacharacters are config errors, AVUI-DAT-012), shell:
// true (trusted escape hatch, AVUI-CFG-001).
} // namespace

CommandSpec command_spec_from_provider_config(const nlohmann::json& tc,
                                              ProviderConfig& config,
                                              const char* type) {
    CommandSpec spec;
    bool shell = false;
    if (const auto it = tc.find("shell"); it != tc.end()) {
        if (!it->is_boolean()) {
            throw ProviderError(
                "-", "configure ('shell' must be a boolean)", type);
        }
        shell = it->get<bool>();
    }
    const bool has_argv = tc.contains("argv");
    const bool has_cmd = tc.contains("cmd");
    const bool has_command = tc.contains("command");
    if (shell) {
        if (has_argv || static_cast<int>(has_cmd) +
                            static_cast<int>(has_command) != 1) {
            throw ProviderError(
                "-", "configure (shell command requires exactly one of "
                     "'cmd' or 'command' and forbids 'argv')",
                type);
        }
    } else if (static_cast<int>(has_argv) + static_cast<int>(has_cmd) != 1 ||
               has_command) {
        throw ProviderError(
            "-", "configure (non-shell command requires exactly one of "
                 "'argv' or 'cmd')",
            type);
    }

    if (const auto it = tc.find("argv"); it != tc.end() && !shell) {
        if (!it->is_array()) {
            throw ProviderError("-", "configure ('argv' must be an array)",
                                type);
        }
        for (const auto& a : *it) {
            if (!a.is_string()) {
                throw ProviderError(
                    "-", "configure ('argv' elements must be strings)", type);
            }
            spec.argv.push_back(a.get<std::string>());
        }
    } else if (tc.contains("cmd") && !shell) {
        // cmd string: POSIX-shlex tokenization at parse time, then executed
        // EXACTLY like argv, without a shell (§7.3.1 form 2).
        std::vector<std::string> tokens;
        TokenizeError error;
        if (!shlex_split(require_config_string(tc, "cmd", type), tokens,
                         error)) {
            throw ProviderError(
                "-",
                "configure (cmd tokenization: " + error.message + " at " +
                    std::to_string(error.position) + ")",
                type);
        }
        spec.argv = std::move(tokens);
    }
    if (shell) {
        spec.shell = true;
        spec.shell_command = tc.contains("cmd")
                                 ? require_config_string(tc, "cmd", type)
                                 : require_config_string(tc, "command", type);
    }
    if (tc.contains("cwd")) {
        spec.cwd = require_config_string(tc, "cwd", type);
    }
    if (const auto it = tc.find("env"); it != tc.end()) {
        if (!it->is_object()) {
            throw ProviderError("-", "configure ('env' must be an object)",
                                type);
        }
        for (const auto& [key, value] : it->items()) {
            if (!value.is_string()) {
                throw ProviderError(
                    "-", "configure ('env' values must be strings)", type);
            }
            spec.env[key] = value.get<std::string>();
        }
    }
    if (const auto it = tc.find("env_clear"); it != tc.end()) {
        if (!it->is_boolean()) {
            throw ProviderError(
                "-", "configure ('env_clear' must be a boolean)", type);
        }
        spec.env_clear = it->get<bool>();
    }
    if (const auto it = tc.find("max_output"); it != tc.end()) {
        std::uint64_t value = 0;
        if (it->is_number_unsigned()) {
            value = it->get<std::uint64_t>();
        } else if (it->is_number_integer()) {
            const std::int64_t signed_value = it->get<std::int64_t>();
            if (signed_value > 0) {
                value = static_cast<std::uint64_t>(signed_value);
            }
        }
        if (value == 0 ||
            value > static_cast<std::uint64_t>(
                        std::numeric_limits<std::int64_t>::max())) {
            throw ProviderError(
                "-", "configure ('max_output' must be a positive int64)",
                type);
        }
        spec.max_output = value;
    }
    if (const auto it = tc.find("stderr"); it != tc.end()) {
        if (!it->is_string()) {
            throw ProviderError(
                "-", "configure ('stderr' must be a string)", type);
        }
        if (!stderr_disposition_from_string(it->get<std::string>(),
                                            spec.stderr_mode)) {
            throw ProviderError(
                "-", "configure (stderr must be capture|log|merge|ignore)",
                type);
        }
    }
    if (const auto it = tc.find("ok_exit_codes"); it != tc.end()) {
        if (!it->is_array() || it->empty()) {
            throw ProviderError(
                "-", "configure ('ok_exit_codes' must be a non-empty array)",
                type);
        }
        spec.ok_exit_codes.clear();
        std::set<int> seen;
        for (const auto& c : *it) {
            std::int64_t value = 0;
            if (c.is_number_unsigned()) {
                const std::uint64_t unsigned_value = c.get<std::uint64_t>();
                if (unsigned_value >
                    static_cast<std::uint64_t>(
                        std::numeric_limits<int>::max())) {
                    throw ProviderError(
                        "-", "configure ('ok_exit_codes' entries must fit "
                             "an int)",
                        type);
                }
                value = static_cast<std::int64_t>(unsigned_value);
            } else if (c.is_number_integer()) {
                value = c.get<std::int64_t>();
                if (value < std::numeric_limits<int>::min() ||
                    value > std::numeric_limits<int>::max()) {
                    throw ProviderError(
                        "-", "configure ('ok_exit_codes' entries must fit "
                             "an int)",
                        type);
                }
            } else {
                throw ProviderError(
                    "-", "configure ('ok_exit_codes' entries must be "
                         "integers)",
                    type);
            }
            const int selected = static_cast<int>(value);
            if (!seen.insert(selected).second) {
                throw ProviderError(
                    "-", "configure ('ok_exit_codes' entries must be "
                         "unique)",
                    type);
            }
            spec.ok_exit_codes.push_back(selected);
        }
    }
    if (const auto it = tc.find("kill_grace_ms"); it != tc.end()) {
        std::int64_t value = -1;
        if (it->is_number_unsigned()) {
            const std::uint64_t unsigned_value = it->get<std::uint64_t>();
            if (unsigned_value <= static_cast<std::uint64_t>(
                                      std::numeric_limits<std::int64_t>::max())) {
                value = static_cast<std::int64_t>(unsigned_value);
            }
        } else if (it->is_number_integer()) {
            value = it->get<std::int64_t>();
        }
        if (value < 0) {
            throw ProviderError(
                "-", "configure ('kill_grace_ms' must be a non-negative "
                     "int64)",
                type);
        }
        spec.kill_grace_ms = value;
    }
    if (const auto it = tc.find("encoding"); it != tc.end()) {
        spec.encoding = require_config_string(tc, "encoding", type);
    }
    if (const auto it = tc.find("errors"); it != tc.end()) {
        spec.errors = require_config_string(tc, "errors", type);
    }
    if (const auto it = tc.find("overlap"); it != tc.end()) {
        if (!it->is_string()) {
            throw ProviderError(
                "-", "configure ('overlap' must be a string)", type);
        }
        const std::string o = it->get<std::string>();
        if (o == "skip") {
            config.overlap = OverlapPolicy::Skip;
        } else if (o == "queue") {
            config.overlap = OverlapPolicy::Queue;
        } else if (o == "parallel") {
            config.overlap = OverlapPolicy::Parallel;
        } else if (o == "kill") {
            config.overlap = OverlapPolicy::Kill;
        } else {
            throw ProviderError(
                "-", "configure (overlap must be skip|queue|parallel|kill)",
                type);
        }
    }
    if (const auto it = tc.find("max_parallel"); it != tc.end()) {
        std::uint64_t value = 0;
        if (it->is_number_unsigned()) {
            value = it->get<std::uint64_t>();
        } else if (it->is_number_integer()) {
            const std::int64_t signed_value = it->get<std::int64_t>();
            if (signed_value > 0) {
                value = static_cast<std::uint64_t>(signed_value);
            }
        }
        if (value == 0 ||
            value > std::numeric_limits<std::uint32_t>::max()) {
            throw ProviderError(
                "-", "configure ('max_parallel' must be a positive 32-bit "
                     "integer)",
                type);
        }
        spec.max_parallel = static_cast<std::uint32_t>(value);
    }
    if (const auto it = tc.find("sandbox_hook"); it != tc.end()) {
        spec.sandbox_hook = require_config_string(tc, "sandbox_hook", type);
    }
    spec.parser = parser_spec_from_provider_config(tc);
    return spec;
}

ProviderRegistry make_core_provider_registry() {
    ProviderRegistry reg;
    const auto add = [&reg](ProviderRegistration r) {
        reg.add(std::move(r)); // core registration never conflicts
    };

    add(ProviderRegistration{
        "static", ProviderMode::Pull, false, "replace", false, "core",
        "implemented",
        [](ProviderConfig config, const nlohmann::json& tc,
           ProviderFactoryServices) {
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
        [](ProviderConfig config, const nlohmann::json&,
           ProviderFactoryServices) {
            return std::make_unique<TimerProvider>(std::move(config));
        }});

    add(ProviderRegistration{
        "file", ProviderMode::Pull, true, "replace", false, "core",
        "implemented",
        [](ProviderConfig config, const nlohmann::json& tc,
           ProviderFactoryServices services) {
            FileSpec spec;
            spec.path = require_config_string(tc, "path", "file");
            const std::string mode =
                tc.contains("mode") ? require_config_string(tc, "mode", "file")
                                    : "read";
            spec.mode = mode == "tail" ? FileMode::Tail : FileMode::Read;
            if (mode != "read" && mode != "tail") {
                throw ProviderError(
                    "-", "configure (file mode must be 'read' or 'tail')",
                    "file");
            }
            if (const auto it = tc.find("max_bytes");
                it != tc.end() &&
                (it->is_number_unsigned() || it->is_number_integer())) {
                spec.max_bytes = it->get<std::uint64_t>();
            }
            spec.parser = parser_spec_from_provider_config(tc);
            if (const auto it = tc.find("encoding"); it != tc.end()) {
                spec.encoding = require_config_string(tc, "encoding", "file");
            }
            if (const auto it = tc.find("errors"); it != tc.end()) {
                spec.errors = require_config_string(tc, "errors", "file");
            }
            if (const auto it = tc.find("max_parallel"); it != tc.end()) {
                std::uint64_t bound = 0;
                if (it->is_number_unsigned()) {
                    bound = it->get<std::uint64_t>();
                } else if (it->is_number_integer()) {
                    const std::int64_t signed_bound = it->get<std::int64_t>();
                    if (signed_bound > 0) {
                        bound = static_cast<std::uint64_t>(signed_bound);
                    }
                }
                if (bound == 0 ||
                    bound > std::numeric_limits<std::uint32_t>::max()) {
                    throw ProviderError(
                        "-", "configure (max_parallel must be a positive "
                             "32-bit integer)",
                        "file");
                }
                spec.max_parallel = static_cast<std::uint32_t>(bound);
            }
            std::size_t capacity = RecordBuffer::kDefaultCapacity;
            EvictionPolicy eviction = EvictionPolicy::DropOldest;
            if (const auto buffer = tc.find("buffer"); buffer != tc.end()) {
                if (!buffer->is_object()) {
                    throw ProviderError(
                        "-", "configure ('buffer' must be an object)", "file");
                }
                if (const auto item = buffer->find("capacity");
                    item != buffer->end()) {
                    capacity = item->get<std::size_t>();
                }
                if (const auto item = buffer->find("eviction");
                    item != buffer->end() &&
                    !eviction_policy_from_string(item->get<std::string>(),
                                                 eviction)) {
                    throw ProviderError(
                        "-", "configure (unknown buffer eviction policy)",
                        "file");
                }
            }
            return std::make_unique<FileProvider>(
                std::move(config), std::move(spec), capacity, eviction,
                std::move(services.secrets),
                std::move(services.file_executor));
        }});

    add(ProviderRegistration{
        "command", ProviderMode::Pull, false, "replace", false, "core",
        "implemented",
        [](ProviderConfig config, const nlohmann::json& tc,
           ProviderFactoryServices services) {
            CommandSpec spec =
                command_spec_from_provider_config(tc, config, "command");
            return std::make_unique<CommandProvider>(std::move(config),
                                                     std::move(spec), nullptr,
                                                     ExecFn{}, nullptr,
                                                     ShellWarningSink{},
                                                     std::move(services.secrets));
        }});

    add(ProviderRegistration{
        "command-stream", ProviderMode::Push, false, "append", false, "core",
        "implemented",
        [](ProviderConfig config, const nlohmann::json& tc,
           ProviderFactoryServices services) {
            CommandSpec spec =
                command_spec_from_provider_config(tc, config,
                                                  "command-stream");
            // §7.5.1 buffer declaration: {capacity, eviction}.
            std::size_t capacity = RecordBuffer::kDefaultCapacity;
            EvictionPolicy eviction = EvictionPolicy::DropOldest;
            if (const auto b = tc.find("buffer");
                b != tc.end() && b->is_object()) {
                if (const auto c = b->find("capacity");
                    c != b->end() &&
                    (c->is_number_unsigned() || c->is_number_integer())) {
                    capacity = c->get<std::size_t>();
                }
                if (const auto e = b->find("eviction");
                    e != b->end() && e->is_string() &&
                    !eviction_policy_from_string(e->get<std::string>(),
                                                 eviction)) {
                    throw ProviderError(
                        "-",
                        "configure (buffer.eviction must be drop-oldest|"
                        "drop-newest|block|summarize)",
                        "command-stream");
                }
            }
            return std::make_unique<CommandStreamProvider>(
                std::move(config), std::move(spec), nullptr, ExecFn{},
                capacity, eviction, nullptr, ShellWarningSink{},
                std::move(services.secrets));
        }});

    add(ProviderRegistration{
        "system", ProviderMode::Pull, false, "replace", false, "core",
        "implemented (bounded CPU, memory, process, filesystem, and network "
        "snapshots; legacy loadavg/meminfo views)",
        [](ProviderConfig config, const nlohmann::json& tc,
           ProviderFactoryServices) {
            const std::string metric_name =
                tc.contains("metric")
                    ? require_config_string(tc, "metric", "system")
                    : "cpu";
            SystemMetric metric = SystemMetric::Cpu;
            if (!system_metric_from_string(metric_name, metric)) {
                throw ProviderError(
                    "-",
                    "configure (system.metric must be loadavg|meminfo|cpu|"
                    "memory|process|filesystem|network)",
                    config.id);
            }
            std::string path;
            if (tc.contains("path")) {
                path = require_config_string(tc, "path", "system");
            }
            return std::make_unique<SystemProvider>(std::move(config),
                                                    SystemSpec{metric, path});
        }});

    add(ProviderRegistration{
        "channel", ProviderMode::Push, false, "append", false, "core",
        "service-injected by config runtime (application ChannelHub)",
        nullptr});

    add(ProviderRegistration{
        "combined", ProviderMode::Push, true, "declared", false, "core",
        "service-injected by config runtime (ProviderManager)",
        nullptr});

    add(ProviderRegistration{
        "test", ProviderMode::Push, true, "declared", false, "core",
        "implemented",
        [](ProviderConfig config, const nlohmann::json& tc,
           ProviderFactoryServices) {
            std::vector<TestStep> steps;
            const auto it = tc.find("steps");
            if (it != tc.end()) {
                if (!it->is_array()) {
                    throw ProviderError(
                        "-", "configure (test 'steps' must be an array)",
                        "test");
                }
                if (it->size() > kMaxTestSteps) {
                    throw ProviderError(
                        "-", "configure (test 'steps' exceeds 65536 entries)",
                        "test");
                }
                std::size_t index = 0;
                for (const auto& js : *it) {
                    if (!js.is_object()) {
                        throw ProviderError(
                            "-", "configure (test step " +
                                     std::to_string(index) +
                                     " must be an object)",
                            "test");
                    }
                    TestStep step;
                    if (const auto d = js.find("delay_ms"); d != js.end()) {
                        step.delay_ms = require_test_int(
                            *d, "delay_ms", 0,
                            std::numeric_limits<std::int64_t>::max());
                    }
                    std::string kind = "value";
                    if (const auto k = js.find("kind"); k != js.end()) {
                        if (!k->is_string()) {
                            throw ProviderError(
                                "-", "configure (test step kind must be a string)",
                                "test");
                        }
                        kind = k->get<std::string>();
                    }
                    step.kind = test_step_kind_from_string(kind, "test");
                    if (const auto v = js.find("value"); v != js.end()) {
                        step.value = *v;
                    }
                    if (const auto e = js.find("error"); e != js.end()) {
                        if (!e->is_string()) {
                            throw ProviderError(
                                "-", "configure (test step error must be a string)",
                                "test");
                        }
                        step.error = e->get<std::string>();
                    }
                    if (const auto c = js.find("count"); c != js.end()) {
                        step.count = require_test_uint(*c, "count", kMaxTestCount);
                    }
                    if (const auto m = js.find("malformed"); m != js.end()) {
                        step.malformed = require_test_uint(
                            *m, "malformed",
                            std::numeric_limits<std::uint64_t>::max());
                    }
                    if (const auto x = js.find("exit_code"); x != js.end()) {
                        step.exit_code = static_cast<int>(require_test_int(
                            *x, "exit_code", std::numeric_limits<int>::min(),
                            std::numeric_limits<int>::max()));
                    }
                    steps.push_back(std::move(step));
                    ++index;
                }
            }
            bool repeat = false;
            if (const auto r = tc.find("repeat"); r != tc.end()) {
                if (!r->is_boolean()) {
                    throw ProviderError(
                        "-", "configure (test repeat must be boolean)", "test");
                }
                repeat = r->get<bool>();
            }
            return std::make_unique<TestProvider>(std::move(config),
                                                  std::move(steps), repeat);
        }});

    return reg;
}

} // namespace avui::data
