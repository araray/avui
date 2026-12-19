// AVUI-STY-009 conformance: the bounded opt-in markup grammar.
//
// Replays the shared markup corpus at data/markup_corpus.jsonl (the
// byte-parity twin of python/tests/test_style_markup.py) and pins the
// parser contract beyond it: named bounds, diagnostic retention cap,
// purity, type guards, and the opt-in property that non-markup call
// sites leave literal brackets untouched.

#include <cstdint>
#include <cstdlib>
#include <fstream>
#include <optional>
#include <sstream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

#include <gtest/gtest.h>
#include <nlohmann/json.hpp>

#include <avui/render/canvas.hpp>
#include <avui/render/cell.hpp>
#include <avui/render/display_list.hpp>
#include <avui/style/markup.hpp>
#include <avui/text/grapheme.hpp>
#include <avui/text/sanitize.hpp>

namespace {

using avui::Canvas;
using avui::Cell;
using avui::Color;
using avui::DisplayList;
using avui::Hyperlink;
using avui::Point;
using avui::Size;
using avui::Style;
using avui::style::Diagnostic;
using avui::style::DiagSeverity;
using avui::style::MarkupResult;
using avui::style::TokenTable;
using avui::style::kMaxMarkupDepth;
using avui::style::kMaxMarkupDiagnostics;
using avui::style::parse_markup;

struct AttrWord {
    const char* name;
    avui::Attr attr;
};

const AttrWord kCorpusWords[] = {
    {"bold", avui::Attr::Bold},          {"dim", avui::Attr::Dim},
    {"italic", avui::Attr::Italic},      {"underline", avui::Attr::Underline},
    {"reverse", avui::Attr::Reverse},    {"blink", avui::Attr::Blink},
    {"strike", avui::Attr::Strike},
    {"underline-double", avui::Attr::UnderlineDouble},
    {"conceal", avui::Attr::Conceal},
};

avui::Attrs attrs_from_words(const std::vector<std::string>& words) {
    avui::Attrs out{};
    for (const auto& word : words) {
        for (const auto& candidate : kCorpusWords) {
            if (word == candidate.name) {
                out = out.with(candidate.attr);
            }
        }
    }
    return out;
}

std::optional<Color> color_from_spec(const nlohmann::json& spec) {
    if (spec.is_null()) {
        return std::nullopt;
    }
    if (spec.contains("n")) {
        return Color::named(spec.at("n").get<std::uint8_t>());
    }
    return Color::rgb(spec.at("r").get<std::uint8_t>(),
                      spec.at("g").get<std::uint8_t>(),
                      spec.at("b").get<std::uint8_t>());
}

Style style_from_spec(const nlohmann::json& spec) {
    Style out;
    out.fg = color_from_spec(spec.at("fg"));
    out.bg = color_from_spec(spec.at("bg"));
    out.attrs = attrs_from_words(spec.at("attrs").get<std::vector<std::string>>());
    return out;
}

TokenTable table_from_spec(const nlohmann::json& spec) {
    TokenTable table;
    for (auto it = spec.begin(); it != spec.end(); ++it) {
        EXPECT_TRUE(table.define(it.key(), style_from_spec(it.value())));
    }
    return table;
}

std::string repeat(std::string_view piece, std::size_t times) {
    std::string out;
    for (std::size_t i = 0; i < times; ++i) {
        out.append(piece);
    }
    return out;
}

std::string data_path(const std::string& name) {
    return std::string(AVUI_STYLE_DATA_DIR) + "/" + name;
}

#ifndef AVUI_GOLDEN_DIR
#define AVUI_GOLDEN_DIR "../../tests/golden/display-lists"
#endif

std::string read_file(const std::string& path) {
    std::ifstream in(path, std::ios::binary);
    EXPECT_TRUE(in.good()) << "cannot read " << path;
    std::ostringstream buffer;
    buffer << in.rdbuf();
    return buffer.str();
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

TEST(StyleMarkup, NamedBounds) {
    EXPECT_EQ(kMaxMarkupDepth, 16u);
    EXPECT_EQ(kMaxMarkupDiagnostics, 64u);
}

TEST(StyleMarkup, EntryPointsAreTypeSafeAndNeverThrow) {
    // The C++ entry point takes std::string_view and a const TokenTable&,
    // so the Python ArgumentError type guards are compile-time here; every
    // runtime input parses without throwing.
    const TokenTable tokens;
    EXPECT_NO_THROW(parse_markup("", tokens));
    EXPECT_NO_THROW(parse_markup("[unterminated", tokens));
}

TEST(StyleMarkup, ParseIsPure) {
    nlohmann::json spec;
    spec["accent"] = nlohmann::json{{"fg", nullptr},
                                    {"bg", nullptr},
                                    {"attrs", nlohmann::json::array({"bold"})}};
    const TokenTable tokens = table_from_spec(spec);
    const MarkupResult first = parse_markup("[accent]x[/]y", tokens);
    const MarkupResult second = parse_markup("[accent]x[/]y", tokens);
    EXPECT_EQ(first, second);
}

TEST(StyleMarkup, DiagnosticsRetentionIsCapped) {
    const TokenTable tokens;
    std::string raw;
    for (int n = 0; n < 80; ++n) {
        if (n > 0) {
            raw += ' ';
        }
        raw += "[bad" + std::to_string(n) + "]";
    }
    const MarkupResult result = parse_markup(raw, tokens);
    EXPECT_EQ(result.diagnostics.size(), kMaxMarkupDiagnostics);
    for (const auto& d : result.diagnostics) {
        EXPECT_EQ(d.code, "markup.unknown_word");
    }
}

TEST(StyleMarkup, NeverCrashesOnHostileInput) {
    nlohmann::json spec;
    spec["accent"] = nlohmann::json{{"fg", nullptr},
                                    {"bg", nullptr},
                                    {"attrs", nlohmann::json::array({"bold"})}};
    const TokenTable tokens = table_from_spec(spec);
    const std::vector<std::string> hostile = {
        "",
        "[",
        "]",
        "[][/][/][/]",
        std::string(200, '['),
        repeat("[bold", 40),
        std::string(33, '\\'),
        std::string("[\x00\x07\x1b]", 5),
        "[bold]",
    };
    for (const auto& raw : hostile) {
        const MarkupResult result = parse_markup(raw, tokens);
        EXPECT_EQ(result.text.find('\x1b'), std::string::npos);
    }
}

TEST(StyleMarkup, NonMarkupCallSitesLeaveBracketsAlone) {
    EXPECT_EQ(avui::text::sanitize("a[b[/]"), "a[b[/]");
    EXPECT_EQ(avui::text::sanitize("[bold]x"), "[bold]x");
}

TEST(StyleMarkup, MarkupCorpus) {
    std::ifstream in(data_path("markup_corpus.jsonl"));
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
        const TokenTable tokens = table_from_spec(j.at("tokens"));
        const MarkupResult result =
            parse_markup(j.at("input").get<std::string>(), tokens);

        EXPECT_EQ(result.text, j.at("text").get<std::string>())
            << "case: " << comment;
        const auto& spans = j.at("spans");
        ASSERT_EQ(result.spans.size(), spans.size()) << "case: " << comment;
        for (std::size_t k = 0; k < spans.size(); ++k) {
            EXPECT_EQ(result.spans[k].start,
                      spans[k].at("start").get<std::size_t>())
                << "case: " << comment;
            EXPECT_EQ(result.spans[k].end,
                      spans[k].at("end").get<std::size_t>())
                << "case: " << comment;
            const Style want = style_from_spec(spans[k].at("style"));
            EXPECT_EQ(result.spans[k].style, want) << "case: " << comment;
        }
        const auto& diags = j.at("diagnostics");
        ASSERT_EQ(result.diagnostics.size(), diags.size())
            << "case: " << comment;
        for (std::size_t k = 0; k < diags.size(); ++k) {
            EXPECT_EQ(result.diagnostics[k].severity, DiagSeverity::Error)
                << "case: " << comment;
            EXPECT_EQ(result.diagnostics[k].code,
                      diags[k].at("code").get<std::string>())
                << "case: " << comment;
            EXPECT_EQ(result.diagnostics[k].context,
                      diags[k].at("context").get<std::string>())
                << "case: " << comment;
            EXPECT_EQ(result.diagnostics[k].message,
                      diags[k].at("message").get<std::string>())
                << "case: " << comment;
            EXPECT_EQ(result.diagnostics[k].hint,
                      diags[k].at("hint").get<std::string>())
                << "case: " << comment;
        }
    }
    EXPECT_GT(cases, 0u);
}

std::vector<std::string> markup_frames() {
    TokenTable table;
    Style primary;
    primary.fg = Color::rgb(94, 129, 172);
    EXPECT_TRUE(table.define("text.primary", primary));
    Style error;
    error.bg = Color::rgb(175, 40, 40);
    EXPECT_TRUE(table.define("status.error", error));
    const std::vector<std::string> inputs = {
        "plain [bold]b[/] [italic dim]id[/] [text.primary]tok[/] tail",
        "esc \\[ok\\] [status.error]err[/] [nosuchword]x[/] end",
    };
    std::vector<std::string> lines;
    std::uint64_t seq = 0;
    for (const std::string& raw : inputs) {
        ++seq;
        const MarkupResult result = parse_markup(raw, table);
        Canvas canvas(Size{static_cast<int>(result.text.size()), 1});
        int x = 0;
        for (const std::string_view grapheme :
             avui::text::graphemes(result.text)) {
            Style style;
            for (const auto& span : result.spans) {
                if (span.start <= static_cast<std::size_t>(x)
                    && static_cast<std::size_t>(x) < span.end) {
                    style = style.merge(span.style);
                }
            }
            Cell cell;
            cell.grapheme = std::string(grapheme);
            cell.style = style;
            canvas.set_cell(Point{x, 0}, cell);
            ++x;
        }
        DisplayList frame = display_list_from_canvas(canvas);
        frame.seq = seq;
        frame.epoch = 0;
        lines.push_back(frame.serialize());
    }
    return lines;
}

TEST(StyleMarkup, GoldenFramesMatchPython) {
    expect_golden_stream("sty_markup", markup_frames());
}

// AVUI-STY-009 link attribute: link="<uri>" opens a hyperlink span
// (last link in a tag wins, nested tags override, enclosed words inherit)
// and the extraction is pure. Byte-parity twin of
// python/tests/test_style_markup.py.
TEST(StyleMarkup, LinkAttributeGrammarAndInheritance) {
    TokenTable table;
    Style title_em;
    title_em.attrs = avui::Attrs{}.with(avui::Attr::Bold);
    EXPECT_TRUE(table.define("title.em", title_em));

    Style bold_linked;
    bold_linked.attrs = avui::Attrs{}.with(avui::Attr::Bold);
    bold_linked.link = Hyperlink("https://x.example/a");
    MarkupResult result =
        parse_markup("[bold link=\"https://x.example/a\"]hi[/]", table);
    EXPECT_EQ(result.text, "hi");
    EXPECT_TRUE(result.diagnostics.empty());
    ASSERT_EQ(result.spans.size(), 1u);
    EXPECT_EQ(result.spans[0].style, bold_linked);
    EXPECT_EQ(result.spans[0].start, 0u);
    EXPECT_EQ(result.spans[0].end, 2u);

    // A link-only tag is a valid tag: no unknown-word diagnostic.
    Style linked_only;
    linked_only.link = Hyperlink("https://x.example/b");
    result = parse_markup("[link=\"https://x.example/b\"]go[/]", table);
    EXPECT_EQ(result.text, "go");
    EXPECT_TRUE(result.diagnostics.empty());
    ASSERT_EQ(result.spans.size(), 1u);
    EXPECT_EQ(result.spans[0].style, linked_only);

    // Nested link tags override inside and resume outside.
    result = parse_markup(
        "[link=\"https://outer\"]a[link=\"https://inner\"]b[/]c[/]", table);
    EXPECT_EQ(result.text, "abc");
    EXPECT_TRUE(result.diagnostics.empty());
    ASSERT_EQ(result.spans.size(), 2u);
    EXPECT_EQ(result.spans[0].start, 1u);
    EXPECT_EQ(result.spans[0].end, 2u);
    ASSERT_TRUE(result.spans[0].style.link.has_value());
    EXPECT_EQ(*result.spans[0].style.link, Hyperlink("https://inner"));
    EXPECT_EQ(result.spans[1].start, 0u);
    EXPECT_EQ(result.spans[1].end, 3u);
    ASSERT_TRUE(result.spans[1].style.link.has_value());
    EXPECT_EQ(*result.spans[1].style.link, Hyperlink("https://outer"));

    // A nested attr-only tag inherits the enclosing link: the inner span
    // carries bold + the outer link, the enclosing span the link alone.
    Style bold_outer_link;
    bold_outer_link.attrs = avui::Attrs{}.with(avui::Attr::Bold);
    bold_outer_link.link = Hyperlink("https://outer");
    result = parse_markup("[link=\"https://outer\"]a[bold]b[/]c[/]", table);
    EXPECT_TRUE(result.diagnostics.empty());
    ASSERT_EQ(result.spans.size(), 2u);
    EXPECT_EQ(result.spans[0].start, 1u);
    EXPECT_EQ(result.spans[0].end, 2u);
    EXPECT_EQ(result.spans[0].style, bold_outer_link);
    EXPECT_EQ(result.spans[1].start, 0u);
    EXPECT_EQ(result.spans[1].end, 3u);
    Style outer_link;
    outer_link.link = Hyperlink("https://outer");
    EXPECT_EQ(result.spans[1].style, outer_link);

    // The last link attribute in one tag wins.
    result = parse_markup(
        "[link=\"https://one\" link=\"https://two\"]x[/]", table);
    ASSERT_EQ(result.spans.size(), 1u);
    ASSERT_TRUE(result.spans[0].style.link.has_value());
    EXPECT_EQ(*result.spans[0].style.link, Hyperlink("https://two"));

    // Purity: identical inputs parse to equal results.
    const MarkupResult first =
        parse_markup("[bold link=\"https://p\"]q[/]", table);
    const MarkupResult second =
        parse_markup("[bold link=\"https://p\"]q[/]", table);
    EXPECT_EQ(first, second);

    // Baseline without links is untouched.
    Style plain_bold;
    plain_bold.attrs = avui::Attrs{}.with(avui::Attr::Bold);
    result = parse_markup("[bold title.em]x[/]", table);
    EXPECT_TRUE(result.diagnostics.empty());
    ASSERT_EQ(result.spans.size(), 1u);
    EXPECT_EQ(result.spans[0].style, plain_bold);

    // The escape path is unaffected by the attribute scan.
    result = parse_markup("\\[link=\"x\"]", table);
    EXPECT_EQ(result.text, "[link=\"x\"]");
    EXPECT_TRUE(result.diagnostics.empty());
}

namespace {

// AVUI-STY-009 link attribute rejects: a blink="..." value, an empty
// value, single quotes, and identifier-prefixed forms stay unknown words;
// an unknown word alongside a valid link aborts the whole tag.
void expect_literal_tag(const TokenTable& table, const std::string& raw,
                        const std::string& word) {
    const MarkupResult result = parse_markup(raw, table);
    EXPECT_EQ(result.text, raw) << "case: " << raw;
    ASSERT_FALSE(result.diagnostics.empty()) << "case: " << raw;
    EXPECT_EQ(result.diagnostics.front().code, "markup.unknown_word")
        << "case: " << raw;
    EXPECT_EQ(result.diagnostics.front().context, word) << "case: " << raw;
    EXPECT_EQ(result.diagnostics.back().code, "markup.unterminated_tag")
        << "case: " << raw;
}

} // namespace

TEST(StyleMarkup, LinkAttributeRejectsMalformedTags) {
    const TokenTable table;

    expect_literal_tag(table, "[blink=\"https://x\"]hi[/]",
                       "blink=\"https://x\"");
    expect_literal_tag(table, "[link=\"\"]x[/]", "link=\"\"");
    expect_literal_tag(table, "[link='https://x']y[/]", "link='https://x'");
    expect_literal_tag(table, "[mylink=\"x\"]y[/]", "mylink=\"x\"");

    // An unknown word alongside a valid link aborts the whole tag.
    expect_literal_tag(table, "[bold link=\"https://x\" bogus]hi[/]", "bogus");

    // A URI containing ] is inexpressible: the segment cuts at the
    // first ], the word goes unknown, and the tag renders literally.
    expect_literal_tag(table, "[link=\"https://a]b\"]x[/]",
                       "link=\"https://a");

    // A non-ASCII identifier character before link= extracts the link but
    // leaves an unknown word, so the tag renders literally; both
    // runtimes must agree the diagnostic context is the leftover word.
    expect_literal_tag(table, "[élink=\"https://x\"]y[/]", "é");
}

} // namespace
