// Streaming primitives implementation — §7.5.3 (AVUI-DAT-029).
#include <avui/data/streaming.hpp>

#include <algorithm>
#include <cmath>
#include <iterator>
#include <limits>
#include <stdexcept>

#include <avui/data/parsers.hpp>
#include <avui/text/utf8.hpp>

namespace avui::data {

namespace {

constexpr std::size_t kMaximumReorderWindow = 4096;
constexpr std::size_t kMaximumJsonDepth = 64;
constexpr std::size_t kMaximumJsonNodes = 100'000;
constexpr std::size_t kMaximumSequenceFieldBytes = 256;
constexpr std::size_t kStreamInputChunk = 64 * 1024;

bool add_bytes(std::size_t amount, std::size_t maximum,
               std::size_t& bytes) noexcept {
    if (bytes > maximum || amount > maximum - bytes) {
        return false;
    }
    bytes += amount;
    return true;
}

bool add_json_string_bytes(std::string_view value, std::size_t maximum,
                           std::size_t& bytes) {
    if (!text::is_valid_utf8(value) || !add_bytes(2, maximum, bytes)) {
        return false;
    }
    for (const unsigned char character : value) {
        std::size_t amount = 1;
        if (character == '"' || character == '\\' || character == '\b' ||
            character == '\f' || character == '\n' || character == '\r' ||
            character == '\t') {
            amount = 2;
        } else if (character < 0x20) {
            amount = 6;
        }
        if (!add_bytes(amount, maximum, bytes)) {
            return false;
        }
    }
    return true;
}

bool bounded_stream_json(const nlohmann::json& value, std::size_t depth,
                         std::size_t maximum, std::size_t& nodes,
                         std::size_t& bytes) {
    if (depth > kMaximumJsonDepth || ++nodes > kMaximumJsonNodes) {
        return false;
    }
    if (value.is_null()) {
        return add_bytes(4, maximum, bytes);
    }
    if (value.is_boolean()) {
        return add_bytes(value.get<bool>() ? 4 : 5, maximum, bytes);
    }
    if (value.is_number_integer() || value.is_number_unsigned()) {
        return add_bytes(value.dump().size(), maximum, bytes);
    }
    if (value.is_number_float()) {
        return std::isfinite(value.get<double>()) &&
               add_bytes(value.dump().size(), maximum, bytes);
    }
    if (value.is_string()) {
        return add_json_string_bytes(value.get_ref<const std::string&>(),
                                     maximum, bytes);
    }
    if (value.is_array()) {
        if (!add_bytes(2, maximum, bytes)) {
            return false;
        }
        std::size_t index = 0;
        for (const auto& item : value) {
            if ((index++ != 0 && !add_bytes(1, maximum, bytes)) ||
                !bounded_stream_json(item, depth + 1, maximum, nodes, bytes)) {
                return false;
            }
        }
        return true;
    }
    if (value.is_object()) {
        if (!add_bytes(2, maximum, bytes)) {
            return false;
        }
        std::size_t index = 0;
        for (const auto& [key, item] : value.items()) {
            if ((index++ != 0 && !add_bytes(1, maximum, bytes)) ||
                !add_json_string_bytes(key, maximum, bytes) ||
                !add_bytes(1, maximum, bytes) ||
                !bounded_stream_json(item, depth + 1, maximum, nodes, bytes)) {
                return false;
            }
        }
        return true;
    }
    return false;
}

bool bounded_stream_json(const nlohmann::json& value, std::size_t maximum,
                         std::size_t& bytes) {
    std::size_t nodes = 0;
    bytes = 0;
    return bounded_stream_json(value, 0, maximum, nodes, bytes);
}

void require_stream_buffer(const RecordBuffer& buffer, const char* adapter) {
    if (buffer.policy() == EvictionPolicy::Block) {
        throw std::invalid_argument(std::string(adapter) +
                                    " requires a non-blocking buffer policy");
    }
}

bool valid_sequence_field(std::string_view value) {
    return value.size() <= kMaximumSequenceFieldBytes &&
           value.find('\0') == std::string_view::npos &&
           text::is_valid_utf8(value);
}

} // namespace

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
    if (to_seq < from_seq ||
        to_seq - from_seq == std::numeric_limits<std::uint64_t>::max()) {
        throw std::invalid_argument(
            "stream gap must be an ordered uint64 range with a uint64 size");
    }
    return nlohmann::json{{"_gap", true},
                          {"from", from_seq},
                          {"to", to_seq},
                          {"missing", to_seq - from_seq + 1}};
}

bool is_gap_marker(const nlohmann::json& record) {
    if (!record.is_object()) {
        return false;
    }
    const auto marker = record.find("_gap");
    return marker != record.end() && marker->is_boolean() && marker->get<bool>();
}

// --- StreamSequencer ---

StreamSequencer::StreamSequencer() : StreamSequencer(Config{}) {}

StreamSequencer::StreamSequencer(Config config) : config_(config) {
    if (static_cast<std::uint8_t>(config_.policy) >
            static_cast<std::uint8_t>(LatePolicy::DropLate) ||
        config_.reorder_window == 0 ||
        config_.reorder_window > kMaximumReorderWindow ||
        config_.max_record_bytes == 0 ||
        config_.max_record_bytes > kMaximumRecordBytes) {
        throw std::invalid_argument("invalid stream sequencer configuration");
    }
}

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

void StreamSequencer::advance_after(std::uint64_t sequence) {
    if (sequence == std::numeric_limits<std::uint64_t>::max()) {
        expected_ = sequence;
        sequence_exhausted_ = true;
    } else {
        expected_ = sequence + 1;
    }
}

std::vector<nlohmann::json> StreamSequencer::observe(std::uint64_t seq,
                                                     nlohmann::json record) {
    if (finished_) {
        throw std::logic_error("cannot observe a finished stream sequencer");
    }
    if (!record.is_object()) {
        throw std::invalid_argument("stream sequencer record must be an object");
    }
    std::size_t record_bytes = 0;
    if (!bounded_stream_json(record, config_.max_record_bytes, record_bytes)) {
        throw std::invalid_argument(
            "stream sequencer record exceeds exact JSON bounds");
    }
    std::vector<nlohmann::json> out;
    if (!expected_.has_value()) {
        expected_ = seq; // the first observed sequence anchors the stream
    }
    const std::uint64_t expected = *expected_;

    if (!sequence_exhausted_ && seq >= expected) {
        if (seq > expected) {
            // Gap: [expected, seq-1] is missing (§7.5.3).
            if (config_.policy == LatePolicy::ReorderWindow) {
                // Hold it; the missing records may still arrive within the
                // declared bounded window.
                auto [entry, inserted] = window_.emplace(
                    seq, WindowRecord{std::move(record), record_bytes});
                if (!inserted) {
                    ++late_;
                    ++late_dropped_;
                    return out;
                }
                window_bytes_ += entry->second.bytes;
                if (window_.size() >= config_.reorder_window ||
                    window_bytes_ >= kMaximumWindowBytes) {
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
        advance_after(seq);
        out.push_back(std::move(record));
        if (config_.policy == LatePolicy::ReorderWindow) {
            // Drain contiguous buffered successors immediately.
            while (true) {
                const auto it = window_.find(*expected_);
                if (it == window_.end()) {
                    break;
                }
                const std::uint64_t selected = it->first;
                window_bytes_ -= it->second.bytes;
                advance_after(selected);
                ++reordered_;
                out.push_back(std::move(it->second.record));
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
        if (!sequence_exhausted_ && expected_.has_value() && seq > *expected_) {
            auto markers = gap_records(*expected_, seq - 1);
            out.insert(out.end(), std::make_move_iterator(markers.begin()),
                       std::make_move_iterator(markers.end()));
        }
        advance_after(seq);
        ++reordered_;
        out.push_back(std::move(it->second.record));
        window_.erase(it);
    }
    window_bytes_ = 0;
    return out;
}

std::vector<nlohmann::json> StreamSequencer::finish() {
    if (finished_) {
        return {};
    }
    auto output = drain_window();
    finished_ = true;
    return output;
}

// --- LineStreamAdapter ---

LineStreamAdapter::LineStreamAdapter(RecordBuffer buffer)
    : buffer_(std::move(buffer)) {
    require_stream_buffer(buffer_, "line stream adapter");
}

std::size_t LineStreamAdapter::feed(std::string_view bytes) {
    if (finished_) {
        throw std::logic_error("cannot feed a finished line stream adapter");
    }
    // Incremental UTF-8 across chunk boundaries (§7.5.3), then the §7.4.1
    // sanitization stage before any downstream parser (AVUI-DAT-023).
    std::size_t ingested = 0;
    for (std::size_t offset = 0; offset < bytes.size();) {
        const std::size_t size =
            std::min(kStreamInputChunk, bytes.size() - offset);
        const std::string decoded = decoder_.feed(bytes.substr(offset, size));
        ingested += consume_sanitized(sanitizer_.feed(decoded));
        offset += size;
    }
    return ingested;
}

void LineStreamAdapter::finish() {
    if (finished_) {
        return;
    }
    consume_sanitized(sanitizer_.feed(decoder_.finish()));
    consume_sanitized(sanitizer_.finish());
    if (!pending_.empty() && !discarding_oversize_) {
        std::string tail = std::move(pending_);
        pending_.clear();
        if (!tail.empty() && tail.back() == '\r') {
            tail.pop_back();
        }
        if (!tail.empty()) {
            ingest_line(tail);
        }
    }
    pending_.clear();
    discarding_oversize_ = false;
    finished_ = true;
}

void LineStreamAdapter::ingest_line(const std::string& line) {
    buffer_.ingest(nlohmann::json{{"line", line}});
}

std::size_t LineStreamAdapter::append_segment(std::string_view segment) {
    if (segment.empty() || discarding_oversize_) {
        return 0;
    }
    const std::size_t remaining = kMaxRecordBytes - pending_.size();
    if (segment.size() <= remaining) {
        pending_.append(segment);
        return 0;
    }
    std::size_t cut = remaining;
    while (cut > 0 && cut < segment.size() &&
           (static_cast<unsigned char>(segment[cut]) & 0xC0u) == 0x80u) {
        --cut;
    }
    pending_.append(segment.substr(0, cut));
    if (!pending_.empty() && pending_.back() == '\r') {
        pending_.pop_back();
    }
    buffer_.ingest(nlohmann::json{
        {"line", pending_},
        {"_error", "line exceeds streaming record byte limit"},
        {"_truncated", true},
    });
    pending_.clear();
    discarding_oversize_ = true;
    ++malformed_;
    ++truncated_;
    return 1;
}

std::size_t LineStreamAdapter::consume_sanitized(std::string_view text) {
    std::size_t ingested = 0;
    std::size_t start = 0;
    for (;;) {
        const std::size_t newline = text.find('\n', start);
        const std::size_t end =
            newline == std::string_view::npos ? text.size() : newline;
        ingested += append_segment(text.substr(start, end - start));
        if (newline == std::string_view::npos) {
            return ingested;
        }
        if (discarding_oversize_) {
            discarding_oversize_ = false;
        } else {
            if (!pending_.empty() && pending_.back() == '\r') {
                pending_.pop_back();
            }
            ingest_line(pending_);
            ++ingested;
        }
        pending_.clear();
        start = newline + 1;
    }
}

// --- TokenStreamAdapter ---

TokenStreamAdapter::TokenStreamAdapter(RecordBuffer buffer,
                                       std::int64_t frame_ms)
    : buffer_(std::move(buffer)), frame_ms_(frame_ms) {
    require_stream_buffer(buffer_, "token stream adapter");
    if (frame_ms_ <= 0 || frame_ms_ > 60000) {
        throw std::invalid_argument(
            "token stream frame cadence must be in [1, 60000] ms");
    }
}

void TokenStreamAdapter::validate_now(std::int64_t now_ms) {
    if (now_ms < 0 ||
        (last_now_ms_.has_value() && now_ms < *last_now_ms_)) {
        throw std::invalid_argument(
            "token stream monotonic time must be non-negative and non-decreasing");
    }
    last_now_ms_ = now_ms;
}

void TokenStreamAdapter::feed(std::string_view token_chunk,
                              std::int64_t now_ms) {
    validate_now(now_ms);
    for (std::size_t offset = 0; offset < token_chunk.size();) {
        const std::size_t size =
            std::min(kStreamInputChunk, token_chunk.size() - offset);
        const std::string decoded = decoder_.feed(token_chunk.substr(offset, size));
        append_sanitized(sanitizer_.feed(decoded), now_ms);
        offset += size;
    }
}

bool TokenStreamAdapter::flush_due(std::int64_t now_ms) {
    validate_now(now_ms);
    if (pending_.empty() || now_ms - window_start_ms_ < frame_ms_) {
        return false;
    }
    emit_batch();
    return true;
}

void TokenStreamAdapter::finish(std::int64_t now_ms) {
    validate_now(now_ms);
    append_sanitized(sanitizer_.feed(decoder_.finish()), now_ms);
    append_sanitized(sanitizer_.finish(), now_ms);
    emit_batch();
    decoder_ = text::Utf8Decoder{};
    sanitizer_ = IncrementalParserSanitizer{};
}

void TokenStreamAdapter::append_sanitized(std::string_view text,
                                          std::int64_t now_ms) {
    std::size_t offset = 0;
    while (offset < text.size()) {
        if (pending_.empty()) {
            window_start_ms_ = now_ms;
        }
        const std::size_t room = kBatchBytes - pending_.size();
        std::size_t take = std::min(room, text.size() - offset);
        while (take > 0 && offset + take < text.size() &&
               (static_cast<unsigned char>(text[offset + take]) & 0xC0u) ==
                   0x80u) {
            --take;
        }
        if (take == 0) {
            emit_batch();
            continue;
        }
        pending_.append(text.substr(offset, take));
        offset += take;
        if (pending_.size() >= kBatchBytes ||
            now_ms - window_start_ms_ >= frame_ms_) {
            emit_batch();
        }
    }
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

EventStreamAdapter::EventStreamAdapter(RecordBuffer buffer)
    : buffer_(std::move(buffer)), sequencer_(StreamSequencer::Config{}) {
    require_stream_buffer(buffer_, "event stream adapter");
}

EventStreamAdapter::EventStreamAdapter(
    RecordBuffer buffer, std::string sequence_field,
    StreamSequencer::Config sequencer)
    : buffer_(std::move(buffer)), sequence_field_(std::move(sequence_field)),
      sequencer_(sequencer) {
    require_stream_buffer(buffer_, "event stream adapter");
    if (!valid_sequence_field(sequence_field_)) {
        throw std::invalid_argument(
            "event stream sequence field must be bounded valid text");
    }
}

void EventStreamAdapter::feed_event(nlohmann::json event) {
    if (finished_) {
        throw std::logic_error("cannot feed a finished event stream adapter");
    }
    if (!event.is_object()) {
        ++malformed_;
        return;
    }
    std::size_t record_bytes = 0;
    if (!bounded_stream_json(event, sequencer_.config().max_record_bytes,
                             record_bytes)) {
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
        !(it->is_number_unsigned() || it->is_number_integer())) {
        ++malformed_;
        return;
    }
    std::uint64_t seq = 0;
    if (it->is_number_unsigned()) {
        seq = it->get<std::uint64_t>();
    } else {
        const std::int64_t signed_sequence = it->get<std::int64_t>();
        if (signed_sequence < 0) {
            ++malformed_;
            return;
        }
        seq = static_cast<std::uint64_t>(signed_sequence);
    }
    auto emitted = sequencer_.observe(seq, std::move(event));
    for (auto& record : emitted) {
        buffer_.ingest(std::move(record));
    }
}

void EventStreamAdapter::finish() {
    if (finished_) {
        return;
    }
    auto flushed = sequencer_.finish();
    for (auto& record : flushed) {
        buffer_.ingest(std::move(record));
    }
    finished_ = true;
}

} // namespace avui::data
