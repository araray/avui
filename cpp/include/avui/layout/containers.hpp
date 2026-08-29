// AVUI container layout policies (§5.4.2 Table 5.6, AVUI-LAY-002/011): the
// core-1.0 and staged-1.0 arrangement algorithms over abstract LayoutNode
// children — vertical/horizontal stack, dock, overlay/absolute, scroll view,
// flex, grid, frame, view stack, and split pane. The actual Widget classes
// delegate to these policies; the policies own the arrangement math and emit
// the AVUI-LAY-010 inspection records for each arranged child.
#pragma once

#include <cstddef>
#include <cstdint>
#include <string>
#include <vector>

#include <avui/layout/distribute.hpp>
#include <avui/layout/node.hpp>

namespace avui::layout {

// ---------------------------------------------------------------------------
// Vertical / horizontal stack (Table 5.6): ordered tracks along one axis
// using the units of §5.4.1; the cross axis fills or clamps to the child's
// intrinsic size. Two-pass measure/arrange with the distribution order of
// §5.4.3.
struct StackLayout {
    Axis axis = Axis::Vertical;
    // Track unit per child index (absolute child index, including collapsed
    // children); children past the end default to `auto`.
    std::vector<Length> tracks;
    std::int32_t gap = 0;        // cells between adjacent visible tracks
    bool cross_fill = true;      // false: clamp cross to child intrinsic

    std::string name() const {
        return axis == Axis::Vertical ? "stack:vertical" : "stack:horizontal";
    }
    const Length& track_for(std::size_t child_index) const;

    // Bottom-up intrinsic measure (§5.4.3/AVUI-LAY-005). Measures every
    // visible child and returns the stack's own intrinsic size clamped to
    // `available` (including this container's box model).
    Size measure(LayoutContext& ctx, LayoutNode& self, Size available);
    // Top-down arrangement (§5.4.3 distribution over the content rect).
    void arrange(LayoutContext& ctx, LayoutNode& self, Rect frame);

private:
    // Per-child measure constraints from the last measure pass, by visible
    // ordinal; arrange() reuses them for the inspection record chain.
    std::vector<Size> last_constraints_;
};

// ---------------------------------------------------------------------------
// Dock (Table 5.6): edge-attached regions claim their intrinsic or
// configured extent in declaration order; the designated fill child (the
// first declared `Fill`, else the last visible child) fills the remainder.
enum class DockEdge : std::uint8_t { Top, Bottom, Left, Right, Fill };

const char* to_string(DockEdge e);

struct DockLayout {
    // Edge per child index; default Top. At most one Fill is honored; extra
    // Fill children receive zero extent.
    std::vector<DockEdge> edges;
    // Optional configured dock extent per child index (default auto =
    // intrinsic measurement). Percent resolves against the REMAINING extent
    // on the docked axis at the moment the child is claimed.
    std::vector<Length> extents;

    DockEdge edge_for(std::size_t child_index) const;
    const Length* configured_extent(std::size_t child_index) const;

    Size measure(LayoutContext& ctx, LayoutNode& self, Size available);
    void arrange(LayoutContext& ctx, LayoutNode& self, Rect frame);

private:
    std::vector<Size> last_constraints_;
};

// ---------------------------------------------------------------------------
// Overlay / absolute (Table 5.6, AVUI-LAY-002): children placed at explicit
// Point/Size geometry, stacked in declaration order — the substrate for
// floating panels and the overlay stack of §5.2.8. No negotiation: children
// receive their declared geometry clipped to the parent content rect.
struct OverlayLayout {
    struct Placement {
        Point origin{}; // relative to the container's content origin
        Size size{};
    };
    // Placement per child index; children past the end receive the full
    // content rect.
    std::vector<Placement> placements;

    Size measure(LayoutContext& ctx, LayoutNode& self, Size available);
    void arrange(LayoutContext& ctx, LayoutNode& self, Rect frame);
};

// ---------------------------------------------------------------------------
// Scroll view (Table 5.6): one child laid out at its full intrinsic extent
// inside a clipped viewport with scroll offsets in cells. The child is
// measured without the viewport clamp on each scrolled axis (AVUI-LAY-005:
// the arranger honors the full intrinsic extent, so the probe is honest).
struct ScrollLayout {
    bool scroll_x = false;
    bool scroll_y = true;
    std::int32_t offset_x = 0; // cells
    std::int32_t offset_y = 0;

    // Extent used as the measure constraint on a scrolled axis — finite
    // (bounded-everything, P-7), far beyond any real terminal.
    static constexpr std::int32_t kScrolledAxisExtent = kMaxCellsValue;

    Size measure(LayoutContext& ctx, LayoutNode& self, Size available);
    void arrange(LayoutContext& ctx, LayoutNode& self, Rect frame);

    // Scroll offsets, clamped to [0, content_extent - viewport] per axis.
    void set_offsets(std::int32_t x, std::int32_t y);
    Size viewport() const { return last_viewport_; }
    Size content_extent() const { return last_extent_; }

private:
    void clamp_offsets();
    Size last_viewport_{};
    Size last_extent_{};
    Size last_constraint_{};
};

// ---------------------------------------------------------------------------
// Flex (Table 5.6, AVUI-LAY-011): intrinsic one-axis bases, per-child
// grow/shrink weights, and deterministic main/cross alignment. Extra and
// missing cells are apportioned one cell at a time with declaration-order tie
// breaks, matching the integer-only stack distribution contract.
enum class FlexJustify : std::uint8_t { Start, Center, End, SpaceBetween };
enum class FlexAlign : std::uint8_t { Auto, Stretch, Start, Center, End };

const char* to_string(FlexJustify value);
const char* to_string(FlexAlign value);

struct FlexItem {
    std::int32_t grow = 0;
    std::int32_t shrink = 1;
    // Auto inherits the container's align_items value.
    FlexAlign align_self = FlexAlign::Auto;
};

inline bool operator==(const FlexItem& a, const FlexItem& b) {
    return a.grow == b.grow && a.shrink == b.shrink &&
           a.align_self == b.align_self;
}
inline bool operator!=(const FlexItem& a, const FlexItem& b) {
    return !(a == b);
}

struct FlexLayout {
    Axis axis = Axis::Horizontal;
    std::int32_t gap = 0;
    FlexJustify justify = FlexJustify::Start;
    FlexAlign align_items = FlexAlign::Stretch;
    // Per absolute child index; missing entries use {grow:0, shrink:1,
    // align_self:auto}. Collapsed children consume no track or gap.
    std::vector<FlexItem> items;

    const FlexItem& item_for(std::size_t child_index) const;
    Size measure(LayoutContext& ctx, LayoutNode& self, Size available);
    void arrange(LayoutContext& ctx, LayoutNode& self, Rect frame);

private:
    std::vector<Size> last_constraints_;
    std::vector<std::int32_t> last_bases_;
};

// Grid (Table 5.6, AVUI-LAY-011): a two-dimensional track matrix using the
// §5.4.1 length units. Children map to cells/spans; a missing placement is
// assigned row-major over the declared column count (or one implicit auto
// column). Tracks referenced beyond the declared vectors are implicit auto
// tracks. Spanning intrinsic residue is added to eligible auto tracks one
// cell at a time in track declaration order.
struct GridPlacement {
    std::size_t row = 0;
    std::size_t column = 0;
    std::size_t row_span = 1;
    std::size_t column_span = 1;
};

inline bool operator==(const GridPlacement& a, const GridPlacement& b) {
    return a.row == b.row && a.column == b.column &&
           a.row_span == b.row_span && a.column_span == b.column_span;
}
inline bool operator!=(const GridPlacement& a, const GridPlacement& b) {
    return !(a == b);
}

struct GridLayout {
    std::vector<Length> rows;
    std::vector<Length> columns;
    std::vector<GridPlacement> placements;
    std::int32_t row_gap = 0;
    std::int32_t column_gap = 0;

    GridPlacement placement_for(std::size_t child_index,
                                std::size_t visible_ordinal) const;
    Size measure(LayoutContext& ctx, LayoutNode& self, Size available);
    void arrange(LayoutContext& ctx, LayoutNode& self, Rect frame);

private:
    std::vector<Size> last_constraints_;
};

// Frame / panel (Table 5.6, AVUI-LAY-011): exactly one content child fills
// the content rect derived from the owning widget's box model. An empty frame
// is permitted while a tree is being assembled; a second child is always a
// configuration error rather than an implicit stack/overlay.
struct FrameLayout {
    Size measure(LayoutContext& ctx, LayoutNode& self, Size available);
    void arrange(LayoutContext& ctx, LayoutNode& self, Rect frame);

private:
    Size last_constraint_{};
};

// Tabs / view stack (Table 5.6, AVUI-LAY-011): one selected child receives
// the full content extent. The owning widget keeps all other children hidden;
// the policy also zero-arranges them so inactive pages cannot participate in
// hit geometry even when used directly outside Widget.
struct ViewStackLayout {
    std::size_t active_index = 0;

    Size measure(LayoutContext& ctx, LayoutNode& self, Size available);
    void arrange(LayoutContext& ctx, LayoutNode& self, Rect frame);

  private:
    Size last_constraint_{};
};

// Split pane (Table 5.6, AVUI-LAY-011): two or more adjacent regions with a
// one-cell divider between neighbors. Positive weights divide the available
// main-axis cells and declared per-region minima are honored whenever they
// fit. A divider resize rewrites the persistent weights from the exact current
// integer extents, so another frame at the same size reproduces the drag.
inline constexpr std::int32_t kMaxSplitWeight = kMaxCellsValue;
inline constexpr std::int32_t kMaxSplitMinimum = kMaxCellsValue;
inline constexpr std::int32_t kSplitDividerExtent = 1;

struct SplitPaneLayout {
    Axis axis = Axis::Horizontal;
    // Per absolute child index. Missing weights default to 1 and missing
    // minima default to one cell. Collapsed children consume neither a track
    // nor a divider.
    std::vector<std::int32_t> weights;
    std::vector<std::int32_t> minima;

    std::int32_t weight_for(std::size_t child_index) const;
    std::int32_t minimum_for(std::size_t child_index) const;
    Size measure(LayoutContext& ctx, LayoutNode& self, Size available);
    void arrange(LayoutContext& ctx, LayoutNode& self, Rect frame);

    // Geometry from the latest arrange, in visible-child order. Divider i is
    // between arranged_children()[i] and arranged_children()[i + 1].
    const std::vector<std::size_t>& arranged_children() const noexcept {
        return arranged_children_;
    }
    const std::vector<std::int32_t>& arranged_extents() const noexcept {
        return arranged_extents_;
    }
    const std::vector<Rect>& divider_rects() const noexcept {
        return divider_rects_;
    }

    // `delta` is measured from the drag-start divider coordinate. Only the
    // two neighboring regions change; returns false for a no-op/invalid drag.
    bool resize_divider(std::size_t divider_index, std::int32_t delta);

  private:
    std::vector<Size> last_constraints_;
    std::vector<std::size_t> arranged_children_;
    std::vector<std::int32_t> arranged_extents_;
    std::vector<Rect> divider_rects_;
};

} // namespace avui::layout
