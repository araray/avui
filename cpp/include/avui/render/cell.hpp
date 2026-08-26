// AVUI render Cell — the atomic rendered unit (Schema 5.2, AVUI-REN-002;
// Table 3.1). One terminal display column carrying a grapheme cluster or a
// continuation marker, display width in {0,1,2}, resolved style, optional
// hyperlink and metadata. Wide graphemes occupy a lead Cell (width 2) plus a
// continuation Cell (width 0); Canvas enforces the atomic write/clear rule.
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstdint>
#include <optional>
#include <string>

#include <nlohmann/json.hpp>

#include <avui/render/style.hpp>

namespace avui {

struct Cell {
    std::string grapheme = " "; // one grapheme cluster; "" iff continuation
    std::uint8_t width = 1;     // 0 (continuation), 1, or 2
    bool continuation = false;  // true: continuation of the preceding lead cell
    Style style;                // resolved style for this frame
    std::optional<std::string> link; // OSC 8 target; unset unless the
                                     // capability profile advertises
                                     // output.hyperlinks (Schema 5.2)
    nlohmann::json meta;             // semantic hooks (role, row id); JSON or null

    // The default blank cell: one space, width 1, default style.
    static Cell blank() { return Cell{}; }

    // Lead cell of a wide grapheme (width 2).
    static Cell wide_lead(std::string g, const Style& s = Style{}) {
        Cell c;
        c.grapheme = std::move(g);
        c.width = 2;
        c.style = s;
        return c;
    }

    // Continuation cell following a wide lead.
    static Cell wide_continuation(const Style& s = Style{}) {
        Cell c;
        c.grapheme = "";
        c.width = 0;
        c.continuation = true;
        c.style = s;
        return c;
    }

    // Schema 5.2 well-formedness: width 0 iff continuation, and the grapheme
    // is empty iff the cell is a continuation.
    bool well_formed() const {
        if (width > 2) {
            return false;
        }
        if (continuation != (width == 0)) {
            return false;
        }
        return continuation == grapheme.empty();
    }
};

inline bool operator==(const Cell& a, const Cell& b) {
    return a.grapheme == b.grapheme && a.width == b.width &&
           a.continuation == b.continuation && a.style == b.style &&
           a.link == b.link && a.meta == b.meta;
}
inline bool operator!=(const Cell& a, const Cell& b) { return !(a == b); }

} // namespace avui
