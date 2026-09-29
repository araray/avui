#include <avui/runtime/queue.hpp>

#include <limits>
#include <stdexcept>
#include <utility>

namespace avui {
namespace {

constexpr std::size_t kMaxPendingOverflowDiagnostics = 64;
constexpr const char* kUnspecifiedLifecycleIntent = "unspecified";
constexpr const char* kAdditionalLifecycleIntents =
    "additional-lifecycle-intents";

void increment_saturating(std::uint64_t& value) {
    if (value != std::numeric_limits<std::uint64_t>::max()) {
        ++value;
    }
}

} // namespace

Queue::Queue()
    : sequencer_([this] { return ++internal_sequence_; }) {}

Queue::Queue(Sequencer sequencer) : sequencer_(std::move(sequencer)) {}

PostResult Queue::post(Message msg) {
    std::lock_guard<std::mutex> lock(mutex_);
    return post_locked(std::move(msg));
}

PostResult Queue::post_locked(Message msg) {
    const auto idx = lane_index(msg.lane);
    auto& lane = lanes_[idx];
    auto& ctr = counters_[idx];

    // §4.3.3 step 2: during shutdown admission only lane 0 accepts work.
    if (shutdown_admission_ && msg.lane != Lane::Lifecycle) {
        return PostResult::Rejected;
    }

    // Coalescing: a pending message with the same key absorbs the new one
    // (Table 4.7; lifecycle intents merge with added metadata — represented
    // here by absorbing the duplicate into the in-flight request).
    if (!msg.coalesce_key.empty()) {
        for (auto& pending : lane) {
            if (pending.coalesce_key == msg.coalesce_key) {
                if (msg.replace_on_coalesce) {
                    pending.fn = std::move(msg.fn);
                    pending.replace_on_coalesce = true;
                }
                ++ctr.coalesced;
                return PostResult::Coalesced;
            }
        }
    }

    const std::size_t cap = lane_capacity(msg.lane);

    if (lane.size() >= cap) {
        switch (msg.lane) {
        case Lane::Lifecycle:
            // Never dropped, never blocked: a full lane collapses further
            // posts into the in-flight lifecycle action; the reserved
            // emergency slot always admits terminal-restoration requests.
            if (msg.emergency && lane.size() < cap + 1) {
                break; // use the reserved emergency slot
            }
            ++ctr.overflow_collapsed;
            note_lifecycle_overflow_locked(std::move(msg.coalesce_key));
            return PostResult::OverflowCollapsed;
        case Lane::Input:
        case Lane::Provider:
            // Coalescible classes drop-oldest with counting; non-coalescible
            // overflow applies backpressure — the poster is rejected and
            // must retry (the queue never blocks).
            if (!msg.coalesce_key.empty()) {
                lane.pop_front();
                ++ctr.dropped;
                break;
            }
            return PostResult::Rejected;
        case Lane::Timer:
            // Coalesce by timer id (handled above); never an unbounded
            // backlog — distinct timers beyond capacity are rejected.
            return PostResult::Rejected;
        case Lane::Internal:
            // Coalesce (handled above); semantically distinct messages are
            // never dropped, so the poster is rejected and must retry.
            return PostResult::Rejected;
        }
    }

    msg.sequence = sequencer_();
    lane.push_back(std::move(msg));
    ++ctr.accepted;
    return PostResult::Accepted;
}

void Queue::note_lifecycle_overflow_locked(std::string intent) {
    if (intent.empty()) {
        intent = kUnspecifiedLifecycleIntent;
    }
    for (auto& diagnostic : pending_overflow_diagnostics_) {
        if (diagnostic.collapsed_intent == intent) {
            increment_saturating(diagnostic.collapsed_count);
            return;
        }
    }
    if (pending_overflow_diagnostics_.size() <
        kMaxPendingOverflowDiagnostics) {
        pending_overflow_diagnostics_.push_back(
            QueueOverflowDiagnostic{Lane::Lifecycle, std::move(intent), 1});
        return;
    }
    for (auto& diagnostic : pending_overflow_diagnostics_) {
        if (diagnostic.collapsed_intent == kAdditionalLifecycleIntents) {
            increment_saturating(diagnostic.collapsed_count);
            return;
        }
    }
    // The final slot becomes a bounded aggregate if all 64 slots were
    // consumed by distinct hostile intent strings before the writer drained.
    auto& diagnostic = pending_overflow_diagnostics_.back();
    diagnostic.collapsed_intent = kAdditionalLifecycleIntents;
    increment_saturating(diagnostic.collapsed_count);
}

void Queue::deliver_overflow_diagnostics() {
    std::vector<QueueOverflowDiagnostic> diagnostics;
    std::vector<OverflowObserverEntry> observers;
    {
        std::lock_guard<std::mutex> lock(mutex_);
        if (pending_overflow_diagnostics_.empty() ||
            overflow_observers_.empty()) {
            return;
        }
        diagnostics.swap(pending_overflow_diagnostics_);
        observers = overflow_observers_;
    }
    for (const auto& diagnostic : diagnostics) {
        for (const auto& entry : observers) {
            entry.observer(diagnostic);
        }
    }
}

std::size_t Queue::drain(std::size_t budget) {
    std::size_t executed = 0;

    if (budget > 0) {
        deliver_overflow_diagnostics();
    }

    // Lane 0 drains completely and preempts all other lanes (Table 4.7).
    while (executed < budget) {
        Message msg;
        {
            std::lock_guard<std::mutex> lock(mutex_);
            auto& lane = lanes_[0];
            if (lane.empty()) {
                break;
            }
            msg = std::move(lane.front());
            lane.pop_front();
        }
        if (msg.fn) {
            msg.fn();
        }
        ++executed;
    }

    // A lane-0 shutdown action may engage admission while it is executing.
    // Never run stale input/provider/timer/internal callbacks afterward.
    if (shutdown_admission() || runtime_suspended()) {
        return executed;
    }

    // Lanes 1–4 in strict lane-priority order with per-lane batch caps.
    // Input-lane latency interleave (AVUI-RUN-009; parity with the Python
    // realization): before each non-input message, dispatch one pending
    // input message when present. Under sustained provider floods this
    // bounds an input probe's wait to a single provider callback instead
    // of a full drain cycle, without changing lane priorities or
    // admission rules.
    for (std::size_t li = 1; li < kLaneCount && executed < budget; ++li) {
        std::size_t lane_done = 0;
        const std::size_t cap = lane_batch_cap(static_cast<Lane>(li));
        while (lane_done < cap && executed < budget) {
            if (li != static_cast<std::size_t>(Lane::Input) &&
                executed < budget) {
                Message quick;
                {
                    std::lock_guard<std::mutex> lock(mutex_);
                    auto& input_lane = lanes_[static_cast<std::size_t>(
                        Lane::Input)];
                    if (!input_lane.empty()) {
                        quick = std::move(input_lane.front());
                        input_lane.pop_front();
                    }
                }
                if (quick.fn) {
                    quick.fn();
                    ++executed;
                }
            }
            Message msg;
            {
                std::lock_guard<std::mutex> lock(mutex_);
                auto& lane = lanes_[li];
                if (lane.empty()) {
                    break;
                }
                msg = std::move(lane.front());
                lane.pop_front();
            }
            if (msg.fn) {
                msg.fn();
            }
            ++lane_done;
            ++executed;
        }
    }
    return executed;
}

void Queue::set_shutdown_admission(bool engaged) {
    std::lock_guard<std::mutex> lock(mutex_);
    shutdown_admission_ = engaged;
}

bool Queue::shutdown_admission() const {
    std::lock_guard<std::mutex> lock(mutex_);
    return shutdown_admission_;
}

void Queue::set_runtime_suspended(bool suspended) {
    std::lock_guard<std::mutex> lock(mutex_);
    runtime_suspended_ = suspended;
}

bool Queue::runtime_suspended() const {
    std::lock_guard<std::mutex> lock(mutex_);
    return runtime_suspended_;
}

QueueCounters Queue::counters(Lane lane) const {
    std::lock_guard<std::mutex> lock(mutex_);
    return counters_[lane_index(lane)];
}

std::size_t Queue::depth(Lane lane) const {
    std::lock_guard<std::mutex> lock(mutex_);
    return lanes_[lane_index(lane)].size();
}

std::size_t Queue::total_depth() const {
    std::lock_guard<std::mutex> lock(mutex_);
    std::size_t total = 0;
    for (const auto& lane : lanes_) {
        total += lane.size();
    }
    return total;
}

std::size_t Queue::discard_non_lifecycle() {
    std::lock_guard<std::mutex> lock(mutex_);
    std::size_t discarded = 0;
    for (std::size_t index = 1; index < kLaneCount; ++index) {
        discarded += lanes_[index].size();
        lanes_[index].clear();
    }
    return discarded;
}

void Queue::note_missed_ticks(std::uint64_t count) {
    std::lock_guard<std::mutex> lock(mutex_);
    counters_[lane_index(Lane::Timer)].missed += count;
}

Queue::OverflowObserverId
Queue::add_overflow_observer(OverflowObserver observer) {
    if (!observer) {
        throw std::invalid_argument("overflow observer must be callable");
    }
    std::lock_guard<std::mutex> lock(mutex_);
    const OverflowObserverId id = ++next_overflow_observer_id_;
    overflow_observers_.push_back(
        OverflowObserverEntry{id, std::move(observer)});
    return id;
}

bool Queue::remove_overflow_observer(OverflowObserverId id) {
    std::lock_guard<std::mutex> lock(mutex_);
    for (auto it = overflow_observers_.begin();
         it != overflow_observers_.end(); ++it) {
        if (it->id == id) {
            overflow_observers_.erase(it);
            return true;
        }
    }
    return false;
}

} // namespace avui
