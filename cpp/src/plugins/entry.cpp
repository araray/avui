// Table 14.9 registry-entry core implementation. See entry.hpp for the
// contract. The validator is a pure closed-rule checker; it never imports,
// executes factories, or touches the terminal, and it never echoes hostile
// input into diagnostics (violation classes and bounds only).
#include <avui/plugins/entry.hpp>

#include <avui/plugins/semver.hpp>

#include <algorithm>
#include <cctype>
#include <set>
#include <stdexcept>
#include <string>

namespace avui::plugins {
namespace {

bool ascii_lower(char item) {
  const auto code = static_cast<unsigned char>(item);
  return code >= 'a' && code <= 'z';
}

bool ascii_digit(char item) {
  const auto code = static_cast<unsigned char>(item);
  return code >= '0' && code <= '9';
}

bool ascii_lower_alnum_or_dash(char item) {
  return ascii_lower(item) || ascii_digit(item) || item == '-';
}

// One reverse-domain label: 1-63 chars, alnum first/last, dashes inside.
bool starts_with(std::string_view value, std::string_view prefix) {
  return value.size() >= prefix.size() &&
         value.substr(0, prefix.size()) == prefix;
}

bool valid_reverse_domain_label(std::string_view label) {
  if (label.empty() || label.size() > 63) {
    return false;
  }
  if (!ascii_lower_alnum_or_dash(label.front()) ||
      !ascii_lower_alnum_or_dash(label.back())) {
    return false;
  }
  if (label.size() == 1) {
    return ascii_lower(label.front()) || ascii_digit(label.front());
  }
  return std::all_of(label.begin(), label.end(),
                     [](char item) { return ascii_lower_alnum_or_dash(item); });
}

bool valid_short_framework_segment(std::string_view segment) {
  // lowercase letters/digits/dashes, no dot, must start with a letter
  if (segment.empty() || !ascii_lower(segment.front())) {
    return false;
  }
  return std::all_of(segment.begin(), segment.end(), [](char item) {
    return ascii_lower(item) || ascii_digit(item) || item == '-';
  });
}

// The `<segment>` after `<kind-prefix>:`: either a short framework name
// (no dot) or a reverse-domain qualified name (>= 2 dot-separated labels).
bool valid_name_segment(std::string_view segment) {
  if (segment.find('.') == std::string_view::npos) {
    return valid_short_framework_segment(segment);
  }
  std::size_t labels = 0;
  std::size_t offset = 0;
  while (offset <= segment.size()) {
    const std::size_t next = segment.find('.', offset);
    const std::string_view label = segment.substr(
        offset, next == std::string_view::npos ? std::string_view::npos
                                               : next - offset);
    if (!valid_reverse_domain_label(label)) {
      return false;
    }
    ++labels;
    if (next == std::string_view::npos) {
      break;
    }
    offset = next + 1;
  }
  return labels >= 2;
}

bool valid_capability(std::string_view value) {
  if (value.empty() || value.size() > kMaxCapabilityBytes) {
    return false;
  }
  std::size_t segments = 0;
  std::size_t offset = 0;
  while (offset <= value.size()) {
    const std::size_t next = value.find('.', offset);
    const std::string_view segment = value.substr(
        offset, next == std::string_view::npos ? std::string_view::npos
                                               : next - offset);
    if (segment.empty() || !ascii_lower(segment.front())) {
      return false;
    }
    if (!std::all_of(segment.begin(), segment.end(), [](char item) {
          const auto code = static_cast<unsigned char>(item);
          return ascii_lower(code) || ascii_digit(code) || item == '-';
        })) {
      return false;
    }
    ++segments;
    if (next == std::string_view::npos) {
      break;
    }
    offset = next + 1;
  }
  return segments >= 1 && segments <= 8;
}

bool valid_config_schema(std::string_view value) {
  if (value == "avui:empty") {
    return true;
  }
  if (value.size() > kMaxConfigSchemaBytes || !starts_with(value, "avui.")) {
    return false;
  }
  const std::size_t slash = value.rfind("/v");
  if (slash == std::string_view::npos || slash + 2 >= value.size()) {
    return false;
  }
  const std::string_view middle = value.substr(5, slash - 5);
  const std::string_view version = value.substr(slash + 2);
  if (middle.empty()) {
    return false;
  }
  std::size_t offset = 0;
  while (offset <= middle.size()) {
    const std::size_t next = middle.find('.', offset);
    const std::string_view part = middle.substr(
        offset, next == std::string_view::npos ? std::string_view::npos
                                               : next - offset);
    if (part.empty()) {
      return false;
    }
    // `avui(?:\.[a-z0-9-]+)+/v[1-9][0-9]*`
    if (!std::all_of(part.begin(), part.end(), [](char item) {
          const auto code = static_cast<unsigned char>(item);
          return ascii_lower(code) || ascii_digit(code) || item == '-';
        })) {
      return false;
    }
    if (next == std::string_view::npos) {
      break;
    }
    offset = next + 1;
  }
  if (!ascii_digit(version.front())) {
    return false;
  }
  if (version.front() == '0') {
    return false; // `v[1-9][0-9]*`
  }
  return std::all_of(version.begin(), version.end(),
                     [](char item) { return ascii_digit(item); });
}

bool valid_package_name(std::string_view value) {
  if (value.empty() || value.size() > kMaxOriginPackageBytes) {
    return false;
  }
  const auto ok = [](char item) {
    const auto code = static_cast<unsigned char>(item);
    return ascii_lower(code) || ascii_digit(code) || item == '.' ||
           item == '_' || item == '-';
  };
  if (!ok(value.front())) {
    return false;
  }
  return std::all_of(value.begin(), value.end(), ok);
}

bool valid_hash(std::string_view value) {
  if (!starts_with(value, "sha256:")) {
    return false;
  }
  const std::string_view digest = value.substr(7);
  if (digest.size() != 64) {
    return false;
  }
  return std::all_of(digest.begin(), digest.end(), [](char item) {
    const auto code = static_cast<unsigned char>(item);
    return ascii_digit(code) || (code >= 'a' && code <= 'f');
  });
}

bool valid_uri(std::string_view value) {
  if (value.empty() || value.size() > kMaxOriginUriBytes) {
    return false;
  }
  const std::size_t scheme_end = value.find("://");
  if (scheme_end == std::string_view::npos || scheme_end == 0) {
    return false;
  }
  if (!ascii_lower(value.front())) {
    return false;
  }
  for (std::size_t index = 0; index < scheme_end; ++index) {
    const auto code = static_cast<unsigned char>(value[index]);
    if (!(ascii_lower(code) || ascii_digit(code) || value[index] == '+' ||
          value[index] == '.' || value[index] == '-')) {
      return false;
    }
  }
  return std::none_of(value.begin() + scheme_end + 3, value.end(),
                      [](char item) {
                        const auto code = static_cast<unsigned char>(item);
                        return code <= 0x1f || code == 0x7f;
                      });
}

bool valid_path_text(std::string_view value) {
  if (value.empty() || value.size() > kMaxOriginPathBytes) {
    return false;
  }
  return std::none_of(value.begin(), value.end(), [](char item) {
    const auto code = static_cast<unsigned char>(item);
    return code <= 0x1f || code == 0x7f;
  });
}

struct KnownMembers {
  std::set<std::string> required;
  std::set<std::string> optional;
};

const KnownMembers &entry_members() {
  static const KnownMembers members = {
      {"schema", "kind", "name", "version", "framework", "capabilities",
       "origin", "configSchema", "factoryStatus", "apiStability",
       "trustIsolation", "priority", "summary", "status"},
      {"overrideAcknowledged", "deprecation"}};
  return members;
}

std::size_t value_depth(const nlohmann::json &value, std::size_t depth) {
  std::size_t deepest = depth;
  if (value.is_object()) {
    for (const auto &item : value.items()) {
      deepest = std::max(deepest, value_depth(item.value(), depth + 1));
    }
  } else if (value.is_array()) {
    for (const auto &item : value) {
      deepest = std::max(deepest, value_depth(item, depth + 1));
    }
  }
  return deepest;
}

void collect_unknown_members(const nlohmann::json &object,
                             const std::set<std::string> &closed,
                             std::set<std::string> &violations) {
  for (const auto &item : object.items()) {
    if (closed.count(item.key()) == 0) {
      violations.insert(std::string(ViolationClasses::kClosedMembers));
    }
  }
}

bool has_factory_smuggling(const nlohmann::json &object) {
  for (const auto &item : object.items()) {
    if (item.key() != "factoryStatus" &&
        item.key().find("factory") != std::string::npos) {
      return true;
    }
  }
  return false;
}

std::optional<RegistryKind> kind_from_document(const nlohmann::json &document) {
  const auto member = document.find("kind");
  if (member == document.end() || !member->is_string()) {
    return std::nullopt;
  }
  RegistryKind kind = RegistryKind::Widgets;
  if (!registry_kind_from_spelling(member->get<std::string>(), kind)) {
    return std::nullopt;
  }
  return kind;
}

void validate_name(const nlohmann::json &document,
                   std::set<std::string> &violations) {
  const auto member = document.find("name");
  if (member == document.end() || !member->is_string()) {
    return; // missing/wrong type is a closed-members violation
  }
  const std::string name = member->get<std::string>();
  const std::size_t colon = name.find(':');
  if (name.size() > kMaxNameBytes) {
    violations.insert(std::string(ViolationClasses::kBounds));
    violations.insert(std::string(ViolationClasses::kNameGrammar));
  }
  const std::optional<RegistryKind> kind = kind_from_document(document);
  const bool grammar_ok = valid_entry_name(name);
  if (!grammar_ok) {
    violations.insert(std::string(ViolationClasses::kNameGrammar));
    return;
  }
  // Grammar-valid: the frozen prefix of the name must match the declared
  // kind; an unknown kind can never correspond (AVUI-PLG-001).
  if (colon != std::string::npos) {
    const std::string prefix = name.substr(0, colon);
    bool matches_kind = false;
    if (kind.has_value()) {
      matches_kind = registry_kind_prefix(*kind) == prefix;
    }
    if (!matches_kind) {
      violations.insert(std::string(ViolationClasses::kNameKindCorrespondence));
    }
  }
}

void validate_framework(const nlohmann::json &document,
                        std::set<std::string> &violations) {
  const auto member = document.find("framework");
  if (member == document.end() || !member->is_string()) {
    return;
  }
  const std::string framework = member->get<std::string>();
  if (framework.size() > kMaxFrameworkBytes) {
    violations.insert(std::string(ViolationClasses::kBounds));
    violations.insert(std::string(ViolationClasses::kFrameworkRange));
    return;
  }
  if (!valid_framework_range(framework)) {
    violations.insert(std::string(ViolationClasses::kFrameworkRange));
  }
}

void validate_capabilities(const nlohmann::json &document,
                           std::set<std::string> &violations) {
  const auto member = document.find("capabilities");
  if (member == document.end() || !member->is_array()) {
    return;
  }
  std::set<std::string> seen;
  bool duplicate = false;
  for (const auto &item : *member) {
    if (!item.is_string()) {
      violations.insert(std::string(ViolationClasses::kCapabilityGrammar));
      continue;
    }
    const std::string capability = item.get<std::string>();
    if (!valid_capability(capability)) {
      violations.insert(std::string(ViolationClasses::kCapabilityGrammar));
    }
    if (!seen.insert(capability).second) {
      duplicate = true;
    }
  }
  if (duplicate) {
    violations.insert(std::string(ViolationClasses::kCapabilityGrammar));
  }
  if (member->size() > kMaxCapabilityItems) {
    violations.insert(std::string(ViolationClasses::kBounds));
  }
}

void validate_origin(const nlohmann::json &document,
                     std::set<std::string> &violations) {
  const auto member = document.find("origin");
  if (member == document.end() || !member->is_object()) {
    return;
  }
  const nlohmann::json &origin = *member;
  static const std::set<std::string> closed_origin = {"package", "publisher",
                                                      "path", "uri", "hash"};
  for (const auto &item : origin.items()) {
    if (closed_origin.count(item.key()) == 0) {
      violations.insert(std::string(ViolationClasses::kClosedMembers));
      // An unknown origin member is a supply-chain metadata violation too:
      // the origin projection is closed (AVUI-PLG-015).
      violations.insert(std::string(ViolationClasses::kOriginSupplyChain));
    }
  }
  const auto package = origin.find("package");
  const auto publisher = origin.find("publisher");
  if (package == origin.end() || !package->is_string() ||
      !valid_package_name(package->get<std::string>()) ||
      publisher == origin.end() || !publisher->is_string() ||
      publisher->get<std::string>().empty() ||
      publisher->get<std::string>().size() > kMaxSafeTextBytes ||
      !safe_text(publisher->get<std::string>())) {
    violations.insert(std::string(ViolationClasses::kOriginSupplyChain));
  }
  const auto path = origin.find("path");
  const auto uri = origin.find("uri");
  const bool has_path = path != origin.end() && path->is_string();
  const bool has_uri = uri != origin.end() && uri->is_string();
  if (has_path == has_uri) {
    violations.insert(std::string(ViolationClasses::kOriginSupplyChain));
  }
  if (has_path && !valid_path_text(path->get<std::string>())) {
    violations.insert(std::string(ViolationClasses::kBounds));
    violations.insert(std::string(ViolationClasses::kOriginSupplyChain));
  }
  if (has_uri && !valid_uri(uri->get<std::string>())) {
    violations.insert(std::string(ViolationClasses::kBounds));
    violations.insert(std::string(ViolationClasses::kOriginSupplyChain));
  }
  const auto hash = origin.find("hash");
  if (hash != origin.end()) {
    if (!hash->is_string() || !valid_hash(hash->get<std::string>())) {
      violations.insert(std::string(ViolationClasses::kOriginSupplyChain));
    }
  }
}

void validate_summary(const nlohmann::json &document,
                      std::set<std::string> &violations) {
  const auto member = document.find("summary");
  if (member == document.end() || !member->is_string()) {
    return;
  }
  const std::string summary = member->get<std::string>();
  if (summary.size() > kMaxSafeTextBytes) {
    violations.insert(std::string(ViolationClasses::kBounds));
    violations.insert(std::string(ViolationClasses::kSafeDiagnostics));
    return;
  }
  if (!safe_text(summary)) {
    violations.insert(std::string(ViolationClasses::kSafeDiagnostics));
  }
}

void validate_status_and_deprecation(const nlohmann::json &document,
                                     std::set<std::string> &violations) {
  static const std::set<std::string> closed_deprecation = {
      "code", "migrationNote", "removalVersion"};
  const auto status = document.find("status");
  EntryStatus parsed = EntryStatus::Active;
  bool status_known = false;
  if (status != document.end() && status->is_string()) {
    const std::string spelling = status->get<std::string>();
    if (spelling == "active") {
      parsed = EntryStatus::Active;
      status_known = true;
    } else if (spelling == "deprecated") {
      parsed = EntryStatus::Deprecated;
      status_known = true;
    } else if (spelling == "withdrawn") {
      parsed = EntryStatus::Withdrawn;
      status_known = true;
    } else {
      violations.insert(std::string(ViolationClasses::kStatusClosed));
    }
  }
  const auto deprecation = document.find("deprecation");
  const bool has_deprecation = deprecation != document.end();
  if (has_deprecation) {
    if (!deprecation->is_object()) {
      violations.insert(std::string(ViolationClasses::kDeprecationRecord));
    } else {
      for (const auto &item : deprecation->items()) {
        if (closed_deprecation.count(item.key()) == 0) {
          violations.insert(std::string(ViolationClasses::kClosedMembers));
        }
      }
      const auto code = deprecation->find("code");
      if (code == deprecation->end() || !code->is_string() ||
          code->get<std::string>().size() > kMaxDeprecationCodeBytes ||
          !valid_deprecation_code(code->get<std::string>())) {
        violations.insert(std::string(ViolationClasses::kDeprecationRecord));
      }
      const auto note = deprecation->find("migrationNote");
      if (note == deprecation->end() || !note->is_string() ||
          !safe_text(note->get<std::string>())) {
        violations.insert(std::string(ViolationClasses::kDeprecationRecord));
      }
      const auto removal = deprecation->find("removalVersion");
      if (removal == deprecation->end() || !removal->is_string() ||
          !valid_semver(removal->get<std::string>())) {
        violations.insert(std::string(ViolationClasses::kSemver));
        violations.insert(std::string(ViolationClasses::kDeprecationRecord));
      }
    }
  }
  if (status_known) {
    const bool needs_record =
        parsed == EntryStatus::Deprecated || parsed == EntryStatus::Withdrawn;
    if (needs_record && !has_deprecation) {
      violations.insert(std::string(ViolationClasses::kDeprecationRecord));
    }
    if (!needs_record && has_deprecation) {
      violations.insert(std::string(ViolationClasses::kDeprecationRecord));
      violations.insert(std::string(ViolationClasses::kClosedMembers));
    }
  }
}

} // namespace

std::string registry_kind_spelling(RegistryKind kind) {
  switch (kind) {
  case RegistryKind::Widgets:
    return "widgets";
  case RegistryKind::Providers:
    return "providers";
  case RegistryKind::Commands:
    return "commands";
  case RegistryKind::Transforms:
    return "transforms";
  case RegistryKind::Themes:
    return "themes";
  case RegistryKind::Backends:
    return "backends";
  case RegistryKind::Serializers:
    return "serializers";
  case RegistryKind::ConfigExtensions:
    return "config-extensions";
  case RegistryKind::DevTools:
    return "dev-tools";
  }
  return "widgets";
}

std::string registry_kind_prefix(RegistryKind kind) {
  switch (kind) {
  case RegistryKind::Widgets:
    return "widget";
  case RegistryKind::Providers:
    return "provider";
  case RegistryKind::Commands:
    return "command";
  case RegistryKind::Transforms:
    return "transform";
  case RegistryKind::Themes:
    return "theme";
  case RegistryKind::Backends:
    return "backend";
  case RegistryKind::Serializers:
    return "serializer";
  case RegistryKind::ConfigExtensions:
    return "config-extension";
  case RegistryKind::DevTools:
    return "devtool";
  }
  return "widget";
}

bool registry_kind_from_spelling(std::string_view spelling, RegistryKind &out) {
  static const std::pair<std::string_view, RegistryKind> table[] = {
      {"widgets", RegistryKind::Widgets},
      {"providers", RegistryKind::Providers},
      {"commands", RegistryKind::Commands},
      {"transforms", RegistryKind::Transforms},
      {"themes", RegistryKind::Themes},
      {"backends", RegistryKind::Backends},
      {"serializers", RegistryKind::Serializers},
      {"config-extensions", RegistryKind::ConfigExtensions},
      {"dev-tools", RegistryKind::DevTools},
  };
  for (const auto &entry : table) {
    if (entry.first == spelling) {
      out = entry.second;
      return true;
    }
  }
  return false;
}

std::string factory_status_spelling(FactoryStatus value) {
  return value == FactoryStatus::InProcess ? "in-process" : "inert";
}

std::string api_stability_spelling(ApiStability value) {
  switch (value) {
  case ApiStability::Stable:
    return "stable";
  case ApiStability::Provisional:
    return "provisional";
  case ApiStability::Internal:
    return "internal";
  }
  return "stable";
}

std::string trust_isolation_spelling(TrustIsolation value) {
  return value == TrustIsolation::InProcessTrusted ? "in-process-trusted"
                                                   : "out-of-process-isolated";
}

std::string entry_status_spelling(EntryStatus value) {
  switch (value) {
  case EntryStatus::Active:
    return "active";
  case EntryStatus::Deprecated:
    return "deprecated";
  case EntryStatus::Withdrawn:
    return "withdrawn";
  }
  return "active";
}

bool valid_semver(std::string_view value) {
  Semver parsed;
  return try_parse_semver(value, parsed);
}

bool valid_framework_range(std::string_view value) {
  return framework_range_valid(value);
}

bool valid_entry_name(std::string_view name) {
  if (name.empty() || name.size() > kMaxNameBytes) {
    return false;
  }
  static const std::string_view prefixes[] = {
      "widget",  "provider",   "command",          "transform", "theme",
      "backend", "serializer", "config-extension", "devtool"};
  const std::size_t colon = name.find(':');
  if (colon == std::string_view::npos) {
    return false;
  }
  const std::string_view prefix = name.substr(0, colon);
  bool prefix_known = false;
  for (const std::string_view candidate : prefixes) {
    if (candidate == prefix) {
      prefix_known = true;
      break;
    }
  }
  if (!prefix_known) {
    return false;
  }
  return valid_name_segment(name.substr(colon + 1));
}

bool valid_entry_name_for_kind(std::string_view name, RegistryKind kind) {
  return valid_entry_name(name) &&
         starts_with(name, registry_kind_prefix(kind) + ":");
}

bool safe_text(std::string_view value) {
  if (value.empty() || value.size() > kMaxSafeTextBytes) {
    return false;
  }
  return std::none_of(value.begin(), value.end(), [](char item) {
    const auto code = static_cast<unsigned char>(item);
    return code <= 0x1f || code == 0x7f;
  });
}

std::string origin_spelling(const EntryOrigin &origin) {
  std::string location;
  if (origin.path.has_value()) {
    location = *origin.path;
  } else if (origin.uri.has_value()) {
    location = *origin.uri;
  }
  std::string spelling = origin.package;
  if (!location.empty()) {
    spelling += "@";
    spelling += location;
  }
  return spelling;
}

bool valid_deprecation_code(std::string_view value) {
  if (value.empty() || value.size() > kMaxDeprecationCodeBytes ||
      !starts_with(value, "AVL-") || value.size() == 4) {
    return false;
  }
  return std::all_of(value.begin() + 4, value.end(), [](char item) {
    const auto code = static_cast<unsigned char>(item);
    return (code >= 'A' && code <= 'Z') || ascii_digit(code) || item == '-';
  });
}

std::vector<std::string>
validate_entry_document(const nlohmann::json &document) {
  std::set<std::string> violations;
  if (!document.is_object()) {
    violations.insert(std::string(ViolationClasses::kClosedMembers));
    return {violations.begin(), violations.end()};
  }
  const std::string canonical = document.dump();
  if (canonical.size() > kMaxDocumentBytes) {
    violations.insert(std::string(ViolationClasses::kBounds));
  }
  if (value_depth(document, 0) > kMaxDocumentDepth) {
    violations.insert(std::string(ViolationClasses::kBounds));
  }

  const KnownMembers &members = entry_members();
  for (const auto &item : document.items()) {
    if (members.required.count(item.key()) == 0 &&
        members.optional.count(item.key()) == 0) {
      violations.insert(std::string(ViolationClasses::kClosedMembers));
    }
    if (item.key() != "factoryStatus" &&
        item.key().find("factory") != std::string::npos) {
      violations.insert(std::string(ViolationClasses::kNoFactorySerialization));
      violations.insert(std::string(ViolationClasses::kClosedMembers));
    }
  }
  for (const std::string &required : members.required) {
    if (document.find(required) == document.end()) {
      violations.insert(std::string(ViolationClasses::kClosedMembers));
    }
  }

  const auto schema = document.find("schema");
  if (schema == document.end() || !schema->is_string() ||
      schema->get<std::string>() != kRegistryEntrySchema) {
    violations.insert(std::string(ViolationClasses::kSchemaDiscriminator));
  }

  if (kind_from_document(document) == std::nullopt) {
    violations.insert(std::string(ViolationClasses::kKindClosed));
  }

  const auto name = document.find("name");
  if (name == document.end() || !name->is_string()) {
    violations.insert(std::string(ViolationClasses::kClosedMembers));
  }
  const auto version = document.find("version");
  if (version == document.end() || !version->is_string() ||
      !valid_semver(version->get<std::string>())) {
    if (version != document.end() && version->is_string()) {
      violations.insert(std::string(ViolationClasses::kSemver));
    }
  }
  const auto priority = document.find("priority");
  if (priority != document.end() &&
      (!priority->is_number_integer() || priority->get<int>() < 0 ||
       priority->get<int>() > 65535)) {
    violations.insert(std::string(ViolationClasses::kBounds));
  }
  const auto summary = document.find("summary");
  if (summary == document.end() || !summary->is_string()) {
    violations.insert(std::string(ViolationClasses::kClosedMembers));
  }

  validate_name(document, violations);
  validate_framework(document, violations);
  validate_capabilities(document, violations);
  validate_origin(document, violations);
  validate_summary(document, violations);
  validate_status_and_deprecation(document, violations);

  const auto config_schema = document.find("configSchema");
  if (config_schema != document.end() && config_schema->is_string() &&
      !valid_config_schema(config_schema->get<std::string>())) {
    violations.insert(std::string(ViolationClasses::kConfigSchemaId));
  }
  const auto factory_status = document.find("factoryStatus");
  if (factory_status != document.end() && factory_status->is_string()) {
    const std::string spelling = factory_status->get<std::string>();
    if (spelling != "in-process" && spelling != "inert") {
      violations.insert(std::string(ViolationClasses::kClosedMembers));
    }
  }
  const auto api_stability = document.find("apiStability");
  if (api_stability != document.end() && api_stability->is_string()) {
    const std::string spelling = api_stability->get<std::string>();
    if (spelling != "stable" && spelling != "provisional" &&
        spelling != "internal") {
      violations.insert(std::string(ViolationClasses::kClosedMembers));
    }
  }
  const auto trust = document.find("trustIsolation");
  if (trust != document.end() && trust->is_string()) {
    const std::string spelling = trust->get<std::string>();
    if (spelling != "in-process-trusted" &&
        spelling != "out-of-process-isolated") {
      violations.insert(std::string(ViolationClasses::kTrustIsolation));
    }
  }

  std::vector<std::string> result(violations.begin(), violations.end());
  return result;
}

RegistryEntry entry_from_json(const nlohmann::json &document) {
  const std::vector<std::string> violations = validate_entry_document(document);
  if (!violations.empty()) {
    std::string joined;
    for (const std::string &violation : violations) {
      if (!joined.empty()) {
        joined += ",";
      }
      joined += violation;
    }
    throw std::invalid_argument("registry entry document violates the closed "
                                "avui.registry-entry/v1 rules: " +
                                joined);
  }
  RegistryEntry entry;
  RegistryKind kind = RegistryKind::Widgets;
  registry_kind_from_spelling(document.at("kind").get<std::string>(), kind);
  entry.kind = kind;
  entry.name = document.at("name").get<std::string>();
  entry.version = document.at("version").get<std::string>();
  entry.framework = document.at("framework").get<std::string>();
  entry.config_schema = document.at("configSchema").get<std::string>();
  entry.summary = document.at("summary").get<std::string>();
  for (const auto &capability : document.at("capabilities")) {
    entry.capabilities.push_back(capability.get<std::string>());
  }
  const nlohmann::json &origin = document.at("origin");
  entry.origin.package = origin.at("package").get<std::string>();
  entry.origin.publisher = origin.at("publisher").get<std::string>();
  if (origin.find("path") != origin.end()) {
    entry.origin.path = origin.at("path").get<std::string>();
  }
  if (origin.find("uri") != origin.end()) {
    entry.origin.uri = origin.at("uri").get<std::string>();
  }
  if (origin.find("hash") != origin.end()) {
    entry.origin.hash = origin.at("hash").get<std::string>();
  }
  const std::string factory = document.at("factoryStatus").get<std::string>();
  entry.factory_status =
      factory == "inert" ? FactoryStatus::Inert : FactoryStatus::InProcess;
  const std::string stability = document.at("apiStability").get<std::string>();
  if (stability == "provisional") {
    entry.api_stability = ApiStability::Provisional;
  } else if (stability == "internal") {
    entry.api_stability = ApiStability::Internal;
  } else {
    entry.api_stability = ApiStability::Stable;
  }
  const std::string trust = document.at("trustIsolation").get<std::string>();
  entry.trust_isolation = trust == "out-of-process-isolated"
                              ? TrustIsolation::OutOfProcessIsolated
                              : TrustIsolation::InProcessTrusted;
  entry.priority =
      static_cast<std::uint16_t>(document.at("priority").get<int>());
  const std::string status = document.at("status").get<std::string>();
  if (status == "deprecated") {
    entry.status = EntryStatus::Deprecated;
  } else if (status == "withdrawn") {
    entry.status = EntryStatus::Withdrawn;
  } else {
    entry.status = EntryStatus::Active;
  }
  if (document.find("overrideAcknowledged") != document.end()) {
    entry.override_acknowledged =
        document.at("overrideAcknowledged").get<bool>();
  }
  if (document.find("deprecation") != document.end()) {
    EntryDeprecation record;
    record.code = document.at("deprecation").at("code").get<std::string>();
    record.migration_note =
        document.at("deprecation").at("migrationNote").get<std::string>();
    record.removal_version =
        document.at("deprecation").at("removalVersion").get<std::string>();
    entry.deprecation = record;
  }
  return entry;
}

nlohmann::json entry_to_json(const RegistryEntry &entry) {
  nlohmann::json document = nlohmann::json::object();
  document["schema"] = std::string(kRegistryEntrySchema);
  document["kind"] = registry_kind_spelling(entry.kind);
  document["name"] = entry.name;
  document["version"] = entry.version;
  document["framework"] = entry.framework;
  document["capabilities"] = entry.capabilities;
  nlohmann::json origin = nlohmann::json::object();
  origin["package"] = entry.origin.package;
  origin["publisher"] = entry.origin.publisher;
  if (entry.origin.path.has_value()) {
    origin["path"] = *entry.origin.path;
  }
  if (entry.origin.uri.has_value()) {
    origin["uri"] = *entry.origin.uri;
  }
  if (entry.origin.hash.has_value()) {
    origin["hash"] = *entry.origin.hash;
  }
  document["origin"] = std::move(origin);
  document["configSchema"] = entry.config_schema;
  document["factoryStatus"] = factory_status_spelling(entry.factory_status);
  document["apiStability"] = api_stability_spelling(entry.api_stability);
  document["trustIsolation"] = trust_isolation_spelling(entry.trust_isolation);
  document["priority"] = entry.priority;
  document["summary"] = entry.summary;
  document["status"] = entry_status_spelling(entry.status);
  if (entry.override_acknowledged) {
    document["overrideAcknowledged"] = true;
  }
  if (entry.deprecation.has_value()) {
    nlohmann::json record = nlohmann::json::object();
    record["code"] = entry.deprecation->code;
    record["migrationNote"] = entry.deprecation->migration_note;
    record["removalVersion"] = entry.deprecation->removal_version;
    document["deprecation"] = std::move(record);
  }
  return document;
}

} // namespace avui::plugins
