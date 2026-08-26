// AVUI overflow policies (§5.4.5, AVUI-LAY-008): when content exceeds its
// arranged extent exactly one declared policy applies per axis — clip
// (default), wrap, ellipsis, scroll, marquee, or strict-error. Layout
// records the policy DECISION here; the paint-side mechanics (wrap reflow
// per §5.3.3, ellipsis glyph placement, marquee ticks) belong to the widget
// paint path (M3) — except that measurement under `wrap` must already agree
// with paint (AVUI-LAY-005), and marquee must honor the reduced-motion
// preference (AVUI-TXT-007) by degrading to a static ellipsis.
#pragma once

#include <cstdint>
#include <string>
#include <string_view>

#include <avui/core/geometry.hpp>

namespace avui::layout {

enum class OverflowPolicy : std::uint8_t {
    Clip,        // hard cut at the content rect (default)
    Wrap,        // reflow per §5.3.3, consuming more height
    Ellipsis,    // grapheme-boundary truncation with a marker (§5.3.3)
    Scroll,      // viewport offset within a scroll view
    Marquee,     // scheduler-driven horizontal animation (§5.3.5 gated)
    StrictError, // layout error surfaced through diagnostics [file 14]
};

enum class EllipsisPlacement : std::uint8_t { End, Start, Middle };

const char* to_string(OverflowPolicy p);
const char* to_string(EllipsisPlacement p);
// Parse the data-form spellings: clip | wrap | ellipsis | scroll | marquee |
// strict-error. Returns false on unknown text (never reinterpretation).
bool overflow_policy_from_string(std::string_view s, OverflowPolicy& out);

// The recorded outcome of applying overflow policies to a measured/arranged
// pair (AVUI-LAY-008: "every policy decision is recorded in the layout
// inspection data of §5.4.6").
struct OverflowDecision {
    OverflowPolicy policy_x = OverflowPolicy::Clip;
    OverflowPolicy policy_y = OverflowPolicy::Clip;
    bool overflow_x = false; // measured exceeds arranged on the axis
    bool overflow_y = false;
    // Applied outcomes (paint mechanics are M3; layout records the intent):
    bool clipped_x = false;     // hard cut at the arranged extent
    bool clipped_y = false;
    bool reflowed = false;      // wrap: height grew under the width constraint
    bool ellipsis_x = false;    // truncation marker (one cell, §5.3.3)
    EllipsisPlacement ellipsis_placement = EllipsisPlacement::End;
    bool scrolled = false;      // viewport offsets in effect (scroll view)
    bool marquee_static = false; // reduced motion: static ellipsis instead
    bool error = false;          // strict-error tripped (diagnostics, file 14)
    std::string detail;

    bool overflowed() const { return overflow_x || overflow_y; }
};

bool operator==(const OverflowDecision& a, const OverflowDecision& b);
inline bool operator!=(const OverflowDecision& a, const OverflowDecision& b) {
    return !(a == b);
}

// Resolve the per-axis overflow decision for a widget whose intrinsic
// measurement `measured` exceeds its arranged content extent. Pure and
// deterministic. `reduced_motion` is the AVUI-TXT-007 preference projection.
OverflowDecision resolve_overflow(OverflowPolicy policy_x,
                                  OverflowPolicy policy_y, Size measured,
                                  Size arranged,
                                  EllipsisPlacement placement =
                                      EllipsisPlacement::End,
                                  bool reduced_motion = false);

} // namespace avui::layout
