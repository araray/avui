// Shared easing corpus (AVUI-RUN-045).
//
// The 33 curves mirror the textual easing set, which itself derives from
// the easings.net canonical formulas. Both runtimes evaluate the same
// double-precision formulas, so the shared byte-stable corpus
// (cpp/tests/runtime/data/easing_corpus.jsonl) replays exactly across
// the Python and C++ realizations.
#pragma once

#include <cstddef>
#include <cstdint>
#include <string_view>

namespace avui {

// Named easing curves, in textual source order.
enum class Easing : std::uint8_t {
    None,
    Round,
    Linear,
    InSine,
    InOutSine,
    OutSine,
    InQuad,
    InOutQuad,
    OutQuad,
    InCubic,
    InOutCubic,
    OutCubic,
    InQuart,
    InOutQuart,
    OutQuart,
    InQuint,
    InOutQuint,
    OutQuint,
    InExpo,
    InOutExpo,
    OutExpo,
    InCirc,
    InOutCirc,
    OutCirc,
    InBack,
    InOutBack,
    OutBack,
    InElastic,
    InOutElastic,
    OutElastic,
    InBounce,
    InOutBounce,
    OutBounce,
};

inline constexpr Easing kDefaultEasing = Easing::InOutCubic;
inline constexpr std::size_t kEasingCount = 33;

// Corpus record key of one curve ("in_out_cubic" and so on).
const char* to_string(Easing easing);
// Parse a corpus key; returns false when the text is not a curve name.
bool easing_from_string(std::string_view text, Easing& out);

// Evaluate an easing curve at `progress` clamped to [0, 1].
double apply_easing(Easing easing, double progress);

} // namespace avui
