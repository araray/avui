// Freshness presentation mapping — Table 7.20 (file 06 §7.6.5,
// AVUI-DAT-038/039). Freshness is the projection of provider lifecycle
// state and sample quality onto widget presentation; this module owns the
// mapping, the widget-side rendering is file 05 §6.1.2 (M3a
// PresentationStateMachine).
//
// The load-bearing rule (D01:DAT-021): a last-good value may remain on
// screen indefinitely, but it MUST be visually and semantically
// distinguishable from fresh data — the M3a markers `(stale)`/`(degraded)`/
// `(error)` supply the non-color distinctness (AVUI-WID-008).
//
// Staleness is computed from monotonic-clock sample timestamps against the
// declared stale_after, with a binding-level stale_after taking precedence
// over the provider window (AVUI-DAT-039); wall-clock time NEVER drives
// freshness. Staleness ages are measured only from the first good sample —
// a provider that has never produced shows the loading presentation, never
// the stale one (Table 7.20 no-sample-yet row).
//
// The FreshnessAttachment below is the PROVISIONAL M3b path wiring a
// provider to a DataWidget directly; the real source→target binding engine
// (Schema 7.2) is M3d — TODO(AVUI-DAT-032, M3d).
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstdint>
#include <optional>
#include <string>

#include <avui/data/manager.hpp>
#include <avui/widget/presentation.hpp>

namespace avui::data {

// The evaluated Table 7.20 row for a provider at a point in monotonic time.
struct FreshnessEvaluation {
    // The no-sample-yet row: provider CREATED/STARTING, or READY before the
    // first good sample → loading presentation; `freshness` is meaningless.
    bool no_sample = true;
    // The four-state mapping (meaningful when !no_sample).
    Freshness freshness = Freshness::Good;
    // Monotonic age of the last-good sample (0 when none).
    std::int64_t age_ms = 0;
    // The applicable freshness window after precedence resolution
    // (AVUI-DAT-039): binding override, else provider window, else none.
    std::optional<std::int64_t> effective_stale_after_ms;
};

// Table 7.20 evaluation (pure function; AVUI-DAT-039 monotonic-only).
FreshnessEvaluation evaluate_freshness(
    ProviderState state, bool has_good_sample, std::int64_t last_good_ms,
    std::int64_t now_ms, std::optional<std::int64_t> binding_stale_after_ms,
    std::optional<std::int64_t> provider_stale_after_ms) noexcept;

// The widget-side presentation for an evaluation: the no-sample-yet row
// maps onto the loading presentation (Table 7.20); the four freshness
// states map through the M3a AVUI-WID-009 hook.
PresentationState
presentation_for_evaluation(const FreshnessEvaluation& eval) noexcept;

// Convenience overload reading everything from a live Provider.
FreshnessEvaluation evaluate_freshness(
    const Provider& provider, std::int64_t now_ms,
    std::optional<std::int64_t> binding_stale_after_ms =
        std::nullopt) noexcept;

// PROVISIONAL (M3b) — the binding engine of M3d owns the real path
// (Schema 7.2; TODO(AVUI-DAT-032, M3d)). Attaches a DataWidget to a
// provider so the widget's presentation reflects provider freshness: state
// transitions and samples arrive over the manager's lane-2 fan-out, and an
// attachment-owned scheduler timer re-evaluates at the effective stale
// window crossing (so a binding-level stale_after override stales the
// widget even while the provider itself stays READY, AVUI-DAT-039).
//
// Delivery is queue-mediated: the widget updates when the runtime queue
// drains (single-writer discipline, AVUI-DAT-001). Detach by destruction.
class FreshnessAttachment {
  public:
    FreshnessAttachment(ProviderManager& manager, std::string provider_id,
                        DataWidget& widget,
                        std::optional<std::int64_t> binding_stale_after_ms =
                            std::nullopt);
    ~FreshnessAttachment();

    FreshnessAttachment(const FreshnessAttachment&) = delete;
    FreshnessAttachment& operator=(const FreshnessAttachment&) = delete;

    // Re-evaluate and apply now (also called internally on every event).
    void refresh();

  private:
    void arm_window_timer();

    ProviderManager* manager_;
    std::string provider_id_;
    DataWidget* widget_;
    std::optional<std::int64_t> binding_stale_after_ms_;
    ProviderManager::SubscriptionId sample_sub_ = 0;
    ProviderManager::SubscriptionId state_sub_ = 0;
    Scheduler::TimerId window_timer_ = 0;
    std::string last_error_; // display-safe error summary for the marker
    std::shared_ptr<bool> alive_ = std::make_shared<bool>(true);
};

} // namespace avui::data
