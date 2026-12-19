// Canvas + bounded Painter implementation (AVUI-REN-002/003/004).
#include <avui/render/canvas.hpp>

#include <algorithm>
#include <limits>
#include <stdexcept>

#include <avui/text/grapheme.hpp>

namespace avui {
namespace {

Rect bounded_intersection(Rect requested, Rect bounds) {
    const std::int64_t requested_right =
        static_cast<std::int64_t>(requested.origin.x) + requested.size.width;
    const std::int64_t requested_bottom =
        static_cast<std::int64_t>(requested.origin.y) + requested.size.height;
    const std::int64_t bounds_right =
        static_cast<std::int64_t>(bounds.origin.x) + bounds.size.width;
    const std::int64_t bounds_bottom =
        static_cast<std::int64_t>(bounds.origin.y) + bounds.size.height;
    const std::int64_t left =
        std::max<std::int64_t>(requested.origin.x, bounds.origin.x);
    const std::int64_t top =
        std::max<std::int64_t>(requested.origin.y, bounds.origin.y);
    const std::int64_t right =
        std::min(requested_right, bounds_right);
    const std::int64_t bottom =
        std::min(requested_bottom, bounds_bottom);
    if (right <= left || bottom <= top) {
        return Rect{static_cast<std::int32_t>(left),
                    static_cast<std::int32_t>(top), 0, 0};
    }
    return Rect{static_cast<std::int32_t>(left),
                static_cast<std::int32_t>(top),
                static_cast<std::int32_t>(right - left),
                static_cast<std::int32_t>(bottom - top)};
}

} // namespace

Canvas::Canvas(Size size) : size_(size) {
    const std::size_t cell_count = static_cast<std::size_t>(size.width) *
                                   static_cast<std::size_t>(size.height);
    cells_.assign(cell_count, Cell::blank());
    touched_.assign(cell_count, false);
}

const Cell& Canvas::cell(Point p) const {
    if (!in_bounds(p)) {
        throw std::out_of_range("avui::Canvas::cell: point outside canvas");
    }
    return cells_[index_of(p)];
}

bool Canvas::touched(Point p) const {
    if (!in_bounds(p)) {
        throw std::out_of_range("avui::Canvas::touched: point outside canvas");
    }
    return touched_[index_of(p)];
}

std::optional<Rect> Canvas::touched_bounds() const {
    std::int32_t left = size_.width;
    std::int32_t top = size_.height;
    std::int32_t right = 0;
    std::int32_t bottom = 0;
    bool any = false;
    for (std::int32_t y = 0; y < size_.height; ++y) {
        for (std::int32_t x = 0; x < size_.width; ++x) {
            if (!touched_[index_of(Point{x, y})]) {
                continue;
            }
            any = true;
            left = std::min(left, x);
            top = std::min(top, y);
            right = std::max(right, x + 1);
            bottom = std::max(bottom, y + 1);
        }
    }
    return any ? std::optional<Rect>{Rect{left, top, right - left,
                                         bottom - top}}
               : std::nullopt;
}

void Canvas::blank_at(std::size_t index) {
    cells_[index] = Cell::blank();
    touch(index);
}

void Canvas::set_cell(Point p, Cell c) {
    if (!in_bounds(p)) {
        throw std::out_of_range("avui::Canvas::set_cell: point outside canvas");
    }
    const std::size_t idx = index_of(p);

    // Footprint integrity (AVUI-REN-002): painting over either half of an old
    // wide grapheme clears both halves, so no ghost glyph can survive.
    if (cells_[idx].continuation && p.x > 0) {
        blank_at(idx - 1); // old lead to the left
    }
    if (cells_[idx].width == 2 && p.x + 1 < size_.width) {
        blank_at(idx + 1); // old continuation to the right
    }

    if (c.width == 2) {
        if (p.x + 1 >= size_.width) {
            return; // no room for the continuation: drop the write
        }
        if (cells_[idx + 1].width == 2 && p.x + 2 < size_.width) {
            blank_at(idx + 2); // footprint of the wide grapheme we half-cover
        }
        c.continuation = false;
        cells_[idx] = std::move(c);
        cells_[idx + 1] = Cell::wide_continuation(cells_[idx].style);
        touch(idx);
        touch(idx + 1);
        return;
    }

    // Normalize single-column writes.
    c.width = 1;
    c.continuation = false;
    if (c.grapheme.empty()) {
        c.grapheme = " ";
    }
    cells_[idx] = std::move(c);
    touch(idx);
}

void Canvas::clear(const Style& style) {
    Cell blank = Cell::blank();
    blank.style = style;
    for (auto& c : cells_) {
        c = blank;
    }
    std::fill(touched_.begin(), touched_.end(), true);
}

void Canvas::merge_style(const Style& style) {
    for (Cell& cell : cells_) {
        cell.style = cell.style.merge(style);
    }
}

Painter::Painter(Canvas& canvas, Rect clip, PainterMode mode)
    : canvas_(&canvas), origin_(clip.origin),
      clip_(bounded_intersection(
          clip,
          Rect{0, 0, canvas.size().width, canvas.size().height})),
      mode_(mode) {}

Painter::Painter(Canvas& canvas, Rect clip, Point origin, PainterMode mode)
    : canvas_(&canvas), origin_(origin),
      clip_(bounded_intersection(
          clip,
          Rect{0, 0, canvas.size().width, canvas.size().height})),
      mode_(mode) {}

Painter Painter::sub_painter(Rect clip_rect) const {
    // Same canvas, same origin, clip narrowed (AVUI-REN-004 clip chain).
    return Painter(*canvas_, bounded_intersection(clip_rect, clip_), origin_,
                   mode_);
}

Painter Painter::local_painter(Rect clip_rect) const {
    const Rect local_clip = bounded_intersection(clip_rect, clip_);
    return Painter(*canvas_, local_clip, local_clip.origin, mode_);
}

void Painter::absorb_dropped(std::uint64_t n) {
    if (n > std::numeric_limits<std::uint64_t>::max() - dropped_) {
        dropped_ = std::numeric_limits<std::uint64_t>::max();
        return;
    }
    dropped_ += n;
}

void Painter::violation(std::uint64_t count, const char* operation) {
    if (mode_ == PainterMode::Strict) {
        throw PaintError(std::string("avui::Painter::") + operation +
                         ": paint outside bounded clip");
    }
    absorb_dropped(count);
}

void Painter::put(Point rel, std::string grapheme, std::uint8_t width,
                  const Style& style) {
    if (width == 0 || width > 2 || grapheme.empty()) {
        violation(1, "put");
        return;
    }
    const std::int64_t px = static_cast<std::int64_t>(origin_.x) + rel.x;
    const std::int64_t py = static_cast<std::int64_t>(origin_.y) + rel.y;
    // The full footprint [p.x, p.x + width) must lie inside the clip; a wide
    // grapheme is never split by clipping (AVUI-TXT-005 truncation rule).
    if (px < clip_.left() || py < clip_.top() ||
        px + width > clip_.right() || py + 1 > clip_.bottom()) {
        violation(1, "put");
        return;
    }
    const Point p{static_cast<std::int32_t>(px),
                  static_cast<std::int32_t>(py)};
    Cell c;
    c.grapheme = std::move(grapheme);
    c.width = width;
    c.style = style;
    // The style-span hyperlink bridge (AVUI-REN-002): a run painted under
    // a linked Style carries its URI per cell, so widgets that merge span
    // styles into paint styles emit links with no widget-side changes.
    if (style.link.has_value()) {
        c.link = style.link->uri;
    }
    canvas_->set_cell(p, std::move(c));
}

void Painter::write_text(Point rel, std::string_view utf8, const Style& style,
                         const text::TextPolicy& policy) {
    // UAX #29 segmentation before measurement (AVUI-TXT-001, AVUI-DOM-005);
    // clusters never split, wide footprints are painted atomically via put().
    std::int64_t x = rel.x;
    for (const text::GraphemeCluster& c : text::grapheme_clusters(utf8)) {
        const std::string_view g = utf8.substr(c.byte_offset, c.byte_length);
        std::uint8_t w = text::grapheme_width(g, policy);
        if (w == 0) {
            w = 1; // lone zero-width cluster: give it a cell, stay visible
        }
        if (x < std::numeric_limits<std::int32_t>::min() ||
            x > std::numeric_limits<std::int32_t>::max()) {
            violation(1, "write_text");
        } else {
            put(Point{static_cast<std::int32_t>(x), rel.y}, std::string(g), w,
                style);
        }
        x += w;
    }
}

void Painter::fill(Rect rel, const Style& style) {
    const std::uint64_t requested =
        static_cast<std::uint64_t>(rel.size.width) *
        static_cast<std::uint64_t>(rel.size.height);
    if (requested == 0) {
        return;
    }

    // Compute in 64 bits: a relative origin plus the painter origin can exceed
    // int32 even though both inputs are individually valid.
    const std::int64_t left =
        static_cast<std::int64_t>(origin_.x) + rel.origin.x;
    const std::int64_t top =
        static_cast<std::int64_t>(origin_.y) + rel.origin.y;
    const std::int64_t right = left + rel.size.width;
    const std::int64_t bottom = top + rel.size.height;
    const std::int64_t clipped_left = std::max<std::int64_t>(left, clip_.left());
    const std::int64_t clipped_top = std::max<std::int64_t>(top, clip_.top());
    const std::int64_t clipped_right =
        std::min<std::int64_t>(right, clip_.right());
    const std::int64_t clipped_bottom =
        std::min<std::int64_t>(bottom, clip_.bottom());
    const std::uint64_t painted =
        clipped_right > clipped_left && clipped_bottom > clipped_top
            ? static_cast<std::uint64_t>(clipped_right - clipped_left) *
                  static_cast<std::uint64_t>(clipped_bottom - clipped_top)
            : 0;
    if (painted != requested) {
        violation(requested - painted, "fill");
    }

    for (std::int64_t y = clipped_top; y < clipped_bottom; ++y) {
        for (std::int64_t x = clipped_left; x < clipped_right; ++x) {
            Cell c = Cell::blank();
            c.style = style;
            canvas_->set_cell(Point{static_cast<std::int32_t>(x),
                                    static_cast<std::int32_t>(y)},
                              std::move(c));
        }
    }
}

void Painter::clear(const Style& style) {
    // Clear is defined over the already-bounded effective clip, so it cannot
    // itself be an out-of-bounds request even when the original painter
    // origin was at an int32 extreme.
    for (std::int32_t y = clip_.top(); y < clip_.bottom(); ++y) {
        for (std::int32_t x = clip_.left(); x < clip_.right(); ++x) {
            Cell cell = Cell::blank();
            cell.style = style;
            canvas_->set_cell(Point{x, y}, std::move(cell));
        }
    }
}

} // namespace avui
