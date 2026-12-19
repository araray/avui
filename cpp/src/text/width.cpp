// Display width per UAX #11 + emoji rules (AVUI-TXT-001, AVUI-DOM-005).
// Unicode property data comes from the ucd:: provider seam (AVUI-CPP-015):
// the reviewed bundled UCD 15.1.0 tables by default, or system ICU property
// data when AVUI_UNICODE=icu. The width rules below are identical in both
// selections.
#include <avui/text/width.hpp>

#include <avui/text/grapheme.hpp>
#include <avui/text/utf8.hpp>

#include "ucd.hpp"

namespace avui::text {

namespace {
constexpr char32_t kVs15 = 0xFE0E; // text presentation selector
constexpr char32_t kVs16 = 0xFE0F; // emoji presentation selector
} // namespace

std::uint8_t code_point_width(char32_t cp, const TextPolicy& policy) {
    if (cp < 0x80) {
        // ASCII fast path; ASCII controls (Cc) are width 0 (they must have
        // been sanitized per render.control_policy already, AVUI-TXT-002).
        return ucd::is_control(cp) ? 0 : 1;
    }
    if (!policy.utf8 || policy.ascii_only) {
        return 1; // non-ASCII renders as '?' on such terminals (one cell)
    }
    if (ucd::is_zero_width(cp) || ucd::is_control(cp)) {
        return 0; // Mn/Me/Cf (incl. ZWJ, variation selectors) and Cc
    }
    // Emoji (Extended_Pictographic or Emoji_Presentation — the latter covers
    // regional-indicator flags) are gated by unicode.emoji_wide
    // (AVUI-TXT-001): on degraded terminals they render narrow even though
    // UAX #11 assigns most of them East_Asian_Width=W.
    if (ucd::is_extended_pictographic(cp) ||
        ucd::is_emoji_presentation(cp)) {
        if (policy.emoji_wide) {
            return 2;
        }
        if (ucd::is_eaw_ambiguous(cp)) {
            return policy.ambiguous_wide ? 2 : 1;
        }
        return 1;
    }
    if (ucd::is_eaw_wide(cp)) {
        return 2; // UAX #11 W/F
    }
    if (ucd::is_eaw_ambiguous(cp)) {
        return policy.ambiguous_wide ? 2 : 1; // unicode.ambiguous_width
    }
    return 1;
}

std::uint8_t grapheme_width(std::string_view cluster_utf8,
                            const TextPolicy& policy) {
    bool has_vs15 = false;
    bool has_vs16 = false;
    std::size_t i = 0;
    while (i < cluster_utf8.size()) {
        const DecodeResult r = decode_one(cluster_utf8, i);
        if (r.status != DecodeStatus::Ok) {
            i += r.status == DecodeStatus::Invalid ? r.length : 1;
            continue;
        }
        if (r.code_point == kVs15) {
            has_vs15 = true;
        } else if (r.code_point == kVs16) {
            has_vs16 = true;
        }
        i += r.length;
    }
    // Cluster width = max of the code-point widths (a grapheme occupies
    // zero, one, or two display cells, AVUI-DOM-005). VS15 forces text
    // presentation (emoji promotion off); VS16 requests emoji presentation
    // (covers keycap bases like '#' that are not themselves emoji).
    TextPolicy eff = policy;
    if (has_vs15) {
        eff.emoji_wide = false;
    }
    std::uint8_t width = 0;
    i = 0;
    while (i < cluster_utf8.size()) {
        const DecodeResult r = decode_one(cluster_utf8, i);
        const char32_t cp =
            r.status == DecodeStatus::Ok ? r.code_point : kReplacementChar;
        i += r.status == DecodeStatus::Ok ? r.length
                                          : (r.status == DecodeStatus::Invalid
                                                 ? r.length
                                                 : 1);
        const std::uint8_t w = code_point_width(cp, eff);
        if (w > width) {
            width = w;
        }
    }
    if (has_vs16 && !has_vs15 && policy.emoji_wide && policy.utf8 &&
        !policy.ascii_only && width > 0) {
        width = 2;
    }
    return width;
}

std::uint32_t text_width(std::string_view utf8, const TextPolicy& policy) {
    std::uint32_t total = 0;
    for (const GraphemeCluster& c : grapheme_clusters(utf8)) {
        total += grapheme_width(utf8.substr(c.byte_offset, c.byte_length),
                                policy);
    }
    return total;
}

std::vector<GraphemeSpan> grapheme_spans(std::string_view utf8,
                                        const TextPolicy& policy) {
    const std::vector<GraphemeCluster> clusters = grapheme_clusters(utf8);
    std::vector<GraphemeSpan> out;
    out.reserve(clusters.size());
    for (const GraphemeCluster& c : clusters) {
        GraphemeSpan span;
        span.byte_offset = c.byte_offset;
        span.byte_length = c.byte_length;
        span.width = grapheme_width(utf8.substr(c.byte_offset, c.byte_length),
                                    policy);
        out.push_back(span);
    }
    return out;
}

} // namespace avui::text
