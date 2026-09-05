// The metrics signal of Table 14.20 — see metrics.hpp.
#include <avui/observability/metrics.hpp>

#include <algorithm>
#include <map>
#include <utility>

#include <avui/runtime/scheduler.hpp>

namespace avui::observability {
namespace {

constexpr std::string_view kKindNames[] = {"counter", "gauge", "histogram"};

const std::vector<MetricDescriptor> &build_catalog() {
  // The closed Table 14.20 metric catalog in canonical order; the shared
  // fixture (tests/observability/avui_observability_v1.json) and the Python
  // realization must agree with this order entry for entry.
  static const std::vector<MetricDescriptor> catalog = [] {
    std::vector<MetricDescriptor> descriptors;
    const auto add = [&descriptors](std::string name, MetricKind kind,
                                    std::vector<std::string> dimensions = {},
                                    std::string profile = {}) {
      descriptors.push_back(MetricDescriptor{
          std::move(name), kind, std::move(dimensions), std::move(profile)});
    };
    using K = MetricKind;
    const std::vector<std::string> lane{"lane"};
    const std::vector<std::string> event_dim{"event"};
    const std::vector<std::string> provider_dim{"provider"};
    const std::vector<std::string> command_dim{"command"};
    const std::vector<std::string> query_dim{"query"};
    const std::vector<std::string> model_dim{"model"};
    const std::vector<std::string> class_source{"class", "source"};
    const std::vector<std::string> reload_dims{"outcome", "delta_class"};
    const std::string duration = "duration_ms";
    const std::string count_profile = "count";

    add("avui.queue.depth", K::Gauge, lane);
    add("avui.queue.max", K::Gauge, lane);
    add("avui.queue.accepted", K::Counter, lane);
    add("avui.queue.coalesced", K::Counter, lane);
    add("avui.queue.dropped", K::Counter, lane);
    add("avui.queue.missed", K::Counter, lane);
    add("avui.queue.overflow_collapsed", K::Counter, lane);
    add("avui.events.count", K::Counter, event_dim);
    add("avui.frames.count", K::Counter);
    add("avui.frames.full_frame", K::Counter);
    add("avui.frames.duration", K::Histogram, {}, duration);
    add("avui.frames.stage.style", K::Histogram, {}, duration);
    add("avui.frames.stage.layout", K::Histogram, {}, duration);
    add("avui.frames.stage.paint", K::Histogram, {}, duration);
    add("avui.frames.stage.diff", K::Histogram, {}, duration);
    add("avui.frames.stage.commit", K::Histogram, {}, duration);
    add("avui.frames.changed_cells", K::Histogram, {}, count_profile);
    add("avui.frames.damage_regions", K::Histogram, {}, count_profile);
    add("avui.invalidation.count", K::Counter, {"class", "source"});
    add("avui.provider.latency", K::Histogram, provider_dim, duration);
    add("avui.provider.errors", K::Counter, provider_dim);
    add("avui.provider.stale_ms", K::Gauge, provider_dim);
    add("avui.provider.retries", K::Counter, provider_dim);
    add("avui.command.count", K::Counter, command_dim);
    add("avui.command.duration", K::Histogram, command_dim, duration);
    add("avui.command.failures", K::Counter, command_dim);
    add("avui.tasks.count", K::Gauge);
    add("avui.tasks.cancellation_ms", K::Histogram, {}, duration);
    add("avui.widgets.count", K::Gauge);
    add("avui.widgets.mounted_depth", K::Gauge);
    add("avui.widgets.virtualized_items", K::Gauge);
    add("avui.config.reload.count", K::Counter, reload_dims);
    add("avui.config.reload.apply_ms", K::Histogram, {}, duration);
    add("avui.config.reload.rollback_ms", K::Histogram, {}, duration);
    add("avui.config.generation", K::Gauge);
    add("avui.model.buffer.capacity", K::Gauge, model_dim);
    add("avui.model.buffer.ingested", K::Counter, model_dim);
    add("avui.model.buffer.dropped", K::Counter, model_dim);
    add("avui.model.buffer.summarized", K::Counter, model_dim);
    add("avui.model.malformed", K::Counter, model_dim);
    add("avui.model.key_collisions", K::Counter, model_dim);
    add("avui.telemetry.frame_paint_ms", K::Histogram, query_dim, duration);
    add("avui.telemetry.provider_errors", K::Counter, query_dim);
    add("avui.telemetry.invalidations", K::Counter, query_dim);
    add("avui.telemetry.events", K::Counter, query_dim);
    return descriptors;
  }();
  return catalog;
}

const std::map<std::string, std::vector<std::string>> &
build_dimension_values() {
  static const std::map<std::string, std::vector<std::string>> values = {
      {"lane", {"lifecycle", "input", "provider", "timer", "internal"}},
      {"class",
       {"semantics", "paint", "style", "arrange", "measure", "tree", "full"}},
      {"outcome", {"applied", "rolled_back", "failed"}},
      {"delta_class",
       {"live_safe", "provider_restart", "view_rebuild", "restart_required"}},
  };
  return values;
}

const std::map<std::string, std::vector<std::int64_t>> &build_profiles() {
  static const std::map<std::string, std::vector<std::int64_t>> profiles = {
      {"duration_ms",
       {0, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000}},
      {"count", {0, 1, 10, 100, 1000, 10000, 100000}},
  };
  return profiles;
}

std::int64_t validate_metric_value(std::int64_t value) {
  if (value < 0) {
    throw ObservabilityError("metric values must be non-negative");
  }
  return value;
}

const std::vector<std::int64_t> &profile_bounds(const std::string &profile) {
  const auto &profiles = bucket_profiles();
  const auto found = profiles.find(profile);
  if (found == profiles.end()) {
    throw ObservabilityError("metric histogram profile is unknown");
  }
  return found->second;
}

} // namespace

std::string_view to_string(MetricKind kind) {
  return kKindNames[static_cast<std::size_t>(kind)];
}

const std::vector<MetricDescriptor> &metric_catalog() {
  return build_catalog();
}

const MetricDescriptor *find_metric(std::string_view name) {
  for (const MetricDescriptor &descriptor : metric_catalog()) {
    if (descriptor.name == name) {
      return &descriptor;
    }
  }
  return nullptr;
}

const std::map<std::string, std::vector<std::string>> &
closed_dimension_values() {
  return build_dimension_values();
}

const std::map<std::string, std::vector<std::int64_t>> &bucket_profiles() {
  return build_profiles();
}

MetricRegistry::MetricRegistry(const Clock &clock, bool enabled,
                               std::int64_t window_ms,
                               std::size_t dimension_values_max)
    : clock_(clock), enabled_(enabled), window_ms_(window_ms),
      dimension_values_max_(dimension_values_max) {
  if (window_ms < kMinMetricWindowMs || window_ms > kMaxMetricWindowMs) {
    throw ObservabilityError("metric window is outside the closed range");
  }
  if (dimension_values_max < 1) {
    throw ObservabilityError("metric dimension cap must be positive");
  }
}

void MetricRegistry::record_counter(const std::string &metric,
                                    std::uint64_t value,
                                    const nlohmann::json &dimensions) {
  const MetricDescriptor &matched = descriptor(metric, MetricKind::Counter);
  if (!enabled_) {
    return;
  }
  const DimensionKey key = series_key(matched, dimensions);
  CounterState &state = counters_[metric][key];
  roll(state, clock_.now_ms());
  state.total =
      state.total > kCounterMax - value ? kCounterMax : state.total + value;
  state.window =
      state.window > kCounterMax - value ? kCounterMax : state.window + value;
}

void MetricRegistry::record_gauge(const std::string &metric, std::int64_t value,
                                  const nlohmann::json &dimensions) {
  const MetricDescriptor &matched = descriptor(metric, MetricKind::Gauge);
  if (!enabled_) {
    return;
  }
  validate_metric_value(value);
  const DimensionKey key = series_key(matched, dimensions);
  GaugeState &state = gauges_[metric][key];
  const std::int64_t now = clock_.now_ms();
  if (now >= state.window_start + window_ms_) {
    state.previous = state.value;
    state.window_start = now;
  }
  state.value = value;
}

void MetricRegistry::record_histogram(const std::string &metric,
                                      std::int64_t value,
                                      const nlohmann::json &dimensions) {
  const MetricDescriptor &matched = descriptor(metric, MetricKind::Histogram);
  if (!enabled_) {
    return;
  }
  validate_metric_value(value);
  const DimensionKey key = series_key(matched, dimensions);
  HistogramState &state = histograms_[metric][key];
  const std::vector<std::int64_t> &bounds = bucket_profiles().at(
      matched.profile.empty() ? "duration_ms" : matched.profile);
  if (state.buckets.empty()) {
    state.buckets.assign(bounds.size() + 1, 0);
  }
  roll(state, clock_.now_ms());
  std::size_t bucket = bounds.size();
  for (std::size_t index = 0; index < bounds.size(); ++index) {
    if (value <= bounds[index]) {
      bucket = index;
      break;
    }
  }
  state.buckets[bucket] += 1;
  if (state.count == 0) {
    state.minimum = value;
    state.maximum = value;
  } else {
    state.minimum = std::min(state.minimum, value);
    state.maximum = std::max(state.maximum, value);
  }
  state.count += 1;
  state.total += static_cast<std::uint64_t>(value);
}

std::uint64_t MetricRegistry::overflow(const std::string &metric) const {
  const auto found = overflow_.find(metric);
  return found == overflow_.end() ? 0 : found->second;
}

nlohmann::json MetricRegistry::snapshot() const {
  nlohmann::json document = nlohmann::json::object();
  document["enabled"] = enabled_;
  if (!enabled_) {
    document["entries"] = nlohmann::json::object();
    return document;
  }
  document["windowMs"] = window_ms_;
  nlohmann::json entries = nlohmann::json::object();
  const std::int64_t now = clock_.now_ms();
  const auto dimensions_of = [](const DimensionKey &key) {
    nlohmann::json dimensions = nlohmann::json::object();
    for (const auto &[name, value] : key) {
      dimensions[name] = value;
    }
    return dimensions;
  };
  for (const auto &[name, series] : counters_) {
    nlohmann::json projected = nlohmann::json::array();
    for (const auto &[key, state] : series) {
      CounterState rolled = state;
      roll(rolled, now);
      nlohmann::json entry = nlohmann::json::object();
      entry["dimensions"] = dimensions_of(key);
      entry["total"] = rolled.total;
      entry["window"] = rolled.window;
      entry["previous"] = rolled.previous;
      projected.push_back(std::move(entry));
    }
    nlohmann::json item = nlohmann::json::object();
    item["kind"] = to_string(MetricKind::Counter);
    item["series"] = std::move(projected);
    const auto excess = overflow_.find(name);
    if (excess != overflow_.end() && excess->second != 0) {
      item["dimensionOverflow"] = excess->second;
    }
    entries[name] = std::move(item);
  }
  for (const auto &[name, series] : gauges_) {
    nlohmann::json projected = nlohmann::json::array();
    for (const auto &[key, state] : series) {
      nlohmann::json entry = nlohmann::json::object();
      entry["dimensions"] = dimensions_of(key);
      entry["value"] = state.value;
      entry["previous"] = state.previous;
      projected.push_back(std::move(entry));
    }
    nlohmann::json item = nlohmann::json::object();
    item["kind"] = to_string(MetricKind::Gauge);
    item["series"] = std::move(projected);
    entries[name] = std::move(item);
  }
  for (const auto &[name, series] : histograms_) {
    const MetricDescriptor *matched = find_metric(name);
    const std::vector<std::int64_t> &bounds =
        bucket_profiles().at(matched == nullptr || matched->profile.empty()
                                 ? std::string("duration_ms")
                                 : matched->profile);
    nlohmann::json projected = nlohmann::json::array();
    for (const auto &[key, state] : series) {
      HistogramState rolled = state;
      roll(rolled, now);
      nlohmann::json entry = nlohmann::json::object();
      entry["dimensions"] = dimensions_of(key);
      entry["bounds"] = bounds;
      entry["buckets"] = rolled.buckets;
      entry["count"] = rolled.count;
      entry["total"] = rolled.total;
      entry["minimum"] = rolled.minimum;
      entry["maximum"] = rolled.maximum;
      nlohmann::json previous = nlohmann::json::object();
      previous["buckets"] = rolled.previous_buckets;
      previous["count"] = rolled.previous_count;
      previous["total"] = rolled.previous_total;
      previous["minimum"] = rolled.previous_minimum;
      previous["maximum"] = rolled.previous_maximum;
      entry["previous"] = std::move(previous);
      projected.push_back(std::move(entry));
    }
    nlohmann::json item = nlohmann::json::object();
    item["kind"] = to_string(MetricKind::Histogram);
    item["series"] = std::move(projected);
    entries[name] = std::move(item);
  }
  document["entries"] = std::move(entries);
  return document;
}

const MetricDescriptor &MetricRegistry::descriptor(const std::string &metric,
                                                   MetricKind kind) const {
  const MetricDescriptor *matched = find_metric(metric);
  if (matched == nullptr || matched->kind != kind) {
    throw ObservabilityError(
        "metric name must be a catalog identity of the matching kind");
  }
  return *matched;
}

MetricRegistry::DimensionKey
MetricRegistry::series_key(const MetricDescriptor &matched,
                           const nlohmann::json &dimensions) {
  std::map<std::string, std::string> supplied;
  if (!dimensions.is_null()) {
    if (!dimensions.is_object()) {
      throw ObservabilityError("metric dimensions must be a mapping");
    }
    for (auto it = dimensions.begin(); it != dimensions.end(); ++it) {
      supplied[it.key()] = it.value().get<std::string>();
    }
  }
  if (supplied.size() != matched.dimensions.size()) {
    throw ObservabilityError(
        "metric dimensions must match the catalog declaration exactly");
  }
  for (const std::string &declared : matched.dimensions) {
    if (supplied.find(declared) == supplied.end()) {
      throw ObservabilityError(
          "metric dimensions must match the catalog declaration exactly");
    }
  }
  DimensionKey resolved;
  resolved.reserve(matched.dimensions.size());
  for (const std::string &dimension : matched.dimensions) {
    std::string raw = supplied.at(dimension);
    const auto closed = closed_dimension_values().find(dimension);
    if (closed != closed_dimension_values().end()) {
      const std::vector<std::string> &allowed = closed->second;
      if (std::find(allowed.begin(), allowed.end(), raw) == allowed.end()) {
        throw ObservabilityError(
            "metric dimension value is outside the closed set");
      }
      resolved.emplace_back(dimension, std::move(raw));
      continue;
    }
    if (raw.size() > kDimensionValueMaxBytes) {
      raw.resize(kDimensionValueMaxBytes);
    }
    auto &seen = dimension_values_seen_[matched.name][dimension];
    const auto known = seen.find(raw);
    if (known == seen.end() && seen.size() >= dimension_values_max_) {
      overflow_[matched.name] += 1;
      resolved.emplace_back(dimension, std::string(kDimensionOverflow));
    } else {
      seen.insert(raw);
      resolved.emplace_back(dimension, std::move(raw));
    }
  }
  std::sort(resolved.begin(), resolved.end());
  return resolved;
}

void MetricRegistry::roll(CounterState &state, std::int64_t now) const {
  if (now < state.window_start + window_ms_) {
    return;
  }
  state.previous = state.window;
  state.window = 0;
  state.window_start = now;
}

void MetricRegistry::roll(HistogramState &state, std::int64_t now) const {
  if (now < state.window_start + window_ms_) {
    return;
  }
  state.previous_count = state.count;
  state.previous_total = state.total;
  state.previous_minimum = state.minimum;
  state.previous_maximum = state.maximum;
  state.previous_buckets = state.buckets;
  std::fill(state.buckets.begin(), state.buckets.end(), 0);
  state.count = 0;
  state.total = 0;
  state.minimum = -1;
  state.maximum = -1;
  state.window_start = now;
}

} // namespace avui::observability
