// AVUI text engine — untrusted-text sanitization (AVUI-TXT-002,
// AVUI-TXT-006; file 06 §7 pipeline stage). Text arriving from providers,
// files, or the network is untrusted terminal input: ANSI/escape sequences
// are stripped by default, OSC sequences are ALWAYS stripped and never
// interpreted (DS:SEC-011), tabs are expanded at decode time with the
// default tab width 8 (never at paint time), and remaining control
// characters are rendered per render.control_policy (U+FFFD or ^X
// notation). Ill-formed UTF-8 is replaced with U+FFFD (maximal subparts).
//
// The explicit per-view SGR opt-in is `sanitize_sgr` in
// `styled_sanitize.hpp`; sanitize() deliberately keeps no such switch.
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstdint>
#include <string>
#include <string_view>

namespace avui::text {

// render.control_policy (AVUI-TXT-002).
enum class ControlPolicy {
    ReplacementChar, // control chars render as U+FFFD
    CaretNotation,   // C0 controls render as ^@..^_, DEL as ^?; C1 (which has
                     // no caret form) still renders as U+FFFD
    Drop,            // remove controls entirely (editor/paste admission)
};

struct SanitizeOptions {
    ControlPolicy control = ControlPolicy::ReplacementChar;
    std::uint8_t tab_width = 8; // decode-time expansion (AVUI-TXT-002)
    // The display pipeline expands tabs by default. Editors may preserve a
    // literal tab through admission and let TextBuffer perform the ordinary
    // decode-time expansion when it materializes the line.
    bool preserve_tabs = false;
};

// Sanitize one untrusted byte string into display-safe UTF-8:
//   * ill-formed UTF-8 -> U+FFFD per ill-formed subpart
//   * ESC-initiated ANSI sequences (CSI, DCS, SOS/PM/APC, charset/designate)
//     are stripped; OSC (ESC ] … BEL|ST) is ALWAYS stripped, including when
//     unterminated (consumes to end of input)
//   * '\t' expands to spaces up to the next multiple of tab_width, tracked in
//     display cells since the last '\n'
//   * '\n' is kept (line structure); all other C0 controls, DEL, and C1
//     controls are replaced per SanitizeOptions::control
// Incomplete escape sequences at end of input are stripped (dropped).
// Width tracking for tab expansion uses the default TextPolicy (narrow
// ambiguous, emoji wide); mixed-width tab stops are approximate by design —
// exact cell math belongs to layout (§5.3.3).
std::string sanitize(std::string_view bytes, const SanitizeOptions& opts = {});

} // namespace avui::text
