// Scheduler-driven transition engine — AVUI-RUN-045/046.
//
// The engine owns one repeating scheduler tick while any transition runs;
// every value write is derived from the injected clock through the
// scheduler, so transitions replay deterministically under VirtualClock.
// Terminal state and completion callbacks are level-independent: cancel and
// natural completion both write the exact end value and fire on_complete
// once, and NONE-level motion snaps transitions to their end value at the
// next tick instead of interpolating (A11Y-006).
//
// Scope teardown finishes transitions silently: bookkeeping is released but
// the end value is not written and on_complete does not fire, mirroring
// the timer facade's teardown callback suppression. Pinned by tests.
#pragma once

#include <cstddef>
#include <cstdint>
#include <functional>
#include <map>
#include <memory>
#include <string>
#include <string_view>

#include <avui/core/error.hpp>
#include <avui/runtime/easing.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/runtime/scope.hpp>

namespace avui {

constexpr std::int64_t kTransitionTickMs = 16;
constexpr std::size_t kMaxConcurrentTransitions = 64;
constexpr std::size_t kMaxAttributeBytes = 64;

// The engine already runs its ceiling of concurrent transitions
// (AVUI-RUN-045); refused starts are visible in overflow_count().
class TransitionCapacityError : public Error {
public:
    TransitionCapacityError(std::size_t active, std::size_t ceiling);
};

// Value sink of one animated attribute. Runtime keeps this abstract so the
// engine never includes widget headers; concrete targets write through
// their own presentation pipeline.
class TransitionTarget {
public:
    virtual ~TransitionTarget() = default;
    virtual void write_transition_attribute(std::string_view attribute,
                                          double value) = 0;
};

// Validated, immutable description of one attribute transition
// (AVUI-RUN-045). Validation failures are programming errors reported
// as std::invalid_argument; the Python realization raises its typed
// ArgumentError for the same conditions.
class TransitionSpec {
public:
    TransitionSpec(TransitionTarget& target, std::string attribute,
                   double start, double end, std::int64_t duration_ms,
                   Easing easing = kDefaultEasing,
                   std::function<void()> on_complete = nullptr);

    TransitionSpec(const TransitionSpec&) = default;
    TransitionSpec& operator=(const TransitionSpec&) = delete;

    TransitionTarget& target() const { return target_; }
    const std::string& attribute() const { return attribute_; }
    double start() const { return start_; }
    double end() const { return end_; }
    std::int64_t duration_ms() const { return duration_ms_; }
    Easing easing() const { return easing_; }
    const std::function<void()>& on_complete() const { return on_complete_; }

private:
    TransitionTarget& target_;
    std::string attribute_;
    double start_;
    double end_;
    std::int64_t duration_ms_;
    Easing easing_;
    std::function<void()> on_complete_;
};

class TransitionEngine;

// Opaque handle for one running transition. Cancels idempotently to the
// terminal state: the exact end value is written and on_complete fires
// once. A handle does not own its transition; the scheduling scope does.
class TransitionHandle {
public:
    TransitionHandle() = default;

    // True once the transition completed, was cancelled, or was joined.
    bool finished() const;
    // Cancel to terminal state; repeated calls are no-ops.
    void cancel() const;

private:
    friend class TransitionEngine;
    TransitionHandle(TransitionEngine* engine,
                      std::weak_ptr<const void> lifetime, std::uint64_t id);

    TransitionEngine* engine_ = nullptr;
    std::weak_ptr<const void> lifetime_;
    std::uint64_t id_ = 0;
};

// Bounded, scheduler-driven animation engine (AVUI-RUN-045/046).
//
// While any transition runs, the engine keeps one repeating scheduler tick
// (every kTransitionTickMs) that interpolates each transition from the
// injected clock. Motion degradation gates interpolation only: at
// MotionLevel::None every transition snaps to its end value at the next
// tick; terminal writes and completion callbacks happen at every level.
class TransitionEngine {
public:
    TransitionEngine(Scheduler& scheduler, Scope* default_scope = nullptr);
    ~TransitionEngine();

    TransitionEngine(const TransitionEngine&) = delete;
    TransitionEngine& operator=(const TransitionEngine&) = delete;

    TransitionHandle start(const TransitionSpec& spec, Scope* scope = nullptr);

    Scheduler& scheduler() { return scheduler_; }
    Scope& default_scope() { return *default_scope_; }

    std::size_t active_count() const { return active_.size(); }
    // Starts refused because the engine ceiling was full.
    std::uint64_t overflow_count() const { return overflow_count_; }
    // Completion hooks invoked (including ones that raised).
    std::uint64_t completion_count() const { return completion_count_; }
    // Attribute writes that raised inside a transition tick.
    std::uint64_t write_error_count() const { return write_error_count_; }
    // Completion hooks that raised.
    std::uint64_t callback_error_count() const { return callback_error_count_; }

private:
    friend class TransitionHandle;

    struct Active {
        TransitionSpec spec;
        std::int64_t started_ms = 0;
        Scope* scope = nullptr;
        bool finished = false;
    };

    void ensure_tick();
    void release_tick() noexcept;
    void ensure_scope_cleanup(Scope& scope);
    // Scope teardown join: finish silently (no write, no callback).
    void silence_scope(Scope& scope);
    void on_tick();
    void write_value(const TransitionSpec& spec, double value) noexcept;
    void finish(std::uint64_t id, bool write_end, bool fire_callback);
    bool handle_finished(std::uint64_t id) const { return active_.count(id) == 0; }
    void cancel_handle(std::uint64_t id);

    Scheduler& scheduler_;
    Scope owned_scope_;
    Scope* default_scope_;
    std::shared_ptr<const void> lifetime_ = std::make_shared<const int>(0);
    std::uint64_t next_id_ = 0;
    Scheduler::TimerId tick_timer_ = 0;
    std::map<const Scope*, Scope::CleanupId> scope_cleanups_;
    std::map<std::uint64_t, Active> active_;
    std::uint64_t overflow_count_ = 0;
    std::uint64_t completion_count_ = 0;
    std::uint64_t write_error_count_ = 0;
    std::uint64_t callback_error_count_ = 0;
};

} // namespace avui
