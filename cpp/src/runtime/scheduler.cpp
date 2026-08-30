#include <avui/runtime/scheduler.hpp>

#include <string>

namespace avui {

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

Scheduler::TimerId Scheduler::call_at(std::int64_t deadline_ms, TimerFn fn) {
    const TimerId id = ++next_id_;
    timers_.emplace(std::make_pair(deadline_ms, id),
                    Timer{std::move(fn), 0});
    return id;
}

Scheduler::TimerId Scheduler::call_every(std::int64_t interval_ms, TimerFn fn) {
    const TimerId id = ++next_id_;
    timers_.emplace(std::make_pair(clock_.now_ms() + interval_ms, id),
                    Timer{std::move(fn), interval_ms});
    return id;
}

bool Scheduler::cancel(TimerId id) {
    for (auto it = timers_.begin(); it != timers_.end(); ++it) {
        if (it->first.second == id) {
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
        msg.fn = timer.fn;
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
            const std::int64_t next = now + timer.interval_ms;
            timers_.emplace(std::make_pair(next, id), std::move(timer));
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
                     EdgePolicy edge, Scheduler::TimerFn fn)
    : scheduler_(scheduler),
      window_ms_(window_ms),
      edge_(edge),
      fn_(std::move(fn)) {}

Debouncer::~Debouncer() { cancel(); }

void Debouncer::cancel() {
    if (timer_id_ != 0) {
        scheduler_.cancel(timer_id_);
        timer_id_ = 0;
    }
    cooling_ = false;
    trailing_needed_ = false;
}

void Debouncer::fire_trailing() {
    timer_id_ = scheduler_.call_later(window_ms_, [this] {
        timer_id_ = 0;
        cooling_ = false;
        if (fn_) {
            fn_();
        }
    });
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
            if (fn_) {
                fn_();
            }
            timer_id_ = scheduler_.call_later(window_ms_, [this] {
                timer_id_ = 0;
                cooling_ = false;
                if (edge_ == EdgePolicy::LeadingAndTrailing &&
                    trailing_needed_) {
                    trailing_needed_ = false;
                    call(); // trailing edge becomes the next burst's lead
                }
            });
        } else if (edge_ == EdgePolicy::LeadingAndTrailing) {
            trailing_needed_ = true;
        }
        break;
    }
}

// --- Throttler (AVUI-RUN-038) ---

Throttler::Throttler(Scheduler& scheduler, std::int64_t interval_ms,
                     EdgePolicy edge, Scheduler::TimerFn fn)
    : scheduler_(scheduler),
      interval_ms_(interval_ms),
      edge_(edge),
      fn_(std::move(fn)) {}

Throttler::~Throttler() { cancel(); }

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
    const bool may_fire_now = now >= last_fired_ + interval_ms_;
    switch (edge_) {
    case EdgePolicy::Trailing:
        timer_id_ = scheduler_.call_later(interval_ms_, [this] {
            timer_id_ = 0;
            last_fired_ = scheduler_.now_ms();
            if (fn_) {
                fn_();
            }
        });
        break;
    case EdgePolicy::Leading:
    case EdgePolicy::LeadingAndTrailing:
        if (may_fire_now) {
            last_fired_ = now;
            if (fn_) {
                fn_();
            }
            return;
        }
        if (edge_ == EdgePolicy::LeadingAndTrailing) {
            timer_id_ =
                scheduler_.call_at(last_fired_ + interval_ms_, [this] {
                    timer_id_ = 0;
                    last_fired_ = scheduler_.now_ms();
                    if (fn_) {
                        fn_();
                    }
                });
        }
        break; // pure leading: calls inside the window are dropped
    }
}

} // namespace avui
