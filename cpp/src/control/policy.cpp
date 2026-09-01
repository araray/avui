#include <avui/control/policy.hpp>

#include <algorithm>
#include <stdexcept>

#include <avui/core/address.hpp>
#include <avui/text/utf8.hpp>

namespace avui::control {
namespace {

void require_text(std::string_view value, std::string_view field,
                  std::size_t maximum, bool empty = false) {
  if ((!empty && value.empty()) || value.size() > maximum ||
      value.find('\0') != std::string_view::npos ||
      !text::is_valid_utf8(value)) {
    throw std::invalid_argument("capability policy " + std::string(field) +
                                " must be bounded valid text");
  }
}

template <typename Enum>
bool enum_valid(Enum value, std::initializer_list<Enum> values) {
  return std::find(values.begin(), values.end(), value) != values.end();
}

} // namespace

const char *to_string(CapabilityPolicyVerdict value) noexcept {
  switch (value) {
  case CapabilityPolicyVerdict::Granted:
    return "granted";
  case CapabilityPolicyVerdict::Denied:
    return "denied";
  case CapabilityPolicyVerdict::ConsentRequired:
    return "consent-required";
  }
  return "denied";
}

void CapabilityPolicyRequest::validate() const {
  if (!enum_valid(grant,
                  {GrantId::TreeRead, GrantId::StateRead,
                   GrantId::CommandInvoke, GrantId::PropertyWrite,
                   GrantId::InputInject, GrantId::ProviderExec, GrantId::FsRead,
                   GrantId::FsWrite, GrantId::NetAccess, GrantId::SecretReveal,
                   GrantId::DataExport, GrantId::LifecycleControl,
                   GrantId::ApprovalManage})) {
    throw std::invalid_argument("capability policy grant is invalid");
  }
  if (!enum_valid(authorization,
                  {AuthorizationResult::Granted, AuthorizationResult::Denied,
                   AuthorizationResult::SessionNotActive,
                   AuthorizationResult::TokenInvalid,
                   AuthorizationResult::TokenExpired,
                   AuthorizationResult::OutOfScope})) {
    throw std::invalid_argument("capability policy authorization is invalid");
  }
  if (!enum_valid(side_effect,
                  {SideEffectLevel::Read, SideEffectLevel::UiLocal,
                   SideEffectLevel::Mutating, SideEffectLevel::Critical})) {
    throw std::invalid_argument("capability policy side effect is invalid");
  }
  if (!enum_valid(adapter, {SessionAdapter::Mcp, SessionAdapter::Ahp,
                            SessionAdapter::Host})) {
    throw std::invalid_argument("capability policy adapter is invalid");
  }
  require_text(resource, "resource", 4'096);
  require_text(operation, "operation", 128);
  require_text(target, "target", 4'096);
  require_text(session_id, "session id", 256);
  if (!arguments.is_object() || arguments.dump().size() > 65'536) {
    throw std::invalid_argument(
        "capability policy arguments must be a bounded object");
  }
  identity.validate();
}

void CapabilityPolicyDecision::validate() const {
  if (!enum_valid(verdict, {CapabilityPolicyVerdict::Granted,
                            CapabilityPolicyVerdict::Denied,
                            CapabilityPolicyVerdict::ConsentRequired})) {
    throw std::invalid_argument("capability policy verdict is invalid");
  }
  require_text(reason, "reason", 1'024);
  if (!enum_valid(risk, {ApprovalRisk::Low, ApprovalRisk::Moderate,
                         ApprovalRisk::High})) {
    throw std::invalid_argument("capability policy risk is invalid");
  }
  require_text(consequences, "consequences", 4'096,
               verdict != CapabilityPolicyVerdict::ConsentRequired);
  require_text(preview_ref, "preview reference", 4'096, true);
  if (!preview_ref.empty()) {
    try {
      if (canonicalize(preview_ref) != preview_ref) {
        throw std::invalid_argument(
            "capability policy preview reference must be canonical");
      }
    } catch (const AddressError &) {
      throw std::invalid_argument(
          "capability policy preview reference must be canonical");
    }
  }
  if (timeout_ms < kMinimumApprovalTimeoutMs ||
      timeout_ms > kMaximumApprovalTimeoutMs) {
    throw std::invalid_argument("capability policy timeout is invalid");
  }
  if (!enum_valid(timeout_default,
                  {ApprovalVerdict::Allow, ApprovalVerdict::Deny})) {
    throw std::invalid_argument("capability policy timeout default is invalid");
  }
  if (remembered_policy_id.has_value()) {
    require_text(*remembered_policy_id, "remembered policy id", 256);
    if (verdict != CapabilityPolicyVerdict::Granted) {
      throw std::invalid_argument(
          "only a granted decision may reference remembered policy");
    }
  }
}

CapabilityPolicyDecision CapabilityPolicyDecision::granted(
    std::string reason, std::optional<std::string> remembered_policy_id) {
  CapabilityPolicyDecision result;
  result.verdict = CapabilityPolicyVerdict::Granted;
  result.reason = std::move(reason);
  result.remembered_policy_id = std::move(remembered_policy_id);
  result.validate();
  return result;
}

void ApprovalTimeoutRule::validate() const {
  if (timeout_ms < kMinimumApprovalTimeoutMs ||
      timeout_ms > kMaximumApprovalTimeoutMs) {
    throw std::invalid_argument("approval timeout rule is outside bounds");
  }
  if (!enum_valid(timeout_default,
                  {ApprovalVerdict::Allow, ApprovalVerdict::Deny})) {
    throw std::invalid_argument("approval timeout rule default is invalid");
  }
}

CapabilityPolicyDecision CapabilityPolicyDecision::denied(std::string reason) {
  CapabilityPolicyDecision result;
  result.verdict = CapabilityPolicyVerdict::Denied;
  result.reason = std::move(reason);
  result.validate();
  return result;
}

CapabilityPolicyDecision
CapabilityPolicyDecision::consent(ApprovalRisk risk, std::string consequences,
                                  std::string reason, std::string preview_ref,
                                  bool data_leaving, std::int64_t timeout_ms,
                                  ApprovalVerdict timeout_default) {
  CapabilityPolicyDecision result;
  result.verdict = CapabilityPolicyVerdict::ConsentRequired;
  result.reason = std::move(reason);
  result.risk = risk;
  result.consequences = std::move(consequences);
  result.preview_ref = std::move(preview_ref);
  result.data_leaving = data_leaving;
  result.timeout_ms = timeout_ms;
  result.timeout_default = timeout_default;
  result.validate();
  return result;
}

CapabilityPolicyEngine::CapabilityPolicyEngine(Resolver resolver,
                                               data::RedactionPolicy redaction,
                                               RememberedPolicyRegistry *remembered,
                                               ApprovalTimeoutRules timeout_rules)
    : resolver_(std::move(resolver)), redactor_(std::move(redaction)),
      remembered_(remembered), timeout_rules_(std::move(timeout_rules)) {
  for (const auto &[request_class, rule] : timeout_rules_) {
    require_text(request_class, "timeout request class", 128);
    rule.validate();
  }
}

CapabilityPolicyDecision
CapabilityPolicyEngine::evaluate(const CapabilityPolicyRequest &request) const {
  request.validate();
  if (request.authorization == AuthorizationResult::SessionNotActive ||
      request.authorization == AuthorizationResult::TokenInvalid ||
      request.authorization == AuthorizationResult::TokenExpired) {
    return CapabilityPolicyDecision::denied(to_string(request.authorization));
  }
  if (request.grant == GrantId::ApprovalManage &&
      request.authorization != AuthorizationResult::Granted) {
    return CapabilityPolicyDecision::denied(
        "approval authority cannot be obtained through self-approval");
  }
  CapabilityPolicyDecision decision =
      resolver_ ? resolver_(request)
      : request.side_effect == SideEffectLevel::Critical &&
              request.grant == GrantId::DataExport
          ? CapabilityPolicyDecision::consent(
                ApprovalRisk::High,
                "Application data will be written to the requested external "
                "destination.",
                "data export requires operator consent", request.target, true)
      : request.side_effect == SideEffectLevel::Critical
          ? CapabilityPolicyDecision::consent(
                ApprovalRisk::High,
                "The requested operation may execute code, alter lifecycle, "
                "or move application data.",
                "critical operations require operator consent")
      : request.authorization != AuthorizationResult::Granted
          ? CapabilityPolicyDecision::denied(to_string(request.authorization))
          : CapabilityPolicyDecision::granted();
  decision.validate();
  const bool remembered_eligible =
      request.side_effect == SideEffectLevel::Mutating ||
      request.side_effect == SideEffectLevel::Critical;
  if (remembered_ != nullptr && remembered_eligible &&
      request.grant != GrantId::SecretReveal &&
      request.grant != GrantId::ApprovalManage &&
      (!resolver_ ||
       decision.verdict == CapabilityPolicyVerdict::ConsentRequired)) {
    const auto remembered = remembered_->match(
        request.grant, request.operation, request.resource, request.arguments);
    if (remembered.has_value()) {
      return CapabilityPolicyDecision::granted(
          "matching remembered policy decision is active",
          remembered->identifier);
    }
  }
  if (decision.verdict == CapabilityPolicyVerdict::Granted &&
      request.authorization != AuthorizationResult::Granted) {
    return CapabilityPolicyDecision::denied(
        "policy cannot grant without live scoped authority");
  }
  if (decision.verdict == CapabilityPolicyVerdict::ConsentRequired) {
    auto selected = timeout_rules_.find(request.operation);
    if (selected == timeout_rules_.end()) {
      selected = timeout_rules_.find("default");
    }
    if (selected != timeout_rules_.end()) {
      decision.timeout_ms = selected->second.timeout_ms;
      decision.timeout_default = selected->second.timeout_default;
      decision.validate();
    }
  }
  return decision;
}

nlohmann::json CapabilityPolicyEngine::redact_arguments(
    const nlohmann::json &arguments) const {
  nlohmann::json result = arguments;
  redactor_.redact(result);
  return result;
}

} // namespace avui::control
