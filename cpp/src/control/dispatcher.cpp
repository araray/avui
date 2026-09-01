#include <avui/control/dispatcher.hpp>

#include <algorithm>
#include <cctype>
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
      "property", "widget",      "provider", "view",
      "backend",  "application", "protocol", "capability"};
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
};

struct CapabilityOverride {
  GrantId grant = GrantId::TreeRead;
  std::string resource;

  bool matches(GrantId candidate, std::string_view candidate_resource) const {
    return grant == candidate && resource == candidate_resource;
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
  if (envelope.method == "inspect" || envelope.method == "get" ||
      envelope.method == "watch" || envelope.method == "focus.set" ||
      envelope.method == "provider.refresh") {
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
                  std::optional<std::string> error_code = {}) {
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
  audit->append(std::move(entry));
}

void audit_capability(AuditLog *audit, SessionRegistry *sessions,
                      const ControlEnvelope &envelope, GrantId grant,
                      AuthorizationResult authorization,
                      std::optional<std::string> approval_ref = {}) {
  const std::string result =
      authorization == AuthorizationResult::Granted ? "granted" : "denied";
  audit_append(
      audit, sessions, envelope, "capability.check", result, envelope.to_json(),
      AuditCapabilityCheck{to_string(grant), result}, std::move(approval_ref),
      authorization == AuthorizationResult::Granted
          ? std::optional<std::string>{}
          : std::optional<std::string>{to_string(authorization)});
}

void audit_policy(AuditLog *audit, SessionRegistry *sessions,
                  const ControlEnvelope &envelope, GrantId grant,
                  AuthorizationResult authorization,
                  CapabilityPolicyVerdict verdict,
                  std::optional<std::string> approval_ref = {}) {
  const std::string result = to_string(verdict);
  audit_append(
      audit, sessions, envelope, "capability.check", result, envelope.to_json(),
      AuditCapabilityCheck{to_string(grant), result}, std::move(approval_ref),
      verdict == CapabilityPolicyVerdict::Granted
          ? std::optional<std::string>{}
          : std::optional<std::string>{
                verdict == CapabilityPolicyVerdict::ConsentRequired
                    ? to_string(ControlErrorCode::ConsentRequired)
                : authorization == AuthorizationResult::Granted
                    ? to_string(ControlErrorCode::CapabilityDenied)
                    : to_string(authorization)});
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
        if (scope && *scope != ApprovalScope::Once) {
          if (!requested_grant) {
            return ControlOutcome::failure(
                envelope,
                error(
                    ControlErrorCode::ValidationFailed, "capability", false,
                    "approval capability cannot issue a control grant",
                    nlohmann::json{{"capability", record.request.capability}}));
          }
          grant = CapabilityGrant{
              *requested_grant,
              *scope == ApprovalScope::Session ? "*" : record.request.target};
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
      one_shot =
          CapabilityOverride{parked_request.grant, parked_request.resource};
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

ControlDispatcher::ControlDispatcher(
    Queue &queue, Scheduler &scheduler,
    std::shared_ptr<ControlObjectResolver> resolver, SessionRegistry *sessions,
    ApprovalRegistry *approvals, AuditLog *audit,
    std::shared_ptr<CapabilityPolicyEngine> policy)
    : queue_(&queue),
      state_(std::make_shared<State>(
          queue, scheduler, std::move(resolver), sessions, approvals, audit,
          policy ? std::move(policy)
                 : std::make_shared<CapabilityPolicyEngine>())) {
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
  const DispatchArguments arguments = validate_arguments(envelope);
  const std::shared_ptr<State> state = state_;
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
  }
  audit_append(audit, sessions, envelope, "operation.invoke", "pending",
               envelope.to_json(), {}, approval_reference(envelope));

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

    std::optional<GrantId> required = catalog_grant_for_operation(envelope);
    std::string resource = envelope.target;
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
            descriptor.side_effect, envelope.target, envelope.arguments,
            *external_session, session->adapter, session->identity});
      } catch (const std::exception &) {
        decision =
            CapabilityPolicyDecision::denied("capability policy failed closed");
      }
      audit_policy(audit, sessions, envelope, *required, authorization,
                   decision.verdict, approval_ref);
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
      {[owner, request, envelope, submitted_ms, arguments, consent] {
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
                 selected->policy->redact_arguments(envelope.arguments);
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
                                   std::move(completion));
           return;
         }
         ControlOutcome outcome =
             execute(resolver, sessions, approvals, audit, *selected->scheduler,
                     envelope, submitted_ms, arguments);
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
  ControlEnvelope envelope;
  {
    std::lock_guard<std::mutex> lock(state->mutex);
    if (state->closed) {
      return false;
    }
    const auto found = state->watches_by_cancellation.find(cancellation_token);
    if (found == state->watches_by_cancellation.end()) {
      return false;
    }
    identifier = found->second;
    const auto watch = state->watches.find(identifier);
    if (watch == state->watches.end()) {
      return false;
    }
    envelope = watch->second.envelope;
  }
  const std::weak_ptr<State> owner = state;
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
  Scheduler::TimerId watch_timer_id = 0;
  SessionRegistry *sessions = nullptr;
  ApprovalRegistry *approvals = nullptr;
  AuditLog *audit = nullptr;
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
    watch_timer_id = state->watch_timer_id;
    state->watch_timer_id = 0;
    state->resolver.reset();
    sessions = state->sessions;
    approvals = state->approvals;
    audit = state->audit;
    state->sessions = nullptr;
    state->approvals = nullptr;
    state->audit = nullptr;
    state->counters.cancelled_on_close +=
        pending.size() + parked.size() + watches.size();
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
    try {
      audit_result(audit, sessions, watch.envelope, outcome);
    } catch (...) {
    }
    state->deliver(watch.envelope, watch.completion, std::move(outcome));
  }
}

ControlDispatcherCounters ControlDispatcher::counters() const {
  const std::shared_ptr<State> state = state_;
  std::lock_guard<std::mutex> lock(state->mutex);
  ControlDispatcherCounters result = state->counters;
  result.active_subscriptions = state->watches.size();
  result.active_parked = state->parked.size();
  return result;
}

} // namespace avui::control
