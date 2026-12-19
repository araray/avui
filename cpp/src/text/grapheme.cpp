// UAX #29 extended grapheme cluster segmentation (AVUI-TXT-001).
// Unicode property data comes from the ucd:: provider seam (AVUI-CPP-015):
// the reviewed bundled UCD 15.1.0 tables by default, or system ICU property
// data when AVUI_UNICODE=icu. The segmentation state machine below is
// identical in both selections.
#include <avui/text/grapheme.hpp>

#include <avui/text/utf8.hpp>

#include "ucd.hpp"

namespace avui::text {

namespace {

using tables::GraphemeBreak;

struct SegChar {
    char32_t cp;
    std::uint8_t len; // bytes in source
    GraphemeBreak gbp;
};

// Decode with U+FFFD substitution; each ill-formed subpart becomes one
// pseudo character with GraphemeBreak::Other (so GB999 breaks around it).
// The pseudo character's byte length is the subpart's true extent, so the
// accumulated byte offsets stay in lockstep with the source bytes (a
// truncated tail consumes one byte per step, matching decode_to_utf32).
std::vector<SegChar> decode_all(std::string_view utf8) {
    std::vector<SegChar> out;
    std::size_t i = 0;
    while (i < utf8.size()) {
        const DecodeResult r = decode_one(utf8, i);
        if (r.status == DecodeStatus::Ok) {
            out.push_back({r.code_point, r.length, ucd::grapheme_break(r.code_point)});
            i += r.length;
        } else {
            const std::uint8_t len =
                r.status == DecodeStatus::Invalid ? r.length : 1;
            out.push_back({kReplacementChar, len, GraphemeBreak::Other});
            i += len;
        }
    }
    return out;
}

bool is_break_between(const SegChar& prev, const SegChar& cur,
                      bool ri_odd_before, bool ext_pict_zwj,
                      bool incb_linker_seen) {
    const GraphemeBreak a = prev.gbp;
    const GraphemeBreak b = cur.gbp;
    // GB3
    if (a == GraphemeBreak::CR && b == GraphemeBreak::LF) {
        return false;
    }
    // GB4 / GB5
    if (a == GraphemeBreak::Control || a == GraphemeBreak::CR ||
        a == GraphemeBreak::LF || b == GraphemeBreak::Control ||
        b == GraphemeBreak::CR || b == GraphemeBreak::LF) {
        return true;
    }
    // GB6
    if (a == GraphemeBreak::L &&
        (b == GraphemeBreak::L || b == GraphemeBreak::V ||
         b == GraphemeBreak::LV || b == GraphemeBreak::LVT)) {
        return false;
    }
    // GB7
    if ((a == GraphemeBreak::LV || a == GraphemeBreak::V) &&
        (b == GraphemeBreak::V || b == GraphemeBreak::T)) {
        return false;
    }
    // GB8
    if ((a == GraphemeBreak::LVT || a == GraphemeBreak::T) &&
        b == GraphemeBreak::T) {
        return false;
    }
    // GB9
    if (b == GraphemeBreak::Extend || b == GraphemeBreak::ZWJ) {
        return false;
    }
    // GB9a
    if (b == GraphemeBreak::SpacingMark) {
        return false;
    }
    // GB9b
    if (a == GraphemeBreak::Prepend) {
        return false;
    }
    // GB9c (Unicode 15.1): InCB=Consonant [Linker Extend]* Linker
    // [Linker Extend]* × InCB=Consonant (`incb_linker_seen` is true iff the
    // current cluster holds Consonant [Linker|Extend]* Linker
    // [Linker|Extend]* immediately before `cur`).
    if (incb_linker_seen && ucd::is_incb_consonant(cur.cp)) {
        return false;
    }
    // GB11: ExtPict Extend* ZWJ × ExtPict (`ext_pict_zwj` is true iff the
    // char before `cur` is a ZWJ preceded by ExtPict Extend*).
    if (ext_pict_zwj && ucd::is_extended_pictographic(cur.cp)) {
        return false;
    }
    // GB12 / GB13: do not break between RIs iff an odd number of RIs
    // precede `cur` in the current RI run (pairs glue together).
    if (a == GraphemeBreak::RegionalIndicator &&
        b == GraphemeBreak::RegionalIndicator) {
        return !ri_odd_before;
    }
    // GB999
    return true;
}

} // namespace

std::vector<GraphemeCluster> grapheme_clusters(std::string_view utf8) {
    const std::vector<SegChar> chars = decode_all(utf8);
    std::vector<GraphemeCluster> out;
    std::size_t byte_pos = 0;
    std::size_t run_start = 0; // byte offset of the current cluster
    bool ri_run_odd = false;   // odd count of RIs so far in the RI run
    bool ext_pict_seen = false; // last char was in ExtPict Extend* …
    bool prev_was_zwj_after_ext = false; // … followed by ZWJ (GB11 window)
    bool incb_consonant_seen = false; // InCB=Consonant seen in this cluster
    bool incb_linker_seen = false;    // … followed by Linker [Linker|Extend]*

    for (std::size_t k = 0; k < chars.size(); ++k) {
        const SegChar& cur = chars[k];
        if (k == 0) {
            // GB1: start of text.
        } else if (is_break_between(chars[k - 1], cur, ri_run_odd,
                                    prev_was_zwj_after_ext,
                                    incb_linker_seen)) {
            out.push_back({run_start, byte_pos - run_start});
            run_start = byte_pos;
            ri_run_odd = false;
            incb_consonant_seen = false;
            incb_linker_seen = false;
        }

        // Update RI-run parity (reset on any non-RI boundary context).
        if (cur.gbp == GraphemeBreak::RegionalIndicator) {
            ri_run_odd = !ri_run_odd;
        } else {
            ri_run_odd = false;
        }

        // Update the GB9c Indic-conjunct state.
        if (ucd::is_incb_consonant(cur.cp)) {
            incb_consonant_seen = true;
            incb_linker_seen = false;
        } else if (ucd::is_incb_linker(cur.cp)) {
            if (incb_consonant_seen) {
                incb_linker_seen = true;
            }
        } else if (ucd::is_incb_extend(cur.cp)) {
            // InCB=Extend / ZWJ: transparent to the consonant-linker run.
        } else {
            incb_consonant_seen = false;
            incb_linker_seen = false;
        }

        // Track the GB11 window: ExtPict (Extend)* ZWJ × ExtPict.
        if (cur.gbp == GraphemeBreak::ZWJ) {
            prev_was_zwj_after_ext = ext_pict_seen; // GB11 window opens
        } else {
            prev_was_zwj_after_ext = false;
            if (cur.gbp == GraphemeBreak::Extend && ext_pict_seen) {
                // Extend continues an ExtPict sequence; window stays open.
            } else {
                ext_pict_seen = ucd::is_extended_pictographic(cur.cp);
            }
        }

        byte_pos += cur.len;
    }
    if (!chars.empty()) {
        out.push_back({run_start, byte_pos - run_start});
    }
    return out;
}

std::size_t grapheme_count(std::string_view utf8) {
    return grapheme_clusters(utf8).size();
}

std::vector<std::string_view> graphemes(std::string_view utf8) {
    const std::vector<GraphemeCluster> clusters = grapheme_clusters(utf8);
    std::vector<std::string_view> out;
    out.reserve(clusters.size());
    for (const GraphemeCluster& c : clusters) {
        out.push_back(utf8.substr(c.byte_offset, c.byte_length));
    }
    return out;
}

} // namespace avui::text
