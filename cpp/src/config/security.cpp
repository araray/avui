// Declarative trust/capability validation — Table 8.8 stage 9.
#include <avui/config/validation.hpp>

#include <algorithm>
#include <filesystem>
#include <iterator>
#include <map>
#include <set>
#include <string>
#include <string_view>
#include <system_error>
#include <utility>
#include <vector>

#ifdef _WIN32
#include <aclapi.h>
#include <sddl.h>

#include <avui/portable/windows.hpp>
#else
#include <sys/stat.h>
#include <unistd.h>
#endif

namespace avui::config {
namespace {

constexpr std::string_view kCapabilityCode = "AVC-SECURITY-CAPABILITY";
constexpr std::string_view kTrustCode = "AVC-SECURITY-TRUST";
constexpr std::string_view kShellCode = "AVC-SECURITY-SHELL";
constexpr std::string_view kFilePermissionCode = "AVC-SECURITY-FILE-PERMISSION";
constexpr std::string_view kPathCode = "AVC-SECURITY-PATH";
constexpr std::string_view kControlCode = "AVC-SECURITY-CONTROL";
constexpr std::string_view kDiagnosticLimitCode = "AVC-DIAGNOSTIC-LIMIT";

std::string pointer_escape(std::string_view key) {
    std::string out;
    for (const char value : key) {
        if (value == '~') {
            out += "~0";
        } else if (value == '/') {
            out += "~1";
        } else {
            out.push_back(value);
        }
    }
    return out;
}

std::string child_path(std::string_view parent, std::string_view key) {
    return std::string(parent) + "/" + pointer_escape(key);
}

std::string index_path(std::string_view parent, std::size_t index) {
    return std::string(parent) + "/" + std::to_string(index);
}

class DiagnosticSink {
  public:
    DiagnosticSink(const SourceDocument& document, std::size_t maximum)
        : document_(document), maximum_(maximum) {}

    void add(std::string_view code, std::string message,
             const std::string& path,
             std::optional<std::string> suggestion = std::nullopt,
             DiagnosticSeverity severity = DiagnosticSeverity::Error) {
        if (diagnostics_.size() < maximum_) {
            diagnostics_.push_back(Diagnostic{
                std::string(code), severity, std::move(message),
                document_.location_for(path), path, std::move(suggestion),
                document_.import_chain_for(path)});
            return;
        }
        if (!limit_reported_) {
            diagnostics_.push_back(Diagnostic{
                std::string(kDiagnosticLimitCode), DiagnosticSeverity::Error,
                "security diagnostics exceed the configured ceiling of " +
                    std::to_string(maximum_),
                document_.location_for(""), "", std::nullopt,
                document_.import_chain_for("")});
            limit_reported_ = true;
        }
    }

    std::vector<Diagnostic> take() { return std::move(diagnostics_); }

  private:
    const SourceDocument& document_;
    std::size_t maximum_;
    std::vector<Diagnostic> diagnostics_;
    bool limit_reported_ = false;
};

std::string string_value(const nlohmann::json& object, std::string_view key,
                         std::string fallback = {}) {
    if (!object.is_object()) {
        return fallback;
    }
    const auto found = object.find(std::string(key));
    return found != object.end() && found->is_string()
               ? found->get<std::string>()
               : fallback;
}

bool bool_value(const nlohmann::json& object, std::string_view key,
                bool fallback = false) {
    if (!object.is_object()) {
        return fallback;
    }
    const auto found = object.find(std::string(key));
    return found != object.end() && found->is_boolean() ? found->get<bool>()
                                                        : fallback;
}

bool contains(const std::set<std::string>& values, std::string_view value) {
    return values.find(std::string(value)) != values.end();
}

const nlohmann::json* active_profile(const SourceDocument& document,
                                     const SecurityValidationOptions& options,
                                     std::string& name) {
    if (options.profile_override.has_value()) {
        name = *options.profile_override;
    } else {
        const auto application = document.value.find("application");
        if (application != document.value.end() && application->is_object()) {
            name = string_value(*application, "profile");
        }
    }
    const auto& profiles = profile_matrix_document().at("profiles");
    const auto found = profiles.find(name);
    return found == profiles.end() ? nullptr : &*found;
}

const nlohmann::json* capability_matrix(const nlohmann::json* profile) {
    if (profile == nullptr || !profile->is_object()) {
        return nullptr;
    }
    const auto capabilities = profile->find("capabilities");
    return capabilities != profile->end() && capabilities->is_object()
               ? &*capabilities
               : nullptr;
}

std::optional<std::string> capability_policy(const nlohmann::json* matrix,
                                             std::string_view capability) {
    if (matrix == nullptr) {
        return std::nullopt;
    }
    const auto found = matrix->find(std::string(capability));
    if (found == matrix->end() || !found->is_string()) {
        return std::nullopt;
    }
    return found->get<std::string>();
}

struct CapabilityUse {
    std::string capability;
    std::string path;
    std::string feature;
};

std::vector<CapabilityUse> capability_uses(const SourceDocument& document) {
    std::vector<CapabilityUse> uses;
    const auto providers = document.value.find("providers");
    if (providers != document.value.end() && providers->is_object()) {
        for (auto provider = providers->begin(); provider != providers->end();
             ++provider) {
            if (!provider->is_object()) {
                continue;
            }
            const std::string path = child_path("/providers", provider.key());
            const std::string type = string_value(*provider, "type");
            if (type == "command" || type == "command-stream") {
                uses.push_back({"process.execute", child_path(path, "type"),
                                "command provider '" + provider.key() + "'"});
            }
            if (bool_value(*provider, "shell")) {
                uses.push_back({"process.shell", child_path(path, "shell"),
                                "shell provider '" + provider.key() + "'"});
            }
            if (type == "http" || type == "stream-socket") {
                uses.push_back({"network.http", child_path(path, "type"),
                                "network provider '" + provider.key() + "'"});
            }
        }
    }

    const auto commands = document.value.find("commands");
    if (commands != document.value.end() && commands->is_object()) {
        for (auto command = commands->begin(); command != commands->end();
             ++command) {
            if (!command->is_object()) {
                continue;
            }
            const auto capabilities = command->find("capabilities");
            if (capabilities == command->end() || !capabilities->is_array()) {
                continue;
            }
            for (std::size_t index = 0; index < capabilities->size(); ++index) {
                if ((*capabilities)[index].is_string()) {
                    uses.push_back(
                        {(*capabilities)[index].get<std::string>(),
                         index_path(child_path(child_path("/commands", command.key()),
                                               "capabilities"),
                                    index),
                         "command '" + command.key() + "'"});
                }
            }
        }
    }

    const auto plugins = document.value.find("plugins");
    if (plugins != document.value.end() && plugins->is_array() &&
        !plugins->empty()) {
        for (std::size_t index = 0; index < plugins->size(); ++index) {
            const auto& plugin = (*plugins)[index];
            const std::string plugin_path = index_path("/plugins", index);
            uses.push_back({"plugins.load", plugin_path, "plugin declaration"});
            if (!plugin.is_object()) {
                continue;
            }
            const auto capabilities = plugin.find("capabilities");
            if (capabilities == plugin.end() || !capabilities->is_array()) {
                continue;
            }
            for (std::size_t capability_index = 0;
                 capability_index < capabilities->size(); ++capability_index) {
                if (!(*capabilities)[capability_index].is_string()) {
                    continue;
                }
                const std::string name =
                    string_value(plugin, "name", "<unnamed>");
                uses.push_back(
                    {(*capabilities)[capability_index].get<std::string>(),
                     index_path(child_path(plugin_path, "capabilities"),
                                capability_index),
                     "plugin '" + name + "'"});
            }
        }
    }

    if (!document.secret_paths.empty()) {
        uses.push_back({"secrets.read", *document.secret_paths.begin(),
                        "secret reference"});
    }

    const auto control = document.value.find("control");
    if (control != document.value.end() && control->is_object()) {
        for (const std::string adapter : {"mcp", "ahp"}) {
            const auto endpoint = control->find(adapter);
            if (endpoint != control->end() && endpoint->is_object() &&
                bool_value(*endpoint, "enabled")) {
                const std::string path = child_path("/control", adapter);
                uses.push_back({"control." + adapter,
                                child_path(path, "enabled"),
                                adapter + " control adapter"});
            }
        }
    }
    return uses;
}

std::set<std::string> requested_capabilities(const SourceDocument& document) {
    std::set<std::string> requests;
    const auto settings = document.value.find("settings");
    if (settings == document.value.end() || !settings->is_object()) {
        return requests;
    }
    const auto capabilities = settings->find("capabilities");
    if (capabilities == settings->end() || !capabilities->is_array()) {
        return requests;
    }
    for (const auto& capability : *capabilities) {
        if (capability.is_string()) {
            requests.insert(capability.get<std::string>());
        }
    }
    return requests;
}

bool is_restricted_capability(std::string_view capability) {
    return capability == "process.execute" || capability == "process.shell" ||
           capability == "network.http" || capability == "plugins.load" ||
           capability == "control.mcp" || capability == "control.ahp";
}

void validate_capability_use(DiagnosticSink& sink, const CapabilityUse& use,
                             const nlohmann::json* matrix,
                             const SecurityValidationOptions& options,
                             std::string_view profile_name) {
    const auto policy = capability_policy(matrix, use.capability);
    if (!policy.has_value()) {
        // Stage 6 already reports an unknown active profile. A known profile
        // has a closed capability matrix, so a missing key is actionable.
        if (matrix != nullptr) {
            sink.add(kCapabilityCode,
                     use.feature + " requires unknown capability '" +
                         use.capability + "'",
                     use.path);
        }
        return;
    }
    if (*policy == "denied") {
        sink.add(kCapabilityCode,
                 use.feature + " requires capability '" + use.capability +
                     "', denied by profile '" + std::string(profile_name) + "'",
                 use.path,
                 "remove the declaration or select an admitting profile");
        return;
    }
    if (options.trust == TrustStance::Restricted &&
        is_restricted_capability(use.capability)) {
        sink.add(kTrustCode,
                 use.feature + " is forbidden by the restricted trust stance",
                 use.path, "remove the declaration or grant trusted posture");
        return;
    }
    if (options.trust == TrustStance::InspectOnly &&
        (use.capability == "process.shell" || use.capability == "control.mcp" ||
         use.capability == "control.ahp")) {
        sink.add(use.capability == "process.shell" ? kShellCode : kControlCode,
                 use.feature + " requires a trusted document stance", use.path,
                 "remove the declaration or grant trusted posture");
        return;
    }
    // Inspect-only tooling may classify and validate executable/network/plugin
    // metadata without granting it runtime authority (AVUI-CFG-025/028).
    if (options.trust == TrustStance::Trusted && *policy == "allowlisted" &&
        !contains(options.granted_capabilities, use.capability)) {
        sink.add(kCapabilityCode,
                 use.feature +
                     " requires an explicit grant for allowlisted "
                     "capability '" +
                     use.capability + "'",
                 use.path, "grant " + use.capability + " explicitly");
    }
}

void validate_document_requests(DiagnosticSink& sink,
                                const SourceDocument& document,
                                const nlohmann::json* matrix,
                                std::string_view profile_name) {
    const auto settings = document.value.find("settings");
    if (settings == document.value.end() || !settings->is_object()) {
        return;
    }
    const auto requests = settings->find("capabilities");
    if (requests == settings->end() || !requests->is_array()) {
        return;
    }
    for (std::size_t index = 0; index < requests->size(); ++index) {
        if (!(*requests)[index].is_string()) {
            continue;
        }
        const std::string capability = (*requests)[index].get<std::string>();
        const auto policy = capability_policy(matrix, capability);
        const std::string path = index_path("/settings/capabilities", index);
        if (!policy.has_value()) {
            if (matrix != nullptr) {
                sink.add(kCapabilityCode,
                         "unknown requested capability '" + capability + "'",
                         path);
            }
        } else if (*policy == "denied") {
            sink.add(kCapabilityCode,
                     "requested capability '" + capability +
                         "' is denied by profile '" +
                         std::string(profile_name) + "'",
                     path, "remove the request or select an admitting profile");
        }
    }
}

void validate_control_capabilities(DiagnosticSink& sink,
                                   const SourceDocument& document,
                                   const nlohmann::json* matrix,
                                   std::string_view profile_name,
                                   const SecurityValidationOptions& options) {
    const auto control = document.value.find("control");
    if (control == document.value.end() || !control->is_object()) {
        return;
    }
    for (const std::string adapter : {"mcp", "ahp"}) {
        const auto endpoint = control->find(adapter);
        if (endpoint == control->end() || !endpoint->is_object()) {
            continue;
        }
        const std::string endpoint_path = child_path("/control", adapter);
        const auto capabilities = endpoint->find("capabilities");
        if (capabilities == endpoint->end() || !capabilities->is_array()) {
            continue;
        }
        for (std::size_t index = 0; index < capabilities->size(); ++index) {
            if (!(*capabilities)[index].is_string()) {
                continue;
            }
            const std::string capability =
                (*capabilities)[index].get<std::string>();
            const std::string path =
                index_path(child_path(endpoint_path, "capabilities"), index);
            const auto policy = capability_policy(matrix, capability);
            if (!policy.has_value()) {
                if (matrix != nullptr) {
                    sink.add(kControlCode,
                             adapter + " lists unknown profile capability '" +
                                 capability + "'",
                             path);
                }
                continue;
            }
            if (*policy == "denied") {
                sink.add(kControlCode,
                         adapter + " lists capability '" + capability +
                             "', denied by profile '" +
                             std::string(profile_name) + "'",
                         path);
            } else if (bool_value(*endpoint, "enabled") &&
                       options.trust == TrustStance::Trusted &&
                       *policy == "allowlisted" &&
                       !contains(options.granted_capabilities, capability)) {
                sink.add(kControlCode,
                         adapter + " capability '" + capability +
                             "' requires an explicit grant",
                         path, "grant " + capability + " explicitly");
            }
        }
    }
}

bool pseudo_source(std::string_view file) {
    return file.empty() || (file.front() == '<' && file.back() == '>');
}

struct FileSafety {
    bool known = false;
    bool owned_by_invoker = true;
    bool group_or_world_writable = false;

    bool insecure() const noexcept {
        return known && (!owned_by_invoker || group_or_world_writable);
    }
};

FileSafety inspect_file(const std::filesystem::path& path) {
    FileSafety safety;
#ifndef _WIN32
    struct stat status {};
    if (::stat(path.c_str(), &status) == 0) {
        safety.known = true;
        safety.owned_by_invoker = status.st_uid == ::geteuid();
        safety.group_or_world_writable =
            (status.st_mode & (S_IWGRP | S_IWOTH)) != 0;
    }
#else
    // Windows ACL equivalent of the POSIX mode-bit audit (AVUI-SEC-007):
    // the file/directory is unsafe when the DACL grants Everyone write.
    // Ownership stays advisory here as on POSIX (knot: broker-elevated
    // hosts put Administrators on every file).
    PSID everyone = nullptr;
    PACL dacl = nullptr;
    PSECURITY_DESCRIPTOR descriptor = nullptr;
    if (ConvertStringSidToSidW(L"S-1-1-0", &everyone) &&
        GetNamedSecurityInfoW(path.wstring().c_str(), SE_FILE_OBJECT,
                              DACL_SECURITY_INFORMATION, nullptr, nullptr,
                              &dacl, nullptr,
                              &descriptor) == ERROR_SUCCESS) {
        ACL_SIZE_INFORMATION size{};
        if (dacl != nullptr &&
            GetAclInformation(dacl, &size, sizeof(size),
                              AclSizeInformation)) {
            for (DWORD index = 0; index < size.AceCount; ++index) {
                void* ace = nullptr;
                if (!GetAce(dacl, index, &ace)) {
                    continue;
                }
                const auto* allowed =
                    static_cast<const ACCESS_ALLOWED_ACE*>(ace);
                if ((allowed->Header.AceFlags & INHERIT_ONLY_ACE) != 0) {
                    continue;
                }
                const PSID grantee = const_cast<PSID>(
                    reinterpret_cast<const void*>(&allowed->SidStart));
                if (EqualSid(grantee, everyone) &&
                    (allowed->Mask &
                     (FILE_GENERIC_WRITE | WRITE_DAC | WRITE_OWNER)) != 0) {
                    safety.known = true;
                    safety.group_or_world_writable = true;
                    break;
                }
            }
        }
    }
    LocalFree(descriptor);
    LocalFree(everyone);
#endif
    return safety;
}

bool plugin_path_world_writable(const std::filesystem::path& path) {
    return inspect_file(path).group_or_world_writable;
}

std::map<std::string, std::string>
source_files(const SourceDocument& document) {
    std::map<std::string, std::string> files;
    for (const auto& [path, location] : document.provenance) {
        if (!pseudo_source(location.file)) {
            files.emplace(location.file, path);
        }
    }
    return files;
}

std::map<std::string, FileSafety>
validate_source_permissions(DiagnosticSink& sink,
                            const SourceDocument& document) {
    std::map<std::string, FileSafety> safety;
    for (const auto& [file, object_path] : source_files(document)) {
        const FileSafety status = inspect_file(file);
        safety.emplace(file, status);
        if (!status.insecure()) {
            continue;
        }
        std::string reason;
        if (!status.owned_by_invoker) {
            reason = "is not owned by the invoking user";
        }
        if (status.group_or_world_writable) {
            if (!reason.empty()) {
                reason += " and ";
            }
            reason += "is group- or world-writable";
        }
        sink.add(kFilePermissionCode,
                 "configuration file '" + file + "' " + reason, object_path,
                 "make the file owner-controlled before granting trust",
                 DiagnosticSeverity::Warning);
    }
    return safety;
}

std::filesystem::path normalized_absolute(const std::filesystem::path& path) {
    std::error_code error;
    std::filesystem::path normalized =
        std::filesystem::weakly_canonical(path, error);
    if (!error) {
        return normalized;
    }
    error.clear();
    normalized = std::filesystem::absolute(path, error);
    return error ? path.lexically_normal() : normalized.lexically_normal();
}

bool is_within(const std::filesystem::path& candidate,
               const std::filesystem::path& root) {
    auto item = candidate.begin();
    for (auto component = root.begin(); component != root.end();
         ++component, ++item) {
        if (item == candidate.end() || *item != *component) {
            return false;
        }
    }
    return true;
}

std::filesystem::path resolve_declared_path(const SourceDocument& document,
                                            const std::string& object_path,
                                            std::string_view spelling) {
    std::filesystem::path path(spelling);
    if (path.is_absolute()) {
        return normalized_absolute(path);
    }
    const std::string source = document.location_for(object_path).file;
    const std::filesystem::path base =
        pseudo_source(source) ? std::filesystem::current_path()
                              : normalized_absolute(source).parent_path();
    return normalized_absolute(base / path);
}

bool secret_path(const SourceDocument& document,
                 const std::string& object_path) {
    return document.secret_paths.find(object_path) !=
           document.secret_paths.end();
}

void validate_one_path(DiagnosticSink& sink, const SourceDocument& document,
                       const SecurityValidationOptions& options,
                       const nlohmann::json& value,
                       const std::string& object_path, bool plugin_path) {
    if (!value.is_string() || secret_path(document, object_path)) {
        return;
    }
    const std::filesystem::path resolved =
        resolve_declared_path(document, object_path, value.get<std::string>());
    if (!options.allowed_path_roots.empty()) {
        const bool admitted = std::any_of(
            options.allowed_path_roots.begin(),
            options.allowed_path_roots.end(),
            [&resolved](const std::filesystem::path& root) {
                return is_within(resolved, normalized_absolute(root));
            });
        if (!admitted) {
            sink.add(kPathCode,
                     "declared path '" + resolved.string() +
                         "' escapes all allowed roots",
                     object_path,
                     "choose a path within an explicitly allowed root");
        }
    }
    if (plugin_path) {
        const FileSafety safety = inspect_file(resolved);
        if (safety.known && safety.group_or_world_writable) {
            sink.add(
                kFilePermissionCode,
                "plugin path '" + resolved.string() +
                    "' is group- or world-writable",
                object_path,
                "remove group/world write permission from the plugin path");
        }
    }
}

void validate_declared_paths(DiagnosticSink& sink,
                             const SourceDocument& document,
                             const SecurityValidationOptions& options) {
    const auto providers = document.value.find("providers");
    if (providers != document.value.end() && providers->is_object()) {
        for (auto provider = providers->begin(); provider != providers->end();
             ++provider) {
            if (!provider->is_object()) {
                continue;
            }
            const std::string path = child_path("/providers", provider.key());
            for (const std::string field : {"path", "cwd"}) {
                const auto value = provider->find(field);
                if (value != provider->end()) {
                    validate_one_path(sink, document, options, *value,
                                      child_path(path, field), false);
                }
            }
        }
    }

    const auto themes = document.value.find("themes");
    if (themes != document.value.end() && themes->is_array()) {
        for (std::size_t index = 0; index < themes->size(); ++index) {
            const auto& theme = (*themes)[index];
            if (!theme.is_object()) {
                continue;
            }
            const auto path = theme.find("path");
            if (path != theme.end()) {
                validate_one_path(
                    sink, document, options, *path,
                    child_path(index_path("/themes", index), "path"), false);
            }
        }
    }

    const auto persistence = document.value.find("persistence");
    if (persistence != document.value.end() && persistence->is_object()) {
        const auto path = persistence->find("path");
        if (path != persistence->end()) {
            validate_one_path(sink, document, options, *path,
                              "/persistence/path", false);
        }
    }

    const auto plugins = document.value.find("plugins");
    if (plugins != document.value.end() && plugins->is_array()) {
        for (std::size_t index = 0; index < plugins->size(); ++index) {
            const auto& plugin = (*plugins)[index];
            if (!plugin.is_object()) {
                continue;
            }
            const auto path = plugin.find("path");
            if (path != plugin.end()) {
                validate_one_path(
                    sink, document, options, *path,
                    child_path(index_path("/plugins", index), "path"), true);
            }
        }
    }
}

void validate_shell_policy(
    DiagnosticSink& sink, const SourceDocument& document,
    const SecurityValidationOptions& options,
    const std::map<std::string, FileSafety>& source_safety) {
    const auto providers = document.value.find("providers");
    if (providers == document.value.end() || !providers->is_object()) {
        return;
    }
    for (auto provider = providers->begin(); provider != providers->end();
         ++provider) {
        if (!provider->is_object() || !bool_value(*provider, "shell")) {
            continue;
        }
        const std::string provider_path =
            child_path("/providers", provider.key());
        const std::string path = child_path(provider_path, "shell");
        if (options.no_shell) {
            sink.add(kShellCode,
                     "shell provider '" + provider.key() +
                         "' is forbidden by --no-shell",
                     path, "use argv/cmd without shell mode");
        }
        if (!options.check_file_permissions) {
            continue;
        }
        const std::string source = document.location_for(path).file;
        const auto safety = source_safety.find(source);
        if (safety != source_safety.end() && safety->second.insecure()) {
            sink.add(kShellCode,
                     "shell provider '" + provider.key() +
                         "' comes from a file not controlled solely by the "
                         "invoking user",
                     path,
                     "fix file ownership and group/world write permissions");
        }
    }
}

void validate_approval_policy(DiagnosticSink& sink,
                              const SourceDocument& document,
                              const SecurityValidationOptions& options) {
    const auto settings = document.value.find("settings");
    if (settings == document.value.end() || !settings->is_object()) {
        return;
    }
    const auto approvals = settings->find("approvals");
    if (approvals == settings->end() || !approvals->is_object()) {
        return;
    }
    if (bool_value(*approvals, "remembered")) {
        if (options.trust != TrustStance::Trusted) {
            sink.add(kTrustCode,
                     "remembered approvals require a trusted document stance",
                     "/settings/approvals/remembered",
                     "disable remembered approvals or grant trusted posture");
        }
        if (settings->contains("persist") &&
            settings->at("persist").is_boolean() &&
            !settings->at("persist").get<bool>()) {
            sink.add(kTrustCode,
                     "remembered approvals require persistence",
                     "/settings/persist",
                     "enable persistence or disable remembered approvals");
        }
    }
    const auto timeouts = approvals->find("timeouts");
    if (timeouts == approvals->end() || !timeouts->is_object()) {
        return;
    }
    for (const auto& [request_class, rule] : timeouts->items()) {
        if (request_class.rfind("x-", 0) == 0 || !rule.is_object()) {
            continue;
        }
        const auto on_timeout = rule.find("on_timeout");
        if (on_timeout != rule.end() && on_timeout->is_string() &&
            on_timeout->get<std::string>() == "allow" &&
            options.trust != TrustStance::Trusted) {
            sink.add(kTrustCode,
                     "allow-on-timeout requires a trusted document stance",
                     child_path(child_path("/settings/approvals/timeouts",
                                           request_class),
                                "on_timeout"),
                     "use deny or grant trusted posture");
        }
    }
}

} // namespace

std::string_view to_string(TrustStance stance) noexcept {
    switch (stance) {
    case TrustStance::InspectOnly:
        return "inspect-only";
    case TrustStance::Restricted:
        return "restricted";
    case TrustStance::Trusted:
        return "trusted";
    }
    return "inspect-only";
}

nlohmann::json SecurityClassification::to_json() const {
    return {{"executable_artifact", executable_artifact},
            {"requested_capabilities", requested_capabilities},
            {"required_capabilities", required_capabilities}};
}

SecurityClassification classify_app_security(const SourceDocument& document) {
    SecurityClassification classification;
    classification.requested_capabilities = requested_capabilities(document);

    const auto commands = document.value.find("commands");
    classification.executable_artifact = commands != document.value.end() &&
                                         commands->is_object() &&
                                         !commands->empty();

    const auto providers = document.value.find("providers");
    if (providers != document.value.end() && providers->is_object()) {
        for (auto provider = providers->begin(); provider != providers->end();
             ++provider) {
            const std::string type = string_value(*provider, "type");
            if (type == "command" || type == "command-stream") {
                classification.executable_artifact = true;
            }
        }
    }
    for (const CapabilityUse& use : capability_uses(document)) {
        classification.required_capabilities.insert(use.capability);
    }
    return classification;
}

SourceResult validate_app_security(SourceDocument document,
                                   SecurityValidationOptions options) {
    DiagnosticSink sink(document, options.max_diagnostics);

    std::string profile_name;
    const nlohmann::json* profile =
        active_profile(document, options, profile_name);
    const nlohmann::json* matrix = capability_matrix(profile);
    validate_document_requests(sink, document, matrix, profile_name);
    for (const CapabilityUse& use : capability_uses(document)) {
        validate_capability_use(sink, use, matrix, options, profile_name);
    }
    validate_control_capabilities(sink, document, matrix, profile_name,
                                  options);

    std::map<std::string, FileSafety> source_safety;
    if (options.check_file_permissions) {
        source_safety = validate_source_permissions(sink, document);
    }
    validate_shell_policy(sink, document, options, source_safety);
    validate_declared_paths(sink, document, options);
    validate_approval_policy(sink, document, options);

    SourceResult result;
    result.document = std::move(document);
    result.diagnostics = sink.take();
    return result;
}

SourceResult
load_security_validated_app(const std::filesystem::path& root_path,
                            CompositionOptions composition_options,
                            StructuralValidationOptions structural_options,
                            RegistryValidationOptions registry_options,
                            SemanticValidationOptions semantic_options,
                            SecurityValidationOptions security_options) {
    if (security_options.profile_override.has_value()) {
        registry_options.profile_override = security_options.profile_override;
    } else if (registry_options.profile_override.has_value()) {
        security_options.profile_override = registry_options.profile_override;
    }
    SourceResult result = load_semantically_validated_app(
        root_path, std::move(composition_options),
        std::move(structural_options), std::move(registry_options),
        std::move(semantic_options));
    if (!result.document.has_value()) {
        return result;
    }
    if (security_options.allowed_path_roots.empty()) {
        security_options.allowed_path_roots.push_back(
            normalized_absolute(root_path).parent_path());
    }
    SourceResult security = validate_app_security(std::move(*result.document),
                                                  std::move(security_options));
    result.document = std::move(security.document);
    result.diagnostics.insert(
        result.diagnostics.end(),
        std::make_move_iterator(security.diagnostics.begin()),
        std::make_move_iterator(security.diagnostics.end()));
    return result;
}

} // namespace avui::config
