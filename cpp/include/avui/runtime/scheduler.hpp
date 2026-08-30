// Monotonic time and deadline scheduling — AVUI-RUN-037/038.
//
// Scheduling uses monotonic clocks exclusively; wall-clock scheduling is
// forbidden. Tests inject deterministic virtual time via VirtualClock.
// Timers fire by posting messages to the queue's timer lane (Table 4.7,
// lane 3), so the UI thread remains the single writer.
#pragma once

#include <chrono>
#include <cstdint>
#include <functional>
#include <limits>
#include <map>
#include <memory>
#include <utility>
#include <vector>

#include <avui/runtime/queue.hpp>
#include <avui/runtime/scope.hpp>

namespace avui {

// Monotonic clock interface; now() is in monotonic milliseconds.
class Clock {
public:
    virtual ~Clock() = default;
    virtual std::int64_t now_ms() const = 0;
};

class SystemClock : public Clock {
public:
    std::int64_t now_ms() const override {
        return std::chrono::duration_cast<std::chrono::milliseconds>(
                   std::chrono::steady_clock::now().time_since_epoch())
            .count();
    }
};

// Test-controlled clock (AVUI-RUN-037): scheduling is reproducible under
// the conformance suite.
class VirtualClock : public Clock {
public:
    std::int64_t now_ms() const override { return now_; }
    void set_ms(std::int64_t now) { now_ = now; }
    void advance_ms(std::int64_t delta) { now_ += delta; }

private:
    std::int64_t now_ = 0;
};

// Resize notifications coalesce with a 120 ms debounce (AVUI-RUN-038).
constexpr std::int64_t kResizeDebounceMs = 120;

class Scheduler {
public:
    using TimerFn = std::function<void()>;
    using TimerId = std::uint64_t;
    using ReducedMotionObserver = std::function<void(bool)>;
    using ReducedMotionObserverId = std::uint64_t;

    Scheduler(Clock& clock, Queue& queue, Scope* default_scope = nullptr);
    ~Scheduler();

    Scheduler(const Scheduler&) = delete;
    Scheduler& operator=(const Scheduler&) = delete;

    TimerId call_later(std::int64_t delay_ms, TimerFn fn,
                       Scope* scope = nullptr);
    TimerId call_at(std::int64_t deadline_ms, TimerFn fn,
                    Scope* scope = nullptr);
    TimerId call_every(std::int64_t interval_ms, TimerFn fn,
                       Scope* scope = nullptr);
    bool cancel(TimerId id);

    // Post all due timers to the queue's timer lane. Returns how many
    // timer firings were posted.
    std::size_t run_due();

    // Monotonic now() of the underlying clock.
    std::int64_t now_ms() const { return clock_.now_ms(); }

    // Reduced-motion preference (AVUI-TXT-007): set explicitly by the user
    // or derived from platform hints. Visual tick owners consult it before
    // registering repeating timers; observers project changes into style,
    // layout, and already-mounted animated widgets without affecting
    // non-visual repeating timers.
    bool reduced_motion() const { return reduced_motion_; }
    void set_reduced_motion(bool on);
    ReducedMotionObserverId
    add_reduced_motion_observer(ReducedMotionObserver observer);
    bool remove_reduced_motion_observer(ReducedMotionObserverId id);

    // Deadline of the next pending timer, or kNoTimer when empty.
    std::int64_t next_deadline_ms() const;
    std::size_t pending_count() const { return timers_.size(); }

    static constexpr std::int64_t kNoTimer = -1;

private:
    struct Timer {
        TimerFn fn;
        std::int64_t interval_ms = 0; // 0 = one-shot
        Scope* scope = nullptr;
        std::weak_ptr<const void> scope_lifetime;
        Scope::CleanupId cleanup_id = 0;
    };

    TimerId schedule(std::int64_t deadline_ms, std::int64_t interval_ms,
                     TimerFn fn, Scope* scope);
    void cancel_from_scope(TimerId id) noexcept;
    void detach_cleanup(Timer& timer) noexcept;

    Clock& clock_;
    Queue& queue_;
    Scope owned_scope_;
    Scope* default_scope_;
    std::shared_ptr<const void> lifetime_ = std::make_shared<const int>(0);
    TimerId next_id_ = 0;
    bool reduced_motion_ = false; // AVUI-TXT-007
    ReducedMotionObserverId next_reduced_motion_observer_id_ = 1;
    std::vector<std::pair<ReducedMotionObserverId, ReducedMotionObserver>>
        reduced_motion_observers_;
    // (deadline, id) key keeps firing order deterministic.
    std::map<std::pair<std::int64_t, TimerId>, Timer> timers_;
};

// Explicit leading/trailing-edge policy for the debounce/throttle helpers
// (AVUI-RUN-038); widget authors never hand-roll timers.
enum class EdgePolicy : std::uint8_t { Leading, Trailing, LeadingAndTrailing };

// Debounce: fire only after activity settles for `window_ms` (trailing),
// on the first activity of a burst (leading), or both.
class Debouncer {
public:
    Debouncer(Scheduler& scheduler, std::int64_t window_ms, EdgePolicy edge,
              Scheduler::TimerFn fn, Scope* scope = nullptr);
    ~Debouncer();

    Debouncer(const Debouncer&) = delete;
    Debouncer& operator=(const Debouncer&) = delete;

    void call();
    void cancel();
    bool pending() const { return timer_id_ != 0; }

private:
    void fire_trailing();

    Scheduler& scheduler_;
    std::int64_t window_ms_;
    EdgePolicy edge_;
    Scheduler::TimerFn fn_;
    Scope* scope_;
    Scheduler::TimerId timer_id_ = 0;
    bool cooling_ = false;
    bool trailing_needed_ = false;
    std::shared_ptr<const void> lifetime_ = std::make_shared<const int>(0);
};

// Throttle: at most one firing per `interval_ms`, with explicit edge
// policy. Latest activity wins for trailing firings.
class Throttler {
public:
    Throttler(Scheduler& scheduler, std::int64_t interval_ms, EdgePolicy edge,
              Scheduler::TimerFn fn, Scope* scope = nullptr);
    ~Throttler();

    Throttler(const Throttler&) = delete;
    Throttler& operator=(const Throttler&) = delete;

    void call();
    void cancel();
    bool pending() const { return timer_id_ != 0; }

private:
    Scheduler& scheduler_;
    std::int64_t interval_ms_;
    EdgePolicy edge_;
    Scheduler::TimerFn fn_;
    Scope* scope_;
    Scheduler::TimerId timer_id_ = 0;
    std::int64_t last_fired_ = std::numeric_limits<std::int64_t>::min();
    std::shared_ptr<const void> lifetime_ = std::make_shared<const int>(0);
};

} // namespace avui
