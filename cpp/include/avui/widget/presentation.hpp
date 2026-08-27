// Presentation states for data widgets — file 05 §6.1.2 Table 6.4
// (AVUI-WID-007…010). A data widget is any widget whose content is supplied
// by a model or provider; such widgets expose explicit presentation hooks
// for the seven states so an application never swaps widget types to
// represent provider status.
//
// Golden determinism (Table 6.4 cross-cutting rule): the default placeholder
// strings are fixed constants of the specification — `(empty)` and
// `loading…` are spec-pinned; the remaining states carry fixed non-color
// text markers so every state survives mono terminals and TERM=dumb
// (AVUI-WID-008). Spinner/animation state advances only through scheduler
// ticks admitted as explicit frame inputs — this module owns no animation.
//
// Freshness mapping (good/stale/degraded/error, file 06 §7.6.5) arrives via
// apply_freshness; the provider-side Table 7.20 mapping (including the
// no-sample-yet → loading row and the stale_after evaluation) is owned by
// `avui/data/freshness.hpp` (M3b, AVUI-DAT-038/039).
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstdint>
#include <functional>
#include <string>
#include <utility>

#include <nlohmann/json.hpp>

#include <avui/core/geometry.hpp>
#include <avui/render/style.hpp>
#include <avui/widget/widget.hpp>

namespace avui {

// The seven presentation states of Table 6.4 plus Normal (ordinary content —
// the spec's states are overlays on normal content, not a replacement).
enum class PresentationState : std::uint8_t {
    Normal,
    Empty,
    Loading,
    Stale,
    Degraded,
    Error,
    Unavailable,
    PermissionDenied,
};

const char* to_string(PresentationState state) noexcept;

// Fixed placeholder constants (Table 6.4, AVUI-WID-007/008). The loading
// marker is the exact static reduced-motion marker `loading…` (U+2026,
// file 04 §5.3.5).
inline constexpr const char* kEmptyPlaceholder = "(empty)";
inline constexpr const char* kLoadingPlaceholder = "loading\xE2\x80\xA6";
inline constexpr const char* kStaleMarker = "(stale)";
inline constexpr const char* kDegradedMarker = "(degraded)";
inline constexpr const char* kErrorMarker = "(error)";
inline constexpr const char* kUnavailableMarker = "(unavailable)";
inline constexpr const char* kDeniedMarker = "(denied)";

// Provider freshness values (file 06 §7.6.5); the four-state mapping to
// presentation states is the widget-side hook of AVUI-WID-009. The
// no-sample-yet row of Table 7.20 is handled provider-side
// (avui/data/freshness.hpp, M3b) and maps onto Loading.
enum class Freshness : std::uint8_t { Good, Stale, Degraded, Error };

// Freshness → presentation mapping hook (AVUI-WID-009). Last-good content
// retention is the DataWidget subclass's concern; the provider-side
// evaluation of Table 7.20 lives in avui/data/freshness.hpp (M3b).
PresentationState presentation_for_freshness(Freshness freshness) noexcept;

// The state machine proper: transition bookkeeping + placeholder rendering.
// Distinctness (AVUI-WID-008): every state renders a non-color text marker,
// distinguishable from normal content and from each other.
class PresentationStateMachine {
  public:
    // Per-transition context: a display-safe summary (sanitized upstream,
    // AVUI-TXT-006) shown with the error/degraded markers.
    struct Context {
        std::string message;
    };

    PresentationState state() const noexcept { return state_; }
    const std::string& message() const noexcept { return message_; }

    // Configured empty placeholder (Table 6.4); defaults to the exact fixed
    // string `(empty)`.
    void set_empty_text(std::string text) { empty_text_ = std::move(text); }

    // Transition hook (observation only; side effects belong to the owning
    // widget's on_enter_presentation_state).
    std::function<void(PresentationState from, PresentationState to)>
        on_transition;

    // Returns false on a same-state no-op (AVUI-STA-006 analogue).
    bool set(PresentationState next, Context context = {});

    // The golden-exact placeholder text for the current state.
    std::string placeholder_text() const;

    // Write the placeholder into the content region, top-left, through the
    // bounded Painter (clipped by the Painter itself, AVUI-REN-004).
    void render_placeholder(Painter& painter, Rect content,
                            const Style& style) const;

  private:
    PresentationState state_ = PresentationState::Normal;
    std::string message_;
    std::string empty_text_ = kEmptyPlaceholder;
};

// Mixin for data widgets (AVUI-WID-007): Widget + the Table 6.4 machine.
// The placeholder states participate in focus traversal as ordinary content
// — this class adds no focus trap or focus stealing (containment,
// AVUI-WID-010); focusability stays whatever the widget type declared.
class DataWidget : public Widget {
  public:
    explicit DataWidget(WidgetConfig config) : Widget(std::move(config)) {}

    PresentationStateMachine& presentation() noexcept { return presentation_; }
    PresentationState presentation_state() const noexcept {
        return presentation_.state();
    }
    void set_empty_text(std::string text) {
        presentation_.set_empty_text(std::move(text));
    }

    // Enter a presentation state: machine transition + availability/stale
    // projections onto the orthogonal dimensions (Table 3.7) + invalidation.
    void set_presentation_state(PresentationState next,
                                PresentationStateMachine::Context context = {});
    // Freshness presentation hook (AVUI-WID-009; full mapping M3b).
    void apply_freshness(Freshness freshness,
                         PresentationStateMachine::Context context = {}) {
        set_presentation_state(presentation_for_freshness(freshness),
                               std::move(context));
    }

    nlohmann::json inspect() const override;

  protected:
    // Renders the placeholder for non-Normal states; delegates to
    // paint_content for Normal. Last-good content retention (stale/degraded
    // rendering *with* content, AVUI-WID-009) is the subclass's concern —
    // it overrides on_paint and consults presentation_state().
    void on_paint(Painter& painter) const override;
    // Normal-state content. Pure and idempotent (AVUI-REN-006).
    virtual void paint_content(Painter& painter) const;
    // State-entry side effects (Table 6.4 interaction column: e.g. clearing
    // cursor/selection on Empty). Default: none.
    virtual void on_enter_presentation_state(PresentationState state);

  private:
    PresentationStateMachine presentation_;
};

} // namespace avui
