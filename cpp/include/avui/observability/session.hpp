// The one observability session facade (Table 14.20; AVUI-OBS-001..004).
// Signals originate in the runtime, flow into this bounded session, and are
// projected onto neutral snapshot/query APIs and injected sinks. The session:
//
// * owns the closed log category/level/sampling configuration with one
//   bounded ring per category (default 4,096 entries) and visible eviction,
//   sampling, and suppression accounting;
// * delegates metric collection to the closed `MetricRegistry` (disableable
//   with a zero-retention disabled path);
// * carries correlation/trace identity through the closed pipeline-stage
//   chain with a bounded trace buffer;
// * retains frame stats over a bounded sliding window;
// * performs thread-safe ingestion with writer-owned publication to
//   injected sinks, contained sink failures, and an idempotent close that
//   releases sink owners;
// * never installs an ambient global logger and never writes stdout/stderr.
//
// Parity contract with python/avui/observability/session.py: identical
// configuration grammar and bounds, identical snapshot document
// (`avui.observability/v1`), byte-identical canonical serialization of the
// shared corpus at tests/observability/avui_observability_v1.json.
#pragma once

#include <avui/core/error.hpp>
#include <cstdint>
#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/data/redaction.hpp>
#include <avui/observability/frame_stats.hpp>
#include <avui/observability/logs.hpp>
#include <avui/observability/metrics.hpp>
#include <avui/observability/traces.hpp>

namespace avui {

class Clock; // avui/runtime/scheduler.hpp

} // namespace avui

namespace avui::observability {

inline constexpr std::string_view kObservabilitySchema =
    "avui.observability/v1";

// Domain failure for operations on a closed session (Python: LifecycleError
// with the stable code `observability.closed`).
class ObservabilityClosedError : public Error {
public:
  explicit ObservabilityClosedError(const std::string &operation)
      : Error(
            "avui::observability: observability session is closed", [&] {
          Error::Options options;
          options.code = "observability.closed";
          options.remediation = "Perform the operation from a legal lifecycle state.";
          return options;
      }()),
        operation_(operation) {}

  // Stable structured code (B00 error contract).
  static constexpr std::string_view kCode = "observability.closed";
  const std::string &operation() const { return operation_; }

private:
  std::string operation_;
};

// Validated, closed configuration for one observability session. Validation
// (identical closed domains to the Python realization) runs in `validate()`.
struct ObservabilityConfig {
  std::size_t log_ring_capacity = kDefaultLogRingCapacity;
  LogLevel log_default_level = default_log_level();
  std::map<LogCategory, LogLevel> log_levels;
  std::map<LogCategory, int> log_sampling;
  std::size_t trace_buffer_capacity = kDefaultTraceBufferCapacity;
  int trace_sample_rate = kDefaultTraceSampleRate;
  std::size_t frame_window_capacity = kDefaultFrameWindowCapacity;
  bool metrics_enabled = true;
  std::int64_t metric_window_ms = kDefaultMetricWindowMs;
  std::size_t metric_dimension_values_max = kMaxDimensionValues;

  // Throws `ObservabilityError` when any field is outside its closed domain.
  void validate() const;

  LogLevel level_for(LogCategory category) const;
  int sample_rate_for(LogCategory category) const;
};

// One injected sink. `publish` is writer-owned (only the application writer
// drains retained records); `close` releases the sink's owned resources and
// must be idempotent. Sinks are non-owning: their lifetime must exceed the
// session's unless they are detached by a `close()` before destruction.
class LogSink {
public:
  virtual ~LogSink() = default;
  virtual void publish(const LogRecord &record) = 0;
  virtual void close() {}
};

// One bounded observability pipeline; ingestion is thread-safe. The clock
// and every sink are injected — there is no ambient global logger and no
// stdout/stderr default target. A failing sink is contained as a counted
// stable failure that retains no exception text. `close` is idempotent.
class ObservabilitySession {
public:
  // `clock` defaults to an internal `avui::SystemClock` instance when null.
  explicit ObservabilitySession(
      ObservabilityConfig config = {}, const avui::Clock *clock = nullptr,
      std::vector<LogSink *> sinks = {},
      const data::Redactor &redactor = data::Redactor(),
      TraceIdSource trace_id_source = TraceIdSource());

  ObservabilitySession(const ObservabilitySession &) = delete;
  ObservabilitySession &operator=(const ObservabilitySession &) = delete;
  ~ObservabilitySession();

  // --- ingestion (thread-safe) -------------------------------------

  // Emit one structured log record; return true when retained. Records
  // below the category level are suppressed; records sampled out by the
  // category rate are accounted but not retained. Closed after close with
  // a structured lifecycle failure.
  bool emit_log(LogCategory category, LogLevel level, std::string_view message,
                const nlohmann::json &fields = nlohmann::json());

  // Start a correlation chain with a deterministic generated trace ID.
  TraceContext begin_trace();

  // Start a correlation chain with a validated caller-supplied trace ID.
  TraceContext begin_trace(std::string_view trace_id);

  // Record one pipeline stage for `context` and advance it.
  TraceContext trace_stage(const TraceContext &context, TraceStage stage,
                           const nlohmann::json &fields = nlohmann::json());

  // End a trace; the terminal context carries the final stage.
  TraceContext end_trace(const TraceContext &context);

  void record_counter(const std::string &metric, std::uint64_t value,
                      const nlohmann::json &dimensions = nlohmann::json());
  void record_gauge(const std::string &metric, std::int64_t value,
                    const nlohmann::json &dimensions = nlohmann::json());
  void record_histogram(const std::string &metric, std::int64_t value,
                        const nlohmann::json &dimensions = nlohmann::json());

  void record_frame(const nlohmann::json &durations = nlohmann::json(),
                    std::int64_t changed_cells = 0,
                    std::int64_t damage_regions = 0, bool full_frame = false);

  // --- writer-owned publication and queries ------------------------

  // Replace one category's deterministic sampling rate. Reconfiguration
  // is validated with the closed rate domain and takes effect for later
  // emissions without disturbing retained records.
  void configure_sampling(LogCategory category, int rate);

  // Drain newly retained log records to the injected sinks. Returns the
  // number of successful sink deliveries. A failing sink is contained as
  // one counted failure; its exception text is never retained.
  std::uint64_t publish();

  // Canonical schema-versioned observability snapshot.
  nlohmann::json snapshot() const;

  // Deterministic canonical JSON of `snapshot()`.
  std::string serialize() const;

  nlohmann::json trace_snapshot() const;
  nlohmann::json frame_stats_snapshot() const;

  bool closed() const;
  const ObservabilityConfig &config() const { return config_; }
  MetricRegistry &metrics() { return metrics_; }
  const MetricRegistry &metrics() const { return metrics_; }
  std::uint64_t sink_failures() const;

  // Close the session idempotently; release sink owners.
  void close();

private:
  ObservabilityConfig config_;
  const avui::Clock *clock_;
  std::unique_ptr<avui::Clock> owned_clock_; // used when no clock is injected
  data::Redactor redactor_;
  TraceIdSource trace_id_source_;
  std::vector<LogSink *> sinks_;
  mutable std::mutex mutex_;
  bool closed_ = false;
  std::map<LogCategory, LogRing> rings_;
  std::map<LogCategory, std::uint64_t> suppressed_;
  std::map<LogCategory, std::uint64_t> evicted_;
  std::map<LogCategory, std::uint64_t> sampled_out_;
  std::map<LogCategory, std::uint64_t> publish_cursors_;
  std::uint64_t sink_failures_ = 0;
  TraceBuffer trace_buffer_;
  std::uint64_t traces_evicted_ = 0;
  std::uint64_t trace_sampled_out_ = 0;
  FrameStatsWindow frame_stats_;
  MetricRegistry metrics_;
};

} // namespace avui::observability
