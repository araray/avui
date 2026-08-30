#include <avui/runtime/interrupt.hpp>

#include <algorithm>
#include <limits>
#include <mutex>
#include <stdexcept>
#include <utility>
#include <vector>

namespace avui {

const char* to_string(InterruptOutcome outcome) noexcept {
    switch (outcome) {
    case InterruptOutcome::Disabled: return "disabled";
    case InterruptOutcome::ForegroundCancelled: return "foreground-cancelled";
    case InterruptOutcome::IdleHint: return "idle-hint";
    case InterruptOutcome::ConfirmationRequested:
        return "confirmation-requested";
    case InterruptOutcome::ConfirmationPending: return "confirmation-pending";
    case InterruptOutcome::ConfirmationUnavailable:
        return "confirmation-unavailable";
    case InterruptOutcome::ShutdownRequested: return "shutdown-requested";
    case InterruptOutcome::ShutdownRejected: return "shutdown-rejected";
    }
    return "disabled";
}

struct InterruptController::State {
    struct Foreground {
        ForegroundId id = 0;
        Scope* scope = nullptr;
        std::weak_ptr<const void> lifetime;
        std::string label;
        CancelledCallback cancelled;
    };

    mutable std::mutex mutex;
    InterruptHooks hooks;
    std::vector<Foreground> foreground;
    ForegroundId next_foreground_id = 1;
    std::int64_t last_interrupt_ms = -1;
    bool window_armed = false;
    bool confirmation_pending = false;
    InterruptCounters counters;
};

namespace {

void diagnose(const std::shared_ptr<InterruptController::State>& state,
              std::string message) noexcept {
    std::function<void(const std::string&)> sink;
    {
        std::lock_guard<std::mutex> lock(state->mutex);
        ++state->counters.callback_failures;
        sink = state->hooks.diagnostic;
    }
    if (sink) {
        try {
            sink(message);
        } catch (...) {
            // Diagnostics are observational and must not break cancellation.
        }
    }
}

bool request_shutdown(const std::shared_ptr<InterruptController::State>& state,
                      const std::string& reason) noexcept {
    std::function<bool(const std::string&)> shutdown;
    {
        std::lock_guard<std::mutex> lock(state->mutex);
        ++state->counters.shutdown_requests;
        shutdown = state->hooks.request_shutdown;
    }
    if (!shutdown) {
        return false;
    }
    try {
        return shutdown(reason);
    } catch (...) {
        diagnose(state, "interrupt shutdown callback failed");
        return false;
    }
}

} // namespace

InterruptController::InterruptController(Application& application,
                                         InterruptPolicyConfig config,
                                         InterruptHooks hooks)
    : state_(std::make_shared<State>()), application_(application),
      config_(std::move(config)) {
    if (config_.double_press_window_ms <= 0 ||
        config_.double_press_window_ms > 60000) {
        throw std::invalid_argument(
            "interrupt double-press window must be in [1, 60000] ms");
    }
    if (config_.idle_hint.empty() || config_.idle_hint.size() > 4096 ||
        config_.confirmation_prompt.empty() ||
        config_.confirmation_prompt.size() > 4096) {
        throw std::invalid_argument(
            "interrupt status and confirmation text must be 1..4096 bytes");
    }
    state_->hooks = std::move(hooks);
}

InterruptController::~InterruptController() = default;

InterruptController::ForegroundId InterruptController::register_foreground(
    Scope& scope, std::string label, CancelledCallback cancelled) {
    if (scope.torn_down() || scope.cancel_requested()) {
        throw std::invalid_argument(
            "interrupt foreground scope must be live and uncancelled");
    }
    // Every registered foreground scope must belong to this application.
    Scope* root = &scope;
    while (root->parent() != nullptr) {
        root = root->parent();
    }
    if (root != &application_.root_scope()) {
        throw std::invalid_argument(
            "interrupt foreground scope belongs to another application");
    }
    if (label.empty() || label.size() > 256) {
        throw std::invalid_argument(
            "interrupt foreground label must be 1..256 bytes");
    }

    std::lock_guard<std::mutex> lock(state_->mutex);
    if (state_->next_foreground_id ==
        std::numeric_limits<ForegroundId>::max()) {
        throw std::overflow_error("interrupt foreground ID space exhausted");
    }
    const ForegroundId id = state_->next_foreground_id++;
    state_->foreground.push_back(State::Foreground{
        id, &scope, scope.lifetime(), std::move(label), std::move(cancelled)});
    return id;
}

bool InterruptController::unregister_foreground(ForegroundId id) {
    std::lock_guard<std::mutex> lock(state_->mutex);
    const auto found = std::find_if(
        state_->foreground.begin(), state_->foreground.end(),
        [id](const State::Foreground& item) { return item.id == id; });
    if (found == state_->foreground.end()) {
        return false;
    }
    state_->foreground.erase(found);
    return true;
}

std::size_t InterruptController::foreground_count() {
    std::lock_guard<std::mutex> lock(state_->mutex);
    state_->foreground.erase(
        std::remove_if(state_->foreground.begin(), state_->foreground.end(),
                       [](const State::Foreground& item) {
                           return item.lifetime.expired();
                       }),
        state_->foreground.end());
    return static_cast<std::size_t>(std::count_if(
        state_->foreground.begin(), state_->foreground.end(),
        [](const State::Foreground& item) {
            return item.scope != nullptr && !item.scope->torn_down() &&
                   !item.scope->cancel_requested();
        }));
}

InterruptOutcome InterruptController::interrupt() {
    if (!config_.enabled) {
        return InterruptOutcome::Disabled;
    }

    const std::int64_t now = application_.clock().now_ms();
    bool second_press = false;
    std::vector<State::Foreground> active;
    std::function<void(const std::string&)> status;
    {
        std::lock_guard<std::mutex> lock(state_->mutex);
        ++state_->counters.interrupt_requests;
        if (state_->confirmation_pending) {
            return InterruptOutcome::ConfirmationPending;
        }
        second_press = state_->window_armed &&
                       now >= state_->last_interrupt_ms &&
                       now - state_->last_interrupt_ms <=
                           config_.double_press_window_ms;
        if (second_press) {
            state_->window_armed = false;
        } else {
            state_->window_armed = true;
            state_->last_interrupt_ms = now;
            state_->foreground.erase(
                std::remove_if(
                    state_->foreground.begin(), state_->foreground.end(),
                    [](const State::Foreground& item) {
                        return item.lifetime.expired();
                    }),
                state_->foreground.end());
            for (const State::Foreground& item : state_->foreground) {
                if (item.scope != nullptr && !item.scope->torn_down() &&
                    !item.scope->cancel_requested()) {
                    active.push_back(item);
                }
            }
            if (active.empty()) {
                ++state_->counters.idle_hints;
                status = state_->hooks.status_hint;
            } else {
                state_->counters.foreground_scopes_cancelled += active.size();
            }
        }
    }

    if (second_press) {
        return request_force_quit(false);
    }
    if (active.empty()) {
        if (status) {
            try {
                status(config_.idle_hint);
            } catch (...) {
                diagnose(state_, "interrupt status callback failed");
            }
        }
        return InterruptOutcome::IdleHint;
    }

    for (State::Foreground& item : active) {
        item.scope->cancel();
        if (item.cancelled) {
            try {
                item.cancelled();
            } catch (...) {
                diagnose(state_, "interrupt cancellation callback failed for '" +
                                     item.label + "'");
            }
        }
    }
    return InterruptOutcome::ForegroundCancelled;
}

InterruptOutcome InterruptController::request_force_quit(bool last_resort) {
    if (!config_.enabled) {
        return InterruptOutcome::Disabled;
    }

    std::function<bool(const std::string&,
                       InterruptHooks::ConfirmationResolution)>
        confirmation;
    {
        std::lock_guard<std::mutex> lock(state_->mutex);
        if (state_->confirmation_pending) {
            return InterruptOutcome::ConfirmationPending;
        }
        state_->window_armed = false;
        state_->confirmation_pending = true;
        ++state_->counters.confirmations_requested;
        confirmation = state_->hooks.request_confirmation;
    }

    const std::weak_ptr<State> weak_state = state_;
    const auto resolution = [weak_state](bool confirmed) {
        const std::shared_ptr<State> state = weak_state.lock();
        if (!state) {
            return;
        }
        {
            std::lock_guard<std::mutex> lock(state->mutex);
            if (!state->confirmation_pending) {
                return;
            }
            state->confirmation_pending = false;
            state->window_armed = false;
        }
        if (confirmed) {
            (void)request_shutdown(state, "force-quit confirmed");
        }
    };

    bool presented = false;
    if (confirmation) {
        try {
            presented = confirmation(config_.confirmation_prompt, resolution);
        } catch (...) {
            diagnose(state_, "interrupt confirmation callback failed");
        }
    }
    if (presented) {
        return InterruptOutcome::ConfirmationRequested;
    }

    {
        std::lock_guard<std::mutex> lock(state_->mutex);
        state_->confirmation_pending = false;
        ++state_->counters.confirmations_unavailable;
    }
    if (last_resort &&
        config_.last_resort_shutdown_when_confirmation_unavailable) {
        return request_shutdown(state_,
                                "last-resort force-quit confirmation unavailable")
                   ? InterruptOutcome::ShutdownRequested
                   : InterruptOutcome::ShutdownRejected;
    }
    return InterruptOutcome::ConfirmationUnavailable;
}

void InterruptController::reset_window() {
    std::lock_guard<std::mutex> lock(state_->mutex);
    state_->window_armed = false;
    state_->last_interrupt_ms = -1;
}

bool InterruptController::confirmation_pending() const {
    std::lock_guard<std::mutex> lock(state_->mutex);
    return state_->confirmation_pending;
}

InterruptCounters InterruptController::counters() const {
    std::lock_guard<std::mutex> lock(state_->mutex);
    return state_->counters;
}

} // namespace avui
