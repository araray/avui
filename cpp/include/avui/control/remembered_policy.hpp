// Persisted, revocable capability decisions for trusted approval flows.
#pragma once

#include <cstddef>
#include <cstdint>
#include <functional>
#include <mutex>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/control/session.hpp>
#include <avui/core/error.hpp>
#include <avui/persistence/snapshot.hpp>

namespace avui::control {

inline constexpr std::size_t kMaximumRememberedPolicyDecisions = 256;
inline constexpr std::int64_t kDefaultRememberedPolicyTtlMs = 86'400'000;
inline constexpr std::int64_t kMinimumRememberedPolicyTtlMs = 60'000;
inline constexpr std::int64_t kMaximumRememberedPolicyTtlMs = 31'536'000'000;

class RememberedPolicyError : public Error {
public:
  explicit RememberedPolicyError(std::string message)
      : Error(std::move(message), [&] {
            Error::Options options;
            options.code = "capability.unavailable";
            options.category = ErrorCategory::Capability;
            options.scope = ErrorScope::Application;
            options.remediation = "Install, declare, and authorize the required capability.";
            return options;
        }()) {}
};

struct RememberedPolicyDecision {
  std::string identifier;
  GrantId capability = GrantId::TreeRead;
  std::string scope = "scoped";
  std::string operation;
  std::string target_pattern;
  nlohmann::json argument_pattern = nlohmann::json::object();
  std::int64_t created_ms = 0;
  std::int64_t expires_ms = 0;
  std::string required_trust = "trusted";

  void validate() const;
  nlohmann::json to_json() const;
};

struct RememberedPolicyOptions {
  bool trusted = false;
  std::int64_t default_ttl_ms = kDefaultRememberedPolicyTtlMs;
  std::size_t max_entries = kMaximumRememberedPolicyDecisions;
  std::function<std::int64_t()> wall_time_ms;
  std::function<void()> change_sink;
  std::function<void(std::string)> diagnostic_sink;
  bool enabled = true;
};

// The registry is safe for concurrent admission checks. Mutations remain
// explicit and bounded; persisted records are useful only while their trust
// ceiling, expiry, capability, operation, target, and argument pattern all
// still match.
class RememberedPolicyRegistry {
public:
  explicit RememberedPolicyRegistry(RememberedPolicyOptions options = {});

  RememberedPolicyDecision remember(GrantId capability, std::string operation,
                                    std::string target_pattern,
                                    nlohmann::json argument_pattern);
  std::optional<RememberedPolicyDecision>
  match(GrantId capability, std::string_view operation, std::string_view target,
        const nlohmann::json &arguments) const;
  bool matches(std::string_view identifier, GrantId capability,
               std::string_view operation, std::string_view target,
               const nlohmann::json &arguments) const;

  bool revoke(std::string_view identifier);
  std::size_t clear();
  std::vector<RememberedPolicyDecision> active() const;
  nlohmann::json inspection() const;

  // Session profile version 3 is the current persisted carrier. Other
  // session fields are deliberately preserved by snapshot_section().
  void restore(const persistence::SnapshotSection &section);
  persistence::SnapshotSection snapshot_section(
      nlohmann::json retained_fields = nlohmann::json::object()) const;

  bool trusted() const noexcept { return options_.trusted; }
  bool enabled() const noexcept { return options_.enabled; }

private:
  std::int64_t now_ms() const;
  void diagnose(std::string message) const;
  static bool target_matches(std::string_view pattern, std::string_view target);
  static bool arguments_match(const nlohmann::json &pattern,
                              const nlohmann::json &arguments);

  RememberedPolicyOptions options_;
  mutable std::mutex mutex_;
  std::vector<RememberedPolicyDecision> records_;
};

std::optional<GrantId>
remembered_policy_grant_from_string(std::string_view value) noexcept;

} // namespace avui::control
