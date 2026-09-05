// Model-buffer metric producers for the one OBS-002 registry (AVUI-DAT-025).
// See model_metrics.hpp.
#include <avui/observability/model_metrics.hpp>

#include <algorithm>
#include <utility>

namespace avui::observability {

namespace {

constexpr std::string_view kModelDimension = "model";

constexpr std::string_view kMetricCapacity = "avui.model.buffer.capacity";
constexpr std::string_view kMetricIngested = "avui.model.buffer.ingested";
constexpr std::string_view kMetricDropped = "avui.model.buffer.dropped";
constexpr std::string_view kMetricSummarized = "avui.model.buffer.summarized";
constexpr std::string_view kMetricMalformed = "avui.model.malformed";
constexpr std::string_view kMetricCollisions = "avui.model.key_collisions";

nlohmann::json model_dimensions(const std::string &model_id) {
  return nlohmann::json{{kModelDimension, model_id}};
}

} // namespace

ModelMetricsAdapter::ModelMetricsAdapter(MetricRegistry &metrics)
    : metrics_(metrics) {}

const std::vector<std::string> &ModelMetricsAdapter::tracked_models() const {
  return tracked_;
}

void ModelMetricsAdapter::project(const data::Model &model) {
  if (const auto *keyed = dynamic_cast<const data::KeyedListModel *>(&model)) {
    project(*keyed);
    return;
  }
  if (const auto *table = dynamic_cast<const data::TableModel *>(&model)) {
    project(*table);
    return;
  }
  if (const auto *stream = dynamic_cast<const data::StreamModel *>(&model)) {
    project(*stream);
    return;
  }
  throw ObservabilityError("model metrics require a record-bearing model");
}

void ModelMetricsAdapter::project(const data::KeyedListModel &model) {
  project_common(model.id(), model.buffer(), model.malformed_count(),
                 model.key_collisions());
}

void ModelMetricsAdapter::project(const data::TableModel &model) {
  project_common(model.id(), model.buffer(), model.malformed_count(),
                 model.key_collisions());
}

void ModelMetricsAdapter::project(const data::StreamModel &model) {
  project_common(model.id(), model.buffer(), model.malformed_count(),
                 model.key_collisions());
}

void ModelMetricsAdapter::project_common(const std::string &model_id,
                                         const data::RecordBuffer &buffer,
                                         std::uint64_t malformed,
                                         std::uint64_t collisions) {
  if (model_id.empty()) {
    throw ObservabilityError(
        "model metric adapter requires a non-empty model id");
  }
  const std::uint64_t ingested = buffer.ingested();
  const std::uint64_t dropped = buffer.dropped();
  const std::uint64_t summarized = buffer.summarized();
  Last *last = find_last(model_id);
  if (last == nullptr) {
    if (tracked_.size() >= kMaxTrackedModels) {
      throw ObservabilityError("model metric tracking ceiling reached");
    }
    tracked_.push_back(model_id);
    last_.push_back(Last{ingested, dropped, summarized, malformed, collisions});
    metrics_.record_gauge(std::string(kMetricCapacity),
                          static_cast<std::int64_t>(buffer.capacity()),
                          model_dimensions(model_id));
    return;
  }
  if (ingested < last->ingested || dropped < last->dropped ||
      summarized < last->summarized || malformed < last->malformed ||
      collisions < last->collisions) {
    // Model buffer counters are monotonic by the model contract; a decrease
    // is a structured invariant failure rather than a silent clamp.
    throw ObservabilityError("model buffer counters must be monotonic");
  }
  emit_delta(std::string(kMetricIngested), ingested - last->ingested, model_id);
  emit_delta(std::string(kMetricDropped), dropped - last->dropped, model_id);
  emit_delta(std::string(kMetricSummarized), summarized - last->summarized,
             model_id);
  emit_delta(std::string(kMetricMalformed), malformed - last->malformed,
             model_id);
  emit_delta(std::string(kMetricCollisions), collisions - last->collisions,
             model_id);
  metrics_.record_gauge(std::string(kMetricCapacity),
                        static_cast<std::int64_t>(buffer.capacity()),
                        model_dimensions(model_id));
  *last = Last{ingested, dropped, summarized, malformed, collisions};
}

bool ModelMetricsAdapter::forget(const std::string &model_id) {
  for (std::size_t offset = 0; offset < tracked_.size(); ++offset) {
    if (tracked_[offset] == model_id) {
      tracked_.erase(tracked_.begin() + static_cast<std::ptrdiff_t>(offset));
      last_.erase(last_.begin() + static_cast<std::ptrdiff_t>(offset));
      return true;
    }
  }
  return false;
}

void ModelMetricsAdapter::reset() {
  tracked_.clear();
  last_.clear();
}

const ModelMetricsAdapter::Last *
ModelMetricsAdapter::find_last(const std::string &model_id) const {
  for (std::size_t offset = 0; offset < tracked_.size(); ++offset) {
    if (tracked_[offset] == model_id) {
      return &last_[offset];
    }
  }
  return nullptr;
}

ModelMetricsAdapter::Last *
ModelMetricsAdapter::find_last(const std::string &model_id) {
  for (std::size_t offset = 0; offset < tracked_.size(); ++offset) {
    if (tracked_[offset] == model_id) {
      return &last_[offset];
    }
  }
  return nullptr;
}

void ModelMetricsAdapter::emit_delta(const std::string &metric,
                                     std::uint64_t delta,
                                     const std::string &model_id) {
  if (delta == 0) {
    return;
  }
  metrics_.record_counter(metric, delta, model_dimensions(model_id));
}

} // namespace avui::observability
