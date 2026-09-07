// Debug-overlay render decorator (AVUI-OBS-005): pure post-composition
// projection of a frame-local OverlayFrame onto the composed Canvas, with
// capability-aware degradation (AVUI-STY-004/005/006) and accessibility
// modes (AVUI-A11Y-006/007, AVUI-I18N-004).
#include <avui/observability/overlay_render.hpp>

#include <algorithm>
#include <cstdint>

namespace avui::observability {
namespace {

using Canvas = avui::Canvas;
using Cell = avui::Cell;
using Style = avui::Style;
using Rect = avui::Rect;

// Overlay glyph palette. Unicode set first; each marker has an ASCII
// fallback (AVUI-STY-006) and carries a distinct attribute/color contract so
// monochrome terminals stay distinguishable (AVUI-STY-005).
struct Glyphs {
    // Every marker is one grapheme cluster: overlay cells stay width-1 so
    // decoration can never split a wide grapheme. Heat levels use distinct
    // glyphs plus distinct styles (AVUI-STY-005 non-color rule). Width
    // anomalies are style-only and carry no glyph.
    const char *layout_corner = "+";
    const char *clip_marker = "#";
    const char *focus_marker = ">";
    const char *damage_marker = "~";
    const char *heat_level_1 = ".";
    const char *heat_level_2 = "o";
    const char *heat_level_3 = "#";
    const char *hit_marker = "@";
};

Glyphs glyphs_for(OverlayPresentation presentation) {
    Glyphs glyphs;
    if (presentation == OverlayPresentation::Ascii) {
        return glyphs; // the table above is the ASCII set
    }
    glyphs.layout_corner = "┌";
    glyphs.clip_marker = "▒";
    glyphs.focus_marker = "»";
    glyphs.damage_marker = "▨";
    glyphs.heat_level_1 = "▁";
    glyphs.heat_level_2 = "▄";
    glyphs.heat_level_3 = "█";
    glyphs.hit_marker = "◎";
    return glyphs;
}

// Background colors per overlay kind (composed over the existing cells).
// At Mono/Ascii presentations the backgrounds are dropped and the attribute
// sets carry the semantics, so every kind stays distinguishable without
// color: layout=underline, clip=dim, focus=bold, damage=reverse,
// heat levels=1/2/3 -> dim/none/bold, width=underline+bold,
// z-order=italic, hit=bold+reverse.
Style kind_style(OverlayKind kind, std::uint8_t heat_level,
                 OverlayPresentation presentation,
                 const backend::CapabilityProfile &profile) {
    Style style;
    if (presentation == OverlayPresentation::Color) {
        // Closed color assignments; degrade_color walks the ladder for
        // 16/8/mono profiles (AVUI-STY-004).
        std::uint8_t index;
        switch (kind) {
        case OverlayKind::LayoutBoxes:
            index = 4;  // blue
            break;
        case OverlayKind::ClipRectangles:
            index = 6;  // cyan
            break;
        case OverlayKind::Focusability:
            index = 3;  // yellow
            break;
        case OverlayKind::DamagedRegions:
            index = 1;  // red
            break;
        case OverlayKind::RepaintHeatmap:
            // Closed 3-level ladder: blue < magenta < red.
            index = heat_level <= 1 ? 4 : (heat_level == 2 ? 5 : 1);
            break;
        case OverlayKind::CellWidthAnomalies:
            index = 5;  // magenta
            break;
        case OverlayKind::ZOrder:
            index = 2;  // green
            break;
        case OverlayKind::HitTestTargets:
            index = 7;  // white
            break;
        default:
            index = 7;
            break;
        }
        style.bg = Color::named(index);
        return style;
    }

    // Mono/Ascii: attributes only.
    switch (kind) {
    case OverlayKind::LayoutBoxes:
        style.attrs = style.attrs.with(Attr::Underline);
        break;
    case OverlayKind::ClipRectangles:
        style.attrs = style.attrs.with(Attr::Dim);
        break;
    case OverlayKind::Focusability:
        style.attrs = style.attrs.with(Attr::Bold);
        break;
    case OverlayKind::DamagedRegions:
        style.attrs = style.attrs.with(Attr::Reverse);
        break;
    case OverlayKind::RepaintHeatmap:
        if (heat_level == 1) {
            style.attrs = style.attrs.with(Attr::Dim);
        } else if (heat_level >= 3) {
            style.attrs = style.attrs.with(Attr::Bold);
        }
        break;
    case OverlayKind::CellWidthAnomalies:
        style.attrs =
            style.attrs.with(Attr::Underline).with(Attr::Bold);
        break;
    case OverlayKind::ZOrder:
        style.attrs = style.attrs.with(Attr::Italic);
        break;
    case OverlayKind::HitTestTargets:
        style.attrs =
            style.attrs.with(Attr::Bold).with(Attr::Reverse);
        break;
    }
    (void)profile;
    return style;
}

void put_marker(Canvas &canvas, Point at, std::string_view grapheme,
                std::uint8_t width, const Style &style) {
    if (!canvas.in_bounds(at)) {
        return;
    }
    // A wide marker is dropped when its continuation would leave the frame:
    // overlay decoration never widens the frame content.
    if (width == 2 && at.x + 1 >= canvas.size().width) {
        return;
    }
    Cell cell;
    cell.grapheme = std::string(grapheme);
    cell.width = width;
    cell.style = style;
    canvas.set_cell(at, cell);
}

std::uint64_t draw_layout_boxes(Canvas &canvas,
                                const std::vector<OverlayRegion> &regions,
                                const Style &base, const Glyphs &glyphs) {
    std::uint64_t written = 0;
    for (const OverlayRegion &region : regions) {
        const Rect &rect = region.rect;
        if (rect.empty() || !canvas.in_bounds(rect.origin) ||
            rect.right() > canvas.size().width ||
            rect.bottom() > canvas.size().height) {
            // Border glyphs need the full box; skip anything clipped out.
            continue;
        }
        put_marker(canvas, rect.origin, glyphs.layout_corner, 1, base);
        put_marker(canvas, Point{rect.right() - 1, rect.top()},
                   glyphs.layout_corner, 1, base);
        put_marker(canvas, Point{rect.left(), rect.bottom() - 1},
                   glyphs.layout_corner, 1, base);
        put_marker(canvas,
                   Point{rect.right() - 1, rect.bottom() - 1},
                   glyphs.layout_corner, 1, base);
        written += 4;
        // Deliberately no in-canvas labels: box glyphs stay width-1 and the
        // labeled identity projection lives in the overlay JSON model, not
        // in frame cells (keeps goldens grapheme-safe and payload-free).
    }
    return written;
}

std::uint64_t draw_clips(Canvas &canvas,
                         const std::vector<OverlayRegion> &regions,
                         const Style &base, const Glyphs &glyphs) {
    std::uint64_t written = 0;
    for (const OverlayRegion &region : regions) {
        const Rect &rect = region.rect;
        if (rect.empty()) {
            continue;
        }
        // Clip edges are drawn on the boundary rows/columns inside the frame.
        const std::int32_t right = std::min(rect.right(), canvas.size().width);
        const std::int32_t bottom =
            std::min(rect.bottom(), canvas.size().height);
        for (std::int32_t x = std::max<std::int32_t>(0, rect.left());
             x < right; ++x) {
            put_marker(canvas, Point{x, rect.top()}, glyphs.clip_marker, 1,
                       base);
            put_marker(canvas, Point{x, bottom - 1}, glyphs.clip_marker, 1,
                       base);
            written += 2;
        }
        for (std::int32_t y = std::max<std::int32_t>(0, rect.top());
             y < bottom; ++y) {
            put_marker(canvas, Point{rect.left(), y}, glyphs.clip_marker, 1,
                       base);
            put_marker(canvas, Point{right - 1, y}, glyphs.clip_marker, 1,
                       base);
            written += 2;
        }
    }
    return written;
}

std::uint64_t draw_focus(Canvas &canvas,
                         const std::vector<OverlayFocusEntry> &entries,
                         const Style &base, const Glyphs &glyphs) {
    std::uint64_t written = 0;
    for (const OverlayFocusEntry &entry : entries) {
        if (!canvas.in_bounds(entry.rect.origin)) {
            continue;
        }
        // The focused entry shows the glyph; the rest show their traversal
        // rank digit (bounded to single cell).
        const char digit =
            static_cast<char>('0' + (entry.traversal_position % 10));
        put_marker(canvas, entry.rect.origin,
                   entry.focused
                       ? std::string(glyphs.focus_marker)
                       : std::string(1, digit),
                   1, base);
        ++written;
    }
    return written;
}

std::uint64_t draw_damage(Canvas &canvas, const std::vector<Rect> &regions,
                          const Style &base, const Glyphs &glyphs) {
    std::uint64_t written = 0;
    for (const Rect &rect : regions) {
        if (rect.empty()) {
            continue;
        }
        // Mark the four corners and the damage marker on the first cell:
        // damage keeps ordinary content readable while its extent stays
        // visible.
        put_marker(canvas, rect.origin, glyphs.damage_marker, 1, base);
        ++written;
        if (rect.size.width > 1) {
            put_marker(canvas, Point{rect.right() - 1, rect.top()},
                       glyphs.damage_marker, 1, base);
            ++written;
        }
        if (rect.size.height > 1) {
            put_marker(canvas, Point{rect.left(), rect.bottom() - 1},
                       glyphs.damage_marker, 1, base);
            ++written;
            if (rect.size.width > 1) {
                put_marker(canvas,
                           Point{rect.right() - 1, rect.bottom() - 1},
                           glyphs.damage_marker, 1, base);
                ++written;
            }
        }
    }
    return written;
}

std::uint64_t draw_heat(Canvas &canvas, const OverlayFrame &frame,
                        const OverlayRepaintWindow *heat, const Style &base,
                        const Glyphs &glyphs, bool color_presentation) {
    if (heat == nullptr) {
        // Frame-local fallback: every repainted cell this frame gets level 1.
        std::uint64_t written = 0;
        for (const auto &entry : frame.repaint_counts) {
            if (entry.second == 0) {
                continue;
            }
            put_marker(canvas, entry.first, glyphs.heat_level_1, 1, base);
            ++written;
        }
        return written;
    }
    std::uint64_t written = 0;
    std::vector<Point> points;
    points.reserve(heat->size());
    for (std::size_t i = 0; i < heat->size(); ++i) {
        for (const auto &cell_entry : heat->frame_counts(i)) {
            points.push_back(cell_entry.first);
        }
    }
    std::sort(points.begin(), points.end());
    points.erase(std::unique(points.begin(), points.end()), points.end());
    for (const Point &point : points) {
        const std::uint8_t level = heat->level(point);
        if (level == 0) {
            continue;
        }
        const char *marker =
            level == 1   ? glyphs.heat_level_1
            : level == 2 ? glyphs.heat_level_2
                         : glyphs.heat_level_3;
        const Style level_style =
            kind_style(OverlayKind::RepaintHeatmap, level,
                       color_presentation ? OverlayPresentation::Color
                                          : OverlayPresentation::Mono,
                       backend::CapabilityProfile{});
        put_marker(canvas, point, marker, 1, level_style);
        ++written;
    }
    return written;
}

std::uint64_t draw_width_anomalies(Canvas &canvas,
                                   const std::vector<OverlayWidthAnomaly>
                                       &anomalies,
                                   const Style &base, const Glyphs &glyphs) {
    // Width anomalies are marked style-only: replacing a wide lead's glyph
    // would destroy the grapheme being flagged (and orphan its continuation
    // footprint), so the marker merges into the cell style instead. Orphan
    // continuations cannot survive Canvas invariants; they are reported in
    // the model but skipped here (nothing safe to style).
    std::uint64_t written = 0;
    (void)glyphs;
    for (const OverlayWidthAnomaly &anomaly : anomalies) {
        if (anomaly.orphan_continuation || !canvas.in_bounds(anomaly.at)) {
            continue;
        }
        Cell cell = canvas.cell(anomaly.at);
        if (cell.width != 2 || cell.continuation) {
            continue;
        }
        cell.style = cell.style.merge(base);
        canvas.set_cell(anomaly.at, cell);
        ++written;
    }
    return written;
}

std::uint64_t draw_z_order(Canvas &canvas,
                           const std::vector<OverlayRegion> &regions,
                           const Style &base) {
    std::uint64_t written = 0;
    for (const OverlayRegion &region : regions) {
        if (!canvas.in_bounds(region.rect.origin)) {
            continue;
        }
        // Rank digit at the region origin: the composed painting order.
        const char digit = static_cast<char>('0' + (region.depth % 10));
        put_marker(canvas, region.rect.origin, std::string(1, digit), 1, base);
        ++written;
    }
    return written;
}

std::uint64_t draw_hits(Canvas &canvas,
                        const std::vector<OverlayHitTarget> &targets,
                        const Style &base, const Glyphs &glyphs) {
    std::uint64_t written = 0;
    for (const OverlayHitTarget &target : targets) {
        if (!canvas.in_bounds(target.rect.origin)) {
            continue;
        }
        // Rank digit at the target origin; the z marker rides the top-right
        // corner when the target is at least two cells wide.
        const char digit = static_cast<char>('0' + (target.z_rank % 10));
        put_marker(canvas, target.rect.origin, std::string(1, digit), 1, base);
        ++written;
        if (target.rect.size.width > 1 &&
            target.rect.right() - 1 < canvas.size().width) {
            put_marker(canvas,
                       Point{target.rect.right() - 1, target.rect.top()},
                       glyphs.hit_marker, 1, base);
            ++written;
        }
    }
    return written;
}

} // namespace

OverlayPresentation overlay_presentation_for(
    const backend::CapabilityProfile &profile, OverlayPresentation requested) {
    if (!profile.unicode.utf8) {
        return OverlayPresentation::Ascii; // AVUI-I18N-004 / AVUI-STY-006
    }
    if (profile.color.level == ColorLevel::Mono &&
        requested == OverlayPresentation::Color) {
        return OverlayPresentation::Mono; // AVUI-STY-004 ladder floor
    }
    return requested;
}

bool OverlayConfig::any_enabled() const {
    return layout_boxes || clip_rectangles || focusability ||
           damaged_regions || repaint_heatmap || cell_width_anomalies ||
           z_order || hit_test_targets;
}

std::uint64_t apply_overlays(Canvas &canvas, const OverlayFrame &frame,
                             const OverlayConfig &config,
                             const backend::CapabilityProfile &profile,
                             const OverlayRepaintWindow *heat) {
    if (!config.any_enabled()) {
        return 0; // explicit-disabled gate: zero ordinary-output change
    }
    const OverlayPresentation presentation =
        overlay_presentation_for(profile, config.presentation);
    const Glyphs glyphs = glyphs_for(presentation);

    std::uint64_t written = 0;
    if (config.layout_boxes) {
        written += draw_layout_boxes(
            canvas, frame.layout_boxes,
            kind_style(OverlayKind::LayoutBoxes, 0, presentation, profile),
            glyphs);
    }
    if (config.clip_rectangles) {
        written += draw_clips(canvas, frame.clip_rectangles,
                              kind_style(OverlayKind::ClipRectangles, 0,
                                         presentation, profile),
                              glyphs);
    }
    if (config.focusability) {
        written += draw_focus(canvas, frame.focus_entries,
                              kind_style(OverlayKind::Focusability, 0,
                                         presentation, profile),
                              glyphs);
    }
    if (config.damaged_regions) {
        written += draw_damage(canvas, frame.damaged_regions,
                               kind_style(OverlayKind::DamagedRegions, 0,
                                          presentation, profile),
                               glyphs);
    }
    if (config.repaint_heatmap) {
        written += draw_heat(canvas, frame, heat,
                             kind_style(OverlayKind::RepaintHeatmap, 0,
                                        presentation, profile),
                             glyphs,
                             presentation == OverlayPresentation::Color);
    }
    if (config.cell_width_anomalies) {
        written += draw_width_anomalies(
            canvas, frame.width_anomalies,
            kind_style(OverlayKind::CellWidthAnomalies, 0, presentation,
                       profile),
            glyphs);
    }
    if (config.z_order) {
        written += draw_z_order(canvas, frame.z_order_regions,
                                kind_style(OverlayKind::ZOrder, 0,
                                           presentation, profile));
    }
    if (config.hit_test_targets) {
        written += draw_hits(canvas, frame.hit_targets,
                             kind_style(OverlayKind::HitTestTargets, 0,
                                        presentation, profile),
                             glyphs);
    }
    return written;
}

} // namespace avui::observability
