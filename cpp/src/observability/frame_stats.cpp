// The frame-stats signal of Table 14.20 — see frame_stats.hpp.
#include <avui/observability/frame_stats.hpp>

#include <algorithm>

namespace avui::observability {
namespace {

const std::vector<std::string> &build_stages() {
  // Closed per-frame stage set (file 04 §5.2), in pipeline order.
  static const std::vector<std::string> stages = {"style", "layout", "paint",
                                                  "diff", "commit"};
  return stages;
}

} // namespace

const std::vector<std::string> &frame_stages() { return build_stages(); }

std::map<std::string, std::int64_t>
prepare_frame_durations(const nlohmann::json &durations) {
  std::map<std::string, std::int64_t> prepared;
  if (durations.is_null()) {
    return prepared;
  }
  if (!durations.is_object()) {
    throw ObservabilityError("frame stage durations must be a mapping");
  }
  const std::vector<std::string> &allowed = frame_stages();
  for (auto it = durations.begin(); it != durations.end(); ++it) {
    if (std::find(allowed.begin(), allowed.end(), it.key()) == allowed.end()) {
      throw ObservabilityError(
          "frame stage durations must use the closed stage set");
    }
    if (!it.value().is_number_integer()) {
      throw ObservabilityError(
          "frame stage durations must be non-negative integers");
    }
    const std::int64_t value = it.value().get<std::int64_t>();
    if (value < 0) {
      throw ObservabilityError(
          "frame stage durations must be non-negative integers");
    }
    prepared[it.key()] = value;
  }
  return prepared;
}

FrameStatsWindow::FrameStatsWindow(std::size_t capacity) : capacity_(capacity) {
  if (capacity == 0 || capacity > kMaxFrameWindowCapacity) {
    throw ObservabilityError(
        "frame window capacity is outside the closed domain [1, 65536]");
  }
}

std::uint64_t FrameStatsWindow::record(std::int64_t timestamp_ms,
                                       const nlohmann::json &durations,
                                       std::int64_t changed_cells,
                                       std::int64_t damage_regions,
                                       bool full_frame) {
  if (changed_cells < 0 || damage_regions < 0) {
    throw ObservabilityError(
        "frame changed-cell and damage-region counts must be non-negative");
  }
  const std::map<std::string, std::int64_t> prepared =
      prepare_frame_durations(durations);
  FrameRecord entry;
  entry.timestamp_ms = timestamp_ms;
  entry.durations = std::move(prepared);
  entry.changed_cells = changed_cells;
  entry.damage_regions = damage_regions;
  entry.full_frame = full_frame;
  entry.duration_ms = 0;
  for (const std::string &stage : frame_stages()) {
    const auto found = entry.durations.find(stage);
    if (found != entry.durations.end()) {
      entry.duration_ms += found->second;
    }
  }
  const std::lock_guard<std::mutex> lock(mutex_);
  const std::size_t before = entries_.size();
  entries_.push_back(std::move(entry));
  if (entries_.size() > capacity_) {
    entries_.pop_front();
  }
  return before + 1 - entries_.size();
}

nlohmann::json FrameStatsWindow::snapshot() const {
  std::vector<FrameRecord> entries;
  {
    const std::lock_guard<std::mutex> lock(mutex_);
    entries.assign(entries_.begin(), entries_.end());
  }
  nlohmann::json stage_aggregates = nlohmann::json::object();
  for (const std::string &stage : frame_stages()) {
    bool present = false;
    std::int64_t sum = 0;
    std::int64_t minimum = 0;
    std::int64_t maximum = 0;
    std::int64_t count = 0;
    for (const FrameRecord &entry : entries) {
      const auto found = entry.durations.find(stage);
      if (found == entry.durations.end()) {
        continue;
      }
      if (!present) {
        present = true;
        minimum = found->second;
        maximum = found->second;
      } else {
        minimum = std::min(minimum, found->second);
        maximum = std::max(maximum, found->second);
      }
      sum += found->second;
      count += 1;
    }
    if (!present) {
      continue;
    }
    nlohmann::json aggregate = nlohmann::json::object();
    aggregate["count"] = count;
    aggregate["sum"] = sum;
    aggregate["minimum"] = minimum;
    aggregate["maximum"] = maximum;
    stage_aggregates[stage] = std::move(aggregate);
  }
  nlohmann::json frames = nlohmann::json::array();
  std::int64_t changed_sum = 0;
  std::int64_t changed_min = 0;
  std::int64_t changed_max = 0;
  std::int64_t damaged_sum = 0;
  std::int64_t damaged_min = 0;
  std::int64_t damaged_max = 0;
  bool have_changed = false;
  bool have_damaged = false;
  std::int64_t full_frame_count = 0;
  for (const FrameRecord &entry : entries) {
    nlohmann::json document = nlohmann::json::object();
    document["timestampMs"] = entry.timestamp_ms;
    document["durations"] = entry.durations;
    document["durationMs"] = entry.duration_ms;
    document["changedCells"] = entry.changed_cells;
    document["damageRegions"] = entry.damage_regions;
    document["fullFrame"] = entry.full_frame;
    frames.push_back(std::move(document));
    if (!have_changed) {
      changed_min = entry.changed_cells;
      changed_max = entry.changed_cells;
      have_changed = true;
    } else {
      changed_min = std::min(changed_min, entry.changed_cells);
      changed_max = std::max(changed_max, entry.changed_cells);
    }
    if (!have_damaged) {
      damaged_min = entry.damage_regions;
      damaged_max = entry.damage_regions;
      have_damaged = true;
    } else {
      damaged_min = std::min(damaged_min, entry.damage_regions);
      damaged_max = std::max(damaged_max, entry.damage_regions);
    }
    changed_sum += entry.changed_cells;
    damaged_sum += entry.damage_regions;
    if (entry.full_frame) {
      full_frame_count += 1;
    }
  }
  nlohmann::json snapshot = nlohmann::json::object();
  snapshot["capacity"] = capacity_;
  snapshot["frames"] = std::move(frames);
  snapshot["stages"] = std::move(stage_aggregates);
  snapshot["framesCount"] = entries.size();
  snapshot["fullFrameCount"] = full_frame_count;
  if (have_changed) {
    nlohmann::json changed = nlohmann::json::object();
    changed["sum"] = changed_sum;
    changed["minimum"] = changed_min;
    changed["maximum"] = changed_max;
    snapshot["changedCells"] = std::move(changed);
    nlohmann::json damaged = nlohmann::json::object();
    damaged["sum"] = damaged_sum;
    damaged["minimum"] = damaged_min;
    damaged["maximum"] = damaged_max;
    snapshot["damageRegions"] = std::move(damaged);
  }
  return snapshot;
}

std::size_t FrameStatsWindow::size() const {
  const std::lock_guard<std::mutex> lock(mutex_);
  return entries_.size();
}

} // namespace avui::observability
