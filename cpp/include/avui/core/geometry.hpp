// AVUI core geometry — named structs, half-open rects (AVUI-DOM-003).
// Backend-neutral: display cells only, no terminal I/O.
#pragma once

#include <cstdint>
#include <stdexcept>

namespace avui {

// Point{x, y}: x grows rightward, y grows downward, in display cells.
struct Point {
    std::int32_t x = 0;
    std::int32_t y = 0;
};

inline bool operator==(const Point& a, const Point& b) {
    return a.x == b.x && a.y == b.y;
}
inline bool operator!=(const Point& a, const Point& b) { return !(a == b); }

// Size{width, height}: negative resolved dimensions are invalid (AVUI-DOM-003).
struct Size {
    std::int32_t width = 0;
    std::int32_t height = 0;

    Size() = default;
    Size(std::int32_t w, std::int32_t h) : width(w), height(h) {
        if (w < 0 || h < 0) {
            throw std::invalid_argument("avui::Size: negative dimensions are invalid");
        }
    }
};

inline bool operator==(const Size& a, const Size& b) {
    return a.width == b.width && a.height == b.height;
}
inline bool operator!=(const Size& a, const Size& b) { return !(a == b); }

// Half-open rectangle: [x, x+width) by [y, y+height). Zero-sized rects are
// empty: they are neither painted nor hit-tested (AVUI-DOM-003).
struct Rect {
    Point origin;
    Size size;

    Rect() = default;
    Rect(Point o, Size s) : origin(o), size(s) {}
    Rect(std::int32_t x, std::int32_t y, std::int32_t w, std::int32_t h)
        : origin{x, y}, size(w, h) {}

    std::int32_t left() const { return origin.x; }
    std::int32_t top() const { return origin.y; }
    // Exclusive edges of the half-open region.
    std::int32_t right() const { return origin.x + size.width; }
    std::int32_t bottom() const { return origin.y + size.height; }

    bool empty() const { return size.width == 0 || size.height == 0; }

    bool contains(Point p) const {
        return !empty() && p.x >= left() && p.x < right() && p.y >= top() &&
               p.y < bottom();
    }

    bool contains(const Rect& r) const {
        if (r.empty()) {
            return contains(r.origin);
        }
        return !empty() && r.left() >= left() && r.right() <= right() &&
               r.top() >= top() && r.bottom() <= bottom();
    }

    bool intersects(const Rect& r) const {
        return !empty() && !r.empty() && left() < r.right() &&
               r.left() < right() && top() < r.bottom() && r.top() < bottom();
    }

    // Intersection; the empty rect at the clamped origin when disjoint.
    Rect intersection(const Rect& r) const {
        const std::int32_t nx = left() > r.left() ? left() : r.left();
        const std::int32_t ny = top() > r.top() ? top() : r.top();
        const std::int32_t nr = right() < r.right() ? right() : r.right();
        const std::int32_t nb = bottom() < r.bottom() ? bottom() : r.bottom();
        if (nr <= nx || nb <= ny) {
            return Rect{Point{nx, ny}, Size{0, 0}};
        }
        return Rect{Point{nx, ny}, Size{nr - nx, nb - ny}};
    }
};

inline bool operator==(const Rect& a, const Rect& b) {
    return a.origin == b.origin && a.size == b.size;
}
inline bool operator!=(const Rect& a, const Rect& b) { return !(a == b); }

} // namespace avui
