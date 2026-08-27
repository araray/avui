// Freshness presentation mapping implementation — Table 7.20
// (AVUI-DAT-038/039).
#include <avui/data/freshness.hpp>

#include <utility>

namespace avui::data {

FreshnessEvaluation evaluate_freshness(
    ProviderState state, bool has_good_sample, std::int64_t last_good_ms,
    std::int64_t now_ms, std::optional<std::int64_t> binding_stale_after_ms,
    std::optional<std::int64_t> provider_stale_after_ms) noexcept {
    FreshnessEvaluation eval;
    // Precedence (AVUI-DAT-039): a declared binding value wins; otherwise
    // the provider window applies; when neither exists the binding never
    // auto-stales.
    eval.effective_stale_after_ms = binding_stale_after_ms.has_value()
                                        ? binding_stale_after_ms
                                        : provider_stale_after_ms;

    switch (state) {
    case ProviderState::CREATED:
    case ProviderState::STARTING:
        // No sample yet (Table 7.20 row 1): loading presentation.
        eval.no_sample = true;
        return eval;
    case ProviderState::READY:
    case ProviderState::STOPPING:
    case ProviderState::STOPPED:
        if (!has_good_sample) {
            // READY before the first good sample is still the no-sample-yet
            // row; STOPPING/STOPPED without data freezes at loading
            // ("presentation unchanged until disposal", Table 7.2).
            eval.no_sample = true;
            return eval;
        }
        break;
    case ProviderState::STALE:
        // Reachable only with a last-good value (Table 7.3 guard).
        break;
    case ProviderState::DEGRADED:
        eval.no_sample = false;
        eval.freshness = Freshness::Degraded;
        eval.age_ms = now_ms >= last_good_ms ? now_ms - last_good_ms : 0;
        return eval;
    case ProviderState::FAILED:
        // Error placeholder; last-good content may remain visible but
        // visually distinct (Table 7.20 Error row).
        eval.no_sample = false;
        eval.freshness = Freshness::Error;
        return eval; // age is not meaningful to the error presentation
    }
    eval.no_sample = false;
    eval.age_ms = now_ms >= last_good_ms ? now_ms - last_good_ms : 0;
    if (state == ProviderState::STALE ||
        (eval.effective_stale_after_ms.has_value() &&
         eval.age_ms > *eval.effective_stale_after_ms)) {
        eval.freshness = Freshness::Stale;
    } else {
        eval.freshness = Freshness::Good;
    }
    return eval;
}

PresentationState
presentation_for_evaluation(const FreshnessEvaluation& eval) noexcept {
    if (eval.no_sample) {
        return PresentationState::Loading;
    }
    return presentation_for_freshness(eval.freshness); // AVUI-WID-009 hook
}

FreshnessEvaluation
evaluate_freshness(const Provider& provider, std::int64_t now_ms,
                   std::optional<std::int64_t> binding_stale_after_ms) noexcept {
    return evaluate_freshness(provider.state(), provider.has_good_sample(),
                              provider.last_good_timestamp_ms(), now_ms,
                              binding_stale_after_ms,
                              provider.config().stale_after_ms);
}

FreshnessAttachment::FreshnessAttachment(
    ProviderManager& manager, std::string provider_id, DataWidget& widget,
    std::optional<std::int64_t> binding_stale_after_ms)
    : manager_(&manager), provider_id_(std::move(provider_id)),
      widget_(&widget), binding_stale_after_ms_(binding_stale_after_ms) {
    std::weak_ptr<bool> alive(alive_);
    // Sample quality participates in freshness (Table 7.20: sample
    // quality: degraded/error rows).
    sample_sub_ = manager_->subscribe(
        provider_id_, [this, alive](const Sample& sample) {
            if (auto keep = alive.lock(); keep && *keep) {
                if (sample.quality == SampleQuality::Error &&
                    sample.metadata.contains("error")) {
                    last_error_ =
                        sample.metadata.at("error").get<std::string>();
                } else if (sample.quality == SampleQuality::Good) {
                    last_error_.clear();
                }
                refresh();
            }
        });
    state_sub_ = manager_->subscribe_state(
        provider_id_, [this, alive](const Event& event) {
            if (auto keep = alive.lock(); keep && *keep) {
                const auto& p = event.payload;
                if (p.contains("error") && p.at("error").is_string()) {
                    last_error_ = p.at("error").get<std::string>();
                }
                refresh();
            }
        });
    refresh();
}

FreshnessAttachment::~FreshnessAttachment() {
    *alive_ = false;
    if (window_timer_ != 0) {
        manager_->scheduler().cancel(window_timer_);
        window_timer_ = 0;
    }
    if (sample_sub_ != 0) {
        manager_->unsubscribe(sample_sub_);
    }
    if (state_sub_ != 0) {
        manager_->unsubscribe(state_sub_);
    }
}

void FreshnessAttachment::refresh() {
    const Provider* provider = manager_->lookup(provider_id_);
    if (provider == nullptr) {
        return;
    }
    const FreshnessEvaluation eval = evaluate_freshness(
        *provider, manager_->scheduler().now_ms(), binding_stale_after_ms_);
    PresentationStateMachine::Context context;
    context.message = last_error_;
    widget_->set_presentation_state(presentation_for_evaluation(eval),
                                    std::move(context));
    arm_window_timer();
}

void FreshnessAttachment::arm_window_timer() {
    if (window_timer_ != 0) {
        manager_->scheduler().cancel(window_timer_);
        window_timer_ = 0;
    }
    const Provider* provider = manager_->lookup(provider_id_);
    if (provider == nullptr || !provider->has_good_sample()) {
        return;
    }
    const FreshnessEvaluation eval = evaluate_freshness(
        *provider, manager_->scheduler().now_ms(), binding_stale_after_ms_);
    if (!eval.effective_stale_after_ms.has_value() ||
        eval.freshness == Freshness::Stale) {
        return;
    }
    // Scheduler-driven staleness crossing (AVUI-DAT-039): re-evaluate at
    // last-good + effective window, even when the crossing is earlier than
    // the provider's own window (binding override precedence).
    const std::int64_t deadline = provider->last_good_timestamp_ms() +
                                  *eval.effective_stale_after_ms;
    std::weak_ptr<bool> alive(alive_);
    window_timer_ = manager_->scheduler().call_at(deadline, [this, alive] {
        if (auto keep = alive.lock(); keep && *keep) {
            window_timer_ = 0;
            refresh();
        }
    });
}

} // namespace avui::data
