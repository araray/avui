// AVUI-STY-008 conformance: the nine-member attribute core.
//
// Replays the shared attribute corpus at data/attr_corpus.jsonl (the
// byte-parity twin of python/tests/test_style_attributes.py) and pins the
// widened C++ representation, the SGR-21 degradation policy, and the
// conditional display-list JSON spellings.

#include <cstdint>
#include <fstream>
#include <string>
#include <vector>

#include <gtest/gtest.h>
#include <nlohmann/json.hpp>

#include <avui/render/display_list.hpp>
#include <avui/render/style.hpp>

namespace {

using avui::Attr;
using avui::Attrs;
using avui::Color;
using avui::Style;
using avui::degrade_attrs;

struct AttrWord {
    const char* name;
    Attr attr;
};

// The corpus spellings, in _ATTR_NAMES order (python avui/style/theme.py).
const AttrWord kCorpusWords[] = {
    {"bold", Attr::Bold},          {"dim", Attr::Dim},
    {"italic", Attr::Italic},      {"underline", Attr::Underline},
    {"reverse", Attr::Reverse},    {"blink", Attr::Blink},
    {"strike", Attr::Strike},      {"underline-double", Attr::UnderlineDouble},
    {"conceal", Attr::Conceal},
};

Attrs attrs_from_words(const std::vector<std::string>& words) {
    Attrs out{};
    for (const auto& word : words) {
        bool found = false;
        for (const auto& candidate : kCorpusWords) {
            if (word == candidate.name) {
                out = out.with(candidate.attr);
                found = true;
                break;
            }
        }
        EXPECT_TRUE(found) << "unknown corpus word: " << word;
    }
    return out;
}

std::vector<std::string> attrs_to_words(Attrs attrs) {
    std::vector<std::string> out;
    for (const auto& candidate : kCorpusWords) {
        if (attrs.has(candidate.attr)) {
            out.emplace_back(candidate.name);
        }
    }
    return out;
}

std::string data_path(const std::string& name) {
    return std::string(AVUI_STYLE_DATA_DIR) + "/" + name;
}

TEST(StyleAttributes, WidenedBitsAndNewMembers) {
    static_assert(static_cast<std::uint16_t>(Attr::UnderlineDouble) ==
                  (1u << 7));
    static_assert(static_cast<std::uint16_t>(Attr::Conceal) == (1u << 8));
    Attrs all{};
    for (const auto& candidate : kCorpusWords) {
        all = all.with(candidate.attr);
    }
    EXPECT_EQ(all.bits, 0x1FFu);
    // Legacy seven members are unchanged.
    Attrs legacy = Attrs{} | Attr::Bold | Attr::Dim | Attr::Italic |
                   Attr::Underline | Attr::Reverse | Attr::Blink |
                   Attr::Strike;
    EXPECT_EQ(legacy.bits, 0x7Fu);
}

TEST(StyleAttributes, MergeSemanticsUnchanged) {
    Style base;
    base.fg = Color::named(3);
    base.attrs = Attrs{} | Attr::Bold;
    Style overlay;
    overlay.attrs = Attrs{} | Attr::Conceal | Attr::UnderlineDouble;
    const Style merged = base.merge(overlay);
    ASSERT_TRUE(merged.fg.has_value());
    EXPECT_EQ(*merged.fg, Color::named(3));
    EXPECT_EQ(merged.attrs.bits,
              (Attrs{} | Attr::Bold | Attr::Conceal | Attr::UnderlineDouble)
                  .bits);
}

TEST(StyleAttributes, DisplayListJsonConditionalKeys) {
    Style legacy;
    legacy.attrs = attrs_from_words(
        {"bold", "dim", "italic", "underline", "reverse", "blink",
         "strike"});
    const nlohmann::json legacy_json = avui::style_to_json(legacy);
    EXPECT_FALSE(legacy_json.at("attrs").contains("underline-double"));
    EXPECT_FALSE(legacy_json.at("attrs").contains("conceal"));

    Style full;
    full.attrs = attrs_from_words(
        {"bold", "dim", "italic", "underline", "reverse", "blink",
         "strike", "underline-double", "conceal"});
    const nlohmann::json full_json = avui::style_to_json(full);
    EXPECT_TRUE(full_json.at("attrs").at("underline-double").get<bool>());
    EXPECT_TRUE(full_json.at("attrs").at("conceal").get<bool>());

    // Round-trip both directions.
    const Style decoded = avui::style_from_json(full_json);
    EXPECT_EQ(decoded.attrs, full.attrs);
    // Absent new keys default to unset on ingest.
    const Style decoded_legacy = avui::style_from_json(legacy_json);
    EXPECT_EQ(decoded_legacy.attrs, legacy.attrs);
    EXPECT_FALSE(decoded_legacy.attrs.has(Attr::UnderlineDouble));
    EXPECT_FALSE(decoded_legacy.attrs.has(Attr::Conceal));
}

TEST(StyleAttributes, DegradeAttrsPolicy) {
    const Attrs doubled = Attrs{} | Attr::UnderlineDouble | Attr::Bold;
    EXPECT_EQ(degrade_attrs(doubled, false),
              Attrs{} | Attr::Underline | Attr::Bold);
    EXPECT_EQ(degrade_attrs(doubled, true), doubled);
    const Attrs concealed =
        Attrs{} | Attr::Conceal | Attr::UnderlineDouble | Attr::Strike;
    const Attrs degraded = degrade_attrs(concealed, false);
    EXPECT_TRUE(degraded.has(Attr::Conceal));
    EXPECT_TRUE(degraded.has(Attr::Strike));
    EXPECT_TRUE(degraded.has(Attr::Underline));
    EXPECT_FALSE(degraded.has(Attr::UnderlineDouble));
}

TEST(StyleAttributes, AttributeCorpus) {
    std::ifstream in(data_path("attr_corpus.jsonl"));
    ASSERT_TRUE(in) << "corpus file missing";
    std::string line;
    std::size_t cases = 0;
    while (std::getline(in, line)) {
        if (line.empty()) {
            continue;
        }
        ++cases;
        const nlohmann::json j = nlohmann::json::parse(line);
        const std::string comment = j.at("comment").get<std::string>();
        const Attrs attrs =
            attrs_from_words(j.at("words").get<std::vector<std::string>>());
        EXPECT_EQ(static_cast<std::uint16_t>(attrs.bits),
                  static_cast<std::uint16_t>(j.at("bits").get<int>()))
            << "case: " << comment;
        // Re-encode the built attrs and compare against the corpus JSON.
        Style probe;
        probe.attrs = attrs;
        const nlohmann::json actual = avui::style_to_json(probe).at("attrs");
        EXPECT_EQ(actual, j.at("json")) << "case: " << comment;
        for (const auto& case_json : j.at("degrade")) {
            const Attrs degraded = degrade_attrs(
                attrs,
                case_json.at("double_underline_supported").get<bool>());
            const std::vector<std::string> got = attrs_to_words(degraded);
            const std::vector<std::string> want =
                case_json.at("words").get<std::vector<std::string>>();
            EXPECT_EQ(got, want) << "case: " << comment << " / "
                                 << case_json.at("comment").get<std::string>();
        }
    }
    EXPECT_GT(cases, 0u);
}

} // namespace
