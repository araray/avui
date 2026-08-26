// Container layout policies (§5.4.2 Table 5.6, AVUI-LAY-002).
#include <avui/layout/containers.hpp>

#include <algorithm>
#include <utility>

#include <avui/layout/inspect.hpp>

namespace avui::layout {
namespace {

// Visible-in-layout children (Table 3.7): HIDDEN participates in layout;
// COLLAPSED consumes no space.
std::vector<std::size_t> layout_children(LayoutNode& self) {
    std::vector<std::size_t> out;
    for (std::size_t i = 0; i < self.child_count(); ++i) {
        if (self.child(i)->visibility() != Visibility::COLLAPSED) {
            out.push_back(i);
        }
    }
    return out;
}

// Collapsed children consume no space: they receive a zero rect so their
// arranged state stays well-defined (settle detection reads it), but they
// are not recorded — they were not arranged in any meaningful sense.
void zero_arrange_collapsed(LayoutContext& ctx, LayoutNode& self) {
    for (std::size_t i = 0; i < self.child_count(); ++i) {
        LayoutNode* c = self.child(i);
        if (c->visibility() == Visibility::COLLAPSED) {
            c->arrange(ctx, Rect{Point{0, 0}, Size{0, 0}});
        }
    }
}

// The AVUI-LAY-010 per-child derivation record: requested constraint ->
// measurement -> arrangement, clipping, and the overflow decision.
void record_child(LayoutContext& ctx, LayoutNode& child,
                  const std::string& arranged_by, const Length* requested,
                  Size constraint, Rect frame) {
    if (ctx.recorder == nullptr) {
        return;
    }
    LayoutRecord r;
    r.node_id = std::string(child.id());
    r.arranged_by = arranged_by;
    r.requested_unit =
        requested != nullptr ? to_json(*requested) : nlohmann::json(nullptr);
    r.constraint = constraint;
    r.measured = child.measured_size();
    r.arranged = frame;
    r.box = child.box_model();
    const BoxRects b = resolve_box(frame, r.box);
    r.content = b.content;
    r.too_small = b.collapsed;
    // The overflow decision is evaluated against the CONTENT extent — the
    // rect the Painter clips to (§5.4.4).
    r.overflow =
        resolve_overflow(child.overflow_policy(Axis::Horizontal),
                         child.overflow_policy(Axis::Vertical),
                         child.measured_size(), b.content.size,
                         child.ellipsis_placement(), ctx.reduced_motion);
    r.clipped = r.overflow.clipped_x || r.overflow.clipped_y;
    r.cause = ctx.cause;
    r.epoch = ctx.epoch;
    r.pass = ctx.pass;
    r.source_location = std::string(child.source_location());
    ctx.recorder->record(std::move(r));
}

Size clamp_size(Size s, Size max) {
    return Size{std::min(s.width, max.width), std::min(s.height, max.height)};
}

// Content extent of `available` after the container's own box model.
Size content_available(Size available, const BoxModel& box) {
    return resolve_box(Rect{Point{0, 0}, available}, box).content.size;
}

Size add_box(Size content, const BoxModel& box, Size available) {
    const std::int32_t w = content.width + box.margin.horizontal() +
                           box.border.horizontal() + box.padding.horizontal();
    const std::int32_t h = content.height + box.margin.vertical() +
                           box.border.vertical() + box.padding.vertical();
    return clamp_size(Size{w, h}, available);
}

std::int32_t clamped_desired(const Length& l, std::int32_t desired,
                             std::int32_t available) {
    if (l.kind != LengthKind::MinMax) {
        return desired;
    }
    const std::int32_t lo = resolve_bound(l.min, available);
    const std::int32_t hi = resolve_bound(l.max, available);
    return std::min(std::max(desired, lo), hi); // inversion resolves to hi
}

} // namespace

// ---------------------------------------------------------------------------
// Stack
// ---------------------------------------------------------------------------

const Length& StackLayout::track_for(std::size_t child_index) const {
    static const Length fallback = Length::auto_();
    return child_index < tracks.size() ? tracks[child_index] : fallback;
}

Size StackLayout::measure(LayoutContext& ctx, LayoutNode& self,
                          Size available) {
    last_constraints_.clear();
    const Size content_avail = content_available(available, self.box_model());
    const std::vector<std::size_t> vis = layout_children(self);
    const std::int32_t main_avail = extent_on(content_avail, axis);
    const Axis cross = cross_axis(axis);
    const std::int32_t cross_avail = extent_on(content_avail, cross);

    std::int64_t main_sum =
        vis.empty() ? 0
                    : static_cast<std::int64_t>(gap) * (vis.size() - 1);
    std::int32_t cross_max = 0;
    for (const std::size_t idx : vis) {
        LayoutNode* c = self.child(idx);
        const Length& l = track_for(idx);
        // The measure constraint is the one the arranger will enforce
        // (AVUI-LAY-005): the resolved main extent for fixed/percent tracks,
        // the full content main extent for auto/fr/fill (their arranged main
        // extent derives from the measurement itself), and the content cross
        // extent on the cross axis.
        std::int32_t desired_main;
        std::int32_t constraint_main = main_avail;
        switch (l.effective_kind()) {
        case LengthKind::Cells:
        case LengthKind::Percent:
            desired_main = clamped_desired(
                l, resolve_absolute(l, main_avail), main_avail);
            constraint_main = desired_main;
            break;
        case LengthKind::Auto:
        case LengthKind::Fr:
        case LengthKind::Fill:
        case LengthKind::MinMax:
            desired_main = -1; // from the child's measurement below
            break;
        }
        Size constraint;
        if (axis == Axis::Vertical) {
            constraint = Size{std::min(cross_avail, content_avail.width),
                              std::min(constraint_main, content_avail.height)};
        } else {
            constraint = Size{std::min(constraint_main, content_avail.width),
                              std::min(cross_avail, content_avail.height)};
        }
        last_constraints_.push_back(constraint);
        const Size m = c->measure(ctx, constraint);
        if (desired_main < 0) {
            desired_main =
                clamped_desired(l, extent_on(m, axis), main_avail);
        }
        main_sum += std::max(desired_main, 0);
        cross_max = std::max(cross_max, extent_on(m, cross));
    }
    // The stack's own intrinsic: tracks plus gaps on the main axis; the
    // cross axis fills or clamps to the widest/tallest child (Table 5.6).
    const std::int32_t main = static_cast<std::int32_t>(
        std::min<std::int64_t>(main_sum, main_avail));
    const std::int32_t cross_sz =
        cross_fill ? cross_avail : std::min(cross_max, cross_avail);
    const Size content_measured =
        axis == Axis::Vertical ? Size{cross_sz, main} : Size{main, cross_sz};
    return add_box(content_measured, self.box_model(), available);
}

void StackLayout::arrange(LayoutContext& ctx, LayoutNode& self, Rect frame) {
    const BoxRects b = resolve_box(frame, self.box_model());
    zero_arrange_collapsed(ctx, self);
    const std::vector<std::size_t> vis = layout_children(self);
    const std::string policy = name();
    if (b.collapsed || vis.empty()) {
        // Degenerate container: every child gets the empty content rect.
        for (const std::size_t idx : vis) {
            LayoutNode* c = self.child(idx);
            record_child(ctx, *c, policy, &track_for(idx), Size{}, b.content);
            c->arrange(ctx, b.content);
        }
        return;
    }
    const Axis cross = cross_axis(axis);
    const std::int32_t main_extent = extent_on(b.content.size, axis);
    const std::int32_t cross_extent = extent_on(b.content.size, cross);

    // §5.4.3 distribution over the content main extent. Auto tracks consume
    // the measurement from this pass's measure stage.
    std::vector<Track> tr;
    tr.reserve(vis.size());
    for (const std::size_t idx : vis) {
        const Length& l = track_for(idx);
        Track t;
        t.length = l;
        if (l.effective_kind() == LengthKind::Auto) {
            t.intrinsic = extent_on(self.child(idx)->measured_size(), axis);
        }
        tr.push_back(t);
    }
    const Distribution d = distribute(tr, main_extent, gap);

    std::int32_t cursor = pos_on(b.content.origin, axis);
    for (std::size_t k = 0; k < vis.size(); ++k) {
        LayoutNode* c = self.child(vis[k]);
        const std::int32_t ext = d.extents[k];
        const std::int32_t cross_sz =
            cross_fill
                ? cross_extent
                : std::min(extent_on(c->measured_size(), cross), cross_extent);
        Rect child_frame;
        if (axis == Axis::Vertical) {
            child_frame = Rect{b.content.origin.x, cursor, cross_sz, ext};
        } else {
            child_frame = Rect{cursor, b.content.origin.y, ext, cross_sz};
        }
        // Record before recursing so records stay in document (preorder)
        // order (AVUI-DOM-008).
        const Size constraint =
            k < last_constraints_.size() ? last_constraints_[k] : Size{};
        record_child(ctx, *c, policy, &track_for(vis[k]), constraint,
                     child_frame);
        c->arrange(ctx, child_frame);
        cursor += ext + gap;
    }
}

// ---------------------------------------------------------------------------
// Dock
// ---------------------------------------------------------------------------

const char* to_string(DockEdge e) {
    switch (e) {
    case DockEdge::Top:
        return "top";
    case DockEdge::Bottom:
        return "bottom";
    case DockEdge::Left:
        return "left";
    case DockEdge::Right:
        return "right";
    case DockEdge::Fill:
        return "fill";
    }
    return "top";
}

DockEdge DockLayout::edge_for(std::size_t child_index) const {
    return child_index < edges.size() ? edges[child_index] : DockEdge::Top;
}

const Length* DockLayout::configured_extent(std::size_t child_index) const {
    return child_index < extents.size() ? &extents[child_index] : nullptr;
}

Size DockLayout::measure(LayoutContext& ctx, LayoutNode& self,
                         Size available) {
    last_constraints_.clear();
    const Size content_avail = content_available(available, self.box_model());
    const std::vector<std::size_t> vis = layout_children(self);
    std::int32_t top_h = 0, bottom_h = 0, left_w = 0, right_w = 0;
    std::int32_t side_h = 0, across_w = 0, fill_w = 0, fill_h = 0;
    std::size_t fill_idx = vis.size(); // none yet
    for (std::size_t k = 0; k < vis.size(); ++k) {
        if (edge_for(vis[k]) == DockEdge::Fill && fill_idx == vis.size()) {
            fill_idx = k;
        }
    }
    if (fill_idx == vis.size() && !vis.empty()) {
        fill_idx = vis.size() - 1; // the last child fills (Table 5.6)
    }
    for (std::size_t k = 0; k < vis.size(); ++k) {
        LayoutNode* c = self.child(vis[k]);
        last_constraints_.push_back(content_avail);
        const Size m = c->measure(ctx, content_avail);
        if (k == fill_idx) {
            fill_w = m.width;
            fill_h = m.height;
            continue;
        }
        switch (edge_for(vis[k])) {
        case DockEdge::Top:
            top_h += m.height;
            across_w = std::max(across_w, m.width);
            break;
        case DockEdge::Bottom:
            bottom_h += m.height;
            across_w = std::max(across_w, m.width);
            break;
        case DockEdge::Left:
            left_w += m.width;
            side_h = std::max(side_h, m.height);
            break;
        case DockEdge::Right:
            right_w += m.width;
            side_h = std::max(side_h, m.height);
            break;
        case DockEdge::Fill:
            break; // extra Fill: zero extent at arrange time
        }
    }
    // Intrinsic: docked bands plus the fill's intrinsic in the middle band.
    const std::int32_t w = std::max(across_w, left_w + fill_w + right_w);
    const std::int32_t h = top_h + bottom_h + std::max(fill_h, side_h);
    const Size content_measured{w, h};
    return add_box(content_measured, self.box_model(), available);
}

void DockLayout::arrange(LayoutContext& ctx, LayoutNode& self, Rect frame) {
    const BoxRects b = resolve_box(frame, self.box_model());
    zero_arrange_collapsed(ctx, self);
    const std::vector<std::size_t> vis = layout_children(self);
    if (vis.empty()) {
        return;
    }
    std::size_t fill_k = vis.size();
    for (std::size_t k = 0; k < vis.size(); ++k) {
        if (edge_for(vis[k]) == DockEdge::Fill && fill_k == vis.size()) {
            fill_k = k;
        }
    }
    if (fill_k == vis.size()) {
        fill_k = vis.size() - 1; // the last child fills (Table 5.6)
    }
    Rect remaining = b.content;
    for (std::size_t k = 0; k < vis.size(); ++k) {
        LayoutNode* c = self.child(vis[k]);
        if (k == fill_k) {
            continue; // deferred: the fill child receives the residue
        }
        const DockEdge e = edge_for(vis[k]);
        if (e == DockEdge::Fill) {
            // Extra Fill children receive zero extent (at most one fill).
            record_child(ctx, *c, "dock", configured_extent(vis[k]),
                         Size{remaining.size}, Rect{remaining.origin, Size{0, 0}});
            c->arrange(ctx, Rect{remaining.origin, Size{0, 0}});
            continue;
        }
        const Axis dock_axis =
            (e == DockEdge::Top || e == DockEdge::Bottom) ? Axis::Vertical
                                                          : Axis::Horizontal;
        const std::int32_t remaining_extent = extent_on(remaining.size, dock_axis);
        // Intrinsic or configured extent (Table 5.6); percent/configured
        // units resolve against the remaining extent at claim time.
        std::int32_t claim = extent_on(c->measured_size(), dock_axis);
        const Length* configured = configured_extent(vis[k]);
        if (configured != nullptr &&
            configured->effective_kind() != LengthKind::Auto) {
            if (configured->effective_kind() == LengthKind::Fr ||
                configured->effective_kind() == LengthKind::Fill) {
                claim = remaining_extent; // elastic dock claims the remainder
            } else {
                claim = resolve_absolute(*configured, remaining_extent);
            }
        }
        claim = std::min(std::max(claim, 0), remaining_extent);
        Rect strip;
        switch (e) {
        case DockEdge::Top:
            strip = Rect{remaining.origin.x, remaining.origin.y,
                         remaining.size.width, claim};
            remaining.origin.y += claim;
            remaining.size = Size{remaining.size.width,
                                  remaining.size.height - claim};
            break;
        case DockEdge::Bottom:
            strip = Rect{remaining.origin.x,
                         remaining.origin.y + remaining.size.height - claim,
                         remaining.size.width, claim};
            remaining.size = Size{remaining.size.width,
                                  remaining.size.height - claim};
            break;
        case DockEdge::Left:
            strip = Rect{remaining.origin.x, remaining.origin.y, claim,
                         remaining.size.height};
            remaining.origin.x += claim;
            remaining.size = Size{remaining.size.width - claim,
                                  remaining.size.height};
            break;
        case DockEdge::Right:
            strip = Rect{remaining.origin.x + remaining.size.width - claim,
                         remaining.origin.y, claim, remaining.size.height};
            remaining.size = Size{remaining.size.width - claim,
                                  remaining.size.height};
            break;
        case DockEdge::Fill:
            break; // handled above
        }
        const Size constraint =
            k < last_constraints_.size() ? last_constraints_[k] : Size{};
        record_child(ctx, *c, "dock", configured, constraint, strip);
        c->arrange(ctx, strip);
    }
    LayoutNode* fill = self.child(vis[fill_k]);
    record_child(ctx, *fill, "dock", configured_extent(vis[fill_k]),
                 Size{remaining.size}, remaining);
    fill->arrange(ctx, remaining);
}

// ---------------------------------------------------------------------------
// Overlay / absolute
// ---------------------------------------------------------------------------

Size OverlayLayout::measure(LayoutContext& ctx, LayoutNode& self,
                            Size available) {
    const Size content_avail = content_available(available, self.box_model());
    const std::vector<std::size_t> vis = layout_children(self);
    std::int32_t w = 0, h = 0;
    for (const std::size_t idx : vis) {
        LayoutNode* c = self.child(idx);
        const Size m = c->measure(ctx, content_avail);
        const Placement p = idx < placements.size()
                                ? placements[idx]
                                : Placement{Point{0, 0}, content_avail};
        w = std::max(w, p.origin.x + std::min(p.size.width, m.width));
        h = std::max(h, p.origin.y + std::min(p.size.height, m.height));
    }
    const Size content_measured{std::min(w, content_avail.width),
                                std::min(h, content_avail.height)};
    return add_box(content_measured, self.box_model(), available);
}

void OverlayLayout::arrange(LayoutContext& ctx, LayoutNode& self,
                            Rect frame) {
    const BoxRects b = resolve_box(frame, self.box_model());
    zero_arrange_collapsed(ctx, self);
    const std::vector<std::size_t> vis = layout_children(self);
    for (const std::size_t idx : vis) {
        LayoutNode* c = self.child(idx);
        // Declared geometry (default: the full content rect), clipped to the
        // parent (Table 5.6: "no negotiation").
        const Placement p = idx < placements.size()
                                ? placements[idx]
                                : Placement{Point{0, 0}, b.content.size};
        const Rect declared{Point{b.content.origin.x + p.origin.x,
                                  b.content.origin.y + p.origin.y},
                            p.size};
        const Rect clipped = declared.intersection(b.content);
        record_child(ctx, *c, "overlay", nullptr, Size{b.content.size},
                     clipped);
        c->arrange(ctx, clipped);
    }
}

// ---------------------------------------------------------------------------
// Scroll view
// ---------------------------------------------------------------------------

Size ScrollLayout::measure(LayoutContext& ctx, LayoutNode& self,
                           Size available) {
    const Size content_avail = content_available(available, self.box_model());
    const std::vector<std::size_t> vis = layout_children(self);
    if (vis.empty()) {
        return add_box(Size{0, 0}, self.box_model(), available);
    }
    // The scrolled axis is measured without the viewport clamp (Table 5.6).
    const Size constraint{
        scroll_x ? kScrolledAxisExtent : content_avail.width,
        scroll_y ? kScrolledAxisExtent : content_avail.height};
    last_constraint_ = constraint;
    const Size m = self.child(vis.front())->measure(ctx, constraint);
    // The view's own intrinsic never exceeds what the viewport can show.
    const Size content_measured{std::min(m.width, content_avail.width),
                                std::min(m.height, content_avail.height)};
    return add_box(content_measured, self.box_model(), available);
}

void ScrollLayout::clamp_offsets() {
    offset_x = std::max(
        0, std::min(offset_x,
                    std::max(0, last_extent_.width - last_viewport_.width)));
    offset_y = std::max(
        0, std::min(offset_y,
                    std::max(0, last_extent_.height - last_viewport_.height)));
}

void ScrollLayout::set_offsets(std::int32_t x, std::int32_t y) {
    offset_x = x;
    offset_y = y;
    clamp_offsets();
}

void ScrollLayout::arrange(LayoutContext& ctx, LayoutNode& self, Rect frame) {
    const BoxRects b = resolve_box(frame, self.box_model());
    zero_arrange_collapsed(ctx, self);
    const std::vector<std::size_t> vis = layout_children(self);
    if (vis.empty()) {
        last_viewport_ = b.content.size;
        last_extent_ = Size{0, 0};
        clamp_offsets();
        return;
    }
    LayoutNode* c = self.child(vis.front());
    const Size m = c->measured_size();
    // The child is laid out at its full intrinsic extent inside the clipped
    // viewport; on an unscrollable axis it receives exactly the viewport.
    last_viewport_ = b.content.size;
    last_extent_ = Size{scroll_x ? std::max(m.width, b.content.size.width)
                                 : b.content.size.width,
                        scroll_y ? std::max(m.height, b.content.size.height)
                                 : b.content.size.height};
    clamp_offsets();
    const Rect child_frame{Point{b.content.origin.x - offset_x,
                                 b.content.origin.y - offset_y},
                           last_extent_};
    record_child(ctx, *c, "scroll", nullptr, last_constraint_, child_frame);
    c->arrange(ctx, child_frame);
    // A scroll view has exactly one content child; extras get zero extent.
    for (std::size_t k = 1; k < vis.size(); ++k) {
        LayoutNode* extra = self.child(vis[k]);
        record_child(ctx, *extra, "scroll", nullptr, Size{0, 0},
                     Rect{b.content.origin, Size{0, 0}});
        extra->arrange(ctx, Rect{b.content.origin, Size{0, 0}});
    }
}

} // namespace avui::layout
