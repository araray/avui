// Provider abstraction + lifecycle FSM — file 06 §7.1.1/§7.1.2
// (AVUI-DAT-001…008). A Provider is a lifecycle-managed producer of typed
// values or record batches; every provider satisfies four obligations
// (§7.1.1): explicit lifecycle with bounded cleanup, queue-mediated delivery
// through lane 2 (provider/data), one acquisition with fan-out (the manager
// owns this, AVUI-DAT-004), and no widget-owned acquisition (polling uses
// the runtime scheduler, never widget-owned threads).
//
// The eight-state machine of Table 7.2 with exactly the transitions of
// Table 7.3 (AVUI-DAT-006) is implemented here once, in the base class, so
// every provider type inherits it; transitions outside Table 7.3 throw
// ProviderError carrying the current state and attempted target. Every
// transition publishes `provider.state.changed` with the provider address,
// previous/current state, a reason code, and an error digest where
// applicable (AVUI-DAT-007) — the manager turns the ProviderStateChange
// record into an Event in the Application sequence domain and fans it out
// over lane 2, so the transition stream is bindable like any other event
// source (D01:DAT-009).
//
// Self-healing (AVUI-DAT-008): FAILED is not absorbing. A pull provider that
// exhausts its retry budget downgrades to a slow probe at the retry.cap
// interval; a probe attempt enters FAILED → DEGRADED and success recovers to
// READY. Permanent give-up happens only through an explicit stop.
//
// Two rules bind the machine (Table 7.3): STALE/DEGRADED/FAILED never
// discard last-good data on their own (disposal is a model/binding
// error-policy decision, §7.6.4), and providers never paint and never
// perform backend I/O (AVUI-DAT-001).
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <avui/core/error.hpp>
#include <cstdint>
#include <functional>
#include <limits>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>

#include <nlohmann/json.hpp>

#include <avui/data/sample.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/runtime/scope.hpp>

namespace avui::data {

// --- Lifecycle FSM (Tables 7.2/7.3) ---

// The eight provider lifecycle states (Table 7.2, AVUI-DAT-006).
enum class ProviderState : std::uint8_t {
    CREATED,
    STARTING,
    READY,
    STALE,
    DEGRADED,
    FAILED,
    STOPPING,
    STOPPED,
};

// Uppercase spec spellings (Table 7.2), matching the AppState convention.
const char* to_string(ProviderState state) noexcept;
bool provider_state_from_string(std::string_view s, ProviderState& out) noexcept;
// Lowercase JSON spelling used inside event payloads.
const char* json_spelling(ProviderState state) noexcept;

// The legal-transition matrix of Table 7.3 (AVUI-DAT-006). Transitions not
// listed here MUST be rejected and diagnosed.
bool legal_provider_transition(ProviderState from, ProviderState to) noexcept;

// Reason codes of the Table 7.3 trigger column (payload `reason` field).
namespace provider_reason {
inline constexpr const char* kStart = "start";
inline constexpr const char* kRestart = "restart";
inline constexpr const char* kReady = "ready";
inline constexpr const char* kInitError = "init-error";
inline constexpr const char* kStaleAfter = "stale-after";
inline constexpr const char* kGoodSample = "good-sample";
inline constexpr const char* kRecoverableFailure = "recoverable-failure";
inline constexpr const char* kMaxFailures = "max-failures";
inline constexpr const char* kRecovery = "recovery";
inline constexpr const char* kProbe = "probe";
inline constexpr const char* kProbeSuccess = "probe-success";
inline constexpr const char* kStopRequest = "stop-request";
inline constexpr const char* kScopeCancelled = "scope-cancelled";
inline constexpr const char* kTeardownComplete = "teardown-complete";
} // namespace provider_reason

// Typed lifecycle error (AVUI-DAT-006): carries the current state and the
// attempted operation, mirroring the M0 LifecycleError shape.
class ProviderError : public Error {
  public:
    ProviderError(std::string current, std::string operation,
                  std::string provider_id);

    const std::string& current_state() const { return current_; }
    const std::string& operation() const { return operation_; }
    const std::string& provider_id() const { return provider_id_; }

  private:
    std::string current_;
    std::string operation_;
    std::string provider_id_;
};

// Acquisition mode (§7.1.1): pull providers implement poll(); push
// providers subscribe against a sink and deliver incrementally. The
// provider manager normalizes both into the same envelope stream.
enum class ProviderMode : std::uint8_t { Pull, Push };

// One poll/subscription result batch (§7.1.1): a value, a replace flag
// selecting snapshot versus append semantics, an ok flag, an optional
// structured error, and run-facts metadata.
struct PollResult {
    bool ok = true;
    nlohmann::json value;
    bool replace = true;    // snapshot (replace) vs append semantics
    bool degraded = false;  // partial data: deliverable, quality degraded
    // Acquisition ran successfully but produced nothing (e.g. a file tail
    // sweep with no appended bytes): counts as successful source contact
    // (failure recovery) but delivers no envelope.
    bool no_sample = false;
    std::string error;      // structured error digest when !ok
    // Run facts folded into envelope metadata (Table 7.5):
    std::optional<int> exit_code;
    std::optional<std::int64_t> duration_ms;
    std::uint64_t malformed = 0;
    nlohmann::json metadata = nlohmann::json::object();

    static PollResult good(nlohmann::json value, bool replace = true);
    static PollResult failure(std::string error);
};

enum class ProviderRefreshStatus : std::uint8_t {
    Accepted,
    Skipped,
    Failed,
};

// Immediate manual-refresh request result. This reports whether acquisition
// was accepted (and, for synchronous pull providers, whether it succeeded),
// skipped by an overlap policy, or rejected/failed. It is deliberately small
// so group operations can aggregate multiple bound providers without
// bypassing provider lifecycle or scheduling policy.
struct ProviderRefreshResult {
    ProviderRefreshStatus status = ProviderRefreshStatus::Failed;
    std::string message;

    static ProviderRefreshResult accepted(std::string message);
    static ProviderRefreshResult skipped(std::string message);
    static ProviderRefreshResult failed(std::string message);
};

// Retry/backoff parameters (Table 7.9; AVUI-DAT-017).
enum class BackoffKind : std::uint8_t { Exponential, Fixed };

struct RetryConfig {
    std::uint32_t max = 3;             // consecutive failures before FAILED
    BackoffKind backoff = BackoffKind::Exponential;
    std::int64_t base_ms = 1000;       // backoff seed
    std::int64_t cap_ms = 30000;       // backoff ceiling + slow-probe interval
};

// Overlap policy of Table 7.10 (AVUI-DAT-019). In M3b all acquisition is
// synchronous in-process work, so runs never overlap; the policy machinery
// (skip/queue/parallel/kill accounting) lands with the process layer in
// M3c. The declaration lives here so config is stable.
enum class OverlapPolicy : std::uint8_t { Skip, Queue, Parallel, Kill };

// Lane-2 coalescing behavior (Table 7.9 `coalesce`): latest-value for
// scalars/snapshots, append-concat for bounded record batches, or explicit
// non-coalescing for individual append records and order-sensitive streams.
enum class CoalesceMode : std::uint8_t { LatestValue, AppendConcat, None };

// Provider configuration: identity + the scheduling parameters of
// Table 7.9. All intervals are monotonic-clock milliseconds (AVUI-DAT-017;
// wall-clock scheduling is forbidden).
struct ProviderConfig {
    std::string id;
    ProviderMode mode = ProviderMode::Pull;

    std::optional<std::int64_t> interval_ms; // required for polling providers
    bool interval_from_start = false;  // interval_from: completion (default)|start
    std::int64_t initial_delay_ms = 0; // delay before the first scheduled run
    bool run_on_start = true;          // run once immediately at READY
    std::int64_t timeout_ms = 30000;   // per-run limit; enforced by the M3c
                                       // process layer, advisory in M3b
    double jitter = 0.10;              // ±10% symmetric (DS:DATA-015)
    RetryConfig retry;
    std::optional<std::int64_t> stale_after_ms; // freshness window; absent =
                                                // never auto-stales
    OverlapPolicy overlap = OverlapPolicy::Skip;
    CoalesceMode coalesce = CoalesceMode::LatestValue;
    // Kind-based merge default of Tables 7.7/7.13
    // ("replace" | "append" | "upsert");
    // consumed by the binding layer (M3d).
    std::string default_merge = "replace";
};

// Per-provider counters (Table 7.3 final-counters row; §7.5 surfaces the
// same names). Consecutive-failure count drives the retry budget.
struct ProviderCounters {
    std::uint64_t samples = 0;      // envelopes accepted to lane 2
    std::uint64_t dropped = 0;      // posts rejected/dropped (stopped, full lane)
    std::uint64_t malformed = 0;    // malformed records across runs
    std::uint64_t failures = 0;     // failed runs (total)
    std::uint64_t restarts = 0;     // explicit re-starts (STOPPED → STARTING)
    std::uint64_t probes = 0;       // slow-probe attempts under FAILED
    std::uint64_t polls = 0;        // pull-mode acquisitions executed
    std::uint32_t consecutive_failures = 0;

    nlohmann::json to_json() const;
};

// State-change record handed to the manager on every transition
// (AVUI-DAT-007); the manager wraps it in the provider.state.changed Event.
struct ProviderStateChange {
    ProviderState from;
    ProviderState to;
    std::string reason;       // reason code (provider_reason::*)
    std::string error_digest; // empty when not applicable
    std::uint64_t restart_count = 0;
};

class Provider;

// The provider-scope capabilities handed to a provider at start (§7.1.1):
// the injected clock (via the scheduler), diagnostics/cancellation through
// the scope, and the deterministic jitter stream (DS:DATA-015). Providers
// receive no other ambient authority. The two callbacks are bound by the
// provider manager; providers reach delivery and diagnostics ONLY through
// them (AVUI-DAT-001: never direct widget/model mutation).
struct ProviderContext {
    Scheduler* scheduler = nullptr; // owns the injected monotonic clock
    Queue* queue = nullptr;
    Scope* scope = nullptr;         // the provider lifecycle scope (AVUI-DAT-003)
    // Deterministic U(0,1) stream for jitter (virtual time in tests).
    std::function<double()> uniform;
    // Optional wall clock for the display-only envelope field (Table 7.5).
    std::function<std::int64_t()> wall_now;
    // Manager-bound taps:
    std::function<void(Provider&, const ProviderStateChange&)> on_state_change;
    std::function<void(Provider&, PollResult)> on_deliver;
};

// The abstract Provider. Concrete types (file 06 Table 7.7) override
// on_start()/on_stop() and either poll() (pull) or call deliver() from
// their subscription (push).
class Provider {
  public:
    // Validates the config (CREATED = "configured and validated", Table 7.2).
    // Throws ProviderError on an empty id, non-positive interval/stale_after,
    // or jitter outside [0, 1].
    explicit Provider(ProviderConfig config);
    virtual ~Provider();

    Provider(const Provider&) = delete;
    Provider& operator=(const Provider&) = delete;

    // --- identity ---
    const std::string& id() const { return config_.id; }
    // avui://app/{app}/provider/{id} (file 02 §3.5); assigned by the
    // provider manager at registration. Empty until then.
    const std::string& address() const { return address_; }
    void set_address(std::string address) { address_ = std::move(address); }

    ProviderState state() const { return state_; }
    ProviderMode mode() const { return config_.mode; }
    const ProviderConfig& config() const { return config_; }
    const ProviderCounters& counters() const { return counters_; }

    // Last-good retention (Table 7.3 rule 2): the most recent good sample
    // value and its monotonic timestamp. Never discarded by the lifecycle.
    bool has_good_sample() const { return last_good_.has_value(); }
    const nlohmann::json& last_good_value() const { return last_good_->value; }
    std::int64_t last_good_timestamp_ms() const {
        return last_good_ ? last_good_->timestamp_ms : 0;
    }
    std::optional<std::int64_t> last_poll_duration_ms() const {
        return last_poll_duration_ms_;
    }

    // Envelope sequence domain (Table 7.5): strictly monotonic per provider
    // instance; assigned by the manager when wrapping a sample.
    std::uint64_t next_sequence();

    // Manager-facing accounting hooks (Table 7.3 final counters).
    void note_sample_posted() {
        if (counters_.samples != std::numeric_limits<std::uint64_t>::max()) {
            ++counters_.samples;
        }
    }
    void note_dropped_post() {
        if (counters_.dropped != std::numeric_limits<std::uint64_t>::max()) {
            ++counters_.dropped;
        }
    }

    // --- lifecycle (driven by the provider manager) ---

    // CREATED → STARTING → (READY | FAILED); from STOPPED this is the
    // explicit re-start of Table 7.3 (restart counter incremented, fresh
    // acquisition cycle). Throws ProviderError from any other state.
    void start(ProviderContext context);
    // any non-terminal → STOPPING → STOPPED: timers cancelled, the provider
    // scope cancelled, resources released. Idempotent on STOPPED.
    void stop(std::string reason = provider_reason::kStopRequest);

    // Manual refresh is available for ordinary pull providers. Specialized
    // async providers override these methods so their existing overlap
    // machinery remains the single source of policy and accounting.
    virtual bool supports_manual_refresh() const {
        return config_.mode == ProviderMode::Pull && !self_scheduled();
    }
    virtual ProviderRefreshResult request_refresh();

    // Cooperative acquisition backpressure used by binding
    // `pause-upstream`. Scheduler-driven pull providers support it in the
    // base; self-scheduled/push providers opt in only when their concrete
    // acquisition loop can stop without losing data.
    virtual bool supports_flow_control() const {
        return config_.mode == ProviderMode::Pull && !self_scheduled();
    }
    bool flow_paused() const { return flow_paused_; }
    bool pause_flow();
    bool resume_flow();

    // --- pull acquisition surface (§7.1.1) ---
    // Pull providers override; the base throws (not a pull provider).
    virtual PollResult poll();

    // --- FSM operations (manager/subclass surface; every one emits
    // provider.state.changed, AVUI-DAT-007) ---

    bool can_transition(ProviderState to) const {
        return legal_provider_transition(state_, to);
    }
    // STARTING → READY.
    void mark_ready();
    // READY → STALE. Guard (Table 7.3): a last-good value must exist.
    void note_stale();
    // Recoverable failure: READY|STALE → DEGRADED; at `retry.max`
    // consecutive failures DEGRADED → FAILED and the slow-probe schedule
    // replaces retry/backoff (AVUI-DAT-008).
    void note_failure(std::string error_digest);
    // FAILED → DEGRADED: a slow-probe attempt has been entered.
    void note_probe_entered();

  protected:
    // Push-mode delivery: normalizes the batch through the same lifecycle /
    // envelope path pull providers use (AVUI-DAT-011: the `test` provider
    // shares this path). Applies FSM bookkeeping, then forwards to the
    // manager's lane-2 publish.
    void deliver(PollResult result);
    // Sequence-gap injection for the `test` provider's fault-injection
    // script (AVUI-DAT-011); §7.5.3 gap detection consumes it downstream.
    void inject_sequence_gap(std::uint64_t n);

    // Subclass resource hooks. on_start runs in STARTING and MUST either
    // call mark_ready() (or simply return — the base then marks READY) or
    // report initialization failure via start_failed(); a thrown exception
    // is classified as an initialization error (STARTING → FAILED).
    virtual void on_start();
    virtual void on_stop();
    virtual void on_flow_paused();
    virtual void on_flow_resumed();
    void start_failed(std::string error_digest); // STARTING → FAILED

    // True for providers that drive their own scheduler registration
    // (timer ticks, scripted steps, tail sweeps): the base polling engine
    // stays out of the way even when the declared mode is Pull.
    virtual bool self_scheduled() const { return false; }

    // Subclass constructors adjust their Table 7.7 row's declared mode,
    // merge default, and coalescing here (post-validation adjustments).
    ProviderConfig& mutable_config() { return config_; }

    // Valid between start() and the end of stop(); nullptr otherwise.
    const ProviderContext* ctx() const {
        return has_context_ ? &ctx_ : nullptr;
    }
    std::int64_t now_ms() const;
    void note_poll_started() {
        if (counters_.polls != std::numeric_limits<std::uint64_t>::max()) {
            ++counters_.polls;
        }
    }
    // Scheduler access for subclasses (e.g. the timer provider's ticks);
    // timers registered here are the provider's to cancel in on_stop().
    Scheduler& scheduler() { return *ctx_.scheduler; }
    Scope* lifecycle_scope() const { return ctx_.scope; }
    // Liveness token for subclass timer/subscription lambdas (the M3a
    // weak-token pattern): callbacks must no-op when this locks empty or
    // the flag is cleared.
    std::weak_ptr<bool> alive_token() const { return alive_; }

    // Access to the base's poll timer slot for async engines (M3c): the
    // command providers schedule their own run timers through the same slot
    // so stop()/cancel_timers() cover them.
    Scheduler::TimerId& poll_timer_slot() { return poll_timer_; }

    // FSM transition primitive: validates against Table 7.3, updates state,
    // publishes the change. Throws ProviderError on an illegal edge.
    void transition(ProviderState to, std::string reason,
                    std::string error_digest = "");

    // Scheduling helpers shared with the async acquisition engines (M3c
    // command providers re-implement the polling loop around off-thread
    // execution; the math is identical): jittered interval
    // (interval × (1 + U(−j, +j)), DS:DATA-015) and retry backoff
    // (exponential base × 2ⁿ clamped at cap, or fixed; Table 7.9).
    std::int64_t jittered_interval_ms() const;
    std::int64_t backoff_delay_ms() const;

  private:
    // Polling engine (Table 7.9; pull mode only): run_on_start /
    // initial_delay, from-completion interval with jitter, retry backoff,
    // FAILED slow probe, stale_after evaluation — all on the scheduler.
    void schedule_initial_poll();
    void schedule_next_poll();
    void schedule_retry_or_probe();
    ProviderRefreshResult execute_poll();
    void arm_stale_timer();
    // Shared outcome bookkeeping for pull polls and push deliveries.
    void handle_outcome(const PollResult& result);
    void cancel_timers();
    void stop_impl(const std::string& reason);

    ProviderConfig config_;
    std::string address_;
    ProviderState state_ = ProviderState::CREATED;
    ProviderCounters counters_;
    std::uint64_t sequence_ = 0;

    struct LastGood {
        nlohmann::json value;
        std::int64_t timestamp_ms = 0;
    };
    std::optional<LastGood> last_good_;

    ProviderContext ctx_{};
    bool has_context_ = false;
    std::int64_t last_poll_start_ms_ = 0;
    // Duration of the most recent completed poll (diagnostics feed of
    // AVUI-OBS-009); nullopt before the first completed poll.
    std::optional<std::int64_t> last_poll_duration_ms_;

    Scheduler::TimerId poll_timer_ = 0;   // next scheduled poll/retry/probe
    Scheduler::TimerId stale_timer_ = 0;  // stale_after evaluation
    bool flow_paused_ = false;
    // Liveness token for scope-teardown and timer callbacks (the M3a
    // weak-token pattern): callbacks no-op after the provider is gone.
    std::shared_ptr<bool> alive_ = std::make_shared<bool>(true);
};

} // namespace avui::data
