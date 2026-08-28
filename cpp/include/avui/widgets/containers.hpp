// AVUI container widgets (M3e) — the core-1.0 containers of file 04
// Table 5.6 (AVUI-LAY-002, D-16) as real Widget classes: containers are
// widgets and satisfy the §6.1.1 common contract (file 05 §6). Measure/
// arrange delegate to the M2c layout policies (avui/layout/containers.hpp);
// children are managed through the Widget/WidgetTree rules (add_child
// pre-mount, WidgetTree::mount/unmount once mounted).
//
// Clip behavior (file 04 §5.4.5, default clip): containers paint their
// children through a sub-painter confined to the container's content rect —
// the content-rect clip chain of AVUI-REN-004. ScrollView additionally
// scrolls its content child by the ScrollLayout offsets.
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstdint>
#include <string>
#include <vector>

#include <avui/layout/containers.hpp>
#include <avui/widget/widget.hpp>

namespace avui::widgets {

namespace detail {
// Registered-type defaults for the container ctors: fill type_name/style
// role only when the caller left the WidgetConfig default ("Widget").
WidgetConfig container_config(WidgetConfig config, std::string type_name);
} // namespace detail

// ---------------------------------------------------------------------------
// Stack (`stack`, Table 5.6): ordered tracks along one axis.
// Per-child track units (cells/percent/fr/auto/fill) via set_track.
class Stack final : public Widget {
  public:
    explicit Stack(WidgetConfig config,
                   layout::Axis axis = layout::Axis::Vertical);

    layout::Axis axis() const noexcept { return policy_.axis; }
    void set_axis(layout::Axis axis);
    std::int32_t gap() const noexcept { return policy_.gap; }
    void set_gap(std::int32_t gap);
    bool cross_fill() const noexcept { return policy_.cross_fill; }
    void set_cross_fill(bool fill);
    const std::vector<layout::Length>& tracks() const noexcept {
        return policy_.tracks;
    }
    void set_tracks(std::vector<layout::Length> tracks);
    // Track unit per child index (absolute, including collapsed children);
    // children past the end default to `auto` (§5.4.1).
    void set_track(std::size_t child_index, layout::Length track);

    Size on_measure(layout::LayoutContext& ctx, Size available) override;
    void on_arrange(layout::LayoutContext& ctx, Rect content) override;

  protected:
    // Children are clipped to the content rect (AVUI-REN-004 clip chain).
    void paint_children(Painter& painter) const override;

  private:
    layout::StackLayout policy_{};
};

// ---------------------------------------------------------------------------
// Dock (`dock`, Table 5.6): edge-attached regions + a fill child.
class Dock final : public Widget {
  public:
    explicit Dock(WidgetConfig config);

    const std::vector<layout::DockEdge>& edges() const noexcept {
        return policy_.edges;
    }
    void set_edges(std::vector<layout::DockEdge> edges);
    const std::vector<layout::Length>& extents() const noexcept {
        return policy_.extents;
    }
    void set_extents(std::vector<layout::Length> extents);
    // Edge per child index (default Top); at most one Fill is honored.
    void set_edge(std::size_t child_index, layout::DockEdge edge);
    // Optional configured dock extent per child index (default auto =
    // intrinsic; percent resolves against the remaining extent).
    void set_extent(std::size_t child_index, layout::Length extent);

    Size on_measure(layout::LayoutContext& ctx, Size available) override;
    void on_arrange(layout::LayoutContext& ctx, Rect content) override;

  protected:
    void paint_children(Painter& painter) const override;

  private:
    layout::DockLayout policy_{};
};

// ---------------------------------------------------------------------------
// Overlay (`overlay`, Table 5.6): children at explicit geometry, stacked in
// declaration order (the substrate for floating panels and the §5.2.8
// pipeline overlay stack of AVUI-REN-013).
class Overlay final : public Widget {
  public:
    explicit Overlay(WidgetConfig config);

    const std::vector<layout::OverlayLayout::Placement>& placements() const
        noexcept {
        return policy_.placements;
    }
    void set_placements(
        std::vector<layout::OverlayLayout::Placement> placements);
    // Placement per child index (relative to the content origin); children
    // past the end receive the full content rect.
    void set_placement(std::size_t child_index, Point origin, Size size);

    Size on_measure(layout::LayoutContext& ctx, Size available) override;
    void on_arrange(layout::LayoutContext& ctx, Rect content) override;

  protected:
    void paint_children(Painter& painter) const override;

  private:
    layout::OverlayLayout policy_{};
};

// ---------------------------------------------------------------------------
// ScrollView (`scroll-view`, Table 5.6): one child at its full intrinsic
// extent inside a clipped viewport with cell scroll offsets. The content is
// clipped to the viewport (AVUI-REN-004) and the offsets clamp to
// [0, extent - viewport] per axis (M2c ScrollLayout semantics).
//
// The `view.scroll_*` command surface is assigned by the spec to
// text-area/text-view (file 05 §6.2.4, M3e-2), not to this container;
// programmatic scrolling is the scroll_to/scroll_by API below.
class ScrollView final : public Widget {
  public:
    explicit ScrollView(WidgetConfig config);

    bool scroll_x() const noexcept { return policy_.scroll_x; }
    bool scroll_y() const noexcept { return policy_.scroll_y; }
    void set_scroll_axes(bool x, bool y);

    // Effective scroll offsets in cells, clamped to
    // [0, content_extent - viewport] per axis at arrange time.
    std::int32_t offset_x() const noexcept { return policy_.offset_x; }
    std::int32_t offset_y() const noexcept { return policy_.offset_y; }
    std::int32_t requested_offset_x() const noexcept {
        return requested_offset_.x;
    }
    std::int32_t requested_offset_y() const noexcept {
        return requested_offset_.y;
    }
    // Requested offsets survive pre-arrange calls: they are applied and
    // clamped against the fresh content extent on every arrangement.
    void scroll_to(std::int32_t x, std::int32_t y);
    void scroll_by(std::int32_t dx, std::int32_t dy);
    Size viewport() const { return policy_.viewport(); }
    Size content_extent() const { return policy_.content_extent(); }

    Size on_measure(layout::LayoutContext& ctx, Size available) override;
    void on_arrange(layout::LayoutContext& ctx, Rect content) override;

    nlohmann::json inspect() const override;

  protected:
    // The clip chain is load-bearing here: the scrolled child is arranged at
    // origin - offset and only the viewport region may receive its cells.
    void paint_children(Painter& painter) const override;

  private:
    layout::ScrollLayout policy_{};
    Point requested_offset_{0, 0};
};

} // namespace avui::widgets
