// Provider base + lifecycle FSM implementation — Tables 7.2/7.3
// (AVUI-DAT-002/003/005/006/007/008/017).
#include <avui/data/provider.hpp>

#include <exception>
#include <limits>
#include <utility>

#include <avui/runtime/scope.hpp>

#include "i18n_messages.hpp"

namespace avui::data {

namespace {

template <typename Integer> void saturated_increment(Integer& value) noexcept {
    if (value != std::numeric_limits<Integer>::max()) {
        ++value;
    }
}

template <typename Integer>
void saturated_add(Integer& value, Integer amount) noexcept {
    const Integer maximum = std::numeric_limits<Integer>::max();
    value = amount > maximum - value ? maximum : value + amount;
}

} // namespace

const char* to_string(ProviderState state) noexcept {
    switch (state) {
    case ProviderState::CREATED:  return "CREATED";
    case ProviderState::STARTING: return "STARTING";
    case ProviderState::READY:    return "READY";
    case ProviderState::STALE:    return "STALE";
    case ProviderState::DEGRADED: return "DEGRADED";
    case ProviderState::FAILED:   return "FAILED";
    case ProviderState::STOPPING: return "STOPPING";
    case ProviderState::STOPPED:  return "STOPPED";
    }
    return "UNKNOWN";
}

bool provider_state_from_string(std::string_view s,
                                ProviderState& out) noexcept {
    static constexpr std::pair<std::string_view, ProviderState> kNames[] = {
        {"CREATED", ProviderState::CREATED},   {"STARTING", ProviderState::STARTING},
        {"READY", ProviderState::READY},       {"STALE", ProviderState::STALE},
        {"DEGRADED", ProviderState::DEGRADED}, {"FAILED", ProviderState::FAILED},
        {"STOPPING", ProviderState::STOPPING}, {"STOPPED", ProviderState::STOPPED},
    };
    for (const auto& [name, state] : kNames) {
        if (s == name) {
            out = state;
            return true;
        }
    }
    return false;
}

const char* json_spelling(ProviderState state) noexcept {
    switch (state) {
    case ProviderState::CREATED:  return "created";
    case ProviderState::STARTING: return "starting";
    case ProviderState::READY:    return "ready";
    case ProviderState::STALE:    return "stale";
    case ProviderState::DEGRADED: return "degraded";
    case ProviderState::FAILED:   return "failed";
    case ProviderState::STOPPING: return "stopping";
    case ProviderState::STOPPED:  return "stopped";
    }
    return "unknown";
}

bool legal_provider_transition(ProviderState from, ProviderState to) noexcept {
    // Exactly the Table 7.3 matrix (AVUI-DAT-006).
    switch (from) {
    case ProviderState::CREATED:
        return to == ProviderState::STARTING || to == ProviderState::STOPPING;
    case ProviderState::STARTING:
        return to == ProviderState::READY || to == ProviderState::FAILED ||
               to == ProviderState::STOPPING;
    case ProviderState::READY:
        return to == ProviderState::STALE || to == ProviderState::DEGRADED ||
               to == ProviderState::STOPPING;
    case ProviderState::STALE:
        return to == ProviderState::READY || to == ProviderState::DEGRADED ||
               to == ProviderState::STOPPING;
    case ProviderState::DEGRADED:
        return to == ProviderState::READY || to == ProviderState::FAILED ||
               to == ProviderState::STOPPING;
    case ProviderState::FAILED:
        return to == ProviderState::DEGRADED || to == ProviderState::READY ||
               to == ProviderState::STOPPING;
    case ProviderState::STOPPING:
        return to == ProviderState::STOPPED;
    case ProviderState::STOPPED:
        return to == ProviderState::STARTING;
    }
    return false;
}

ProviderError::ProviderError(std::string current, std::string operation,
                             std::string provider_id)
    : Error(l10n::translate(
          "data.provider.invalid_state",
          {{"provider", i18n::Argument::text("'" + provider_id + "'")},
           {"operation", i18n::Argument::text(operation)},
           {"state", i18n::Argument::text(current)}}), [&] {
        Error::Options options;
        options.code = "io.provider_error";
        options.category = ErrorCategory::Io;
        options.scope = ErrorScope::Provider;
        options.retry_safe = true;
        options.remediation = "Correct the provider input or retry after recovery.";
        return options;
    }()),
      current_(std::move(current)), operation_(std::move(operation)),
      provider_id_(std::move(provider_id)) {}

PollResult PollResult::good(nlohmann::json value, bool replace) {
    PollResult r;
    r.ok = true;
    r.value = std::move(value);
    r.replace = replace;
    return r;
}

PollResult PollResult::failure(std::string error) {
    PollResult r;
    r.ok = false;
    r.error = std::move(error);
    return r;
}

ProviderRefreshResult ProviderRefreshResult::accepted(std::string message) {
    return ProviderRefreshResult{ProviderRefreshStatus::Accepted,
                                 std::move(message)};
}

ProviderRefreshResult ProviderRefreshResult::skipped(std::string message) {
    return ProviderRefreshResult{ProviderRefreshStatus::Skipped,
                                 std::move(message)};
}

ProviderRefreshResult ProviderRefreshResult::failed(std::string message) {
    return ProviderRefreshResult{ProviderRefreshStatus::Failed,
                                 std::move(message)};
}

nlohmann::json ProviderCounters::to_json() const {
    return nlohmann::json{
        {"samples", samples},
        {"dropped", dropped},
        {"malformed", malformed},
        {"failures", failures},
        {"restarts", restarts},
        {"probes", probes},
        {"polls", polls},
        {"consecutive_failures", consecutive_failures}};
}

Provider::Provider(ProviderConfig config) : config_(std::move(config)) {
    // CREATED means "configured and validated" (Table 7.2).
    const auto reject = [this](const std::string& what) {
        throw ProviderError("CREATED", "configure (" + what + ")", config_.id);
    };
    if (config_.id.empty()) {
        reject("empty provider id");
    }
    if (config_.interval_ms.has_value() && *config_.interval_ms <= 0) {
        reject("interval must be positive");
    }
    if (config_.stale_after_ms.has_value() && *config_.stale_after_ms <= 0) {
        reject("stale_after must be positive");
    }
    if (config_.jitter < 0.0 || config_.jitter > 1.0) {
        reject("jitter outside [0, 1]");
    }
    if (config_.retry.max == 0) {
        reject("retry.max must be at least 1");
    }
    if (config_.default_merge != "replace" &&
        config_.default_merge != "append" &&
        config_.default_merge != "upsert") {
        reject("default_merge must be replace, append, or upsert");
    }
}

std::uint64_t Provider::next_sequence() {
    if (sequence_ == std::numeric_limits<std::uint64_t>::max()) {
        throw ProviderError(to_string(state_),
                            "allocate sample sequence (uint64 exhausted)", id());
    }
    return ++sequence_;
}

void Provider::inject_sequence_gap(std::uint64_t count) {
    if (count > std::numeric_limits<std::uint64_t>::max() - sequence_) {
        throw ProviderError(to_string(state_),
                            "inject sequence gap (uint64 exhausted)", id());
    }
    sequence_ += count;
}

Provider::~Provider() {
    *alive_ = false; // pending timer/scope callbacks become no-ops
    cancel_timers();
}

PollResult Provider::poll() {
    throw ProviderError(to_string(state_), "poll (not a pull provider)",
                        config_.id);
}

void Provider::start(ProviderContext context) {
    if (state_ != ProviderState::CREATED && state_ != ProviderState::STOPPED) {
        throw ProviderError(to_string(state_), "start", config_.id);
    }
    ctx_ = std::move(context);
    has_context_ = true;
    flow_paused_ = false;
    if (state_ == ProviderState::STOPPED) {
        // Explicit re-start (Table 7.3): fresh acquisition cycle, restart
        // counter incremented; failure/backoff state resets below.
        saturated_increment(counters_.restarts);
        transition(ProviderState::STARTING, provider_reason::kRestart);
    } else {
        transition(ProviderState::STARTING, provider_reason::kStart);
    }

    // Scope-cancellation teardown (AVUI-DAT-003): when the provider scope
    // tears down (manager shutdown, application teardown), the provider
    // stops. Cancellation is reported distinctly from failure — the reason
    // code is "scope-cancelled", never an error digest.
    if (ctx_.scope != nullptr) {
        std::weak_ptr<bool> alive(alive_);
        ctx_.scope->on_cleanup([this, alive = std::move(alive)] {
            if (auto keep = alive.lock(); keep && *keep) {
                stop_impl(provider_reason::kScopeCancelled);
            }
        });
    }

    try {
        on_start();
    } catch (const std::exception& e) {
        // Initialization error (Table 7.3 STARTING → FAILED row).
        start_failed(e.what());
        return;
    } catch (...) {
        start_failed("unknown on_start exception");
        return;
    }
    if (state_ == ProviderState::STARTING) {
        mark_ready();
    }
    if (state_ == ProviderState::READY && config_.mode == ProviderMode::Pull &&
        !self_scheduled()) {
        schedule_initial_poll();
    }
}

void Provider::stop(std::string reason) {
    stop_impl(reason);
}

ProviderRefreshResult Provider::request_refresh() {
    if (!supports_manual_refresh()) {
        return ProviderRefreshResult::failed(l10n::translate(
            "data.provider.not_manually_refreshable",
            {{"provider", i18n::Argument::text("'" + id() + "'")}}));
    }
    if (flow_paused_) {
        return ProviderRefreshResult::skipped(l10n::translate(
            "data.provider.flow_controlled",
            {{"provider", i18n::Argument::text("'" + id() + "'")}}));
    }
    if (state_ != ProviderState::READY && state_ != ProviderState::STALE &&
        state_ != ProviderState::DEGRADED && state_ != ProviderState::FAILED) {
        return ProviderRefreshResult::failed(l10n::translate(
            "data.provider.refresh.invalid_state",
            {{"provider", i18n::Argument::text("'" + id() + "'")},
             {"state", i18n::Argument::text(to_string(state_))}}));
    }
    if (poll_timer_ != 0 && has_context_ && ctx_.scheduler != nullptr) {
        ctx_.scheduler->cancel(poll_timer_);
        poll_timer_ = 0;
    }
    return execute_poll();
}

bool Provider::pause_flow() {
    if (!supports_flow_control()) {
        return false;
    }
    if (flow_paused_) {
        return true;
    }
    if (state_ == ProviderState::STOPPING || state_ == ProviderState::STOPPED) {
        return false;
    }
    flow_paused_ = true;
    if (poll_timer_ != 0 && has_context_ && ctx_.scheduler != nullptr) {
        ctx_.scheduler->cancel(poll_timer_);
        poll_timer_ = 0;
    }
    on_flow_paused();
    return true;
}

bool Provider::resume_flow() {
    if (!supports_flow_control() || !flow_paused_) {
        return false;
    }
    flow_paused_ = false;
    on_flow_resumed();
    if (config_.mode == ProviderMode::Pull && !self_scheduled() &&
        config_.interval_ms.has_value() && has_context_ &&
        state_ != ProviderState::STOPPING && state_ != ProviderState::STOPPED) {
        schedule_next_poll();
    }
    return true;
}

void Provider::stop_impl(const std::string& reason) {
    if (state_ == ProviderState::STOPPED || state_ == ProviderState::STOPPING) {
        return; // idempotent stop (AVUI-RUN-026 rule 6 analogue)
    }
    std::exception_ptr failure;
    try {
        transition(ProviderState::STOPPING, reason);
    } catch (...) {
        failure = std::current_exception();
    }
    // Table 7.3 cleanup obligations: timers cancelled, the provider scope
    // cancelled (owned tasks/subscriptions cancel with it), queue posts
    // from this provider's context rejected thereafter (manager-side).
    try {
        cancel_timers();
    } catch (...) {
        if (!failure) {
            failure = std::current_exception();
        }
    }
    if (has_context_ && ctx_.scope != nullptr) {
        try {
            ctx_.scope->cancel();
        } catch (...) {
            if (!failure) {
                failure = std::current_exception();
            }
        }
    }
    try {
        on_stop();
    } catch (...) {
        if (!failure) {
            failure = std::current_exception();
        }
    }
    flow_paused_ = false;
    try {
        transition(ProviderState::STOPPED, provider_reason::kTeardownComplete);
    } catch (...) {
        if (!failure) {
            failure = std::current_exception();
        }
    }
    has_context_ = false;
    if (failure) {
        std::rethrow_exception(failure);
    }
}

void Provider::mark_ready() {
    transition(ProviderState::READY, provider_reason::kReady);
}

void Provider::note_stale() {
    // Guard (Table 7.3): a last-good value must exist; a provider that has
    // never produced is never stale (§7.6.5 no-sample-yet rule).
    if (!last_good_.has_value()) {
        throw ProviderError(to_string(state_),
                            "go stale without a last-good value", config_.id);
    }
    transition(ProviderState::STALE, provider_reason::kStaleAfter);
}

void Provider::note_failure(std::string error_digest) {
    saturated_increment(counters_.failures);
    saturated_increment(counters_.consecutive_failures);
    // Retry/backoff bookkeeping is driven by the polling engine; here only
    // the classification transitions of Table 7.3.
    if (state_ == ProviderState::READY || state_ == ProviderState::STALE) {
        transition(ProviderState::DEGRADED,
                   provider_reason::kRecoverableFailure, error_digest);
    }
    if (state_ == ProviderState::DEGRADED &&
        counters_.consecutive_failures >= config_.retry.max) {
        transition(ProviderState::FAILED, provider_reason::kMaxFailures,
                   std::move(error_digest));
    }
}

void Provider::note_probe_entered() {
    saturated_increment(counters_.probes);
    transition(ProviderState::DEGRADED, provider_reason::kProbe);
}

void Provider::start_failed(std::string error_digest) {
    // Partial acquisitions are released by the subclass's on_stop path;
    // the scope cancellation in stop() covers the rest (Table 7.3).
    transition(ProviderState::FAILED, provider_reason::kInitError,
               std::move(error_digest));
}

void Provider::on_start() {}
void Provider::on_stop() {}
void Provider::on_flow_paused() {}
void Provider::on_flow_resumed() {}

std::int64_t Provider::now_ms() const {
    return has_context_ && ctx_.scheduler != nullptr ? ctx_.scheduler->now_ms()
                                                     : 0;
}

void Provider::transition(ProviderState to, std::string reason,
                          std::string error_digest) {
    if (!legal_provider_transition(state_, to)) {
        // AVUI-DAT-006: reject and diagnose with current state + operation.
        throw ProviderError(to_string(state_),
                            "transition to " + std::string(to_string(to)) +
                                " (reason: " + reason + ")",
                            config_.id);
    }
    ProviderStateChange change;
    change.from = state_;
    change.to = to;
    change.reason = std::move(reason);
    change.error_digest = std::move(error_digest);
    change.restart_count = counters_.restarts;
    state_ = to;
    if (has_context_ && ctx_.on_state_change) {
        ctx_.on_state_change(*this, change);
    }
}

void Provider::deliver(PollResult result) {
    // Table 7.3: queue posts from the provider's context are rejected after
    // stop — counted, never delivered, and last-good stays frozen.
    if (state_ == ProviderState::STOPPING || state_ == ProviderState::STOPPED) {
        note_dropped_post();
        return;
    }
    const bool silent = result.no_sample;
    handle_outcome(result);
    if (!silent && has_context_ && ctx_.on_deliver) {
        ctx_.on_deliver(*this, std::move(result));
    }
}

void Provider::handle_outcome(const PollResult& result) {
    saturated_add(counters_.malformed, result.malformed);
    if (result.no_sample) {
        // Successful source contact without production (tail sweep with no
        // appended bytes): recovery counts, last-good is untouched.
        counters_.consecutive_failures = 0;
        switch (state_) {
        case ProviderState::DEGRADED:
            transition(ProviderState::READY, provider_reason::kRecovery);
            break;
        case ProviderState::FAILED:
            transition(ProviderState::READY, provider_reason::kProbeSuccess);
            break;
        default:
            break;
        }
        return;
    }
    if (result.ok && !result.degraded) {
        // Good sample (Table 7.3): recovery edges and counter resets.
        counters_.consecutive_failures = 0;
        last_good_ = LastGood{result.value, now_ms()};
        switch (state_) {
        case ProviderState::STALE:
            transition(ProviderState::READY, provider_reason::kGoodSample);
            break;
        case ProviderState::DEGRADED:
            transition(ProviderState::READY, provider_reason::kRecovery);
            break;
        case ProviderState::FAILED:
            transition(ProviderState::READY, provider_reason::kProbeSuccess);
            break;
        default:
            break;
        }
        arm_stale_timer();
    } else if (result.ok && result.degraded) {
        // Partial data: distinguishable from fresh (quality degraded),
        // not a recovery and not a failure; last-good is NOT overwritten.
        if (state_ == ProviderState::READY || state_ == ProviderState::STALE) {
            transition(ProviderState::DEGRADED,
                       provider_reason::kRecoverableFailure,
                       result.error.empty() ? "partial data" : result.error);
        }
    } else {
        note_failure(result.error.empty() ? "unspecified failure"
                                          : result.error);
    }
}

void Provider::cancel_timers() {
    if (has_context_ && ctx_.scheduler != nullptr) {
        if (poll_timer_ != 0) {
            ctx_.scheduler->cancel(poll_timer_);
            poll_timer_ = 0;
        }
        if (stale_timer_ != 0) {
            ctx_.scheduler->cancel(stale_timer_);
            stale_timer_ = 0;
        }
    }
}

void Provider::schedule_initial_poll() {
    if (config_.mode != ProviderMode::Pull || flow_paused_) {
        return;
    }
    // Table 7.9: run_on_start runs once immediately at READY, independent
    // of initial_delay; a one-shot provider (no interval) polls at most
    // this once. Polling uses the runtime scheduler, never threads
    // (AVUI-DAT-002).
    const std::int64_t delay =
        config_.run_on_start ? 0 : config_.initial_delay_ms;
    std::weak_ptr<bool> alive(alive_);
    poll_timer_ = ctx_.scheduler->call_later(
        delay,
        [this, alive] {
            if (auto keep = alive.lock(); keep && *keep) {
                execute_poll();
            }
        },
        ctx_.scope);
}

void Provider::schedule_next_poll() {
    if (flow_paused_ || !config_.interval_ms.has_value() || !has_context_ ||
        ctx_.scheduler == nullptr) {
        return; // one-shot provider: completed after the first poll (§7.1.1)
    }
    // From-completion measurement by default makes load self-limiting
    // (DS:DATA-014); interval_from: start measures from the run start.
    const std::int64_t base =
        config_.interval_from_start ? last_poll_start_ms_ : now_ms();
    std::weak_ptr<bool> alive(alive_);
    poll_timer_ = ctx_.scheduler->call_at(
        base + jittered_interval_ms(),
        [this, alive] {
            if (auto keep = alive.lock(); keep && *keep) {
                execute_poll();
            }
        },
        ctx_.scope);
}

void Provider::schedule_retry_or_probe() {
    if (flow_paused_ || !has_context_ || ctx_.scheduler == nullptr) {
        return;
    }
    // After retry.max consecutive failures the provider downgrades to the
    // slow-probe interval retry.cap (AVUI-DAT-008); before that, retry with
    // exponential (base × 2ⁿ clamped at cap) or fixed backoff (Table 7.9).
    const bool probing = state_ == ProviderState::FAILED;
    const std::int64_t delay =
        probing ? config_.retry.cap_ms : backoff_delay_ms();
    std::weak_ptr<bool> alive(alive_);
    poll_timer_ = ctx_.scheduler->call_later(
        delay,
        [this, alive] {
            if (auto keep = alive.lock(); keep && *keep) {
                execute_poll();
            }
        },
        ctx_.scope);
}

ProviderRefreshResult Provider::execute_poll() {
    poll_timer_ = 0;
    if (flow_paused_) {
        return ProviderRefreshResult::skipped(l10n::translate(
            "data.provider.flow_controlled",
            {{"provider", i18n::Argument::text("'" + id() + "'")}}));
    }
    if (state_ == ProviderState::FAILED) {
        // A firing under FAILED IS the slow-probe attempt (Table 7.3:
        // FAILED → DEGRADED, "probe attempt entered").
        note_probe_entered();
    }
    if (state_ != ProviderState::READY && state_ != ProviderState::STALE &&
        state_ != ProviderState::DEGRADED) {
        return ProviderRefreshResult::failed(l10n::translate(
            "data.provider.refresh.not_refreshable",
            {{"provider", i18n::Argument::text("'" + id() + "'")}}));
    }
    saturated_increment(counters_.polls);
    last_poll_start_ms_ = now_ms();
    PollResult result;
    try {
        // Failure containment (AVUI-DAT-005): a throwing poll becomes a
        // classified failure, never a crash of the runtime path.
        result = poll();
    } catch (const std::exception& e) {
        result = PollResult::failure(e.what());
    } catch (...) {
        result = PollResult::failure("unknown poll exception");
    }
    result.duration_ms = now_ms() - last_poll_start_ms_;
    last_poll_duration_ms_ = result.duration_ms;
    const bool ok = result.ok;
    const bool degraded = result.degraded;
    const bool no_sample = result.no_sample;
    const std::string error = result.error;
    deliver(std::move(result));
    if (state_ == ProviderState::FAILED) {
        schedule_retry_or_probe(); // slow probe at retry.cap
    } else if (!ok) {
        schedule_retry_or_probe(); // backoff retry while DEGRADED
    } else {
        schedule_next_poll();
    }
    if (!ok) {
        return ProviderRefreshResult::failed(
            error.empty()
                ? l10n::translate(
                      "data.provider.poll.failed",
                      {{"provider", i18n::Argument::text("'" + id() + "'")}})
                : error);
    }
    if (degraded) {
        return ProviderRefreshResult::failed(
            error.empty()
                ? l10n::translate(
                      "data.provider.poll.degraded",
                      {{"provider", i18n::Argument::text("'" + id() + "'")}})
                : error);
    }
    return ProviderRefreshResult::accepted(l10n::translate(
        no_sample ? "data.provider.poll.no_sample"
                  : "data.provider.poll.refreshed",
        {{"provider", i18n::Argument::text("'" + id() + "'")}}));
}

void Provider::arm_stale_timer() {
    if (!config_.stale_after_ms.has_value() || !has_context_ ||
        ctx_.scheduler == nullptr) {
        return;
    }
    if (stale_timer_ != 0) {
        ctx_.scheduler->cancel(stale_timer_);
        stale_timer_ = 0;
    }
    // READY → STALE when the monotonic clock exceeds last-good + stale_after
    // (Table 7.3; AVUI-DAT-039: monotonic time only).
    if (last_good_->timestamp_ms >
        std::numeric_limits<std::int64_t>::max() -
            *config_.stale_after_ms - 1) {
        return; // no representable monotonic instant exceeds the threshold
    }
    const std::int64_t deadline =
        last_good_->timestamp_ms + *config_.stale_after_ms + 1;
    std::weak_ptr<bool> alive(alive_);
    stale_timer_ = ctx_.scheduler->call_at(
        deadline,
        [this, alive] {
            auto keep = alive.lock();
            if (!keep || !*keep) {
                return;
            }
            stale_timer_ = 0;
            if (state_ == ProviderState::READY && last_good_.has_value() &&
                now_ms() >
                    last_good_->timestamp_ms + *config_.stale_after_ms) {
                note_stale();
            }
        },
        ctx_.scope);
}

std::int64_t Provider::jittered_interval_ms() const {
    const std::int64_t interval =
        config_.interval_ms.value_or(config_.retry.base_ms);
    if (config_.jitter <= 0.0 || !ctx_.uniform) {
        return interval;
    }
    // interval × (1 + U(−j, +j)) (Table 7.9); the uniform stream is the
    // injected deterministic source under virtual time (DS:DATA-015).
    const double u = ctx_.uniform(); // U(0,1)
    const double factor = 1.0 + config_.jitter * (2.0 * u - 1.0);
    return static_cast<std::int64_t>(
        static_cast<double>(interval) * factor + 0.5);
}

std::int64_t Provider::backoff_delay_ms() const {
    const RetryConfig& r = config_.retry;
    if (r.backoff == BackoffKind::Fixed) {
        return r.base_ms;
    }
    // exponential: base × 2ⁿ clamped at cap (n = failures so far − 1).
    std::int64_t delay = r.base_ms;
    for (std::uint32_t i = 1; i < counters_.consecutive_failures; ++i) {
        if (delay > r.cap_ms / 2) {
            delay = r.cap_ms;
            break;
        }
        delay *= 2;
    }
    return delay > r.cap_ms ? r.cap_ms : delay;
}

} // namespace avui::data
