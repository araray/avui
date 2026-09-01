// Central-queue neutral control dispatch (AVUI-CTL-012/015).
#pragma once

#include <cstdint>
#include <functional>
#include <memory>
#include <optional>
#include <string>

#include <nlohmann/json.hpp>

#include <avui/control/envelope.hpp>

namespace avui {
class Queue;
class Scheduler;
} // namespace avui

namespace avui::control {

class ControlObjectResolver;
class SessionRegistry;
class ApprovalRegistry;
class AuditLog;
class CapabilityPolicyEngine;

struct StructuredControlError {
  ControlErrorCode code = ControlErrorCode::ValidationFailed;
  std::string category;
  bool retryable = false;
  std::string message;
  std::optional<nlohmann::json> context;

  void validate() const;
  nlohmann::json to_json() const;
};

struct ControlOutcome {
  std::string id;
  std::string trace_id;
  std::optional<nlohmann::json> result;
  std::optional<StructuredControlError> error;

  bool ok() const noexcept { return result.has_value(); }
  void validate() const;
  nlohmann::json to_json() const;

  static ControlOutcome success(const ControlEnvelope &envelope,
                                nlohmann::json result);
  static ControlOutcome failure(const ControlEnvelope &envelope,
                                StructuredControlError error);
};

struct ControlDispatcherCounters {
  std::uint64_t accepted = 0;
  std::uint64_t rejected = 0;
  std::uint64_t completed = 0;
  std::uint64_t failed = 0;
  std::uint64_t cancelled_on_close = 0;
  std::uint64_t completion_failures = 0;
  std::uint64_t active_subscriptions = 0;
  std::uint64_t watch_events = 0;
  std::uint64_t watch_events_coalesced = 0;
  std::uint64_t watch_expired = 0;
  std::uint64_t watch_cancelled = 0;
  std::uint64_t active_parked = 0;
  std::uint64_t consent_required = 0;
  std::uint64_t consent_resumed = 0;
  std::uint64_t consent_denied = 0;
  std::uint64_t consent_continuation_rejected = 0;
  std::uint64_t active_command_invocations = 0;
  std::uint64_t command_cancelled = 0;
  std::uint64_t command_timed_out = 0;
  std::uint64_t active_exports = 0;
  std::uint64_t export_cancelled = 0;
  std::uint64_t export_timed_out = 0;
  std::uint64_t active_snapshots = 0;
  std::uint64_t snapshot_cancelled = 0;
  std::uint64_t snapshot_timed_out = 0;
};

class ControlDispatcher {
public:
  using Completion = std::function<void(ControlOutcome)>;

  ControlDispatcher(Queue &queue, Scheduler &scheduler,
                    std::shared_ptr<ControlObjectResolver> resolver,
                    SessionRegistry *sessions = nullptr,
                    ApprovalRegistry *approvals = nullptr,
                    AuditLog *audit = nullptr,
                    std::shared_ptr<CapabilityPolicyEngine> policy = nullptr);
  ~ControlDispatcher();

  ControlDispatcher(const ControlDispatcher &) = delete;
  ControlDispatcher &operator=(const ControlDispatcher &) = delete;

  // Validates operation arguments synchronously, then posts one
  // non-coalescible Lane::Internal admission callback. Ordinary operations
  // complete once. A consent-gated operation first emits consent.required,
  // then retains the completion until the approval reaches a terminal state
  // and emits its final result. Watch retains the completion for its bounded
  // stream until cancel, expiry, authorization loss, target loss, or close.
  // False means queue backpressure; no completion is retained or invoked.
  bool submit(ControlEnvelope envelope, Completion completion);
  bool cancel(std::string cancellation_token);
  void close() noexcept;
  ControlDispatcherCounters counters() const;

private:
  struct State;
  Queue *queue_ = nullptr;
  std::shared_ptr<State> state_;
};

} // namespace avui::control
