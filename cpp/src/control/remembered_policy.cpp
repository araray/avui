#include <avui/control/remembered_policy.hpp>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cmath>
#include <limits>
#include <set>
#include <utility>

#include <avui/text/utf8.hpp>

namespace avui::control {
namespace {

constexpr std::size_t kMaximumPatternBytes = 65'536;
constexpr std::size_t kMaximumJsonDepth = 64;
constexpr std::size_t kMaximumJsonNodes = 100'000;

[[noreturn]] void fail(const std::string &message) {
  throw RememberedPolicyError("avui::control::remembered-policy: " + message);
}

void bounded_text(std::string_view value, std::string_view field,
                  std::size_t maximum) {
  if (value.empty() || value.size() > maximum ||
      value.find('\0') != std::string_view::npos ||
      !text::is_valid_utf8(value)) {
    fail(std::string(field) + " must be bounded valid text");
  }
}

bool exact_json(const nlohmann::json &value, std::size_t depth,
                std::size_t &nodes) {
  ++nodes;
  if (depth > kMaximumJsonDepth || nodes > kMaximumJsonNodes) {
    return false;
  }
  if (value.is_null() || value.is_boolean() || value.is_number_integer() ||
      value.is_number_unsigned()) {
    return true;
  }
  if (value.is_number_float()) {
    return std::isfinite(value.get<double>());
  }
  if (value.is_string()) {
    return text::is_valid_utf8(value.get_ref<const std::string &>());
  }
  if (value.is_array()) {
    return std::all_of(value.begin(), value.end(), [&](const auto &entry) {
      return exact_json(entry, depth + 1, nodes);
    });
  }
  if (value.is_object()) {
    for (const auto &[key, entry] : value.items()) {
      if (!text::is_valid_utf8(key) || !exact_json(entry, depth + 1, nodes)) {
        return false;
      }
    }
    return true;
  }
  return false;
}

bool grant_valid(GrantId value) {
  return remembered_policy_grant_from_string(to_string(value)).has_value();
}

std::int64_t system_wall_time_ms() {
  const auto value = std::chrono::duration_cast<std::chrono::milliseconds>(
                         std::chrono::system_clock::now().time_since_epoch())
                         .count();
  return value < 0 ? 0 : value;
}

std::string new_identifier(std::int64_t now) {
  static std::atomic<std::uint64_t> sequence{0};
  return "policy-" + std::to_string(now) + "-" + std::to_string(++sequence);
}

std::int64_t json_int64(const nlohmann::json &value, std::string_view field) {
  if (!value.is_number_integer() && !value.is_number_unsigned()) {
    fail(std::string(field) + " must be an integer");
  }
  try {
    return value.get<std::int64_t>();
  } catch (const std::exception &) {
    fail(std::string(field) + " is outside int64 bounds");
  }
}

RememberedPolicyDecision record_from_json(const nlohmann::json &value) {
  static const std::set<std::string> required = {
      "id",         "capability",     "scope",
      "operation",  "target_pattern", "argument_pattern",
      "created_ms", "expires_ms",     "required_trust"};
  if (!value.is_object() || value.size() != required.size()) {
    fail("persisted decision has an invalid object shape");
  }
  for (const auto &[key, child] : value.items()) {
    (void)child;
    if (required.count(key) == 0) {
      fail("persisted decision has an invalid object shape");
    }
  }
  if (!value.at("id").is_string() || !value.at("capability").is_string() ||
      !value.at("scope").is_string() || !value.at("operation").is_string() ||
      !value.at("target_pattern").is_string() ||
      !value.at("argument_pattern").is_object() ||
      !value.at("required_trust").is_string()) {
    fail("persisted decision has invalid field types");
  }
  const auto capability = remembered_policy_grant_from_string(
      value.at("capability").get<std::string>());
  if (!capability) {
    fail("persisted decision capability is unknown");
  }
  RememberedPolicyDecision result;
  result.identifier = value.at("id").get<std::string>();
  result.capability = *capability;
  result.scope = value.at("scope").get<std::string>();
  result.operation = value.at("operation").get<std::string>();
  result.target_pattern = value.at("target_pattern").get<std::string>();
  result.argument_pattern = value.at("argument_pattern");
  result.created_ms = json_int64(value.at("created_ms"), "created_ms");
  result.expires_ms = json_int64(value.at("expires_ms"), "expires_ms");
  result.required_trust = value.at("required_trust").get<std::string>();
  result.validate();
  return result;
}

} // namespace

std::optional<GrantId>
remembered_policy_grant_from_string(std::string_view value) noexcept {
  if (value == "tree.read")
    return GrantId::TreeRead;
  if (value == "state.read")
    return GrantId::StateRead;
  if (value == "command.invoke")
    return GrantId::CommandInvoke;
  if (value == "property.write")
    return GrantId::PropertyWrite;
  if (value == "input.inject")
    return GrantId::InputInject;
  if (value == "provider.exec" || value == "process.execute")
    return GrantId::ProviderExec;
  if (value == "fs.read" || value == "filesystem.read")
    return GrantId::FsRead;
  if (value == "fs.write" || value == "filesystem.write")
    return GrantId::FsWrite;
  if (value == "net.access" || value == "network.access" ||
      value == "network.http")
    return GrantId::NetAccess;
  if (value == "secret.reveal" || value == "secrets.reveal")
    return GrantId::SecretReveal;
  if (value == "data.export")
    return GrantId::DataExport;
  if (value == "lifecycle.control")
    return GrantId::LifecycleControl;
  if (value == "approval.manage")
    return GrantId::ApprovalManage;
  return std::nullopt;
}

void RememberedPolicyDecision::validate() const {
  bounded_text(identifier, "identifier", 256);
  if (!grant_valid(capability)) {
    fail("capability is invalid");
  }
  if (capability == GrantId::SecretReveal ||
      capability == GrantId::ApprovalManage) {
    fail("capability cannot be remembered");
  }
  if (scope != "scoped") {
    fail("persisted scope must be scoped");
  }
  bounded_text(operation, "operation", 128);
  bounded_text(target_pattern, "target pattern", 4'096);
  if (!argument_pattern.is_object()) {
    fail("argument pattern must be an object");
  }
  std::size_t nodes = 0;
  if (!exact_json(argument_pattern, 0, nodes) ||
      argument_pattern.dump().size() > kMaximumPatternBytes) {
    fail("argument pattern exceeds exact JSON bounds");
  }
  if (created_ms < 0 || expires_ms <= created_ms) {
    fail("decision expiry is invalid");
  }
  if (required_trust != "trusted") {
    fail("decision trust ceiling is invalid");
  }
}

nlohmann::json RememberedPolicyDecision::to_json() const {
  validate();
  return {{"id", identifier},
          {"capability", to_string(capability)},
          {"scope", scope},
          {"operation", operation},
          {"target_pattern", target_pattern},
          {"argument_pattern", argument_pattern},
          {"created_ms", created_ms},
          {"expires_ms", expires_ms},
          {"required_trust", required_trust}};
}

RememberedPolicyRegistry::RememberedPolicyRegistry(
    RememberedPolicyOptions options)
    : options_(std::move(options)) {
  if (options_.default_ttl_ms < kMinimumRememberedPolicyTtlMs ||
      options_.default_ttl_ms > kMaximumRememberedPolicyTtlMs) {
    fail("default TTL is outside the supported bounds");
  }
  if (options_.max_entries == 0 ||
      options_.max_entries > kMaximumRememberedPolicyDecisions) {
    fail("entry bound is invalid");
  }
  if (!options_.wall_time_ms) {
    options_.wall_time_ms = system_wall_time_ms;
  }
}

std::int64_t RememberedPolicyRegistry::now_ms() const {
  const std::int64_t selected = options_.wall_time_ms();
  return selected < 0 ? 0 : selected;
}

void RememberedPolicyRegistry::diagnose(std::string message) const {
  if (options_.diagnostic_sink) {
    options_.diagnostic_sink(std::move(message));
  }
}

RememberedPolicyDecision
RememberedPolicyRegistry::remember(GrantId capability, std::string operation,
                                   std::string target_pattern,
                                   nlohmann::json argument_pattern) {
  if (!options_.enabled || !options_.trusted) {
    fail("remembered decisions require enabled trusted posture");
  }
  const std::int64_t now = now_ms();
  if (now >
      std::numeric_limits<std::int64_t>::max() - options_.default_ttl_ms) {
    fail("wall clock is outside the supported expiry range");
  }
  RememberedPolicyDecision result;
  result.identifier = new_identifier(now);
  result.capability = capability;
  result.operation = std::move(operation);
  result.target_pattern = std::move(target_pattern);
  result.argument_pattern = std::move(argument_pattern);
  result.created_ms = now;
  result.expires_ms = now + options_.default_ttl_ms;
  result.validate();
  {
    std::lock_guard<std::mutex> lock(mutex_);
    const auto active = std::count_if(
        records_.begin(), records_.end(),
        [now](const auto &record) { return record.expires_ms > now; });
    if (static_cast<std::size_t>(active) >= options_.max_entries) {
      fail("active decision bound is full");
    }
    records_.erase(std::remove_if(records_.begin(), records_.end(),
                                  [now](const auto &record) {
                                    return record.expires_ms <= now;
                                  }),
                   records_.end());
    records_.push_back(result);
  }
  try {
    if (options_.change_sink)
      options_.change_sink();
  } catch (...) {
    std::lock_guard<std::mutex> lock(mutex_);
    records_.erase(std::remove_if(records_.begin(), records_.end(),
                                  [&](const auto &item) {
                                    return item.identifier == result.identifier;
                                  }),
                   records_.end());
    throw;
  }
  return result;
}

bool RememberedPolicyRegistry::target_matches(std::string_view pattern,
                                              std::string_view target) {
  if (pattern == "*")
    return true;
  if (!pattern.empty() && pattern.back() == '*') {
    pattern.remove_suffix(1);
    return target.substr(0, pattern.size()) == pattern;
  }
  return pattern == target;
}

bool RememberedPolicyRegistry::arguments_match(
    const nlohmann::json &pattern, const nlohmann::json &arguments) {
  if (!pattern.is_object() || !arguments.is_object())
    return false;
  bool predicates = false;
  std::set<std::string> consumed;
  for (const auto &[key, expected] : pattern.items()) {
    constexpr std::string_view suffix = "_prefix";
    if (key.size() > suffix.size() &&
        key.compare(key.size() - suffix.size(), suffix.size(), suffix) == 0) {
      predicates = true;
      const std::string source = key.substr(0, key.size() - suffix.size());
      const auto found = arguments.find(source);
      if (!expected.is_string() || found == arguments.end() ||
          !found->is_string() ||
          found->get_ref<const std::string &>().rfind(
              expected.get_ref<const std::string &>(), 0) != 0) {
        return false;
      }
      consumed.insert(source);
      continue;
    }
    const auto found = arguments.find(key);
    if (found == arguments.end() || *found != expected)
      return false;
    consumed.insert(key);
  }
  return predicates ? consumed.size() == arguments.size()
                    : pattern == arguments;
}

std::optional<RememberedPolicyDecision>
RememberedPolicyRegistry::match(GrantId capability, std::string_view operation,
                                std::string_view target,
                                const nlohmann::json &arguments) const {
  if (!options_.enabled || !options_.trusted ||
      capability == GrantId::SecretReveal ||
      capability == GrantId::ApprovalManage) {
    return std::nullopt;
  }
  const std::int64_t now = now_ms();
  std::lock_guard<std::mutex> lock(mutex_);
  const auto found =
      std::find_if(records_.rbegin(), records_.rend(), [&](const auto &record) {
        return record.expires_ms > now && record.required_trust == "trusted" &&
               record.capability == capability &&
               record.operation == operation &&
               target_matches(record.target_pattern, target) &&
               arguments_match(record.argument_pattern, arguments);
      });
  return found == records_.rend()
             ? std::optional<RememberedPolicyDecision>{}
             : std::optional<RememberedPolicyDecision>{*found};
}

bool RememberedPolicyRegistry::matches(std::string_view identifier,
                                       GrantId capability,
                                       std::string_view operation,
                                       std::string_view target,
                                       const nlohmann::json &arguments) const {
  if (!options_.enabled || !options_.trusted ||
      capability == GrantId::SecretReveal ||
      capability == GrantId::ApprovalManage) {
    return false;
  }
  const std::int64_t now = now_ms();
  std::lock_guard<std::mutex> lock(mutex_);
  const auto found =
      std::find_if(records_.begin(), records_.end(), [&](const auto &record) {
        return record.identifier == identifier && record.expires_ms > now &&
               record.required_trust == "trusted" &&
               record.capability == capability &&
               record.operation == operation &&
               target_matches(record.target_pattern, target) &&
               arguments_match(record.argument_pattern, arguments);
      });
  return found != records_.end();
}

bool RememberedPolicyRegistry::revoke(std::string_view identifier) {
  RememberedPolicyDecision removed;
  {
    std::lock_guard<std::mutex> lock(mutex_);
    const auto found =
        std::find_if(records_.begin(), records_.end(), [&](const auto &record) {
          return record.identifier == identifier;
        });
    if (found == records_.end())
      return false;
    removed = *found;
    records_.erase(found);
  }
  try {
    if (options_.change_sink)
      options_.change_sink();
  } catch (...) {
    std::lock_guard<std::mutex> lock(mutex_);
    records_.push_back(std::move(removed));
    throw;
  }
  return true;
}

std::size_t RememberedPolicyRegistry::clear() {
  std::vector<RememberedPolicyDecision> removed;
  {
    std::lock_guard<std::mutex> lock(mutex_);
    removed.swap(records_);
  }
  if (removed.empty())
    return 0;
  try {
    if (options_.change_sink)
      options_.change_sink();
  } catch (...) {
    std::lock_guard<std::mutex> lock(mutex_);
    records_ = std::move(removed);
    throw;
  }
  return removed.size();
}

std::vector<RememberedPolicyDecision> RememberedPolicyRegistry::active() const {
  const std::int64_t now = now_ms();
  std::vector<RememberedPolicyDecision> result;
  std::lock_guard<std::mutex> lock(mutex_);
  for (const auto &record : records_) {
    if (options_.enabled && options_.trusted && record.expires_ms > now)
      result.push_back(record);
  }
  return result;
}

nlohmann::json RememberedPolicyRegistry::inspection() const {
  nlohmann::json entries = nlohmann::json::array();
  for (const auto &record : active())
    entries.push_back(record.to_json());
  return {{"schema", "avui.approvals.policy/v1"},
          {"enabled", options_.enabled},
          {"trusted", options_.trusted},
          {"count", entries.size()},
          {"entries", std::move(entries)}};
}

void RememberedPolicyRegistry::restore(
    const persistence::SnapshotSection &section) {
  if (section.schema != "avui.session/v1" || section.version != 3 ||
      !section.fields.is_object()) {
    diagnose("remembered approval policy ignored an unsupported agent-session "
             "section");
    return;
  }
  const auto approvals = section.fields.find("approvals");
  if (approvals == section.fields.end())
    return;
  if (!approvals->is_object() || approvals->size() != 1 ||
      !approvals->contains("remembered") ||
      !approvals->at("remembered").is_array()) {
    diagnose("remembered approval policy ignored an invalid approvals field");
    return;
  }
  if (!options_.enabled) {
    if (!approvals->at("remembered").empty()) {
      diagnose("remembered approval policy ignored entries because the feature "
               "is disabled");
    }
    return;
  }
  if (!options_.trusted) {
    if (!approvals->at("remembered").empty()) {
      diagnose("remembered approval policy ignored entries whose trusted "
               "posture is no longer satisfied");
    }
    return;
  }
  const std::int64_t now = now_ms();
  std::vector<RememberedPolicyDecision> restored;
  std::set<std::string> identifiers;
  for (const auto &value : approvals->at("remembered")) {
    try {
      RememberedPolicyDecision record = record_from_json(value);
      if (record.expires_ms <= now) {
        diagnose("remembered approval policy ignored expired entry '" +
                 record.identifier + "'");
        continue;
      }
      if (!identifiers.insert(record.identifier).second) {
        diagnose("remembered approval policy ignored duplicate entry '" +
                 record.identifier + "'");
        continue;
      }
      if (restored.size() >= options_.max_entries) {
        diagnose("remembered approval policy ignored entries beyond its bound");
        break;
      }
      restored.push_back(std::move(record));
    } catch (const std::exception &error) {
      diagnose(
          std::string("remembered approval policy ignored invalid entry: ") +
          error.what());
    }
  }
  std::lock_guard<std::mutex> lock(mutex_);
  records_ = std::move(restored);
}

persistence::SnapshotSection RememberedPolicyRegistry::snapshot_section(
    nlohmann::json retained_fields) const {
  if (!retained_fields.is_object())
    retained_fields = nlohmann::json::object();
  nlohmann::json remembered = nlohmann::json::array();
  for (const auto &record : active())
    remembered.push_back(record.to_json());
  retained_fields["approvals"] = {{"remembered", std::move(remembered)}};
  return {"avui.session/v1", 3, std::move(retained_fields)};
}

} // namespace avui::control
