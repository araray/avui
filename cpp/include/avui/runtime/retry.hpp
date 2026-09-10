// Bounded retry with backoff, deterministic jitter, and eligibility
// (AVUI-REL-004; spec file 14 §15.1.4). One operation-scoped retry decision
// made by a failure boundary is executed here: a declared retry is explicit
// and bounded — maximum attempts, backoff, jitter, and reset condition — and
// honors the `retry_safe` flag of the structured error root (AVUI-REL-007):
// only failures flagged retry-safe are eligible, everything else escalates on
// the first failure.
//
// The engine is deliberately provider-agnostic; the data lifecycle owns
// provider pull/poll retry (AVUI-DAT-017, Table 7.9 RetryConfig) and this
// module must not grow a second provider scheduling policy.
//
// Clock injection: `RetryClock` decouples scheduling from wall time so the
// focused tests and acceptance scenarios run under a fake clock. Jitter is
// derived from a seeded splitmix64 stream (never ambient randomness) so a
// given policy produces byte-identical delay schedules in every runtime —
// the shared corpus at `tests/errors/avui_boundary_v1.json` pins the exact
// sequences for the C++ and Python realizations (AVUI-TEST-035 parity).
//
// Fatal conditions (avui::plugins::FatalCondition derivations and
// std::bad_alloc) are never caught here: containment would either re-throw
// them unchanged or allocate, so they bypass retry entirely (AVUI-REL-006).
//
// Parity contract with python/avui/runtime/retry.py: identical stable codes,
// identical closed bounds, identical backoff growth (stepped multiplication,
// never pow), identical splitmix64 jitter arithmetic.
#pragma once

#include <cstdint>
#include <functional>
#include <optional>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <avui/core/error.hpp>

namespace avui::runtime {

inline constexpr std::string_view kRetryExhaustedCode =
    "runtime.retry_exhausted";
inline constexpr std::string_view kRetryIneligibleCode =
    "runtime.retry_ineligible";

// Closed bounds (mirrored by the Python realization).
inline constexpr std::uint32_t kMaxRetryAttempts = 32;
inline constexpr std::uint32_t kMaxBackoffMs = 3'600'000;
inline constexpr double kMaxRetryMultiplier = 8.0;
inline constexpr double kMaxJitterFraction = 1.0;
inline constexpr std::uint64_t kMaxResetAfterMs = 86'400'000;
inline constexpr std::uint64_t kMaxRetrySeed = 0xFFFFFFFFFFFFFFFFULL;

inline constexpr std::string_view kRetryExhaustedRemediation =
    "Retry the operation manually or inspect the failing dependency; the "
    "automatic retry budget is spent.";
inline constexpr std::string_view kRetryIneligibleRemediation =
    "Correct the operation so it reports structured errors.";

// One splitmix64 step; returns the advanced state and the 64-bit output
// (identical 64-bit arithmetic to the Python realization).
std::pair<std::uint64_t, std::uint64_t>
splitmix64(std::uint64_t state) noexcept;

// Scheduling seam injected into the retry engine (fake-clock tests).
class RetryClock {
public:
  virtual ~RetryClock() = default;
  virtual std::uint64_t now_ms() = 0;
  virtual void sleep_ms(std::uint64_t milliseconds) = 0;
};

// Manual fake clock: records sleeps and advances only when told to.
class VirtualRetryClock final : public RetryClock {
public:
  explicit VirtualRetryClock(std::uint64_t start_ms = 0) noexcept
      : now_ms_(start_ms) {}

  std::uint64_t now_ms() override { return now_ms_; }
  void sleep_ms(std::uint64_t milliseconds) override {
    sleeps_ms_.push_back(milliseconds);
    now_ms_ += milliseconds;
  }
  void advance(std::uint64_t milliseconds) { sleep_ms(milliseconds); }
  const std::vector<std::uint64_t> &sleeps() const noexcept {
    return sleeps_ms_;
  }

private:
  std::uint64_t now_ms_;
  std::vector<std::uint64_t> sleeps_ms_;
};

// Explicit, bounded retry declaration (AVUI-REL-004).
struct RetryPolicy {
  std::uint32_t max_attempts = 3;
  std::uint32_t initial_backoff_ms = 100;
  std::uint32_t max_backoff_ms = 5'000;
  double multiplier = 2.0;
  double jitter_fraction = 0.1;
  std::uint64_t reset_after_ms = 0;
  std::uint64_t seed = 0;
};

// Backoff base (before jitter) for the `failure_index`-th failure (1-based):
// `initial` grown by `multiplier` per consecutive failure, capped at
// `max_backoff_ms`. The growth is stepped multiplication — never pow — so
// every runtime rounds identically. Requires 1 <= failure_index.
double retry_backoff_base_ms(const RetryPolicy &policy,
                             std::uint32_t failure_index);

// Jittered delay for one failure (never exceeding `max_backoff_ms` after
// jitter); returns the delay and the advanced jitter stream state.
std::pair<std::uint32_t, std::uint64_t>
retry_delay_ms(const RetryPolicy &policy, std::uint32_t failure_index,
               std::uint64_t jitter_state) noexcept;

// Consecutive-failure budget for one repeated operation. Eligibility is the
// structured `retry_safe` flag only; a successful attempt resets the
// consecutive count (reset condition), as does a failure recorded after
// `reset_after_ms` of quiet time.
class RetryBudget {
public:
  RetryBudget(const RetryPolicy &policy, RetryClock *clock = nullptr);

  const RetryPolicy &policy() const noexcept { return policy_; }
  std::uint32_t consecutive_failures() const noexcept {
    return consecutive_failures_;
  }
  bool exhausted() const noexcept {
    return consecutive_failures_ >= policy_.max_attempts;
  }

  void record_success() noexcept;
  // Record one failure; returns the 1-based failure index. The reset
  // condition applies before counting.
  std::uint32_t record_failure();
  // Next bounded, jittered delay for the pending failure.
  std::uint32_t delay_ms();

private:
  RetryPolicy policy_;
  RetryClock *clock_;
  std::uint32_t consecutive_failures_ = 0;
  std::optional<std::uint64_t> last_failure_ms_;
  std::uint64_t jitter_state_;
};

struct RetryAttempt {
  bool completed = false;
  std::optional<Error> error; // the terminal structured failure
  std::uint32_t attempts = 1;
  std::vector<std::uint32_t> schedule_ms; // jittered delays actually slept
};

// Run `operation` under the bounded retry policy. On success returns the
// completed attempt. On terminal failure returns the structured outcome:
// a retry-eligible failure that exhausts the budget yields a
// `runtime.retry_exhausted` Error carrying the attempt schedule; a
// non-eligible failure surfaces immediately as
// `runtime.retry_ineligible` (unstructured exceptions are wrapped without
// retaining arbitrary exception text). Fatal conditions propagate
// untouched (AVUI-REL-006). `eligible` may further restrict retryability;
// it can never make a retry_safe=false failure retryable.
RetryAttempt
run_with_retry(const std::function<bool()> &operation,
               const RetryPolicy &policy, RetryClock &clock,
               const std::function<bool(const Error &)> &eligible = nullptr);

} // namespace avui::runtime