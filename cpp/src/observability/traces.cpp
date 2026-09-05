// The trace/correlation signal of Table 14.20 — see traces.hpp.
#include <avui/observability/traces.hpp>

#include <cstdio>
#include <map>

#include <avui/observability/logs.hpp>

namespace avui::observability {
namespace {

constexpr std::string_view kStageNames[] = {
    "raw_input",      "normalized_event", "target_path", "command",
    "state_change",   "invalidation",     "layout",      "paint",
    "backend_commit",
};

constexpr TraceStage kStageValues[] = {
    TraceStage::RawInput,      TraceStage::NormalizedEvent,
    TraceStage::TargetPath,    TraceStage::Command,
    TraceStage::StateChange,   TraceStage::Invalidation,
    TraceStage::Layout,        TraceStage::Paint,
    TraceStage::BackendCommit,
};

int stage_order(TraceStage stage) { return static_cast<int>(stage); }

} // namespace

std::string_view to_string(TraceStage stage) {
  return kStageNames[static_cast<std::size_t>(stage)];
}

TraceStage trace_stage_from_string(std::string_view text) {
  for (std::size_t index = 0; index < 9; ++index) {
    if (kStageNames[index] == text) {
      return kStageValues[index];
    }
  }
  throw ObservabilityError("trace stage must be a closed TraceStage name");
}

TraceContext TraceContext::advance(TraceStage next) const {
  if (stage.has_value() && stage_order(next) <= stage_order(*stage)) {
    throw ObservabilityError(
        "trace stages must advance along the pipeline chain");
  }
  TraceContext advanced;
  advanced.trace_id = trace_id;
  advanced.stage = next;
  return advanced;
}

std::string prepare_trace_id(std::string_view trace_id) {
  if (trace_id.empty() || trace_id.find('\0') != std::string_view::npos) {
    throw ObservabilityError("trace id must be non-empty text without NUL");
  }
  if (trace_id.size() > kTraceIdMaxBytes) {
    throw ObservabilityError("trace id exceeds the closed carrier bound");
  }
  const std::string bounded =
      sanitize_single_line(trace_id, kTraceIdMaxBytes, "trace id");
  if (bounded.empty()) {
    throw ObservabilityError(
        "trace id must contain at least one retained character");
  }
  return bounded;
}

TraceBuffer::TraceBuffer(std::size_t capacity, int sample_rate,
                         const data::Redactor &redactor)
    : capacity_(capacity), sample_rate_(sample_rate), redactor_(redactor) {
  if (capacity == 0 || capacity > kMaxTraceBufferCapacity) {
    throw ObservabilityError(
        "trace buffer capacity is outside the closed domain [1, 65536]");
  }
  if (sample_rate < 1 || sample_rate > kMaxSampleRate) {
    throw ObservabilityError("trace sample rate is outside the closed domain");
  }
}

std::pair<bool, std::uint64_t>
TraceBuffer::record(const TraceContext &context, std::int64_t timestamp_ms,
                    const nlohmann::json &fields) {
  if (!context.stage.has_value()) {
    throw ObservabilityError("trace records require an advanced context stage");
  }
  const std::uint64_t sequence = [&] {
    const std::lock_guard<std::mutex> lock(mutex_);
    return ++sequence_;
  }();
  if (sample_rate_ > 1 &&
      sequence % static_cast<std::uint64_t>(sample_rate_) != 1) {
    return {false, 0};
  }
  auto [prepared, overflow] =
      prepare_log_fields(fields, redactor_, kLogFieldKeyMaxBytes,
                         kLogFieldValueMaxBytes, kLogFieldCountMax);
  static_cast<void>(overflow); // visible field overflow is not retained
  TraceEntry entry;
  entry.trace_id = context.trace_id;
  entry.stage = *context.stage;
  entry.timestamp_ms = timestamp_ms;
  entry.sequence = sequence;
  entry.fields = std::move(prepared);
  std::uint64_t evicted = 0;
  {
    const std::lock_guard<std::mutex> lock(mutex_);
    const std::size_t before = entries_.size();
    entries_.push_back(std::move(entry));
    if (entries_.size() > capacity_) {
      entries_.pop_front();
    }
    evicted = before + 1 - entries_.size();
  }
  return {true, evicted};
}

std::vector<TraceEntry> TraceBuffer::entries() const {
  const std::lock_guard<std::mutex> lock(mutex_);
  return {entries_.begin(), entries_.end()};
}

std::size_t TraceBuffer::size() const {
  const std::lock_guard<std::mutex> lock(mutex_);
  return entries_.size();
}

TraceIdSource make_sequenced_trace_id_source(std::uint64_t start) {
  return [state = start]() mutable {
    const std::uint64_t value = state;
    state += 1;
    // "trc_" + 12 hex digits, matching the Python realization's
    // Schema 11.2-compatible identifier width exactly.
    char buffer[4 + 12 + 1] = {0};
    std::snprintf(buffer, sizeof(buffer), "trc_%012llx",
                  static_cast<unsigned long long>(value));
    return std::string(buffer);
  };
}

} // namespace avui::observability
