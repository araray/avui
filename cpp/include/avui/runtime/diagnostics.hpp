// Runtime diagnostics adapters (AVUI-RUN-041/042; AVUI-OBS-006/008/009/010).
//
// One schema-versioned, bounded snapshot of live runtime state — per-lane
// queue admission/eviction counters, scope census and task/timer counts,
// application and per-view lifecycle state with transition history, worker
// health, provider state/latency/errors/staleness/retries, per-frame stage
// durations and damage sizes, and the bounded invalidation class/call-site
// history — readable by `doctor`, the CLI `inspect` surface, and the
// control-plane resolver through this neutral API only. There is no
// privileged side channel (AVUI-OBS-014).
//
// Instrumentation is bounded and writer-respecting: the lifecycle observer
// and the invalidation/frame sinks run on the application writer and only
// append to fixed-capacity structures with visible eviction accounting.
// Metric emissions go through the one closed observability registry
// (`avui/observability`) — no private metric or log subsystem is created.
//
// Parity contract with python/avui/runtime/diagnostics.py: identical schema
// string, identical section/field spellings, identical bounds, byte-identical
// canonical serialization of the shared corpus at
// tests/observability/avui_runtime_diagnostics_v1.json.
#pragma once

#include <array>
#include <cstdint>
#include <deque>
#include <map>
#include <optional>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/data/manager.hpp>
#include <avui/observability/fields.hpp>
#include <avui/render/pipeline.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/scope.hpp>
#include <avui/runtime/worker_supervisor.hpp>

namespace avui::observability {
class ObservabilitySession;
}

namespace avui::runtime {

inline constexpr std::string_view kRuntimeDiagnosticsSchema =
    "avui.runtime.diagnostics/v1";

// Closed bounds of Table 14.20 for the signals this adapter retains.
inline constexpr std::size_t kMaxLifecycleHistory = 64;
inline constexpr std::size_t kMaxInvalidationHistory = 1024;
inline constexpr std::size_t kMaxDiagnosticsTextBytes = 256;
inline constexpr std::size_t kMaxCallSiteBytes = 128;
inline constexpr std::size_t kScopeWalkMaxNodes = 4096;
inline constexpr std::size_t kScopeWalkMaxDepth = 64;

// The invalidation classes are the closed `class` dimension of the one
// metric registry (AVUI-OBS-002); no private class taxonomy exists here.
const std::vector<std::string> &invalidation_classes();

// Bounded display-safe diagnostics text (canonical sanitize + truncate).
std::string bounded_diagnostics_text(std::string_view value,
                                     std::size_t maximum);

// Bounded invalidation class/call-site history (AVUI-OBS-010). Per-class
// counters are exact regardless of history eviction; the optional call-site
// capture is a debug-build affordance supplied by the caller.
class InvalidationDiagnostics {
public:
  explicit InvalidationDiagnostics(
      std::size_t capacity = kMaxInvalidationHistory);

  // Throws `observability::ObservabilityError` for a class outside the
  // closed taxonomy. Widget identity and call site are bounded/sanitized
  // and optional.
  void record(std::string_view invalidation_class,
              std::optional<std::string> widget_id = std::nullopt,
              std::optional<std::string> call_site = std::nullopt);

  nlohmann::json snapshot() const;

  std::size_t capacity() const { return capacity_; }
  std::uint64_t evicted() const { return evicted_; }

private:
  std::size_t capacity_;
  std::uint64_t sequence_ = 0;
  std::uint64_t evicted_ = 0;
  std::map<std::string, std::uint64_t> counts_;
  std::deque<nlohmann::json> history_;
};

// The neutral runtime-state feed of AVUI-RUN-041/042. Every section is
// projected from the existing public registries at snapshot time; optional
// attachments stay non-owning and must outlive the collector. `snapshot` is
// a pure read (the writer-thread metric pushes go through
// `collect_frame_metrics` / `emit_runtime_metrics`).
class RuntimeDiagnostics {
public:
  // `application` must outlive the collector; the lifecycle observer is
  // removed in the destructor (teardown ownership).
  explicit RuntimeDiagnostics(
      Application &application, ViewWorkerSupervisor *workers = nullptr,
      data::ProviderManager *providers = nullptr,
      observability::ObservabilitySession *observability = nullptr,
      InvalidationDiagnostics *invalidations = nullptr);
  ~RuntimeDiagnostics();

  RuntimeDiagnostics(const RuntimeDiagnostics &) = delete;
  RuntimeDiagnostics &operator=(const RuntimeDiagnostics &) = delete;

  // Consume one widget-tree invalidation (AVUI-OBS-010); the class arrives
  // as the closed taxonomy spelling and is normalized to lowercase.
  void note_widget_invalidation(std::string_view invalidation_class,
                                std::string_view widget_id);

  // Fold one frame's metrics into the observability signal (OBS-008).
  // Requires an attached observability session; a closed session is
  // contained as a counted collection failure.
  void collect_frame_metrics(const render::FrameMetrics &metrics);

  // Push queue/task gauges into the metric registry. Emission is explicit
  // so `snapshot` stays a pure read.
  void emit_runtime_metrics();

  nlohmann::json snapshot() const;
  std::string serialize() const;

  std::uint64_t collection_failures() const { return collection_failures_; }

private:
  void note_lifecycle(const LifecycleNotification &notification);
  std::pair<std::map<std::string, std::uint64_t>,
            std::map<std::string, std::uint64_t>>
  scope_census(bool &truncated) const;
  nlohmann::json view_entries() const;
  nlohmann::json provider_section() const;
  nlohmann::json worker_section() const;
  // Live application/widget worker census (RUN-055). The native runtime
  // has no ApplicationWorkers twin, so applicationWorkers is always null
  // and total/truncated project the widget facility alone — a declared
  // cross-runtime difference recorded with the corpus.
  nlohmann::json worker_census_section() const;

  Application &application_;
  ViewWorkerSupervisor *worker_supervisor_;
  data::ProviderManager *provider_manager_;
  observability::ObservabilitySession *observability_;
  InvalidationDiagnostics *invalidations_;
  Application::LifecycleObserverId observer_id_;
  std::uint64_t lifecycle_sequence_ = 0;
  std::uint64_t lifecycle_evicted_ = 0;
  std::uint64_t collection_failures_ = 0;
  // Counter deltas since the previous emit_runtime_metrics() call.
  std::map<Lane, std::array<std::uint64_t, 5>> last_queue_counters_;
  std::deque<nlohmann::json> lifecycle_history_;
};

} // namespace avui::runtime
