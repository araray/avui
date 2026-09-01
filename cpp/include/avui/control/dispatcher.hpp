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
class Clock;
class Queue;
} // namespace avui

namespace avui::control {

class ControlObjectResolver;
class SessionRegistry;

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
};

class ControlDispatcher {
public:
  using Completion = std::function<void(ControlOutcome)>;

  ControlDispatcher(Queue &queue, Clock &clock,
                    std::shared_ptr<ControlObjectResolver> resolver,
                    SessionRegistry *sessions = nullptr);
  ~ControlDispatcher();

  ControlDispatcher(const ControlDispatcher &) = delete;
  ControlDispatcher &operator=(const ControlDispatcher &) = delete;

  // Validates operation arguments synchronously, then posts exactly one
  // non-coalescible Lane::Internal callback. False means queue backpressure;
  // no completion is retained or invoked in that case.
  bool submit(ControlEnvelope envelope, Completion completion);
  void close() noexcept;
  ControlDispatcherCounters counters() const;

private:
  struct State;
  Queue *queue_ = nullptr;
  std::shared_ptr<State> state_;
};

} // namespace avui::control
