// Provider manager — file 06 §7.1.1 obligations 1/3 and the AVUI-DAT-004
// fan-out rule. The manager owns provider instances, runs exactly ONE
// acquisition per provider (duplicate acquisition requires an explicitly
// declared second provider instance, D01:DAT-022), wraps every produced
// batch in the Schema 7.1 envelope, posts it to lane 2 (provider/data) of
// the runtime queue (AVUI-DAT-001), and fans it out to every subscriber on
// drain.
//
// The manager also owns the provider.state.changed publication path
// (AVUI-DAT-007): each ProviderStateChange is wrapped in an Event stamped
// with the Application sequence domain and monotonic clock, delivered to a
// synchronous diagnostics observer (the file-13 observability seam), and
// fanned out over lane 2 to state subscribers so provider health is
// bindable like any other event source (D01:DAT-009).
//
// Providers are addressable as avui://app/{app}/provider/{id} (file 02
// §3.5) and run inside per-provider scopes (ScopeKind::Provider) of the
// scope tree (AVUI-DAT-003); stopping a provider cancels its scope, and
// tearing the scope down stops the provider.
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstdint>
#include <deque>
#include <functional>
#include <map>
#include <memory>
#include <optional>
#include <random>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <avui/data/provider.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/event.hpp>

namespace avui::data {

inline constexpr std::size_t kProviderOrderedFanoutCapacity = 1024;
inline constexpr std::size_t kProviderOrderedFanoutBatch = 128;
inline constexpr std::size_t kProviderStateFanoutCapacity = 64;
inline constexpr std::int64_t kProviderFanoutRecoveryMs = 50;

enum class SampleDisposition : std::uint8_t { Accepted, Pause };

struct ProviderManagerCounters {
    std::uint64_t sample_queue_rejected = 0;
    std::uint64_t state_queue_rejected = 0;
    std::uint64_t sample_recovered = 0;
    std::uint64_t state_recovered = 0;
    std::uint64_t ordered_dropped = 0;
    std::uint64_t state_dropped = 0;
    std::uint64_t flow_pauses = 0;
    std::uint64_t flow_resumes = 0;
    std::uint64_t flow_deferred = 0;
    std::uint64_t sample_callback_failures = 0;
    std::uint64_t state_callback_failures = 0;
    std::uint64_t state_observer_failures = 0;

    nlohmann::json to_json() const;
};

class ProviderManager {
  public:
    // The manager wires itself to the Application's runtime: queue (lane 2
    // delivery), scheduler (polling/stale/probe timers), root scope
    // (provider scopes parent here), sequence domain (events + envelopes),
    // and injected clock (VirtualClock in tests, AVUI-RUN-037).
    //
    // Lifetime note: destruction/shutdown() stops every provider, which
    // emits the final stop transitions synchronously through the state
    // observer — observer and subscription callbacks must outlive the
    // manager (the application-level diagnostics feed does).
    explicit ProviderManager(Application& app);
    ~ProviderManager() noexcept; // best-effort stop/teardown; never throws

    ProviderManager(const ProviderManager&) = delete;
    ProviderManager& operator=(const ProviderManager&) = delete;

    Application& app() { return app_; }
    Scheduler& scheduler() { return app_.scheduler(); }
    Queue& queue() { return app_.queue(); }

    // --- registration / lifecycle ownership ---

    // Registers a provider, assigns its avui:// address, and creates its
    // provider scope. Throws ProviderError on null/duplicate input, dead
    // manager ownership, or an id that cannot round-trip an address segment.
    void add(std::unique_ptr<Provider> provider);
    Provider* lookup(std::string_view id) const;
    std::string address_of(std::string_view id) const;
    // Deterministic enumeration (sorted ids).
    std::vector<std::string> provider_ids() const;
    std::size_t size() const { return providers_.size(); }
    const ProviderManagerCounters& counters() const { return counters_; }
    // Diagnostics liveness (AVUI-RUN-042): false after shutdown/close.
    bool closed() const { return !alive_; }

    // One acquisition per provider (AVUI-DAT-004): start() runs the
    // provider's acquisition exactly once per start/stop cycle regardless
    // of subscriber count; acquisitions are counted for conformance tests.
    void start(std::string_view id);
    void stop(std::string_view id,
              std::string reason = provider_reason::kStopRequest);
    // Requests an immediate acquisition through the provider's own manual-
    // refresh/overlap contract. CREATED providers are started and STOPPED
    // providers restarted first; unsupported or transitional states return
    // a structured failure instead of mutating lifecycle illegally.
    ProviderRefreshResult request_refresh(std::string_view id);
    void start_all();
    void stop_all();
    // Stop everything and tear down every provider scope (AVUI-DAT-003).
    void shutdown();

    // --- fan-out (AVUI-DAT-004) ---

    using SubscriptionId = std::uint64_t;
    // Sample subscribers receive the Schema 7.1 envelope on lane-2 drain.
    SubscriptionId subscribe(std::string_view provider_id,
                             std::function<void(const Sample&)> callback);
    // Backpressure-aware subscription used by bindings declaring
    // `pause-upstream`. The provider must advertise real flow control.
    SubscriptionId
    subscribe_flow(std::string_view provider_id,
                   std::function<SampleDisposition(const Sample&)> callback);
    // Retry the one sample retained for a paused subscription after its
    // binding queue frees capacity.
    bool resume(SubscriptionId id);
    // State subscribers receive provider.state.changed events (the
    // bindable transition stream, D01:DAT-009).
    SubscriptionId subscribe_state(std::string_view provider_id,
                                   std::function<void(const Event&)> callback);
    bool unsubscribe(SubscriptionId id);

    // Synchronous diagnostics tap for provider.state.changed (file-13
    // observability seam); invoked at emission, before the lane-2 fan-out.
    void set_state_observer(std::function<void(const Event&)> observer) {
        state_observer_ = std::move(observer);
    }

  private:
    struct Entry {
        struct SampleSubscription {
            SubscriptionId id = 0;
            std::function<SampleDisposition(const Sample&)> callback;
            std::optional<Sample> deferred;
        };
        std::unique_ptr<Provider> provider;
        Scope* scope = nullptr; // owned by the parent scope tree
        // One bounded latest-value or append-concat slot. Append batches stop
        // merging at the record-buffer bound and subsequent envelopes use
        // ordinary bounded queue admission until this slot drains.
        std::optional<Sample> pending;
        bool append_concat_sealed = false;
        std::deque<Sample> ordered_samples;
        std::deque<Event> pending_states;
        Scheduler::TimerId fanout_timer = 0;
        std::vector<SampleSubscription> sample_subs;
        std::vector<
            std::pair<SubscriptionId, std::function<void(const Event&)>>>
            state_subs;
    };

    ProviderContext make_context(Entry& entry);
    void publish_state_change(Provider& provider,
                              const ProviderStateChange& change);
    void publish_sample(Provider& provider, PollResult result);
    void post_state_fanout(std::string_view provider_id);
    void deliver_state_fanout(std::string_view provider_id, bool recovered,
                              std::uint64_t expected_sequence = 0);
    std::uint64_t enqueue_ordered_sample(Entry& entry, Sample sample);
    void post_ordered_fanout(std::string_view provider_id,
                             std::uint64_t expected_sequence);
    void deliver_ordered_fanout(std::string_view provider_id, bool recovered,
                                std::uint64_t expected_sequence = 0);
    void deliver_pending_sample(std::string_view provider_id, bool recovered);
    void post_resumed_fanout(std::string_view provider_id);
    void deliver_resumed_fanout(std::string_view provider_id);
    void arm_fanout_recovery(std::string_view provider_id);
    void maybe_cancel_fanout_recovery(Entry& entry);
    void recover_fanout(std::string_view provider_id);
    void fanout_sample(Entry& entry, const Sample& sample);
    void resume_provider_if_clear(Entry& entry);
    void discard_pending_samples(Entry& entry);
    SubscriptionId next_subscription_id();
    Entry& entry_of(const Provider& provider);
    Entry& entry_of(std::string_view id);

    Application& app_;
    EventEmitter emitter_;
    std::map<std::string, Entry> providers_; // sorted = deterministic
    SubscriptionId next_sub_id_ = 1;
    std::function<void(const Event&)> state_observer_;
    ProviderManagerCounters counters_;
    // Deterministic jitter stream (DS:DATA-015): fixed seed so virtual-time
    // tests are reproducible; shared across providers in deterministic
    // call order.
    std::mt19937_64 jitter_engine_{0xA701};
    // Liveness token for queued fan-out lambdas (M3a weak-token pattern).
    std::shared_ptr<bool> alive_ = std::make_shared<bool>(true);
    bool shutdown_ = false;
};

} // namespace avui::data
