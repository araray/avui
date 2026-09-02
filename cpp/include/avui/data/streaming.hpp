// Streaming primitives — file 06 §7.5.3 (AVUI-DAT-029). Agent transcripts,
// tail-followed logs, and socket feeds share one streaming substrate: three
// adapter types normalize upstream shapes into the envelope stream of
// Schema 7.1, and ALL sit behind the §7.5.1 bounded buffer and the §7.5.2
// backpressure chain — none is exempt.
//
//   * token adapters  — partial-completion chunks coalesced into
//     render-friendly batches aligned to the frame cadence
//   * line adapters   — newline-delimited records with incremental UTF-8
//     decoding across chunk boundaries
//   * event adapters  — already-structured event objects
//
// Ordering policy is explicit: each stream declares a sequence source; gap
// detection compares consecutive sequence numbers — a gap increments the
// `sequence_gaps` counter and optionally inserts a synthetic gap-marker
// record carrying the missing range, so a transcript shows "messages lost
// here" rather than silently omitting them. Late/out-of-order data follows
// one declared policy per stream: accept-if-newer / reorder-window /
// drop-late, with drops counted.
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstdint>
#include <map>
#include <optional>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/data/buffers.hpp>
#include <avui/data/parsers.hpp>
#include <avui/text/utf8.hpp>

namespace avui::data {

// Late/out-of-order policy of §7.5.3.
enum class LatePolicy : std::uint8_t {
    AcceptIfNewer, // append; order is advisory (late records still append,
                   // counted) — see StreamSequencer notes
    ReorderWindow, // buffer up to a declared bounded window, then flush in
                   // sequence order
    DropLate,      // discard and count
};

bool late_policy_from_string(std::string_view s, LatePolicy& out) noexcept;

// The synthetic gap-marker record (§7.5.3): carries the missing range.
nlohmann::json make_gap_marker(std::uint64_t from_seq, std::uint64_t to_seq);
bool is_gap_marker(const nlohmann::json& record);

// Sequence-gap detection + late-data policy over a declared sequence source
// (envelope `sequence` or an upstream sequence field). One instance per
// stream.
class StreamSequencer {
  public:
    static constexpr std::size_t kDefaultMaxRecordBytes = 1024 * 1024;
    static constexpr std::size_t kMaximumRecordBytes = 16 * 1024 * 1024;
    static constexpr std::size_t kMaximumWindowBytes = 16 * 1024 * 1024;

    struct Config {
        LatePolicy policy = LatePolicy::AcceptIfNewer;
        std::size_t reorder_window = 64; // ReorderWindow bound
        bool gap_markers = true;         // insert synthetic markers on gaps
        std::size_t max_record_bytes = kDefaultMaxRecordBytes;
    };

    StreamSequencer();
    explicit StreamSequencer(Config config);

    // Observe one record with its sequence number; returns the records to
    // emit, in order (0..n, including synthetic gap markers).
    std::vector<nlohmann::json> observe(std::uint64_t seq,
                                        nlohmann::json record);
    // End of stream: drain the reorder window in sequence order.
    std::vector<nlohmann::json> finish();

    std::uint64_t gaps() const { return gaps_; }          // sequence_gaps
    std::uint64_t late() const { return late_; }          // late records seen
    std::uint64_t late_dropped() const { return late_dropped_; }
    std::uint64_t reordered() const { return reordered_; }
    std::uint64_t missing() const { return missing_; }    // records lost in gaps
    const Config& config() const { return config_; }

  private:
    struct WindowRecord {
        nlohmann::json record;
        std::size_t bytes = 0;
    };

    std::vector<nlohmann::json> gap_records(std::uint64_t from_excl_expected,
                                            std::uint64_t to_incl_last_missing);
    std::vector<nlohmann::json> drain_window();
    void advance_after(std::uint64_t sequence);

    Config config_;
    std::optional<std::uint64_t> expected_; // next in-order sequence
    bool sequence_exhausted_ = false;
    std::map<std::uint64_t, WindowRecord> window_; // ReorderWindow buffer
    std::size_t window_bytes_ = 0;
    std::uint64_t gaps_ = 0;
    std::uint64_t late_ = 0;
    std::uint64_t late_dropped_ = 0;
    std::uint64_t reordered_ = 0;
    std::uint64_t missing_ = 0;
    bool finished_ = false;
};

// --- the three adapters (§7.5.3) ---

// Line adapter: newline-delimited records with incremental UTF-8 decoding
// across chunk boundaries. Each chunk passes the §7.4.1 sanitization stage
// before line extraction (AVUI-DAT-023). Decoder and escape/control-string
// state both span arbitrary feed() boundaries.
class LineStreamAdapter {
  public:
    static constexpr std::size_t kMaxRecordBytes = 1024 * 1024;

    explicit LineStreamAdapter(RecordBuffer buffer);

    // Feed raw bytes; complete sanitized lines are ingested into the
    // bounded buffer. Returns how many lines this call ingested.
    std::size_t feed(std::string_view bytes);
    // End of stream: flush the decoder and any partial final line.
    void finish();

    RecordBuffer& buffer() { return buffer_; }
    const RecordBuffer& buffer() const { return buffer_; }
    std::uint64_t malformed() const { return malformed_; }
    std::uint64_t truncated() const { return truncated_; }

  private:
    void ingest_line(const std::string& line);
    std::size_t append_segment(std::string_view segment);
    std::size_t consume_sanitized(std::string_view text);

    RecordBuffer buffer_;
    text::Utf8Decoder decoder_;
    IncrementalParserSanitizer sanitizer_;
    std::string pending_;
    bool discarding_oversize_ = false;
    std::uint64_t malformed_ = 0;
    std::uint64_t truncated_ = 0;
    bool finished_ = false;
};

// Token adapter: partial-completion chunks coalesced into render-friendly
// batches aligned to the frame cadence (a batch is emitted when
// `frame_ms` elapsed since the first pending token or the accumulated text
// reaches the byte cap). Records are {"text": ...} batch records.
class TokenStreamAdapter {
  public:
    static constexpr std::int64_t kDefaultFrameMs = 33;   // ~30 fps cadence
    static constexpr std::size_t kBatchBytes = 4096;

    explicit TokenStreamAdapter(RecordBuffer buffer,
                                std::int64_t frame_ms = kDefaultFrameMs);

    void feed(std::string_view token_chunk, std::int64_t now_ms);
    // Flush a pending batch once its monotonic frame deadline is due even
    // when the producer has temporarily stopped delivering new chunks.
    bool flush_due(std::int64_t now_ms);
    void finish(std::int64_t now_ms);

    RecordBuffer& buffer() { return buffer_; }
    const RecordBuffer& buffer() const { return buffer_; }
    std::uint64_t batches() const { return batches_; }

  private:
    void validate_now(std::int64_t now_ms);
    void append_sanitized(std::string_view text, std::int64_t now_ms);
    void emit_batch();

    RecordBuffer buffer_;
    std::int64_t frame_ms_;
    text::Utf8Decoder decoder_;
    IncrementalParserSanitizer sanitizer_;
    std::string pending_;
    std::int64_t window_start_ms_ = 0;
    std::optional<std::int64_t> last_now_ms_;
    std::uint64_t batches_ = 0;
};

// Event adapter: already-structured event objects. Optional sequence
// source: when `sequence_field` names an unsigned-integer field of the
// event, the stream runs through the StreamSequencer (gap markers and the
// declared late policy land in the buffer); otherwise events append in
// arrival order.
class EventStreamAdapter {
  public:
    EventStreamAdapter(RecordBuffer buffer);
    EventStreamAdapter(RecordBuffer buffer, std::string sequence_field,
                       StreamSequencer::Config sequencer);

    // Non-object events are counted malformed and dropped (totality).
    void feed_event(nlohmann::json event);
    void finish();

    RecordBuffer& buffer() { return buffer_; }
    const RecordBuffer& buffer() const { return buffer_; }
    const StreamSequencer& sequencer() const { return sequencer_; }
    std::uint64_t malformed() const { return malformed_; }

  private:
    RecordBuffer buffer_;
    std::string sequence_field_;
    StreamSequencer sequencer_;
    std::uint64_t malformed_ = 0;
    bool finished_ = false;
};

} // namespace avui::data
