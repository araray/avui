// Unicode-data provider seam (AVUI-CPP-015, [SRC-C D-22]). grapheme.cpp and
// width.cpp consume ONLY this interface; exactly one provider is active per
// build:
//
//   * ucd_bundled.cpp — the reviewed bundled UCD 15.1.0 tables
//     (unicode_tables.hpp). Active unless AVUI_UNICODE_ICU is defined.
//   * ucd_icu.cpp — system ICU property APIs. Active when AVUI_UNICODE_ICU
//     is defined (AVUI_UNICODE=icu).
//
// Both files may appear in every source list: each compiles to an empty
// translation unit when its selection is inactive, so the build option
// (compile definition) alone performs the selection. The GraphemeBreak
// vocabulary stays shared (values pinned by scripts/gen_unicode_tables.py)
// so grapheme.cpp's UAX #29 state machine is byte-identical across
// providers; only the property source changes.
#pragma once

#include "unicode_tables.hpp" // shared tables::GraphemeBreak vocabulary

namespace avui::text::ucd {

// UCD version of the active provider ("15.1.0" bundled; ICU's data version
// in ICU mode).
const char* unicode_version();

tables::GraphemeBreak grapheme_break(char32_t cp);
bool is_extended_pictographic(char32_t cp);
bool is_emoji_presentation(char32_t cp);
// East_Asian_Width W or F (UAX #11: 2 display cells).
bool is_eaw_wide(char32_t cp);
// East_Asian_Width A (unicode.ambiguous_width policy).
bool is_eaw_ambiguous(char32_t cp);
// General_Category Mn/Me/Cf (zero display width; includes ZWJ, variation
// selectors, format chars).
bool is_zero_width(char32_t cp);
// General_Category Cc.
bool is_control(char32_t cp);
// GB9c (Unicode 15.1) Indic-conjunct classes. InCB=Extend includes U+200D
// ZWJ per the bundled generator (ExtCccZwj). ICU builds older than ICU 74
// (UCD < 15.1) report false for Linker/Consonant — a declared deviation of
// the ICU selection, recorded in unicode_icu_deviations.json.
bool is_incb_linker(char32_t cp);
bool is_incb_consonant(char32_t cp);
bool is_incb_extend(char32_t cp);

} // namespace avui::text::ucd
