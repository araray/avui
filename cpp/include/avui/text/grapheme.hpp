// AVUI text engine — UAX #29 extended grapheme cluster segmentation
// (AVUI-TXT-001, AVUI-DOM-005). Segmentation happens before any measurement;
// bytes and code points are never units of layout. Covers GB1–GB999 over the
// Unicode data provider selected by AVUI_UNICODE (AVUI-CPP-015; see
// unicode_impl.hpp): the reviewed bundled Unicode 15.1.0 tables by default,
// or system ICU property data with AVUI_UNICODE=icu. Rules covered include
// Hangul L/V/T/LV/LVT, Extend, ZWJ/Extended_Pictographic emoji sequences
// (GB11), SpacingMark, Prepend, regional-indicator pairs (GB12/13), and
// GB9c Indic conjuncts where the provider's UCD supports them.
// Conformance-validated against the full GraphemeBreakTest.txt corpus (see
// cpp/tests/text/test_text_grapheme.cpp).
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstddef>
#include <string_view>
#include <vector>

namespace avui::text {

// One extended grapheme cluster as a byte range into the source string.
struct GraphemeCluster {
    std::size_t byte_offset = 0;
    std::size_t byte_length = 0;
};

// Segment `utf8` into extended grapheme clusters. Ill-formed UTF-8 is
// decoded with U+FFFD substitution (maximal subparts), each replacement
// forming its own cluster; callers handling untrusted input should normally
// sanitize first (AVUI-TXT-006) and pass well-formed text.
std::vector<GraphemeCluster> grapheme_clusters(std::string_view utf8);

// Number of extended grapheme clusters in `utf8`.
std::size_t grapheme_count(std::string_view utf8);

// Convenience: the cluster ranges as string_views into `utf8` (same order
// and count as grapheme_clusters()).
std::vector<std::string_view> graphemes(std::string_view utf8);

} // namespace avui::text
