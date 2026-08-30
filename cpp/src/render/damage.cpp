// DamageSet coalescing (AVUI-REN-010; worked example in spec §5.2.6).
#include <avui/render/damage.hpp>

#include <utility>

namespace avui {
namespace {

std::int64_t area(const Rect& r) {
    return static_cast<std::int64_t>(r.size.width) *
           static_cast<std::int64_t>(r.size.height);
}

// Bounding-box union of two rects (the "union" of the merge test).
Rect bbox_union(const Rect& a, const Rect& b) {
    const std::int32_t x = a.left() < b.left() ? a.left() : b.left();
    const std::int32_t y = a.top() < b.top() ? a.top() : b.top();
    const std::int32_t r = a.right() > b.right() ? a.right() : b.right();
    const std::int32_t bt = a.bottom() > b.bottom() ? a.bottom() : b.bottom();
    return Rect{x, y, r - x, bt - y};
}

// Merge test (AVUI-REN-010): union area at most 1.25x the summed areas,
// in integer form: 4 * union <= 5 * (a + b).
bool mergeable(const Rect& a, const Rect& b) {
    const Rect u = bbox_union(a, b);
    return 4 * area(u) <= 5 * (area(a) + area(b));
}

} // namespace

DamageSet::DamageSet(Size viewport) : viewport_(viewport) {}

DamageSet::DamageSet(const DamageSet& other)
    : viewport_(other.viewport_), rects_(other.rects_), full_(other.full_) {}

DamageSet& DamageSet::operator=(const DamageSet& other) {
    if (this != &other) {
        viewport_ = other.viewport_;
        rects_ = other.rects_;
        full_ = other.full_;
    }
    return *this;
}

DamageSet::DamageSet(DamageSet&& other) noexcept
    : viewport_(other.viewport_), rects_(std::move(other.rects_)),
      full_(other.full_) {}

DamageSet& DamageSet::operator=(DamageSet&& other) noexcept {
    if (this != &other) {
        viewport_ = other.viewport_;
        rects_ = std::move(other.rects_);
        full_ = other.full_;
    }
    return *this;
}

void DamageSet::add(Rect r) {
    if (full_) {
        return;
    }
    r = r.intersection(Rect{0, 0, viewport_.width, viewport_.height});
    if (r.empty()) {
        return;
    }

    // Greedy cascading merge against the first mergeable rect, preserving
    // insertion order (matches the worked example of §5.2.6).
    bool merged = false;
    for (std::size_t i = 0; i < rects_.size() && !merged; ++i) {
        if (!mergeable(rects_[i], r)) {
            continue;
        }
        rects_[i] = bbox_union(rects_[i], r);
        // Cascade: the merged rect may now be mergeable with others.
        for (std::size_t j = 0; j < rects_.size();) {
            if (j != i && mergeable(rects_[i], rects_[j])) {
                rects_[i] = bbox_union(rects_[i], rects_[j]);
                rects_.erase(rects_.begin() + static_cast<std::ptrdiff_t>(j));
                if (j < i) {
                    --i;
                }
            } else {
                ++j;
            }
        }
        merged = true;
    }
    if (!merged) {
        if (rects_.size() >= kMaxRects) {
            // A merge would exceed K = 16 rectangles (AVUI-REN-010).
            full_ = true;
            rects_.clear();
            return;
        }
        rects_.push_back(r);
    }

    // Promotion when total damaged area exceeds 60% of the viewport.
    const std::int64_t vp = static_cast<std::int64_t>(viewport_.width) *
                            static_cast<std::int64_t>(viewport_.height);
    if (vp > 0 && 100 * damaged_area() > 60 * vp) {
        full_ = true;
        rects_.clear();
    }
}

std::vector<Rect> DamageSet::rects() const {
    if (full_) {
        return {Rect{0, 0, viewport_.width, viewport_.height}};
    }
    return rects_;
}

std::int64_t DamageSet::damaged_area() const {
    if (full_) {
        return static_cast<std::int64_t>(viewport_.width) *
               static_cast<std::int64_t>(viewport_.height);
    }
    std::int64_t total = 0;
    for (const auto& r : rects_) {
        total += area(r);
    }
    return total;
}

void DamageSet::reset() {
    rects_.clear();
    full_ = false;
}

} // namespace avui
