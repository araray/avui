// AVUI render DamageSet — the bounded set of screen-space rectangles needing
// repaint, computed after clipping (AVUI-REN-010; Table 3.1).
// Constants (AVUI-REN-010):
//   - at most `damage.max_rects` = K = 16 rectangles;
//   - an incoming rect merges with an existing one when the bounding-box union
//     area is at most 1.25x the sum of the separate areas;
//   - the set promotes to full-frame damage when a merge would exceed K, when
//     total damaged area exceeds 60% of the viewport, on a geometry-epoch bump
//     (AVUI-BCK-011), or on a theme change (AVUI-STY-007).
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstdint>
#include <memory>
#include <vector>

#include <avui/core/geometry.hpp>

namespace avui {

class DamageSet {
public:
    static constexpr std::size_t kMaxRects = 16; // damage.max_rects (K)
    // Merge threshold 1.25 and promotion threshold 60% are expressed with
    // integer ratios: merge when 4 * union <= 5 * combined; promote when
    // 100 * damaged > 60 * viewport.

    explicit DamageSet(Size viewport);
    DamageSet(const DamageSet& other);
    DamageSet& operator=(const DamageSet& other);
    DamageSet(DamageSet&& other) noexcept;
    DamageSet& operator=(DamageSet&& other) noexcept;

    Size viewport() const { return viewport_; }

    // Add a damaged rect in screen coordinates; it is clipped to the viewport
    // first (damage is computed after clipping, AVUI-REN-010). Empty rects are
    // ignored. May trigger merge or full-frame promotion.
    void add(Rect r);

    // Forced full-frame damage: geometry-epoch bump on resize settle
    // (AVUI-BCK-011) or theme change (AVUI-STY-007).
    void promote_full() { full_ = true; }

    bool full() const { return full_; }
    bool empty() const { return !full_ && rects_.empty(); }

    // The damage rectangles; exactly {viewport} when full.
    std::vector<Rect> rects() const;

    // Sum of rect areas (viewport area when full).
    std::int64_t damaged_area() const;

    void reset();

    // Lifetime-only token for queue callbacks that receive a non-owning
    // DamageSet pointer. Copies and moves get distinct object identities;
    // assignment preserves the target object's identity.
    std::weak_ptr<int> lifetime_token() const noexcept { return alive_; }

private:
    Size viewport_;
    std::vector<Rect> rects_;
    bool full_ = false;
    std::shared_ptr<int> alive_ = std::make_shared<int>(0);
};

} // namespace avui
