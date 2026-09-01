// Bounded 5-lane priority runtime queue — Table 4.7, AVUI-RUN-033/034/039.
//
// Posting is thread-safe (mutex) and never blocks; draining runs on the UI
// thread. Each accepted message receives a monotonic sequence number from
// the Application's sequence domain.
#pragma once

#include <array>
#include <cstddef>
#include <cstdint>
#include <deque>
#include <functional>
#include <mutex>
#include <string>
#include <vector>

namespace avui {

// Lanes of Table 4.7, in drain-priority order.
enum class Lane : std::uint8_t {
    Lifecycle = 0, // quit, suspend/resume, shutdown, signal-derived, fatal error
    Input = 1,     // key, text, paste, pointer, resize
    Provider = 2,  // provider samples, binding updates, worker arrivals
    Timer = 3,     // timer expiries, debounce/throttle firings, animation ticks
    Internal = 4,  // invalidation notices, layout/style requests, frame scheduling
};

constexpr std::size_t kLaneCount = 5;

// Per-lane capacities of Table 4.7. Lane 0 has one reserved emergency slot
// on top of its regular capacity so terminal restoration can never be
// starved out by a full lane.
inline constexpr std::size_t lane_capacity(Lane lane) {
    switch (lane) {
    case Lane::Lifecycle: return 63; // +1 reserved emergency slot
    case Lane::Input:     return 256;
    case Lane::Provider:  return 1024;
    case Lane::Timer:     return 512;
    case Lane::Internal:  return 512;
    }
    return 0;
}

// Per-lane batch caps per drain cycle (AVUI-RUN-039); lane 0 drains fully.
inline constexpr std::size_t lane_batch_cap(Lane lane) {
    switch (lane) {
    case Lane::Lifecycle: return lane_capacity(Lane::Lifecycle) + 1;
    case Lane::Input:     return 64;
    case Lane::Provider:  return 128;
    case Lane::Timer:     return 32;
    case Lane::Internal:  return 64;
    }
    return 0;
}

// Maximum messages processed per drain cycle (AVUI-RUN-039).
constexpr std::size_t kDrainCycleBudget = 256;

struct Message {
    std::function<void()> fn;
    Lane lane;
    // Coalescing key per Table 4.7 (e.g. resize-by-target, timer id,
    // provider/binding pair). Empty means non-coalescible.
    std::string coalesce_key;
    // Lane 0 only: terminal-restoration/final-shutdown requests that the
    // reserved emergency slot always admits.
    bool emergency = false;
    // Monotonic sequence number from the Application's sequence domain,
    // assigned on acceptance.
    std::uint64_t sequence = 0;
    // Latest-value coalescing: replace the pending callback rather than
    // keeping the first one. Used for resize and scalar-state arrivals.
    bool replace_on_coalesce = false;
};

// Exposed counters of Table 4.7 (subset applicable per lane).
struct QueueCounters {
    std::uint64_t accepted = 0;
    std::uint64_t coalesced = 0;
    std::uint64_t dropped = 0;
    std::uint64_t missed = 0;              // timer lane: missed-tick coalescing
    std::uint64_t overflow_collapsed = 0;  // lane 0 only
};

// Writer-side diagnostic delivered after lifecycle overflow was recorded.
// Repeated collapses of the same intent before a drain are aggregated into
// one bounded record; `collapsed_count` preserves the exact counter delta.
struct QueueOverflowDiagnostic {
    Lane lane = Lane::Lifecycle;
    std::string collapsed_intent;
    std::uint64_t collapsed_count = 0;
};

enum class PostResult {
    Accepted,          // message queued with a fresh sequence number
    Coalesced,         // merged into a pending message sharing the key
    OverflowCollapsed, // lane 0: collapsed into the in-flight lifecycle action
    Rejected,          // backpressure / shutdown-admission rejection
};

class Queue {
public:
    // Sequencer supplies sequence numbers; the Application injects its own
    // sequence domain, standalone uses get an internal counter.
    using Sequencer = std::function<std::uint64_t()>;
    using OverflowObserver =
        std::function<void(const QueueOverflowDiagnostic&)>;
    using OverflowObserverId = std::uint64_t;

    Queue();
    explicit Queue(Sequencer sequencer);

    Queue(const Queue&) = delete;
    Queue& operator=(const Queue&) = delete;

    // Thread-safe, never blocks (AVUI-RUN-034).
    PostResult post(Message msg);

    // UI-thread drain: lane 0 fully, then lanes 1–4 in priority order with
    // per-lane batch caps, at most `budget` messages total (AVUI-RUN-039).
    // Returns the number of messages executed.
    std::size_t drain(std::size_t budget = kDrainCycleBudget);

    // Shutdown admission (§4.3.3 step 2): while engaged, posts to lanes 1–4
    // are rejected and only lane 0 is admitted.
    void set_shutdown_admission(bool engaged);
    bool shutdown_admission() const;

    // Managed application suspension keeps lifecycle requests serviceable
    // while input/provider/timer/internal callbacks remain queued and
    // bounded. Posting stays non-blocking and preserves normal coalescing.
    void set_runtime_suspended(bool suspended);
    bool runtime_suspended() const;

    QueueCounters counters(Lane lane) const;
    std::size_t depth(Lane lane) const;
    std::size_t total_depth() const;

    // Shutdown teardown: discard all queued non-lifecycle work after scopes
    // have been cancelled. This is not overflow and does not alter counters.
    std::size_t discard_non_lifecycle();

    // Timer missed-tick accounting (§4.4.4 missed-tick policy, lane 3
    // `missed` counter of Table 4.7); called by the scheduler.
    void note_missed_ticks(std::uint64_t count);

    // Overflow diagnostics are retained in a bounded side buffer and
    // delivered from drain(), never from the posting worker and never while
    // the queue mutex is held (AVUI-RUN-011/033).
    OverflowObserverId add_overflow_observer(OverflowObserver observer);
    bool remove_overflow_observer(OverflowObserverId id);

private:
    PostResult post_locked(Message msg);
    void note_lifecycle_overflow_locked(std::string intent);
    void deliver_overflow_diagnostics();
    static std::size_t lane_index(Lane lane) {
        return static_cast<std::size_t>(lane);
    }

    std::array<std::deque<Message>, kLaneCount> lanes_;
    std::array<QueueCounters, kLaneCount> counters_;
    std::vector<QueueOverflowDiagnostic> pending_overflow_diagnostics_;
    struct OverflowObserverEntry {
        OverflowObserverId id = 0;
        OverflowObserver observer;
    };
    std::vector<OverflowObserverEntry> overflow_observers_;
    Sequencer sequencer_;
    OverflowObserverId next_overflow_observer_id_ = 0;
    std::uint64_t internal_sequence_ = 0;
    bool shutdown_admission_ = false;
    bool runtime_suspended_ = false;
    mutable std::mutex mutex_;
};

} // namespace avui
