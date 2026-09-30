// Tag-scoped telemetry series (file 08 §9.6.3, AVUI-TAG-026 / OBS-017).
//
// One bounded engine per application attributes the four normative series —
// `frame.paint_ms`, `provider.errors`, `invalidations`, and `events` — to
// active telemetry queries by membership at emission time. Attribution is
// evaluation of the compiled §9.2.2 predicate core against the live tag
// index (AVUI-TAG-024: one engine, no private selector semantics);
// overlapping queries each count independently. Cardinality is bounded: at
// most 32 queries are active per application, each aggregated over the
// registry's fixed windows with counters only — no per-event buffering.
// Deactivating a query discards its series; close is idempotent.
//
// The engine emits exclusively into the one closed OBS-002 metric registry
// (the reserved `avui.telemetry.*` identities with the stable `query`
// dimension), so telemetry is queryable through the same metrics surface as
// every other signal — no adapter-specific endpoint and no private metric
// store. The activation-error history is bounded with visible overflow.
//
// Parity contract with python/avui/observability/telemetry.py: identical
// constants, identical attribution/ceiling/removal semantics, and
// byte-identical canonical snapshots of the shared corpus at
// tests/telemetry/avui_tag_telemetry_v1.json.
#pragma once

#include <cstddef>
#include <cstdint>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/observability/metrics.hpp>
#include <avui/observability/session.hpp>
#include <avui/tags/index.hpp>
#include <avui/tags/predicate.hpp>

namespace avui::observability {

inline constexpr std::size_t kMaxTelemetryQueries = 32;
inline constexpr std::size_t kQueryIdentityMaxBytes = 512;
inline constexpr std::size_t kQueryErrorHistoryMax = 64;
inline constexpr std::string_view kTelemetrySchema = "avui.telemetry/v1";

inline constexpr std::string_view kFramePaintMsMetric =
    "avui.telemetry.frame_paint_ms";
inline constexpr std::string_view kProviderErrorsMetric =
    "avui.telemetry.provider_errors";
inline constexpr std::string_view kInvalidationsMetric =
    "avui.telemetry.invalidations";
inline constexpr std::string_view kEventsMetric = "avui.telemetry.events";

// Canonical series order (frozen by the shared fixture).
inline constexpr std::string_view kTelemetryMetrics[] = {
    kFramePaintMsMetric,
    kProviderErrorsMetric,
    kInvalidationsMetric,
    kEventsMetric,
};

struct TelemetryQuery {
  std::string query_id;
  std::string text;
  std::string normalized_text;
};

struct TelemetryQueryError {
  std::string query_id;
  std::string text;
  std::string code;
  std::string message;
  std::optional<std::size_t> position;
  std::string hint;
};

// --- query/overlay projections (AVUI-OBS-017/003) --------------------------
//
// Parity contract with python/avui/observability/telemetry_projection.py:
// identical constants, identical aggregation/label semantics, and identical
// label text over engine-produced snapshots (whose series values are
// integers). Pure functions over the snapshot document: no engine state is
// touched and nothing is emitted.

inline constexpr std::string_view kTelemetryProjectionSchema =
    "avui.telemetry-projection/v1";
inline constexpr std::size_t kMaxProjectedQueries = 32;
inline constexpr std::size_t kMaxOverlayLabels = 16;
inline constexpr std::size_t kMaxOverlayLabelBytes = 96;

// Per active query, per metric aggregated totals over the series carrying
// the `query` dimension. Throws ObservabilityError when the document is not
// the canonical snapshot shape.
nlohmann::json query_projection(const nlohmann::json &snapshot);

// Bounded deterministic overlay labels, sorted (query, metric) ordering —
// the dev-inspector tags view renders these in its telemetry lane.
std::vector<std::string> overlay_projection(const nlohmann::json &snapshot);

// The doctor/inspector-facing bounded summary of the telemetry state.
nlohmann::json projection_summary(const nlohmann::json &snapshot);

// Bounded tag-scoped telemetry attribution over one live tag index. The
// engine holds no per-event buffers: every emission folds into the
// fixed-window counter/histogram series of the injected metric registry,
// keyed by the stable `query` dimension value. Argument failures throw the
// module's structured `ObservabilityError` before any mutation; activation
// compile failures are recorded as bounded query errors and leave the
// engine state unchanged. Emissions after close throw the stable
// `ObservabilityClosedError`. Unmounted subjects attribute to nothing.
class TagTelemetryEngine {
public:
  explicit TagTelemetryEngine(const tags::TagIndex &index,
                              MetricRegistry &metrics,
                              std::size_t max_queries = kMaxTelemetryQueries);

  bool closed() const noexcept;
  std::size_t max_queries() const noexcept;
  std::vector<TelemetryQuery> active_queries() const;
  std::vector<TelemetryQueryError> errors() const;
  std::uint64_t errors_overflow() const noexcept;

  // Compile `text` through §9.2.2 and bind it as an active query. Returns
  // true when the query became active. A compile failure records one
  // bounded error and returns false; an already-active query id or the
  // 33rd distinct query throws before any state changes.
  bool activate(const std::string &query_id, std::string_view text);

  // Remove one active query and discard its series identity.
  bool deactivate(const std::string &query_id);

  void emit_frame_paint_ms(std::int64_t duration_ms,
                           const tags::TaggableNode &subject);
  void emit_provider_error(const tags::TaggableNode &subject);
  void emit_invalidation(const tags::TaggableNode &subject);
  void emit_event(const tags::TaggableNode &subject, std::uint64_t count = 1);

  // Canonical telemetry query snapshot document; readable after close.
  nlohmann::json snapshot() const;

  // Deterministic canonical JSON of `snapshot()`.
  std::string serialize() const;

  // Discard every series; idempotent.
  void close();

private:
  struct Active {
    std::string query_id;
    std::string text;
    std::optional<tags::Matcher> matcher;
  };

  void guard(std::string_view operation) const;
  void emit_counter(const std::string &metric, std::uint64_t value,
                    const tags::TaggableNode &subject);
  void record_error(const std::string &query_id, std::string_view text,
                    const tags::CompileResult &result);

  const tags::TagIndex &index_;
  MetricRegistry &metrics_;
  std::size_t max_queries_;
  std::vector<Active> active_; // activation order
  std::vector<TelemetryQueryError> errors_;
  std::uint64_t errors_overflow_ = 0;
  bool closed_ = false;
};

} // namespace avui::observability
