#include <avui/control/dispatcher.hpp>

#include <algorithm>
#include <cctype>
#include <deque>
#include <limits>
#include <map>
#include <mutex>
#include <set>
#include <utility>
#include <vector>

#include <avui/control/approval.hpp>
#include <avui/control/audit.hpp>
#include <avui/control/policy.hpp>
#include <avui/control/runtime_objects.hpp>
#include <avui/control/session.hpp>
#include <avui/core/address.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/text/utf8.hpp>

namespace avui::control {
namespace {

constexpr std::size_t kMaximumListMembers = 10'000;
constexpr std::size_t kDefaultPageSize = 100;
constexpr std::size_t kMaximumPageSize = 1000;
constexpr std::size_t kMaximumSubscriptionsPerSession = 64;
constexpr std::size_t kMaximumParkedEnvelopes = kMaximumPendingApprovals;
constexpr std::int64_t kWatchPollIntervalMs = 50;
constexpr std::size_t kMaximumCommandIdempotencyEntries = 1024;

[[noreturn]] void envelope_fail(const std::string &message) {
  throw ControlEnvelopeError(ControlErrorCode::ValidationFailed, message);
}

void require_text(std::string_view value, std::string_view field) {
  if (value.empty() || value.find('\0') != std::string_view::npos ||
      !text::is_valid_utf8(value) ||
      text::decode_to_utf32(value).size() > 1024) {
    throw std::invalid_argument(std::string(field) +
                                " must be bounded non-empty text");
  }
}

bool known_category(std::string_view category) {
  static const std::set<std::string> values = {
      "config",  "property",    "widget",   "provider",  "view",
      "backend", "application", "protocol", "capability"};
  return values.count(std::string(category)) != 0;
}

StructuredControlError
error(ControlErrorCode code, std::string category, bool retryable,
      std::string message,
      std::optional<nlohmann::json> context = std::nullopt) {
  StructuredControlError result{code, std::move(category), retryable,
                                std::move(message), std::move(context)};
  result.validate();
  return result;
}

struct DispatchArguments {
  std::size_t offset = 0;
  std::size_t page_size = kDefaultPageSize;
  std::optional<ApprovalVerdict> approval_verdict;
  std::optional<ApprovalScope> approval_scope;
  std::optional<std::string> property_name;
  std::optional<nlohmann::json> property_value;
  std::optional<nlohmann::json> selection_ranges;
  std::optional<std::uint64_t> scroll_row;
  std::uint32_t scroll_column = 0;
  std::optional<nlohmann::json> scroll_anchor;
  std::optional<nlohmann::json> command_arguments;
  std::optional<CommandInvocationAdmission> command_admission;
  std::optional<nlohmann::json> input_events;
  std::optional<nlohmann::json> input_redacted_arguments;
  std::optional<persistence::ExportRequest> export_request;
  std::optional<std::string> snapshot_address;
  std::optional<std::string> lifecycle_action;
  std::string lifecycle_reason;
};

struct CapabilityOverride {
  GrantId grant = GrantId::TreeRead;
  std::string resource;
  RememberedPolicyRegistry *remembered_policy = nullptr;
  std::string remembered_policy_id;
  std::string operation;
  nlohmann::json arguments = nlohmann::json::object();

  bool matches(GrantId candidate, std::string_view candidate_resource) const {
    if (grant != candidate || resource != candidate_resource) {
      return false;
    }
    return remembered_policy == nullptr ||
           remembered_policy->matches(remembered_policy_id, candidate,
                                      operation, candidate_resource, arguments);
  }
};

struct ConsentAdmission {
  GrantId grant = GrantId::TreeRead;
  std::string resource;
  CapabilityPolicyDecision decision;
};

std::size_t parse_cursor(const std::string &cursor) {
  if (cursor.empty() || cursor.size() > 256) {
    envelope_fail("list cursor must be a non-empty decimal string");
  }
  std::size_t result = 0;
  for (const unsigned char character : cursor) {
    if (character < '0' || character > '9' ||
        result > (std::numeric_limits<std::size_t>::max() -
                  static_cast<std::size_t>(character - '0')) /
                     10) {
      envelope_fail("list cursor must be a non-empty decimal string");
    }
    result = result * 10 + static_cast<std::size_t>(character - '0');
  }
  return result;
}

DispatchArguments validate_arguments(const ControlEnvelope &envelope) {
  if (envelope.method == "command.invoke") {
    DispatchArguments result;
    result.command_arguments = envelope.arguments;
    return result;
  }
  if (envelope.method == "input.inject") {
    if (envelope.arguments.size() != 1 ||
        envelope.arguments.find("events") == envelope.arguments.end()) {
      envelope_fail("input.inject arguments must contain exactly events");
    }
    DispatchArguments result;
    try {
      result.input_events =
          validate_input_events(envelope.arguments.at("events"));
      nlohmann::json redacted = *result.input_events;
      for (nlohmann::json &projection : redacted) {
        nlohmann::json &payload = projection.at("payload");
        if (payload.find("text") != payload.end() &&
            !payload.at("text").is_null()) {
          payload["text"] = "[REDACTED]";
        }
      }
      result.input_redacted_arguments =
          nlohmann::json{{"events", std::move(redacted)}};
    } catch (const std::exception &failure) {
      envelope_fail(std::string("input.inject arguments are invalid: ") +
                    failure.what());
    }
    return result;
  }
  if (envelope.method == "model.export") {
    static const std::set<std::string> required = {"format", "destination",
                                                   "scope", "force"};
    static const std::set<std::string> allowed = {
        "format", "destination", "scope", "force", "presentation"};
    for (const auto &[key, value] : envelope.arguments.items()) {
      (void)value;
      if (allowed.count(key) == 0) {
        envelope_fail("model.export arguments contain an unknown field");
      }
    }
    for (const std::string &key : required) {
      if (!envelope.arguments.contains(key)) {
        envelope_fail(
            "model.export arguments must contain format, destination, scope, "
            "and force");
      }
    }
    if (!envelope.arguments.at("format").is_string() ||
        !envelope.arguments.at("destination").is_string() ||
        !envelope.arguments.at("scope").is_string() ||
        !envelope.arguments.at("force").is_boolean() ||
        (envelope.arguments.contains("presentation") &&
         !envelope.arguments.at("presentation").is_string())) {
      envelope_fail("model.export arguments have invalid field types");
    }
    persistence::ExportRequest request;
    if (!persistence::export_format_from_string(
            envelope.arguments.at("format").get<std::string>(),
            request.format) ||
        !persistence::export_scope_from_string(
            envelope.arguments.at("scope").get<std::string>(), request.scope)) {
      envelope_fail("model.export format or scope is unknown");
    }
    request.destination =
        envelope.arguments.at("destination").get<std::string>();
    request.force = envelope.arguments.at("force").get<bool>();
    if (envelope.arguments.contains("presentation")) {
      request.presentation =
          envelope.arguments.at("presentation").get<std::string>();
    }
    const std::string target_class = parse(envelope.target).object_class();
    if (request.scope == persistence::ExportScope::WhatISee) {
      if (target_class == "model" && !request.presentation) {
        envelope_fail(
            "model export-what-I-see requires an explicit presentation");
      }
      if (target_class != "model" && request.presentation) {
        envelope_fail("non-model export targets do not accept a presentation");
      }
    } else if (request.presentation) {
      envelope_fail("export-all does not accept a presentation");
    }
    try {
      request.validate();
    } catch (const std::exception &failure) {
      envelope_fail(std::string("model.export arguments are invalid: ") +
                    failure.what());
    }
    DispatchArguments result;
    result.export_request = std::move(request);
    return result;
  }
  if (envelope.method == "snapshot.capture") {
    if (!envelope.arguments.empty()) {
      envelope_fail("snapshot.capture arguments must be empty");
    }
    return {};
  }
  if (envelope.method == "snapshot.restore") {
    if (envelope.arguments.size() != 1 ||
        !envelope.arguments.contains("snapshot") ||
        !envelope.arguments.at("snapshot").is_string()) {
      envelope_fail("snapshot.restore arguments must contain exactly snapshot");
    }
    const std::string address =
        envelope.arguments.at("snapshot").get<std::string>();
    try {
      const Address parsed = parse(address);
      if (canonicalize(address) != address ||
          parsed.object_class() != "snapshot" ||
          parsed.app != parse(envelope.target).app) {
        envelope_fail("snapshot.restore snapshot must be a canonical same-app "
                      "snapshot address");
      }
    } catch (const AddressError &) {
      envelope_fail("snapshot.restore snapshot must be a canonical same-app "
                    "snapshot address");
    }
    DispatchArguments result;
    result.snapshot_address = address;
    return result;
  }
  if (envelope.method == "lifecycle.control") {
    static const std::set<std::string> allowed = {"action", "reason"};
    for (const auto &[key, value] : envelope.arguments.items()) {
      (void)value;
      if (allowed.count(key) == 0) {
        envelope_fail("lifecycle.control arguments contain an unknown field");
      }
    }
    if (!envelope.arguments.contains("action") ||
        !envelope.arguments.at("action").is_string() ||
        (envelope.arguments.contains("reason") &&
         !envelope.arguments.at("reason").is_string())) {
      envelope_fail(
          "lifecycle.control arguments require action and optional reason");
    }
    DispatchArguments result;
    result.lifecycle_action =
        envelope.arguments.at("action").get<std::string>();
    result.lifecycle_reason =
        envelope.arguments.contains("reason")
            ? envelope.arguments.at("reason").get<std::string>()
            : "control lifecycle request";
    try {
      require_text(*result.lifecycle_action, "lifecycle action");
      require_text(result.lifecycle_reason, "lifecycle reason");
    } catch (const std::exception &) {
      envelope_fail("lifecycle.control action and reason must be bounded text");
    }
    const std::string object_class = parse(envelope.target).object_class();
    const std::string &action = *result.lifecycle_action;
    const bool valid = (object_class == "app" && action == "stop") ||
                       (object_class == "view" && action == "stop") ||
                       (object_class == "session" &&
                        (action == "pause" || action == "resume" ||
                         action == "quarantine" || action == "stop"));
    if (!valid) {
      envelope_fail(
          "lifecycle.control action is not supported for the target class");
    }
    return result;
  }
  if (envelope.method == "inspect" || envelope.method == "get" ||
      envelope.method == "watch" || envelope.method == "focus.set" ||
      envelope.method == "provider.refresh" ||
      envelope.method == "binding.update") {
    if (!envelope.arguments.empty()) {
      envelope_fail(envelope.method + " arguments must be empty");
    }
    if (envelope.method == "watch" && !envelope.cancellation_token) {
      envelope_fail("watch requires a cancellationToken for subscribe, renew, "
                    "and cancel");
    }
    return {};
  }
  if (envelope.method == "approval.decide") {
    for (const auto &[key, value] : envelope.arguments.items()) {
      (void)value;
      if (key != "outcome" && key != "scope") {
        envelope_fail("approval.decide arguments contain an unknown field");
      }
    }
    const auto outcome = envelope.arguments.find("outcome");
    if (outcome == envelope.arguments.end() || !outcome->is_string()) {
      envelope_fail("approval.decide outcome must be allow or deny");
    }
    DispatchArguments result;
    const std::string outcome_value = outcome->get<std::string>();
    if (outcome_value == "allow") {
      result.approval_verdict = ApprovalVerdict::Allow;
    } else if (outcome_value == "deny") {
      result.approval_verdict = ApprovalVerdict::Deny;
    } else {
      envelope_fail("approval.decide outcome must be allow or deny");
    }
    const auto scope = envelope.arguments.find("scope");
    if (*result.approval_verdict == ApprovalVerdict::Deny) {
      if (scope != envelope.arguments.end() && !scope->is_null()) {
        envelope_fail("approval.decide deny must not carry a scope");
      }
      return result;
    }
    if (scope == envelope.arguments.end() || scope->is_null()) {
      result.approval_scope = ApprovalScope::Once;
      return result;
    }
    if (!scope->is_string()) {
      envelope_fail("approval.decide scope is unknown");
    }
    const std::string scope_value = scope->get<std::string>();
    if (scope_value == "once") {
      result.approval_scope = ApprovalScope::Once;
    } else if (scope_value == "session") {
      result.approval_scope = ApprovalScope::Session;
    } else if (scope_value == "scoped") {
      result.approval_scope = ApprovalScope::Scoped;
    } else if (scope_value == "remembered") {
      result.approval_scope = ApprovalScope::Remembered;
    } else {
      envelope_fail("approval.decide scope is unknown");
    }
    return result;
  }
  if (envelope.method == "property.set") {
    for (const auto &[key, value] : envelope.arguments.items()) {
      (void)value;
      if (key != "property" && key != "value") {
        envelope_fail("property.set arguments contain an unknown field");
      }
    }
    const auto property = envelope.arguments.find("property");
    if (property == envelope.arguments.end() || !property->is_string()) {
      envelope_fail("property.set property must be bounded non-empty text");
    }
    const std::string property_name = property->get<std::string>();
    if (property_name.empty() ||
        property_name.find('\0') != std::string::npos ||
        !text::is_valid_utf8(property_name) ||
        text::decode_to_utf32(property_name).size() > 256) {
      envelope_fail("property.set property must be bounded non-empty text");
    }
    const auto value = envelope.arguments.find("value");
    if (value == envelope.arguments.end()) {
      envelope_fail("property.set value is required");
    }
    DispatchArguments result;
    result.property_name = property_name;
    result.property_value = *value;
    return result;
  }
  if (envelope.method == "selection.apply") {
    if (envelope.arguments.size() != 1 ||
        !envelope.arguments.contains("ranges")) {
      envelope_fail("selection.apply arguments must contain exactly ranges");
    }
    const auto &ranges = envelope.arguments.at("ranges");
    if (!ranges.is_array() || ranges.size() > 4096) {
      envelope_fail("selection.apply ranges must be a bounded array");
    }
    DispatchArguments result;
    result.selection_ranges = ranges;
    return result;
  }
  if (envelope.method == "scroll.to") {
    for (const auto &[key, value] : envelope.arguments.items()) {
      (void)value;
      if (key != "offset" && key != "anchor" && key != "column") {
        envelope_fail("scroll.to arguments contain an unknown field");
      }
    }
    const auto offset = envelope.arguments.find("offset");
    const auto anchor = envelope.arguments.find("anchor");
    if ((offset == envelope.arguments.end()) ==
        (anchor == envelope.arguments.end())) {
      envelope_fail("scroll.to requires exactly one offset or anchor");
    }
    DispatchArguments result;
    const auto parse_nonnegative = [](const nlohmann::json &value,
                                      std::uint64_t maximum,
                                      std::string_view field) {
      if ((!value.is_number_unsigned() && !value.is_number_integer()) ||
          (value.is_number_integer() && value.get<std::int64_t>() < 0)) {
        envelope_fail(std::string(field) +
                      " must be a bounded non-negative integer");
      }
      const std::uint64_t selected =
          value.is_number_unsigned()
              ? value.get<std::uint64_t>()
              : static_cast<std::uint64_t>(value.get<std::int64_t>());
      if (selected > maximum) {
        envelope_fail(std::string(field) +
                      " must be a bounded non-negative integer");
      }
      return selected;
    };
    if (offset != envelope.arguments.end()) {
      if (envelope.arguments.contains("column") || !offset->is_object() ||
          !offset->contains("row") || offset->size() > 2 ||
          (offset->size() == 2 && !offset->contains("column"))) {
        envelope_fail(
            "scroll.to offset must be {row, column?} with no other fields");
      }
      result.scroll_row = parse_nonnegative(
          offset->at("row"),
          static_cast<std::uint64_t>(std::numeric_limits<std::int64_t>::max()),
          "scroll.to offset.row");
      if (offset->contains("column")) {
        result.scroll_column = static_cast<std::uint32_t>(parse_nonnegative(
            offset->at("column"), 1'000'000, "scroll.to offset.column"));
      }
      return result;
    }
    if (anchor->is_null()) {
      envelope_fail("scroll.to anchor must be a non-null exact JSON value");
    }
    result.scroll_anchor = *anchor;
    if (const auto column = envelope.arguments.find("column");
        column != envelope.arguments.end()) {
      result.scroll_column = static_cast<std::uint32_t>(
          parse_nonnegative(*column, 1'000'000, "scroll.to column"));
    }
    return result;
  }
  if (envelope.method != "list") {
    envelope_fail("control operation '" + envelope.method +
                  "' has no installed handler");
  }
  for (const auto &[key, value] : envelope.arguments.items()) {
    (void)value;
    if (key != "cursor" && key != "pageSize") {
      envelope_fail("list arguments contain an unknown field");
    }
  }
  DispatchArguments result;
  const auto cursor = envelope.arguments.find("cursor");
  if (cursor != envelope.arguments.end()) {
    if (!cursor->is_string()) {
      envelope_fail("list cursor must be a non-empty decimal string");
    }
    result.offset = parse_cursor(cursor->get<std::string>());
  }
  const auto page_size = envelope.arguments.find("pageSize");
  if (page_size != envelope.arguments.end()) {
    if ((!page_size->is_number_unsigned() && !page_size->is_number_integer()) ||
        (page_size->is_number_unsigned()
             ? page_size->get<std::uint64_t>() < 1 ||
                   page_size->get<std::uint64_t>() > kMaximumPageSize
             : page_size->get<std::int64_t>() < 1 ||
                   page_size->get<std::int64_t>() >
                       static_cast<std::int64_t>(kMaximumPageSize))) {
      envelope_fail("list pageSize must be an integer in [1, 1000]");
    }
    result.page_size = page_size->get<std::size_t>();
  }
  return result;
}

std::optional<GrantId> grant_id_for_capability(std::string_view capability) {
  static const std::map<std::string_view, GrantId> values = {
      {"tree.read", GrantId::TreeRead},
      {"state.read", GrantId::StateRead},
      {"command.invoke", GrantId::CommandInvoke},
      {"property.write", GrantId::PropertyWrite},
      {"input.inject", GrantId::InputInject},
      {"provider.exec", GrantId::ProviderExec},
      {"fs.read", GrantId::FsRead},
      {"filesystem.read", GrantId::FsRead},
      {"fs.write", GrantId::FsWrite},
      {"filesystem.write", GrantId::FsWrite},
      {"net.access", GrantId::NetAccess},
      {"network.access", GrantId::NetAccess},
      {"network.http", GrantId::NetAccess},
      {"secret.reveal", GrantId::SecretReveal},
      {"secrets.read", GrantId::SecretReveal},
      {"secrets.reveal", GrantId::SecretReveal},
      {"data.export", GrantId::DataExport},
      {"lifecycle.control", GrantId::LifecycleControl},
      {"approval.manage", GrantId::ApprovalManage},
      {"process.execute", GrantId::ProviderExec},
      {"process.spawn", GrantId::ProviderExec},
      {"config.reload", GrantId::ConfigReload},
  };
  const auto found = values.find(capability);
  return found == values.end() ? std::optional<GrantId>{}
                               : std::optional<GrantId>{found->second};
}

std::optional<GrantId>
catalog_grant_for_operation(const ControlEnvelope &envelope) {
  const OperationDescriptor &descriptor =
      operation_catalog().descriptor(envelope.method);
  const std::vector<std::string> capabilities =
      descriptor.capabilities_for_target(parse(envelope.target).object_class());
  if (capabilities.empty()) {
    return std::nullopt;
  }
  if (capabilities.size() != 1) {
    throw std::logic_error(
        "control operation requires an explicit alternative-grant selector");
  }
  const auto grant = grant_id_for_capability(capabilities.front());
  if (!grant) {
    throw std::logic_error("control operation catalog capability is unmapped");
  }
  return grant;
}

nlohmann::json approval_result(const ApprovalRecord &record) {
  nlohmann::json outcome = nullptr;
  if (record.state == ApprovalState::Withdrawn) {
    outcome = "withdrawn";
  } else if (record.verdict) {
    outcome = to_string(*record.verdict);
  }
  return {{"outcome", std::move(outcome)},
          {"scope", record.scope ? nlohmann::json(to_string(*record.scope))
                                 : nlohmann::json(nullptr)},
          {"traceId", record.request.trace_id}};
}

struct AuditOrigin {
  std::string session_id;
  std::string adapter;
  AuditClientIdentity identity;
};

AuditOrigin audit_origin(SessionRegistry *sessions,
                         const ControlEnvelope &envelope) {
  if (!envelope.session_id || *envelope.session_id == "internal") {
    return {"internal", "host", internal_audit_identity()};
  }
  const auto record = sessions == nullptr
                          ? std::optional<SessionRecord>{}
                          : sessions->find_for_admission(*envelope.session_id);
  if (!record) {
    return {
        *envelope.session_id, "host", {"unknown", "", "unknown", "unknown"}};
  }
  return {record->identifier,
          to_string(record->adapter),
          {record->identity.name, record->identity.version,
           record->identity.transport, record->identity.origin}};
}

std::optional<std::string> approval_reference(const ControlEnvelope &envelope) {
  return parse(envelope.target).object_class() == "approval"
             ? std::optional<std::string>{envelope.target}
             : std::optional<std::string>{};
}

void audit_append(AuditLog *audit, SessionRegistry *sessions,
                  const ControlEnvelope &envelope, std::string event,
                  std::string status, nlohmann::json payload,
                  std::optional<AuditCapabilityCheck> capability_check = {},
                  std::optional<std::string> approval_ref = {},
                  std::optional<std::string> error_code = {},
                  std::optional<nlohmann::json> redacted_payload = {}) {
  if (audit == nullptr) {
    return;
  }
  AuditOrigin origin = audit_origin(sessions, envelope);
  AuditEntry entry;
  entry.session_id = std::move(origin.session_id);
  entry.adapter = std::move(origin.adapter);
  entry.client_identity = std::move(origin.identity);
  entry.trace_id = envelope.trace_id;
  entry.event = std::move(event);
  entry.status = std::move(status);
  entry.payload = std::move(payload);
  entry.operation = envelope.method;
  entry.target = envelope.target;
  entry.capability_check = std::move(capability_check);
  entry.approval_ref = std::move(approval_ref);
  entry.error_code = std::move(error_code);
  entry.redacted_payload = std::move(redacted_payload);
  audit->append(std::move(entry));
}

void audit_capability(AuditLog *audit, SessionRegistry *sessions,
                      const ControlEnvelope &envelope, GrantId grant,
                      AuthorizationResult authorization,
                      std::optional<std::string> approval_ref = {},
                      std::optional<nlohmann::json> redacted_payload = {}) {
  const std::string result =
      authorization == AuthorizationResult::Granted ? "granted" : "denied";
  audit_append(
      audit, sessions, envelope, "capability.check", result, envelope.to_json(),
      AuditCapabilityCheck{to_string(grant), result}, std::move(approval_ref),
      authorization == AuthorizationResult::Granted
          ? std::optional<std::string>{}
          : std::optional<std::string>{to_string(authorization)},
      std::move(redacted_payload));
}

void audit_policy(AuditLog *audit, SessionRegistry *sessions,
                  const ControlEnvelope &envelope, GrantId grant,
                  AuthorizationResult authorization,
                  CapabilityPolicyVerdict verdict,
                  std::optional<std::string> approval_ref = {},
                  std::optional<nlohmann::json> redacted_payload = {}) {
  const std::string result = to_string(verdict);
  audit_append(
      audit, sessions, envelope, "capability.check", result, envelope.to_json(),
      AuditCapabilityCheck{to_string(grant), result}, std::move(approval_ref),
      verdict == CapabilityPolicyVerdict::Granted
          ? std::optional<std::string>{}
          : std::optional<
                std::string>{verdict == CapabilityPolicyVerdict::ConsentRequired
                                 ? to_string(ControlErrorCode::ConsentRequired)
                             : authorization == AuthorizationResult::Granted
                                 ? to_string(ControlErrorCode::CapabilityDenied)
                                 : to_string(authorization)},
      std::move(redacted_payload));
}

void audit_result(AuditLog *audit, SessionRegistry *sessions,
                  const ControlEnvelope &envelope,
                  const ControlOutcome &outcome,
                  std::optional<std::string> approval_ref = {}) {
  audit_append(
      audit, sessions, envelope, "operation.result",
      outcome.ok() ? "succeeded" : "failed", outcome.to_json(), {},
      approval_ref ? std::move(approval_ref) : approval_reference(envelope),
      outcome.error ? std::optional<std::string>{to_string(outcome.error->code)}
                    : std::optional<std::string>{});
}

ControlOutcome execute(const std::shared_ptr<ControlObjectResolver> &resolver,
                       SessionRegistry *sessions, ApprovalRegistry *approvals,
                       AuditLog *audit, Scheduler &scheduler,
                       const ControlEnvelope &envelope,
                       std::int64_t submitted_ms,
                       const DispatchArguments &arguments,
                       const std::optional<CapabilityOverride> &one_shot = {}) {
  const std::int64_t now = scheduler.now_ms();
  if (now >= submitted_ms && static_cast<std::uint64_t>(now - submitted_ms) >=
                                 envelope.effective_timeout_ms()) {
    return ControlOutcome::failure(
        envelope, error(ControlErrorCode::OperationTimeout, "protocol", true,
                        "control operation exceeded its timeout",
                        nlohmann::json{{"target", envelope.target},
                                       {"method", envelope.method}}));
  }
  try {
    const std::optional<std::string> external_session =
        envelope.session_id && *envelope.session_id != "internal"
            ? envelope.session_id
            : std::nullopt;
    if (external_session) {
      const auto record = sessions == nullptr
                              ? std::optional<SessionRecord>{}
                              : sessions->find(*external_session);
      if (!record || record->state != SessionState::Active) {
        return ControlOutcome::failure(
            envelope, error(ControlErrorCode::SessionNotActive, "capability",
                            true, "control session is not active",
                            nlohmann::json{{"sessionId", *external_session}}));
      }
    }
    if (envelope.method == "inspect") {
      auto report = resolver->inspect(envelope.target);
      if (!report) {
        return ControlOutcome::failure(
            envelope,
            error(ControlErrorCode::AddressUnresolvable, "protocol", false,
                  "control target is no longer live",
                  nlohmann::json{
                      {"target", envelope.target},
                      {"class", parse(envelope.target).object_class()}}));
      }
      if (external_session) {
        if (!sessions->address_visible(*external_session, envelope.target)) {
          return ControlOutcome::failure(
              envelope,
              error(ControlErrorCode::CapabilityDenied, "capability", false,
                    "control session cannot inspect this address",
                    nlohmann::json{{"target", envelope.target}}));
        }
        report->child_addresses.erase(
            std::remove_if(
                report->child_addresses.begin(), report->child_addresses.end(),
                [sessions, &external_session](const std::string &address) {
                  return !sessions->address_visible(*external_session, address);
                }),
            report->child_addresses.end());
      }
      return ControlOutcome::success(envelope, report->to_json());
    }

    if (envelope.method == "get") {
      if (external_session) {
        const std::string target_class = parse(envelope.target).object_class();
        const GrantId required = target_class == "semantree"
                                     ? GrantId::TreeRead
                                     : GrantId::StateRead;
        const AuthorizationResult authorization = sessions->authorize(
            *external_session,
            envelope.capability_token
                ? std::optional<std::string_view>(*envelope.capability_token)
                : std::nullopt,
            required, envelope.target);
        const bool allowed =
            authorization == AuthorizationResult::Granted ||
            (one_shot && one_shot->matches(required, envelope.target) &&
             (authorization == AuthorizationResult::Denied ||
              authorization == AuthorizationResult::OutOfScope));
        if (!allowed) {
          audit_capability(audit, sessions, envelope, required, authorization);
        }
        if (!allowed) {
          return ControlOutcome::failure(
              envelope,
              error(
                  authorization == AuthorizationResult::SessionNotActive
                      ? ControlErrorCode::SessionNotActive
                      : ControlErrorCode::CapabilityDenied,
                  "capability",
                  authorization == AuthorizationResult::TokenExpired,
                  "control session cannot read this object state",
                  nlohmann::json{{"target", envelope.target},
                                 {"authorization", to_string(authorization)}}));
        }
      }
      const auto state = resolver->get(envelope.target);
      if (!state) {
        return ControlOutcome::failure(
            envelope,
            error(ControlErrorCode::AddressUnresolvable, "protocol", false,
                  "control target is no longer live",
                  nlohmann::json{
                      {"target", envelope.target},
                      {"class", parse(envelope.target).object_class()}}));
      }
      return ControlOutcome::success(envelope, state->to_json());
    }

    if (envelope.method == "focus.set") {
      const GrantId required = GrantId::PropertyWrite;
      if (external_session) {
        const AuthorizationResult authorization = sessions->authorize(
            *external_session,
            envelope.capability_token
                ? std::optional<std::string_view>(*envelope.capability_token)
                : std::nullopt,
            required, envelope.target);
        const bool allowed =
            authorization == AuthorizationResult::Granted ||
            (one_shot && one_shot->matches(required, envelope.target) &&
             (authorization == AuthorizationResult::Denied ||
              authorization == AuthorizationResult::OutOfScope));
        if (!allowed) {
          audit_capability(audit, sessions, envelope, required, authorization);
          return ControlOutcome::failure(
              envelope,
              error(
                  authorization == AuthorizationResult::SessionNotActive
                      ? ControlErrorCode::SessionNotActive
                      : ControlErrorCode::CapabilityDenied,
                  "capability",
                  authorization == AuthorizationResult::TokenExpired,
                  "control session cannot change focus for this target",
                  nlohmann::json{{"target", envelope.target},
                                 {"authorization", to_string(authorization)}}));
        }
      }
      try {
        const auto result = resolver->focus_set(envelope.target);
        if (!result) {
          return ControlOutcome::failure(
              envelope,
              error(ControlErrorCode::AddressUnresolvable, "protocol", false,
                    "control target is no longer live",
                    nlohmann::json{
                        {"target", envelope.target},
                        {"class", parse(envelope.target).object_class()}}));
        }
        return ControlOutcome::success(envelope, result->to_json());
      } catch (const std::exception &failure) {
        return ControlOutcome::failure(
            envelope, error(ControlErrorCode::ValidationFailed, "widget", false,
                            "focus target rejected the requested focus change",
                            nlohmann::json{{"target", envelope.target},
                                           {"diagnostic", failure.what()}}));
      }
    }

    if (envelope.method == "selection.apply") {
      const GrantId required = GrantId::PropertyWrite;
      if (external_session) {
        const AuthorizationResult authorization = sessions->authorize(
            *external_session,
            envelope.capability_token
                ? std::optional<std::string_view>(*envelope.capability_token)
                : std::nullopt,
            required, envelope.target);
        const bool allowed =
            authorization == AuthorizationResult::Granted ||
            (one_shot && one_shot->matches(required, envelope.target) &&
             (authorization == AuthorizationResult::Denied ||
              authorization == AuthorizationResult::OutOfScope));
        if (!allowed) {
          audit_capability(audit, sessions, envelope, required, authorization);
          return ControlOutcome::failure(
              envelope,
              error(
                  authorization == AuthorizationResult::SessionNotActive
                      ? ControlErrorCode::SessionNotActive
                      : ControlErrorCode::CapabilityDenied,
                  "capability",
                  authorization == AuthorizationResult::TokenExpired,
                  "control session cannot change selection for this target",
                  nlohmann::json{{"target", envelope.target},
                                 {"authorization", to_string(authorization)}}));
        }
      }
      try {
        if (!arguments.selection_ranges.has_value()) {
          throw std::logic_error("selection ranges were not validated");
        }
        const auto result = resolver->selection_apply(
            envelope.target, *arguments.selection_ranges);
        if (!result) {
          return ControlOutcome::failure(
              envelope,
              error(ControlErrorCode::AddressUnresolvable, "protocol", false,
                    "control target is no longer live",
                    nlohmann::json{
                        {"target", envelope.target},
                        {"class", parse(envelope.target).object_class()}}));
        }
        return ControlOutcome::success(envelope, result->to_json());
      } catch (const std::exception &failure) {
        return ControlOutcome::failure(
            envelope, error(ControlErrorCode::ValidationFailed, "widget", false,
                            "selection target rejected the requested ranges",
                            nlohmann::json{{"target", envelope.target},
                                           {"diagnostic", failure.what()}}));
      }
    }

    if (envelope.method == "scroll.to") {
      const GrantId required = GrantId::PropertyWrite;
      if (external_session) {
        const AuthorizationResult authorization = sessions->authorize(
            *external_session,
            envelope.capability_token
                ? std::optional<std::string_view>(*envelope.capability_token)
                : std::nullopt,
            required, envelope.target);
        const bool allowed =
            authorization == AuthorizationResult::Granted ||
            (one_shot && one_shot->matches(required, envelope.target) &&
             (authorization == AuthorizationResult::Denied ||
              authorization == AuthorizationResult::OutOfScope));
        if (!allowed) {
          audit_capability(audit, sessions, envelope, required, authorization);
          return ControlOutcome::failure(
              envelope,
              error(
                  authorization == AuthorizationResult::SessionNotActive
                      ? ControlErrorCode::SessionNotActive
                      : ControlErrorCode::CapabilityDenied,
                  "capability",
                  authorization == AuthorizationResult::TokenExpired,
                  "control session cannot scroll this target",
                  nlohmann::json{{"target", envelope.target},
                                 {"authorization", to_string(authorization)}}));
        }
      }
      try {
        const auto result = resolver->scroll_to(
            envelope.target, arguments.scroll_row, arguments.scroll_column,
            arguments.scroll_anchor);
        if (!result) {
          return ControlOutcome::failure(
              envelope,
              error(ControlErrorCode::AddressUnresolvable, "protocol", false,
                    "control target is no longer live",
                    nlohmann::json{
                        {"target", envelope.target},
                        {"class", parse(envelope.target).object_class()}}));
        }
        return ControlOutcome::success(envelope, result->to_json());
      } catch (const std::exception &failure) {
        return ControlOutcome::failure(
            envelope, error(ControlErrorCode::ValidationFailed, "widget", false,
                            "scroll target rejected the requested position",
                            nlohmann::json{{"target", envelope.target},
                                           {"diagnostic", failure.what()}}));
      }
    }

    if (envelope.method == "input.inject") {
      const GrantId required = GrantId::InputInject;
      if (external_session) {
        const AuthorizationResult authorization = sessions->authorize(
            *external_session,
            envelope.capability_token
                ? std::optional<std::string_view>(*envelope.capability_token)
                : std::nullopt,
            required, envelope.target);
        const bool allowed =
            authorization == AuthorizationResult::Granted ||
            (one_shot && one_shot->matches(required, envelope.target) &&
             (authorization == AuthorizationResult::Denied ||
              authorization == AuthorizationResult::OutOfScope));
        if (!allowed) {
          audit_capability(audit, sessions, envelope, required, authorization);
          return ControlOutcome::failure(
              envelope,
              error(
                  authorization == AuthorizationResult::SessionNotActive
                      ? ControlErrorCode::SessionNotActive
                      : ControlErrorCode::CapabilityDenied,
                  "capability",
                  authorization == AuthorizationResult::TokenExpired,
                  "control session cannot inject input into this target",
                  nlohmann::json{{"target", envelope.target},
                                 {"authorization", to_string(authorization)}}));
        }
      }
      try {
        if (!arguments.input_events) {
          throw std::logic_error("input events were not validated");
        }
        const auto result = resolver->input_inject(
            envelope.target, *arguments.input_events, envelope.trace_id);
        if (!result) {
          return ControlOutcome::failure(
              envelope, error(ControlErrorCode::AddressUnresolvable, "protocol",
                              false, "control target is no longer live",
                              nlohmann::json{{"target", envelope.target}}));
        }
        const nlohmann::json payload = result->to_json();
        audit_append(audit, sessions, envelope, "input.inject", "succeeded",
                     payload);
        return ControlOutcome::success(envelope, payload);
      } catch (const std::exception &failure) {
        return ControlOutcome::failure(
            envelope, error(ControlErrorCode::ValidationFailed, "widget", false,
                            "input target rejected the normalized event batch",
                            nlohmann::json{{"target", envelope.target},
                                           {"diagnostic", failure.what()}}));
      }
    }

    if (envelope.method == "provider.refresh") {
      const GrantId required = GrantId::ProviderExec;
      if (external_session) {
        const AuthorizationResult authorization = sessions->authorize(
            *external_session,
            envelope.capability_token
                ? std::optional<std::string_view>(*envelope.capability_token)
                : std::nullopt,
            required, envelope.target);
        const bool allowed =
            authorization == AuthorizationResult::Granted ||
            (one_shot && one_shot->matches(required, envelope.target) &&
             (authorization == AuthorizationResult::Denied ||
              authorization == AuthorizationResult::OutOfScope));
        if (!allowed) {
          audit_capability(audit, sessions, envelope, required, authorization);
          return ControlOutcome::failure(
              envelope,
              error(
                  authorization == AuthorizationResult::SessionNotActive
                      ? ControlErrorCode::SessionNotActive
                      : ControlErrorCode::CapabilityDenied,
                  "capability",
                  authorization == AuthorizationResult::TokenExpired,
                  "control session cannot refresh this provider",
                  nlohmann::json{{"target", envelope.target},
                                 {"authorization", to_string(authorization)}}));
        }
      }
      try {
        const auto result =
            resolver->provider_refresh(envelope.target, envelope.id);
        if (!result) {
          return ControlOutcome::failure(
              envelope, error(ControlErrorCode::AddressUnresolvable, "protocol",
                              false, "control target is no longer live",
                              nlohmann::json{{"target", envelope.target},
                                             {"class", "provider"}}));
        }
        return ControlOutcome::success(envelope, result->to_json());
      } catch (const std::exception &failure) {
        return ControlOutcome::failure(
            envelope, error(ControlErrorCode::ValidationFailed, "provider",
                            false, "provider rejected the refresh request",
                            nlohmann::json{{"target", envelope.target},
                                           {"diagnostic", failure.what()}}));
      }
    }

    if (envelope.method == "binding.update") {
      const GrantId required = GrantId::PropertyWrite;
      if (external_session) {
        const AuthorizationResult authorization = sessions->authorize(
            *external_session,
            envelope.capability_token
                ? std::optional<std::string_view>(*envelope.capability_token)
                : std::nullopt,
            required, envelope.target);
        const bool allowed =
            authorization == AuthorizationResult::Granted ||
            (one_shot && one_shot->matches(required, envelope.target) &&
             (authorization == AuthorizationResult::Denied ||
              authorization == AuthorizationResult::OutOfScope));
        if (!allowed) {
          audit_capability(audit, sessions, envelope, required, authorization);
          return ControlOutcome::failure(
              envelope,
              error(
                  authorization == AuthorizationResult::SessionNotActive
                      ? ControlErrorCode::SessionNotActive
                      : ControlErrorCode::CapabilityDenied,
                  "capability",
                  authorization == AuthorizationResult::TokenExpired,
                  "control session cannot update this binding",
                  nlohmann::json{{"target", envelope.target},
                                 {"authorization", to_string(authorization)}}));
        }
      }
      try {
        const auto result = resolver->binding_update(envelope.target);
        if (!result) {
          return ControlOutcome::failure(
              envelope, error(ControlErrorCode::AddressUnresolvable, "protocol",
                              false, "control target is no longer live",
                              nlohmann::json{{"target", envelope.target},
                                             {"class", "binding"}}));
        }
        return ControlOutcome::success(envelope, result->to_json());
      } catch (const std::exception &failure) {
        return ControlOutcome::failure(
            envelope, error(ControlErrorCode::ValidationFailed, "binding",
                            false, "binding rejected the re-evaluation request",
                            nlohmann::json{{"target", envelope.target},
                                           {"diagnostic", failure.what()}}));
      }
    }

    if (envelope.method == "property.set") {
      const GrantId required = GrantId::PropertyWrite;
      if (external_session) {
        const AuthorizationResult authorization = sessions->authorize(
            *external_session,
            envelope.capability_token
                ? std::optional<std::string_view>(*envelope.capability_token)
                : std::nullopt,
            required, envelope.target);
        const bool allowed =
            authorization == AuthorizationResult::Granted ||
            (one_shot && one_shot->matches(required, envelope.target) &&
             (authorization == AuthorizationResult::Denied ||
              authorization == AuthorizationResult::OutOfScope));
        if (!allowed) {
          audit_capability(audit, sessions, envelope, required, authorization);
          return ControlOutcome::failure(
              envelope,
              error(
                  authorization == AuthorizationResult::SessionNotActive
                      ? ControlErrorCode::SessionNotActive
                      : ControlErrorCode::CapabilityDenied,
                  "capability",
                  authorization == AuthorizationResult::TokenExpired,
                  "control session cannot mutate this widget property",
                  nlohmann::json{{"target", envelope.target},
                                 {"authorization", to_string(authorization)}}));
        }
      }
      try {
        const auto result =
            resolver->property_set(envelope.target, *arguments.property_name,
                                   *arguments.property_value);
        if (!result) {
          return ControlOutcome::failure(
              envelope, error(ControlErrorCode::AddressUnresolvable, "protocol",
                              false, "control target is no longer live",
                              nlohmann::json{{"target", envelope.target},
                                             {"class", "widget"}}));
        }
        return ControlOutcome::success(envelope, result->to_json());
      } catch (const std::exception &failure) {
        return ControlOutcome::failure(
            envelope,
            error(ControlErrorCode::ValidationFailed, "property", false,
                  "widget property rejected the requested value",
                  nlohmann::json{{"target", envelope.target},
                                 {"property", *arguments.property_name},
                                 {"validationDiagnostics",
                                  nlohmann::json::array({failure.what()})}}));
      }
    }

    if (envelope.method == "lifecycle.control") {
      const GrantId required = GrantId::LifecycleControl;
      if (external_session) {
        const Address target = parse(envelope.target);
        if (target.object_class() == "session" && !target.chain.empty() &&
            target.chain.back().second == *external_session) {
          return ControlOutcome::failure(
              envelope,
              error(ControlErrorCode::CapabilityDenied, "capability", false,
                    "external sessions cannot lifecycle-control themselves",
                    nlohmann::json{{"target", envelope.target}}));
        }
        const AuthorizationResult authorization = sessions->authorize(
            *external_session,
            envelope.capability_token
                ? std::optional<std::string_view>(*envelope.capability_token)
                : std::nullopt,
            required, envelope.target);
        const bool allowed =
            authorization == AuthorizationResult::Granted ||
            (one_shot && one_shot->matches(required, envelope.target) &&
             (authorization == AuthorizationResult::Denied ||
              authorization == AuthorizationResult::OutOfScope));
        if (!allowed) {
          audit_capability(audit, sessions, envelope, required, authorization);
          return ControlOutcome::failure(
              envelope,
              error(
                  authorization == AuthorizationResult::SessionNotActive
                      ? ControlErrorCode::SessionNotActive
                      : ControlErrorCode::CapabilityDenied,
                  "capability",
                  authorization == AuthorizationResult::TokenExpired,
                  "control session cannot change this lifecycle",
                  nlohmann::json{{"target", envelope.target},
                                 {"authorization", to_string(authorization)}}));
        }
      }
      try {
        if (!arguments.lifecycle_action) {
          throw std::logic_error("lifecycle action was not validated");
        }
        const auto result = resolver->lifecycle_control(
            envelope.target, *arguments.lifecycle_action,
            arguments.lifecycle_reason, envelope.trace_id);
        if (!result) {
          return ControlOutcome::failure(
              envelope, error(ControlErrorCode::AddressUnresolvable, "protocol",
                              false, "lifecycle target is no longer live",
                              nlohmann::json{{"target", envelope.target}}));
        }
        const nlohmann::json payload = result->to_json();
        audit_append(audit, sessions, envelope, "lifecycle.control",
                     "succeeded", payload);
        return ControlOutcome::success(envelope, payload);
      } catch (const std::exception &failure) {
        return ControlOutcome::failure(
            envelope,
            error(ControlErrorCode::ValidationFailed, "application", false,
                  "lifecycle target rejected the requested transition",
                  nlohmann::json{{"target", envelope.target},
                                 {"diagnostic", failure.what()}}));
      }
    }

    if (envelope.method == "approval.decide") {
      if (approvals == nullptr) {
        return ControlOutcome::failure(
            envelope, error(ControlErrorCode::AddressUnresolvable, "protocol",
                            false, "approval registry is unavailable",
                            nlohmann::json{{"target", envelope.target}}));
      }
      const Address parsed = parse(envelope.target);
      if (parsed.object_class() != "approval" || parsed.chain.empty()) {
        return ControlOutcome::failure(
            envelope, error(ControlErrorCode::AddressUnresolvable, "protocol",
                            false, "control target is not an approval",
                            nlohmann::json{{"target", envelope.target}}));
      }
      const auto retained = approvals->find(parsed.chain.back().second);
      if (!retained || retained->address != envelope.target) {
        return ControlOutcome::failure(
            envelope, error(ControlErrorCode::AddressUnresolvable, "protocol",
                            false, "approval target is no longer retained",
                            nlohmann::json{{"target", envelope.target}}));
      }
      ApprovalRecord record = *retained;
      const auto requested_grant =
          grant_id_for_capability(record.request.capability);
      if (external_session) {
        if (record.request.session_id == *external_session ||
            (requested_grant && *requested_grant == GrantId::ApprovalManage)) {
          audit_capability(audit, sessions, envelope, GrantId::ApprovalManage,
                           AuthorizationResult::Denied, record.address);
          return ControlOutcome::failure(
              envelope,
              error(ControlErrorCode::CapabilityDenied, "capability", false,
                    "approval authority is never self-delegating",
                    nlohmann::json{{"target", envelope.target},
                                   {"capability", record.request.capability}}));
        }
        const AuthorizationResult authorization = sessions->authorize(
            *external_session,
            envelope.capability_token
                ? std::optional<std::string_view>(*envelope.capability_token)
                : std::nullopt,
            GrantId::ApprovalManage, record.request.capability);
        if (authorization != AuthorizationResult::Granted) {
          audit_capability(audit, sessions, envelope, GrantId::ApprovalManage,
                           authorization, record.address);
        }
        if (authorization != AuthorizationResult::Granted) {
          return ControlOutcome::failure(
              envelope,
              error(
                  authorization == AuthorizationResult::SessionNotActive
                      ? ControlErrorCode::SessionNotActive
                      : ControlErrorCode::CapabilityDenied,
                  "capability",
                  authorization == AuthorizationResult::TokenExpired,
                  "control session cannot decide this capability class",
                  nlohmann::json{{"target", envelope.target},
                                 {"authorization", to_string(authorization)}}));
        }
      }
      if (record.terminal()) {
        return ControlOutcome::success(envelope, approval_result(record));
      }
      if (record.state != ApprovalState::Presented) {
        return ControlOutcome::failure(
            envelope,
            error(ControlErrorCode::ValidationFailed, "application", true,
                  "approval must be presented before an operator decision",
                  nlohmann::json{{"target", envelope.target},
                                 {"state", to_string(record.state)}}));
      }
      const ApprovalVerdict verdict = *arguments.approval_verdict;
      const std::optional<ApprovalScope> scope = arguments.approval_scope;
      if (scope && *scope == ApprovalScope::Remembered &&
          !approvals->remembered_allowed()) {
        return ControlOutcome::failure(
            envelope,
            error(ControlErrorCode::ConsentDenied, "capability", false,
                  "remembered approval scope is not permitted by this profile",
                  nlohmann::json{{"target", envelope.target}}));
      }
      std::optional<CapabilityGrant> grant;
      const std::string &recipient = record.request.session_id;
      if (verdict == ApprovalVerdict::Allow && !recipient.empty()) {
        const auto recipient_record = sessions == nullptr
                                          ? std::optional<SessionRecord>{}
                                          : sessions->find(recipient);
        if (!recipient_record ||
            (recipient_record->state != SessionState::Active &&
             recipient_record->state != SessionState::Paused)) {
          return ControlOutcome::failure(
              envelope,
              error(ControlErrorCode::SessionNotActive, "capability", true,
                    "approval requester session is no longer active",
                    nlohmann::json{{"sessionId", recipient}}));
        }
        if (scope && (*scope == ApprovalScope::Session ||
                      *scope == ApprovalScope::Scoped)) {
          if (!requested_grant) {
            return ControlOutcome::failure(
                envelope,
                error(
                    ControlErrorCode::ValidationFailed, "capability", false,
                    "approval capability cannot issue a control grant",
                    nlohmann::json{{"capability", record.request.capability}}));
          }
          grant =
              CapabilityGrant{*requested_grant,
                              *scope == ApprovalScope::Session
                                  ? "*"
                                  : (record.request.capability_resource.empty()
                                         ? record.request.target
                                         : record.request.capability_resource)};
          grant->validate();
        }
      }
      record =
          approvals->decide_operator(record.request.identifier, verdict, scope);
      if (grant) {
        sessions->grant(recipient, std::move(*grant));
      }
      return ControlOutcome::success(envelope, approval_result(record));
    }

    auto addresses = resolver->list(envelope.target);
    if (!addresses) {
      return ControlOutcome::failure(
          envelope, error(ControlErrorCode::AddressUnresolvable, "protocol",
                          false, "control target is no longer live",
                          nlohmann::json{{"target", envelope.target}}));
    }
    if (addresses->size() > kMaximumListMembers) {
      throw ControlObjectResolverError("control list exceeds its member bound");
    }
    if (external_session) {
      addresses->erase(
          std::remove_if(
              addresses->begin(), addresses->end(),
              [sessions, &external_session](const std::string &address) {
                return !sessions->address_visible(*external_session, address);
              }),
          addresses->end());
    }
    std::sort(addresses->begin(), addresses->end());
    if (std::adjacent_find(addresses->begin(), addresses->end()) !=
        addresses->end()) {
      throw ControlObjectResolverError(
          "control list contains duplicate addresses");
    }
    for (const std::string &address : *addresses) {
      if (text::decode_to_utf32(address).size() > 4096 ||
          canonicalize(address) != address) {
        throw ControlObjectResolverError(
            "control list contains a non-canonical address");
      }
    }
    if (arguments.offset > addresses->size()) {
      return ControlOutcome::failure(
          envelope,
          error(ControlErrorCode::ValidationFailed, "property", true,
                "list cursor is outside the current address page",
                nlohmann::json{{"cursor", std::to_string(arguments.offset)}}));
    }
    const std::size_t end =
        std::min(addresses->size(), arguments.offset + arguments.page_size);
    nlohmann::json selected = nlohmann::json::array();
    for (std::size_t index = arguments.offset; index < end; ++index) {
      selected.push_back((*addresses)[index]);
    }
    return ControlOutcome::success(
        envelope, {{"addresses", std::move(selected)},
                   {"cursor", end < addresses->size()
                                  ? nlohmann::json(std::to_string(end))
                                  : nlohmann::json(nullptr)}});
  } catch (const std::exception &) {
    return ControlOutcome::failure(
        envelope, error(ControlErrorCode::ValidationFailed, "application",
                        false, "control object resolver rejected the operation",
                        nlohmann::json{{"target", envelope.target},
                                       {"method", envelope.method}}));
  }
}

} // namespace

void StructuredControlError::validate() const {
  if (!known_category(category)) {
    throw std::invalid_argument("control error category is unknown");
  }
  require_text(message, "control error message");
  if (message.find('\n') != std::string::npos ||
      message.find('\r') != std::string::npos) {
    throw std::invalid_argument(
        "control error message must be single-line text");
  }
  if (context && !context->is_object()) {
    throw std::invalid_argument("control error context must be an object");
  }
}

nlohmann::json StructuredControlError::to_json() const {
  validate();
  nlohmann::json result = {{"code", to_string(code)},
                           {"category", category},
                           {"retryable", retryable},
                           {"message", message}};
  if (context) {
    result["context"] = *context;
  }
  return result;
}

void ControlOutcome::validate() const {
  require_text(id, "control outcome id");
  require_text(trace_id, "control outcome trace id");
  if (result.has_value() == error.has_value()) {
    throw std::invalid_argument(
        "control outcome requires exactly one result or error");
  }
  if (result && !result->is_object()) {
    throw std::invalid_argument("control outcome result must be an object");
  }
  if (error) {
    error->validate();
  }
}

nlohmann::json ControlOutcome::to_json() const {
  validate();
  nlohmann::json output = {{"id", id}, {"traceId", trace_id}};
  if (result) {
    output["result"] = *result;
  } else {
    output["error"] = error->to_json();
  }
  return output;
}

ControlOutcome ControlOutcome::success(const ControlEnvelope &envelope,
                                       nlohmann::json result) {
  ControlOutcome output{envelope.id, envelope.trace_id, std::move(result),
                        std::nullopt};
  output.validate();
  return output;
}

ControlOutcome ControlOutcome::failure(const ControlEnvelope &envelope,
                                       StructuredControlError error) {
  ControlOutcome output{envelope.id, envelope.trace_id, std::nullopt,
                        std::move(error)};
  output.validate();
  return output;
}

struct ControlDispatcher::State
    : public std::enable_shared_from_this<ControlDispatcher::State> {
  struct Pending {
    ControlEnvelope envelope;
    Completion completion;
  };

  struct Watch {
    std::string identifier;
    ControlEnvelope envelope;
    Completion completion;
    std::string session_key;
    std::string cancellation_token;
    std::int64_t expires_ms = 0;
    nlohmann::json snapshot = nlohmann::json::object();
    std::string fingerprint;
    std::uint64_t sequence = 1;
    std::uint64_t generation = 0;
    bool suspended = false;
    std::optional<ControlOutcome> pending;
    bool delivery_posted = false;
    std::uint64_t dropped_events = 0;
  };

  struct Parked {
    ControlEnvelope envelope;
    Completion completion;
    DispatchArguments arguments;
    GrantId grant = GrantId::TreeRead;
    std::string resource;
  };

  struct CommandOperation {
    ControlEnvelope envelope;
    Completion completion;
    std::string correlation_id;
    std::optional<std::string> cancellation_token;
    Scheduler::TimerId timer_id = 0;
    std::optional<std::string> idempotency_cache_key;
  };

  struct ExportOperation {
    ControlEnvelope envelope;
    Completion completion;
    std::string correlation_id;
    std::optional<std::string> cancellation_token;
    persistence::ExportRequest request;
    Scheduler::TimerId timer_id = 0;
  };

  struct SnapshotOperation {
    ControlEnvelope envelope;
    Completion completion;
    std::string correlation_id;
    std::optional<std::string> cancellation_token;
    std::optional<std::string> snapshot_address;
    Scheduler::TimerId timer_id = 0;
  };

  struct CommandWaiter {
    ControlEnvelope envelope;
    Completion completion;
  };

  struct CommandIdempotencyEntry {
    std::string fingerprint;
    std::vector<CommandWaiter> waiters;
    std::optional<ControlOutcome> terminal;
  };

  State(Queue &selected_queue, Scheduler &selected_scheduler,
        std::shared_ptr<ControlObjectResolver> selected_resolver,
        SessionRegistry *selected_sessions,
        ApprovalRegistry *selected_approvals, AuditLog *selected_audit,
        std::shared_ptr<CapabilityPolicyEngine> selected_policy)
      : queue(&selected_queue), scheduler(&selected_scheduler),
        resolver(std::move(selected_resolver)), sessions(selected_sessions),
        approvals(selected_approvals), audit(selected_audit),
        policy(std::move(selected_policy)) {}

  ControlOutcome watch_event(const Watch &watch, std::string_view kind) const;
  AuthorizationResult watch_authorization(const ControlEnvelope &envelope);
  ControlOutcome watch_denied(const ControlEnvelope &envelope,
                              AuthorizationResult authorization) const;
  void deliver(const ControlEnvelope &envelope, Completion &completion,
               ControlOutcome outcome,
               std::optional<std::string> approval_ref = {});
  void notify(Completion &completion, ControlOutcome outcome);
  void approval_terminal(const ApprovalRecord &record);
  void deliver_stream(Completion &completion, ControlOutcome outcome);
  void end_watch(const std::string &identifier, ControlOutcome outcome);
  void post_watch_delivery(const std::string &identifier);
  void queue_watch_event(const std::string &identifier, std::string_view kind);
  void schedule_watch_tick();
  void poll_watch(const std::string &identifier);
  void execute_watch(const ControlEnvelope &envelope, std::int64_t submitted_ms,
                     Completion completion,
                     const std::optional<CapabilityOverride> &one_shot = {});
  void execute_command(const ControlEnvelope &envelope,
                       std::int64_t submitted_ms,
                       const DispatchArguments &arguments,
                       Completion completion,
                       const std::optional<CapabilityOverride> &one_shot = {});
  void command_terminal(std::string correlation_id,
                        CommandInvocationResult terminal);
  void command_timeout(std::string correlation_id);
  void deliver_command_outcome(CommandOperation operation,
                               ControlOutcome outcome);
  void execute_export(const ControlEnvelope &envelope,
                      std::int64_t submitted_ms,
                      const DispatchArguments &arguments, Completion completion,
                      const std::optional<CapabilityOverride> &one_shot = {});
  void export_terminal(std::string correlation_id,
                       persistence::ExportOperationResult terminal);
  void export_timeout(std::string correlation_id);
  void deliver_export_outcome(ExportOperation operation,
                              ControlOutcome outcome);
  void execute_snapshot(const ControlEnvelope &envelope,
                        std::int64_t submitted_ms,
                        const DispatchArguments &arguments,
                        Completion completion,
                        const std::optional<CapabilityOverride> &one_shot = {});
  void snapshot_terminal(std::string correlation_id,
                         SnapshotOperationResult terminal);
  void snapshot_timeout(std::string correlation_id);
  void deliver_snapshot_outcome(SnapshotOperation operation,
                                ControlOutcome outcome);

  mutable std::mutex mutex;
  Queue *queue = nullptr;
  Scheduler *scheduler = nullptr;
  std::shared_ptr<ControlObjectResolver> resolver;
  SessionRegistry *sessions = nullptr;
  ApprovalRegistry *approvals = nullptr;
  AuditLog *audit = nullptr;
  std::shared_ptr<CapabilityPolicyEngine> policy;
  bool closed = false;
  std::uint64_t next_request = 0;
  std::uint64_t next_subscription = 0;
  std::uint64_t next_approval = 0;
  Scheduler::TimerId watch_timer_id = 0;
  std::map<std::uint64_t, Pending> pending;
  std::map<std::string, Parked> parked;
  std::map<std::string, Watch> watches;
  std::map<std::string, std::string> watches_by_cancellation;
  std::map<std::string, CommandOperation> command_operations;
  std::map<std::string, std::string> commands_by_cancellation;
  std::map<std::string, CommandIdempotencyEntry> command_idempotency;
  std::deque<std::string> completed_command_idempotency;
  std::map<std::string, ExportOperation> export_operations;
  std::map<std::string, std::string> exports_by_cancellation;
  std::map<std::string, SnapshotOperation> snapshot_operations;
  std::map<std::string, std::string> snapshots_by_cancellation;
  ControlDispatcherCounters counters;
};

ControlOutcome
ControlDispatcher::State::watch_event(const Watch &watch,
                                      std::string_view kind) const {
  return ControlOutcome::success(
      watch.envelope,
      {{"subscriptionId", watch.identifier},
       {"target", watch.envelope.target},
       {"sequence", watch.sequence},
       {"generation", watch.generation},
       {"kind", std::string(kind)},
       {"diff", {{"op", "replace"}, {"path", ""}, {"value", watch.snapshot}}},
       {"droppedEvents", watch.dropped_events},
       {"leaseExpiresMs", watch.expires_ms}});
}

AuthorizationResult
ControlDispatcher::State::watch_authorization(const ControlEnvelope &envelope) {
  if (!envelope.session_id || *envelope.session_id == "internal") {
    return AuthorizationResult::Granted;
  }
  if (sessions == nullptr) {
    return AuthorizationResult::SessionNotActive;
  }
  const GrantId required = parse(envelope.target).object_class() == "semantree"
                               ? GrantId::TreeRead
                               : GrantId::StateRead;
  return sessions->authorize(
      *envelope.session_id,
      envelope.capability_token
          ? std::optional<std::string_view>(*envelope.capability_token)
          : std::nullopt,
      required, envelope.target);
}

ControlOutcome ControlDispatcher::State::watch_denied(
    const ControlEnvelope &envelope, AuthorizationResult authorization) const {
  return ControlOutcome::failure(
      envelope,
      error(authorization == AuthorizationResult::SessionNotActive
                ? ControlErrorCode::SessionNotActive
                : ControlErrorCode::CapabilityDenied,
            "capability", authorization == AuthorizationResult::TokenExpired,
            "control session cannot watch this object state",
            nlohmann::json{{"target", envelope.target},
                           {"authorization", to_string(authorization)}}));
}

void ControlDispatcher::State::deliver(
    const ControlEnvelope &envelope, Completion &completion,
    ControlOutcome outcome, std::optional<std::string> approval_ref) {
  audit_result(audit, sessions, envelope, outcome, std::move(approval_ref));
  {
    std::lock_guard<std::mutex> lock(mutex);
    if (outcome.ok()) {
      ++counters.completed;
    } else {
      ++counters.failed;
    }
  }
  try {
    completion(std::move(outcome));
  } catch (...) {
    std::lock_guard<std::mutex> lock(mutex);
    ++counters.completion_failures;
  }
}

void ControlDispatcher::State::notify(Completion &completion,
                                      ControlOutcome outcome) {
  try {
    completion(std::move(outcome));
  } catch (...) {
    std::lock_guard<std::mutex> lock(mutex);
    ++counters.completion_failures;
  }
}

void ControlDispatcher::State::approval_terminal(const ApprovalRecord &record) {
  {
    std::lock_guard<std::mutex> lock(mutex);
    if (parked.find(record.request.identifier) == parked.end()) {
      return;
    }
  }

  const std::string identifier = record.request.identifier;
  const std::weak_ptr<State> owner = weak_from_this();
  Message message;
  message.lane = Lane::Internal;
  message.fn = [owner, identifier, record]() mutable {
    const std::shared_ptr<State> selected = owner.lock();
    if (selected == nullptr) {
      return;
    }
    std::optional<Parked> selected_parked;
    {
      std::lock_guard<std::mutex> lock(selected->mutex);
      const auto found = selected->parked.find(identifier);
      if (found == selected->parked.end()) {
        return;
      }
      selected_parked = std::move(found->second);
      selected->parked.erase(found);
    }
    Parked &parked_request = *selected_parked;
    const ControlEnvelope &envelope = parked_request.envelope;
    const bool allowed = record.verdict == ApprovalVerdict::Allow &&
                         record.scope.has_value() &&
                         (record.state == ApprovalState::Decided ||
                          record.state == ApprovalState::TimedOut);
    if (!allowed) {
      {
        std::lock_guard<std::mutex> lock(selected->mutex);
        ++selected->counters.consent_denied;
      }
      ControlOutcome outcome = ControlOutcome::failure(
          envelope, error(ControlErrorCode::ConsentDenied, "capability", false,
                          "operator consent was not granted",
                          nlohmann::json{{"approval", record.address},
                                         {"state", to_string(record.state)},
                                         {"target", envelope.target}}));
      selected->deliver(envelope, parked_request.completion, std::move(outcome),
                        record.address);
      return;
    }

    std::optional<CapabilityOverride> one_shot;
    if (*record.scope == ApprovalScope::Once) {
      CapabilityOverride override;
      override.grant = parked_request.grant;
      override.resource = parked_request.resource;
      one_shot = std::move(override);
    } else if (*record.scope == ApprovalScope::Remembered) {
      ApprovalRegistry *approvals = nullptr;
      {
        std::lock_guard<std::mutex> lock(selected->mutex);
        approvals = selected->approvals;
      }
      RememberedPolicyRegistry *remembered =
          approvals != nullptr ? approvals->remembered_policy() : nullptr;
      if (remembered == nullptr || !record.remembered_policy_id.has_value()) {
        {
          std::lock_guard<std::mutex> lock(selected->mutex);
          ++selected->counters.consent_denied;
        }
        ControlOutcome outcome = ControlOutcome::failure(
            envelope, error(ControlErrorCode::ConsentDenied, "capability", true,
                            "remembered capability could not be revalidated",
                            nlohmann::json{{"approval", record.address},
                                           {"target", envelope.target}}));
        selected->deliver(envelope, parked_request.completion,
                          std::move(outcome), record.address);
        return;
      }
      CapabilityOverride override;
      override.grant = parked_request.grant;
      override.resource = parked_request.resource;
      override.remembered_policy = remembered;
      override.remembered_policy_id = *record.remembered_policy_id;
      override.operation = record.request.operation;
      override.arguments = record.request.arguments;
      one_shot = std::move(override);
    } else {
      SessionRegistry *sessions = nullptr;
      {
        std::lock_guard<std::mutex> lock(selected->mutex);
        sessions = selected->sessions;
      }
      try {
        if (sessions == nullptr || record.request.session_id.empty()) {
          throw std::logic_error("approval requester session is unavailable");
        }
        sessions->grant(record.request.session_id,
                        CapabilityGrant{parked_request.grant,
                                        *record.scope == ApprovalScope::Session
                                            ? "*"
                                            : parked_request.resource});
      } catch (const std::exception &) {
        {
          std::lock_guard<std::mutex> lock(selected->mutex);
          ++selected->counters.consent_denied;
        }
        ControlOutcome outcome = ControlOutcome::failure(
            envelope,
            error(ControlErrorCode::ConsentDenied, "capability", true,
                  "approved capability could not be issued to the requester",
                  nlohmann::json{{"approval", record.address},
                                 {"sessionId", record.request.session_id},
                                 {"target", envelope.target}}));
        selected->deliver(envelope, parked_request.completion,
                          std::move(outcome), record.address);
        return;
      }
    }

    std::shared_ptr<ControlObjectResolver> resolver;
    SessionRegistry *sessions = nullptr;
    ApprovalRegistry *approvals = nullptr;
    AuditLog *audit = nullptr;
    bool closed = false;
    {
      std::lock_guard<std::mutex> lock(selected->mutex);
      closed = selected->closed;
      resolver = selected->resolver;
      sessions = selected->sessions;
      approvals = selected->approvals;
      audit = selected->audit;
      if (!closed && resolver != nullptr) {
        ++selected->counters.consent_resumed;
      }
    }
    if (closed || resolver == nullptr) {
      ControlOutcome outcome = ControlOutcome::failure(
          envelope,
          error(ControlErrorCode::OperationCancelled, "protocol", false,
                "control dispatcher closed before consent continuation",
                nlohmann::json{{"approval", record.address},
                               {"target", envelope.target}}));
      selected->deliver(envelope, parked_request.completion, std::move(outcome),
                        record.address);
      return;
    }
    const std::int64_t resumed_ms = selected->scheduler->now_ms();
    if (envelope.method == "watch") {
      selected->execute_watch(envelope, resumed_ms,
                              std::move(parked_request.completion), one_shot);
      return;
    }
    if (envelope.method == "command.invoke") {
      selected->execute_command(envelope, resumed_ms, parked_request.arguments,
                                std::move(parked_request.completion), one_shot);
      return;
    }
    if (envelope.method == "model.export") {
      selected->execute_export(envelope, resumed_ms, parked_request.arguments,
                               std::move(parked_request.completion), one_shot);
      return;
    }
    if (envelope.method == "snapshot.capture" ||
        envelope.method == "snapshot.restore") {
      selected->execute_snapshot(envelope, resumed_ms, parked_request.arguments,
                                 std::move(parked_request.completion),
                                 one_shot);
      return;
    }
    ControlOutcome outcome =
        execute(resolver, sessions, approvals, audit, *selected->scheduler,
                envelope, resumed_ms, parked_request.arguments, one_shot);
    selected->deliver(envelope, parked_request.completion, std::move(outcome),
                      record.address);
  };
  if (queue->post(std::move(message)) == PostResult::Rejected) {
    std::optional<Parked> rejected;
    {
      std::lock_guard<std::mutex> lock(mutex);
      ++counters.consent_continuation_rejected;
      const auto found = parked.find(identifier);
      if (found != parked.end()) {
        rejected = std::move(found->second);
        parked.erase(found);
      }
    }
    if (!rejected) {
      return;
    }
    ControlOutcome outcome = ControlOutcome::failure(
        rejected->envelope,
        error(ControlErrorCode::OperationCancelled, "protocol", true,
              "control queue rejected the consent continuation",
              nlohmann::json{{"approval", record.address},
                             {"target", rejected->envelope.target}}));
    deliver(rejected->envelope, rejected->completion, std::move(outcome),
            record.address);
  }
}

void ControlDispatcher::State::deliver_stream(Completion &completion,
                                              ControlOutcome outcome) {
  {
    std::lock_guard<std::mutex> lock(mutex);
    ++counters.watch_events;
  }
  try {
    completion(std::move(outcome));
  } catch (...) {
    std::lock_guard<std::mutex> lock(mutex);
    ++counters.completion_failures;
  }
}

void ControlDispatcher::State::end_watch(const std::string &identifier,
                                         ControlOutcome outcome) {
  std::optional<Watch> selected;
  {
    std::lock_guard<std::mutex> lock(mutex);
    const auto found = watches.find(identifier);
    if (found == watches.end()) {
      return;
    }
    selected = std::move(found->second);
    watches_by_cancellation.erase(selected->cancellation_token);
    watches.erase(found);
  }
  deliver(selected->envelope, selected->completion, std::move(outcome));
}

void ControlDispatcher::State::post_watch_delivery(
    const std::string &identifier) {
  const std::weak_ptr<State> owner = weak_from_this();
  Message message;
  message.lane = Lane::Internal;
  message.fn = [owner, identifier] {
    const std::shared_ptr<State> selected = owner.lock();
    if (selected == nullptr) {
      return;
    }
    ControlEnvelope envelope;
    std::int64_t expires_ms = 0;
    {
      std::lock_guard<std::mutex> lock(selected->mutex);
      const auto found = selected->watches.find(identifier);
      if (found == selected->watches.end()) {
        return;
      }
      envelope = found->second.envelope;
      expires_ms = found->second.expires_ms;
    }
    if (selected->scheduler->now_ms() >= expires_ms) {
      {
        std::lock_guard<std::mutex> lock(selected->mutex);
        ++selected->counters.watch_expired;
      }
      selected->end_watch(
          identifier,
          ControlOutcome::failure(
              envelope,
              error(ControlErrorCode::OperationCancelled, "protocol", true,
                    "watch subscription lease expired before delivery",
                    nlohmann::json{{"subscriptionId", identifier},
                                   {"target", envelope.target}})));
      return;
    }
    if (envelope.session_id && *envelope.session_id != "internal") {
      const auto record = selected->sessions == nullptr
                              ? std::optional<SessionRecord>{}
                              : selected->sessions->find(*envelope.session_id);
      if (record && record->state == SessionState::Paused) {
        std::lock_guard<std::mutex> lock(selected->mutex);
        const auto found = selected->watches.find(identifier);
        if (found != selected->watches.end()) {
          if (found->second.pending) {
            ++found->second.dropped_events;
            ++selected->counters.watch_events_coalesced;
          }
          found->second.pending.reset();
          found->second.delivery_posted = false;
          found->second.suspended = true;
        }
        return;
      }
      const AuthorizationResult authorization =
          selected->watch_authorization(envelope);
      if (authorization != AuthorizationResult::Granted) {
        const GrantId required =
            parse(envelope.target).object_class() == "semantree"
                ? GrantId::TreeRead
                : GrantId::StateRead;
        audit_capability(selected->audit, selected->sessions, envelope,
                         required, authorization);
        selected->end_watch(identifier,
                            selected->watch_denied(envelope, authorization));
        return;
      }
    }
    std::optional<ControlOutcome> outcome;
    Completion completion;
    {
      std::lock_guard<std::mutex> lock(selected->mutex);
      const auto found = selected->watches.find(identifier);
      if (found == selected->watches.end()) {
        return;
      }
      outcome = std::move(found->second.pending);
      found->second.pending.reset();
      found->second.delivery_posted = false;
      completion = found->second.completion;
    }
    if (outcome) {
      selected->deliver_stream(completion, std::move(*outcome));
    }
  };
  if (queue->post(std::move(message)) == PostResult::Rejected) {
    return;
  }
  std::lock_guard<std::mutex> lock(mutex);
  const auto found = watches.find(identifier);
  if (found != watches.end()) {
    found->second.delivery_posted = true;
  }
}

void ControlDispatcher::State::queue_watch_event(const std::string &identifier,
                                                 std::string_view kind) {
  bool should_post = false;
  {
    std::lock_guard<std::mutex> lock(mutex);
    const auto found = watches.find(identifier);
    if (found == watches.end()) {
      return;
    }
    if (found->second.pending) {
      ++found->second.dropped_events;
      ++counters.watch_events_coalesced;
    }
    found->second.pending = watch_event(found->second, kind);
    should_post = !found->second.delivery_posted;
  }
  if (should_post) {
    post_watch_delivery(identifier);
  }
}

void ControlDispatcher::State::schedule_watch_tick() {
  {
    std::lock_guard<std::mutex> lock(mutex);
    if (closed || watch_timer_id != 0 || watches.empty()) {
      return;
    }
  }
  const std::weak_ptr<State> owner = weak_from_this();
  const Scheduler::TimerId timer_id =
      scheduler->call_later(kWatchPollIntervalMs, [owner] {
        const std::shared_ptr<State> selected = owner.lock();
        if (selected == nullptr) {
          return;
        }
        std::vector<std::string> identifiers;
        {
          std::lock_guard<std::mutex> lock(selected->mutex);
          selected->watch_timer_id = 0;
          identifiers.reserve(selected->watches.size());
          for (const auto &[identifier, watch] : selected->watches) {
            (void)watch;
            identifiers.push_back(identifier);
          }
        }
        for (const std::string &identifier : identifiers) {
          selected->poll_watch(identifier);
        }
        selected->schedule_watch_tick();
      });
  std::lock_guard<std::mutex> lock(mutex);
  if (closed || watches.empty()) {
    scheduler->cancel(timer_id);
  } else {
    watch_timer_id = timer_id;
  }
}

void ControlDispatcher::State::poll_watch(const std::string &identifier) {
  ControlEnvelope envelope;
  std::int64_t expires_ms = 0;
  std::shared_ptr<ControlObjectResolver> selected_resolver;
  {
    std::lock_guard<std::mutex> lock(mutex);
    const auto found = watches.find(identifier);
    if (found == watches.end() || resolver == nullptr) {
      return;
    }
    envelope = found->second.envelope;
    expires_ms = found->second.expires_ms;
    selected_resolver = resolver;
  }
  if (scheduler->now_ms() >= expires_ms) {
    {
      std::lock_guard<std::mutex> lock(mutex);
      ++counters.watch_expired;
    }
    end_watch(
        identifier,
        ControlOutcome::failure(
            envelope, error(ControlErrorCode::OperationCancelled, "protocol",
                            true, "watch subscription lease expired",
                            nlohmann::json{{"subscriptionId", identifier},
                                           {"target", envelope.target}})));
    return;
  }
  if (envelope.session_id && *envelope.session_id != "internal") {
    const auto record = sessions == nullptr
                            ? std::optional<SessionRecord>{}
                            : sessions->find(*envelope.session_id);
    if (record && record->state == SessionState::Paused) {
      std::lock_guard<std::mutex> lock(mutex);
      const auto found = watches.find(identifier);
      if (found != watches.end()) {
        found->second.suspended = true;
      }
      return;
    }
    const AuthorizationResult authorization = watch_authorization(envelope);
    if (authorization != AuthorizationResult::Granted) {
      const GrantId required =
          parse(envelope.target).object_class() == "semantree"
              ? GrantId::TreeRead
              : GrantId::StateRead;
      audit_capability(audit, sessions, envelope, required, authorization);
      end_watch(identifier, watch_denied(envelope, authorization));
      return;
    }
  }
  std::optional<WatchSnapshot> snapshot;
  try {
    snapshot = selected_resolver->watch_snapshot(envelope.target);
    if (snapshot.has_value()) {
      // to_json() revalidates the snapshot's address/class binding; a
      // mismatched resolver answer must land in the same structured
      // failure as an unresolvable target (AC13-WD-2), never escape.
      (void)snapshot->to_json();
    }
  } catch (const std::exception &) {
    snapshot.reset();
  }
  if (!snapshot) {
    end_watch(
        identifier,
        ControlOutcome::failure(
            envelope, error(ControlErrorCode::AddressUnresolvable, "protocol",
                            false, "watched control target is no longer live",
                            nlohmann::json{{"subscriptionId", identifier},
                                           {"target", envelope.target}})));
    return;
  }
  const nlohmann::json document = snapshot->to_json();
  const std::string fingerprint = document.dump();
  std::string kind;
  bool should_retry = false;
  {
    std::lock_guard<std::mutex> lock(mutex);
    const auto found = watches.find(identifier);
    if (found == watches.end()) {
      return;
    }
    Watch &watch = found->second;
    if (watch.suspended) {
      watch.suspended = false;
      if (watch.fingerprint != fingerprint) {
        ++watch.generation;
      }
      ++watch.sequence;
      watch.snapshot = document;
      watch.fingerprint = fingerprint;
      kind = "resumed";
    } else if (watch.fingerprint != fingerprint) {
      ++watch.sequence;
      ++watch.generation;
      watch.snapshot = document;
      watch.fingerprint = fingerprint;
      kind = "changed";
    }
    should_retry = watch.pending && !watch.delivery_posted;
  }
  if (!kind.empty()) {
    queue_watch_event(identifier, kind);
  } else if (should_retry) {
    post_watch_delivery(identifier);
  }
}

void ControlDispatcher::State::execute_watch(
    const ControlEnvelope &envelope, std::int64_t submitted_ms,
    Completion completion, const std::optional<CapabilityOverride> &one_shot) {
  if (scheduler->now_ms() >= submitted_ms &&
      static_cast<std::uint64_t>(scheduler->now_ms() - submitted_ms) >=
          envelope.effective_timeout_ms()) {
    ControlOutcome outcome = ControlOutcome::failure(
        envelope, error(ControlErrorCode::OperationTimeout, "protocol", true,
                        "control operation exceeded its timeout",
                        nlohmann::json{{"target", envelope.target},
                                       {"method", envelope.method}}));
    deliver(envelope, completion, std::move(outcome));
    return;
  }
  const AuthorizationResult authorization = watch_authorization(envelope);
  const GrantId required = parse(envelope.target).object_class() == "semantree"
                               ? GrantId::TreeRead
                               : GrantId::StateRead;
  const bool allowed =
      authorization == AuthorizationResult::Granted ||
      (one_shot && one_shot->matches(required, envelope.target) &&
       (authorization == AuthorizationResult::Denied ||
        authorization == AuthorizationResult::OutOfScope));
  if (!allowed) {
    audit_capability(audit, sessions, envelope, required, authorization);
  }
  if (!allowed) {
    ControlOutcome outcome = watch_denied(envelope, authorization);
    deliver(envelope, completion, std::move(outcome));
    return;
  }
  const std::string &cancellation_token = *envelope.cancellation_token;
  std::string existing_identifier;
  {
    std::lock_guard<std::mutex> lock(mutex);
    const auto found = watches_by_cancellation.find(cancellation_token);
    if (found != watches_by_cancellation.end()) {
      existing_identifier = found->second;
    }
  }
  if (!existing_identifier.empty()) {
    std::optional<ControlOutcome> outcome;
    bool conflict = false;
    {
      std::lock_guard<std::mutex> lock(mutex);
      const auto found = watches.find(existing_identifier);
      if (found == watches.end()) {
        return;
      }
      const std::string session_key = envelope.session_id.value_or("internal");
      if (found->second.session_key != session_key ||
          found->second.envelope.target != envelope.target) {
        conflict = true;
      } else {
        found->second.expires_ms =
            scheduler->now_ms() + envelope.effective_timeout_ms();
        outcome = watch_event(found->second, "renewed");
        ++counters.watch_events;
      }
    }
    if (conflict) {
      ControlOutcome denied = ControlOutcome::failure(
          envelope,
          error(ControlErrorCode::ValidationFailed, "protocol", false,
                "cancellationToken already identifies another watch",
                nlohmann::json{{"cancellationToken", cancellation_token}}));
      deliver(envelope, completion, std::move(denied));
      return;
    }
    deliver(envelope, completion, std::move(*outcome));
    schedule_watch_tick();
    return;
  }
  std::optional<WatchSnapshot> snapshot;
  try {
    snapshot = resolver->watch_snapshot(envelope.target);
    if (snapshot.has_value()) {
      // Same containment as the tick path: validate inside the guard so a
      // class-mismatched snapshot answers address.unresolvable (AC13-WD-2).
      (void)snapshot->to_json();
    }
  } catch (const std::exception &) {
    snapshot.reset();
  }
  if (!snapshot) {
    ControlOutcome outcome = ControlOutcome::failure(
        envelope, error(ControlErrorCode::AddressUnresolvable, "protocol",
                        false, "control target is no longer live",
                        nlohmann::json{
                            {"target", envelope.target},
                            {"class", parse(envelope.target).object_class()}}));
    deliver(envelope, completion, std::move(outcome));
    return;
  }
  const std::string session_key = envelope.session_id.value_or("internal");
  ControlOutcome outcome;
  bool full = false;
  {
    std::lock_guard<std::mutex> lock(mutex);
    const std::size_t count = static_cast<std::size_t>(std::count_if(
        watches.begin(), watches.end(), [&session_key](const auto &entry) {
          return entry.second.session_key == session_key;
        }));
    if (count >= kMaximumSubscriptionsPerSession) {
      full = true;
    } else {
      Watch watch;
      watch.identifier = "sub-" + std::to_string(++next_subscription);
      watch.envelope = envelope;
      watch.completion = completion;
      watch.session_key = session_key;
      watch.cancellation_token = cancellation_token;
      watch.expires_ms = scheduler->now_ms() + envelope.effective_timeout_ms();
      watch.snapshot = snapshot->to_json();
      watch.fingerprint = watch.snapshot.dump();
      outcome = watch_event(watch, "snapshot");
      watches_by_cancellation.emplace(cancellation_token, watch.identifier);
      watches.emplace(watch.identifier, std::move(watch));
    }
  }
  if (full) {
    ControlOutcome denied = ControlOutcome::failure(
        envelope, error(ControlErrorCode::ValidationFailed, "protocol", true,
                        "session watch-subscription bound is full",
                        nlohmann::json{{"maxSubscriptionsPerSession",
                                        kMaximumSubscriptionsPerSession}}));
    deliver(envelope, completion, std::move(denied));
    return;
  }
  {
    std::lock_guard<std::mutex> lock(mutex);
    ++counters.watch_events;
  }
  deliver(envelope, completion, std::move(outcome));
  schedule_watch_tick();
}

void ControlDispatcher::State::deliver_command_outcome(
    CommandOperation operation, ControlOutcome outcome) {
  if (!operation.idempotency_cache_key) {
    deliver(operation.envelope, operation.completion, std::move(outcome));
    return;
  }
  std::vector<CommandWaiter> waiters;
  {
    std::lock_guard<std::mutex> lock(mutex);
    const auto found =
        command_idempotency.find(*operation.idempotency_cache_key);
    if (found == command_idempotency.end() || found->second.terminal) {
      return;
    }
    found->second.terminal = outcome;
    waiters = std::move(found->second.waiters);
    found->second.waiters.clear();
    completed_command_idempotency.push_back(*operation.idempotency_cache_key);
    while (completed_command_idempotency.size() >
           kMaximumCommandIdempotencyEntries) {
      command_idempotency.erase(completed_command_idempotency.front());
      completed_command_idempotency.pop_front();
    }
  }
  for (CommandWaiter &waiter : waiters) {
    ControlOutcome selected =
        outcome.result
            ? ControlOutcome::success(waiter.envelope, *outcome.result)
            : ControlOutcome::failure(waiter.envelope, *outcome.error);
    deliver(waiter.envelope, waiter.completion, std::move(selected));
  }
}

void ControlDispatcher::State::command_terminal(
    std::string correlation_id, CommandInvocationResult terminal) {
  std::optional<CommandOperation> operation;
  {
    std::lock_guard<std::mutex> lock(mutex);
    const auto found = command_operations.find(correlation_id);
    if (found == command_operations.end()) {
      return;
    }
    operation = std::move(found->second);
    if (operation->cancellation_token) {
      commands_by_cancellation.erase(*operation->cancellation_token);
    }
    command_operations.erase(found);
  }
  if (operation->timer_id != 0) {
    scheduler->cancel(operation->timer_id);
  }
  if (terminal.correlation_id != correlation_id) {
    ControlOutcome outcome = ControlOutcome::failure(
        operation->envelope,
        error(ControlErrorCode::ValidationFailed, "application", false,
              "command completion correlation did not match its invocation",
              nlohmann::json{{"target", operation->envelope.target}}));
    deliver_command_outcome(std::move(*operation), std::move(outcome));
    return;
  }
  ControlOutcome outcome =
      ControlOutcome::success(operation->envelope, terminal.to_json());
  deliver_command_outcome(std::move(*operation), std::move(outcome));
}

void ControlDispatcher::State::command_timeout(std::string correlation_id) {
  std::optional<CommandOperation> operation;
  std::shared_ptr<ControlObjectResolver> selected_resolver;
  {
    std::lock_guard<std::mutex> lock(mutex);
    const auto found = command_operations.find(correlation_id);
    if (found == command_operations.end()) {
      return;
    }
    operation = std::move(found->second);
    if (operation->cancellation_token) {
      commands_by_cancellation.erase(*operation->cancellation_token);
    }
    command_operations.erase(found);
    selected_resolver = resolver;
    ++counters.command_timed_out;
  }
  if (selected_resolver != nullptr) {
    selected_resolver->command_cancel(correlation_id,
                                      "control operation timed out");
  }
  ControlOutcome outcome = ControlOutcome::failure(
      operation->envelope,
      error(ControlErrorCode::OperationTimeout, "protocol", true,
            "command invocation exceeded its timeout",
            nlohmann::json{{"target", operation->envelope.target},
                           {"correlationId", correlation_id}}));
  deliver_command_outcome(std::move(*operation), std::move(outcome));
}

void ControlDispatcher::State::execute_command(
    const ControlEnvelope &envelope, std::int64_t submitted_ms,
    const DispatchArguments &arguments, Completion completion,
    const std::optional<CapabilityOverride> &one_shot) {
  if (!arguments.command_arguments || !arguments.command_admission) {
    ControlOutcome outcome = ControlOutcome::failure(
        envelope, error(ControlErrorCode::ValidationFailed, "protocol", false,
                        "command invocation was not admitted"));
    deliver(envelope, completion, std::move(outcome));
    return;
  }
  const std::int64_t now = scheduler->now_ms();
  const std::uint64_t elapsed =
      now >= submitted_ms ? static_cast<std::uint64_t>(now - submitted_ms) : 0;
  if (elapsed >= envelope.effective_timeout_ms()) {
    ControlOutcome outcome = ControlOutcome::failure(
        envelope, error(ControlErrorCode::OperationTimeout, "protocol", true,
                        "control operation exceeded its timeout",
                        nlohmann::json{{"target", envelope.target},
                                       {"method", envelope.method}}));
    deliver(envelope, completion, std::move(outcome));
    return;
  }
  const CommandInvocationAdmission &admission = *arguments.command_admission;
  const auto required = grant_id_for_capability(admission.capability);
  if (!required) {
    ControlOutcome outcome = ControlOutcome::failure(
        envelope, error(ControlErrorCode::ValidationFailed, "capability", false,
                        "command admission selected an unknown capability"));
    deliver(envelope, completion, std::move(outcome));
    return;
  }
  if (envelope.session_id && *envelope.session_id != "internal") {
    const AuthorizationResult authorization =
        sessions == nullptr
            ? AuthorizationResult::SessionNotActive
            : sessions->authorize(*envelope.session_id,
                                  envelope.capability_token
                                      ? std::optional<std::string_view>(
                                            *envelope.capability_token)
                                      : std::nullopt,
                                  *required, admission.resource);
    const bool allowed =
        authorization == AuthorizationResult::Granted ||
        (one_shot && one_shot->matches(*required, admission.resource) &&
         (authorization == AuthorizationResult::Denied ||
          authorization == AuthorizationResult::OutOfScope));
    if (!allowed) {
      ControlEnvelope redacted_envelope = envelope;
      redacted_envelope.arguments = admission.redacted_arguments;
      audit_capability(audit, sessions, envelope, *required, authorization, {},
                       redacted_envelope.to_json());
      ControlOutcome outcome = ControlOutcome::failure(
          envelope,
          error(authorization == AuthorizationResult::SessionNotActive
                    ? ControlErrorCode::SessionNotActive
                    : ControlErrorCode::CapabilityDenied,
                "capability",
                authorization == AuthorizationResult::TokenExpired,
                "control session cannot invoke this command",
                nlohmann::json{{"target", envelope.target},
                               {"resource", admission.resource},
                               {"authorization", to_string(authorization)}}));
      deliver(envelope, completion, std::move(outcome));
      return;
    }
  }
  std::optional<std::string> idempotency_cache_key;
  if (envelope.idempotency_key) {
    idempotency_cache_key = envelope.session_id.value_or("internal") + "\x1f" +
                            *envelope.idempotency_key;
    const std::string fingerprint = envelope.method + "\n" + envelope.target +
                                    "\n" + arguments.command_arguments->dump();
    std::optional<ControlOutcome> cached;
    bool conflict = false;
    bool joined = false;
    {
      std::lock_guard<std::mutex> lock(mutex);
      const auto found = command_idempotency.find(*idempotency_cache_key);
      if (found == command_idempotency.end()) {
        CommandIdempotencyEntry entry;
        entry.fingerprint = fingerprint;
        entry.waiters.push_back(CommandWaiter{envelope, completion});
        command_idempotency.emplace(*idempotency_cache_key, std::move(entry));
      } else if (found->second.fingerprint != fingerprint) {
        conflict = true;
      } else if (found->second.terminal) {
        cached = found->second.terminal;
      } else {
        found->second.waiters.push_back(CommandWaiter{envelope, completion});
        joined = true;
      }
    }
    if (conflict) {
      ControlOutcome outcome = ControlOutcome::failure(
          envelope,
          error(ControlErrorCode::ValidationFailed, "protocol", false,
                "idempotencyKey was reused for a different command request"));
      deliver(envelope, completion, std::move(outcome));
      return;
    }
    if (cached) {
      ControlOutcome selected =
          cached->result ? ControlOutcome::success(envelope, *cached->result)
                         : ControlOutcome::failure(envelope, *cached->error);
      deliver(envelope, completion, std::move(selected));
      return;
    }
    if (joined) {
      return;
    }
  }
  auto finish_immediate = [&](ControlOutcome outcome) mutable {
    CommandOperation operation;
    operation.envelope = envelope;
    operation.completion = std::move(completion);
    operation.correlation_id = envelope.trace_id;
    operation.cancellation_token = envelope.cancellation_token;
    operation.idempotency_cache_key = idempotency_cache_key;
    deliver_command_outcome(std::move(operation), std::move(outcome));
  };
  bool active_identity_conflict = false;
  {
    std::lock_guard<std::mutex> lock(mutex);
    active_identity_conflict =
        command_operations.count(envelope.trace_id) != 0 ||
        (envelope.cancellation_token &&
         (commands_by_cancellation.count(*envelope.cancellation_token) != 0 ||
          exports_by_cancellation.count(*envelope.cancellation_token) != 0 ||
          snapshots_by_cancellation.count(*envelope.cancellation_token) != 0 ||
          watches_by_cancellation.count(*envelope.cancellation_token) != 0));
  }
  if (active_identity_conflict) {
    ControlOutcome outcome = ControlOutcome::failure(
        envelope,
        error(ControlErrorCode::ValidationFailed, "protocol", false,
              "command trace or cancellation token is already active"));
    finish_immediate(std::move(outcome));
    return;
  }

  const std::weak_ptr<State> owner = weak_from_this();
  std::optional<CommandInvocationStart> start;
  try {
    start = resolver->command_invoke(
        envelope.target, *arguments.command_arguments, envelope.trace_id,
        admission, [owner](CommandInvocationResult terminal) mutable {
          const std::shared_ptr<State> selected = owner.lock();
          if (selected == nullptr) {
            return;
          }
          const std::string correlation = terminal.correlation_id;
          selected->command_terminal(correlation, std::move(terminal));
        });
  } catch (const std::exception &) {
    start.reset();
  }
  if (!start) {
    ControlOutcome outcome = ControlOutcome::failure(
        envelope, error(ControlErrorCode::ValidationFailed, "application",
                        false, "command target rejected the invocation",
                        nlohmann::json{{"target", envelope.target}}));
    finish_immediate(std::move(outcome));
    return;
  }
  if (start->terminal) {
    finish_immediate(
        ControlOutcome::success(envelope, start->terminal->to_json()));
    return;
  }

  CommandOperation operation;
  operation.envelope = envelope;
  operation.completion = std::move(completion);
  operation.correlation_id = start->correlation_id;
  operation.cancellation_token = envelope.cancellation_token;
  operation.idempotency_cache_key = idempotency_cache_key;
  {
    std::lock_guard<std::mutex> lock(mutex);
    command_operations.emplace(start->correlation_id, std::move(operation));
    if (envelope.cancellation_token) {
      commands_by_cancellation.emplace(*envelope.cancellation_token,
                                       start->correlation_id);
    }
  }
  const std::uint64_t remaining = envelope.effective_timeout_ms() - elapsed;
  const Scheduler::TimerId timer_id = scheduler->call_later(
      static_cast<std::int64_t>(remaining),
      [owner, id = start->correlation_id] {
        if (const std::shared_ptr<State> state = owner.lock()) {
          state->command_timeout(id);
        }
      });
  {
    std::lock_guard<std::mutex> lock(mutex);
    const auto found = command_operations.find(start->correlation_id);
    if (found == command_operations.end()) {
      scheduler->cancel(timer_id);
    } else {
      found->second.timer_id = timer_id;
    }
  }
}

void ControlDispatcher::State::deliver_export_outcome(ExportOperation operation,
                                                      ControlOutcome outcome) {
  nlohmann::json payload = {
      {"destination", operation.request.destination.string()},
      {"format", persistence::to_string(operation.request.format)},
      {"scope", persistence::to_string(operation.request.scope)},
      {"rowCount", outcome.result && outcome.result->contains("rowCount")
                       ? outcome.result->at("rowCount")
                       : nlohmann::json(0)},
  };
  if (outcome.result) {
    payload["result"] = *outcome.result;
  } else if (outcome.error) {
    payload["error"] = to_string(outcome.error->code);
  }
  audit_append(audit, sessions, operation.envelope, "data.export",
               outcome.ok() ? "succeeded" : "failed", std::move(payload));
  deliver(operation.envelope, operation.completion, std::move(outcome));
}

void ControlDispatcher::State::export_terminal(
    std::string correlation_id, persistence::ExportOperationResult terminal) {
  std::optional<ExportOperation> operation;
  {
    std::lock_guard<std::mutex> lock(mutex);
    const auto found = export_operations.find(correlation_id);
    if (found == export_operations.end()) {
      return;
    }
    operation = std::move(found->second);
    if (operation->cancellation_token) {
      exports_by_cancellation.erase(*operation->cancellation_token);
    }
    export_operations.erase(found);
  }
  if (operation->timer_id != 0) {
    scheduler->cancel(operation->timer_id);
  }
  ControlOutcome outcome;
  if (terminal.correlation_id != correlation_id) {
    outcome = ControlOutcome::failure(
        operation->envelope,
        error(ControlErrorCode::ValidationFailed, "application", false,
              "export completion correlation did not match its operation",
              nlohmann::json{{"target", operation->envelope.target}}));
  } else if (terminal.status == "completed" && terminal.result) {
    outcome = ControlOutcome::success(operation->envelope,
                                      terminal.result->to_json());
  } else {
    outcome = ControlOutcome::failure(
        operation->envelope,
        error(terminal.status == "cancelled"
                  ? ControlErrorCode::OperationCancelled
                  : ControlErrorCode::ValidationFailed,
              "application", terminal.status == "failed",
              terminal.diagnostic.value_or("export failed"),
              nlohmann::json{{"target", operation->envelope.target}}));
  }
  deliver_export_outcome(std::move(*operation), std::move(outcome));
}

void ControlDispatcher::State::export_timeout(std::string correlation_id) {
  std::optional<ExportOperation> operation;
  std::shared_ptr<ControlObjectResolver> selected_resolver;
  {
    std::lock_guard<std::mutex> lock(mutex);
    const auto found = export_operations.find(correlation_id);
    if (found == export_operations.end()) {
      return;
    }
    operation = std::move(found->second);
    if (operation->cancellation_token) {
      exports_by_cancellation.erase(*operation->cancellation_token);
    }
    export_operations.erase(found);
    selected_resolver = resolver;
    ++counters.export_timed_out;
  }
  if (selected_resolver != nullptr) {
    selected_resolver->model_export_cancel(correlation_id,
                                           "control operation timed out");
  }
  ControlOutcome outcome = ControlOutcome::failure(
      operation->envelope,
      error(ControlErrorCode::OperationTimeout, "protocol", true,
            "model export exceeded its timeout",
            nlohmann::json{{"target", operation->envelope.target},
                           {"correlationId", correlation_id}}));
  deliver_export_outcome(std::move(*operation), std::move(outcome));
}

void ControlDispatcher::State::execute_export(
    const ControlEnvelope &envelope, std::int64_t submitted_ms,
    const DispatchArguments &arguments, Completion completion,
    const std::optional<CapabilityOverride> &one_shot) {
  if (!arguments.export_request) {
    ControlOutcome outcome = ControlOutcome::failure(
        envelope, error(ControlErrorCode::ValidationFailed, "protocol", false,
                        "model export was not admitted"));
    deliver(envelope, completion, std::move(outcome));
    return;
  }
  const std::int64_t now = scheduler->now_ms();
  const std::uint64_t elapsed =
      now >= submitted_ms ? static_cast<std::uint64_t>(now - submitted_ms) : 0;
  if (elapsed >= envelope.effective_timeout_ms()) {
    ControlOutcome outcome = ControlOutcome::failure(
        envelope, error(ControlErrorCode::OperationTimeout, "protocol", true,
                        "control operation exceeded its timeout",
                        nlohmann::json{{"target", envelope.target},
                                       {"method", envelope.method}}));
    deliver(envelope, completion, std::move(outcome));
    return;
  }
  const GrantId required = GrantId::DataExport;
  if (envelope.session_id && *envelope.session_id != "internal") {
    const AuthorizationResult authorization =
        sessions == nullptr
            ? AuthorizationResult::SessionNotActive
            : sessions->authorize(*envelope.session_id,
                                  envelope.capability_token
                                      ? std::optional<std::string_view>(
                                            *envelope.capability_token)
                                      : std::nullopt,
                                  required, envelope.target);
    const bool allowed =
        authorization == AuthorizationResult::Granted ||
        (one_shot && one_shot->matches(required, envelope.target) &&
         (authorization == AuthorizationResult::Denied ||
          authorization == AuthorizationResult::OutOfScope));
    if (!allowed) {
      audit_capability(audit, sessions, envelope, required, authorization);
      ControlOutcome outcome = ControlOutcome::failure(
          envelope,
          error(authorization == AuthorizationResult::SessionNotActive
                    ? ControlErrorCode::SessionNotActive
                    : ControlErrorCode::CapabilityDenied,
                "capability",
                authorization == AuthorizationResult::TokenExpired,
                "control session cannot export this target",
                nlohmann::json{{"target", envelope.target},
                               {"authorization", to_string(authorization)}}));
      deliver(envelope, completion, std::move(outcome));
      return;
    }
  }
  ExportOperation operation;
  operation.envelope = envelope;
  operation.completion = std::move(completion);
  operation.correlation_id = envelope.trace_id;
  operation.cancellation_token = envelope.cancellation_token;
  operation.request = *arguments.export_request;
  bool conflict = false;
  {
    std::lock_guard<std::mutex> lock(mutex);
    conflict =
        export_operations.count(envelope.trace_id) != 0 ||
        (envelope.cancellation_token &&
         (exports_by_cancellation.count(*envelope.cancellation_token) != 0 ||
          commands_by_cancellation.count(*envelope.cancellation_token) != 0 ||
          snapshots_by_cancellation.count(*envelope.cancellation_token) != 0 ||
          watches_by_cancellation.count(*envelope.cancellation_token) != 0));
  }
  if (conflict) {
    ControlOutcome outcome = ControlOutcome::failure(
        envelope,
        error(ControlErrorCode::ValidationFailed, "protocol", false,
              "export trace or cancellation token is already active"));
    deliver_export_outcome(std::move(operation), std::move(outcome));
    return;
  }
  {
    std::lock_guard<std::mutex> lock(mutex);
    export_operations.emplace(envelope.trace_id, operation);
    if (envelope.cancellation_token) {
      exports_by_cancellation.emplace(*envelope.cancellation_token,
                                      envelope.trace_id);
    }
  }
  const std::weak_ptr<State> owner = weak_from_this();
  std::optional<persistence::ExportStart> start;
  try {
    start = resolver->model_export(
        envelope.target, *arguments.export_request, envelope.trace_id,
        [owner](persistence::ExportOperationResult terminal) mutable {
          const std::shared_ptr<State> selected = owner.lock();
          if (selected == nullptr) {
            return;
          }
          const std::string correlation = terminal.correlation_id;
          selected->export_terminal(correlation, std::move(terminal));
        });
  } catch (const std::exception &) {
    start.reset();
  }
  if (!start) {
    bool retained = false;
    {
      std::lock_guard<std::mutex> lock(mutex);
      retained = export_operations.erase(envelope.trace_id) != 0;
      if (envelope.cancellation_token) {
        exports_by_cancellation.erase(*envelope.cancellation_token);
      }
    }
    if (retained) {
      ControlOutcome outcome = ControlOutcome::failure(
          envelope, error(ControlErrorCode::AddressUnresolvable, "application",
                          false, "export target rejected the request",
                          nlohmann::json{{"target", envelope.target}}));
      deliver_export_outcome(std::move(operation), std::move(outcome));
    }
    return;
  }
  if (start->correlation_id != envelope.trace_id) {
    bool retained = false;
    {
      std::lock_guard<std::mutex> lock(mutex);
      retained = export_operations.erase(envelope.trace_id) != 0;
      if (envelope.cancellation_token) {
        exports_by_cancellation.erase(*envelope.cancellation_token);
      }
    }
    if (retained) {
      ControlOutcome outcome = ControlOutcome::failure(
          envelope,
          error(ControlErrorCode::ValidationFailed, "application", false,
                "export start correlation did not match its operation",
                nlohmann::json{{"target", envelope.target}}));
      deliver_export_outcome(std::move(operation), std::move(outcome));
    }
    return;
  }
  if (start->terminal) {
    bool retained = false;
    {
      std::lock_guard<std::mutex> lock(mutex);
      retained = export_operations.erase(envelope.trace_id) != 0;
      if (envelope.cancellation_token) {
        exports_by_cancellation.erase(*envelope.cancellation_token);
      }
    }
    if (!retained) {
      return;
    }
    ControlOutcome outcome =
        start->terminal->status == "completed" && start->terminal->result
            ? ControlOutcome::success(envelope,
                                      start->terminal->result->to_json())
            : ControlOutcome::failure(
                  envelope,
                  error(start->terminal->status == "cancelled"
                            ? ControlErrorCode::OperationCancelled
                            : ControlErrorCode::ValidationFailed,
                        "application", start->terminal->status == "failed",
                        start->terminal->diagnostic.value_or("export failed"),
                        nlohmann::json{{"target", envelope.target}}));
    deliver_export_outcome(std::move(operation), std::move(outcome));
    return;
  }
  const std::uint64_t remaining = envelope.effective_timeout_ms() - elapsed;
  const Scheduler::TimerId timer_id = scheduler->call_later(
      static_cast<std::int64_t>(remaining),
      [owner, id = start->correlation_id] {
        if (const std::shared_ptr<State> state = owner.lock()) {
          state->export_timeout(id);
        }
      });
  {
    std::lock_guard<std::mutex> lock(mutex);
    const auto found = export_operations.find(start->correlation_id);
    if (found == export_operations.end()) {
      scheduler->cancel(timer_id);
    } else {
      found->second.timer_id = timer_id;
    }
  }
}

void ControlDispatcher::State::deliver_snapshot_outcome(
    SnapshotOperation operation, ControlOutcome outcome) {
  nlohmann::json payload = {
      {"target", operation.envelope.target},
      {"snapshot", operation.snapshot_address
                       ? nlohmann::json(*operation.snapshot_address)
                       : nlohmann::json(nullptr)},
  };
  if (outcome.result) {
    payload["result"] = *outcome.result;
  } else if (outcome.error) {
    payload["error"] = to_string(outcome.error->code);
  }
  audit_append(audit, sessions, operation.envelope, operation.envelope.method,
               outcome.ok() ? "succeeded" : "failed", std::move(payload));
  deliver(operation.envelope, operation.completion, std::move(outcome));
}

void ControlDispatcher::State::snapshot_terminal(
    std::string correlation_id, SnapshotOperationResult terminal) {
  std::optional<SnapshotOperation> operation;
  {
    std::lock_guard<std::mutex> lock(mutex);
    const auto found = snapshot_operations.find(correlation_id);
    if (found == snapshot_operations.end()) {
      return;
    }
    operation = std::move(found->second);
    if (operation->cancellation_token) {
      snapshots_by_cancellation.erase(*operation->cancellation_token);
    }
    snapshot_operations.erase(found);
  }
  if (operation->timer_id != 0) {
    scheduler->cancel(operation->timer_id);
  }
  ControlOutcome outcome;
  if (terminal.correlation_id != correlation_id) {
    outcome = ControlOutcome::failure(
        operation->envelope,
        error(ControlErrorCode::ValidationFailed, "application", false,
              "snapshot completion correlation did not match its operation",
              nlohmann::json{{"target", operation->envelope.target}}));
  } else if (terminal.status == "completed" && terminal.result) {
    outcome = ControlOutcome::success(operation->envelope, *terminal.result);
  } else {
    outcome = ControlOutcome::failure(
        operation->envelope,
        error(terminal.status == "cancelled"
                  ? ControlErrorCode::OperationCancelled
                  : ControlErrorCode::ValidationFailed,
              "application", terminal.status == "failed",
              terminal.diagnostic.value_or("snapshot operation failed"),
              nlohmann::json{{"target", operation->envelope.target}}));
  }
  deliver_snapshot_outcome(std::move(*operation), std::move(outcome));
}

void ControlDispatcher::State::snapshot_timeout(std::string correlation_id) {
  std::optional<SnapshotOperation> operation;
  std::shared_ptr<ControlObjectResolver> selected_resolver;
  {
    std::lock_guard<std::mutex> lock(mutex);
    const auto found = snapshot_operations.find(correlation_id);
    if (found == snapshot_operations.end()) {
      return;
    }
    operation = std::move(found->second);
    if (operation->cancellation_token) {
      snapshots_by_cancellation.erase(*operation->cancellation_token);
    }
    snapshot_operations.erase(found);
    selected_resolver = resolver;
    ++counters.snapshot_timed_out;
  }
  if (selected_resolver != nullptr) {
    selected_resolver->snapshot_cancel(correlation_id,
                                       "control operation timed out");
  }
  ControlOutcome outcome = ControlOutcome::failure(
      operation->envelope,
      error(ControlErrorCode::OperationTimeout, "protocol", true,
            "snapshot operation exceeded its timeout",
            nlohmann::json{{"target", operation->envelope.target},
                           {"correlationId", correlation_id}}));
  deliver_snapshot_outcome(std::move(*operation), std::move(outcome));
}

void ControlDispatcher::State::execute_snapshot(
    const ControlEnvelope &envelope, std::int64_t submitted_ms,
    const DispatchArguments &arguments, Completion completion,
    const std::optional<CapabilityOverride> &one_shot) {
  const bool restoring = envelope.method == "snapshot.restore";
  if (restoring && !arguments.snapshot_address) {
    ControlOutcome outcome = ControlOutcome::failure(
        envelope, error(ControlErrorCode::ValidationFailed, "protocol", false,
                        "snapshot restore was not admitted"));
    deliver(envelope, completion, std::move(outcome));
    return;
  }
  const std::int64_t now = scheduler->now_ms();
  const std::uint64_t elapsed =
      now >= submitted_ms ? static_cast<std::uint64_t>(now - submitted_ms) : 0;
  if (elapsed >= envelope.effective_timeout_ms()) {
    ControlOutcome outcome = ControlOutcome::failure(
        envelope, error(ControlErrorCode::OperationTimeout, "protocol", true,
                        "control operation exceeded its timeout",
                        nlohmann::json{{"target", envelope.target},
                                       {"method", envelope.method}}));
    deliver(envelope, completion, std::move(outcome));
    return;
  }
  const GrantId required =
      restoring ? GrantId::LifecycleControl : GrantId::DataExport;
  if (envelope.session_id && *envelope.session_id != "internal") {
    const AuthorizationResult authorization =
        sessions == nullptr
            ? AuthorizationResult::SessionNotActive
            : sessions->authorize(*envelope.session_id,
                                  envelope.capability_token
                                      ? std::optional<std::string_view>(
                                            *envelope.capability_token)
                                      : std::nullopt,
                                  required, envelope.target);
    const bool allowed =
        authorization == AuthorizationResult::Granted ||
        (one_shot && one_shot->matches(required, envelope.target) &&
         (authorization == AuthorizationResult::Denied ||
          authorization == AuthorizationResult::OutOfScope));
    if (!allowed) {
      audit_capability(audit, sessions, envelope, required, authorization);
      ControlOutcome outcome = ControlOutcome::failure(
          envelope,
          error(authorization == AuthorizationResult::SessionNotActive
                    ? ControlErrorCode::SessionNotActive
                    : ControlErrorCode::CapabilityDenied,
                "capability",
                authorization == AuthorizationResult::TokenExpired,
                restoring ? "control session cannot restore this target"
                          : "control session cannot capture this target",
                nlohmann::json{{"target", envelope.target},
                               {"authorization", to_string(authorization)}}));
      deliver(envelope, completion, std::move(outcome));
      return;
    }
  }

  SnapshotOperation operation;
  operation.envelope = envelope;
  operation.completion = std::move(completion);
  operation.correlation_id = envelope.trace_id;
  operation.cancellation_token = envelope.cancellation_token;
  operation.snapshot_address = arguments.snapshot_address;
  bool conflict = false;
  {
    std::lock_guard<std::mutex> lock(mutex);
    conflict =
        snapshot_operations.count(envelope.trace_id) != 0 ||
        (envelope.cancellation_token &&
         (snapshots_by_cancellation.count(*envelope.cancellation_token) != 0 ||
          exports_by_cancellation.count(*envelope.cancellation_token) != 0 ||
          commands_by_cancellation.count(*envelope.cancellation_token) != 0 ||
          watches_by_cancellation.count(*envelope.cancellation_token) != 0));
  }
  if (conflict) {
    ControlOutcome outcome = ControlOutcome::failure(
        envelope,
        error(ControlErrorCode::ValidationFailed, "protocol", false,
              "snapshot trace or cancellation token is already active"));
    deliver_snapshot_outcome(std::move(operation), std::move(outcome));
    return;
  }
  {
    std::lock_guard<std::mutex> lock(mutex);
    snapshot_operations.emplace(envelope.trace_id, operation);
    if (envelope.cancellation_token) {
      snapshots_by_cancellation.emplace(*envelope.cancellation_token,
                                        envelope.trace_id);
    }
  }
  const std::weak_ptr<State> owner = weak_from_this();
  std::optional<SnapshotStart> start;
  try {
    const auto completed = [owner](SnapshotOperationResult terminal) mutable {
      const std::shared_ptr<State> selected = owner.lock();
      if (selected == nullptr) {
        return;
      }
      const std::string correlation = terminal.correlation_id;
      selected->snapshot_terminal(correlation, std::move(terminal));
    };
    start = restoring ? resolver->snapshot_restore(envelope.target,
                                                   *arguments.snapshot_address,
                                                   envelope.trace_id, completed)
                      : resolver->snapshot_capture(
                            envelope.target, envelope.trace_id, completed);
  } catch (const std::exception &) {
    start.reset();
  }
  const auto release = [&]() {
    bool retained = false;
    {
      std::lock_guard<std::mutex> lock(mutex);
      retained = snapshot_operations.erase(envelope.trace_id) != 0;
      if (envelope.cancellation_token) {
        snapshots_by_cancellation.erase(*envelope.cancellation_token);
      }
    }
    return retained;
  };
  if (!start) {
    if (release()) {
      ControlOutcome outcome = ControlOutcome::failure(
          envelope, error(ControlErrorCode::AddressUnresolvable, "application",
                          false, "snapshot target rejected the request",
                          nlohmann::json{{"target", envelope.target}}));
      deliver_snapshot_outcome(std::move(operation), std::move(outcome));
    }
    return;
  }
  if (start->correlation_id != envelope.trace_id) {
    if (release()) {
      ControlOutcome outcome = ControlOutcome::failure(
          envelope,
          error(ControlErrorCode::ValidationFailed, "application", false,
                "snapshot start correlation did not match its operation",
                nlohmann::json{{"target", envelope.target}}));
      deliver_snapshot_outcome(std::move(operation), std::move(outcome));
    }
    return;
  }
  if (start->terminal) {
    if (!release()) {
      return;
    }
    ControlOutcome outcome =
        start->terminal->status == "completed" && start->terminal->result
            ? ControlOutcome::success(envelope, *start->terminal->result)
            : ControlOutcome::failure(
                  envelope,
                  error(start->terminal->status == "cancelled"
                            ? ControlErrorCode::OperationCancelled
                            : ControlErrorCode::ValidationFailed,
                        "application", start->terminal->status == "failed",
                        start->terminal->diagnostic.value_or(
                            "snapshot operation failed"),
                        nlohmann::json{{"target", envelope.target}}));
    deliver_snapshot_outcome(std::move(operation), std::move(outcome));
    return;
  }
  const std::uint64_t remaining = envelope.effective_timeout_ms() - elapsed;
  const Scheduler::TimerId timer_id = scheduler->call_later(
      static_cast<std::int64_t>(remaining),
      [owner, id = start->correlation_id] {
        if (const std::shared_ptr<State> state = owner.lock()) {
          state->snapshot_timeout(id);
        }
      });
  {
    std::lock_guard<std::mutex> lock(mutex);
    const auto found = snapshot_operations.find(start->correlation_id);
    if (found == snapshot_operations.end()) {
      scheduler->cancel(timer_id);
    } else {
      found->second.timer_id = timer_id;
    }
  }
}

ControlDispatcher::ControlDispatcher(
    Queue &queue, Scheduler &scheduler,
    std::shared_ptr<ControlObjectResolver> resolver, SessionRegistry *sessions,
    ApprovalRegistry *approvals, AuditLog *audit,
    std::shared_ptr<CapabilityPolicyEngine> policy)
    : queue_(&queue),
      state_(std::make_shared<State>(
          queue, scheduler, std::move(resolver), sessions, approvals, audit,
          policy
              ? std::move(policy)
              : std::make_shared<CapabilityPolicyEngine>(
                    CapabilityPolicyEngine::Resolver{}, data::RedactionPolicy{},
                    approvals != nullptr ? approvals->remembered_policy()
                                         : nullptr))) {
  if (state_->resolver == nullptr) {
    throw std::invalid_argument("control dispatcher resolver must not be null");
  }
}

ControlDispatcher::~ControlDispatcher() { close(); }

bool ControlDispatcher::submit(ControlEnvelope envelope,
                               Completion completion) {
  if (!completion) {
    throw std::invalid_argument("control completion must not be empty");
  }
  DispatchArguments arguments = validate_arguments(envelope);
  const std::shared_ptr<State> state = state_;
  std::shared_ptr<ControlObjectResolver> selected_resolver;
  SessionRegistry *sessions = nullptr;
  ApprovalRegistry *approvals = nullptr;
  AuditLog *audit = nullptr;
  std::shared_ptr<CapabilityPolicyEngine> policy;
  {
    std::lock_guard<std::mutex> lock(state->mutex);
    if (state->closed) {
      throw std::logic_error("control dispatcher is closed");
    }
    sessions = state->sessions;
    approvals = state->approvals;
    audit = state->audit;
    policy = state->policy;
    selected_resolver = state->resolver;
  }
  if (envelope.method == "command.invoke") {
    try {
      arguments.command_admission =
          selected_resolver->command_invocation_admission(envelope.target,
                                                          envelope.arguments);
    } catch (const std::exception &failure) {
      envelope_fail(std::string("command.invoke admission rejected: ") +
                    failure.what());
    }
    if (!arguments.command_admission) {
      envelope_fail("command.invoke target is not an exposed live command");
    }
  }
  ControlEnvelope audit_envelope = envelope;
  if (arguments.command_admission) {
    audit_envelope.arguments = arguments.command_admission->redacted_arguments;
  } else if (arguments.input_redacted_arguments) {
    audit_envelope.arguments = *arguments.input_redacted_arguments;
  }
  audit_append(audit, sessions, envelope, "operation.invoke", "pending",
               envelope.to_json(), {}, approval_reference(envelope), {},
               arguments.command_admission || arguments.input_redacted_arguments
                   ? std::optional<nlohmann::json>{audit_envelope.to_json()}
                   : std::optional<nlohmann::json>{});

  auto complete_before_queue = [&](ControlOutcome outcome) {
    audit_result(audit, sessions, envelope, outcome);
    {
      std::lock_guard<std::mutex> lock(state->mutex);
      ++state->counters.accepted;
      if (outcome.ok()) {
        ++state->counters.completed;
      } else {
        ++state->counters.failed;
      }
    }
    try {
      completion(std::move(outcome));
    } catch (...) {
      std::lock_guard<std::mutex> lock(state->mutex);
      ++state->counters.completion_failures;
    }
  };
  const std::optional<std::string> external_session =
      envelope.session_id && *envelope.session_id != "internal"
          ? envelope.session_id
          : std::nullopt;
  std::optional<ConsentAdmission> consent;
  std::optional<CapabilityOverride> policy_override;
  if (external_session) {
    const auto session = sessions == nullptr
                             ? std::optional<SessionRecord>{}
                             : sessions->find_for_admission(*external_session);
    if (!session || session->state != SessionState::Active) {
      complete_before_queue(ControlOutcome::failure(
          envelope, error(ControlErrorCode::SessionNotActive, "capability",
                          true, "control session is not active",
                          nlohmann::json{{"sessionId", *external_session}})));
      return true;
    }
    const Address target_address = parse(envelope.target);
    if (envelope.method == "lifecycle.control" &&
        target_address.object_class() == "session" &&
        !target_address.chain.empty() &&
        target_address.chain.back().second == *external_session) {
      audit_capability(audit, sessions, envelope, GrantId::LifecycleControl,
                       AuthorizationResult::Denied);
      complete_before_queue(ControlOutcome::failure(
          envelope,
          error(ControlErrorCode::CapabilityDenied, "capability", false,
                "external sessions cannot lifecycle-control themselves",
                nlohmann::json{{"target", envelope.target}})));
      return true;
    }

    std::optional<GrantId> required =
        arguments.command_admission
            ? grant_id_for_capability(arguments.command_admission->capability)
            : catalog_grant_for_operation(envelope);
    std::string resource = envelope.target;
    if (arguments.command_admission) {
      resource = arguments.command_admission->resource;
    }
    std::optional<std::string> approval_ref;
    if (envelope.method == "approval.decide") {
      const Address parsed = parse(envelope.target);
      const auto retained =
          approvals == nullptr || parsed.chain.empty()
              ? std::optional<ApprovalRecord>{}
              : approvals->find_for_admission(parsed.chain.back().second);
      if (!retained || retained->address != envelope.target) {
        complete_before_queue(ControlOutcome::failure(
            envelope, error(ControlErrorCode::AddressUnresolvable, "protocol",
                            false, "approval target is no longer retained",
                            nlohmann::json{{"target", envelope.target}})));
        return true;
      }
      approval_ref = retained->address;
      const auto requested_grant =
          grant_id_for_capability(retained->request.capability);
      if (retained->request.session_id == *external_session ||
          (requested_grant && *requested_grant == GrantId::ApprovalManage)) {
        audit_capability(audit, sessions, envelope, GrantId::ApprovalManage,
                         AuthorizationResult::Denied, approval_ref);
        complete_before_queue(ControlOutcome::failure(
            envelope,
            error(
                ControlErrorCode::CapabilityDenied, "capability", false,
                "approval authority is never self-delegating",
                nlohmann::json{{"target", envelope.target},
                               {"capability", retained->request.capability}})));
        return true;
      }
      required = GrantId::ApprovalManage;
      resource = retained->request.capability;
    }
    if (required) {
      const AuthorizationResult authorization =
          sessions == nullptr
              ? AuthorizationResult::SessionNotActive
              : sessions->authorize_for_admission(
                    *external_session,
                    envelope.capability_token ? std::optional<std::string_view>(
                                                    *envelope.capability_token)
                                              : std::nullopt,
                    *required, resource, state->scheduler->now_ms());
      CapabilityPolicyDecision decision = CapabilityPolicyDecision::denied();
      try {
        const OperationDescriptor &descriptor =
            operation_catalog().descriptor(envelope.method);
        decision = policy->evaluate(CapabilityPolicyRequest{
            *required, authorization, resource, envelope.method,
            descriptor.side_effect, envelope.target,
            arguments.command_admission
                ? arguments.command_admission->redacted_arguments
            : arguments.input_redacted_arguments
                ? *arguments.input_redacted_arguments
                : envelope.arguments,
            *external_session, session->adapter, session->identity});
      } catch (const std::exception &) {
        decision =
            CapabilityPolicyDecision::denied("capability policy failed closed");
      }
      audit_policy(audit, sessions, envelope, *required, authorization,
                   decision.verdict, approval_ref,
                   arguments.command_admission ||
                           arguments.input_redacted_arguments
                       ? std::optional<nlohmann::json>{audit_envelope.to_json()}
                       : std::optional<nlohmann::json>{});
      if (decision.verdict == CapabilityPolicyVerdict::ConsentRequired) {
        consent = ConsentAdmission{*required, std::move(resource),
                                   std::move(decision)};
      } else if (decision.verdict != CapabilityPolicyVerdict::Granted) {
        complete_before_queue(ControlOutcome::failure(
            envelope,
            error(
                authorization == AuthorizationResult::SessionNotActive
                    ? ControlErrorCode::SessionNotActive
                    : ControlErrorCode::CapabilityDenied,
                "capability",
                authorization == AuthorizationResult::TokenExpired,
                decision.reason,
                nlohmann::json{{"target", envelope.target},
                               {"authorization", to_string(authorization)}})));
        return true;
      } else if (decision.remembered_policy_id.has_value()) {
        RememberedPolicyRegistry *remembered =
            approvals != nullptr ? approvals->remembered_policy() : nullptr;
        if (remembered == nullptr) {
          complete_before_queue(ControlOutcome::failure(
              envelope,
              error(ControlErrorCode::CapabilityDenied, "capability", false,
                    "remembered policy registry is unavailable",
                    nlohmann::json{{"target", envelope.target}})));
          return true;
        }
        CapabilityOverride override;
        override.grant = *required;
        override.resource = resource;
        override.remembered_policy = remembered;
        override.remembered_policy_id = *decision.remembered_policy_id;
        override.operation = envelope.method;
        override.arguments =
            arguments.command_admission
                ? arguments.command_admission->redacted_arguments
            : arguments.input_redacted_arguments
                ? *arguments.input_redacted_arguments
                : envelope.arguments;
        policy_override = std::move(override);
      }
    }
  }

  std::uint64_t request = 0;
  std::int64_t submitted_ms = 0;
  bool closed_during_admission = false;
  {
    std::lock_guard<std::mutex> lock(state->mutex);
    if (state->closed) {
      closed_during_admission = true;
    } else {
      request = ++state->next_request;
      submitted_ms = state->scheduler->now_ms();
      state->pending.emplace(request,
                             State::Pending{envelope, std::move(completion)});
    }
  }
  if (closed_during_admission) {
    complete_before_queue(ControlOutcome::failure(
        envelope, error(ControlErrorCode::OperationCancelled, "protocol", false,
                        "control dispatcher closed during admission")));
    return true;
  }
  const std::weak_ptr<State> owner = state;
  const PostResult posted = queue_->post(
      {[owner, request, envelope, submitted_ms, arguments, consent,
        policy_override] {
         const std::shared_ptr<State> selected = owner.lock();
         if (selected == nullptr) {
           return;
         }
         Completion completion;
         std::shared_ptr<ControlObjectResolver> resolver;
         SessionRegistry *sessions = nullptr;
         ApprovalRegistry *approvals = nullptr;
         AuditLog *audit = nullptr;
         {
           std::lock_guard<std::mutex> lock(selected->mutex);
           const auto found = selected->pending.find(request);
           if (found == selected->pending.end() ||
               selected->resolver == nullptr) {
             return;
           }
           completion = std::move(found->second.completion);
           selected->pending.erase(found);
           resolver = selected->resolver;
           sessions = selected->sessions;
           approvals = selected->approvals;
           audit = selected->audit;
         }
         if (consent) {
           if (approvals == nullptr) {
             {
               std::lock_guard<std::mutex> lock(selected->mutex);
               ++selected->counters.consent_denied;
             }
             ControlOutcome outcome = ControlOutcome::failure(
                 envelope, error(ControlErrorCode::ConsentDenied, "capability",
                                 false, "approval service is unavailable",
                                 nlohmann::json{{"target", envelope.target},
                                                {"capability",
                                                 to_string(consent->grant)}}));
             selected->deliver(envelope, completion, std::move(outcome));
             return;
           }
           std::string approval_identifier;
           Completion notification = completion;
           bool parked_full = false;
           {
             std::lock_guard<std::mutex> lock(selected->mutex);
             if (selected->parked.size() >= kMaximumParkedEnvelopes) {
               parked_full = true;
             } else {
               do {
                 approval_identifier =
                     "control-" + std::to_string(++selected->next_approval);
               } while (selected->parked.count(approval_identifier) != 0 ||
                        approvals->find(approval_identifier).has_value());
               selected->parked.emplace(
                   approval_identifier,
                   State::Parked{envelope, std::move(completion), arguments,
                                 consent->grant, consent->resource});
             }
           }
           if (parked_full) {
             {
               std::lock_guard<std::mutex> lock(selected->mutex);
               ++selected->counters.consent_denied;
             }
             ControlOutcome outcome = ControlOutcome::failure(
                 envelope,
                 error(ControlErrorCode::ConsentDenied, "capability", true,
                       "parked consent-request bound is full",
                       nlohmann::json{{"target", envelope.target},
                                      {"maxParked", kMaximumParkedEnvelopes}}));
             selected->deliver(envelope, completion, std::move(outcome));
             return;
           }

           const auto session_record =
               sessions == nullptr || !envelope.session_id
                   ? std::optional<SessionRecord>{}
                   : sessions->find(*envelope.session_id);
           try {
             if (!session_record) {
               throw std::logic_error("approval requester session disappeared");
             }
             const ClientIdentity &identity = session_record->identity;
             ApprovalRequest approval;
             approval.identifier = approval_identifier;
             approval.capability = to_string(consent->grant);
             approval.operation = envelope.method;
             approval.target = envelope.target;
             approval.arguments =
                 arguments.command_admission
                     ? arguments.command_admission->redacted_arguments
                 : arguments.input_redacted_arguments
                     ? *arguments.input_redacted_arguments
                     : selected->policy->redact_arguments(envelope.arguments);
             approval.origin =
                 ApprovalOrigin{ApprovalOriginKind::External,
                                identity.name,
                                identity.version,
                                identity.transport,
                                to_string(session_record->adapter),
                                identity.origin};
             approval.risk = consent->decision.risk;
             approval.trace_id = envelope.trace_id;
             approval.consequences = consent->decision.consequences;
             approval.preview_ref = consent->decision.preview_ref;
             approval.data_leaving = consent->decision.data_leaving;
             approval.timeout_ms = consent->decision.timeout_ms;
             approval.timeout_default = consent->decision.timeout_default;
             approval.session_id = *envelope.session_id;
             approval.capability_resource = consent->resource;
             const ApprovalRecord record =
                 approvals->create(std::move(approval));
             const std::weak_ptr<State> parked_owner = selected;
             approvals->set_terminal_sink(
                 approval_identifier,
                 [parked_owner](const ApprovalRecord &terminal) {
                   if (const auto state = parked_owner.lock()) {
                     state->approval_terminal(terminal);
                   }
                 });
             {
               std::lock_guard<std::mutex> lock(selected->mutex);
               ++selected->counters.consent_required;
             }
             selected->notify(
                 notification,
                 ControlOutcome::failure(
                     envelope,
                     error(ControlErrorCode::ConsentRequired, "capability",
                           true, consent->decision.reason,
                           nlohmann::json{
                               {"approval", record.address},
                               {"capability", to_string(consent->grant)},
                               {"risk", to_string(consent->decision.risk)},
                               {"target", envelope.target}})));
           } catch (const std::exception &) {
             Completion failed_completion;
             bool still_parked = false;
             {
               std::lock_guard<std::mutex> lock(selected->mutex);
               const auto found = selected->parked.find(approval_identifier);
               if (found != selected->parked.end()) {
                 failed_completion = std::move(found->second.completion);
                 selected->parked.erase(found);
                 still_parked = true;
                 ++selected->counters.consent_denied;
               }
             }
             if (still_parked) {
               ControlOutcome outcome = ControlOutcome::failure(
                   envelope,
                   error(ControlErrorCode::ConsentDenied, "capability", true,
                         "approval request could not be created",
                         nlohmann::json{
                             {"target", envelope.target},
                             {"capability", to_string(consent->grant)}}));
               selected->deliver(envelope, failed_completion,
                                 std::move(outcome));
             }
           }
           return;
         }
         if (envelope.method == "watch") {
           selected->execute_watch(envelope, submitted_ms,
                                   std::move(completion), policy_override);
           return;
         }
         if (envelope.method == "command.invoke") {
           selected->execute_command(envelope, submitted_ms, arguments,
                                     std::move(completion), policy_override);
           return;
         }
         if (envelope.method == "model.export") {
           selected->execute_export(envelope, submitted_ms, arguments,
                                    std::move(completion), policy_override);
           return;
         }
         if (envelope.method == "snapshot.capture" ||
             envelope.method == "snapshot.restore") {
           selected->execute_snapshot(envelope, submitted_ms, arguments,
                                      std::move(completion), policy_override);
           return;
         }
         ControlOutcome outcome =
             execute(resolver, sessions, approvals, audit, *selected->scheduler,
                     envelope, submitted_ms, arguments, policy_override);
         selected->deliver(envelope, completion, std::move(outcome));
       },
       Lane::Internal, "", false, 0, false});
  if (posted == PostResult::Rejected) {
    {
      std::lock_guard<std::mutex> lock(state->mutex);
      state->pending.erase(request);
      ++state->counters.rejected;
    }
    const ControlOutcome outcome = ControlOutcome::failure(
        envelope, error(ControlErrorCode::OperationCancelled, "protocol", true,
                        "control queue rejected the admitted request"));
    audit_result(audit, sessions, envelope, outcome);
    return false;
  }
  {
    std::lock_guard<std::mutex> lock(state->mutex);
    ++state->counters.accepted;
  }
  return true;
}

bool ControlDispatcher::cancel(std::string cancellation_token) {
  if (cancellation_token.empty() ||
      cancellation_token.find('\0') != std::string::npos ||
      !text::is_valid_utf8(cancellation_token) ||
      text::decode_to_utf32(cancellation_token).size() > 256) {
    throw std::invalid_argument(
        "control cancellation token must be bounded text");
  }
  const std::shared_ptr<State> state = state_;
  std::string identifier;
  std::string command_correlation;
  std::string export_correlation;
  std::string snapshot_correlation;
  ControlEnvelope envelope;
  {
    std::lock_guard<std::mutex> lock(state->mutex);
    if (state->closed) {
      return false;
    }
    const auto found = state->watches_by_cancellation.find(cancellation_token);
    if (found == state->watches_by_cancellation.end()) {
      const auto command =
          state->commands_by_cancellation.find(cancellation_token);
      if (command != state->commands_by_cancellation.end()) {
        command_correlation = command->second;
        const auto operation =
            state->command_operations.find(command_correlation);
        if (operation == state->command_operations.end()) {
          return false;
        }
        envelope = operation->second.envelope;
      } else {
        const auto export_operation =
            state->exports_by_cancellation.find(cancellation_token);
        if (export_operation != state->exports_by_cancellation.end()) {
          export_correlation = export_operation->second;
          const auto operation =
              state->export_operations.find(export_correlation);
          if (operation == state->export_operations.end()) {
            return false;
          }
          envelope = operation->second.envelope;
        } else {
          const auto snapshot_operation =
              state->snapshots_by_cancellation.find(cancellation_token);
          if (snapshot_operation == state->snapshots_by_cancellation.end()) {
            return false;
          }
          snapshot_correlation = snapshot_operation->second;
          const auto operation =
              state->snapshot_operations.find(snapshot_correlation);
          if (operation == state->snapshot_operations.end()) {
            return false;
          }
          envelope = operation->second.envelope;
        }
      }
    } else {
      identifier = found->second;
      const auto watch = state->watches.find(identifier);
      if (watch == state->watches.end()) {
        return false;
      }
      envelope = watch->second.envelope;
    }
  }
  const std::weak_ptr<State> owner = state;
  if (!command_correlation.empty()) {
    Message message;
    message.lane = Lane::Internal;
    message.fn = [owner, cancellation_token = std::move(cancellation_token),
                  correlation = std::move(command_correlation)] {
      const std::shared_ptr<State> selected = owner.lock();
      if (selected == nullptr) {
        return;
      }
      std::optional<State::CommandOperation> operation;
      std::shared_ptr<ControlObjectResolver> resolver;
      {
        std::lock_guard<std::mutex> lock(selected->mutex);
        const auto token =
            selected->commands_by_cancellation.find(cancellation_token);
        const auto found = selected->command_operations.find(correlation);
        if (token == selected->commands_by_cancellation.end() ||
            token->second != correlation ||
            found == selected->command_operations.end()) {
          return;
        }
        operation = std::move(found->second);
        selected->command_operations.erase(found);
        selected->commands_by_cancellation.erase(token);
        resolver = selected->resolver;
        ++selected->counters.command_cancelled;
      }
      if (operation->timer_id != 0) {
        selected->scheduler->cancel(operation->timer_id);
      }
      if (resolver != nullptr) {
        resolver->command_cancel(correlation, "control operation cancelled");
      }
      ControlOutcome outcome = ControlOutcome::failure(
          operation->envelope,
          error(ControlErrorCode::OperationCancelled, "protocol", false,
                "command invocation cancelled",
                nlohmann::json{{"correlationId", correlation},
                               {"target", operation->envelope.target}}));
      selected->deliver_command_outcome(std::move(*operation),
                                        std::move(outcome));
    };
    return queue_->post(std::move(message)) != PostResult::Rejected;
  }
  if (!export_correlation.empty()) {
    Message message;
    message.lane = Lane::Internal;
    message.fn = [owner, cancellation_token = std::move(cancellation_token),
                  correlation = std::move(export_correlation)] {
      const std::shared_ptr<State> selected = owner.lock();
      if (selected == nullptr) {
        return;
      }
      std::optional<State::ExportOperation> operation;
      std::shared_ptr<ControlObjectResolver> resolver;
      {
        std::lock_guard<std::mutex> lock(selected->mutex);
        const auto token =
            selected->exports_by_cancellation.find(cancellation_token);
        const auto found = selected->export_operations.find(correlation);
        if (token == selected->exports_by_cancellation.end() ||
            token->second != correlation ||
            found == selected->export_operations.end()) {
          return;
        }
        operation = std::move(found->second);
        selected->export_operations.erase(found);
        selected->exports_by_cancellation.erase(token);
        resolver = selected->resolver;
        ++selected->counters.export_cancelled;
      }
      if (operation->timer_id != 0) {
        selected->scheduler->cancel(operation->timer_id);
      }
      if (resolver != nullptr) {
        resolver->model_export_cancel(correlation,
                                      "control operation cancelled");
      }
      ControlOutcome outcome = ControlOutcome::failure(
          operation->envelope,
          error(ControlErrorCode::OperationCancelled, "protocol", false,
                "model export cancelled",
                nlohmann::json{{"correlationId", correlation},
                               {"target", operation->envelope.target}}));
      selected->deliver_export_outcome(std::move(*operation),
                                       std::move(outcome));
    };
    return queue_->post(std::move(message)) != PostResult::Rejected;
  }
  if (!snapshot_correlation.empty()) {
    Message message;
    message.lane = Lane::Internal;
    message.fn = [owner, cancellation_token = std::move(cancellation_token),
                  correlation = std::move(snapshot_correlation)] {
      const std::shared_ptr<State> selected = owner.lock();
      if (selected == nullptr) {
        return;
      }
      std::optional<State::SnapshotOperation> operation;
      std::shared_ptr<ControlObjectResolver> resolver;
      {
        std::lock_guard<std::mutex> lock(selected->mutex);
        const auto token =
            selected->snapshots_by_cancellation.find(cancellation_token);
        const auto found = selected->snapshot_operations.find(correlation);
        if (token == selected->snapshots_by_cancellation.end() ||
            token->second != correlation ||
            found == selected->snapshot_operations.end()) {
          return;
        }
        operation = std::move(found->second);
        selected->snapshot_operations.erase(found);
        selected->snapshots_by_cancellation.erase(token);
        resolver = selected->resolver;
        ++selected->counters.snapshot_cancelled;
      }
      if (operation->timer_id != 0) {
        selected->scheduler->cancel(operation->timer_id);
      }
      if (resolver != nullptr) {
        resolver->snapshot_cancel(correlation, "control operation cancelled");
      }
      ControlOutcome outcome = ControlOutcome::failure(
          operation->envelope,
          error(ControlErrorCode::OperationCancelled, "protocol", false,
                "snapshot operation cancelled",
                nlohmann::json{{"correlationId", correlation},
                               {"target", operation->envelope.target}}));
      selected->deliver_snapshot_outcome(std::move(*operation),
                                         std::move(outcome));
    };
    return queue_->post(std::move(message)) != PostResult::Rejected;
  }
  Message message;
  message.lane = Lane::Internal;
  message.fn = [owner, cancellation_token = std::move(cancellation_token),
                identifier, envelope = std::move(envelope)] {
    const std::shared_ptr<State> selected = owner.lock();
    if (selected == nullptr) {
      return;
    }
    {
      std::lock_guard<std::mutex> lock(selected->mutex);
      const auto found =
          selected->watches_by_cancellation.find(cancellation_token);
      if (found == selected->watches_by_cancellation.end() ||
          found->second != identifier) {
        return;
      }
      ++selected->counters.watch_cancelled;
    }
    selected->end_watch(
        identifier,
        ControlOutcome::failure(
            envelope, error(ControlErrorCode::OperationCancelled, "protocol",
                            false, "watch subscription cancelled",
                            nlohmann::json{{"subscriptionId", identifier},
                                           {"target", envelope.target}})));
  };
  return queue_->post(std::move(message)) != PostResult::Rejected;
}

void ControlDispatcher::close() noexcept {
  const std::shared_ptr<State> state = state_;
  if (state == nullptr) {
    return;
  }
  std::vector<State::Pending> pending;
  std::vector<std::pair<std::string, State::Parked>> parked;
  std::vector<State::Watch> watches;
  std::vector<State::CommandOperation> command_operations;
  std::vector<State::ExportOperation> export_operations;
  std::vector<State::SnapshotOperation> snapshot_operations;
  Scheduler::TimerId watch_timer_id = 0;
  SessionRegistry *sessions = nullptr;
  ApprovalRegistry *approvals = nullptr;
  AuditLog *audit = nullptr;
  std::shared_ptr<ControlObjectResolver> resolver;
  {
    std::lock_guard<std::mutex> lock(state->mutex);
    if (state->closed) {
      return;
    }
    state->closed = true;
    pending.reserve(state->pending.size());
    for (auto &[request, entry] : state->pending) {
      (void)request;
      pending.push_back(std::move(entry));
    }
    state->pending.clear();
    parked.reserve(state->parked.size());
    for (auto &[identifier, entry] : state->parked) {
      parked.emplace_back(identifier, std::move(entry));
    }
    state->parked.clear();
    watches.reserve(state->watches.size());
    for (auto &[identifier, watch] : state->watches) {
      (void)identifier;
      watches.push_back(std::move(watch));
    }
    state->watches.clear();
    state->watches_by_cancellation.clear();
    command_operations.reserve(state->command_operations.size());
    for (auto &[correlation, operation] : state->command_operations) {
      (void)correlation;
      command_operations.push_back(std::move(operation));
    }
    state->command_operations.clear();
    state->commands_by_cancellation.clear();
    export_operations.reserve(state->export_operations.size());
    for (auto &[correlation, operation] : state->export_operations) {
      (void)correlation;
      export_operations.push_back(std::move(operation));
    }
    state->export_operations.clear();
    state->exports_by_cancellation.clear();
    snapshot_operations.reserve(state->snapshot_operations.size());
    for (auto &[correlation, operation] : state->snapshot_operations) {
      (void)correlation;
      snapshot_operations.push_back(std::move(operation));
    }
    state->snapshot_operations.clear();
    state->snapshots_by_cancellation.clear();
    watch_timer_id = state->watch_timer_id;
    state->watch_timer_id = 0;
    resolver = state->resolver;
    state->resolver.reset();
    sessions = state->sessions;
    approvals = state->approvals;
    audit = state->audit;
    state->counters.cancelled_on_close +=
        pending.size() + parked.size() + watches.size() +
        command_operations.size() + export_operations.size() +
        snapshot_operations.size();
  }
  if (watch_timer_id != 0) {
    state->scheduler->cancel(watch_timer_id);
  }
  for (State::Pending &entry : pending) {
    ControlOutcome outcome = ControlOutcome::failure(
        entry.envelope,
        error(ControlErrorCode::OperationCancelled, "protocol", false,
              "control dispatcher closed before execution"));
    try {
      audit_result(audit, sessions, entry.envelope, outcome);
    } catch (...) {
    }
    {
      std::lock_guard<std::mutex> lock(state->mutex);
      ++state->counters.failed;
    }
    try {
      entry.completion(std::move(outcome));
    } catch (...) {
      std::lock_guard<std::mutex> lock(state->mutex);
      ++state->counters.completion_failures;
    }
  }
  for (auto &[identifier, entry] : parked) {
    std::optional<std::string> approval_ref;
    if (approvals != nullptr) {
      try {
        const auto record = approvals->find(identifier);
        if (record) {
          approval_ref = record->address;
          if (!record->terminal()) {
            approvals->withdraw(identifier);
          }
        }
      } catch (...) {
      }
    }
    ControlOutcome outcome = ControlOutcome::failure(
        entry.envelope,
        error(ControlErrorCode::OperationCancelled, "protocol", false,
              "control dispatcher closed parked consent request",
              nlohmann::json{{"approval", approval_ref
                                              ? nlohmann::json(*approval_ref)
                                              : nlohmann::json(nullptr)},
                             {"target", entry.envelope.target}}));
    try {
      audit_result(audit, sessions, entry.envelope, outcome, approval_ref);
    } catch (...) {
    }
    {
      std::lock_guard<std::mutex> lock(state->mutex);
      ++state->counters.failed;
    }
    try {
      entry.completion(std::move(outcome));
    } catch (...) {
      std::lock_guard<std::mutex> lock(state->mutex);
      ++state->counters.completion_failures;
    }
  }
  for (State::Watch &watch : watches) {
    ControlOutcome outcome = ControlOutcome::failure(
        watch.envelope,
        error(ControlErrorCode::OperationCancelled, "protocol", false,
              "control dispatcher closed watch subscription",
              nlohmann::json{{"subscriptionId", watch.identifier},
                             {"target", watch.envelope.target}}));
    state->deliver(watch.envelope, watch.completion, std::move(outcome));
  }
  for (State::CommandOperation &operation : command_operations) {
    if (operation.timer_id != 0) {
      state->scheduler->cancel(operation.timer_id);
    }
    if (resolver != nullptr) {
      try {
        resolver->command_cancel(operation.correlation_id,
                                 "control dispatcher closed");
      } catch (...) {
      }
    }
    ControlOutcome outcome = ControlOutcome::failure(
        operation.envelope,
        error(ControlErrorCode::OperationCancelled, "protocol", false,
              "control dispatcher closed command invocation",
              nlohmann::json{{"correlationId", operation.correlation_id},
                             {"target", operation.envelope.target}}));
    state->deliver_command_outcome(std::move(operation), std::move(outcome));
  }
  for (State::ExportOperation &operation : export_operations) {
    if (operation.timer_id != 0) {
      state->scheduler->cancel(operation.timer_id);
    }
    if (resolver != nullptr) {
      try {
        resolver->model_export_cancel(operation.correlation_id,
                                      "control dispatcher closed");
      } catch (...) {
      }
    }
    ControlOutcome outcome = ControlOutcome::failure(
        operation.envelope,
        error(ControlErrorCode::OperationCancelled, "protocol", false,
              "control dispatcher closed model export",
              nlohmann::json{{"correlationId", operation.correlation_id},
                             {"target", operation.envelope.target}}));
    state->deliver_export_outcome(std::move(operation), std::move(outcome));
  }
  for (State::SnapshotOperation &operation : snapshot_operations) {
    if (operation.timer_id != 0) {
      state->scheduler->cancel(operation.timer_id);
    }
    if (resolver != nullptr) {
      try {
        resolver->snapshot_cancel(operation.correlation_id,
                                  "control dispatcher closed");
      } catch (...) {
      }
    }
    ControlOutcome outcome = ControlOutcome::failure(
        operation.envelope,
        error(ControlErrorCode::OperationCancelled, "protocol", false,
              "control dispatcher closed snapshot operation",
              nlohmann::json{{"correlationId", operation.correlation_id},
                             {"target", operation.envelope.target}}));
    state->deliver_snapshot_outcome(std::move(operation), std::move(outcome));
  }
  {
    std::lock_guard<std::mutex> lock(state->mutex);
    state->command_idempotency.clear();
    state->completed_command_idempotency.clear();
    state->sessions = nullptr;
    state->approvals = nullptr;
    state->audit = nullptr;
  }
}

ControlDispatcherCounters ControlDispatcher::counters() const {
  const std::shared_ptr<State> state = state_;
  std::lock_guard<std::mutex> lock(state->mutex);
  ControlDispatcherCounters result = state->counters;
  result.active_subscriptions = state->watches.size();
  result.active_parked = state->parked.size();
  result.active_command_invocations = state->command_operations.size();
  result.active_exports = state->export_operations.size();
  result.active_snapshots = state->snapshot_operations.size();
  return result;
}

} // namespace avui::control
