// AVUI layout node contract (§5.4) — the abstract interface the layout
// engine and the container policies of Table 5.6 operate over. The M3
// Widget implements it; tests use a mock. Deliberately parallel to the
// render pipeline's Paintable stand-in (measure/arrange purity per
// AVUI-REN-006) and to tags::TaggableNode (identity/children).
//
// Visibility is the M0 state-dimension projection (Table 3.7): HIDDEN
// participates in layout but is not painted; COLLAPSED consumes no layout
// space (avui/core/state.hpp).
#pragma once

#include <cstdint>
#include <string_view>

#include <avui/core/geometry.hpp>
#include <avui/core/state.hpp>
#include <avui/layout/box.hpp>
#include <avui/layout/overflow.hpp>

namespace avui::layout {

enum class Axis : std::uint8_t { Horizontal, Vertical };

inline Axis cross_axis(Axis a) {
    return a == Axis::Horizontal ? Axis::Vertical : Axis::Horizontal;
}
inline std::int32_t extent_on(Size s, Axis a) {
    return a == Axis::Horizontal ? s.width : s.height;
}
inline std::int32_t pos_on(Point p, Axis a) {
    return a == Axis::Horizontal ? p.x : p.y;
}

// What triggered the layout pass (AVUI-LAY-010 records it).
enum class InvalidationCause : std::uint8_t {
    Initial,
    Mount,
    Unmount,
    Resize,
    StyleChange,
    ContentChange,
    ThemeChange,
    Explicit,
};

const char* to_string(InvalidationCause cause);

struct LayoutRecorder; // inspect.hpp

// Per-pass layout context handed to measure/arrange. `recorder` is the
// optional AVUI-LAY-010 inspection sink; `reduced_motion` is the
// AVUI-TXT-007 preference projection consulted by overflow decisions.
struct LayoutContext {
    std::uint64_t epoch = 0;
    std::uint32_t pass = 0; // 1-based settle pass (AVUI-LAY-009)
    InvalidationCause cause = InvalidationCause::Initial;
    bool reduced_motion = false;
    LayoutRecorder* recorder = nullptr;
};

class LayoutNode {
public:
    virtual ~LayoutNode() = default;

    // Identity for diagnostics and inspection records (stable widget ID,
    // AVUI-DOM-006).
    virtual std::string_view id() const = 0;

    // M0 visibility projection (Table 3.7).
    virtual Visibility visibility() const = 0;

    // Bottom-up intrinsic measurement (stage 3): pure and idempotent
    // (AVUI-REN-006, AVUI-LAY-005), in display cells, computed with the same
    // wrapping semantics as paint under the constraint the arranger will
    // enforce — never an unconstrained probe.
    virtual Size measure(LayoutContext& ctx, Size available) = 0;

    // Top-down frame-rect assignment (stage 4). The frame rect includes the
    // node's margin box; containers place children within their own content
    // rect.
    virtual void arrange(LayoutContext& ctx, Rect frame) = 0;

    // Last measure/arrange results (settle detection and inspection).
    virtual Size measured_size() const = 0;
    virtual Rect arranged_rect() const = 0;

    virtual std::size_t child_count() const = 0;
    virtual LayoutNode* child(std::size_t index) = 0;

    // Box model (§5.4.4); default: no margin/border/padding.
    virtual const BoxModel& box_model() const {
        static const BoxModel none{};
        return none;
    }

    // Declared overflow policy per axis (§5.4.5); default clip.
    virtual OverflowPolicy overflow_policy(Axis) const {
        return OverflowPolicy::Clip;
    }
    virtual EllipsisPlacement ellipsis_placement() const {
        return EllipsisPlacement::End;
    }

    // True when the last arrangement collapsed the content below one cell
    // (§5.4.4 too-small flag, AVUI-LAY-006).
    virtual bool collapsed() const { return false; }

    // Configuration source location for inspection records (AVUI-LAY-010;
    // empty when the widget did not come from a declarative file — the
    // source-span model is TODO(spec file 12)).
    virtual std::string_view source_location() const { return {}; }
};

} // namespace avui::layout
