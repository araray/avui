// Presentation-state machine implementation — Table 6.4 (AVUI-WID-007…010).
#include <avui/widget/presentation.hpp>

#include <utility>

#include <avui/render/canvas.hpp>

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

std::string PresentationStateMachine::placeholder_text() const {
    // Golden-exact strings (Table 6.4 cross-cutting determinism rule).
    switch (state_) {
    case PresentationState::Normal:
        return {};
    case PresentationState::Empty:
        return empty_text_; // configured; defaults to "(empty)"
    case PresentationState::Loading:
        return kLoadingPlaceholder; // the exact static marker `loading…`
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
                                                  const Style& style) const {
    if (state_ == PresentationState::Normal || content.empty()) {
        return;
    }
    painter.write_text(content.origin, placeholder_text(), style);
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
    on_enter_presentation_state(next);
}

void DataWidget::on_enter_presentation_state(PresentationState) {}

void DataWidget::on_paint(Painter& painter) const {
    if (presentation_.state() != PresentationState::Normal) {
        presentation_.render_placeholder(painter, content_rect(),
                                         resolved_style());
        return;
    }
    paint_content(painter);
}

void DataWidget::paint_content(Painter&) const {}

nlohmann::json DataWidget::inspect() const {
    nlohmann::json j = Widget::inspect();
    j["presentation_state"] = to_string(presentation_.state());
    if (!presentation_.message().empty()) {
        j["presentation_message"] = presentation_.message();
    }
    return j;
}

} // namespace avui
