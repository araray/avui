// The one observability session facade — see session.hpp.
#include <avui/observability/session.hpp>

#include <utility>

#include <avui/runtime/scheduler.hpp>

namespace avui::observability {
namespace {

nlohmann::json log_document(const LogRecord &record) {
  nlohmann::json document = nlohmann::json::object();
  document["category"] = std::string(to_string(record.category));
  document["level"] = std::string(to_string(record.level));
  document["timestampMs"] = record.timestamp_ms;
  document["sequence"] = record.sequence;
  document["message"] = record.message;
  document["fields"] = record.fields;
  if (record.fields_overflow != 0) {
    document["fieldsOverflow"] = record.fields_overflow;
  }
  return document;
}

} // namespace

void ObservabilityConfig::validate() const {
  if (log_ring_capacity == 0 || log_ring_capacity > kMaxLogRingCapacity) {
    throw ObservabilityError(
        "log ring capacity is outside the closed domain [1, 65536]");
  }
  static_cast<void>(level_rank(log_default_level)); // closed by type
  for (const auto &[category, level] : log_levels) {
    static_cast<void>(category);
    static_cast<void>(level_rank(level));
  }
  for (const auto &[category, rate] : log_sampling) {
    static_cast<void>(category);
    if (rate < 1 || rate > kMaxSampleRate) {
      throw ObservabilityError(
          "log sampling rates are outside the closed domain");
    }
  }
  if (trace_buffer_capacity == 0 ||
      trace_buffer_capacity > kMaxTraceBufferCapacity) {
    throw ObservabilityError(
        "trace buffer capacity is outside the closed domain [1, 65536]");
  }
  if (trace_sample_rate < 1 || trace_sample_rate > kMaxSampleRate) {
    throw ObservabilityError("trace sample rate is outside the closed domain");
  }
  if (frame_window_capacity == 0 ||
      frame_window_capacity > kMaxFrameWindowCapacity) {
    throw ObservabilityError(
        "frame window capacity is outside the closed domain [1, 65536]");
  }
  if (metric_window_ms < kMinMetricWindowMs ||
      metric_window_ms > kMaxMetricWindowMs) {
    throw ObservabilityError("metric window is outside the closed domain");
  }
  if (metric_dimension_values_max < 1) {
    throw ObservabilityError("metric dimension cap must be a positive integer");
  }
}

LogLevel ObservabilityConfig::level_for(LogCategory category) const {
  const auto found = log_levels.find(category);
  return found == log_levels.end() ? log_default_level : found->second;
}

int ObservabilityConfig::sample_rate_for(LogCategory category) const {
  const auto found = log_sampling.find(category);
  return found == log_sampling.end() ? 1 : found->second;
}

ObservabilitySession::ObservabilitySession(ObservabilityConfig config,
                                           const avui::Clock *clock,
                                           std::vector<LogSink *> sinks,
                                           const data::Redactor &redactor,
                                           TraceIdSource trace_id_source)
    : config_(std::move(config)), clock_(clock),
      owned_clock_(clock == nullptr ? std::make_unique<avui::SystemClock>()
                                    : nullptr),
      redactor_(redactor), trace_id_source_(std::move(trace_id_source)),
      sinks_(std::move(sinks)),
      trace_buffer_(config_.trace_buffer_capacity, config_.trace_sample_rate,
                    redactor_),
      frame_stats_(config_.frame_window_capacity),
      metrics_(clock == nullptr ? *owned_clock_ : *clock,
               config_.metrics_enabled, config_.metric_window_ms,
               config_.metric_dimension_values_max) {
  config_.validate();
  if (!trace_id_source_) {
    trace_id_source_ = observability::make_sequenced_trace_id_source(1);
  }
  if (clock_ == nullptr) {
    clock_ = owned_clock_.get();
  }
  for (const LogSink *sink : sinks_) {
    if (sink == nullptr) {
      throw ObservabilityError("observability sinks must be callables");
    }
  }
  for (const LogCategory category : log_categories()) {
    rings_.try_emplace(category, config_.log_ring_capacity);
    suppressed_[category] = 0;
    evicted_[category] = 0;
    sampled_out_[category] = 0;
    publish_cursors_[category] = 0;
  }
}

ObservabilitySession::~ObservabilitySession() { close(); }

bool ObservabilitySession::emit_log(LogCategory category, LogLevel level,
                                    std::string_view message,
                                    const nlohmann::json &fields) {
  const std::lock_guard<std::mutex> lock(mutex_);
  if (closed_) {
    throw ObservabilityClosedError("emit_log");
  }
  const LogLevel configured = config_.level_for(category);
  if (level_rank(level) < level_rank(configured)) {
    suppressed_[category] += 1;
    return false;
  }
  LogRing &ring = rings_.at(category);
  const std::uint64_t sequence = ring.next_sequence();
  const int rate = config_.sample_rate_for(category);
  if (rate > 1 && sequence % static_cast<std::uint64_t>(rate) != 1) {
    sampled_out_[category] += 1;
    return false;
  }
  const LogRecord record = build_log_record(
      category, level, clock_->now_ms(), sequence, message, fields, redactor_);
  evicted_[category] += ring.append(record);
  return true;
}

TraceContext ObservabilitySession::begin_trace() {
  {
    const std::lock_guard<std::mutex> lock(mutex_);
    if (closed_) {
      throw ObservabilityClosedError("begin_trace");
    }
  }
  // The generated identifier falls back to the injected source (the
  // Python realization's deterministic sequenced default) and passes
  // through the same closed validation.
  std::string resolved = trace_id_source_ ? trace_id_source_() : std::string();
  TraceContext context;
  context.trace_id = prepare_trace_id(resolved);
  context.stage = std::nullopt;
  return context;
}

TraceContext ObservabilitySession::begin_trace(std::string_view trace_id) {
  {
    const std::lock_guard<std::mutex> lock(mutex_);
    if (closed_) {
      throw ObservabilityClosedError("begin_trace");
    }
  }
  TraceContext context;
  context.trace_id = prepare_trace_id(trace_id);
  context.stage = std::nullopt;
  return context;
}

TraceContext ObservabilitySession::trace_stage(const TraceContext &context,
                                               TraceStage stage,
                                               const nlohmann::json &fields) {
  {
    const std::lock_guard<std::mutex> lock(mutex_);
    if (closed_) {
      throw ObservabilityClosedError("trace_stage");
    }
  }
  const TraceContext advanced = context.advance(stage);
  const auto [retained, evicted] =
      trace_buffer_.record(advanced, clock_->now_ms(), fields);
  if (evicted != 0) {
    traces_evicted_ += evicted;
  }
  if (!retained) {
    trace_sampled_out_ += 1;
  }
  return advanced;
}

TraceContext ObservabilitySession::end_trace(const TraceContext &context) {
  return context;
}

void ObservabilitySession::record_counter(const std::string &metric,
                                          std::uint64_t value,
                                          const nlohmann::json &dimensions) {
  if (find_metric(metric) == nullptr) {
    throw ObservabilityError("metric name must be a catalog identity");
  }
  const std::lock_guard<std::mutex> lock(mutex_);
  if (closed_) {
    throw ObservabilityClosedError("record_metric");
  }
  metrics_.record_counter(metric, value, dimensions);
}

void ObservabilitySession::record_gauge(const std::string &metric,
                                        std::int64_t value,
                                        const nlohmann::json &dimensions) {
  if (find_metric(metric) == nullptr) {
    throw ObservabilityError("metric name must be a catalog identity");
  }
  const std::lock_guard<std::mutex> lock(mutex_);
  if (closed_) {
    throw ObservabilityClosedError("record_metric");
  }
  metrics_.record_gauge(metric, value, dimensions);
}

void ObservabilitySession::record_histogram(const std::string &metric,
                                            std::int64_t value,
                                            const nlohmann::json &dimensions) {
  if (find_metric(metric) == nullptr) {
    throw ObservabilityError("metric name must be a catalog identity");
  }
  const std::lock_guard<std::mutex> lock(mutex_);
  if (closed_) {
    throw ObservabilityClosedError("record_metric");
  }
  metrics_.record_histogram(metric, value, dimensions);
}

void ObservabilitySession::record_frame(const nlohmann::json &durations,
                                        std::int64_t changed_cells,
                                        std::int64_t damage_regions,
                                        bool full_frame) {
  {
    const std::lock_guard<std::mutex> lock(mutex_);
    if (closed_) {
      throw ObservabilityClosedError("record_frame");
    }
  }
  static_cast<void>(frame_stats_.record(
      clock_->now_ms(), durations, changed_cells, damage_regions, full_frame));
}

void ObservabilitySession::configure_sampling(LogCategory category, int rate) {
  if (rate < 1 || rate > kMaxSampleRate) {
    throw ObservabilityError(
        "log sampling rates are outside the closed domain");
  }
  const std::lock_guard<std::mutex> lock(mutex_);
  if (closed_) {
    throw ObservabilityClosedError("configure_sampling");
  }
  config_.log_sampling[category] = rate;
}

std::uint64_t ObservabilitySession::publish() {
  std::vector<LogRecord> pending;
  {
    const std::lock_guard<std::mutex> lock(mutex_);
    if (closed_) {
      return 0;
    }
    for (const LogCategory category : log_categories()) {
      const std::uint64_t cursor = publish_cursors_[category];
      for (const LogRecord &entry : rings_.at(category).entries()) {
        if (entry.sequence > cursor) {
          pending.push_back(entry);
          publish_cursors_[category] = entry.sequence;
        }
      }
    }
  }
  std::uint64_t delivered = 0;
  for (const LogRecord &record : pending) {
    for (LogSink *sink : sinks_) {
      try {
        sink->publish(record);
      } catch (const std::exception &) {
        sink_failures_ += 1; // text of the failure is never retained
      }
    }
    delivered += 1;
  }
  return delivered;
}

nlohmann::json ObservabilitySession::snapshot() const {
  bool closed_now = false;
  {
    const std::lock_guard<std::mutex> lock(mutex_);
    closed_now = closed_;
  }
  const std::int64_t now = clock_->now_ms();
  nlohmann::json categories = nlohmann::json::object();
  nlohmann::json evicted = nlohmann::json::object();
  nlohmann::json sampled_out = nlohmann::json::object();
  nlohmann::json suppressed = nlohmann::json::object();
  for (const LogCategory category : log_categories()) {
    nlohmann::json records = nlohmann::json::array();
    for (const LogRecord &record : rings_.at(category).entries()) {
      records.push_back(log_document(record));
    }
    categories[std::string(to_string(category))] = std::move(records);
    const auto evicted_it = evicted_.find(category);
    if (evicted_it != evicted_.end() && evicted_it->second != 0) {
      evicted[std::string(to_string(category))] = evicted_it->second;
    }
    const auto sampled_it = sampled_out_.find(category);
    if (sampled_it != sampled_out_.end() && sampled_it->second != 0) {
      sampled_out[std::string(to_string(category))] = sampled_it->second;
    }
    const auto suppressed_it = suppressed_.find(category);
    if (suppressed_it != suppressed_.end() && suppressed_it->second != 0) {
      suppressed[std::string(to_string(category))] = suppressed_it->second;
    }
  }
  nlohmann::json levels = nlohmann::json::object();
  for (const LogCategory category : log_categories()) {
    levels[std::string(to_string(category))] =
        to_string(config_.level_for(category));
  }
  nlohmann::json sampling = nlohmann::json::object();
  for (const auto &[category, rate] : config_.log_sampling) {
    sampling[std::string(to_string(category))] = rate;
  }
  nlohmann::json config_document = nlohmann::json::object();
  config_document["frameWindowCapacity"] = config_.frame_window_capacity;
  config_document["logDefaultLevel"] =
      std::string(to_string(config_.log_default_level));
  config_document["logLevels"] = std::move(levels);
  config_document["logRingCapacity"] = config_.log_ring_capacity;
  config_document["logSampling"] = std::move(sampling);
  config_document["metricDimensionValuesMax"] =
      config_.metric_dimension_values_max;
  config_document["metricWindowMs"] = config_.metric_window_ms;
  config_document["metricsEnabled"] = config_.metrics_enabled;
  config_document["traceBufferCapacity"] = config_.trace_buffer_capacity;
  config_document["traceSampleRate"] = config_.trace_sample_rate;

  nlohmann::json counters = nlohmann::json::object();
  counters["sinkFailures"] = sink_failures_;

  nlohmann::json traces = trace_snapshot();

  nlohmann::json logs = nlohmann::json::object();
  logs["categories"] = std::move(categories);
  logs["evicted"] = std::move(evicted);
  logs["sampledOut"] = std::move(sampled_out);
  logs["levelSuppressed"] = std::move(suppressed);

  nlohmann::json document = nlohmann::json::object();
  document["schema"] = kObservabilitySchema;
  document["kind"] = "session";
  document["clockMs"] = now;
  document["closed"] = closed_now;
  document["config"] = std::move(config_document);
  document["logs"] = std::move(logs);
  document["metrics"] = metrics_.snapshot();
  document["traces"] = std::move(traces);
  document["frameStats"] = frame_stats_.snapshot();
  document["counters"] = std::move(counters);
  return document;
}

std::string ObservabilitySession::serialize() const {
  // Deterministic canonical JSON: sorted keys, compact separators, raw
  // UTF-8 — byte-identical to the Python realization.
  return snapshot().dump();
}

nlohmann::json ObservabilitySession::trace_snapshot() const {
  nlohmann::json entries = nlohmann::json::array();
  for (const TraceEntry &entry : trace_buffer_.entries()) {
    nlohmann::json document = nlohmann::json::object();
    document["traceId"] = entry.trace_id;
    document["stage"] = std::string(to_string(entry.stage));
    document["timestampMs"] = entry.timestamp_ms;
    document["sequence"] = entry.sequence;
    document["fields"] = entry.fields;
    entries.push_back(std::move(document));
  }
  nlohmann::json document = nlohmann::json::object();
  document["capacity"] = trace_buffer_.capacity();
  document["sampleRate"] = trace_buffer_.sample_rate();
  document["entries"] = std::move(entries);
  document["evicted"] = traces_evicted_;
  document["sampledOut"] = trace_sampled_out_;
  return document;
}

nlohmann::json ObservabilitySession::frame_stats_snapshot() const {
  return frame_stats_.snapshot();
}

bool ObservabilitySession::closed() const {
  const std::lock_guard<std::mutex> lock(mutex_);
  return closed_;
}

std::uint64_t ObservabilitySession::sink_failures() const {
  const std::lock_guard<std::mutex> lock(mutex_);
  return sink_failures_;
}

void ObservabilitySession::close() {
  {
    const std::lock_guard<std::mutex> lock(mutex_);
    if (closed_) {
      return;
    }
    closed_ = true;
  }
  for (LogSink *sink : sinks_) {
    try {
      sink->close();
    } catch (const std::exception &) {
      sink_failures_ += 1;
    }
  }
}

} // namespace avui::observability
