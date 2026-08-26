// Canvas + bounded Painter implementation (AVUI-REN-002/003/004).
#include <avui/render/canvas.hpp>

#include <stdexcept>

namespace avui {

Canvas::Canvas(Size size) : size_(size) {
    cells_.assign(static_cast<std::size_t>(size.width) *
                      static_cast<std::size_t>(size.height),
                  Cell::blank());
}

const Cell& Canvas::cell(Point p) const {
    if (!in_bounds(p)) {
        throw std::out_of_range("avui::Canvas::cell: point outside canvas");
    }
    return cells_[index_of(p)];
}

void Canvas::blank_at(std::size_t index) { cells_[index] = Cell::blank(); }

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
        return;
    }

    // Normalize single-column writes.
    c.width = 1;
    c.continuation = false;
    if (c.grapheme.empty()) {
        c.grapheme = " ";
    }
    cells_[idx] = std::move(c);
}

void Canvas::clear(const Style& style) {
    Cell blank = Cell::blank();
    blank.style = style;
    for (auto& c : cells_) {
        c = blank;
    }
}

Painter::Painter(Canvas& canvas, Rect clip)
    : canvas_(&canvas), origin_(clip.origin),
      clip_(clip.intersection(Rect{0, 0, canvas.size().width, canvas.size().height})) {}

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

void Painter::write_text(Point rel, const std::string& utf8, const Style& style) {
    // Provisional: decode code points, one grapheme each (TODO AVUI-TXT-001).
    std::int32_t x = rel.x;
    std::size_t i = 0;
    while (i < utf8.size()) {
        const auto lead = static_cast<unsigned char>(utf8[i]);
        std::size_t len = 1;
        char32_t cp = lead;
        if (lead < 0x80) {
            len = 1;
        } else if ((lead & 0xE0) == 0xC0) {
            len = 2;
            cp = lead & 0x1F;
        } else if ((lead & 0xF0) == 0xE0) {
            len = 3;
            cp = lead & 0x0F;
        } else if ((lead & 0xF8) == 0xF0) {
            len = 4;
            cp = lead & 0x07;
        }
        if (i + len > utf8.size()) {
            break; // truncated sequence: stop, do not paint partial input
        }
        for (std::size_t k = 1; k < len; ++k) {
            cp = (cp << 6) | (static_cast<unsigned char>(utf8[i + k]) & 0x3F);
        }
        const std::uint8_t w = provisional_cell_width(cp);
        put(Point{x, rel.y}, utf8.substr(i, len), w, style);
        x += w;
        i += len;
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
    fill(Rect{0, 0, clip_.size.width, clip_.size.height}, style);
}

} // namespace avui
