// AVUI container widgets (M3e) — see the header for the contract notes.
// Measure/arrange delegate to the M2c policies (AVUI-LAY-002); the policies
// take the FRAME rect and apply the box model themselves, so on_arrange
// forwards arranged_rect() (the same call shape the M2c layout tests pin).
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#include <avui/widgets/containers.hpp>

#include <stdexcept>
#include <utility>

namespace avui::widgets {

namespace detail {

WidgetConfig container_config(WidgetConfig config, std::string type_name) {
    if (config.type_name.empty() || config.type_name == "Widget") {
        // The registered external spelling (AVUI-WID-002); the style role
        // then defaults to the lowercased type name (M3a rule).
        config.type_name = std::move(type_name);
    }
    return config;
}

// Shared child painting through the content-rect clip chain (AVUI-REN-004):
// same origin, clip narrowed to the container's content rect; sub-painter
// drops are folded back into the parent's accounting.
void paint_children_clipped(const Widget& self, Painter& painter,
                            Rect content) {
    Painter sub = painter.sub_painter(content);
    for (std::size_t i = 0; i < self.child_count(); ++i) {
        self.child_widget(i)->paint(sub);
    }
    painter.absorb_dropped(sub.dropped_writes());
}

void validate_flex_item(const layout::FlexItem& item) {
    if (item.grow < 0 || item.grow > layout::kMaxFrWeight ||
        item.shrink < 0 || item.shrink > layout::kMaxFrWeight) {
        throw std::invalid_argument(
            "avui::widgets::Flex: grow/shrink weight must be in [0, 10000]");
    }
}

void validate_grid_placement(const layout::GridPlacement& placement) {
    constexpr std::size_t max_tracks = 4096;
    if (placement.row_span == 0 || placement.column_span == 0 ||
        placement.row >= max_tracks || placement.column >= max_tracks ||
        placement.row_span > max_tracks - placement.row ||
        placement.column_span > max_tracks - placement.column) {
        throw std::invalid_argument(
            "avui::widgets::Grid: placement exceeds the 4096-track bound");
    }
}

} // namespace detail

// ---------------------------------------------------------------------------
// Stack
// ---------------------------------------------------------------------------

Stack::Stack(WidgetConfig config, layout::Axis axis)
    : Widget(detail::container_config(std::move(config), "Stack")) {
    policy_.axis = axis;
}

void Stack::set_axis(layout::Axis axis) {
    if (policy_.axis != axis) {
        policy_.axis = axis;
        mark_invalidated(InvalidationClass::Measure);
    }
}

void Stack::set_gap(std::int32_t gap) {
    if (policy_.gap != gap) {
        policy_.gap = gap;
        mark_invalidated(InvalidationClass::Measure);
    }
}

void Stack::set_cross_fill(bool fill) {
    if (policy_.cross_fill != fill) {
        policy_.cross_fill = fill;
        mark_invalidated(InvalidationClass::Measure);
    }
}

void Stack::set_tracks(std::vector<layout::Length> tracks) {
    if (policy_.tracks != tracks) {
        policy_.tracks = std::move(tracks);
        mark_invalidated(InvalidationClass::Measure);
    }
}

void Stack::set_track(std::size_t child_index, layout::Length track) {
    if (child_index >= policy_.tracks.size()) {
        policy_.tracks.resize(child_index + 1, layout::Length::auto_());
    }
    if (policy_.tracks[child_index] != track) {
        policy_.tracks[child_index] = track;
        mark_invalidated(InvalidationClass::Measure);
    }
}

Size Stack::on_measure(layout::LayoutContext& ctx, Size available) {
    return policy_.measure(ctx, *this, available);
}

void Stack::on_arrange(layout::LayoutContext& ctx, Rect) {
    policy_.arrange(ctx, *this, arranged_rect());
}

void Stack::paint_children(Painter& painter) const {
    detail::paint_children_clipped(*this, painter, content_rect());
}

// ---------------------------------------------------------------------------
// Flex
// ---------------------------------------------------------------------------

Flex::Flex(WidgetConfig config, layout::Axis axis)
    : Widget(detail::container_config(std::move(config), "Flex")) {
    policy_.axis = axis;
}

void Flex::set_axis(layout::Axis axis) {
    if (policy_.axis != axis) {
        policy_.axis = axis;
        mark_invalidated(InvalidationClass::Measure);
    }
}

void Flex::set_gap(std::int32_t gap) {
    if (gap < 0) {
        throw std::invalid_argument(
            "avui::widgets::Flex: gap must be non-negative");
    }
    if (policy_.gap != gap) {
        policy_.gap = gap;
        mark_invalidated(InvalidationClass::Measure);
    }
}

void Flex::set_justify(layout::FlexJustify justify) {
    if (policy_.justify != justify) {
        policy_.justify = justify;
        mark_invalidated(InvalidationClass::Arrange);
    }
}

void Flex::set_align_items(layout::FlexAlign align) {
    if (align == layout::FlexAlign::Auto) {
        throw std::invalid_argument(
            "avui::widgets::Flex: align_items cannot be auto");
    }
    if (policy_.align_items != align) {
        policy_.align_items = align;
        mark_invalidated(InvalidationClass::Arrange);
    }
}

void Flex::set_items(std::vector<layout::FlexItem> items) {
    for (const layout::FlexItem& item : items) {
        detail::validate_flex_item(item);
    }
    if (policy_.items != items) {
        policy_.items = std::move(items);
        mark_invalidated(InvalidationClass::Measure);
    }
}

void Flex::set_item(std::size_t child_index, layout::FlexItem item) {
    detail::validate_flex_item(item);
    if (child_index >= policy_.items.size()) {
        policy_.items.resize(child_index + 1);
    }
    if (policy_.items[child_index] != item) {
        policy_.items[child_index] = item;
        mark_invalidated(InvalidationClass::Measure);
    }
}

Size Flex::on_measure(layout::LayoutContext& ctx, Size available) {
    return policy_.measure(ctx, *this, available);
}

void Flex::on_arrange(layout::LayoutContext& ctx, Rect) {
    policy_.arrange(ctx, *this, arranged_rect());
}

void Flex::paint_children(Painter& painter) const {
    detail::paint_children_clipped(*this, painter, content_rect());
}

// ---------------------------------------------------------------------------
// Grid
// ---------------------------------------------------------------------------

Grid::Grid(WidgetConfig config)
    : Widget(detail::container_config(std::move(config), "Grid")) {}

void Grid::set_rows(std::vector<layout::Length> rows) {
    if (rows.size() > 4096) {
        throw std::invalid_argument(
            "avui::widgets::Grid: at most 4096 row tracks are allowed");
    }
    if (policy_.rows != rows) {
        policy_.rows = std::move(rows);
        mark_invalidated(InvalidationClass::Measure);
    }
}

void Grid::set_columns(std::vector<layout::Length> columns) {
    if (columns.size() > 4096) {
        throw std::invalid_argument(
            "avui::widgets::Grid: at most 4096 column tracks are allowed");
    }
    if (policy_.columns != columns) {
        policy_.columns = std::move(columns);
        mark_invalidated(InvalidationClass::Measure);
    }
}

void Grid::set_placements(
    std::vector<layout::GridPlacement> placements) {
    for (const layout::GridPlacement& placement : placements) {
        detail::validate_grid_placement(placement);
    }
    if (policy_.placements != placements) {
        policy_.placements = std::move(placements);
        mark_invalidated(InvalidationClass::Measure);
    }
}

void Grid::set_placement(std::size_t child_index,
                         layout::GridPlacement placement) {
    detail::validate_grid_placement(placement);
    if (child_index >= policy_.placements.size()) {
        policy_.placements.resize(child_index + 1);
    }
    if (policy_.placements[child_index] != placement) {
        policy_.placements[child_index] = placement;
        mark_invalidated(InvalidationClass::Measure);
    }
}

void Grid::set_gaps(std::int32_t row_gap, std::int32_t column_gap) {
    if (row_gap < 0 || column_gap < 0) {
        throw std::invalid_argument(
            "avui::widgets::Grid: gaps must be non-negative");
    }
    if (policy_.row_gap != row_gap || policy_.column_gap != column_gap) {
        policy_.row_gap = row_gap;
        policy_.column_gap = column_gap;
        mark_invalidated(InvalidationClass::Measure);
    }
}

Size Grid::on_measure(layout::LayoutContext& ctx, Size available) {
    return policy_.measure(ctx, *this, available);
}

void Grid::on_arrange(layout::LayoutContext& ctx, Rect) {
    policy_.arrange(ctx, *this, arranged_rect());
}

void Grid::paint_children(Painter& painter) const {
    detail::paint_children_clipped(*this, painter, content_rect());
}

// ---------------------------------------------------------------------------
// Dock
// ---------------------------------------------------------------------------

Dock::Dock(WidgetConfig config)
    : Widget(detail::container_config(std::move(config), "Dock")) {}

void Dock::set_edges(std::vector<layout::DockEdge> edges) {
    if (policy_.edges != edges) {
        policy_.edges = std::move(edges);
        mark_invalidated(InvalidationClass::Measure);
    }
}

void Dock::set_extents(std::vector<layout::Length> extents) {
    if (policy_.extents != extents) {
        policy_.extents = std::move(extents);
        mark_invalidated(InvalidationClass::Measure);
    }
}

void Dock::set_edge(std::size_t child_index, layout::DockEdge edge) {
    if (child_index >= policy_.edges.size()) {
        policy_.edges.resize(child_index + 1, layout::DockEdge::Top);
    }
    if (policy_.edges[child_index] != edge) {
        policy_.edges[child_index] = edge;
        mark_invalidated(InvalidationClass::Measure);
    }
}

void Dock::set_extent(std::size_t child_index, layout::Length extent) {
    if (child_index >= policy_.extents.size()) {
        policy_.extents.resize(child_index + 1, layout::Length::auto_());
    }
    if (policy_.extents[child_index] != extent) {
        policy_.extents[child_index] = extent;
        mark_invalidated(InvalidationClass::Measure);
    }
}

Size Dock::on_measure(layout::LayoutContext& ctx, Size available) {
    return policy_.measure(ctx, *this, available);
}

void Dock::on_arrange(layout::LayoutContext& ctx, Rect) {
    policy_.arrange(ctx, *this, arranged_rect());
}

void Dock::paint_children(Painter& painter) const {
    detail::paint_children_clipped(*this, painter, content_rect());
}

// ---------------------------------------------------------------------------
// Overlay
// ---------------------------------------------------------------------------

Overlay::Overlay(WidgetConfig config)
    : Widget(detail::container_config(std::move(config), "Overlay")) {}

void Overlay::set_placements(
    std::vector<layout::OverlayLayout::Placement> placements) {
    policy_.placements = std::move(placements);
    mark_invalidated(InvalidationClass::Arrange);
}

void Overlay::set_placement(std::size_t child_index, Point origin, Size size) {
    if (child_index >= policy_.placements.size()) {
        policy_.placements.resize(child_index + 1);
    }
    policy_.placements[child_index] = layout::OverlayLayout::Placement{origin, size};
    mark_invalidated(InvalidationClass::Arrange);
}

Size Overlay::on_measure(layout::LayoutContext& ctx, Size available) {
    return policy_.measure(ctx, *this, available);
}

void Overlay::on_arrange(layout::LayoutContext& ctx, Rect) {
    policy_.arrange(ctx, *this, arranged_rect());
}

void Overlay::paint_children(Painter& painter) const {
    detail::paint_children_clipped(*this, painter, content_rect());
}

// ---------------------------------------------------------------------------
// ScrollView
// ---------------------------------------------------------------------------

ScrollView::ScrollView(WidgetConfig config)
    : Widget(detail::container_config(std::move(config), "Scroll-view")) {}

void ScrollView::set_scroll_axes(bool x, bool y) {
    if (policy_.scroll_x != x || policy_.scroll_y != y) {
        policy_.scroll_x = x;
        policy_.scroll_y = y;
        mark_invalidated(InvalidationClass::Measure);
    }
}

void ScrollView::scroll_to(std::int32_t x, std::int32_t y) {
    // The request is retained verbatim and re-applied at every arrange
    // against the fresh content extent; the policy's effective offset is
    // clamped (against the last known extent) for immediate readers.
    requested_offset_ = Point{x, y};
    policy_.set_offsets(x, y);
    mark_invalidated(InvalidationClass::Paint);
}

void ScrollView::scroll_by(std::int32_t dx, std::int32_t dy) {
    scroll_to(policy_.offset_x + dx, policy_.offset_y + dy);
}

Size ScrollView::on_measure(layout::LayoutContext& ctx, Size available) {
    return policy_.measure(ctx, *this, available);
}

void ScrollView::on_arrange(layout::LayoutContext& ctx, Rect) {
    // Re-apply the requested offset against the FRESH extent (a scroll
    // requested before the first arrange, or before a model growth, clamps
    // here — the request is never silently lost).
    // set_offsets() clamps against the previous extent, so assign the raw
    // request before arrange(); arrange refreshes the extent and performs
    // the authoritative clamp.
    policy_.offset_x = requested_offset_.x;
    policy_.offset_y = requested_offset_.y;
    policy_.arrange(ctx, *this, arranged_rect());
}

nlohmann::json ScrollView::inspect() const {
    nlohmann::json j = Widget::inspect();
    j["scroll"] = {{"offset_x", policy_.offset_x},
                   {"offset_y", policy_.offset_y},
                   {"viewport", {{"width", policy_.viewport().width},
                                 {"height", policy_.viewport().height}}},
                   {"content_extent",
                    {{"width", policy_.content_extent().width},
                     {"height", policy_.content_extent().height}}}};
    return j;
}

void ScrollView::paint_children(Painter& painter) const {
    detail::paint_children_clipped(*this, painter, content_rect());
}

} // namespace avui::widgets
