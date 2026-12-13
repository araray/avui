// AVUI-STY-011 conformance: programmatic theme derivation — the shared
// derivation corpus (byte-parity twin of
// python/tests/test_style_derivation.py), the failure record, the named
// spread constant, and the cross-runtime golden frame replay.
#include <cstdint>
#include <cstdlib>
#include <fstream>
#include <sstream>
#include <string>
#include <vector>

#include <gtest/gtest.h>
#include <nlohmann/json.hpp>

#include <avui/backend/capabilities.hpp>
#include <avui/core/error.hpp>
#include <avui/render/canvas.hpp>
#include <avui/render/cell.hpp>
#include <avui/render/display_list.hpp>
#include <avui/render/style.hpp>
#include <avui/style/theme.hpp>
#include <avui/text/grapheme.hpp>

#ifndef AVUI_STYLE_DATA_DIR
#define AVUI_STYLE_DATA_DIR "style/data"
#endif

#ifndef AVUI_GOLDEN_DIR
#define AVUI_GOLDEN_DIR "../../tests/golden/display-lists"
#endif

namespace {

using avui::Canvas;
using avui::Cell;
using avui::Color;
using avui::ColorLevel;
using avui::DisplayList;
using avui::Error;
using avui::Point;
using avui::Size;
using avui::Style;
using avui::backend::CapabilityProfile;
using avui::degrade_style;
using avui::style::CompiledTheme;
using avui::style::GlyphSet;
using avui::style::Theme;
using avui::style::compile_theme;
using avui::style::derive_theme;
using avui::style::select_glyph_set;

std::string data_path(const std::string& name) {
    return std::string(AVUI_STYLE_DATA_DIR) + "/" + name;
}

std::string read_file(const std::string& path) {
    std::ifstream in(path, std::ios::binary);
    EXPECT_TRUE(in.good()) << "cannot read " << path;
    std::ostringstream buffer;
    buffer << in.rdbuf();
    return buffer.str();
}

Color seed_from_json(const nlohmann::json& j) {
    const std::string kind = j.at("kind").get<std::string>();
    if (kind == "rgb")
        return Color::rgb(j.at("r").get<std::uint8_t>(),
                         j.at("g").get<std::uint8_t>(),
                         j.at("b").get<std::uint8_t>());
    if (kind == "named")
        return Color::named(j.at("n").get<std::uint8_t>());
    return Color::indexed(j.at("i").get<std::uint8_t>());
}

std::string repeat(const std::string& piece, std::size_t times) {
    std::string out;
    for (std::size_t i = 0; i < times; ++i)
        out.append(piece);
    return out;
}

std::vector<std::string> derived_frames() {
    CapabilityProfile caps;
    caps.color.level = ColorLevel::TrueColor;
    caps.unicode.utf8 = true;
    std::vector<std::string> lines;
    std::uint64_t seq = 0;
    for (const bool dark : {true, false}) {
        const avui::style::ThemeCompileResult compiled = compile_theme(
            derive_theme("wairu-preview", Color::rgb(124, 58, 237), dark));
        EXPECT_TRUE(compiled.theme.has_value());
        const CompiledTheme& theme = *compiled.theme;
        ++seq;
        const GlyphSet& glyphs =
            select_glyph_set(theme.glyph_sets, theme.requested_glyph_set,
                             caps);
        const Style style =
            degrade_style(theme.defaults, ColorLevel::TrueColor);
        Canvas canvas(Size{10, 3});
        const std::string rows[3] = {
            std::string(glyphs.top_left) +
                repeat(glyphs.horizontal, 8) +
                std::string(glyphs.top_right),
            std::string(glyphs.vertical) + "avui " +
                std::string(glyphs.selected_mark) + "  " +
                std::string(glyphs.vertical),
            std::string(glyphs.bottom_left) +
                repeat(glyphs.horizontal, 8) +
                std::string(glyphs.bottom_right),
        };
        for (int y = 0; y < 3; ++y) {
            int x = 0;
            for (const std::string_view grapheme :
                 avui::text::graphemes(rows[y])) {
                Cell cell;
                cell.grapheme = std::string(grapheme);
                cell.style = style;
                canvas.set_cell(Point{x, y}, cell);
                ++x;
            }
        }
        DisplayList frame = display_list_from_canvas(canvas);
        frame.seq = seq;
        frame.epoch = 0;
        lines.push_back(frame.serialize());
    }
    return lines;
}

void expect_golden_stream(const std::string& name,
                         const std::vector<std::string>& frames) {
    std::string actual;
    for (const std::string& frame : frames) {
        actual += frame;
        actual += '\n';
    }
    const std::string path =
        std::string(AVUI_GOLDEN_DIR) + "/" + name + ".jsonl";
    const char* update = std::getenv("AVUI_UPDATE_GOLDEN");
    if (update != nullptr && std::string(update) == "1") {
        std::ofstream out(path, std::ios::binary | std::ios::trunc);
        ASSERT_TRUE(out.good()) << "cannot write golden file " << path;
        out << actual;
        return;
    }
    const std::string expected = read_file(path);
    EXPECT_EQ(actual, expected)
        << "DisplayList stream diverged from " << path
        << " (regenerate with AVUI_UPDATE_GOLDEN=1)";
}

TEST(StyleDerivation, CorpusPinsTheLadderAndBytes) {
    std::ifstream in(data_path("derivation_corpus.jsonl"));
    ASSERT_TRUE(in.good()) << "derivation corpus file missing";
    std::string line;
    std::size_t cases = 0;
    while (std::getline(in, line)) {
        if (line.empty())
            continue;
        const nlohmann::json case_json = nlohmann::json::parse(line);
        ASSERT_EQ(case_json.at("schema").get<std::string>(),
                  "avui.style-derivation/v1");
        const Color seed = seed_from_json(case_json.at("seed"));
        const Theme theme = derive_theme(
            case_json.at("name").get<std::string>(), seed,
            case_json.at("dark").get<bool>());

        const auto& expected_tokens = case_json.at("tokens");
        EXPECT_EQ(theme.tokens.size(), expected_tokens.size());
        for (const auto& [token, channels] : expected_tokens.items()) {
            const Style* style = theme.tokens.find(token);
            ASSERT_NE(style, nullptr) << token;
            ASSERT_TRUE(style->fg.has_value()) << token;
            EXPECT_EQ(*style->fg,
                      Color::rgb(channels[0].get<std::uint8_t>(),
                                 channels[1].get<std::uint8_t>(),
                                 channels[2].get<std::uint8_t>()))
                << token;
        }
        // Cross-runtime byte parity: the C++ twin of the Python bytes.
        const std::string theme_json =
            case_json.at("theme_json").get<std::string>();
        EXPECT_EQ(theme.serialize(), theme_json);
        // Byte-stable round trip.
        EXPECT_EQ(Theme::deserialize(theme_json).serialize(), theme_json);
        ++cases;
    }
    EXPECT_EQ(cases, std::size_t{4});
}

TEST(StyleDerivation, DefaultSeedThrowsStructuredError) {
    bool threw = false;
    try {
        (void)derive_theme("nope", Color::default_color(), true);
    } catch (const Error& error) {
        threw = true;
        EXPECT_EQ(error.code(), "style.invalid_seed_color");
        EXPECT_EQ(error.context().at("parameter").get<std::string>(),
                  "seed");
        EXPECT_EQ(error.context().at("source").get<std::string>(),
                  "avui.style.derive_theme");
    }
    EXPECT_TRUE(threw);
}

TEST(StyleDerivation, EmptyNameThrows) {
    EXPECT_THROW((void)derive_theme("", Color::rgb(1, 2, 3), true), Error);
}

TEST(StyleDerivation, LuminositySpreadIsNamed) {
    EXPECT_DOUBLE_EQ(avui::style::kLuminositySpread, 0.15);
}

TEST(StyleDerivation, GoldenFramesMatchPython) {
    expect_golden_stream("sty_derived", derived_frames());
}

} // namespace
