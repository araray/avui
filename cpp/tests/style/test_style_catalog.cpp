// AVUI-STY-010 conformance: the bundled theme catalog — embedded
// artifacts pinned by the hash manifest, the loader, and the cross-runtime
// golden frame replay (the byte-parity twin of
// python/tests/test_style_catalog.py).
#include <cstddef>
#include <cstdint>
#include <cstdlib>
#include <fstream>
#include <sstream>
#include <string>
#include <string_view>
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
#include <avui/style/theme_catalog_artifacts.generated.hpp>
#include <avui/text/grapheme.hpp>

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
using avui::style::GlyphSetKind;
using avui::style::Theme;
using avui::style::builtin_theme_names;
using avui::style::load_builtin_theme;
using avui::style::select_glyph_set;
namespace catalog = avui::style::generated;

#ifndef AVUI_THEME_CATALOG_DIR
#define AVUI_THEME_CATALOG_DIR "../../resources/themes"
#endif

#ifndef AVUI_GOLDEN_DIR
#define AVUI_GOLDEN_DIR "../../tests/golden/display-lists"
#endif

const char* const kCatalogNames[] = {
    "avui-default", "avui-light",   "avui-high-contrast",
    "solarized-dark", "solarized-light", "gruvbox-dark",
    "nord",           "dracula",      "monokai",
    "flexoki",
};
constexpr std::size_t kCatalogCount =
    sizeof(kCatalogNames) / sizeof(kCatalogNames[0]);

std::string catalog_path(const std::string& name) {
    return std::string(AVUI_THEME_CATALOG_DIR) + "/" + name;
}

std::string read_file(const std::string& path) {
    std::ifstream in(path, std::ios::binary);
    EXPECT_TRUE(in.good()) << "cannot read " << path;
    std::ostringstream buffer;
    buffer << in.rdbuf();
    return buffer.str();
}

const catalog::BuiltinThemeArtifact* artifact_for(std::string_view name) {
    for (const auto& artifact : catalog::kBuiltinThemeArtifacts)
        if (artifact.name == name)
            return &artifact;
    EXPECT_TRUE(false) << "no embedded artifact for " << name;
    return nullptr;
}

std::string repeat(const std::string& piece, std::size_t times) {
    std::string out;
    for (std::size_t i = 0; i < times; ++i)
        out.append(piece);
    return out;
}

std::vector<std::string> theme_frames(const CompiledTheme& theme) {
    CapabilityProfile caps;
    caps.color.level = ColorLevel::TrueColor;
    caps.unicode.utf8 = true;
    const ColorLevel levels[] = {
        ColorLevel::Mono,     ColorLevel::Colors8, ColorLevel::Colors16,
        ColorLevel::Colors256, ColorLevel::TrueColor,
    };
    const GlyphSetKind kinds[] = {
        GlyphSetKind::Ascii,   GlyphSetKind::Light,  GlyphSetKind::Heavy,
        GlyphSetKind::Double,  GlyphSetKind::Rounded, GlyphSetKind::Dashed,
    };
    std::vector<std::string> lines;
    std::uint64_t seq = 0;
    for (const GlyphSetKind kind : kinds) {
        for (const ColorLevel level : levels) {
            ++seq;
            const GlyphSet& glyphs =
                select_glyph_set(theme.glyph_sets, kind, caps);
            const Style style = degrade_style(theme.defaults, level);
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

TEST(StyleCatalog, NamesEnumerateInCatalogOrder) {
    const std::vector<std::string> names = builtin_theme_names();
    ASSERT_EQ(names.size(), kCatalogCount);
    for (std::size_t i = 0; i < kCatalogCount; ++i)
        EXPECT_EQ(names[i], kCatalogNames[i]) << "position " << i;
}

TEST(StyleCatalog, EmbeddedArtifactsMatchManifestAndRoundTrip) {
    const nlohmann::json manifest =
        nlohmann::json::parse(read_file(catalog_path("avui.themes.v1.json")));
    ASSERT_EQ(manifest.at("schema").get<std::string>(), "avui.themes/v1");
    const nlohmann::json entries = manifest.at("themes");
    ASSERT_EQ(entries.size(), kCatalogCount);
    for (const auto& entry : entries) {
        const std::string name = entry.at("name").get<std::string>();
        const catalog::BuiltinThemeArtifact* artifact = artifact_for(name);
        ASSERT_NE(artifact, nullptr);
        EXPECT_EQ(artifact->sha256, entry.at("sha256").get<std::string>())
            << name;
        EXPECT_EQ(artifact->bytes,
                  entry.at("bytes").get<std::size_t>())
            << name;
        // The embedded document is the on-disk catalog file verbatim.
        EXPECT_EQ(std::string(artifact->json),
                  read_file(catalog_path(entry.at("file").get<std::string>())))
            << name;
        // Byte-stable round trip: parse + re-serialize re-emits exact bytes.
        const std::string json(artifact->json);
        EXPECT_EQ(Theme::deserialize(json).serialize(), json) << name;
    }
}

TEST(StyleCatalog, LoaderCompilesAllCatalogThemes) {
    for (const char* const name : kCatalogNames) {
        const CompiledTheme theme = load_builtin_theme(name);
        EXPECT_EQ(theme.name, name);
        bool has_ascii = false;
        for (const GlyphSet& glyph : theme.glyph_sets)
            if (glyph.kind == GlyphSetKind::Ascii)
                has_ascii = true;
        EXPECT_TRUE(has_ascii) << name;
    }
    const CompiledTheme nord = load_builtin_theme("nord");
    ASSERT_TRUE(nord.defaults.fg.has_value());
    EXPECT_EQ(*nord.defaults.fg, Color::rgb(236, 239, 244));
    ASSERT_TRUE(nord.defaults.bg.has_value());
    EXPECT_EQ(*nord.defaults.bg, Color::rgb(46, 52, 64));
    const CompiledTheme contrast = load_builtin_theme("avui-high-contrast");
    EXPECT_TRUE(contrast.defaults.attrs.has(avui::Attr::Bold));
    const CompiledTheme forced = load_builtin_theme("nord", nullptr, true);
    EXPECT_EQ(forced.requested_glyph_set, GlyphSetKind::Ascii);
}

TEST(StyleCatalog, UnknownNameThrowsStructuredError) {
    bool threw = false;
    try {
        (void)load_builtin_theme("no-such-theme");
    } catch (const Error& error) {
        threw = true;
        EXPECT_EQ(error.code(), "theme.unknown_builtin");
        EXPECT_EQ(error.context().at("name").get<std::string>(),
                  "no-such-theme");
        EXPECT_EQ(error.context().at("parameter").get<std::string>(), "name");
        EXPECT_EQ(error.context().at("source").get<std::string>(),
                  "avui.style.load_builtin_theme");
    }
    EXPECT_TRUE(threw);
}

TEST(StyleCatalog, GoldenFramesMatchPython) {
    for (const char* const name : kCatalogNames) {
        const CompiledTheme theme = load_builtin_theme(name);
        expect_golden_stream("sty_theme_" + std::string(name),
                             theme_frames(theme));
    }
}

} // namespace
