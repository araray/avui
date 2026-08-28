// Canvas + bounded Painter implementation (AVUI-REN-002/003/004).
#include <avui/render/canvas.hpp>

#include <algorithm>
#include <stdexcept>

#include <avui/text/grapheme.hpp>

namespace avui {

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

Painter::Painter(Canvas& canvas, Rect clip)
    : canvas_(&canvas), origin_(clip.origin),
      clip_(clip.intersection(Rect{0, 0, canvas.size().width, canvas.size().height})) {}

Painter::Painter(Canvas& canvas, Rect clip, Point origin)
    : canvas_(&canvas), origin_(origin),
      clip_(clip.intersection(Rect{0, 0, canvas.size().width, canvas.size().height})) {}

Painter Painter::sub_painter(Rect clip_rect) const {
    // Same canvas, same origin, clip narrowed (AVUI-REN-004 clip chain).
    return Painter(*canvas_, clip_.intersection(clip_rect), origin_);
}

void Painter::put(Point rel, std::string grapheme, std::uint8_t width,
                  const Style& style) {
    const Point p{origin_.x + rel.x, origin_.y + rel.y};
    if (width == 0 || width > 2 || grapheme.empty()) {
        ++dropped_; // continuations are written implicitly by width-2 leads
        return;
    }
    // The full footprint [p.x, p.x + width) must lie inside the clip; a wide
    // grapheme is never split by clipping (AVUI-TXT-005 truncation rule).
    const Rect footprint{p.x, p.y, width, 1};
    if (!clip_.contains(footprint)) {
        ++dropped_;
        return;
    }
    Cell c;
    c.grapheme = std::move(grapheme);
    c.width = width;
    c.style = style;
    canvas_->set_cell(p, std::move(c));
}

void Painter::write_text(Point rel, std::string_view utf8, const Style& style,
                         const text::TextPolicy& policy) {
    // UAX #29 segmentation before measurement (AVUI-TXT-001, AVUI-DOM-005);
    // clusters never split, wide footprints are painted atomically via put().
    std::int32_t x = rel.x;
    for (const text::GraphemeCluster& c : text::grapheme_clusters(utf8)) {
        const std::string_view g = utf8.substr(c.byte_offset, c.byte_length);
        std::uint8_t w = text::grapheme_width(g, policy);
        if (w == 0) {
            w = 1; // lone zero-width cluster: give it a cell, stay visible
        }
        put(Point{x, rel.y}, std::string(g), w, style);
        x += w;
    }
}

void Painter::fill(Rect rel, const Style& style) {
    const Rect abs_rect{origin_.x + rel.origin.x, origin_.y + rel.origin.y,
                        rel.size.width, rel.size.height};
    const Rect r = abs_rect.intersection(clip_);
    for (std::int32_t y = r.top(); y < r.bottom(); ++y) {
        for (std::int32_t x = r.left(); x < r.right(); ++x) {
            Cell c = Cell::blank();
            c.style = style;
            canvas_->set_cell(Point{x, y}, std::move(c));
        }
    }
}

void Painter::clear(const Style& style) {
    // A sub-painter retains its parent's origin while narrowing the clip,
    // so the clip's top-left is not necessarily relative coordinate {0,0}.
    fill(Rect{clip_.origin.x - origin_.x, clip_.origin.y - origin_.y,
              clip_.size.width, clip_.size.height},
         style);
}

} // namespace avui
