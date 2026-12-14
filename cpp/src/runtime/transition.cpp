#include <avui/runtime/transition.hpp>

#include <cmath>
#include <stdexcept>
#include <utility>
#include <vector>

namespace avui {

TransitionCapacityError::TransitionCapacityError(std::size_t active,
                                                 std::size_t ceiling)
    : Error("transition engine already runs its ceiling of transitions",
            [&] {
                Error::Options options;
                options.code = "runtime.transition_capacity_exhausted";
                options.retry_safe = true;
                options.context = {{"active", active},
                                   {"ceiling", ceiling}};
                options.remediation =
                    "Wait for running transitions to complete, or cancel "
                    "them before starting more.";
                return options;
            }()) {}

TransitionSpec::TransitionSpec(TransitionTarget& target,
                               std::string attribute, double start,
                               double end, std::int64_t duration_ms,
                               Easing easing,
                               std::function<void()> on_complete)
    : target_(target),
      attribute_(std::move(attribute)),
      start_(start),
      end_(end),
      duration_ms_(duration_ms),
      easing_(easing),
      on_complete_(std::move(on_complete)) {
    if (attribute_.empty()) {
        throw std::invalid_argument(
            "transition attribute must be a non-empty string");
    }
    if (attribute_.size() > kMaxAttributeBytes ||
        attribute_.find('\0') != std::string::npos) {
        throw std::invalid_argument(
            "transition attribute must be 1.." +
            std::to_string(kMaxAttributeBytes) + " bytes without NUL");
    }
    if (!std::isfinite(start_) || !std::isfinite(end_)) {
        throw std::invalid_argument("transition bounds must be finite");
    }
    if (duration_ms_ < 0) {
        throw std::invalid_argument("transition duration must be non-negative");
    }
    if (static_cast<std::uint8_t>(easing_) >= kEasingCount) {
        throw std::invalid_argument("transition easing is not a named curve");
    }
}

TransitionHandle::TransitionHandle(TransitionEngine* engine,
                                   std::weak_ptr<const void> lifetime,
                                   std::uint64_t id)
    : engine_(engine),
      lifetime_(std::move(lifetime)),
      id_(id) {}

bool TransitionHandle::finished() const {
    if (engine_ == nullptr) {
        return true;
    }
    if (lifetime_.expired()) {
        // The engine is gone; the transition is no longer running.
        return true;
    }
    return engine_->handle_finished(id_);
}

void TransitionHandle::cancel() const {
    if (engine_ == nullptr || lifetime_.expired()) {
        return;
    }
    engine_->cancel_handle(id_);
}

TransitionEngine::TransitionEngine(Scheduler& scheduler, Scope* default_scope)
    : scheduler_(scheduler),
      owned_scope_(ScopeKind::Application, "transitions"),
      default_scope_(default_scope != nullptr ? default_scope : &owned_scope_) {}

TransitionEngine::~TransitionEngine() {
    // Queued tick callbacks must become no-ops before this object dies.
    // Unlike the Python realization (whose closures keep the engine
    // alive), a C++ closure is a plain copy, so the destructor itself
    // releases the still-registered tick.
    lifetime_.reset();
    release_tick();
}

TransitionHandle TransitionEngine::start(const TransitionSpec& spec,
                                        Scope* scope) {
    Scope& selected = scope != nullptr ? *scope : *default_scope_;
    if (selected.torn_down()) {
        throw std::logic_error(
            "cannot start a transition in a torn-down scope");
    }
    if (active_.size() >= kMaxConcurrentTransitions) {
        ++overflow_count_;
        throw TransitionCapacityError(active_.size(),
                                      kMaxConcurrentTransitions);
    }
    const std::uint64_t id = ++next_id_;
    active_.emplace(id,
                     Active{spec, scheduler_.now_ms(), &selected, false});
    ensure_scope_cleanup(selected);
    ensure_tick();
    return TransitionHandle(this, lifetime_, id);
}

void TransitionEngine::ensure_tick() {
    if (tick_timer_ != 0) {
        return;
    }
    const std::weak_ptr<const void> lifetime = lifetime_;
    tick_timer_ = scheduler_.call_every(
        kTransitionTickMs,
        [this, lifetime] {
            if (lifetime.expired()) {
                return;
            }
            on_tick();
        },
        default_scope_);
}

void TransitionEngine::release_tick() noexcept {
    if (tick_timer_ != 0) {
        scheduler_.cancel(tick_timer_);
        tick_timer_ = 0;
    }
}

void TransitionEngine::ensure_scope_cleanup(Scope& scope) {
    if (scope_cleanups_.count(&scope) != 0) {
        return;
    }
    const std::weak_ptr<const void> lifetime = lifetime_;
    const Scope::CleanupId cleanup_id = scope.on_cleanup(
        [this, lifetime, &scope] {
            if (!lifetime.expired()) {
                silence_scope(scope);
            }
        });
    scope_cleanups_.emplace(&scope, cleanup_id);
}

void TransitionEngine::silence_scope(Scope& scope) {
    // Teardown join: bookkeeping is released, but the end value is not
    // written and on_complete does not fire.
    scope_cleanups_.erase(&scope);
    for (auto it = active_.begin(); it != active_.end();) {
        if (it->second.scope == &scope) {
            it = active_.erase(it);
        } else {
            ++it;
        }
    }
    if (&scope == default_scope_) {
        release_tick();
        scope_cleanups_.clear();
    }
    if (active_.empty()) {
        release_tick();
    }
}

void TransitionEngine::on_tick() {
    if (active_.empty()) {
        release_tick();
        return;
    }
    const std::int64_t now = scheduler_.now_ms();
    const bool snap = scheduler_.motion_level() == MotionLevel::None;
    // Id snapshot: attribute writes and completion hooks may reenter the
    // engine (cancel or start) while the tick runs.
    std::vector<std::uint64_t> ids;
    ids.reserve(active_.size());
    for (const auto& entry : active_) {
        ids.push_back(entry.first);
    }
    for (const std::uint64_t id : ids) {
        const auto it = active_.find(id);
        if (it == active_.end() || it->second.finished) {
            continue;
        }
        const TransitionSpec& spec = it->second.spec;
        if (snap) {
            // NONE snaps to the terminal state; callbacks still fire
            // (AVUI-RUN-046, A11Y-006).
            finish(id, true, true);
            continue;
        }
        const std::int64_t duration = spec.duration_ms();
        const double factor =
            duration <= 0
                ? 1.0
                : static_cast<double>(now - it->second.started_ms) /
                      static_cast<double>(duration);
        if (factor >= 1.0) {
            finish(id, true, true);
            continue;
        }
        const double clamped = factor < 0.0 ? 0.0 : factor;
        const double eased = apply_easing(spec.easing(), clamped);
        write_value(spec,
                   spec.start() + (spec.end() - spec.start()) * eased);
    }
    if (active_.empty()) {
        release_tick();
    }
}

void TransitionEngine::write_value(const TransitionSpec& spec,
                                  double value) noexcept {
    try {
        spec.target().write_transition_attribute(spec.attribute(), value);
    } catch (...) {
        ++write_error_count_;
    }
}

void TransitionEngine::finish(std::uint64_t id, bool write_end,
                             bool fire_callback) {
    auto node = active_.extract(id);
    if (!node || node.mapped().finished) {
        return;
    }
    // The record leaves the map before the terminal write and the
    // completion hook run: a reentrant hook may start new transitions.
    TransitionSpec spec = std::move(node.mapped().spec);
    if (write_end) {
        write_value(spec, spec.end());
    }
    const std::function<void()>& hook = spec.on_complete();
    if (fire_callback && hook) {
        ++completion_count_;
        try {
            hook();
        } catch (...) {
            ++callback_error_count_;
        }
    }
}

void TransitionEngine::cancel_handle(std::uint64_t id) {
    if (active_.count(id) != 0) {
        finish(id, true, true);
    }
}

} // namespace avui
