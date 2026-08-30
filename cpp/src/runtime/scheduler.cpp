#include <avui/runtime/scheduler.hpp>

#include <limits>
#include <stdexcept>
#include <string>

namespace avui {

namespace {

std::int64_t add_deadline(std::int64_t base, std::int64_t delta,
                          const char* message) {
    if (delta > 0 && base > std::numeric_limits<std::int64_t>::max() - delta) {
        throw std::overflow_error(message);
    }
    return base + delta;
}

bool valid_edge_policy(EdgePolicy edge) {
    return edge == EdgePolicy::Leading || edge == EdgePolicy::Trailing ||
           edge == EdgePolicy::LeadingAndTrailing;
}

} // namespace

Scheduler::Scheduler(Clock& clock, Queue& queue, Scope* default_scope)
    : clock_(clock),
      queue_(queue),
      owned_scope_(ScopeKind::Application, "scheduler"),
      default_scope_(default_scope != nullptr ? default_scope : &owned_scope_) {}

Scheduler::~Scheduler() {
    // Any cleanup that cannot be detached because its scope is already
    // unwinding must become a harmless no-op before this object dies.
    lifetime_.reset();
    for (auto& [key, timer] : timers_) {
        (void)key;
        detach_cleanup(timer);
    }
    timers_.clear();
}

void Scheduler::set_reduced_motion(bool on) {
    if (on == reduced_motion_) {
        return;
    }
    reduced_motion_ = on;
    // Snapshot so an observer may detach itself while handling the edge.
    const auto observers = reduced_motion_observers_;
    for (const auto& [id, observer] : observers) {
        (void)id;
        if (observer) {
            observer(on);
        }
    }
}

Scheduler::ReducedMotionObserverId Scheduler::add_reduced_motion_observer(
    ReducedMotionObserver observer) {
    if (!observer) {
        return 0;
    }
    const ReducedMotionObserverId id = next_reduced_motion_observer_id_++;
    reduced_motion_observers_.emplace_back(id, std::move(observer));
    return id;
}

bool Scheduler::remove_reduced_motion_observer(
    ReducedMotionObserverId id) {
    for (auto it = reduced_motion_observers_.begin();
         it != reduced_motion_observers_.end(); ++it) {
        if (it->first == id) {
            reduced_motion_observers_.erase(it);
            return true;
        }
    }
    return false;
}

Scheduler::TimerId Scheduler::call_later(std::int64_t delay_ms, TimerFn fn,
                                         Scope* scope) {
    if (delay_ms < 0) {
        throw std::invalid_argument("timer delay must be non-negative");
    }
    return call_at(add_deadline(clock_.now_ms(), delay_ms,
                                "timer deadline overflow"),
                   std::move(fn), scope);
}

Scheduler::TimerId Scheduler::call_at(std::int64_t deadline_ms, TimerFn fn,
                                      Scope* scope) {
    if (deadline_ms < 0) {
        throw std::invalid_argument("timer deadline must be non-negative");
    }
    return schedule(deadline_ms, 0, std::move(fn), scope);
}

Scheduler::TimerId Scheduler::call_every(std::int64_t interval_ms, TimerFn fn,
                                         Scope* scope) {
    if (interval_ms <= 0) {
        throw std::invalid_argument("timer interval must be positive");
    }
    const auto deadline = add_deadline(clock_.now_ms(), interval_ms,
                                       "timer deadline overflow");
    return schedule(deadline, interval_ms, std::move(fn), scope);
}

Scheduler::TimerId Scheduler::schedule(std::int64_t deadline_ms,
                                       std::int64_t interval_ms, TimerFn fn,
                                       Scope* scope) {
    if (!fn) {
        throw std::invalid_argument("timer callback must be callable");
    }
    Scope& selected_scope = scope != nullptr ? *scope : *default_scope_;
    if (selected_scope.torn_down()) {
        throw std::logic_error("cannot schedule into a torn-down scope");
    }
    if (next_id_ == std::numeric_limits<TimerId>::max()) {
        throw std::overflow_error("timer id space exhausted");
    }

    const TimerId id = ++next_id_;
    const auto scope_lifetime = selected_scope.lifetime();
    const std::weak_ptr<const void> scheduler_lifetime = lifetime_;
    const Scope::CleanupId cleanup_id = selected_scope.on_cleanup(
        [this, scheduler_lifetime, id] {
            if (!scheduler_lifetime.expired()) {
                cancel_from_scope(id);
            }
        });
    try {
        timers_.emplace(
            std::make_pair(deadline_ms, id),
            Timer{std::move(fn), interval_ms, &selected_scope,
                  scope_lifetime, cleanup_id});
    } catch (...) {
        try {
            selected_scope.remove_cleanup(cleanup_id);
        } catch (...) {
            // Preserve the scheduling failure; a closing scope will discard
            // the cleanup, whose scheduler witness remains safe.
        }
        throw;
    }
    return id;
}

void Scheduler::cancel_from_scope(TimerId id) noexcept {
    for (auto it = timers_.begin(); it != timers_.end(); ++it) {
        if (it->first.second == id) {
            timers_.erase(it);
            return;
        }
    }
}

void Scheduler::detach_cleanup(Timer& timer) noexcept {
    if (timer.cleanup_id == 0 || timer.scope == nullptr) {
        return;
    }
    if (!timer.scope_lifetime.expired() && !timer.scope->torn_down()) {
        try {
            timer.scope->remove_cleanup(timer.cleanup_id);
        } catch (...) {
            // The scope may already be executing its cleanup stack. Its
            // scheduler-lifetime witness keeps the retained callback safe.
        }
    }
    timer.cleanup_id = 0;
}

bool Scheduler::cancel(TimerId id) {
    for (auto it = timers_.begin(); it != timers_.end(); ++it) {
        if (it->first.second == id) {
            detach_cleanup(it->second);
            timers_.erase(it);
            return true;
        }
    }
    return false;
}

std::size_t Scheduler::run_due() {
    const std::int64_t now = clock_.now_ms();
    std::size_t posted = 0;
    while (!timers_.empty() && timers_.begin()->first.first <= now) {
        const auto key = timers_.begin()->first;
        Timer timer = std::move(timers_.begin()->second);
        timers_.erase(timers_.begin());

        const TimerId id = key.second;
        Message msg;
        msg.lane = Lane::Timer;
        // Timer lane coalesces by timer id (Table 4.7).
        msg.coalesce_key = "timer:" + std::to_string(id);
        msg.fn = [fn = timer.fn, scope = timer.scope,
                  scope_lifetime = timer.scope_lifetime] {
            if (scope_lifetime.expired() || scope->cancel_requested()) {
                return;
            }
            fn();
        };
        if (queue_.post(std::move(msg)) == PostResult::Rejected) {
            // Timer lane full with distinct timers: retry on the next cycle.
            timers_.emplace(std::make_pair(now, id), std::move(timer));
            // The retained timer is still due. Continuing would immediately
            // select and reject the same timer forever while the lane remains
            // full, trapping the writer inside run_due().
            break;
        }
        ++posted;

        if (timer.interval_ms > 0) {
            // Missed-tick policy (AVUI-RUN-038): whole intervals elapsed
            // beyond the deadline are skipped and counted, never replayed
            // as a backlog; the next tick is rescheduled from now.
            const std::int64_t late_ms = now - key.first;
            if (late_ms >= timer.interval_ms) {
                queue_.note_missed_ticks(
                    static_cast<std::uint64_t>(late_ms / timer.interval_ms));
            }
            if (now > std::numeric_limits<std::int64_t>::max() -
                          timer.interval_ms) {
                // No later monotonic deadline is representable. The firing
                // already admitted is the timer's final one.
                detach_cleanup(timer);
                continue;
            }
            const std::int64_t next = now + timer.interval_ms;
            timers_.emplace(std::make_pair(next, id), std::move(timer));
        } else {
            detach_cleanup(timer);
        }
    }
    return posted;
}

std::int64_t Scheduler::next_deadline_ms() const {
    if (timers_.empty()) {
        return kNoTimer;
    }
    return timers_.begin()->first.first;
}

// --- Debouncer (AVUI-RUN-038) ---

Debouncer::Debouncer(Scheduler& scheduler, std::int64_t window_ms,
                     EdgePolicy edge, Scheduler::TimerFn fn, Scope* scope)
    : scheduler_(scheduler),
      window_ms_(window_ms),
      edge_(edge),
      fn_(std::move(fn)),
      scope_(scope) {
    if (window_ms_ <= 0) {
        throw std::invalid_argument("debounce window must be positive");
    }
    if (!valid_edge_policy(edge_)) {
        throw std::invalid_argument("invalid debounce edge policy");
    }
    if (!fn_) {
        throw std::invalid_argument("debounce callback must be callable");
    }
}

Debouncer::~Debouncer() {
    lifetime_.reset();
    cancel();
}

void Debouncer::cancel() {
    if (timer_id_ != 0) {
        scheduler_.cancel(timer_id_);
        timer_id_ = 0;
    }
    cooling_ = false;
    trailing_needed_ = false;
}

void Debouncer::fire_trailing() {
    const std::weak_ptr<const void> lifetime = lifetime_;
    timer_id_ = scheduler_.call_later(
        window_ms_,
        [this, lifetime] {
            if (lifetime.expired()) {
                return;
            }
            timer_id_ = 0;
            cooling_ = false;
            fn_();
        },
        scope_);
}

void Debouncer::call() {
    switch (edge_) {
    case EdgePolicy::Trailing:
        // Reset the settle window on every activity.
        cancel();
        fire_trailing();
        break;
    case EdgePolicy::Leading:
    case EdgePolicy::LeadingAndTrailing:
        if (!cooling_) {
            cooling_ = true;
            fn_();
            const std::weak_ptr<const void> lifetime = lifetime_;
            timer_id_ = scheduler_.call_later(
                window_ms_,
                [this, lifetime] {
                    if (lifetime.expired()) {
                        return;
                    }
                    timer_id_ = 0;
                    cooling_ = false;
                    if (edge_ == EdgePolicy::LeadingAndTrailing &&
                        trailing_needed_) {
                        trailing_needed_ = false;
                        call(); // trailing edge becomes the next burst's lead
                    }
                },
                scope_);
        } else if (edge_ == EdgePolicy::LeadingAndTrailing) {
            trailing_needed_ = true;
        }
        break;
    }
}

// --- Throttler (AVUI-RUN-038) ---

Throttler::Throttler(Scheduler& scheduler, std::int64_t interval_ms,
                     EdgePolicy edge, Scheduler::TimerFn fn, Scope* scope)
    : scheduler_(scheduler),
      interval_ms_(interval_ms),
      edge_(edge),
      fn_(std::move(fn)),
      scope_(scope) {
    if (interval_ms_ <= 0) {
        throw std::invalid_argument("throttle interval must be positive");
    }
    if (!valid_edge_policy(edge_)) {
        throw std::invalid_argument("invalid throttle edge policy");
    }
    if (!fn_) {
        throw std::invalid_argument("throttle callback must be callable");
    }
}

Throttler::~Throttler() {
    lifetime_.reset();
    cancel();
}

void Throttler::cancel() {
    if (timer_id_ != 0) {
        scheduler_.cancel(timer_id_);
        timer_id_ = 0;
    }
}

void Throttler::call() {
    if (timer_id_ != 0) {
        // A trailing firing is already scheduled; activity coalesces into
        // it (at most one firing per interval).
        return;
    }
    const std::int64_t now = scheduler_.now_ms();
    const bool may_fire_now =
        last_fired_ == std::numeric_limits<std::int64_t>::min() ||
        (last_fired_ <= std::numeric_limits<std::int64_t>::max() - interval_ms_ &&
         now >= last_fired_ + interval_ms_);
    switch (edge_) {
    case EdgePolicy::Trailing:
        {
            const std::weak_ptr<const void> lifetime = lifetime_;
            timer_id_ = scheduler_.call_later(
                interval_ms_,
                [this, lifetime] {
                    if (lifetime.expired()) {
                        return;
                    }
                    timer_id_ = 0;
                    last_fired_ = scheduler_.now_ms();
                    fn_();
                },
                scope_);
        }
        break;
    case EdgePolicy::Leading:
    case EdgePolicy::LeadingAndTrailing:
        if (may_fire_now) {
            last_fired_ = now;
            fn_();
            return;
        }
        if (edge_ == EdgePolicy::LeadingAndTrailing) {
            const std::weak_ptr<const void> lifetime = lifetime_;
            timer_id_ = scheduler_.call_at(
                add_deadline(last_fired_, interval_ms_,
                             "throttle deadline overflow"),
                [this, lifetime] {
                    if (lifetime.expired()) {
                        return;
                    }
                    timer_id_ = 0;
                    last_fired_ = scheduler_.now_ms();
                    fn_();
                },
                scope_);
        }
        break; // pure leading: calls inside the window are dropped
    }
}

} // namespace avui
