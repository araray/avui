// Unicode implementation selection tests (AVUI-CPP-015; task B05-U1).
// Mode-aware: compiled once per AVUI_UNICODE selection. Both modes must
// satisfy the same invariants; ICU mode additionally verifies its runtime
// consistency check and runs the shared GraphemeBreakTest.txt 15.1.0 corpus
// with only the deviations declared for its UCD version in
// data/unicode_icu_deviations.json (regenerate via compare_unicode_dumps.py
// --write).
// AVUI-TXT-008: pinned version, implementation info, deviation ledger.
#include <gtest/gtest.h>

#include <fstream>
#include <set>
#include <sstream>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/text/grapheme.hpp>
#include <avui/text/sanitize.hpp>
#include <avui/text/unicode_impl.hpp>
#include <avui/text/utf8.hpp>
#include <avui/text/width.hpp>

namespace {

using avui::text::TextPolicy;
using avui::text::UnicodeImplementation;

#ifdef AVUI_UNICODE_ICU
constexpr bool kIcuMode = true;
#else
constexpr bool kIcuMode = false;
#endif

TEST(UnicodeSelection, InfoDeclaresActiveSelection) {
    const auto& info = avui::text::unicode_implementation_info();
    if (kIcuMode) {
        EXPECT_EQ(info.implementation, UnicodeImplementation::Icu);
        EXPECT_EQ(info.name, "icu");
    } else {
        EXPECT_EQ(info.implementation, UnicodeImplementation::Bundled);
        EXPECT_EQ(info.name, "bundled");
    }
    EXPECT_FALSE(info.unicode_version.empty());
    EXPECT_FALSE(info.implementation_version.empty());
    EXPECT_FALSE(info.provenance.empty());
}

TEST(UnicodeSelection, BundledDeclaresPinnedVersionAndProvenance) {
    if (kIcuMode) {
        GTEST_SKIP() << "bundled-only provenance check";
    }
    const auto& info = avui::text::unicode_implementation_info();
    EXPECT_EQ(info.unicode_version,
              std::string_view(avui::text::kPinnedUnicodeVersion));
    EXPECT_EQ(info.implementation_version, "gen_unicode_tables.py");
    EXPECT_NE(info.provenance.find("scripts/gen_unicode_tables.py"),
              std::string_view::npos);
    EXPECT_NE(info.provenance.find("unicode.org/Public/15.1.0"),
              std::string_view::npos);
}

TEST(UnicodeSelection, IcuDeclaresDataProvenanceWithoutDownload) {
    if (!kIcuMode) {
        GTEST_SKIP() << "ICU-only provenance check";
    }
    const auto& info = avui::text::unicode_implementation_info();
    EXPECT_NE(info.provenance.find("ICU"), std::string_view::npos);
    EXPECT_NE(info.provenance.find("no runtime data download"),
              std::string_view::npos);
}

TEST(UnicodeSelection, VerifyRuntimePassesOnAConsistentInstall) {
    EXPECT_NO_THROW(avui::text::verify_unicode_runtime());
}

// Width/grapheme invariants that hold identically in every supported UCD
// version (14.0 through the pinned 15.1.0): both selections must agree on
// these regardless of the provider's data vintage.
TEST(UnicodeSelection, StableWidthInvariants) {
    using avui::text::code_point_width;
    using avui::text::grapheme_width;
    const TextPolicy def;
    EXPECT_EQ(code_point_width(U'a', def), 1);
    EXPECT_EQ(code_point_width(U'\t', def), 0); // Cc: sanitized before display
    EXPECT_EQ(code_point_width(0x4E00, def), 2);  // CJK (W)
    EXPECT_EQ(code_point_width(0xFF21, def), 2);  // fullwidth A (F)
    EXPECT_EQ(code_point_width(0x0301, def), 0);  // Mn
    EXPECT_EQ(code_point_width(0x200D, def), 0);  // ZWJ (Cf)
    EXPECT_EQ(code_point_width(0x1F600, def), 2); // Extended_Pictographic
    EXPECT_EQ(code_point_width(0x1F1E6, def), 2); // RI: Emoji_Presentation
    TextPolicy no_emoji = def;
    no_emoji.emoji_wide = false;
    EXPECT_EQ(code_point_width(0x1F600, no_emoji), 1);
    EXPECT_EQ(code_point_width(0x00A1, def), 1); // EAW A, narrow default
    TextPolicy ambig = def;
    ambig.ambiguous_wide = true;
    EXPECT_EQ(code_point_width(0x00A1, ambig), 2);
    TextPolicy ascii = def;
    ascii.ascii_only = true;
    EXPECT_EQ(code_point_width(0x4E00, ascii), 1);
    // VS16 promotes, VS15 demotes (AVUI-DOM-005 cluster rules).
    EXPECT_EQ(grapheme_width("#\xEF\xB8\x8F", def), 2);  // # VS16
    EXPECT_EQ(grapheme_width("\xF0\x9F\x98\x80\xEF\xB8\x8E", def), 1);
}

TEST(UnicodeSelection, StableGraphemeInvariants) {
    using avui::text::graphemes;
    EXPECT_EQ(graphemes("a\r\nb").size(), 3u);
    // ZWJ emoji sequence (GB11) is one cluster in every supported UCD.
    const std::string family =
        "\xF0\x9F\x91\xA8\xE2\x80\x8D\xF0\x9F\x91\xA9\xE2\x80\x8D"
        "\xF0\x9F\x91\xA7\xE2\x80\x8D\xF0\x9F\x91\xA6";
    EXPECT_EQ(graphemes(family).size(), 1u);
    // Regional-indicator pairs (GB12/13).
    const std::string ri = "\xF0\x9F\x87\xA6";
    EXPECT_EQ(graphemes(ri + ri + ri).size(), 2u);
}

// --- Shared corpus with declared deviations (AVUI-CPP-015 parity) ---

struct GbtCase {
    std::string text;
    std::vector<std::size_t> breaks;
    int line = 0;
};

bool parse_gbt_line(const std::string& line, GbtCase& out) {
    const std::string body = line.substr(0, line.find('#'));
    std::istringstream in(body);
    std::string tok;
    std::string text;
    std::vector<std::size_t> breaks;
    bool expect_boundary = true;
    while (in >> tok) {
        if (tok == "\xC3\xB7") {
            expect_boundary = true;
        } else if (tok == "\xC3\x97") {
            expect_boundary = false;
        } else {
            char32_t cp = 0;
            try {
                cp = static_cast<char32_t>(std::stoul(tok, nullptr, 16));
            } catch (...) {
                return false;
            }
            if (expect_boundary) {
                breaks.push_back(text.size());
            }
            avui::text::encode_one(cp, text);
            expect_boundary = false;
        }
    }
    if (text.empty()) {
        return false;
    }
    breaks.push_back(text.size());
    out.text = std::move(text);
    out.breaks = std::move(breaks);
    return true;
}

std::set<int> corpus_failures() {
    std::ifstream f(std::string(AVUI_TEXT_DATA_DIR) + "/GraphemeBreakTest.txt");
    EXPECT_TRUE(f.is_open());
    std::set<int> failures;
    std::string line;
    int lineno = 0;
    while (std::getline(f, line)) {
        ++lineno;
        GbtCase c;
        if (!parse_gbt_line(line, c)) {
            continue;
        }
        c.line = lineno;
        std::vector<std::size_t> got{0};
        for (const auto& cluster : avui::text::grapheme_clusters(c.text)) {
            got.push_back(cluster.byte_offset + cluster.byte_length);
        }
        if (got != c.breaks) {
            failures.insert(lineno);
        }
    }
    return failures;
}

std::set<int> declared_corpus_deviations(const nlohmann::json& deviations) {
    std::set<int> declared;
    const auto& info = avui::text::unicode_implementation_info();
    const std::string ucd(info.unicode_version);
    const auto& icu = deviations.at("icu");
    if (!icu.contains(ucd)) {
        ADD_FAILURE() << "no declared-deviation section for ICU UCD " << ucd
                      << "; regenerate with compare_unicode_dumps.py --write";
        return declared;
    }
    for (const auto& n : icu.at(ucd).at("grapheme_break_test_lines")) {
        declared.insert(n.get<int>());
    }
    return declared;
}

TEST(UnicodeSelection, GraphemeBreakTestCorpusWithDeclaredDeviationsOnly) {
    const std::set<int> failures = corpus_failures();
    if (!kIcuMode) {
        // The bundled selection implements the pinned UCD 15.1.0 exactly:
        // zero failures, no deviations possible.
        EXPECT_TRUE(failures.empty())
            << "bundled corpus failures at lines, first: "
            << (failures.empty() ? 0 : *failures.begin());
        return;
    }
    std::ifstream f(std::string(AVUI_TEXT_DATA_DIR) +
                    "/unicode_icu_deviations.json");
    ASSERT_TRUE(f.is_open());
    const nlohmann::json deviations = nlohmann::json::parse(f);
    EXPECT_EQ(deviations.at("reference_unicode_version"),
              avui::text::kPinnedUnicodeVersion);
    EXPECT_EQ(failures, declared_corpus_deviations(deviations))
        << "ICU corpus failures must equal the declared deviation set";
}

// Sanitization is shared code in both selections (escape stripping, tab
// expansion, control policy); only width-driven tab stops can deviate, and
// those follow the declared width deviations. Spot-check stable cases here.
TEST(UnicodeSelection, SanitizationStableAcrossSelections) {
    namespace text = avui::text;
    EXPECT_EQ(text::sanitize("plain \x1b[31mred\x1b[0m"), "plain red");
    // OSC is always stripped, even unterminated (DS:SEC-011).
    EXPECT_EQ(text::sanitize("a\x1b]8;;http://example\x07"), "a");
    // Ill-formed UTF-8 -> U+FFFD per maximal subpart.
    EXPECT_EQ(text::sanitize("ok\xff\x80"), "ok\xEF\xBF\xBD\xEF\xBF\xBD");
    // Tabs expand at decode time to the next multiple of 8 cells.
    EXPECT_EQ(text::sanitize("a\tb"), "a       b");
    text::SanitizeOptions drop;
    drop.control = text::ControlPolicy::Drop;
    // C0 \x01, DEL, and C1 U+009F (as well-formed UTF-8) are dropped.
    EXPECT_EQ(text::sanitize("x\x01\x7F\xC2\x9Fy", drop), "xy");
}

} // namespace
