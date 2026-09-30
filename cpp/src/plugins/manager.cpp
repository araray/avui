// Application-scoped plugin manager implementation. See manager.hpp for the
// contract. This module contains no plugin execution: factories are stored,
// never invoked, and inspection is a pure projection (inert/safe-mode
// posture). Provider failures during discovery are contained as bounded
// diagnostics; fatal conditions are never caught here.
#include <avui/plugins/manager.hpp>

#include <avui/plugins/semver.hpp>

#include <algorithm>
#include <fstream>
#include <sstream>
#include <stdexcept>
#include <string>
#include <system_error>
#include <vector>

#ifndef _WIN32
#include <sys/stat.h>
#include <unistd.h>
#else
#include <aclapi.h>
#include <avui/portable/windows.hpp>
#include <sddl.h>
#endif

namespace avui::plugins {
namespace {

std::string bounded(std::string text) {
  if (text.size() > 1024) {
    text.resize(1024);
  }
  return text;
}

constexpr const char *kRemediationInvalid =
    "Correct the registry-entry document against avui.registry-entry/v1 and "
    "retry the registration.";
constexpr const char *kRemediationIsolation =
    "Register the entry with the in-process-trusted classification; the "
    "external plugin boundary is a deferred optional absence (ADR-0006 D1).";
constexpr const char *kRemediationCapability =
    "Grant the missing capabilities in the active trust stance or remove the "
    "entry's capability requirements.";
constexpr const char *kRemediationFramework =
    "Rebuild the plugin against a framework version inside its declared "
    "range, or widen the declared range.";
constexpr const char *kRemediationTrust =
    "Register the plugin programmatically, or add its origin package to the "
    "admission policy's trusted packages (explicit trust decision).";
constexpr const char *kRemediationDuplicate =
    "Choose a unique registered name, or re-register with the explicit "
    "override acknowledgement to replace the existing entry deliberately.";
constexpr const char *kRemediationGeneric =
    "Inspect the structured context and correct the failed registration.";

nlohmann::json entry_context(const RegistryEntry &entry) {
  nlohmann::json context = nlohmann::json::object();
  context["entry"] = entry.name;
  context["kind"] = registry_kind_spelling(entry.kind);
  context["version"] = entry.version;
  context["originPackage"] = entry.origin.package;
  return context;
}

Error make_refusal_error(const std::string &message, const std::string &code,
                         const char *remediation, nlohmann::json context) {
  Error::Options options;
  options.code = code;
  options.category = ErrorCategory::Config;
  options.scope = ErrorScope::Property;
  options.source = "avui.plugins";
  options.remediation = remediation;
  options.context = std::move(context);
  return Error(bounded(message), options);
}

#ifdef _WIN32
class WinHandleGuard {
public:
    explicit WinHandleGuard(HANDLE handle) : handle_(handle) {}
    ~WinHandleGuard() {
        if (handle_ != nullptr && handle_ != INVALID_HANDLE_VALUE) {
            ::CloseHandle(handle_);
        }
    }
    WinHandleGuard(const WinHandleGuard&) = delete;
    WinHandleGuard& operator=(const WinHandleGuard&) = delete;
    HANDLE get() const { return handle_; }

private:
    HANDLE handle_;
};
#endif

} // namespace

void require_safe_plugin_root(const std::filesystem::path &path) {
  std::error_code error;
  const auto status = std::filesystem::status(path, error);
  if (error || !std::filesystem::is_directory(status)) {
    throw std::runtime_error("plugin path is not a directory");
  }
#ifndef _WIN32
  struct stat details {};
  if (::stat(path.c_str(), &details) != 0) {
    throw std::runtime_error("plugin directory metadata is unavailable");
  }
  if (details.st_uid != ::geteuid()) {
    throw std::runtime_error(
        "plugin directory is not owned by the invoking user");
  }
  if ((details.st_mode & (S_IWGRP | S_IWOTH)) != 0) {
    throw std::runtime_error("plugin directory is group- or world-writable");
  }
#else
  // Windows equivalent of the POSIX ownership/write- bits rule (spec file
  // 13 §14.3.2; the check is NOT skipped — ACLs carry the semantics):
  //   1. the directory owner must be the invoking user;
  //   2. the DACL must not grant Everyone write access.
  const std::wstring wide = path.wstring();
  PSID owner = nullptr;
  PACL dacl = nullptr;
  PSECURITY_DESCRIPTOR descriptor = nullptr;
  const DWORD named = GetNamedSecurityInfoW(
      wide.c_str(), SE_FILE_OBJECT,
      OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION, &owner,
      nullptr, &dacl, nullptr, &descriptor);
  if (named != ERROR_SUCCESS) {
    LocalFree(descriptor);
    throw std::runtime_error("plugin directory metadata is unavailable");
  }
  HANDLE raw_token = nullptr;
  if (!OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &raw_token)) {
    LocalFree(descriptor);
    throw std::runtime_error("plugin directory metadata is unavailable");
  }
  WinHandleGuard token(raw_token);
  DWORD user_size = 0;
  GetTokenInformation(token.get(), TokenUser, nullptr, 0, &user_size);
  std::vector<std::byte> user_buffer(user_size);
  if (!GetTokenInformation(token.get(), TokenUser, user_buffer.data(),
                           user_size, &user_size)) {
    LocalFree(descriptor);
    throw std::runtime_error("plugin directory metadata is unavailable");
  }
  const auto *user =
      reinterpret_cast<const TOKEN_USER *>(user_buffer.data());
  // Ownership accepts every real spelling of "the invoking user". On
  // broker-elevated hosts (observed: Avecto privilege guard) every file
  // is BUILTIN\Administrators-owned while the token user is the cloud
  // identity and restricted-token membership checks fail — so
  // Administrators ownership is accepted exactly when the token is
  // elevated; the Everyone-write DACL audit below stays the load-bearing
  // world-writable rule either way.
  const bool owner_is_user =
      EqualSid(owner, user->User.Sid) != 0;
  bool accepted = owner_is_user;
  if (!accepted) {
    SID_IDENTIFIER_AUTHORITY nt_authority = SECURITY_NT_AUTHORITY;
    PSID administrators = nullptr;
    if (AllocateAndInitializeSid(
            &nt_authority, 2, SECURITY_BUILTIN_DOMAIN_RID,
            DOMAIN_ALIAS_RID_ADMINS, 0, 0, 0, 0, 0, 0, &administrators)) {
      TOKEN_ELEVATION elevation{};
      DWORD elevation_size = 0;
      const bool elevated =
          EqualSid(owner, administrators) != 0 &&
          GetTokenInformation(token.get(), TokenElevation, &elevation,
                              sizeof(elevation), &elevation_size) &&
          elevation.TokenIsElevated != 0;
      accepted = elevated;
      FreeSid(administrators);
    }
  }
  if (!accepted) {
    LocalFree(descriptor);
    throw std::runtime_error(
        "plugin directory is not owned by the invoking user");
  }
  PSID everyone = nullptr;
  ConvertStringSidToSidW(L"S-1-1-0", &everyone);
  const ACL_SIZE_INFORMATION *unused = nullptr;
  (void)unused;
  ACL_SIZE_INFORMATION size{};
  if (dacl != nullptr &&
      GetAclInformation(dacl, &size, sizeof(size), AclSizeInformation)) {
    for (DWORD index = 0; index < size.AceCount; ++index) {
      void *ace = nullptr;
      if (!GetAce(dacl, index, &ace)) {
        continue;
      }
      const auto *allowed = static_cast<const ACCESS_ALLOWED_ACE *>(ace);
      if ((allowed->Header.AceFlags & INHERIT_ONLY_ACE) != 0) {
        continue;
      }
      PSID grantee = const_cast<PSID>(
          reinterpret_cast<const void *>(&allowed->SidStart));
      if (everyone != nullptr && EqualSid(grantee, everyone) &&
          (allowed->Mask & (FILE_GENERIC_WRITE | WRITE_DAC | WRITE_OWNER)) !=
              0) {
        LocalFree(descriptor);
        LocalFree(everyone);
        throw std::runtime_error(
            "plugin directory is group- or world-writable");
      }
    }
  }
  LocalFree(everyone);
  LocalFree(descriptor);
#endif
}

DiscoveredEntries read_single_entry_file(const std::filesystem::path &path) {
  std::error_code error;
  const auto size = std::filesystem::file_size(path, error);
  if (error || size > kMaxEntryFileBytes) {
    throw std::runtime_error("plugin entry file is missing or oversized");
  }
  std::ifstream stream(path, std::ios::binary);
  if (!stream) {
    throw std::runtime_error("plugin entry file is unreadable");
  }
  std::ostringstream buffer;
  buffer << stream.rdbuf();
  const std::string bytes = buffer.str();
  nlohmann::json document;
  try {
    document = nlohmann::json::parse(bytes);
  } catch (const nlohmann::json::exception &) {
    throw std::runtime_error("plugin entry file is not valid JSON");
  }
  if (!document.is_object()) {
    throw std::runtime_error(
        "plugin entry file must contain one registry-entry document");
  }
  DiscoveredEntries discovered;
  discovered.documents.push_back(std::move(document));
  return discovered;
}

PluginManager::PluginManager(AdmissionPolicy policy)
    : policy_(std::move(policy)) {
  for (PluginRegistry *registry :
       {&registries_.widgets(), &registries_.providers(),
        &registries_.commands(), &registries_.transforms(),
        &registries_.themes(), &registries_.backends(),
        &registries_.serializers(), &registries_.config_extensions(),
        &registries_.dev_tools()}) {
    registry->set_max_entries(policy_.max_entries_per_registry);
  }
}

RegistrationOutcome PluginManager::refuse(const std::string &code,
                                          std::string diagnostic,
                                          const RegistryEntry *entry) const {
  RegistrationOutcome outcome;
  outcome.ok = false;
  outcome.code = code;
  outcome.diagnostic = bounded(diagnostic);

  const char *remediation = kRemediationGeneric;
  nlohmann::json context = nlohmann::json::object();
  context["code"] = code;
  if (entry != nullptr) {
    context.update(entry_context(*entry));
  }
  if (code == "entry.invalid") {
    remediation = kRemediationInvalid;
  } else if (code == "plugin.out-of-process-unsupported") {
    remediation = kRemediationIsolation;
  } else if (code == "plugin.capability-denied") {
    remediation = kRemediationCapability;
  } else if (code == "plugin.framework-incompatible") {
    remediation = kRemediationFramework;
  } else if (code == "plugin.trust-required") {
    remediation = kRemediationTrust;
  } else if (code.rfind("registry.", 0) == 0) {
    remediation = kRemediationDuplicate;
  }
  outcome.error =
      make_refusal_error(outcome.diagnostic, code, remediation, context);
  return outcome;
}

void PluginManager::retain_refusal(RegistryEntry entry, const std::string &code,
                                   const std::string &reason) {
  if (refused_.size() >= kMaxRefusedEntries) {
    ++refusals_dropped_;
    return;
  }
  RefusedEntry refused;
  refused.entry = std::move(entry);
  refused.code = code;
  refused.reason = bounded(reason);
  refused_.push_back(std::move(refused));
}

void PluginManager::retain_override(const OverrideRecord &record) {
  if (overrides_.size() >= kMaxOverrideRecords) {
    ++overrides_dropped_;
    return;
  }
  overrides_.push_back(record);
}

RegistrationOutcome
PluginManager::register_document(const nlohmann::json &document,
                                 PluginContribution contribution,
                                 bool programmatic) {
  const std::vector<std::string> violations = validate_entry_document(document);
  if (!violations.empty()) {
    std::string joined;
    for (const std::string &violation : violations) {
      if (!joined.empty()) {
        joined += ", ";
      }
      joined += violation;
    }
    nlohmann::json context = nlohmann::json::object();
    context["violations"] = violations;
    RegistrationOutcome outcome =
        refuse("entry.invalid",
               "registry-entry document rejected; violation classes: " + joined,
               nullptr);
    if (outcome.error.has_value()) {
      // Replace the context with the violation classes (no hostile echo).
      outcome.error =
          make_refusal_error(outcome.diagnostic, "entry.invalid",
                             kRemediationInvalid, std::move(context));
    }
    return outcome;
  }
  RegistryEntry entry;
  try {
    entry = entry_from_json(document);
  } catch (const std::invalid_argument &) {
    return refuse("entry.invalid",
                  "registry-entry document rejected; violation classes: "
                  "entry.schema-discriminator",
                  nullptr);
  }
  return register_entry(std::move(entry), std::move(contribution),
                        programmatic);
}

RegistrationOutcome PluginManager::register_entry(
    RegistryEntry entry, PluginContribution contribution, bool programmatic) {
  if (closed_) {
    RegistrationOutcome outcome =
        refuse("registry.closed",
               "the plugin manager is closed and refuses further registration",
               nullptr);
    return outcome;
  }
  if (entry.status == EntryStatus::Withdrawn) {
    RegistrationOutcome outcome =
        refuse("plugin.withdrawn",
               "entry '" + entry.name +
                   "' is withdrawn and is refused at registration",
               &entry);
    if (entry.deprecation.has_value()) {
      outcome.diagnostic += "; " + bounded(entry.deprecation->migration_note);
    }
    retain_refusal(entry, outcome.code, outcome.diagnostic);
    return outcome;
  }
  if (entry.trust_isolation == TrustIsolation::OutOfProcessIsolated) {
    RegistrationOutcome outcome = refuse(
        "plugin.out-of-process-unsupported",
        "entry '" + entry.name + "' from origin '" +
            origin_spelling(entry.origin) +
            "' claims out-of-process isolation; this build implements no "
            "external plugin boundary and refuses the qualification claim "
            "(ADR-0006 D1)",
        &entry);
    retain_refusal(entry, outcome.code, outcome.diagnostic);
    return outcome;
  }
  std::vector<std::string> missing;
  for (const std::string &capability : entry.capabilities) {
    if (policy_.granted_capabilities.count(capability) == 0) {
      missing.push_back(capability);
    }
  }
  if (!missing.empty()) {
    std::string joined;
    for (const std::string &capability : missing) {
      if (!joined.empty()) {
        joined += ", ";
      }
      joined += capability;
    }
    RegistrationOutcome outcome =
        refuse("plugin.capability-denied",
               "entry '" + entry.name +
                   "' requires capabilities outside the active trust stance: " +
                   joined,
               &entry);
    nlohmann::json context = entry_context(entry);
    context["missingCapabilities"] = missing;
    if (outcome.error.has_value()) {
      outcome.error =
          make_refusal_error(outcome.diagnostic, "plugin.capability-denied",
                             kRemediationCapability, std::move(context));
    }
    retain_refusal(entry, outcome.code, outcome.diagnostic);
    return outcome;
  }
  if (!framework_version_satisfies(policy_.framework_version,
                                   entry.framework)) {
    RegistrationOutcome outcome =
        refuse("plugin.framework-incompatible",
               "entry '" + entry.name + "' declares framework range '" +
                   entry.framework + "' which excludes the running version '" +
                   policy_.framework_version + "'",
               &entry);
    nlohmann::json context = entry_context(entry);
    context["frameworkRange"] = entry.framework;
    context["runningVersion"] = policy_.framework_version;
    if (outcome.error.has_value()) {
      outcome.error = make_refusal_error(
          outcome.diagnostic, "plugin.framework-incompatible",
          kRemediationFramework, std::move(context));
    }
    retain_refusal(entry, outcome.code, outcome.diagnostic);
    return outcome;
  }
  if (programmatic) {
    if (!policy_.trust_programmatic_registrations) {
      RegistrationOutcome outcome =
          refuse("plugin.trust-required",
                 "in-process plugin '" + entry.name +
                     "' requires an explicit trust decision before loading",
                 &entry);
      retain_refusal(entry, outcome.code, outcome.diagnostic);
      return outcome;
    }
  } else if (policy_.trusted_packages.count(entry.origin.package) == 0) {
    RegistrationOutcome outcome =
        refuse("plugin.trust-required",
               "discovered plugin '" + entry.name + "' originates from " +
                   "package '" + entry.origin.package +
                   "' which is not on the trusted origin list; in-process "
                   "plugins are trusted code and require an explicit trust "
                   "decision",
               &entry);
    retain_refusal(entry, outcome.code, outcome.diagnostic);
    return outcome;
  }

  PluginRegistry &registry = registries_.registry(entry.kind);
  // Capture both sides of a possible override before the atomic
  // registration so the acknowledged override can emit the AVUI-PLG-006
  // audit intent naming the replaced and replacing entries (name, version,
  // origin).
  const std::string entry_name = entry.name;
  const std::string entry_version = entry.version;
  const std::string entry_origin_package = origin_spelling(entry.origin);
  const RegisteredEntry *replaced = registry.lookup(entry.name);
  const std::string replaced_version =
      replaced != nullptr ? replaced->entry.version : std::string();
  const std::string replaced_origin =
      replaced != nullptr ? origin_spelling(replaced->entry.origin)
                          : std::string();
  const RegistrationResult result =
      registry.add(std::move(entry), std::move(contribution));
  if (!result.ok) {
    const RegistrationOutcome outcome =
        refuse(result.code, result.diagnostic, nullptr);
    return outcome;
  }
  RegistrationOutcome outcome;
  outcome.ok = true;
  if (result.code == "registry.overridden") {
    outcome.code = result.code;
    outcome.diagnostic = result.diagnostic;
    OverrideRecord record;
    record.name = entry_name;
    record.kind = registry_kind_spelling(registry.kind());
    record.replaced_version = replaced_version;
    record.replaced_origin = replaced_origin;
    record.replacing_version = entry_version;
    record.replacing_origin = entry_origin_package;
    retain_override(record);
    outcome.override = std::move(record);
  }
  return outcome;
}

RegistrationResult PluginManager::disable(RegistryKind kind,
                                          std::string_view name,
                                          std::string_view reason) {
  if (closed_) {
    RegistrationResult result;
    result.ok = false;
    result.code = "registry.closed";
    result.diagnostic = "the plugin manager is closed";
    return result;
  }
  return registries_.registry(kind).disable(name, reason);
}

RegistrationResult PluginManager::enable(RegistryKind kind,
                                         std::string_view name) {
  if (closed_) {
    RegistrationResult result;
    result.ok = false;
    result.code = "registry.closed";
    result.diagnostic = "the plugin manager is closed";
    return result;
  }
  return registries_.registry(kind).enable(name);
}

RegistrationResult PluginManager::quarantine(RegistryKind kind,
                                             std::string_view name,
                                             std::string_view reason) {
  if (closed_) {
    RegistrationResult result;
    result.ok = false;
    result.code = "registry.closed";
    result.diagnostic = "the plugin manager is closed";
    return result;
  }
  return registries_.registry(kind).quarantine(name, reason);
}

void PluginManager::add_diagnostic(PluginDiscoveryReport &report,
                                   std::string code, std::string message,
                                   std::string path) const {
  if (report.diagnostics.size() >= kMaxDiscoveryDiagnostics) {
    ++report.diagnostics_dropped;
    return;
  }
  PluginDiagnostic diagnostic;
  diagnostic.code = std::move(code);
  diagnostic.message = bounded(std::move(message));
  diagnostic.path = bounded(std::move(path));
  report.diagnostics.push_back(std::move(diagnostic));
}

PluginDiscoveryReport
PluginManager::discover(const PluginDiscoveryOptions &options) {
  PluginDiscoveryReport report;
  if (closed_) {
    add_diagnostic(report, "discovery.closed",
                   "the plugin manager is closed and refuses discovery", {});
    return report;
  }
  if (options.roots.size() > kMaxDiscoveryRoots || options.max_files == 0 ||
      options.max_files > kMaxDiscoveryFiles) {
    add_diagnostic(report, "discovery.options", "discovery bounds are invalid",
                   {});
    return report;
  }
  std::vector<std::filesystem::path> roots;
  for (const auto &root_spelling : options.roots) {
    try {
      std::error_code error;
      const auto root = std::filesystem::canonical(root_spelling, error);
      if (error) {
        throw std::runtime_error("configured plugin root is unavailable");
      }
      require_safe_plugin_root(root);
      if (std::find(roots.begin(), roots.end(), root) == roots.end()) {
        roots.push_back(root);
      }
    } catch (const std::exception &failure) {
      add_diagnostic(report, "discovery.root", failure.what(),
                     root_spelling.string());
    } catch (...) {
      add_diagnostic(report, "discovery.root", "unknown plugin root failure",
                     root_spelling.string());
    }
  }

  std::vector<std::filesystem::path> candidates;
  if (!options.hardened) {
    for (const auto &root : roots) {
      std::error_code error;
      std::filesystem::recursive_directory_iterator iterator(
          root, std::filesystem::directory_options::skip_permission_denied,
          error);
      const std::filesystem::recursive_directory_iterator end;
      for (; !error && iterator != end; iterator.increment(error)) {
        if (!iterator->is_regular_file(error)) {
          error.clear();
          continue;
        }
        const std::string name = iterator->path().filename().string();
        if (name.size() >= kPluginEntryFileSuffix.size() &&
            name.compare(name.size() - kPluginEntryFileSuffix.size(),
                         kPluginEntryFileSuffix.size(),
                         kPluginEntryFileSuffix) == 0) {
          candidates.push_back(iterator->path());
          if (candidates.size() >= options.max_files) {
            break;
          }
        }
      }
      if (candidates.size() >= options.max_files) {
        break;
      }
    }
  }
  for (const auto &file_spelling : options.explicit_files) {
    if (candidates.size() >= options.max_files) {
      add_diagnostic(report, "discovery.limit", "discovery file limit exceeded",
                     file_spelling.string());
      continue;
    }
    try {
      std::error_code error;
      const auto path = std::filesystem::weakly_canonical(file_spelling, error);
      if (error) {
        throw std::runtime_error("explicit plugin file is unavailable");
      }
      const auto root = std::find_if(
          roots.begin(), roots.end(), [&path](const auto &candidate) {
            const auto relative = path.lexically_relative(candidate);
            return !relative.empty() && *relative.begin() != "..";
          });
      if (root == roots.end()) {
        throw std::runtime_error(
            "explicit plugin file is outside every configured root");
      }
      candidates.push_back(path);
    } catch (const std::exception &failure) {
      add_diagnostic(report, "discovery.explicit", failure.what(),
                     file_spelling.string());
    }
  }
  std::sort(candidates.begin(), candidates.end());
  report.discovered_files = candidates.size();

  for (const auto &candidate : candidates) {
    DiscoveredEntries discovered;
    try {
      if (options.provider) {
        discovered = options.provider(candidate);
      } else {
        discovered = read_single_entry_file(candidate);
      }
    } catch (const std::exception &failure) {
      add_diagnostic(report, "discovery.load", failure.what(),
                     candidate.string());
      continue;
    } catch (...) {
      add_diagnostic(report, "discovery.load",
                     "unknown plugin provider failure", candidate.string());
      continue;
    }
    for (const nlohmann::json &document : discovered.documents) {
      if (!document.is_object()) {
        add_diagnostic(report, "discovery.document",
                       "contribution must contain registry-entry documents",
                       candidate.string());
        continue;
      }
      if (!options.allowlist.empty()) {
        const auto name = document.find("name");
        const auto origin = document.find("origin");
        const bool name_allowed =
            name != document.end() && name->is_string() &&
            options.allowlist.count(name->get<std::string>()) > 0;
        bool package_allowed = false;
        if (origin != document.end() && origin->is_object()) {
          const auto package = origin->find("package");
          package_allowed =
              package != origin->end() && package->is_string() &&
              options.allowlist.count(package->get<std::string>()) > 0;
        }
        if (!name_allowed && !package_allowed) {
          add_diagnostic(report, "discovery.allowlist",
                         "contribution is not on the discovery allowlist",
                         candidate.string());
          continue;
        }
      }
      PluginContribution contribution;
      contribution.module_keepalive = discovered.module_keepalive;
      const RegistrationOutcome outcome =
          register_document(document, contribution, false);
      if (outcome.ok) {
        report.registered.push_back(document.at("name").get<std::string>());
      } else {
        report.refused.push_back(outcome.code);
        add_diagnostic(report, outcome.code, outcome.diagnostic,
                       candidate.string());
      }
    }
  }
  return report;
}

nlohmann::json PluginManager::inspection() const {
  nlohmann::json projection = nlohmann::json::object();
  projection["schema"] = "avui.plugin-inspection/v1";
  projection["frameworkVersion"] = policy_.framework_version;
  projection["closed"] = closed_;
  nlohmann::json registries = nlohmann::json::array();
  const RegistryKind kinds[] = {
      RegistryKind::Widgets,     RegistryKind::Providers,
      RegistryKind::Commands,    RegistryKind::Transforms,
      RegistryKind::Themes,      RegistryKind::Backends,
      RegistryKind::Serializers, RegistryKind::ConfigExtensions,
      RegistryKind::DevTools};
  for (const RegistryKind kind : kinds) {
    const PluginRegistry &registry = registries_.registry(kind);
    nlohmann::json view = nlohmann::json::object();
    view["kind"] = registry_kind_spelling(kind);
    view["maxEntries"] = registry.max_entries();
    view["overflowRefusals"] = registry.overflow_refusals();
    nlohmann::json entries = nlohmann::json::array();
    for (const RegisteredEntry *slot : registry.entries()) {
      nlohmann::json entry = entry_to_json(slot->entry);
      entry["state"] = entry_runtime_state_spelling(slot->state);
      if (!slot->state_reason.empty()) {
        entry["stateReason"] = slot->state_reason;
      }
      entries.push_back(std::move(entry));
    }
    view["entries"] = std::move(entries);
    registries.push_back(std::move(view));
  }
  projection["registries"] = std::move(registries);

  nlohmann::json refused = nlohmann::json::array();
  for (const RefusedEntry &record : refused_) {
    nlohmann::json entry = entry_to_json(record.entry);
    entry["reason"] = record.code;
    entry["detail"] = record.reason;
    refused.push_back(std::move(entry));
  }
  projection["refusedEntries"] = std::move(refused);
  projection["refusedEntriesDropped"] = refusals_dropped_;
  nlohmann::json overrides = nlohmann::json::array();
  for (const OverrideRecord &record : overrides_) {
    nlohmann::json audit = nlohmann::json::object();
    audit["event"] = "plugin.registry.override";
    audit["name"] = record.name;
    audit["kind"] = record.kind;
    audit["replacedVersion"] = record.replaced_version;
    audit["replacedOriginPackage"] = record.replaced_origin;
    audit["replacingVersion"] = record.replacing_version;
    audit["replacingOriginPackage"] = record.replacing_origin;
    overrides.push_back(std::move(audit));
  }
  projection["overrideRecords"] = std::move(overrides);
  projection["overrideRecordsDropped"] = overrides_dropped_;
  return projection;
}

PluginCloseReport PluginManager::close() {
  PluginCloseReport report;
  if (closed_) {
    report.refused_entries_retained = refused_.size();
    report.override_records_retained = overrides_.size();
    return report;
  }
  std::size_t released = 0;
  for (const PluginRegistry *registry :
       {&registries_.widgets(), &registries_.providers(),
        &registries_.commands(), &registries_.transforms(),
        &registries_.themes(), &registries_.backends(),
        &registries_.serializers(), &registries_.config_extensions(),
        &registries_.dev_tools()}) {
    released += registry->size();
  }
  report.released_contributions = released;
  // Fixed registry order; each registry releases in exact reverse
  // registration order (factory first, module keepalive second).
  registries_.widgets().close();
  registries_.providers().close();
  registries_.commands().close();
  registries_.transforms().close();
  registries_.themes().close();
  registries_.backends().close();
  registries_.serializers().close();
  registries_.config_extensions().close();
  registries_.dev_tools().close();
  closed_ = true;
  report.refused_entries_retained = refused_.size();
  report.override_records_retained = overrides_.size();
  return report;
}

} // namespace avui::plugins
