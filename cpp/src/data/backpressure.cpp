// Backpressure chain implementation — Table 7.16 (AVUI-DAT-027/028).
#include <avui/data/backpressure.hpp>

#include <stdexcept>
#include <utility>

namespace avui::data {

// --- LineBatcher (stage 1) ---

void LineBatcher::feed(std::string line, std::int64_t now_ms) {
    if (lines_.empty()) {
        window_start_ms_ = now_ms;
    }
    lines_.push_back(std::move(line));
    ++lines_total_;
    if (lines_.size() >= kMaxLines) {
        emit(true);
    }
}

void LineBatcher::tick(std::int64_t now_ms) {
    if (!lines_.empty() && now_ms - window_start_ms_ >= kMaxWindowMs) {
        emit(false);
    }
}

void LineBatcher::flush() {
    if (!lines_.empty()) {
        emit(false);
    }
}

void LineBatcher::emit(bool by_size) {
    std::vector<std::string> batch;
    batch.swap(lines_);
    ++batches_;
    if (by_size) {
        ++size_flushes_;
    } else {
        ++time_flushes_;
    }
    sink_(std::move(batch));
}

// --- BindingQueue (stage 4) ---

bool binding_overflow_from_string(std::string_view s,
                                  BindingOverflow& out) noexcept {
    static constexpr std::pair<std::string_view, BindingOverflow> kNames[] = {
        {"coalesce-latest", BindingOverflow::CoalesceLatest},
        {"drop-oldest", BindingOverflow::DropOldest},
        {"pause-upstream", BindingOverflow::PauseUpstream},
    };
    for (const auto& [name, p] : kNames) {
        if (s == name) {
            out = p;
            return true;
        }
    }
    return false;
}

bool update_mode_from_string(std::string_view s, UpdateMode& out) noexcept {
    static constexpr std::pair<std::string_view, UpdateMode> kNames[] = {
        {"latest-value", UpdateMode::LatestValue},
        {"every-sample", UpdateMode::EverySample},
        {"sample-every-N", UpdateMode::SampleEveryN},
        {"window", UpdateMode::Window},
    };
    for (const auto& [name, m] : kNames) {
        if (s == name) {
            out = m;
            return true;
        }
    }
    return false;
}

BindingQueue::BindingQueue(BindingQueueConfig config)
    : config_(config) {
    if (config_.depth == 0) {
        throw std::invalid_argument("BindingQueue depth must be positive");
    }
    if (config_.sample_n == 0) {
        throw std::invalid_argument("BindingQueue sample_n must be positive");
    }
}

BindingPush BindingQueue::push(Sample sample) {
    ++counters_.pushed;
    // Update mode first (Table 7.16 stage 4 delivery selection).
    switch (config_.mode) {
    case UpdateMode::LatestValue:
        // Scalar default: only the newest envelope is ever pending.
        if (!queue_.empty()) {
            queue_.back() = std::move(sample);
            ++counters_.coalesced;
            return BindingPush::Coalesced;
        }
        queue_.push_back(std::move(sample));
        return BindingPush::Queued;
    case UpdateMode::SampleEveryN:
        ++sample_seen_;
        if (sample_seen_ % config_.sample_n != 0) {
            ++counters_.skipped_samples;
            return BindingPush::SkippedSample;
        }
        break;
    case UpdateMode::EverySample:
    case UpdateMode::Window:
        break;
    }
    if (queue_.size() < config_.depth) {
        queue_.push_back(std::move(sample));
        return BindingPush::Queued;
    }
    // Full queue: the declared overflow policy applies (AVUI-DAT-028).
    switch (config_.overflow) {
    case BindingOverflow::CoalesceLatest:
        queue_.back() = std::move(sample);
        ++counters_.coalesced;
        return BindingPush::Coalesced;
    case BindingOverflow::DropOldest:
        queue_.pop_front();
        queue_.push_back(std::move(sample));
        ++counters_.dropped_oldest;
        return BindingPush::DroppedOldest;
    case BindingOverflow::PauseUpstream:
        // Refused; the provider pauses acquisition where it supports flow
        // control (Table 7.16 stage 4).
        ++counters_.pause_requests;
        return BindingPush::PauseRequested;
    }
    return BindingPush::PauseRequested;
}

bool BindingQueue::pop(Sample& out) {
    if (queue_.empty()) {
        return false;
    }
    if (config_.mode == UpdateMode::Window) {
        // The owning Binding schedules one pop per declared time window, so
        // every envelope pending here belongs to the same aggregation.
        Sample front = std::move(queue_.front());
        queue_.pop_front();
        nlohmann::json batch = nlohmann::json::array();
        batch.push_back(std::move(front.value));
        while (!queue_.empty()) {
            batch.push_back(std::move(queue_.front().value));
            queue_.pop_front();
        }
        front.value = std::move(batch);
        out = std::move(front);
        ++counters_.delivered;
        return true;
    }
    out = std::move(queue_.front());
    queue_.pop_front();
    ++counters_.delivered;
    return true;
}

} // namespace avui::data
