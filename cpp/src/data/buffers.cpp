// Bounded record buffer implementation — Table 7.15 (AVUI-DAT-025/026).
#include <avui/data/buffers.hpp>

#include <algorithm>
#include <stdexcept>
#include <utility>

namespace avui::data {

bool eviction_policy_from_string(std::string_view s,
                                 EvictionPolicy& out) noexcept {
    static constexpr std::pair<std::string_view, EvictionPolicy> kNames[] = {
        {"drop-oldest", EvictionPolicy::DropOldest},
        {"drop-newest", EvictionPolicy::DropNewest},
        {"block", EvictionPolicy::Block},
        {"summarize", EvictionPolicy::Summarize},
    };
    for (const auto& [name, p] : kNames) {
        if (s == name) {
            out = p;
            return true;
        }
    }
    return false;
}

const char* to_string(EvictionPolicy p) noexcept {
    switch (p) {
    case EvictionPolicy::DropOldest: return "drop-oldest";
    case EvictionPolicy::DropNewest: return "drop-newest";
    case EvictionPolicy::Block:      return "block";
    case EvictionPolicy::Summarize:  return "summarize";
    }
    return "unknown";
}

nlohmann::json make_summary_marker(std::uint64_t evicted_count) {
    // The synthetic marker record of Table 7.15 ("… N older rows").
    return nlohmann::json{{"_summary", true},
                          {"count", evicted_count},
                          {"text", "… " + std::to_string(evicted_count) +
                                       " older rows"}};
}

bool is_summary_marker(const nlohmann::json& record) {
    return record.is_object() && record.value("_summary", false);
}

RecordBuffer::RecordBuffer(std::size_t capacity, EvictionPolicy policy)
    : capacity_(capacity), policy_(policy) {
    if (capacity_ == 0 || capacity_ > kMaxCapacity) {
        throw std::invalid_argument(
            "RecordBuffer capacity must be in [1,1000000]");
    }
    switch (policy_) {
    case EvictionPolicy::DropOldest:
    case EvictionPolicy::DropNewest:
    case EvictionPolicy::Block:
    case EvictionPolicy::Summarize:
        break;
    default:
        throw std::invalid_argument("RecordBuffer eviction policy is invalid");
    }
}

IngestResult RecordBuffer::ingest(nlohmann::json record) {
    ++ingested_;
    if (records_.size() < capacity_) {
        records_.push_back(BufferedRecord{next_seq_++, std::move(record)});
        return IngestResult::Appended;
    }
    switch (policy_) {
    case EvictionPolicy::DropNewest:
        // New records refused once full; the refusal is counted (never
        // silent, AVUI-DAT-025).
        ++dropped_;
        return IngestResult::RefusedFull;
    case EvictionPolicy::Block:
        // Backpressure to the source: the reader pauses until capacity
        // frees via consume_oldest()/clear() (Table 7.15).
        return IngestResult::WouldBlock;
    case EvictionPolicy::DropOldest:
    case EvictionPolicy::Summarize:
        evict_oldest();
        records_.push_back(BufferedRecord{next_seq_++, std::move(record)});
        return IngestResult::AppendedWithEviction;
    }
    return IngestResult::RefusedFull;
}

void RecordBuffer::evict_oldest() {
    // Precondition: records_.size() == capacity_ (called when full).
    if (records_.empty()) {
        return;
    }
    if (policy_ == EvictionPolicy::Summarize && capacity_ >= 2) {
        ++summarized_;
        ++dropped_;
        if (records_.front().synthetic_summary) {
            // A marker already heads the buffer: evict the oldest REAL
            // record behind it and refresh the running count. The marker
            // keeps its original seq (stable anchor, AVUI-DAT-026).
            records_.erase(records_.begin() + 1);
            records_.front().record = make_summary_marker(summarized_);
            return;
        }
        // Evicted runs collapse into ONE synthetic marker at the front
        // (Table 7.15): evict two real records — one summarized into the
        // new marker, one to free the slot the marker itself occupies.
        const std::uint64_t marker_seq = records_.front().seq;
        records_.pop_front();
        records_.pop_front();
        ++dropped_;
        ++summarized_;
        records_.push_front(
            BufferedRecord{marker_seq, make_summary_marker(summarized_), true});
        return;
    }
    // drop-oldest (and the degenerate capacity-1 summarize): plain ring.
    ++dropped_;
    records_.pop_front();
}

std::size_t RecordBuffer::consume_oldest(std::size_t n) {
    const std::size_t take = n < records_.size() ? n : records_.size();
    for (std::size_t i = 0; i < take; ++i) {
        records_.pop_front();
    }
    return take;
}

bool RecordBuffer::erase_at(std::size_t index) {
    if (index >= records_.size()) {
        return false;
    }
    records_.erase(records_.begin() + static_cast<std::ptrdiff_t>(index));
    return true;
}

void RecordBuffer::stable_sort(
    const std::function<bool(const nlohmann::json&,
                             const nlohmann::json&)>& less) {
    std::stable_sort(records_.begin(), records_.end(),
                     [&less](const BufferedRecord& left,
                             const BufferedRecord& right) {
                         return less(left.record, right.record);
                     });
    if (records_.size() > 1) {
        sequence_ordered_ = false;
    }
}

void RecordBuffer::clear() {
    records_.clear();
    sequence_ordered_ = true;
}

std::optional<std::size_t>
RecordBuffer::find_by_seq(std::uint64_t seq) const {
    if (!sequence_ordered_) {
        for (std::size_t index = 0; index < records_.size(); ++index) {
            if (records_[index].seq == seq) {
                return index;
            }
        }
        return std::nullopt;
    }
    // seq is monotonic in buffer order: binary search.
    std::size_t lo = 0, hi = records_.size();
    while (lo < hi) {
        const std::size_t mid = (lo + hi) / 2;
        if (records_[mid].seq < seq) {
            lo = mid + 1;
        } else {
            hi = mid;
        }
    }
    if (lo < records_.size() && records_[lo].seq == seq) {
        return lo;
    }
    return std::nullopt;
}

bool RecordBuffer::contains_seq(std::uint64_t seq) const {
    return find_by_seq(seq).has_value();
}

} // namespace avui::data
