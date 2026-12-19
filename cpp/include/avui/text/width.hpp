// AVUI text engine — display width per UAX #11 + emoji rules (AVUI-TXT-001,
// AVUI-DOM-005). Widths are wcwidth-equivalent ([SRC-C D-22]) over the
// Unicode data provider selected by AVUI_UNICODE (AVUI-CPP-015; see
// unicode_impl.hpp): the reviewed bundled Unicode 15.1.0 tables by default,
// or system ICU property data with AVUI_UNICODE=icu:
//   * East_Asian_Width W/F                -> 2 cells
//   * East_Asian_Width A                  -> TextPolicy::ambiguous_wide ? 2 : 1
//   * Extended_Pictographic / Emoji_Presentation
//                                         -> emoji_wide ? 2 : narrow fallback
//   * Mn/Me/Cf (combining marks, ZWJ, variation selectors, format chars)
//                                         -> 0 cells (attach to the cluster)
//   * Cc control chars                    -> 0 (sanitize() replaces them per
//                                            render.control_policy before
//                                            display; AVUI-TXT-002)
//   * everything else                     -> 1 cell
// Cluster width rule (a grapheme occupies zero, one, or two cells,
// AVUI-DOM-005): the max of its code-point widths, promoted to 2 when the
// cluster requests emoji presentation (VS16 U+FE0F) under emoji_wide, and
// demoted away from emoji promotion by VS15 U+FE0E (text presentation).
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstdint>
#include <string_view>
#include <vector>

namespace avui::text {

// Width-relevant slice of the capability profile (Schema 5.1 unicode.*,
// Table 5.1) plus the render.ascii_only escape hatch (AVUI-TXT-003). Kept
// independent of backend::CapabilityProfile to avoid a render/backend
// dependency cycle; callers translate (e.g. Canvas/Painter in M1c, widget
// layer in M2).
struct TextPolicy {
    bool utf8 = true;           // unicode.utf8; false: non-ASCII -> '?'
    bool emoji_wide = true;     // unicode.emoji_wide (AVUI-TXT-001)
    bool ambiguous_wide = false; // unicode.ambiguous_width (narrow default)
    bool ascii_only = false;    // render.ascii_only (AVUI-TXT-003)
};

// One extended grapheme cluster as a byte range into the source bytes plus its
// display width — the record callers need to validate display width and
// fold at cluster boundaries (AVUI-TXT-001, AVUI-DOM-005).
struct GraphemeSpan {
    std::size_t byte_offset = 0;
    std::size_t byte_length = 0;
    std::uint8_t width = 0;     // display cells under the policy
};

// Width of a single code point in display cells: 0, 1, or 2. Control
// characters (Cc) report 0 — they must have been sanitized already.
std::uint8_t code_point_width(char32_t cp, const TextPolicy& policy = {});

// Width of one grapheme cluster (a byte range previously produced by
// grapheme_clusters(), or any well-formed cluster string) in display cells.
std::uint8_t grapheme_width(std::string_view cluster_utf8,
                            const TextPolicy& policy = {});

// Total display width of a string: sum of its cluster widths. Ill-formed
// UTF-8 decodes as U+FFFD clusters of width 1.
std::uint32_t text_width(std::string_view utf8, const TextPolicy& policy = {});

// Raw-byte grapheme segmentation with display widths (AVUI-TXT-001): one
// GraphemeSpan per extended grapheme cluster of `utf8`, carrying the
// cluster's byte range into the source bytes and its display width under
// `policy`. Ill-formed UTF-8 decodes with U+FFFD substitution of maximal
// subparts; each replacement is its own cluster spanning the subpart's
// bytes and measuring one cell. The spans are the single record a caller
// needs to validate display width (sum the widths, compare text_width)
// and to fold lines at cluster boundaries (cut at a span edge).
std::vector<GraphemeSpan> grapheme_spans(std::string_view utf8,
                                        const TextPolicy& policy = {});

} // namespace avui::text
