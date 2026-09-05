// Model-buffer metric producers for the one OBS-002 registry (AVUI-DAT-025).
//
// File 06 §7.5.1 (AVUI-DAT-025) requires every record-bearing model's loss
// and capacity accounting to surface in metrics; Table 14.20 owns the
// signal and file 13 §14.4.1 owns the pipeline. This adapter is the one
// producer: it projects a record model's declared buffer statistics into
// the closed `avui.model.*` metric identities, dimensioned by the model's
// registered identity. Counter identities are cumulative, so the adapter
// tracks one bounded last-projected tuple per model id and emits
// deterministic deltas; capacity is a gauge and re-projected in full every
// call. Tracking is bounded with a visible structured failure past 256
// models — never a silent fold into the `*` overflow value — and
// forget/reset own teardown. Collection flows through the disabled
// registry's zero-retention path untouched, so disabling metrics disables
// the projection entirely.
//
// Parity contract with python/avui/observability/model_metrics.py:
// identical identities, identical delta/baseline semantics, identical
// tracking bounds.
#pragma once

#include <cstddef>
#include <cstdint>
#include <string>
#include <vector>

#include <avui/data/buffers.hpp>
#include <avui/data/models.hpp>
#include <avui/observability/fields.hpp>
#include <avui/observability/metrics.hpp>

namespace avui::observability {

inline constexpr std::size_t kMaxTrackedModels = 256;

class ModelMetricsAdapter {
public:
  explicit ModelMetricsAdapter(MetricRegistry &metrics);

  // The tracked model identities in first-projection order.
  const std::vector<std::string> &tracked_models() const;

  // Emit the buffer accounting delta of one record model. A non-record
  // model (scalar, object, selection, tree, validation) owns no bounded
  // buffer and is a structured rejection — never a silent zero. The first
  // projection of a model id is the counter baseline (capacity gauge only);
  // later projections emit monotonic deltas.
  void project(const data::Model &model);
  void project(const data::KeyedListModel &model);
  void project(const data::TableModel &model);
  void project(const data::StreamModel &model);

  // Stop tracking one model id; its series identity stays in the registry
  // until the fixed windows roll over. Returns false when untracked.
  bool forget(const std::string &model_id);

  // Stop tracking every model id; idempotent teardown.
  void reset();

private:
  struct Last {
    std::uint64_t ingested;
    std::uint64_t dropped;
    std::uint64_t summarized;
    std::uint64_t malformed;
    std::uint64_t collisions;
  };

  void project_common(const std::string &model_id,
                      const data::RecordBuffer &buffer, std::uint64_t malformed,
                      std::uint64_t collisions);
  const Last *find_last(const std::string &model_id) const;
  Last *find_last(const std::string &model_id);
  void emit_delta(const std::string &metric, std::uint64_t delta,
                  const std::string &model_id);

  MetricRegistry &metrics_;
  std::vector<std::string> tracked_; // first-projection order
  std::vector<Last> last_;           // parallel to tracked_
};

} // namespace avui::observability
