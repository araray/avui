// The end-to-end backpressure chain — file 06 §7.5.2 Table 7.16
// (AVUI-DAT-027/028).
//
// Five bounded stages, each with a declared overflow behavior:
//   1. Read    — LineBatcher: readers batch lines into groups of 512 lines
//                or 50 ms, whichever first; the reader never emits per-line
//                messages (implemented here).
//   2. Buffer  — the §7.5.1 bounded RecordBuffer (buffers.hpp).
//   3. Queue   — runtime queue lane 2 (1024 messages, lane-2 coalescing);
//                normative in file 03 Table 4.7, cited here only.
//   4. Binding — the per-binding bounded queue (depth 64 envelopes) with
//                declared overflow policy (coalesce-latest / drop-oldest /
//                pause-upstream) and update mode; implemented here as the
//                standalone component the M3d binding layer fronts.
//   5. Render  — the frame cap at target_fps (file 04 §5.2.5): a widget
//                receiving 50 deltas between frames paints once; owned by
//                the frame pipeline, cited here only.
//
// The degradation law (AVUI-DAT-027): under sustained overload the system
// shows the most recent N records and reports M dropped — memory never
// grows without bound, the frame pipeline never blocks, quit stays
// responsive.
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstddef>
#include <cstdint>
#include <deque>
#include <functional>
#include <string>
#include <vector>

#include <avui/data/sample.hpp>

namespace avui::data {

// --- Stage 1: read batching (Table 7.16) ---
//
// Batches lines into groups: 512 lines or 50 ms, whichever first. The
// caller drives time-based flushes via tick(now) (the streaming provider
// uses the worker's monotonic clock; tests use virtual time).
class LineBatcher {
  public:
    static constexpr std::size_t kMaxLines = 512;   // Table 7.16 stage 1
    static constexpr std::int64_t kMaxWindowMs = 50;

    using BatchSink = std::function<void(std::vector<std::string> batch)>;

    explicit LineBatcher(BatchSink sink) : sink_(std::move(sink)) {}

    void feed(std::string line, std::int64_t now_ms);
    // Time-based flush: emits when the oldest pending line is ≥ 50 ms old.
    void tick(std::int64_t now_ms);
    // Unconditional flush (end of stream).
    void flush();

    std::size_t pending() const { return lines_.size(); }
    std::uint64_t batches() const { return batches_; }
    std::uint64_t lines() const { return lines_total_; }
    std::uint64_t size_flushes() const { return size_flushes_; }
    std::uint64_t time_flushes() const { return time_flushes_; }

  private:
    void emit(bool by_size);

    BatchSink sink_;
    std::vector<std::string> lines_;
    std::int64_t window_start_ms_ = 0;
    std::uint64_t batches_ = 0;
    std::uint64_t lines_total_ = 0;
    std::uint64_t size_flushes_ = 0;
    std::uint64_t time_flushes_ = 0;
};

// --- Stage 4: the per-binding bounded queue (Table 7.16, AVUI-DAT-028) ---

// Overflow policies for a full binding queue.
enum class BindingOverflow : std::uint8_t {
    CoalesceLatest, // scalar default: replace the pending newest envelope
    DropOldest,     // evict the oldest queued envelope, counted
    PauseUpstream,  // where the provider supports flow control: the push is
                    // refused and the caller pauses acquisition
};

bool binding_overflow_from_string(std::string_view s,
                                  BindingOverflow& out) noexcept;

// Delivery modes of Table 7.16 stage 4.
enum class UpdateMode : std::uint8_t {
    LatestValue,  // scalar default: only the newest envelope is delivered
    EverySample,  // every envelope is queued
    SampleEveryN, // every Nth envelope is queued (others counted)
    Window,       // aggregate up to `window` envelopes per delivery
};

bool update_mode_from_string(std::string_view s, UpdateMode& out) noexcept;

struct BindingQueueConfig {
    std::size_t depth = 64; // Table 7.16 stage 4 default
    BindingOverflow overflow = BindingOverflow::CoalesceLatest;
    UpdateMode mode = UpdateMode::LatestValue;
    std::uint32_t sample_n = 1;  // SampleEveryN
    std::size_t window = 16;     // Window aggregation size
};

enum class BindingPush : std::uint8_t {
    Queued,         // envelope queued for delivery
    Coalesced,      // absorbed by coalesce-latest / latest-value
    DroppedOldest,  // an older envelope was evicted to make room
    SkippedSample,  // SampleEveryN: not the Nth sample
    PauseRequested, // PauseUpstream: full; the caller must pause acquisition
};

// The bounded per-binding delivery queue. This is the M3d binding seam:
// bindings own one queue each and pop deliveries on the runtime queue.
class BindingQueue {
  public:
    explicit BindingQueue(BindingQueueConfig config = {});

    BindingPush push(Sample sample);

    // Pop the next delivery. Under Window mode the delivery value is a
    // JSON array of up to `window` envelope values. Returns false when
    // empty.
    bool pop(Sample& out);
    std::size_t size() const { return queue_.size(); }

    const BindingQueueConfig& config() const { return config_; }

    struct Counters {
        std::uint64_t pushed = 0;
        std::uint64_t coalesced = 0;       // coalesce-latest absorptions
        std::uint64_t dropped_oldest = 0;  // drop-oldest evictions
        std::uint64_t pause_requests = 0;  // pause-upstream refusals
        std::uint64_t skipped_samples = 0; // sample-every-N skips
        std::uint64_t delivered = 0;
    };
    const Counters& counters() const { return counters_; }

  private:
    BindingQueueConfig config_;
    std::deque<Sample> queue_;
    Counters counters_;
    std::uint64_t sample_seen_ = 0; // SampleEveryN bookkeeping
};

} // namespace avui::data
