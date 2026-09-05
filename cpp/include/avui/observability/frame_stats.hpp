// The frame-stats signal of Table 14.20 (AVUI-OBS-008). Per-frame stage
// durations (style, layout, paint, diff, commit) and damaged-region sizes
// are retained over a bounded sliding window (default 240 frames) and
// projected through neutral snapshot/query APIs. The window is deterministic
// under an injected clock: frame timestamps come from the session clock and
// aggregates are exact bounded-window reductions, never wall-clock rates.
//
// Parity contract with python/avui/observability/frame_stats.py: identical
// closed stage set, identical bounds, identical canonical aggregates.
#pragma once

#include <cstdint>
#include <deque>
#include <map>
#include <mutex>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/observability/logs.hpp>

namespace avui::observability {

inline constexpr std::size_t kDefaultFrameWindowCapacity = 240;
inline constexpr std::size_t kMaxFrameWindowCapacity = 65536;

// Closed per-frame stage set (file 04 §5.2), in pipeline order.
const std::vector<std::string> &frame_stages();

struct FrameRecord {
  std::int64_t timestamp_ms = 0;
  std::map<std::string, std::int64_t> durations; // closed stage keys only
  std::int64_t changed_cells = 0;
  std::int64_t damage_regions = 0;
  bool full_frame = false;
  std::int64_t duration_ms = 0;
};

// Validate one closed-stage duration mapping (non-negative integer ms);
// throws `ObservabilityError` on unknown stages or invalid values.
std::map<std::string, std::int64_t>
prepare_frame_durations(const nlohmann::json &durations);

// Bounded sliding frame-stat window with neutral snapshot aggregates.
// Ingestion is thread-safe.
class FrameStatsWindow {
public:
  explicit FrameStatsWindow(std::size_t capacity = kDefaultFrameWindowCapacity);

  std::size_t capacity() const { return capacity_; }

  // Retain one frame; return the number of older records evicted.
  std::uint64_t record(std::int64_t timestamp_ms,
                       const nlohmann::json &durations = nlohmann::json(),
                       std::int64_t changed_cells = 0,
                       std::int64_t damage_regions = 0,
                       bool full_frame = false);

  // The bounded window plus exact windowed aggregates (canonical form).
  nlohmann::json snapshot() const;

  std::size_t size() const;

private:
  std::size_t capacity_;
  mutable std::mutex mutex_;
  std::deque<FrameRecord> entries_;
};

} // namespace avui::observability
