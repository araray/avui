// AVUI too-small-terminal fallback (§5.4.4, AVUI-LAY-007): when the terminal
// falls below `layout.min_size` (default 20x5) the runtime suspends normal
// painting and centers a too-small message instead; the application stays in
// control (input routing, emergency bindings, shutdown keep working) and
// normal rendering resumes with a full frame once the size recovers.
//
// This header owns the geometry/predicate half; the runtime suspension is
// the pipeline's opt-in branch (render/pipeline, PipelineConfig::min_size)
// and input-side concerns are the runtime's (M2d).
#pragma once

#include <cstdint>
#include <string_view>

#include <avui/core/geometry.hpp>

namespace avui::layout {

// `layout.min_size` default (AVUI-LAY-007; D01:LAY-014/015). Not constexpr:
// Size's constructor validates (throws on negative dimensions).
inline const Size kDefaultMinSize{20, 5};

// True when the viewport is strictly below the configured minimum in either
// dimension — 19x5 and 20x4 fall back, 20x5 renders normally.
inline bool below_min_size(Size viewport, Size min_size = kDefaultMinSize) {
    return viewport.width < min_size.width || viewport.height < min_size.height;
}

// The fallback message (spec pins the centered presentation, not the text).
inline constexpr std::string_view kTooSmallMessage = "terminal too small";

// Centered placement of a message of `message_width` cells, clipped to the
// viewport (a viewport narrower than the message shows the middle slice).
// Empty when the viewport cannot show even one cell.
inline Rect centered_message_rect(Size viewport, std::int32_t message_width) {
    if (viewport.width < 1 || viewport.height < 1 || message_width < 1) {
        return Rect{Point{0, 0}, Size{0, 0}};
    }
    const std::int32_t w = message_width < viewport.width ? message_width
                                                          : viewport.width;
    const std::int32_t x = (viewport.width - w) / 2;
    const std::int32_t y = (viewport.height - 1) / 2;
    return Rect{Point{x, y}, Size{w, 1}};
}

} // namespace avui::layout
