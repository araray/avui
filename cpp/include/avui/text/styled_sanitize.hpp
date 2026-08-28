// Explicit SGR-to-Style sanitization for designated text views
// (AVUI-TXT-006). OSC and every non-SGR escape sequence are always removed;
// the returned byte ranges refer only to display-safe UTF-8.
#pragma once

#include <cstddef>
#include <string>
#include <string_view>
#include <vector>

#include <avui/render/style.hpp>
#include <avui/text/sanitize.hpp>

namespace avui::text {

struct StyledTextSpan {
    std::size_t byte_offset = 0;
    std::size_t byte_length = 0;
    Style style;
};

struct StyledText {
    std::string text;
    std::vector<StyledTextSpan> spans;
};

// Parses the bounded SGR subset used by TextView: reset, the seven AVUI
// attributes, 16-color foreground/background, indexed color, and RGB color.
// Attribute/color reset codes restore the corresponding field from `base`.
StyledText sanitize_sgr(std::string_view bytes, const Style& base = {},
                        const SanitizeOptions& options = {});

} // namespace avui::text
