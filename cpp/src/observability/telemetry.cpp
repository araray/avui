// Tag-scoped telemetry series (file 08 §9.6.3, AVUI-TAG-026 / AVUI-OBS-017).
// See telemetry.hpp.
#include <avui/observability/telemetry.hpp>

#include <algorithm>
#include <stdexcept>
#include <utility>

namespace avui::observability {

using tags::Matcher;
using tags::TaggableNode;
using tags::TagIndex;

namespace {

constexpr std::string_view kQueryDimension = "query";

const MetricDescriptor &telemetry_descriptor(std::string_view name) {
  const MetricDescriptor *found = find_metric(name);
  if (found == nullptr) {
    throw ObservabilityError("telemetry series is not a catalog identity");
  }
  return *found;
}

nlohmann::json query_dimensions(std::string_view query_id) {
  return nlohmann::json{{kQueryDimension, std::string(query_id)}};
}

} // namespace

TagTelemetryEngine::TagTelemetryEngine(const TagIndex &index,
                                       MetricRegistry &metrics,
                                       std::size_t max_queries)
    : index_(index), metrics_(metrics), max_queries_(max_queries) {
  if (max_queries == 0 || max_queries > kMaxTelemetryQueries) {
    throw ObservabilityError(
        "telemetry query ceiling is outside the closed domain");
  }
}

bool TagTelemetryEngine::closed() const noexcept { return closed_; }

std::size_t TagTelemetryEngine::max_queries() const noexcept {
  return max_queries_;
}

std::vector<TelemetryQuery> TagTelemetryEngine::active_queries() const {
  std::vector<TelemetryQuery> queries;
  for (const auto &entry : active_) {
    queries.push_back(TelemetryQuery{entry.query_id, entry.text,
                                     entry.matcher->normalized_text()});
  }
  return queries;
}

std::vector<TelemetryQueryError> TagTelemetryEngine::errors() const {
  return errors_;
}

std::uint64_t TagTelemetryEngine::errors_overflow() const noexcept {
  return errors_overflow_;
}

void TagTelemetryEngine::guard(std::string_view operation) const {
  if (closed_) {
    throw ObservabilityClosedError(std::string(operation));
  }
}

bool TagTelemetryEngine::activate(const std::string &query_id,
                                  std::string_view text) {
  guard("activate");
  if (query_id.empty() || query_id.size() > kQueryIdentityMaxBytes) {
    throw ObservabilityError(
        "telemetry query id is empty or exceeds the closed identity bound");
  }
  for (const auto &entry : active_) {
    if (entry.query_id == query_id) {
      throw ObservabilityError("telemetry query id is already active");
    }
  }
  if (active_.size() >= max_queries_) {
    throw ObservabilityError("telemetry query cardinality ceiling reached");
  }
  const tags::CompileResult result = tags::compile_query(text, &index_.types());
  if (!result.ok()) {
    record_error(query_id, text, result);
    return false;
  }
  Active active;
  active.query_id = query_id;
  active.text = std::string(text);
  active.matcher = result.matcher;
  active_.push_back(std::move(active));
  return true;
}

bool TagTelemetryEngine::deactivate(const std::string &query_id) {
  guard("deactivate");
  for (std::size_t offset = 0; offset < active_.size(); ++offset) {
    if (active_[offset].query_id == query_id) {
      active_.erase(active_.begin() + static_cast<std::ptrdiff_t>(offset));
      return true;
    }
  }
  return false;
}

void TagTelemetryEngine::emit_frame_paint_ms(std::int64_t duration_ms,
                                             const TaggableNode &subject) {
  guard("emit");
  if (!index_.is_mounted(subject)) {
    return;
  }
  for (const auto &entry : active_) {
    if (entry.matcher->matches(subject)) {
      metrics_.record_histogram(std::string(kFramePaintMsMetric), duration_ms,
                                query_dimensions(entry.query_id));
    }
  }
}

void TagTelemetryEngine::emit_provider_error(const TaggableNode &subject) {
  emit_counter(std::string(kProviderErrorsMetric), 1, subject);
}

void TagTelemetryEngine::emit_invalidation(const TaggableNode &subject) {
  emit_counter(std::string(kInvalidationsMetric), 1, subject);
}

void TagTelemetryEngine::emit_event(const TaggableNode &subject,
                                    std::uint64_t count) {
  emit_counter(std::string(kEventsMetric), count, subject);
}

void TagTelemetryEngine::emit_counter(const std::string &metric,
                                      std::uint64_t value,
                                      const TaggableNode &subject) {
  guard("emit");
  if (!index_.is_mounted(subject)) {
    return;
  }
  for (const auto &entry : active_) {
    if (entry.matcher->matches(subject)) {
      metrics_.record_counter(metric, value, query_dimensions(entry.query_id));
    }
  }
}

nlohmann::json TagTelemetryEngine::snapshot() const {
  // Readable after close: the closed engine reports an empty query set so
  // the control plane's read path never needs a privileged channel.
  nlohmann::json entries =
      metrics_.snapshot().value("entries", nlohmann::json());
  nlohmann::json metrics = nlohmann::json::object();
  for (const std::string_view name : kTelemetryMetrics) {
    const std::string metric(name);
    nlohmann::json projection = nlohmann::json::object();
    if (entries.contains(metric)) {
      projection["kind"] = entries.at(metric).value("kind", nlohmann::json());
      projection["series"] =
          entries.at(metric).value("series", nlohmann::json::array());
    } else {
      projection["kind"] = nullptr;
      projection["series"] = nlohmann::json::array();
    }
    metrics[metric] = std::move(projection);
  }
  nlohmann::json queries = nlohmann::json::array();
  for (const auto &entry : active_) {
    queries.push_back(
        nlohmann::json{{"normalizedText", entry.matcher->normalized_text()},
                       {"queryId", entry.query_id},
                       {"text", entry.text}});
  }
  nlohmann::json error_records = nlohmann::json::array();
  for (const auto &error : errors_) {
    error_records.push_back(nlohmann::json{
        {"code", error.code},
        {"hint", error.hint},
        {"message", error.message},
        {"position", error.position.has_value()
                         ? nlohmann::json(*error.position)
                         : nlohmann::json()},
        {"queryId", error.query_id},
        {"text", error.text},
    });
  }
  return nlohmann::json{
      {"schema", std::string(kTelemetrySchema)},
      {"closed", closed_},
      {"activeQueries", std::move(queries)},
      {"maxQueries", max_queries_},
      {"errors", std::move(error_records)},
      {"errorsOverflow", errors_overflow_},
      {"metrics", std::move(metrics)},
  };
}

std::string TagTelemetryEngine::serialize() const { return snapshot().dump(); }

void TagTelemetryEngine::close() {
  if (closed_) {
    return;
  }
  closed_ = true;
  active_.clear();
}

void TagTelemetryEngine::record_error(const std::string &query_id,
                                      std::string_view text,
                                      const tags::CompileResult &result) {
  const tags::Diagnostic *diagnostic = nullptr;
  for (const auto &item : result.diagnostics) {
    if (item.severity == tags::DiagSeverity::Error) {
      diagnostic = &item;
      break;
    }
  }
  if (errors_.size() >= kQueryErrorHistoryMax) {
    ++errors_overflow_;
    return;
  }
  TelemetryQueryError error;
  error.query_id = query_id.substr(0, 64);
  error.text = std::string(text.substr(0, kQueryIdentityMaxBytes));
  error.code = diagnostic != nullptr ? diagnostic->code : "tags.query";
  error.message = diagnostic != nullptr
                      ? diagnostic->message
                      : std::string("query failed to compile");
  error.position =
      diagnostic != nullptr && diagnostic->position != tags::kNoPosition
          ? std::optional<std::size_t>(diagnostic->position)
          : std::nullopt;
  error.hint = diagnostic != nullptr ? diagnostic->hint : "";
  errors_.push_back(std::move(error));
}

} // namespace avui::observability
