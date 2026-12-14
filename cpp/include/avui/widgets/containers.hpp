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
#include <map>
#include <memory>
#include <optional>
#include <string>
#include <utility>
#include <vector>

#include <avui/layout/containers.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/widget/widget.hpp>

namespace avui::events {
class Router;
}

namespace avui::commands {
class CommandRegistry;
}

namespace avui::widgets {

namespace detail {
// Registered-type defaults for the container ctors: fill type_name/style
// role only when the caller left the WidgetConfig default ("Widget").
WidgetConfig container_config(WidgetConfig config, std::string type_name);
} // namespace detail

// ---------------------------------------------------------------------------
// ClippedContainer: shared base of every container below — the content-rect
// clip chain (AVUI-REN-004) plus the declarative `loading` overlay
// (AVUI-WID-056, OBS-024).
//
// The overlay is paint-only: children stay mounted, arranged, and live — it
// neither unmounts nor mutates them, so input routing is untouched by
// construction. Frames advance only through scoped scheduler ticks and
// render statically (frame 0) under the reduced-motion preference;
// `loading` off (the default) renders byte-identically to the
// pre-overlay container. Tabs/SplitPane override on_mount/on_unmount
// and chain to this base so the overlay timer re-arms for every
// container alike (file 16 §16.3 re-arm hooks).
class ClippedContainer : public Widget {
  public:
    Property<bool>& loading_property() { return loading_; }
    bool loading() const { return loading_.get(); }
    bool set_loading(bool value) { return loading_.set(value); }
    Property<std::string>& spinner_property() { return spinner_; }
    const std::string& spinner() const { return spinner_.get(); }
    bool set_spinner(std::string value) {
        return spinner_.set(std::move(value));
    }
    std::int64_t loading_phase() const noexcept { return loading_phase_; }
    bool loading_armed() const noexcept { return loading_timer_ != 0; }

    void on_mount() override;
    void on_unmount() override;
    void on_suspend() override;
    void on_resume() override;
    void on_reduced_motion_changed(bool) override;
    void on_dispose() override;

  protected:
    explicit ClippedContainer(WidgetConfig config, std::string type_name);

    // Children are clipped to the content rect (AVUI-REN-004 clip chain);
    // the loading overlay paints after them (WID-056).
    void paint_children(Painter& painter) const override;

  private:
    static std::string normalize_spinner(const std::string& value);
    // The overlay frame; nullptr when the overlay is off (WID-056).
    const char* overlay_frame() const;
    void paint_loading_overlay(Painter& painter) const;
    void sync_loading_timer();
    void update_loading_timer();
    void cancel_loading_timer();
    void loading_tick();

    Property<bool> loading_;
    Property<std::string> spinner_;
    bool loading_suspended_ = false;
    std::int64_t loading_phase_ = 0;
    Scheduler::TimerId loading_timer_ = 0;
    Scheduler* loading_scheduler_ = nullptr;
    std::shared_ptr<int> loading_alive_ = std::make_shared<int>(0);
};

// ---------------------------------------------------------------------------
// Stack (`stack`, Table 5.6): ordered tracks along one axis.
// Per-child track units (cells/percent/fr/auto/fill) via set_track.
class Stack final : public ClippedContainer {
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

  private:
    layout::StackLayout policy_{};
};

// ---------------------------------------------------------------------------
// Flex (`flex`, staged Table 5.6 / AVUI-LAY-011): intrinsic one-axis bases
// with per-child grow/shrink weights and main/cross alignment.
class Flex final : public ClippedContainer {
  public:
    explicit Flex(WidgetConfig config,
                  layout::Axis axis = layout::Axis::Horizontal);

    layout::Axis axis() const noexcept { return policy_.axis; }
    void set_axis(layout::Axis axis);
    std::int32_t gap() const noexcept { return policy_.gap; }
    void set_gap(std::int32_t gap);
    layout::FlexJustify justify() const noexcept { return policy_.justify; }
    void set_justify(layout::FlexJustify justify);
    layout::FlexAlign align_items() const noexcept {
        return policy_.align_items;
    }
    void set_align_items(layout::FlexAlign align);
    const std::vector<layout::FlexItem>& items() const noexcept {
        return policy_.items;
    }
    void set_items(std::vector<layout::FlexItem> items);
    void set_item(std::size_t child_index, layout::FlexItem item);

    Size on_measure(layout::LayoutContext& ctx, Size available) override;
    void on_arrange(layout::LayoutContext& ctx, Rect content) override;

  private:
    layout::FlexLayout policy_{};
};

// ---------------------------------------------------------------------------
// Grid (`grid`, staged Table 5.6 / AVUI-LAY-011): two-axis tracks and
// per-child cell/span placement. Missing tracks are implicit auto tracks.
class Grid final : public ClippedContainer {
  public:
    explicit Grid(WidgetConfig config);

    const std::vector<layout::Length>& rows() const noexcept {
        return policy_.rows;
    }
    void set_rows(std::vector<layout::Length> rows);
    const std::vector<layout::Length>& columns() const noexcept {
        return policy_.columns;
    }
    void set_columns(std::vector<layout::Length> columns);
    const std::vector<layout::GridPlacement>& placements() const noexcept {
        return policy_.placements;
    }
    void set_placements(std::vector<layout::GridPlacement> placements);
    void set_placement(std::size_t child_index,
                       layout::GridPlacement placement);
    std::int32_t row_gap() const noexcept { return policy_.row_gap; }
    std::int32_t column_gap() const noexcept { return policy_.column_gap; }
    void set_gaps(std::int32_t row_gap, std::int32_t column_gap);

    Size on_measure(layout::LayoutContext& ctx, Size available) override;
    void on_arrange(layout::LayoutContext& ctx, Rect content) override;

  private:
    layout::GridLayout policy_{};
};

// ---------------------------------------------------------------------------
// Frame (`frame`, staged Table 5.6 / AVUI-LAY-011): themed box-model border
// with title/footer decoration and uniform padding around at most one content
// child. `Frame.title` is a real reactive property so the legacy window-title
// mapping can use the ordinary batch-property path (file 08 Table 9.10).
inline constexpr std::size_t kMaxFrameDecorationBytes = 4096;
inline constexpr std::int64_t kMaxFramePadding = 4096;

class Frame final : public ClippedContainer {
  public:
    explicit Frame(WidgetConfig config);

    Property<std::string>& title_property() { return title_; }
    const std::string& title() const { return title_.get(); }
    void set_title(std::string value) { title_.set(std::move(value)); }
    Property<std::string>& footer_property() { return footer_; }
    const std::string& footer() const { return footer_.get(); }
    void set_footer(std::string value) { footer_.set(std::move(value)); }
    std::int64_t padding() const { return padding_.get(); }
    void set_padding(std::int64_t value) { padding_.set(value); }

    nlohmann::json inspect() const override;

    Size on_measure(layout::LayoutContext& ctx, Size available) override;
    void on_arrange(layout::LayoutContext& ctx, Rect content) override;
    void paint(Painter& painter) const override;
    std::vector<std::string> style_parts() const override {
        return {"border", "title", "footer"};
    }

  protected:
    void on_paint(Painter& painter) const override;

  private:
    void paint_decoration(Painter& painter) const;
    layout::FrameLayout policy_{};
    Property<std::string> title_;
    Property<std::string> footer_;
    Property<std::int64_t> padding_;
};

// ---------------------------------------------------------------------------
// Tabs (`tabs`, staged Table 5.6 / AVUI-LAY-011): a view-stack container with
// one active child. Inactive pages stay mounted, preserving their widget-local
// scroll/selection state, but are HIDDEN and zero-arranged. Focus history is
// remembered per child and restored on a later activation.
inline constexpr std::size_t kMaxTabChildren = 4096;

class Tabs final : public ClippedContainer {
  public:
    explicit Tabs(WidgetConfig config);

    std::size_t active_index() const noexcept {
        return effective_active_index(active_index_.get());
    }
    Property<std::int64_t>& active_index_property() { return active_index_; }
    void set_active_index(std::int64_t value) { active_index_.set(value); }
    bool activate_next();
    bool activate_previous();

    Size on_measure(layout::LayoutContext& ctx, Size available) override;
    void on_arrange(layout::LayoutContext& ctx, Rect content) override;
    void on_create() override;
    void on_children_changed() noexcept override;
    void on_mount() override;
    void on_unmount() override;

  private:
    std::size_t effective_active_index(std::int64_t requested) const noexcept;
    bool owns_presentation_target(const events::Node* target) const;
    void synchronize_children();
    void switch_active(std::int64_t previous, std::int64_t next);
    void register_commands();
    void detach_runtime_services();

    layout::ViewStackLayout policy_{};
    Property<std::int64_t> active_index_;
    std::map<std::string, std::string> focus_history_;
    commands::CommandRegistry* commands_ = nullptr;
    std::vector<std::uint64_t> command_handlers_;
    std::shared_ptr<int> alive_ = std::make_shared<int>(0);
};

// ---------------------------------------------------------------------------
// SplitPane (`split`, staged Table 5.6 / AVUI-LAY-011): two or more adjacent
// regions separated by draggable one-cell dividers. The live weights are
// retained by the widget and declared for snapshot persistence.
inline constexpr std::size_t kMaxSplitChildren = 4096;

class SplitPane final : public ClippedContainer {
  public:
    explicit SplitPane(WidgetConfig config,
                       layout::Axis axis = layout::Axis::Horizontal);

    layout::Axis axis() const noexcept { return policy_.axis; }
    void set_axis(layout::Axis axis);
    const std::vector<std::int32_t>& weights() const noexcept {
        return policy_.weights;
    }
    void set_weights(std::vector<std::int32_t> weights);
    const std::vector<std::int32_t>& minima() const noexcept {
        return policy_.minima;
    }
    void set_minima(std::vector<std::int32_t> minima);
    const std::vector<Rect>& divider_rects() const noexcept {
        return policy_.divider_rects();
    }
    bool resize_divider(std::size_t divider_index, std::int32_t delta);

    nlohmann::json
    capture_persistence_field(std::string_view key) const override;
    void restore_persistence_field(std::string_view key,
                                   const nlohmann::json& value) override;

    Size on_measure(layout::LayoutContext& ctx, Size available) override;
    void on_arrange(layout::LayoutContext& ctx, Rect content) override;
    void on_mount() override;
    void on_unmount() override;
    nlohmann::json inspect() const override;
    std::vector<std::string> style_parts() const override {
        return {"divider"};
    }

  protected:
    void on_paint(Painter& painter) const override;

  private:
    void register_input_handlers();
    void detach_runtime_services();

    layout::SplitPaneLayout policy_{};
    events::Router* router_ = nullptr;
    std::vector<std::uint64_t> router_handlers_;
    std::optional<std::size_t> dragging_divider_;
    std::int32_t drag_start_coordinate_ = 0;
};

// ---------------------------------------------------------------------------
// Dock (`dock`, Table 5.6): edge-attached regions + a fill child.
class Dock final : public ClippedContainer {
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

  private:
    layout::DockLayout policy_{};
};

// ---------------------------------------------------------------------------
// Overlay (`overlay`, Table 5.6): children at explicit geometry, stacked in
// declaration order (the substrate for floating panels and the §5.2.8
// pipeline overlay stack of AVUI-REN-013).
class Overlay final : public ClippedContainer {
  public:
    explicit Overlay(WidgetConfig config);

    const std::vector<layout::OverlayLayout::Placement>&
    placements() const noexcept {
        return policy_.placements;
    }
    void
    set_placements(std::vector<layout::OverlayLayout::Placement> placements);
    // Placement per child index (relative to the content origin); children
    // past the end receive the full content rect.
    void set_placement(std::size_t child_index, Point origin, Size size);

    Size on_measure(layout::LayoutContext& ctx, Size available) override;
    void on_arrange(layout::LayoutContext& ctx, Rect content) override;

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
class ScrollView final : public ClippedContainer {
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

  private:
    // The clip chain is load-bearing here: the scrolled child is arranged at
    // origin - offset and only the viewport region may receive its cells.
    layout::ScrollLayout policy_{};
    Point requested_offset_{0, 0};
};

} // namespace avui::widgets
