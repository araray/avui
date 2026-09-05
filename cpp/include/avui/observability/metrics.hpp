// The metrics signal of Table 14.20 (AVUI-OBS-002). One closed registry owns
// every canonical metric identity of Table 14.20 — queue, events, frames,
// invalidations, providers, commands, tasks, widgets, configuration reloads,
// and the reserved tag-telemetry series — with closed kinds
// (counter/gauge/histogram), closed dimension sets, fixed histogram bucket
// profiles, and fixed aggregation windows. Collection is disableable: a
// disabled registry performs no retained allocation after construction and
// its emissions are pure no-ops.
//
// Parity contract with python/avui/observability/metrics.py: identical
// catalog order, identical closed dimension taxonomies, identical bucket
// profiles, identical window-rollover and cardinality-overflow semantics,
// and byte-identical canonical snapshots.
#pragma once

#include <cstdint>
#include <map>
#include <set>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/observability/logs.hpp>

namespace avui {

class Clock;

} // namespace avui

namespace avui::observability {

inline constexpr std::uint64_t kCounterMax = 0xFFFFFFFFFFFFFFFFULL;
inline constexpr std::int64_t kDefaultMetricWindowMs = 60'000;
inline constexpr std::int64_t kMinMetricWindowMs = 1'000;
inline constexpr std::int64_t kMaxMetricWindowMs = 3'600'000;
inline constexpr std::size_t kMaxDimensionValues = 64;
inline constexpr std::size_t kDimensionValueMaxBytes = 64;
inline constexpr std::string_view kDimensionOverflow = "*";

enum class MetricKind : std::uint8_t {
  Counter,
  Gauge,
  Histogram,
};

std::string_view to_string(MetricKind kind);

struct MetricDescriptor {
  std::string name;
  MetricKind kind = MetricKind::Counter;
  std::vector<std::string> dimensions;
  std::string profile; // empty when the metric owns no bucket profile
};

// The closed Table 14.20 metric catalog, in its canonical order.
const std::vector<MetricDescriptor> &metric_catalog();

// The catalog indexed by name; nullptr for unknown identities.
const MetricDescriptor *find_metric(std::string_view name);

// Closed dimension value sets. Values outside these sets are rejected for
// the dimensions that own a closed taxonomy; open dimensions (`event`,
// `source`, `provider`, `command`, `model`, `query`) are bounded by
// cardinality.
const std::map<std::string, std::vector<std::string>> &
closed_dimension_values();

// Fixed histogram bucket profiles keyed by profile name.
const std::map<std::string, std::vector<std::int64_t>> &bucket_profiles();

// Closed-catalog metric collection with fixed windows and bounded
// cardinality. The registry accepts only catalog identities. Counters
// saturate at the closed 64-bit maximum; every series aggregates over a
// fixed window that rolls over deterministically against the injected
// clock, retaining the current window and the last completed window; open
// dimension values fold into the visible `*` overflow value once the
// per-dimension cardinality bound is reached. When constructed with
// `enabled = false` no state is ever retained: emissions are pure no-ops
// and the snapshot is empty.
class MetricRegistry {
public:
  explicit MetricRegistry(
      const Clock &clock, bool enabled = true,
      std::int64_t window_ms = kDefaultMetricWindowMs,
      std::size_t dimension_values_max = kMaxDimensionValues);

  bool enabled() const { return enabled_; }
  std::int64_t window_ms() const { return window_ms_; }
  std::size_t dimension_values_max() const { return dimension_values_max_; }

  // Validation order matters for parity: the metric identity is always
  // checked; value and dimension validation are skipped on the disabled
  // path so a disabled registry never allocates or retains.
  void record_counter(const std::string &metric, std::uint64_t value,
                      const nlohmann::json &dimensions = nlohmann::json());
  void record_gauge(const std::string &metric, std::int64_t value,
                    const nlohmann::json &dimensions = nlohmann::json());
  void record_histogram(const std::string &metric, std::int64_t value,
                        const nlohmann::json &dimensions = nlohmann::json());

  std::uint64_t overflow(const std::string &metric) const;

  // Canonical metrics snapshot document fragment.
  nlohmann::json snapshot() const;

private:
  using DimensionKey = std::vector<std::pair<std::string, std::string>>;

  struct CounterState {
    std::uint64_t total = 0;
    std::uint64_t window = 0;
    std::uint64_t previous = 0;
    std::int64_t window_start = 0;
  };

  struct GaugeState {
    std::int64_t value = 0;
    std::int64_t previous = 0;
    std::int64_t window_start = 0;
  };

  struct HistogramState {
    std::vector<std::uint64_t> buckets;
    std::uint64_t count = 0;
    std::uint64_t total = 0;
    std::int64_t minimum = -1; // -1 = no sample in this window
    std::int64_t maximum = -1;
    std::uint64_t previous_count = 0;
    std::uint64_t previous_total = 0;
    std::int64_t previous_minimum = -1;
    std::int64_t previous_maximum = -1;
    std::vector<std::uint64_t> previous_buckets;
    std::int64_t window_start = 0;
  };

  const MetricDescriptor &descriptor(const std::string &metric,
                                     MetricKind kind) const;
  DimensionKey series_key(const MetricDescriptor &descriptor,
                          const nlohmann::json &dimensions);
  void roll(CounterState &state, std::int64_t now) const;
  void roll(HistogramState &state, std::int64_t now) const;

  const Clock &clock_;
  bool enabled_;
  std::int64_t window_ms_;
  std::size_t dimension_values_max_;
  std::map<std::string, std::map<DimensionKey, CounterState>> counters_;
  std::map<std::string, std::map<DimensionKey, GaugeState>> gauges_;
  std::map<std::string, std::map<DimensionKey, HistogramState>> histograms_;
  std::map<std::string, std::uint64_t> overflow_;
  std::map<std::string, std::map<std::string, std::set<std::string>>>
      dimension_values_seen_;
};

} // namespace avui::observability
