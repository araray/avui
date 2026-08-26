// AVUI container layout policies (§5.4.2 Table 5.6, AVUI-LAY-002): the
// core-1.0 arrangement algorithms over abstract LayoutNode children —
// vertical/horizontal stack, dock, overlay/absolute, and scroll view. The
// actual Widget classes are M3; these policies own the arrangement math and
// emit the AVUI-LAY-010 inspection records for each arranged child.
//
// Flex and grid are staged-1.0 (AVUI-LAY-011, M5): declaration stubs only.
#pragma once

#include <cstdint>
#include <stdexcept>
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
// Staged-1.0 containers (AVUI-LAY-011, M5): declaration surface only.
// TODO(AVUI-LAY-011, M5): flex — one-axis distribution with per-child
// grow/shrink weights and alignment; same integer distribution as stack,
// shrink order per §5.4.3.
struct FlexLayout {
    Axis axis = Axis::Horizontal;
    Size measure(LayoutContext&, LayoutNode&, Size) {
        throw std::logic_error(
            "avui::layout: flex is staged-1.0 (AVUI-LAY-011, M5)");
    }
    void arrange(LayoutContext&, LayoutNode&, Rect) {
        throw std::logic_error(
            "avui::layout: flex is staged-1.0 (AVUI-LAY-011, M5)");
    }
};

// TODO(AVUI-LAY-011, M5): grid — two-dimensional track matrix, cells/spans,
// distribution per axis, spans distribute residue cell-by-cell in
// declaration order.
struct GridLayout {
    std::vector<Length> rows;
    std::vector<Length> columns;
    Size measure(LayoutContext&, LayoutNode&, Size) {
        throw std::logic_error(
            "avui::layout: grid is staged-1.0 (AVUI-LAY-011, M5)");
    }
    void arrange(LayoutContext&, LayoutNode&, Rect) {
        throw std::logic_error(
            "avui::layout: grid is staged-1.0 (AVUI-LAY-011, M5)");
    }
};

} // namespace avui::layout
