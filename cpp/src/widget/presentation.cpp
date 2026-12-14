// Presentation-state machine implementation — Table 6.4 (AVUI-WID-007…010).
#include <avui/widget/presentation.hpp>

#include <utility>

#include <avui/render/canvas.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/spinner_catalog.hpp>

namespace avui {

const char* to_string(PresentationState state) noexcept {
    switch (state) {
    case PresentationState::Normal:           return "normal";
    case PresentationState::Empty:            return "empty";
    case PresentationState::Loading:          return "loading";
    case PresentationState::Stale:            return "stale";
    case PresentationState::Degraded:         return "degraded";
    case PresentationState::Error:            return "error";
    case PresentationState::Unavailable:      return "unavailable";
    case PresentationState::PermissionDenied: return "permission-denied";
    }
    return "?";
}

PresentationState presentation_for_freshness(Freshness freshness) noexcept {
    // AVUI-WID-009 hook: the four freshness values of file 06 §7.6.5 map
    // onto the widget-side states; last-good retention is the subclass's.
    switch (freshness) {
    case Freshness::Good:     return PresentationState::Normal;
    case Freshness::Stale:    return PresentationState::Stale;
    case Freshness::Degraded: return PresentationState::Degraded;
    case Freshness::Error:    return PresentationState::Error;
    }
    return PresentationState::Normal;
}

bool PresentationStateMachine::set(PresentationState next, Context context) {
    if (next == state_ && context.message == message_) {
        return false;
    }
    const PresentationState from = state_;
    state_ = next;
    message_ = std::move(context.message);
    if (on_transition) {
        on_transition(from, next);
    }
    return true;
}

std::string PresentationStateMachine::placeholder_text(const char* frame) const {
    // Golden-exact strings (Table 6.4 cross-cutting determinism rule).
    switch (state_) {
    case PresentationState::Normal:
        return {};
    case PresentationState::Empty:
        return empty_text_; // configured; defaults to "(empty)"
    case PresentationState::Loading:
        // OBS-022: an animated frame substitutes the static marker.
        return frame != nullptr && *frame != '\0'
                   ? std::string(frame)
                   : std::string(kLoadingPlaceholder);
    case PresentationState::Stale:
        return kStaleMarker;
    case PresentationState::Degraded:
        return kDegradedMarker;
    case PresentationState::Error:
        // Display-safe summary (sanitized upstream); detail goes through
        // the inspector, never inline (Table 6.4).
        return message_.empty() ? std::string(kErrorMarker)
                                : std::string(kErrorMarker) + " " + message_;
    case PresentationState::Unavailable:
        return kUnavailableMarker;
    case PresentationState::PermissionDenied:
        return kDeniedMarker;
    }
    return {};
}

void PresentationStateMachine::render_placeholder(Painter& painter,
                                                  Rect content,
                                                  const Style& style,
                                                  const char* frame) const {
    if (state_ == PresentationState::Normal || content.empty()) {
        return;
    }
    painter.write_text(content.origin, placeholder_text(frame), style);
}

DataWidget::DataWidget(WidgetConfig config)
    : Widget(std::move(config)),
      animated_loading_(&properties(), "animated_loading", [] {
          PropertyDeclaration<bool> declaration;
          declaration.initial = false;
          declaration.invalidation = InvalidationClass::Paint;
          declaration.config_eligible = true;
          return declaration;
      }()),
      spinner_(&properties(), "spinner", [] {
          PropertyDeclaration<std::string> declaration;
          declaration.initial = widgets::kDefaultSpinnerName;
          declaration.normalize = [](const std::string& value) {
              return normalize_spinner(value);
          };
          declaration.invalidation = InvalidationClass::Paint;
          declaration.config_eligible = true;
          return declaration;
      }()) {
    animated_loading_.add_observer([this](const bool&, const bool&) {
        sync_loading_timer();
    });
}

std::string DataWidget::normalize_spinner(const std::string& value) {
    if (value.empty()) {
        throw PropertyError("presentation.spinner: expected a spinner name");
    }
    if (widgets::default_spinner_registry().lookup(value) == nullptr) {
        throw PropertyError("presentation.spinner: no registered spinner "
                            "named '" +
                            value + "'");
    }
    return value;
}

const char* DataWidget::loading_frame() const {
    if (!animated_loading_.get() ||
        presentation_.state() != PresentationState::Loading) {
        return nullptr;
    }
    const widgets::SpinnerSpec* spec =
        widgets::default_spinner_registry().lookup(spinner_.get());
    if (spec == nullptr) {
        return nullptr;
    }
    Scheduler* scheduler = tree() != nullptr ? tree()->scheduler() : nullptr;
    if (scheduler != nullptr && scheduler->reduced_motion()) {
        return spec->frames[0].c_str();
    }
    const std::string* frame =
        widgets::default_spinner_registry().frame_at(spinner_.get(),
                                                     loading_phase_);
    return frame != nullptr ? frame->c_str() : nullptr;
}

void DataWidget::sync_loading_timer() {
    loading_phase_ = 0;
    update_loading_timer();
}

void DataWidget::update_loading_timer() {
    Scheduler* scheduler = tree() != nullptr ? tree()->scheduler() : nullptr;
    const bool want =
        mounted() && !loading_suspended_ && animated_loading_.get() &&
        presentation_.state() == PresentationState::Loading &&
        scheduler != nullptr && !scheduler->reduced_motion() &&
        widgets::default_spinner_registry().lookup(spinner_.get()) != nullptr;
    if (want && loading_timer_ == 0) {
        loading_scheduler_ = scheduler;
        std::weak_ptr<int> guard = loading_alive_;
        loading_timer_ = scheduler->call_every(
            kSpinnerTickMs,
            [this, guard] {
                if (!guard.expired()) {
                    loading_tick();
                }
            },
            widget_scope());
    } else if (!want && loading_timer_ != 0) {
        cancel_loading_timer();
    }
}

void DataWidget::cancel_loading_timer() {
    if (loading_timer_ != 0 && loading_scheduler_ != nullptr) {
        loading_scheduler_->cancel(loading_timer_);
    }
    loading_timer_ = 0;
    loading_scheduler_ = nullptr;
}

void DataWidget::loading_tick() {
    Scheduler* scheduler = tree() != nullptr ? tree()->scheduler() : nullptr;
    if (!mounted() || scheduler == nullptr) {
        return;
    }
    const widgets::SpinnerSpec* spec =
        widgets::default_spinner_registry().lookup(spinner_.get());
    if (scheduler->reduced_motion() || spec == nullptr) {
        // Self-heal: stop ticking and repaint the static marker.
        update_loading_timer();
        mark_content_paint_invalidated();
        return;
    }
    const std::int64_t cycle = static_cast<std::int64_t>(spec->frames.size()) *
                              spec->interval_frames;
    loading_phase_ = (loading_phase_ + 1) % cycle;
    mark_content_paint_invalidated();
}

void DataWidget::set_presentation_state(
    PresentationState next, PresentationStateMachine::Context context) {
    if (!presentation_.set(next, std::move(context))) {
        return;
    }
    // Project onto the orthogonal availability dimension (Table 3.7): the
    // availability values LOADING/ERROR/UNAVAILABLE come from file 02.
    switch (next) {
    case PresentationState::Loading:
        set_availability(Availability::LOADING);
        break;
    case PresentationState::Error:
        set_availability(Availability::ERROR);
        break;
    case PresentationState::Unavailable:
        set_availability(Availability::UNAVAILABLE);
        break;
    default:
        set_availability(Availability::AVAILABLE);
        break;
    }
    // Stale projection feeding the style overlay (file 06 §7.6.5).
    set_stale_projection(next == PresentationState::Stale);
    mark_invalidated(InvalidationClass::Paint);
    update_loading_timer();
    on_enter_presentation_state(next);
}

void DataWidget::on_enter_presentation_state(PresentationState) {}

void DataWidget::on_paint(Painter& painter) const {
    if (presentation_.state() != PresentationState::Normal) {
        presentation_.render_placeholder(painter, content_rect(),
                                         resolved_style(),
                                         loading_frame());
        return;
    }
    paint_content(painter);
}

void DataWidget::paint_content(Painter&) const {}

void DataWidget::on_ready() { update_loading_timer(); }

void DataWidget::on_suspend() {
    loading_suspended_ = true;
    update_loading_timer();
}

void DataWidget::on_resume() {
    loading_suspended_ = false;
    update_loading_timer();
}

void DataWidget::on_reduced_motion_changed(bool) { update_loading_timer(); }

void DataWidget::on_dispose() {
    cancel_loading_timer();
    Widget::on_dispose();
}

nlohmann::json DataWidget::inspect() const {
    nlohmann::json j = Widget::inspect();
    j["presentation_state"] = to_string(presentation_.state());
    if (!presentation_.message().empty()) {
        j["presentation_message"] = presentation_.message();
    }
    return j;
}

} // namespace avui
