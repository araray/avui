// Unicode-data provider seam: bundled selection (AVUI_UNICODE=bundled, the
// default). Delegates to the reviewed, generated UCD 15.1.0 tables of
// unicode_tables.hpp; links no external Unicode library and reads no runtime
// data (AVUI-CPP-015, [SRC-C D-22]).
//
// Selection guard: this translation unit is active unless AVUI_UNICODE_ICU
// is defined; with the define it compiles empty so ucd_icu.cpp owns the
// provider symbols.
#include "ucd.hpp"

#ifndef AVUI_UNICODE_ICU

#include <avui/text/unicode_impl.hpp>

#include <string_view>

namespace avui::text::ucd {

const char* unicode_version() {
    static_assert(std::string_view(tables::kUnicodeVersion) ==
                      std::string_view(kPinnedUnicodeVersion),
                  "bundled table version must match the pinned reference");
    return tables::kUnicodeVersion;
}

tables::GraphemeBreak grapheme_break(char32_t cp) {
    return tables::grapheme_break(cp);
}

bool is_extended_pictographic(char32_t cp) {
    return tables::is_extended_pictographic(cp);
}

bool is_emoji_presentation(char32_t cp) {
    return tables::is_emoji_presentation(cp);
}

bool is_eaw_wide(char32_t cp) {
    return tables::is_eaw_wide(cp);
}

bool is_eaw_ambiguous(char32_t cp) {
    return tables::is_eaw_ambiguous(cp);
}

bool is_zero_width(char32_t cp) {
    return tables::is_zero_width(cp);
}

bool is_control(char32_t cp) {
    return tables::is_control(cp);
}

bool is_incb_linker(char32_t cp) {
    return tables::is_incb_linker(cp);
}

bool is_incb_consonant(char32_t cp) {
    return tables::is_incb_consonant(cp);
}

bool is_incb_extend(char32_t cp) {
    return tables::is_incb_extend(cp);
}

} // namespace avui::text::ucd

#endif // AVUI_UNICODE_ICU
