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

// The object entries of `activeQueries`, mirroring the Python projection's
// silent drop of non-object entries.
std::vector<const nlohmann::json *> snapshot_queries(
    const nlohmann::json &snapshot) {
  const auto queries_it = snapshot.find("activeQueries");
  if (queries_it == snapshot.end() || !queries_it->is_array()) {
    throw ObservabilityError("telemetry snapshot has no activeQueries array");
  }
  std::vector<const nlohmann::json *> queries;
  for (const auto &entry : *queries_it) {
    if (entry.is_object()) {
      queries.push_back(&entry);
    }
  }
  return queries;
}

// Numeric accumulator with Python sum semantics: all-integer sums stay
// integers (exact labels for every engine-produced series); the first
// floating-point summand — or an integer sum that would leave the signed
// 64-bit domain of a hostile document — promotes the total to double.
class RunningTotal {
public:
  void add(const nlohmann::json &value) {
    if (value.is_number_float()) {
      promote();
      real_ += value.get<double>();
    } else if (value.is_number_unsigned()) {
      add_integer(
          static_cast<std::int64_t>(value.get<std::uint64_t>()),
          value.get<std::uint64_t>() >
              static_cast<std::uint64_t>(INT64_MAX));
    } else if (value.is_number_integer()) {
      add_integer(value.get<std::int64_t>(), false);
    }
  }

  nlohmann::json to_json() const {
    return float_mode_ ? nlohmann::json(real_) : nlohmann::json(integer_);
  }

private:
  void promote() {
    if (!float_mode_) {
      real_ = static_cast<double>(integer_);
      float_mode_ = true;
    }
  }

  void add_integer(std::int64_t value, bool out_of_range) {
    if (float_mode_) {
      real_ += static_cast<double>(value);
      return;
    }
    const bool overflow =
        out_of_range ||
        (value > 0 && integer_ > INT64_MAX - value) ||
        (value < 0 && integer_ < INT64_MIN - value);
    if (overflow) {
      promote();
      real_ += static_cast<double>(value);
      return;
    }
    integer_ += value;
  }

  std::int64_t integer_ = 0;
  double real_ = 0.0;
  bool float_mode_ = false;
};

std::string format_total(const nlohmann::json &total) {
  if (total.is_number_float()) {
    return total.dump(); // shortest round-trip form, matching Python's str()
  }
  return std::to_string(total.get<std::int64_t>());
}

// Plain byte-clip on a codepoint boundary — the parity form of the Python
// projection's `label[:96]` slice (no ellipsis marker).
std::string clip_label_bytes(std::string_view text, std::size_t maximum) {
  if (text.size() <= maximum) {
    return std::string(text);
  }
  std::size_t cut = maximum;
  // Back off while the first excluded byte would split a codepoint, so the
  // bounded label stays valid UTF-8 (engine labels are ASCII; this only
  // guards hostile non-ASCII query identities).
  while (cut > 0 &&
         (static_cast<unsigned char>(text[cut]) & 0xC0) == 0x80) {
    --cut;
  }
  return std::string(text.substr(0, cut));
}

} // namespace

nlohmann::json query_projection(const nlohmann::json &snapshot) {
  const std::vector<const nlohmann::json *> queries =
      snapshot_queries(snapshot);
  const auto metrics_it = snapshot.find("metrics");
  if (metrics_it == snapshot.end() || !metrics_it->is_object()) {
    throw ObservabilityError("telemetry snapshot has no metrics mapping");
  }
  nlohmann::json projected = nlohmann::json::object();
  for (std::size_t index = 0;
       index < queries.size() && index < kMaxProjectedQueries; ++index) {
    const nlohmann::json &query = *queries[index];
    const auto query_id_it = query.find("queryId");
    if (query_id_it == query.end() || !query_id_it->is_string()) {
      continue;
    }
    const std::string query_id = query_id_it->get<std::string>();
    if (query_id.empty()) {
      continue;
    }
    nlohmann::json values = nlohmann::json::object();
    for (const auto &[metric_name, entry] : metrics_it->items()) {
      if (!entry.is_object()) {
        continue;
      }
      RunningTotal total;
      std::size_t samples = 0;
      const auto series_it = entry.find("series");
      if (series_it != entry.end() && series_it->is_array()) {
        for (const auto &series : *series_it) {
          if (!series.is_object()) {
            continue;
          }
          const auto dimensions_it = series.find("dimensions");
          if (dimensions_it == series.end() || !dimensions_it->is_object()) {
            continue;
          }
          const auto dimension_it = dimensions_it->find("query");
          if (dimension_it == dimensions_it->end() ||
              *dimension_it != query_id) {
            continue;
          }
          for (const char *field : {"total", "value"}) {
            const auto value_it = series.find(field);
            if (value_it != series.end() &&
                (value_it->is_number_integer() ||
                 value_it->is_number_float())) {
              total.add(*value_it);
              ++samples;
              break;
            }
          }
        }
      }
      if (samples > 0) {
        values[metric_name] = total.to_json();
      }
    }
    projected[query_id] = {
        {"text", query.contains("text") ? query.at("text")
                                        : nlohmann::json(nullptr)},
        {"metrics", std::move(values)}};
  }
  const std::uint64_t truncated =
      queries.size() > projected.size()
          ? static_cast<std::uint64_t>(queries.size() - projected.size())
          : 0;
  return {{"schema", std::string(kTelemetryProjectionSchema)},
          {"kind", "query"},
          {"queries", std::move(projected)},
          {"truncated", truncated}};
}

std::vector<std::string> overlay_projection(const nlohmann::json &snapshot) {
  const nlohmann::json projection = query_projection(snapshot);
  std::vector<std::string> labels;
  const nlohmann::json &queries = projection.at("queries");
  for (const auto &[query_id, entry] : queries.items()) {
    const nlohmann::json &metrics = entry.at("metrics");
    for (const auto &[metric_name, total] : metrics.items()) {
      labels.push_back(query_id + " " + metric_name + "=" +
                       format_total(total));
    }
  }
  // Object iteration is key-sorted, so the retained prefix is the same
  // stable (query, metric) ordering the Python projection keeps.
  if (labels.size() > kMaxOverlayLabels) {
    labels.resize(kMaxOverlayLabels);
  }
  for (std::string &label : labels) {
    label = clip_label_bytes(label, kMaxOverlayLabelBytes);
  }
  return labels;
}

nlohmann::json projection_summary(const nlohmann::json &snapshot) {
  const std::vector<const nlohmann::json *> queries =
      snapshot_queries(snapshot);
  const nlohmann::json projection = query_projection(snapshot);
  const std::vector<std::string> labels = overlay_projection(snapshot);
  std::uint64_t pairs = 0;
  for (const auto &[query_id, entry] :
       projection.at("queries").items()) {
    pairs += entry.at("metrics").size();
  }
  std::uint64_t query_errors = 0;
  const auto errors_it = snapshot.find("errors");
  if (errors_it != snapshot.end() && errors_it->is_array()) {
    query_errors = errors_it->size();
  }
  return {{"schema", std::string(kTelemetryProjectionSchema)},
          {"kind", "summary"},
          {"active_queries", queries.size()},
          {"queries_truncated",
           queries.size() > kMaxProjectedQueries
               ? static_cast<std::uint64_t>(queries.size() -
                                            kMaxProjectedQueries)
               : 0},
          {"overlay_labels", labels},
          {"overlay_labels_omitted",
           pairs > kMaxOverlayLabels
               ? static_cast<std::uint64_t>(pairs - kMaxOverlayLabels)
               : 0},
          {"query_errors", query_errors},
          {"error_overflow",
           snapshot.contains("errorsOverflow")
               ? snapshot.at("errorsOverflow")
               : nlohmann::json(0)}};
}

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
