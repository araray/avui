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
    std::optional<std::int64_t> binding_stale_after_ms) {
    // The real binding path (M3d, AVUI-DAT-032): a Schema 7.2 binding from
    // the provider to a discard sink on the widget; the binding owns the
    // lane-2 subscriptions, the bounded queue, and the stale-crossing timer.
    targets_.register_widget(std::string(widget.id()), &widget);
    PropertyAdapter sink;
    sink.type = "any";
    sink.assign = [this](const nlohmann::json& value, std::string&) {
        last_value_ = value; // discard sink: freshness-only attachment
        return true;
    };
    sink.current = [this] { return last_value_; };
    targets_.expose(std::string(widget.id()), "value", std::move(sink));

    BindingDeclaration decl;
    decl.id = "freshness:" + provider_id;
    decl.source = "provider:" + provider_id;
    decl.target = "widget:" + std::string(widget.id()) + ".value";
    decl.type = "any";
    decl.on_error = ErrorPolicy::KeepLastGood;
    if (binding_stale_after_ms.has_value()) {
        decl.stale_after =
            static_cast<double>(*binding_stale_after_ms) / 1000.0;
    }

    BindingContext context;
    context.providers = &manager;
    context.widgets = &targets_;
    BindingServices services;
    services.queue = &manager.queue();
    services.scheduler = &manager.scheduler();
    services.clock = &manager.app().clock();
    builtin_registry_ = TransformRegistry::with_builtins();
    binding_ = std::make_unique<Binding>(std::move(decl), context, services,
                                         builtin_registry_.get());
}

FreshnessAttachment::~FreshnessAttachment() = default;

void FreshnessAttachment::refresh() {
    if (binding_ != nullptr) {
        binding_->refresh_freshness();
    }
}

} // namespace avui::data
