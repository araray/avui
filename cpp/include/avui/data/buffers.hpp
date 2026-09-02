// Bounded record buffers — file 06 §7.5.1 Table 7.15 (AVUI-DAT-025/026).
//
// Every record-bearing model holds its records in a bounded buffer:
// configured capacity (default 10 000 records), one eviction policy from
// Table 7.15, a cumulative `dropped` counter, and per-buffer monotonic
// record identity (`seq`) assigned at ingestion — the scroll and selection
// anchor (AVUI-DAT-026: anchoring is by record identity, never index; if
// the anchor itself is evicted the view clamps and displays
// "↑ older data evicted" — the widgets own the marker, this layer owns the
// identity + eviction accounting).
//
// Eviction policies (Table 7.15):
//   drop-oldest (default) — classic ring for log tails / metrics streams
//   drop-newest           — refuse new records once full ("first N errors")
//   block                 — backpressure to the source: ingest reports
//                           would-block; the reader pauses until capacity
//                           frees (file replay, exact processing)
//   summarize             — evicted runs collapse into a synthetic marker
//                           record carrying the count ("… N older rows")
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstddef>
#include <cstdint>
#include <deque>
#include <functional>
#include <optional>
#include <string_view>

#include <nlohmann/json.hpp>

namespace avui::data {

enum class EvictionPolicy : std::uint8_t {
    DropOldest,
    DropNewest,
    Block,
    Summarize,
};

bool eviction_policy_from_string(std::string_view s,
                                 EvictionPolicy& out) noexcept;
const char* to_string(EvictionPolicy p) noexcept;

// One buffered record with its per-buffer monotonic identity (§7.5.1).
struct BufferedRecord {
    std::uint64_t seq = 0;
    nlohmann::json record;
    // Internal provenance; user records that merely contain `_summary: true`
    // must never be mistaken for framework-created eviction markers.
    bool synthetic_summary = false;
};

enum class IngestResult : std::uint8_t {
    Appended,             // fits without eviction
    AppendedWithEviction, // oldest evicted (drop-oldest / summarize)
    RefusedFull,          // drop-newest: new record refused, dropped counted
    WouldBlock,           // block: no capacity; source must pause and retry
};

class RecordBuffer {
  public:
    static constexpr std::size_t kDefaultCapacity = 10000; // §7.5.1
    static constexpr std::size_t kMaxCapacity = 1'000'000;

    explicit RecordBuffer(std::size_t capacity = kDefaultCapacity,
                          EvictionPolicy policy = EvictionPolicy::DropOldest);

    std::size_t capacity() const { return capacity_; }
    EvictionPolicy policy() const { return policy_; }

    // Ingest one record: assigns the next per-buffer seq, applies the
    // eviction policy when full, and maintains the `dropped` counter
    // (AVUI-DAT-025: silent data loss MUST NOT occur).
    IngestResult ingest(nlohmann::json record);

    // Free capacity (the block-policy companion): a consumer has taken the
    // oldest `n` records off the buffer; returns how many were removed.
    std::size_t consume_oldest(std::size_t n);
    bool erase_at(std::size_t index);
    void clear();

    // Collection-model maintenance preserves each retained record's sequence
    // while changing only presentation order.
    void stable_sort(const std::function<bool(const nlohmann::json&,
                                              const nlohmann::json&)>& less);

    // Upsert-in-place (Table 7.13, M3d): replaces the record at `index`
    // while preserving its seq and buffer position, so scroll/selection
    // anchors keyed on record identity survive the refresh (AVUI-DAT-031).
    void replace_at(std::size_t index, nlohmann::json record) {
        records_.at(index).record = std::move(record);
    }

    std::size_t size() const { return records_.size(); }
    bool empty() const { return records_.empty(); }
    const BufferedRecord& at(std::size_t index) const { return records_[index]; }
    const BufferedRecord& front() const { return records_.front(); }
    const BufferedRecord& back() const { return records_.back(); }

    // Scroll anchoring (AVUI-DAT-026): locate a record by identity.
    std::optional<std::size_t> find_by_seq(std::uint64_t seq) const;
    bool contains_seq(std::uint64_t seq) const;

    std::uint64_t dropped() const { return dropped_; }
    std::uint64_t ingested() const { return ingested_; }
    // Total records collapsed into the summarize marker (Table 7.15).
    std::uint64_t summarized() const { return summarized_; }
    // The next seq ingest() will assign (buffer identity domain).
    std::uint64_t next_seq() const { return next_seq_; }

  private:
    void evict_oldest();

    std::size_t capacity_;
    EvictionPolicy policy_;
    std::deque<BufferedRecord> records_;
    std::uint64_t next_seq_ = 0;
    std::uint64_t dropped_ = 0;
    std::uint64_t ingested_ = 0;
    std::uint64_t summarized_ = 0;
    bool sequence_ordered_ = true;
};

// The summarize-policy synthetic marker record (Table 7.15: "… N older
// rows", carrying the count).
nlohmann::json make_summary_marker(std::uint64_t evicted_count);
bool is_summary_marker(const nlohmann::json& record);

} // namespace avui::data
