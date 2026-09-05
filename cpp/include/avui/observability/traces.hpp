// The trace/correlation signal of Table 14.20 (AVUI-OBS-003). A bounded
// trace buffer carries correlation IDs threading the closed pipeline stage
// chain (raw input through backend commit), correlatable with the `traceId`
// carriers of the control plane (file 10, Schema 11.2). Trace IDs are
// validated, bounded, and sanitized before entry; high-frequency chains
// support deterministic sampling; the buffer is bounded with visible
// eviction accounting. Sensitive field values never enter the buffer.
//
// Parity contract with python/avui/observability/traces.py: identical stage
// chain and ordering, identical bounds and sampling semantics, identical
// deterministic `trc_`-prefixed identifier generation.
#pragma once

#include <cstdint>
#include <deque>
#include <functional>
#include <mutex>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/data/redaction.hpp>
#include <avui/observability/fields.hpp>

namespace avui::observability {

inline constexpr std::size_t kTraceIdMaxBytes = 256;
inline constexpr std::size_t kDefaultTraceBufferCapacity = 1024;
inline constexpr std::size_t kMaxTraceBufferCapacity = 65536;
inline constexpr int kDefaultTraceSampleRate = 1;
inline constexpr int kMaxSampleRate = 10'000;

// Closed pipeline-stage chain of Table 14.20.
enum class TraceStage : std::uint8_t {
  RawInput,
  NormalizedEvent,
  TargetPath,
  Command,
  StateChange,
  Invalidation,
  Layout,
  Paint,
  BackendCommit,
};

std::string_view to_string(TraceStage stage);
TraceStage trace_stage_from_string(std::string_view text);

// Immutable correlation carrier threading one trace through its stages.
struct TraceContext {
  std::string trace_id;
  std::optional<TraceStage> stage;

  // Return the context moved to a strictly later pipeline stage; throws
  // `ObservabilityError` when `stage` is not a later pipeline stage.
  TraceContext advance(TraceStage next) const;
};

// Validate and bound one correlation ID to the closed carrier domain.
std::string prepare_trace_id(std::string_view trace_id);

struct TraceEntry {
  std::string trace_id;
  TraceStage stage = TraceStage::RawInput;
  std::int64_t timestamp_ms = 0;
  std::uint64_t sequence = 0;
  nlohmann::json fields = nlohmann::json::object(); // bounded sanitized values
};

// Bounded trace buffer with deterministic sampling and eviction accounting.
// Ingestion is thread-safe.
class TraceBuffer {
public:
  explicit TraceBuffer(std::size_t capacity = kDefaultTraceBufferCapacity,
                       int sample_rate = kDefaultTraceSampleRate,
                       const data::Redactor &redactor = data::Redactor());

  std::size_t capacity() const { return capacity_; }
  int sample_rate() const { return sample_rate_; }

  // Record `context`; return (retained, evicted_count). The boolean is
  // false when deterministic sampling removed the entry before retention.
  // Field overflow beyond the closed field bounds is not retained; the
  // prepared entry carries only retained fields.
  std::pair<bool, std::uint64_t> record(const TraceContext &context,
                                        std::int64_t timestamp_ms,
                                        const nlohmann::json &fields);

  std::vector<TraceEntry> entries() const;
  std::size_t size() const;

private:
  std::size_t capacity_;
  int sample_rate_;
  data::Redactor redactor_;
  mutable std::mutex mutex_;
  std::deque<TraceEntry> entries_;
  std::uint64_t sequence_ = 0;
};

using TraceIdSource = std::function<std::string()>;

// Deterministic `trc_`-prefixed generator; Schema 11.2-compatible width.
TraceIdSource make_sequenced_trace_id_source(std::uint64_t start = 1);

} // namespace avui::observability
