// Overflow policy decisions (§5.4.5, AVUI-LAY-008).
#include <avui/layout/overflow.hpp>

namespace avui::layout {

const char* to_string(OverflowPolicy p) {
    switch (p) {
    case OverflowPolicy::Clip:
        return "clip";
    case OverflowPolicy::Wrap:
        return "wrap";
    case OverflowPolicy::Ellipsis:
        return "ellipsis";
    case OverflowPolicy::Scroll:
        return "scroll";
    case OverflowPolicy::Marquee:
        return "marquee";
    case OverflowPolicy::StrictError:
        return "strict-error";
    }
    return "clip";
}

const char* to_string(EllipsisPlacement p) {
    switch (p) {
    case EllipsisPlacement::End:
        return "end";
    case EllipsisPlacement::Start:
        return "start";
    case EllipsisPlacement::Middle:
        return "middle";
    }
    return "end";
}

bool overflow_policy_from_string(std::string_view s, OverflowPolicy& out) {
    if (s == "clip") {
        out = OverflowPolicy::Clip;
    } else if (s == "wrap") {
        out = OverflowPolicy::Wrap;
    } else if (s == "ellipsis") {
        out = OverflowPolicy::Ellipsis;
    } else if (s == "scroll") {
        out = OverflowPolicy::Scroll;
    } else if (s == "marquee") {
        out = OverflowPolicy::Marquee;
    } else if (s == "strict-error") {
        out = OverflowPolicy::StrictError;
    } else {
        return false;
    }
    return true;
}

bool operator==(const OverflowDecision& a, const OverflowDecision& b) {
    return a.policy_x == b.policy_x && a.policy_y == b.policy_y &&
           a.overflow_x == b.overflow_x && a.overflow_y == b.overflow_y &&
           a.clipped_x == b.clipped_x && a.clipped_y == b.clipped_y &&
           a.reflowed == b.reflowed && a.ellipsis_x == b.ellipsis_x &&
           a.ellipsis_placement == b.ellipsis_placement &&
           a.scrolled == b.scrolled && a.marquee_static == b.marquee_static &&
           a.error == b.error && a.detail == b.detail;
}

namespace {

// One axis' outcome under its declared policy.
struct AxisOutcome {
    bool clipped = false;
    bool reflowed = false; // only meaningful for the y policy
    bool ellipsis = false;
    bool scrolled = false;
    bool marquee_static = false;
};

AxisOutcome apply(OverflowPolicy p, bool overflowed, bool reduced_motion) {
    AxisOutcome o;
    if (!overflowed) {
        return o;
    }
    switch (p) {
    case OverflowPolicy::Clip:
        o.clipped = true; // hard cut at the content rect (the default)
        break;
    case OverflowPolicy::Wrap:
        // Reflow per §5.3.3: measurement under the arranged width already
        // produced the wrapped height (AVUI-LAY-005 measure/paint
        // agreement), so the axis does not clip horizontally.
        o.reflowed = true;
        break;
    case OverflowPolicy::Ellipsis:
        o.ellipsis = true; // grapheme-boundary truncation, one-cell marker
        break;
    case OverflowPolicy::Scroll:
        o.scrolled = true; // viewport offset within the scroll view
        break;
    case OverflowPolicy::Marquee:
        if (reduced_motion) {
            // AVUI-TXT-007: marquees render statically with an ellipsis.
            o.marquee_static = true;
            o.ellipsis = true;
        }
        // Otherwise the animation is scheduler-driven at paint time (M3);
        // layout records the decision only.
        break;
    case OverflowPolicy::StrictError:
        // Surfaced through the diagnostics of file 14 (TODO(spec file 14));
        // geometry is still hard-cut so the frame stays renderable.
        o.clipped = true;
        break;
    }
    return o;
}

} // namespace

OverflowDecision resolve_overflow(OverflowPolicy policy_x,
                                  OverflowPolicy policy_y, Size measured,
                                  Size arranged, EllipsisPlacement placement,
                                  bool reduced_motion) {
    OverflowDecision d;
    d.policy_x = policy_x;
    d.policy_y = policy_y;
    d.overflow_x = measured.width > arranged.width;
    d.overflow_y = measured.height > arranged.height;
    d.ellipsis_placement = placement;

    const AxisOutcome x = apply(policy_x, d.overflow_x, reduced_motion);
    const AxisOutcome y = apply(policy_y, d.overflow_y, reduced_motion);
    d.clipped_x = x.clipped;
    d.clipped_y = y.clipped;
    d.ellipsis_x = x.ellipsis || y.ellipsis;
    d.scrolled = x.scrolled || y.scrolled;
    d.marquee_static = x.marquee_static || y.marquee_static;
    // Wrap reflow is driven by the width constraint (§5.3.3): horizontal
    // overflow reflows into additional height instead of clipping, and the
    // measured height already reflects it (AVUI-LAY-005).
    d.reflowed = x.reflowed || y.reflowed ||
                 ((policy_x == OverflowPolicy::Wrap ||
                   policy_y == OverflowPolicy::Wrap) &&
                  d.overflow_x);
    // After a wrap reflow, residual vertical overflow hard-clips (the
    // container granted no more height).
    if (policy_y == OverflowPolicy::Wrap && d.overflow_y) {
        d.clipped_y = true;
        d.reflowed = true;
    }

    const bool strict = (policy_x == OverflowPolicy::StrictError && d.overflow_x) ||
                        (policy_y == OverflowPolicy::StrictError && d.overflow_y);
    if (strict) {
        d.error = true;
        d.detail = "strict-error: measured " + std::to_string(measured.width) +
                   "x" + std::to_string(measured.height) +
                   " exceeds arranged " + std::to_string(arranged.width) + "x" +
                   std::to_string(arranged.height);
    }
    return d;
}

} // namespace avui::layout
