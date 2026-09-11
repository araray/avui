// Bounded retry engine — implementation. See avui/runtime/retry.hpp for the
// contract (AVUI-REL-004; spec file 14 §15.1.4).
#include <avui/runtime/retry.hpp>

#include <cmath>
#include <stdexcept>
#include <utility>

#include <avui/observability/fields.hpp>
#include <avui/plugins/plugin_boundary.hpp>
#include <avui/text/sanitize.hpp>

namespace avui::runtime {

namespace {

std::string bounded_single_line(std::string_view raw, std::size_t maximum) {
  std::string sanitized = text::sanitize(raw);
  if (sanitized.empty()) {
    return {};
  }
  return observability::truncate_utf8(sanitized, maximum);
}

Error exhausted_error(const Error *original_error, std::uint32_t attempts,
                      const RetryPolicy &policy,
                      const std::vector<std::uint32_t> &schedule_ms) {
  Error::Options exhausted;
  exhausted.code = std::string(kRetryExhaustedCode);
  exhausted.scope = ErrorScope::Property;
  exhausted.retry_safe = true;
  exhausted.remediation = std::string(kRetryExhaustedRemediation);
  if (original_error != nullptr) {
    exhausted.trace_id = original_error->trace_id();
  }
  exhausted.context = {
      {"attempts", static_cast<std::uint64_t>(attempts)},
      {"max_attempts", static_cast<std::uint64_t>(policy.max_attempts)},
      {"seed", policy.seed},
  };
  for (const std::uint32_t delay : schedule_ms) {
    exhausted.context["schedule_ms"].push_back(
        static_cast<std::uint64_t>(delay));
  }
  return Error("operation failed after the bounded retry budget was spent",
               exhausted);
}

Error wrap_ineligible(const std::exception &error) {
  const std::string classification =
      bounded_single_line(typeid(error).name(), Error::kMaxCauseTypeBytes);
  const std::string cause_message =
      bounded_single_line(error.what(), Error::kMaxCauseMessageBytes);
  Error::Options options;
  options.code = std::string(kRetryIneligibleCode);
  options.scope = ErrorScope::Property;
  options.retry_safe = false;
  options.remediation = std::string(kRetryIneligibleRemediation);
  options.context = {
      {"classification", classification.empty()
                             ? std::string(plugins::kClassificationUnknown)
                             : classification},
  };
  if (!cause_message.empty()) {
    options.causes.push_back({classification, cause_message});
  }
  return Error("operation failed with an unstructured exception; not "
               "eligible for retry",
               options);
}

} // namespace

std::pair<std::uint64_t, std::uint64_t>
splitmix64(std::uint64_t state) noexcept {
  constexpr std::uint64_t kGolden = 0x9E3779B97F4A7C15ULL;
  state += kGolden;
  std::uint64_t z = state;
  z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ULL;
  z = (z ^ (z >> 27)) * 0x94D049BB133111EBULL;
  return {state, z ^ (z >> 31)};
}

double retry_backoff_base_ms(const RetryPolicy &policy,
                             std::uint32_t failure_index) {
  if (failure_index < 1) {
    throw std::invalid_argument("retry backoff: failure index starts at 1");
  }
  double base = static_cast<double>(policy.initial_backoff_ms);
  const double cap = static_cast<double>(policy.max_backoff_ms);
  for (std::uint32_t step = 1; step < failure_index; ++step) {
    base = base * policy.multiplier;
    if (base >= cap) {
      return cap;
    }
  }
  return base < cap ? base : cap;
}

std::pair<std::uint32_t, std::uint64_t>
retry_delay_ms(const RetryPolicy &policy, std::uint32_t failure_index,
               std::uint64_t jitter_state) noexcept {
  double base = 0.0;
  try {
    base = retry_backoff_base_ms(policy, failure_index);
  } catch (...) {
    base = 0.0; // unreachable for validated indices
  }
  std::uint64_t advanced = jitter_state;
  double delay = base;
  if (policy.jitter_fraction > 0.0 && base > 0.0) {
    const auto [next_state, unit_raw] = splitmix64(jitter_state);
    advanced = next_state;
    const double unit = static_cast<double>(unit_raw) / 18446744073709551616.0;
    delay = base * (1.0 + policy.jitter_fraction * unit);
  }
  const double rounded = std::floor(delay + 0.5);
  const double capped = rounded < static_cast<double>(policy.max_backoff_ms)
                            ? rounded
                            : static_cast<double>(policy.max_backoff_ms);
  if (capped <= 0.0) {
    return {0, advanced};
  }
  if (capped >= static_cast<double>(policy.max_backoff_ms)) {
    return {policy.max_backoff_ms, advanced};
  }
  return {static_cast<std::uint32_t>(capped), advanced};
}

RetryBudget::RetryBudget(const RetryPolicy &policy, RetryClock *clock)
    : policy_(policy), clock_(clock), jitter_state_(policy.seed) {
  if (policy_.max_attempts < 1 || policy_.max_attempts > kMaxRetryAttempts) {
    throw std::invalid_argument(
        "retry policy: max_attempts must be within the closed bound");
  }
  if (policy_.initial_backoff_ms > kMaxBackoffMs ||
      policy_.max_backoff_ms > kMaxBackoffMs ||
      policy_.initial_backoff_ms > policy_.max_backoff_ms) {
    throw std::invalid_argument("retry policy: backoff bounds violated");
  }
  if (!(policy_.multiplier >= 1.0) ||
      !(policy_.multiplier <= kMaxRetryMultiplier) ||
      !(policy_.jitter_fraction >= 0.0) ||
      !(policy_.jitter_fraction <= kMaxJitterFraction) ||
      std::isnan(policy_.multiplier) || std::isnan(policy_.jitter_fraction)) {
    throw std::invalid_argument(
        "retry policy: multiplier/jitter must be within the closed bound");
  }
  if (policy_.reset_after_ms > kMaxResetAfterMs) {
    throw std::invalid_argument(
        "retry policy: reset_after_ms must be within the closed bound");
  }
}

void RetryBudget::record_success() noexcept {
  consecutive_failures_ = 0;
  last_failure_ms_.reset();
}

std::uint32_t RetryBudget::record_failure() {
  if (policy_.reset_after_ms > 0 && last_failure_ms_.has_value() &&
      clock_ != nullptr &&
      clock_->now_ms() - *last_failure_ms_ >= policy_.reset_after_ms) {
    consecutive_failures_ = 0;
  }
  ++consecutive_failures_;
  if (clock_ != nullptr) {
    last_failure_ms_ = clock_->now_ms();
  }
  return consecutive_failures_;
}

std::uint32_t RetryBudget::delay_ms() {
  auto [delay, state] =
      retry_delay_ms(policy_, consecutive_failures_, jitter_state_);
  jitter_state_ = state;
  return delay;
}

RetryAttempt
run_with_retry(const std::function<bool()> &operation,
               const RetryPolicy &policy, RetryClock &clock,
               const std::function<bool(const Error &)> &eligible) {
  RetryBudget budget(policy, &clock);
  RetryAttempt outcome;
  while (true) {
    bool ok = false;
    try {
      ok = operation();
    } catch (const plugins::FatalCondition &) {
      throw; // fatal bypass (AVUI-REL-006)
    } catch (const std::bad_alloc &) {
      throw; // containment would allocate
    } catch (const Error &error) {
      const bool retryable =
          error.retry_safe() && (eligible == nullptr || eligible(error));
      const std::uint32_t next_index = budget.consecutive_failures() + 1;
      if (retryable && next_index < policy.max_attempts) {
        budget.record_failure();
        const std::uint32_t delay = budget.delay_ms();
        outcome.schedule_ms.push_back(delay);
        clock.sleep_ms(delay);
        continue;
      }
      outcome.attempts = next_index;
      if (retryable) {
        outcome.error =
            exhausted_error(&error, next_index, policy, outcome.schedule_ms);
      } else {
        // Ineligible: escalate the structured failure unchanged
        // (no text is re-rendered; the record round-trip is
        // byte-stable per the Error contract).
        outcome.error = Error::from_record(
            static_cast<std::string_view>(error.serialize()));
      }
      return outcome;
    } catch (const std::exception &error) {
      outcome.error = wrap_ineligible(error);
      outcome.attempts = budget.consecutive_failures() + 1;
      return outcome;
    }
    if (!ok) {
      // Boolean-failure form: a false return is one ordinary failure.
      const std::uint32_t failure_index = budget.record_failure();
      outcome.attempts = failure_index;
      if (budget.exhausted()) {
        outcome.error = exhausted_error(nullptr, failure_index, policy,
                                        outcome.schedule_ms);
        return outcome;
      }
      const std::uint32_t delay = budget.delay_ms();
      outcome.schedule_ms.push_back(delay);
      clock.sleep_ms(delay);
      continue;
    }
    budget.record_success();
    outcome.completed = true;
    outcome.attempts =
        static_cast<std::uint32_t>(outcome.schedule_ms.size() + 1);
    return outcome;
  }
}

} // namespace avui::runtime
