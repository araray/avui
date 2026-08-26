// AVUI box model (§5.4.4, AVUI-LAY-006): every widget carries
// margin -> border -> padding -> content. Margin is never painted; border
// draws the frame decoration; padding separates border from content; the
// content rect is what the Painter of §5.2.4 clips to. When the content
// extent degrades below one cell the widget renders collapsed — border only,
// or a single `·` at 1x1 — sets its too-small flag, and emits
// `widget.collapsed` once per geometry epoch, not per frame [DS:CMP-004].
//
// Header-only geometry plus the CollapseTracker epoch dedup (box.cpp).
#pragma once

#include <cstdint>
#include <string>
#include <unordered_map>

#include <avui/core/geometry.hpp>

namespace avui::layout {

// Per-edge cell counts. Non-negative; negative assignments are clamped to 0.
struct EdgeSizes {
    std::int32_t top = 0;
    std::int32_t right = 0;
    std::int32_t bottom = 0;
    std::int32_t left = 0;

    static EdgeSizes uniform(std::int32_t v) { return EdgeSizes{v, v, v, v}; }
    static EdgeSizes symmetric(std::int32_t vertical, std::int32_t horizontal) {
        return EdgeSizes{vertical, horizontal, vertical, horizontal};
    }
    std::int32_t horizontal() const { return left + right; }
    std::int32_t vertical() const { return top + bottom; }
};

inline bool operator==(const EdgeSizes& a, const EdgeSizes& b) {
    return a.top == b.top && a.right == b.right && a.bottom == b.bottom &&
           a.left == b.left;
}
inline bool operator!=(const EdgeSizes& a, const EdgeSizes& b) {
    return !(a == b);
}

// The widget box model (AVUI-LAY-006). Border thickness is in cells
// (0 or 1 per edge in practice; any non-negative count is legal geometry).
struct BoxModel {
    EdgeSizes margin{};
    EdgeSizes border{};
    EdgeSizes padding{};

    bool operator==(const BoxModel& o) const {
        return margin == o.margin && border == o.border && padding == o.padding;
    }
    bool operator!=(const BoxModel& o) const { return !(*this == o); }
};

// How a collapsed widget presents (§5.4.4).
enum class CollapsePresentation : std::uint8_t {
    None,       // not collapsed
    BorderOnly, // frame decoration only, no content
    Dot,        // a single `·` — the 1x1 case
};

// The resolved rect decomposition of an assigned frame rect.
struct BoxRects {
    Rect frame;    // as assigned (the margin box's outer edge)
    Rect bordered; // inside the margin — where the border is drawn
    Rect padded;   // inside the border
    Rect content;  // inside the padding — the Painter clip (§5.2.4)
    bool collapsed = false; // content extent below one cell (AVUI-LAY-006)
    CollapsePresentation presentation = CollapsePresentation::None;
};

// Inset `r` by `e`, clamping at zero extent (insets never produce negative
// or origin-shifted-beyond-frame geometry).
inline Rect inset(const Rect& r, const EdgeSizes& e) {
    const std::int32_t x = r.origin.x + e.left;
    const std::int32_t y = r.origin.y + e.top;
    const std::int32_t w = r.size.width - e.horizontal();
    const std::int32_t h = r.size.height - e.vertical();
    return Rect{Point{x, y},
                Size{static_cast<std::int32_t>(w > 0 ? w : 0),
                     static_cast<std::int32_t>(h > 0 ? h : 0)}};
}

// Resolve the box model over an assigned frame rect (AVUI-LAY-006).
inline BoxRects resolve_box(Rect frame, const BoxModel& box) {
    BoxRects out;
    out.frame = frame;
    out.bordered = inset(frame, box.margin); // margin is never painted
    out.padded = inset(out.bordered, box.border);
    out.content = inset(out.padded, box.padding);
    if (out.content.size.width < 1 || out.content.size.height < 1) {
        out.collapsed = true;
        // Border only, or a single `·` when the drawable area is 1x1.
        out.presentation =
            (out.bordered.size.width == 1 && out.bordered.size.height == 1)
                ? CollapsePresentation::Dot
                : CollapsePresentation::BorderOnly;
    }
    return out;
}

// `widget.collapsed` emission dedup (AVUI-LAY-006): at most once per widget
// per geometry epoch, never per frame.
class CollapseTracker {
public:
    // Returns true iff a `widget.collapsed` event should be emitted now:
    // the node is collapsed in this epoch and has not yet been reported for
    // this epoch.
    bool note(const std::string& node_id, std::uint64_t epoch,
              bool collapsed) {
        if (!collapsed) {
            return false;
        }
        const auto it = reported_.find(node_id);
        if (it != reported_.end() && it->second == epoch) {
            return false;
        }
        reported_[node_id] = epoch;
        return true;
    }

    void reset() { reported_.clear(); }

private:
    std::unordered_map<std::string, std::uint64_t> reported_;
};

} // namespace avui::layout
