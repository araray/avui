// Unicode-data provider seam: ICU selection (AVUI_UNICODE=icu). Property
// data comes from the system ICU common library (icu-uc) found at configure
// time; ICU supplies property VALUES only — the UAX #29 segmentation state
// machine and the UAX #11 width rules remain AVUI's own code (see
// grapheme.cpp/width.cpp), so behavior conforms to AVUI's documented tables
// (AVUI-CPP-015, [SRC-C D-22]). ICU reads its installed data files only; no
// runtime data download ever occurs.
//
// Selection guard: this translation unit is active only when
// AVUI_UNICODE_ICU is defined; without the define it compiles empty so
// ucd_bundled.cpp owns the provider symbols and no ICU header or symbol is
// referenced anywhere in a bundled build.
//
// UCD version drift: when ICU's UCD version differs from the pinned bundled
// reference (15.1.0), property values legitimately differ for code points
// whose data changed between the two UCD releases. Those deviations are
// data-driven only and must be declared in
// cpp/tests/text/data/unicode_icu_deviations.json. Notably, InCB (UAX #29
// GB9c) exists only from ICU 74 (UCD 15.1) onward; older ICU reports
// Linker/Consonant as false, reproducing pre-15.1 behavior.
#include "ucd.hpp"

#ifdef AVUI_UNICODE_ICU

#include <unicode/uchar.h>
#include <unicode/uvernum.h>

#include <cstdio>

namespace avui::text::ucd {

namespace {

tables::GraphemeBreak map_grapheme_break(int value) {
    using tables::GraphemeBreak;
    switch (static_cast<UGraphemeClusterBreak>(value)) {
    case U_GCB_CR:
        return GraphemeBreak::CR;
    case U_GCB_LF:
        return GraphemeBreak::LF;
    case U_GCB_CONTROL:
        return GraphemeBreak::Control;
    case U_GCB_EXTEND:
        return GraphemeBreak::Extend;
    case U_GCB_ZWJ:
        return GraphemeBreak::ZWJ;
    case U_GCB_REGIONAL_INDICATOR:
        return GraphemeBreak::RegionalIndicator;
    case U_GCB_PREPEND:
        return GraphemeBreak::Prepend;
    case U_GCB_SPACING_MARK:
        return GraphemeBreak::SpacingMark;
    case U_GCB_L:
        return GraphemeBreak::L;
    case U_GCB_V:
        return GraphemeBreak::V;
    case U_GCB_T:
        return GraphemeBreak::T;
    case U_GCB_LV:
        return GraphemeBreak::LV;
    case U_GCB_LVT:
        return GraphemeBreak::LVT;
    case U_GCB_OTHER:
    default:
        return GraphemeBreak::Other;
    }
}

} // namespace

const char* unicode_version() {
    // Lazy, thread-safe (magic static); no work at library load time.
    static const char* const version = [] {
        UVersionInfo ucd;
        u_getUnicodeVersion(ucd);
        static char text[16];
        std::snprintf(text, sizeof(text), "%u.%u.%u", ucd[0], ucd[1], ucd[2]);
        return text;
    }();
    return version;
}

tables::GraphemeBreak grapheme_break(char32_t cp) {
    return map_grapheme_break(
        u_getIntPropertyValue(cp, UCHAR_GRAPHEME_CLUSTER_BREAK));
}

bool is_extended_pictographic(char32_t cp) {
    return u_hasBinaryProperty(cp, UCHAR_EXTENDED_PICTOGRAPHIC);
}

bool is_emoji_presentation(char32_t cp) {
    return u_hasBinaryProperty(cp, UCHAR_EMOJI_PRESENTATION);
}

bool is_eaw_wide(char32_t cp) {
    const UEastAsianWidth v = static_cast<UEastAsianWidth>(
        u_getIntPropertyValue(cp, UCHAR_EAST_ASIAN_WIDTH));
    return v == U_EA_WIDE || v == U_EA_FULLWIDTH;
}

bool is_eaw_ambiguous(char32_t cp) {
    return u_getIntPropertyValue(cp, UCHAR_EAST_ASIAN_WIDTH) ==
           U_EA_AMBIGUOUS;
}

bool is_zero_width(char32_t cp) {
    const UCharCategory gc = static_cast<UCharCategory>(u_charType(cp));
    return gc == U_NON_SPACING_MARK || gc == U_ENCLOSING_MARK ||
           gc == U_FORMAT_CHAR;
}

bool is_control(char32_t cp) {
    return u_charType(cp) == U_CONTROL_CHAR;
}

bool is_incb_linker(char32_t cp) {
#if U_ICU_VERSION_MAJOR_NUM >= 74
    return u_getIntPropertyValue(cp, UCHAR_INDIC_CONJUNCT_BREAK) == U_INCB_LINKER;
#else
    (void)cp; // InCB does not exist before UCD 15.1 (ICU 74).
    return false;
#endif
}

bool is_incb_consonant(char32_t cp) {
#if U_ICU_VERSION_MAJOR_NUM >= 74
    return u_getIntPropertyValue(cp, UCHAR_INDIC_CONJUNCT_BREAK) == U_INCB_CONSONANT;
#else
    (void)cp;
    return false;
#endif
}

bool is_incb_extend(char32_t cp) {
    // The bundled generator defines GB9c's ExtCccZwj class as InCB=Extend
    // plus ZWJ itself; mirror that here.
    if (cp == 0x200D) {
        return true;
    }
#if U_ICU_VERSION_MAJOR_NUM >= 74
    return u_getIntPropertyValue(cp, UCHAR_INDIC_CONJUNCT_BREAK) == U_INCB_EXTEND;
#else
    return false;
#endif
}

} // namespace avui::text::ucd

#endif // AVUI_UNICODE_ICU
