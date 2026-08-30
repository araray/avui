// Streaming primitives implementation — §7.5.3 (AVUI-DAT-029).
#include <avui/data/streaming.hpp>

#include <iterator>
#include <stdexcept>

#include <avui/data/parsers.hpp>

namespace avui::data {

bool late_policy_from_string(std::string_view s, LatePolicy& out) noexcept {
    static constexpr std::pair<std::string_view, LatePolicy> kNames[] = {
        {"accept-if-newer", LatePolicy::AcceptIfNewer},
        {"reorder-window", LatePolicy::ReorderWindow},
        {"drop-late", LatePolicy::DropLate},
    };
    for (const auto& [name, p] : kNames) {
        if (s == name) {
            out = p;
            return true;
        }
    }
    return false;
}

nlohmann::json make_gap_marker(std::uint64_t from_seq, std::uint64_t to_seq) {
    // Synthetic gap-marker record carrying the missing range (§7.5.3), so a
    // transcript shows "messages lost here" rather than silently omitting.
    return nlohmann::json{{"_gap", true},
                          {"from", from_seq},
                          {"to", to_seq},
                          {"missing", to_seq - from_seq + 1}};
}

bool is_gap_marker(const nlohmann::json& record) {
    return record.is_object() && record.value("_gap", false);
}

// --- StreamSequencer ---

std::vector<nlohmann::json>
StreamSequencer::gap_records(std::uint64_t from, std::uint64_t to) {
    // `from`/`to` are the inclusive missing range.
    std::vector<nlohmann::json> out;
    if (to < from) {
        return out;
    }
    ++gaps_;
    missing_ += to - from + 1;
    if (config_.gap_markers) {
        out.push_back(make_gap_marker(from, to));
    }
    return out;
}

std::vector<nlohmann::json> StreamSequencer::observe(std::uint64_t seq,
                                                     nlohmann::json record) {
    std::vector<nlohmann::json> out;
    if (!expected_.has_value()) {
        expected_ = seq; // the first observed sequence anchors the stream
    }
    const std::uint64_t expected = *expected_;

    if (seq >= expected) {
        if (seq > expected) {
            // Gap: [expected, seq-1] is missing (§7.5.3).
            if (config_.policy == LatePolicy::ReorderWindow) {
                // Hold it; the missing records may still arrive within the
                // declared bounded window.
                window_.emplace(seq, std::move(record));
                if (window_.size() >= config_.reorder_window) {
                    auto flushed = drain_window();
                    out.insert(out.end(),
                               std::make_move_iterator(flushed.begin()),
                               std::make_move_iterator(flushed.end()));
                }
                return out;
            }
            auto markers = gap_records(expected, seq - 1);
            out.insert(out.end(), std::make_move_iterator(markers.begin()),
                       std::make_move_iterator(markers.end()));
        }
        *expected_ = seq + 1;
        out.push_back(std::move(record));
        if (config_.policy == LatePolicy::ReorderWindow) {
            // Drain contiguous buffered successors immediately.
            while (true) {
                const auto it = window_.find(*expected_);
                if (it == window_.end()) {
                    break;
                }
                expected_ = it->first + 1;
                ++reordered_;
                out.push_back(std::move(it->second));
                window_.erase(it);
            }
        }
        return out;
    }

    // Late / out-of-order (seq < expected): one declared policy.
    ++late_;
    switch (config_.policy) {
    case LatePolicy::AcceptIfNewer:
        // Order is advisory: append anyway, counted (§7.5.3).
        out.push_back(std::move(record));
        break;
    case LatePolicy::ReorderWindow:
        // Too old to reorder into place: discard and count.
        ++late_dropped_;
        break;
    case LatePolicy::DropLate:
        ++late_dropped_;
        break;
    }
    return out;
}

std::vector<nlohmann::json> StreamSequencer::drain_window() {
    std::vector<nlohmann::json> out;
    while (!window_.empty()) {
        const auto it = window_.begin();
        const std::uint64_t seq = it->first;
        if (expected_.has_value() && seq > *expected_) {
            auto markers = gap_records(*expected_, seq - 1);
            out.insert(out.end(), std::make_move_iterator(markers.begin()),
                       std::make_move_iterator(markers.end()));
        }
        expected_ = seq + 1;
        ++reordered_;
        out.push_back(std::move(it->second));
        window_.erase(it);
    }
    return out;
}

std::vector<nlohmann::json> StreamSequencer::finish() {
    return drain_window();
}

// --- LineStreamAdapter ---

std::size_t LineStreamAdapter::feed(std::string_view bytes) {
    // Incremental UTF-8 across chunk boundaries (§7.5.3), then the §7.4.1
    // sanitization stage before any downstream parser (AVUI-DAT-023).
    pending_ += sanitizer_.feed(decoder_.feed(bytes));
    std::size_t ingested = 0;
    std::size_t start = 0;
    for (;;) {
        const std::size_t nl = pending_.find('\n', start);
        if (nl == std::string::npos) {
            break;
        }
        std::size_t len = nl - start;
        if (len > 0 && pending_[start + len - 1] == '\r') {
            --len;
        }
        ingest_line(pending_.substr(start, len));
        ++ingested;
        start = nl + 1;
    }
    pending_.erase(0, start);
    return ingested;
}

void LineStreamAdapter::finish() {
    pending_ += sanitizer_.feed(decoder_.finish());
    pending_ += sanitizer_.finish();
    if (!pending_.empty()) {
        std::string tail = std::move(pending_);
        pending_.clear();
        if (!tail.empty() && tail.back() == '\r') {
            tail.pop_back();
        }
        if (!tail.empty()) {
            ingest_line(tail);
        }
    }
}

void LineStreamAdapter::ingest_line(const std::string& line) {
    buffer_.ingest(nlohmann::json{{"line", line}});
}

// --- TokenStreamAdapter ---

TokenStreamAdapter::TokenStreamAdapter(RecordBuffer buffer,
                                       std::int64_t frame_ms)
    : buffer_(std::move(buffer)), frame_ms_(frame_ms) {
    if (frame_ms_ <= 0 || frame_ms_ > 60000) {
        throw std::invalid_argument(
            "token stream frame cadence must be in [1, 60000] ms");
    }
}

void TokenStreamAdapter::feed(std::string_view token_chunk,
                              std::int64_t now_ms) {
    if (pending_.empty()) {
        window_start_ms_ = now_ms;
    }
    pending_ += token_chunk;
    // Render-friendly batching aligned to the frame cadence (§7.5.3).
    if (pending_.size() >= kBatchBytes ||
        now_ms - window_start_ms_ >= frame_ms_) {
        emit_batch();
    }
}

bool TokenStreamAdapter::flush_due(std::int64_t now_ms) {
    if (pending_.empty() || now_ms < window_start_ms_ ||
        now_ms - window_start_ms_ < frame_ms_) {
        return false;
    }
    emit_batch();
    return true;
}

void TokenStreamAdapter::finish(std::int64_t now_ms) {
    (void)now_ms;
    emit_batch();
}

void TokenStreamAdapter::emit_batch() {
    if (pending_.empty()) {
        return;
    }
    ++batches_;
    buffer_.ingest(nlohmann::json{{"text", std::move(pending_)}});
    pending_.clear();
}

// --- EventStreamAdapter ---

void EventStreamAdapter::feed_event(nlohmann::json event) {
    if (!event.is_object()) {
        ++malformed_;
        return;
    }
    if (sequence_field_.empty()) {
        buffer_.ingest(std::move(event));
        return;
    }
    const auto it = event.find(sequence_field_);
    // Accept any non-negative JSON integer: in-memory literals build signed
    // integers while parsed JSON yields unsigned for the same value.
    if (it == event.end() ||
        !(it->is_number_unsigned() || it->is_number_integer()) ||
        it->get<std::int64_t>() < 0) {
        ++malformed_;
        return;
    }
    const std::uint64_t seq = it->get<std::uint64_t>();
    auto emitted = sequencer_.observe(seq, std::move(event));
    for (auto& record : emitted) {
        buffer_.ingest(std::move(record));
    }
}

void EventStreamAdapter::finish() {
    auto flushed = sequencer_.finish();
    for (auto& record : flushed) {
        buffer_.ingest(std::move(record));
    }
}

} // namespace avui::data
