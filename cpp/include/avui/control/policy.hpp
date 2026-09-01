// Unified three-verdict capability policy for control-plane requests.
#pragma once

#include <cstdint>
#include <functional>
#include <map>
#include <optional>
#include <string>

#include <nlohmann/json.hpp>

#include <avui/control/approval.hpp>
#include <avui/control/operation_catalog.hpp>
#include <avui/control/session.hpp>
#include <avui/control/remembered_policy.hpp>
#include <avui/data/redaction.hpp>

namespace avui::control {

enum class CapabilityPolicyVerdict : std::uint8_t {
  Granted,
  Denied,
  ConsentRequired,
};

const char *to_string(CapabilityPolicyVerdict value) noexcept;

struct CapabilityPolicyRequest {
  GrantId grant = GrantId::TreeRead;
  AuthorizationResult authorization = AuthorizationResult::Denied;
  std::string resource;
  std::string operation;
  SideEffectLevel side_effect = SideEffectLevel::Read;
  std::string target;
  nlohmann::json arguments = nlohmann::json::object();
  std::string session_id;
  SessionAdapter adapter = SessionAdapter::Host;
  ClientIdentity identity;

  void validate() const;
};

struct CapabilityPolicyDecision {
  CapabilityPolicyVerdict verdict = CapabilityPolicyVerdict::Denied;
  std::string reason = "capability is not granted";
  ApprovalRisk risk = ApprovalRisk::Low;
  std::string consequences;
  std::string preview_ref;
  bool data_leaving = false;
  std::int64_t timeout_ms = kDefaultApprovalTimeoutMs;
  ApprovalVerdict timeout_default = ApprovalVerdict::Deny;
  std::optional<std::string> remembered_policy_id;

  void validate() const;

  static CapabilityPolicyDecision
  granted(std::string reason = "matching grant is active",
          std::optional<std::string> remembered_policy_id = std::nullopt);
  static CapabilityPolicyDecision
  denied(std::string reason = "capability is not granted");
  static CapabilityPolicyDecision
  consent(ApprovalRisk risk, std::string consequences,
          std::string reason = "operator consent is required",
          std::string preview_ref = {}, bool data_leaving = false,
          std::int64_t timeout_ms = kDefaultApprovalTimeoutMs,
          ApprovalVerdict timeout_default = ApprovalVerdict::Deny);
};

struct ApprovalTimeoutRule {
  std::int64_t timeout_ms = kDefaultApprovalTimeoutMs;
  ApprovalVerdict timeout_default = ApprovalVerdict::Deny;

  void validate() const;
};

using ApprovalTimeoutRules = std::map<std::string, ApprovalTimeoutRule>;

class CapabilityPolicyEngine {
public:
  using Resolver =
      std::function<CapabilityPolicyDecision(const CapabilityPolicyRequest &)>;

  explicit CapabilityPolicyEngine(Resolver resolver = {},
                                  data::RedactionPolicy redaction = {},
                                  RememberedPolicyRegistry *remembered = nullptr,
                                  ApprovalTimeoutRules timeout_rules = {});

  // Safe default: an active matching grant is granted and every other
  // authorization result is denied. A resolver may apply declared policy and
  // recorded decisions, but invalid/expired/inactive authority is always
  // denied and approval.manage can never create a self-approval loop. The
  // resolver may be called concurrently by external producer threads.
  CapabilityPolicyDecision
  evaluate(const CapabilityPolicyRequest &request) const;
  nlohmann::json redact_arguments(const nlohmann::json &arguments) const;

private:
  Resolver resolver_;
  data::Redactor redactor_;
  RememberedPolicyRegistry *remembered_ = nullptr;
  ApprovalTimeoutRules timeout_rules_;
};

} // namespace avui::control
