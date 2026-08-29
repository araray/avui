// Container layout policies (§5.4.2 Table 5.6, AVUI-LAY-002).
#include <avui/layout/containers.hpp>

#include <algorithm>
#include <limits>
#include <numeric>
#include <stdexcept>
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

std::int32_t saturating_int32(std::int64_t value) {
    return static_cast<std::int32_t>(
        std::min<std::int64_t>(std::max<std::int64_t>(value, 0),
                               std::numeric_limits<std::int32_t>::max()));
}

std::int32_t saturating_coordinate(std::int64_t value) {
    return static_cast<std::int32_t>(std::min<std::int64_t>(
        std::max<std::int64_t>(value,
                               std::numeric_limits<std::int32_t>::min()),
        std::numeric_limits<std::int32_t>::max()));
}

// Add cells by smooth weighted rotation. This is the same prefix-consistent
// one-cell apportionment used by distribute(); declaration order breaks ties.
void add_weighted(std::vector<std::int32_t>& extents,
                  const std::vector<std::int32_t>& weights,
                  std::int32_t cells) {
    std::vector<std::int64_t> counters(weights.size(), 0);
    std::int64_t total = 0;
    for (const std::int32_t weight : weights) {
        total += std::max(weight, 0);
    }
    while (cells > 0 && total > 0) {
        std::size_t pick = weights.size();
        for (std::size_t index = 0; index < weights.size(); ++index) {
            if (weights[index] <= 0) {
                continue;
            }
            counters[index] += weights[index];
            if (pick == weights.size() || counters[index] > counters[pick]) {
                pick = index;
            }
        }
        counters[pick] -= total;
        ++extents[pick];
        --cells;
    }
}

// Remove cells by the declared shrink weights. A zero weight means "shrink
// last": zero-weight items join an equal declaration-order pass only after
// every positively weighted item reaches zero. This keeps feasible flex
// layouts sum-exact without treating shrink:0 as a hidden positive minimum.
void remove_weighted(std::vector<std::int32_t>& extents,
                     const std::vector<std::int32_t>& weights,
                     std::int32_t cells) {
    const auto pass = [&extents, &cells](const std::vector<std::int32_t>& pass_weights) {
        std::vector<std::int64_t> counters(pass_weights.size(), 0);
        std::vector<bool> active(pass_weights.size(), false);
        std::int64_t total = 0;
        for (std::size_t index = 0; index < pass_weights.size(); ++index) {
            if (pass_weights[index] > 0 && extents[index] > 0) {
                active[index] = true;
                total += pass_weights[index];
            }
        }
        while (cells > 0 && total > 0) {
            // Remove the integral bulk share first. Only the bounded rounding
            // residue needs the cell-by-cell weighted walk below.
            std::int32_t removed = 0;
            const std::int32_t requested = cells;
            const std::int64_t round_total = total;
            for (std::size_t index = 0; index < pass_weights.size(); ++index) {
                if (!active[index]) {
                    continue;
                }
                const std::int32_t share = static_cast<std::int32_t>(
                    (static_cast<std::int64_t>(requested) *
                     pass_weights[index]) /
                    round_total);
                const std::int32_t take = std::min(share, extents[index]);
                extents[index] -= take;
                removed += take;
                if (extents[index] == 0) {
                    active[index] = false;
                }
            }
            cells -= removed;
            total = 0;
            for (std::size_t index = 0; index < pass_weights.size(); ++index) {
                if (active[index]) {
                    total += pass_weights[index];
                }
            }
            if (cells == 0 || total == 0) {
                continue;
            }

            // Flooring leaves fewer than one cell per active item unless a
            // cap was hit. One smooth weighted step preserves deterministic
            // declaration-order tie-breaking, then the next bulk round sees
            // the updated active set.
            std::size_t pick = pass_weights.size();
            for (std::size_t index = 0; index < pass_weights.size(); ++index) {
                if (!active[index]) {
                    continue;
                }
                counters[index] += pass_weights[index];
                if (pick == pass_weights.size() ||
                    counters[index] > counters[pick]) {
                    pick = index;
                }
            }
            counters[pick] -= total;
            --extents[pick];
            --cells;
            if (extents[pick] == 0) {
                active[pick] = false;
                total -= pass_weights[pick];
            }
        }
    };

    pass(weights);
    if (cells > 0) {
        std::vector<std::int32_t> last(extents.size(), 0);
        for (std::size_t index = 0; index < extents.size(); ++index) {
            if (extents[index] > 0) {
                last[index] = 1;
            }
        }
        pass(last);
    }
}

struct FlexAllocation {
    std::vector<std::int32_t> extents;
    std::vector<std::int32_t> gaps;
    std::int32_t leading = 0;
};

FlexAllocation allocate_flex(const std::vector<std::int32_t>& bases,
                             const std::vector<FlexItem>& items,
                             std::int32_t available, std::int32_t gap,
                             FlexJustify justify) {
    FlexAllocation result;
    result.extents = bases;
    for (std::int32_t& extent : result.extents) {
        extent = std::max(extent, 0);
    }
    if (bases.size() > 1) {
        result.gaps.assign(bases.size() - 1, std::max(gap, 0));
    }
    const std::int64_t gap_total = static_cast<std::int64_t>(std::max(gap, 0)) *
                                   (bases.empty() ? 0 : bases.size() - 1);
    const std::int32_t track_space = saturating_int32(
        std::max<std::int64_t>(static_cast<std::int64_t>(available) - gap_total,
                               0));
    const std::int64_t base_total =
        std::accumulate(result.extents.begin(), result.extents.end(),
                        std::int64_t{0});

    if (base_total > track_space) {
        std::vector<std::int32_t> shrink;
        shrink.reserve(items.size());
        for (const FlexItem& item : items) {
            shrink.push_back(std::max(item.shrink, 0));
        }
        remove_weighted(result.extents, shrink,
                        saturating_int32(base_total - track_space));
        return result;
    }

    std::int32_t slack = track_space - static_cast<std::int32_t>(base_total);
    std::vector<std::int32_t> grow;
    grow.reserve(items.size());
    bool grows = false;
    for (const FlexItem& item : items) {
        const std::int32_t weight = std::max(item.grow, 0);
        grow.push_back(weight);
        grows = grows || weight > 0;
    }
    if (grows) {
        add_weighted(result.extents, grow, slack);
        return result;
    }

    switch (justify) {
    case FlexJustify::Start:
        break;
    case FlexJustify::Center:
        result.leading = slack / 2;
        break;
    case FlexJustify::End:
        result.leading = slack;
        break;
    case FlexJustify::SpaceBetween:
        if (!result.gaps.empty()) {
            const std::int32_t each =
                slack / static_cast<std::int32_t>(result.gaps.size());
            const std::int32_t remainder =
                slack % static_cast<std::int32_t>(result.gaps.size());
            for (std::size_t index = 0; index < result.gaps.size(); ++index) {
                result.gaps[index] +=
                    each + (index < static_cast<std::size_t>(remainder) ? 1 : 0);
            }
        }
        break;
    }
    return result;
}

inline constexpr std::size_t kMaxGridTracks = 4096;

const Length& grid_track(const std::vector<Length>& declared,
                         std::size_t index) {
    static const Length implicit = Length::auto_();
    return index < declared.size() ? declared[index] : implicit;
}

std::size_t checked_grid_end(std::size_t start, std::size_t span) {
    if (span == 0 || start >= kMaxGridTracks || span > kMaxGridTracks - start) {
        throw std::invalid_argument(
            "avui::layout: grid placement exceeds the 4096-track bound");
    }
    return start + span;
}

std::int32_t grid_track_seed(const Length& length, std::int32_t intrinsic,
                             std::int32_t available) {
    switch (length.effective_kind()) {
    case LengthKind::Cells:
    case LengthKind::Percent:
        return resolve_absolute(length, available);
    case LengthKind::Auto:
        return clamped_desired(length, intrinsic, available);
    case LengthKind::Fr:
    case LengthKind::Fill:
        return length.kind == LengthKind::MinMax
                   ? resolve_bound(length.min, available)
                   : 0;
    case LengthKind::MinMax:
        break;
    }
    return 0;
}

std::int32_t span_extent(const std::vector<std::int32_t>& extents,
                         std::size_t start, std::size_t span,
                         std::int32_t gap) {
    std::int64_t value =
        static_cast<std::int64_t>(std::max(gap, 0)) * (span - 1);
    for (std::size_t index = start; index < start + span; ++index) {
        value += extents[index];
    }
    return saturating_int32(value);
}

struct GridSolution {
    std::vector<GridPlacement> placements;
    std::vector<std::int32_t> row_extents;
    std::vector<std::int32_t> column_extents;
    std::int32_t used_width = 0;
    std::int32_t used_height = 0;
};

std::vector<std::int32_t> grid_intrinsics(
    LayoutNode& self, const std::vector<std::size_t>& visible,
    const std::vector<GridPlacement>& placements,
    const std::vector<Length>& declared, std::size_t count, Axis axis,
    std::int32_t available, std::int32_t gap) {
    std::vector<std::int32_t> intrinsic(count, 0);
    for (std::size_t ordinal = 0; ordinal < visible.size(); ++ordinal) {
        const GridPlacement& placement = placements[ordinal];
        const std::size_t start =
            axis == Axis::Horizontal ? placement.column : placement.row;
        const std::size_t span = axis == Axis::Horizontal
                                     ? placement.column_span
                                     : placement.row_span;
        if (span != 1 ||
            grid_track(declared, start).effective_kind() != LengthKind::Auto) {
            continue;
        }
        intrinsic[start] = std::max(
            intrinsic[start], extent_on(self.child(visible[ordinal])->measured_size(),
                                        axis));
    }

    // Non-spanning contributions establish each track first. Spanning
    // children then add only their unmet intrinsic residue, in child
    // declaration order; cells cycle through eligible auto tracks in track
    // declaration order (the Table 5.6 span rule).
    for (std::size_t ordinal = 0; ordinal < visible.size(); ++ordinal) {
        const GridPlacement& placement = placements[ordinal];
        const std::size_t start =
            axis == Axis::Horizontal ? placement.column : placement.row;
        const std::size_t span = axis == Axis::Horizontal
                                     ? placement.column_span
                                     : placement.row_span;
        if (span <= 1) {
            continue;
        }
        std::vector<std::size_t> eligible;
        std::int64_t seeded =
            static_cast<std::int64_t>(std::max(gap, 0)) * (span - 1);
        for (std::size_t index = start; index < start + span; ++index) {
            const Length& length = grid_track(declared, index);
            seeded += grid_track_seed(length, intrinsic[index], available);
            if (length.effective_kind() == LengthKind::Auto) {
                eligible.push_back(index);
            }
        }
        const std::int32_t requested =
            extent_on(self.child(visible[ordinal])->measured_size(), axis);
        const std::int32_t residue = saturating_int32(
            static_cast<std::int64_t>(requested) - seeded);
        if (residue == 0 || eligible.empty()) {
            continue;
        }
        const std::int32_t each =
            residue / static_cast<std::int32_t>(eligible.size());
        const std::int32_t remainder =
            residue % static_cast<std::int32_t>(eligible.size());
        for (std::size_t index = 0; index < eligible.size(); ++index) {
            intrinsic[eligible[index]] = saturating_int32(
                static_cast<std::int64_t>(intrinsic[eligible[index]]) + each +
                (index < static_cast<std::size_t>(remainder) ? 1 : 0));
        }
    }
    return intrinsic;
}

std::vector<std::int32_t> resolve_grid_axis(
    const std::vector<Length>& declared,
    const std::vector<std::int32_t>& intrinsic, std::int32_t available,
    std::int32_t gap, std::int32_t& used) {
    std::vector<Track> tracks;
    tracks.reserve(intrinsic.size());
    for (std::size_t index = 0; index < intrinsic.size(); ++index) {
        tracks.push_back(Track{grid_track(declared, index), intrinsic[index]});
    }
    const Distribution distribution = distribute(tracks, available, gap);
    if (distribution.over_constrained) {
        std::int64_t total = intrinsic.empty()
                                 ? 0
                                 : static_cast<std::int64_t>(std::max(gap, 0)) *
                                       (intrinsic.size() - 1);
        total = std::accumulate(distribution.extents.begin(),
                                distribution.extents.end(), total);
        used = std::min(std::max(available, 0), saturating_int32(total));
    } else {
        used = std::max(available, 0) - distribution.trailing_slack;
    }
    return distribution.extents;
}

GridSolution solve_grid(GridLayout& policy, LayoutNode& self,
                        const std::vector<std::size_t>& visible,
                        Size available) {
    GridSolution solution;
    solution.placements.reserve(visible.size());
    std::size_t row_count = policy.rows.size();
    std::size_t column_count = policy.columns.size();
    if (row_count > kMaxGridTracks || column_count > kMaxGridTracks) {
        throw std::invalid_argument(
            "avui::layout: grid declares more than 4096 tracks on an axis");
    }
    for (std::size_t ordinal = 0; ordinal < visible.size(); ++ordinal) {
        const GridPlacement placement =
            policy.placement_for(visible[ordinal], ordinal);
        row_count = std::max(
            row_count, checked_grid_end(placement.row, placement.row_span));
        column_count =
            std::max(column_count,
                     checked_grid_end(placement.column, placement.column_span));
        solution.placements.push_back(placement);
    }
    if (visible.empty() && row_count == 0 && column_count == 0) {
        return solution;
    }
    row_count = std::max<std::size_t>(row_count, 1);
    column_count = std::max<std::size_t>(column_count, 1);

    const std::vector<std::int32_t> row_intrinsic = grid_intrinsics(
        self, visible, solution.placements, policy.rows, row_count,
        Axis::Vertical, available.height, policy.row_gap);
    const std::vector<std::int32_t> column_intrinsic = grid_intrinsics(
        self, visible, solution.placements, policy.columns, column_count,
        Axis::Horizontal, available.width, policy.column_gap);
    solution.row_extents = resolve_grid_axis(
        policy.rows, row_intrinsic, available.height, policy.row_gap,
        solution.used_height);
    solution.column_extents = resolve_grid_axis(
        policy.columns, column_intrinsic, available.width, policy.column_gap,
        solution.used_width);
    return solution;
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

// ---------------------------------------------------------------------------
// Flex
// ---------------------------------------------------------------------------

const char* to_string(FlexJustify value) {
    switch (value) {
    case FlexJustify::Start:
        return "start";
    case FlexJustify::Center:
        return "center";
    case FlexJustify::End:
        return "end";
    case FlexJustify::SpaceBetween:
        return "space-between";
    }
    return "start";
}

const char* to_string(FlexAlign value) {
    switch (value) {
    case FlexAlign::Auto:
        return "auto";
    case FlexAlign::Stretch:
        return "stretch";
    case FlexAlign::Start:
        return "start";
    case FlexAlign::Center:
        return "center";
    case FlexAlign::End:
        return "end";
    }
    return "auto";
}

const FlexItem& FlexLayout::item_for(std::size_t child_index) const {
    static const FlexItem fallback;
    return child_index < items.size() ? items[child_index] : fallback;
}

Size FlexLayout::measure(LayoutContext& ctx, LayoutNode& self,
                         Size available) {
    last_constraints_.clear();
    last_bases_.clear();
    const Size content_avail = content_available(available, self.box_model());
    const std::vector<std::size_t> visible = layout_children(self);
    const Axis cross = cross_axis(axis);
    std::int64_t intrinsic_main =
        visible.empty()
            ? 0
            : static_cast<std::int64_t>(std::max(gap, 0)) *
                  (visible.size() - 1);
    std::int32_t intrinsic_cross = 0;
    std::vector<FlexItem> visible_items;
    visible_items.reserve(visible.size());
    for (const std::size_t index : visible) {
        LayoutNode* child = self.child(index);
        const Size measured = child->measure(ctx, content_avail);
        const std::int32_t basis = extent_on(measured, axis);
        last_bases_.push_back(basis);
        visible_items.push_back(item_for(index));
        intrinsic_main += basis;
        intrinsic_cross = std::max(intrinsic_cross, extent_on(measured, cross));
    }

    // Re-measure under the exact main-axis allocation that arrange will use.
    // This is load-bearing for wrapped text: paint receives the same width as
    // the last measurement (AVUI-LAY-005).
    const FlexAllocation allocation = allocate_flex(
        last_bases_, visible_items, extent_on(content_avail, axis), gap, justify);
    for (std::size_t ordinal = 0; ordinal < visible.size(); ++ordinal) {
        Size constraint = content_avail;
        if (axis == Axis::Horizontal) {
            constraint.width = allocation.extents[ordinal];
        } else {
            constraint.height = allocation.extents[ordinal];
        }
        last_constraints_.push_back(constraint);
        self.child(visible[ordinal])->measure(ctx, constraint);
    }

    const std::int32_t measured_main = static_cast<std::int32_t>(
        std::min<std::int64_t>(intrinsic_main,
                               extent_on(content_avail, axis)));
    const std::int32_t measured_cross =
        std::min(intrinsic_cross, extent_on(content_avail, cross));
    const Size content_measured = axis == Axis::Horizontal
                                      ? Size{measured_main, measured_cross}
                                      : Size{measured_cross, measured_main};
    return add_box(content_measured, self.box_model(), available);
}

void FlexLayout::arrange(LayoutContext& ctx, LayoutNode& self, Rect frame) {
    const BoxRects box = resolve_box(frame, self.box_model());
    zero_arrange_collapsed(ctx, self);
    const std::vector<std::size_t> visible = layout_children(self);
    if (visible.empty()) {
        return;
    }
    if (box.collapsed) {
        for (const std::size_t index : visible) {
            LayoutNode* child = self.child(index);
            record_child(ctx, *child, "flex", nullptr, Size{}, box.content);
            child->arrange(ctx, box.content);
        }
        return;
    }

    std::vector<std::int32_t> bases;
    std::vector<FlexItem> visible_items;
    bases.reserve(visible.size());
    visible_items.reserve(visible.size());
    for (std::size_t ordinal = 0; ordinal < visible.size(); ++ordinal) {
        bases.push_back(ordinal < last_bases_.size()
                            ? last_bases_[ordinal]
                            : extent_on(self.child(visible[ordinal])->measured_size(),
                                        axis));
        visible_items.push_back(item_for(visible[ordinal]));
    }
    const FlexAllocation allocation = allocate_flex(
        bases, visible_items, extent_on(box.content.size, axis), gap, justify);
    const Axis cross = cross_axis(axis);
    const std::int32_t cross_extent = extent_on(box.content.size, cross);
    std::int32_t cursor =
        pos_on(box.content.origin, axis) + allocation.leading;

    for (std::size_t ordinal = 0; ordinal < visible.size(); ++ordinal) {
        LayoutNode* child = self.child(visible[ordinal]);
        FlexAlign align = visible_items[ordinal].align_self;
        if (align == FlexAlign::Auto) {
            align = align_items == FlexAlign::Auto ? FlexAlign::Stretch
                                                   : align_items;
        }
        std::int32_t cross_size = cross_extent;
        std::int32_t cross_offset = 0;
        if (align != FlexAlign::Stretch) {
            cross_size = std::min(extent_on(child->measured_size(), cross),
                                  cross_extent);
            if (align == FlexAlign::Center) {
                cross_offset = (cross_extent - cross_size) / 2;
            } else if (align == FlexAlign::End) {
                cross_offset = cross_extent - cross_size;
            }
        }

        Rect child_frame;
        if (axis == Axis::Horizontal) {
            child_frame = Rect{cursor, box.content.origin.y + cross_offset,
                               allocation.extents[ordinal], cross_size};
        } else {
            child_frame = Rect{box.content.origin.x + cross_offset, cursor,
                               cross_size, allocation.extents[ordinal]};
        }
        const Size constraint = ordinal < last_constraints_.size()
                                    ? last_constraints_[ordinal]
                                    : Size{};
        record_child(ctx, *child, "flex", nullptr, constraint, child_frame);
        child->arrange(ctx, child_frame);
        cursor += allocation.extents[ordinal];
        if (ordinal < allocation.gaps.size()) {
            cursor += allocation.gaps[ordinal];
        }
    }
}

// ---------------------------------------------------------------------------
// Grid
// ---------------------------------------------------------------------------

GridPlacement GridLayout::placement_for(std::size_t child_index,
                                        std::size_t visible_ordinal) const {
    if (child_index < placements.size()) {
        return placements[child_index];
    }
    const std::size_t column_count = std::max<std::size_t>(columns.size(), 1);
    return GridPlacement{visible_ordinal / column_count,
                         visible_ordinal % column_count, 1, 1};
}

Size GridLayout::measure(LayoutContext& ctx, LayoutNode& self,
                         Size available) {
    last_constraints_.clear();
    const Size content_avail = content_available(available, self.box_model());
    const std::vector<std::size_t> visible = layout_children(self);
    for (const std::size_t index : visible) {
        self.child(index)->measure(ctx, content_avail);
    }

    GridSolution solution = solve_grid(*this, self, visible, content_avail);
    for (std::size_t ordinal = 0; ordinal < visible.size(); ++ordinal) {
        const GridPlacement& placement = solution.placements[ordinal];
        const Size constraint{
            span_extent(solution.column_extents, placement.column,
                        placement.column_span, column_gap),
            span_extent(solution.row_extents, placement.row, placement.row_span,
                        row_gap)};
        last_constraints_.push_back(constraint);
        self.child(visible[ordinal])->measure(ctx, constraint);
    }

    // Wrapped/constraint-sensitive children may change their measured height
    // on the exact pass. Re-resolve once so auto tracks observe that result;
    // the outer settle engine handles any remaining cross-axis feedback.
    solution = solve_grid(*this, self, visible, content_avail);
    return add_box(Size{solution.used_width, solution.used_height},
                   self.box_model(), available);
}

void GridLayout::arrange(LayoutContext& ctx, LayoutNode& self, Rect frame) {
    const BoxRects box = resolve_box(frame, self.box_model());
    zero_arrange_collapsed(ctx, self);
    const std::vector<std::size_t> visible = layout_children(self);
    if (visible.empty()) {
        return;
    }
    if (box.collapsed) {
        for (const std::size_t index : visible) {
            LayoutNode* child = self.child(index);
            record_child(ctx, *child, "grid", nullptr, Size{}, box.content);
            child->arrange(ctx, box.content);
        }
        return;
    }

    const GridSolution solution =
        solve_grid(*this, self, visible, box.content.size);
    std::vector<std::int32_t> row_positions(solution.row_extents.size(),
                                            box.content.origin.y);
    std::vector<std::int32_t> column_positions(solution.column_extents.size(),
                                               box.content.origin.x);
    for (std::size_t index = 1; index < row_positions.size(); ++index) {
        row_positions[index] = saturating_coordinate(
            static_cast<std::int64_t>(row_positions[index - 1]) +
            solution.row_extents[index - 1] + std::max(row_gap, 0));
    }
    for (std::size_t index = 1; index < column_positions.size(); ++index) {
        column_positions[index] = saturating_coordinate(
            static_cast<std::int64_t>(column_positions[index - 1]) +
            solution.column_extents[index - 1] + std::max(column_gap, 0));
    }

    for (std::size_t ordinal = 0; ordinal < visible.size(); ++ordinal) {
        LayoutNode* child = self.child(visible[ordinal]);
        const GridPlacement& placement = solution.placements[ordinal];
        const Rect child_frame{
            column_positions[placement.column], row_positions[placement.row],
            span_extent(solution.column_extents, placement.column,
                        placement.column_span, column_gap),
            span_extent(solution.row_extents, placement.row, placement.row_span,
                        row_gap)};
        const Size constraint = ordinal < last_constraints_.size()
                                    ? last_constraints_[ordinal]
                                    : Size{};
        record_child(ctx, *child, "grid", nullptr, constraint, child_frame);
        child->arrange(ctx, child_frame);
    }
}

// ---------------------------------------------------------------------------
// Frame / panel
// ---------------------------------------------------------------------------

Size FrameLayout::measure(LayoutContext& ctx, LayoutNode& self,
                          Size available) {
    if (self.child_count() > 1) {
        throw std::invalid_argument(
            "avui::layout: frame accepts at most one content child");
    }
    last_constraint_ = content_available(available, self.box_model());
    Size content_measured{};
    if (self.child_count() == 1 &&
        self.child(0)->visibility() != Visibility::COLLAPSED) {
        content_measured = self.child(0)->measure(ctx, last_constraint_);
    }
    return add_box(content_measured, self.box_model(), available);
}

void FrameLayout::arrange(LayoutContext& ctx, LayoutNode& self, Rect frame) {
    if (self.child_count() > 1) {
        throw std::invalid_argument(
            "avui::layout: frame accepts at most one content child");
    }
    zero_arrange_collapsed(ctx, self);
    if (self.child_count() == 0 ||
        self.child(0)->visibility() == Visibility::COLLAPSED) {
        return;
    }
    LayoutNode* child = self.child(0);
    const Rect content = resolve_box(frame, self.box_model()).content;
    record_child(ctx, *child, "frame", nullptr, last_constraint_, content);
    child->arrange(ctx, content);
}

// ---------------------------------------------------------------------------
// Tabs / view stack
// ---------------------------------------------------------------------------

Size ViewStackLayout::measure(LayoutContext& ctx, LayoutNode& self,
                              Size available) {
    last_constraint_ = content_available(available, self.box_model());
    if (self.child_count() == 0) {
        return add_box(Size{}, self.box_model(), available);
    }
    if (active_index >= self.child_count()) {
        throw std::invalid_argument(
            "avui::layout: tabs active_index exceeds its child count");
    }
    LayoutNode* active = self.child(active_index);
    const Size content_measured =
        active->visibility() == Visibility::COLLAPSED
            ? Size{}
            : active->measure(ctx, last_constraint_);
    return add_box(content_measured, self.box_model(), available);
}

void ViewStackLayout::arrange(LayoutContext& ctx, LayoutNode& self,
                              Rect frame) {
    if (self.child_count() == 0) {
        return;
    }
    if (active_index >= self.child_count()) {
        throw std::invalid_argument(
            "avui::layout: tabs active_index exceeds its child count");
    }
    const Rect content = resolve_box(frame, self.box_model()).content;
    const Rect inactive{content.origin, Size{}};
    for (std::size_t index = 0; index < self.child_count(); ++index) {
        LayoutNode* child = self.child(index);
        const bool selected = index == active_index &&
                              child->visibility() != Visibility::COLLAPSED;
        const Rect arranged = selected ? content : inactive;
        record_child(ctx, *child,
                     selected ? "view-stack" : "view-stack-inactive",
                     nullptr, selected ? last_constraint_ : Size{}, arranged);
        child->arrange(ctx, arranged);
    }
}

// ---------------------------------------------------------------------------
// Split pane
// ---------------------------------------------------------------------------

namespace {

struct SplitAllocation {
    std::vector<std::int32_t> extents;
};

SplitAllocation allocate_split(const std::vector<std::int32_t>& weights,
                               const std::vector<std::int32_t>& minima,
                               std::int32_t available) {
    SplitAllocation result;
    result.extents.assign(weights.size(), 0);
    if (weights.empty()) {
        return result;
    }
    available = std::max(available, 0);
    const std::int64_t minimum_total =
        std::accumulate(minima.begin(), minima.end(), std::int64_t{0});
    if (minimum_total > available) {
        // The declared minima are hard bounds. As with distribute(), retain
        // them and let the ordinary content clip/too-small path contain the
        // overflow rather than silently violating the declaration.
        result.extents = minima;
        return result;
    }

    std::vector<std::size_t> active(weights.size());
    std::iota(active.begin(), active.end(), std::size_t{0});
    std::int32_t remaining = available;
    while (!active.empty()) {
        std::vector<std::int32_t> active_weights;
        active_weights.reserve(active.size());
        for (const std::size_t index : active) {
            active_weights.push_back(weights[index]);
        }
        std::vector<std::int32_t> candidate(active.size(), 0);
        add_weighted(candidate, active_weights, remaining);

        std::vector<std::size_t> next;
        next.reserve(active.size());
        bool fixed_any = false;
        for (std::size_t ordinal = 0; ordinal < active.size(); ++ordinal) {
            const std::size_t index = active[ordinal];
            if (candidate[ordinal] < minima[index]) {
                result.extents[index] = minima[index];
                remaining -= minima[index];
                fixed_any = true;
            } else {
                next.push_back(index);
            }
        }
        if (!fixed_any) {
            for (std::size_t ordinal = 0; ordinal < active.size(); ++ordinal) {
                result.extents[active[ordinal]] = candidate[ordinal];
            }
            break;
        }
        active = std::move(next);
    }
    return result;
}

void validate_split_vectors(const SplitPaneLayout& policy) {
    for (const std::int32_t weight : policy.weights) {
        if (weight < 1 || weight > kMaxSplitWeight) {
            throw std::invalid_argument(
                "avui::layout: split weight must be in [1, 1000000]");
        }
    }
    for (const std::int32_t minimum : policy.minima) {
        if (minimum < 1 || minimum > kMaxSplitMinimum) {
            throw std::invalid_argument(
                "avui::layout: split minimum must be in [1, 1000000]");
        }
    }
}

void validate_split_child_count(const LayoutNode& self) {
    if (self.child_count() < 2) {
        throw std::invalid_argument(
            "avui::layout: split requires at least two region children");
    }
}

} // namespace

std::int32_t SplitPaneLayout::weight_for(std::size_t child_index) const {
    return child_index < weights.size() ? weights[child_index] : 1;
}

std::int32_t SplitPaneLayout::minimum_for(std::size_t child_index) const {
    return child_index < minima.size() ? minima[child_index] : 1;
}

Size SplitPaneLayout::measure(LayoutContext& ctx, LayoutNode& self,
                              Size available) {
    validate_split_child_count(self);
    validate_split_vectors(*this);
    last_constraints_.clear();
    const Size content_avail = content_available(available, self.box_model());
    const std::vector<std::size_t> visible = layout_children(self);
    const Axis cross = cross_axis(axis);
    std::int64_t intrinsic_main =
        visible.empty()
            ? 0
            : static_cast<std::int64_t>(kSplitDividerExtent) *
                  (visible.size() - 1);
    std::int32_t intrinsic_cross = 0;
    std::vector<std::int32_t> visible_weights;
    std::vector<std::int32_t> visible_minima;
    visible_weights.reserve(visible.size());
    visible_minima.reserve(visible.size());
    for (const std::size_t index : visible) {
        LayoutNode* child = self.child(index);
        const Size measured = child->measure(ctx, content_avail);
        intrinsic_main += extent_on(measured, axis);
        intrinsic_cross = std::max(intrinsic_cross, extent_on(measured, cross));
        visible_weights.push_back(weight_for(index));
        visible_minima.push_back(minimum_for(index));
    }

    const std::int64_t divider_total =
        visible.empty()
            ? 0
            : static_cast<std::int64_t>(kSplitDividerExtent) *
                  (visible.size() - 1);
    const std::int32_t track_space = saturating_int32(
        static_cast<std::int64_t>(extent_on(content_avail, axis)) -
        divider_total);
    const SplitAllocation allocation =
        allocate_split(visible_weights, visible_minima, track_space);
    for (std::size_t ordinal = 0; ordinal < visible.size(); ++ordinal) {
        Size constraint = content_avail;
        if (axis == Axis::Horizontal) {
            constraint.width = allocation.extents[ordinal];
        } else {
            constraint.height = allocation.extents[ordinal];
        }
        last_constraints_.push_back(constraint);
        self.child(visible[ordinal])->measure(ctx, constraint);
    }

    const std::int32_t measured_main = static_cast<std::int32_t>(
        std::min<std::int64_t>(intrinsic_main,
                               extent_on(content_avail, axis)));
    const std::int32_t measured_cross =
        std::min(intrinsic_cross, extent_on(content_avail, cross));
    const Size content_measured = axis == Axis::Horizontal
                                      ? Size{measured_main, measured_cross}
                                      : Size{measured_cross, measured_main};
    return add_box(content_measured, self.box_model(), available);
}

void SplitPaneLayout::arrange(LayoutContext& ctx, LayoutNode& self,
                              Rect frame) {
    validate_split_child_count(self);
    validate_split_vectors(*this);
    const BoxRects box = resolve_box(frame, self.box_model());
    zero_arrange_collapsed(ctx, self);
    arranged_children_ = layout_children(self);
    arranged_extents_.clear();
    divider_rects_.clear();
    if (arranged_children_.empty()) {
        return;
    }

    std::vector<std::int32_t> visible_weights;
    std::vector<std::int32_t> visible_minima;
    visible_weights.reserve(arranged_children_.size());
    visible_minima.reserve(arranged_children_.size());
    for (const std::size_t index : arranged_children_) {
        visible_weights.push_back(weight_for(index));
        visible_minima.push_back(minimum_for(index));
    }
    const std::int64_t divider_total =
        static_cast<std::int64_t>(kSplitDividerExtent) *
        (arranged_children_.size() - 1);
    const std::int32_t track_space = saturating_int32(
        static_cast<std::int64_t>(extent_on(box.content.size, axis)) -
        divider_total);
    arranged_extents_ =
        allocate_split(visible_weights, visible_minima, track_space).extents;

    std::int32_t cursor = pos_on(box.content.origin, axis);
    for (std::size_t ordinal = 0; ordinal < arranged_children_.size();
         ++ordinal) {
        LayoutNode* child = self.child(arranged_children_[ordinal]);
        const Rect child_frame =
            axis == Axis::Horizontal
                ? Rect{cursor, box.content.origin.y, arranged_extents_[ordinal],
                       box.content.size.height}
                : Rect{box.content.origin.x, cursor, box.content.size.width,
                       arranged_extents_[ordinal]};
        const Size constraint = ordinal < last_constraints_.size()
                                    ? last_constraints_[ordinal]
                                    : child_frame.size;
        record_child(ctx, *child, "split", nullptr, constraint, child_frame);
        child->arrange(ctx, child_frame);
        cursor += arranged_extents_[ordinal];
        if (ordinal + 1 < arranged_children_.size()) {
            const Rect divider =
                axis == Axis::Horizontal
                    ? Rect{cursor, box.content.origin.y, kSplitDividerExtent,
                           box.content.size.height}
                    : Rect{box.content.origin.x, cursor, box.content.size.width,
                           kSplitDividerExtent};
            divider_rects_.push_back(divider);
            cursor += kSplitDividerExtent;
        }
    }
}

bool SplitPaneLayout::resize_divider(std::size_t divider_index,
                                     std::int32_t delta) {
    if (divider_index >= divider_rects_.size() ||
        divider_index + 1 >= arranged_extents_.size()) {
        return false;
    }
    const std::size_t first = divider_index;
    const std::size_t second = divider_index + 1;
    const std::int64_t combined =
        static_cast<std::int64_t>(arranged_extents_[first]) +
        arranged_extents_[second];
    const std::int32_t first_min =
        minimum_for(arranged_children_[first]);
    const std::int32_t second_min =
        minimum_for(arranged_children_[second]);
    if (combined < static_cast<std::int64_t>(first_min) + second_min) {
        return false;
    }
    const std::int64_t requested =
        static_cast<std::int64_t>(arranged_extents_[first]) + delta;
    const std::int32_t next_first = static_cast<std::int32_t>(std::min(
        std::max<std::int64_t>(requested, first_min), combined - second_min));
    const std::int32_t next_second =
        static_cast<std::int32_t>(combined - next_first);
    if (next_first == arranged_extents_[first] &&
        next_second == arranged_extents_[second]) {
        return false;
    }

    const std::size_t required =
        *std::max_element(arranged_children_.begin(), arranged_children_.end()) +
        1;
    if (weights.size() < required) {
        weights.resize(required, 1);
    }
    // Rebase every visible weight to the exact current allocation before
    // changing the pair. This preserves all non-neighbor extents across the
    // next same-size frame instead of mixing configured ratio scales.
    for (std::size_t ordinal = 0; ordinal < arranged_children_.size();
         ++ordinal) {
        weights[arranged_children_[ordinal]] =
            std::max(arranged_extents_[ordinal], 1);
    }
    weights[arranged_children_[first]] = std::max(next_first, 1);
    weights[arranged_children_[second]] = std::max(next_second, 1);
    return true;
}

} // namespace avui::layout
