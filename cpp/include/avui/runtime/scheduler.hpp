// Monotonic time and deadline scheduling — AVUI-RUN-037/038/044/046.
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
#include <string>
#include <utility>
#include <vector>

#include <avui/core/error.hpp>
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

// Motion-degradation ladder (AVUI-RUN-046, A11Y-006). NONE stops
// time-varying decorative motion and snaps animated transitions to their
// terminal state; BASIC lets decorative motion run while transitions
// still snap; FULL interpolates everything.
enum class MotionLevel : std::uint8_t { None, Basic, Full };

// Ceiling of pending facade timers one scope may own (AVUI-RUN-044).
constexpr std::size_t kMaxTimersPerScope = 256;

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

    // Reduced-motion preference (AVUI-TXT-007/RUN-046): set explicitly by
    // the user or derived from platform hints. Visual tick owners consult
    // it before registering repeating timers; observers project changes
    // into style, layout, and already-mounted animated widgets without
    // affecting non-visual repeating timers.
    // Compatibility boolean: reduced motion is exactly level NONE.
    bool reduced_motion() const {
        return motion_level_ == MotionLevel::None;
    }
    // Active motion-degradation level (AVUI-RUN-046).
    MotionLevel motion_level() const { return motion_level_; }
    // True while time-varying decorative motion may run (BASIC or FULL).
    bool decorative_motion_allowed() const {
        return motion_level_ != MotionLevel::None;
    }
    // Scope owning timers scheduled without an explicit scope.
    Scope& default_scope() { return *default_scope_; }
    // Booleans keep their historic meaning: true maps to NONE (reduced)
    // and false to FULL. Observers hear boolean edges only, so a FULL to
    // BASIC change notifies nobody because the reduced-motion boolean
    // itself does not flip.
    void set_reduced_motion(bool on);
    void set_reduced_motion(MotionLevel level);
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
    MotionLevel motion_level_ = MotionLevel::Full; // AVUI-TXT-007/RUN-046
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

// A scope already holds its ceiling of facade-owned pending timers
// (AVUI-RUN-044); refused starts are counted per scope and overall.
class TimerScopeCapacityError : public Error {
public:
    TimerScopeCapacityError(std::string scope_name, std::size_t pending,
                            std::size_t ceiling);
};

class TimerFacade;

// Opaque scope-owned handle for one facade timer (AVUI-RUN-044).
//
// Cancels idempotently. A handle does not own its timer: the scheduling
// scope does, and scope teardown joins every still-pending timer.
class TimerHandle {
public:
    TimerHandle() = default;

    // True while the timer is still pending (not fired or cancelled).
    bool active() const;
    // Cancel the timer; repeated calls are no-ops.
    void cancel() const;

private:
    friend class TimerFacade;
    TimerHandle(TimerFacade* facade, std::weak_ptr<const void> lifetime,
                Scheduler::TimerId id);

    TimerFacade* facade_ = nullptr;
    std::weak_ptr<const void> lifetime_;
    Scheduler::TimerId id_ = 0;
};

// Public scheduling facade over the runtime Scheduler (AVUI-RUN-044).
//
// The facade adds scope-visible capacity accounting: each scope holds at
// most kMaxTimersPerScope pending facade timers, refused starts are
// counted per scope and overall and raise a typed
// TimerScopeCapacityError, and scope teardown joins (cancels and
// clears) everything the scope still owns. Missed interval ticks
// re-phase, never burst, because the underlying scheduler reschedules
// from the current monotonic time.
class TimerFacade {
public:
    using TimerFn = Scheduler::TimerFn;

    TimerFacade(Scheduler& scheduler, Scope* default_scope = nullptr);
    ~TimerFacade();

    TimerFacade(const TimerFacade&) = delete;
    TimerFacade& operator=(const TimerFacade&) = delete;

    TimerHandle call_later(std::int64_t delay_ms, TimerFn fn,
                           Scope* scope = nullptr);
    TimerHandle call_at(std::int64_t deadline_ms, TimerFn fn,
                        Scope* scope = nullptr);
    TimerHandle call_every(std::int64_t interval_ms, TimerFn fn,
                           Scope* scope = nullptr);

    Scheduler& scheduler() { return scheduler_; }
    Scope& default_scope() { return *default_scope_; }

    std::size_t pending_count() const { return owners_.size(); }
    // Timer starts refused because a scope ceiling was full.
    std::uint64_t overflow_count() const { return overflow_count_; }
    std::size_t scope_pending(const Scope* scope) const;
    std::uint64_t scope_overflow_count(const Scope* scope) const;

private:
    friend class TimerHandle;

    Scope& select_scope(Scope* scope);
    void check_callback(const TimerFn& fn);
    void check_capacity(Scope& scope);
    TimerHandle adopt(Scheduler::TimerId id, Scope& scope);
    void ensure_scope_cleanup(Scope& scope);
    // Teardown join: cancel and clear everything the scope still owns.
    void join_scope(Scope& scope);
    // Release bookkeeping for a timer; true when it was still pending.
    bool forget(Scheduler::TimerId id);
    bool handle_active(Scheduler::TimerId id) const {
        return owners_.count(id) != 0;
    }
    void cancel_handle(Scheduler::TimerId id);

    Scheduler& scheduler_;
    Scope owned_scope_;
    Scope* default_scope_;
    std::shared_ptr<const void> lifetime_ = std::make_shared<const int>(0);
    std::map<Scheduler::TimerId, Scope*> owners_;
    std::map<const Scope*, std::size_t> scope_pending_;
    std::map<const Scope*, std::uint64_t> scope_overflow_;
    std::map<const Scope*, Scope::CleanupId> scope_cleanups_;
    std::uint64_t overflow_count_ = 0;
};

} // namespace avui
