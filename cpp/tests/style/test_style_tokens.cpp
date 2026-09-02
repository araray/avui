// Semantic token tests — file 04 §5.5.1 (AVUI-STY-001).
#include <gtest/gtest.h>

#include <avui/style/tokens.hpp>

namespace avui::style {
namespace {

TEST(StyleTokens, NameValidation) {
    EXPECT_TRUE(valid_token_name("surface.default"));
    EXPECT_TRUE(valid_token_name("text.primary"));
    EXPECT_TRUE(valid_token_name("status.error"));
    EXPECT_TRUE(valid_token_name("focus.border"));
    EXPECT_TRUE(valid_token_name("a"));
    EXPECT_TRUE(valid_token_name("a.b.c-d_e0"));

    EXPECT_FALSE(valid_token_name(""));
    EXPECT_FALSE(valid_token_name(".a"));
    EXPECT_FALSE(valid_token_name("a."));
    EXPECT_FALSE(valid_token_name("a..b"));
    EXPECT_FALSE(valid_token_name("A.B")); // raw uppercase: fold first
    EXPECT_FALSE(valid_token_name("a b"));
    EXPECT_FALSE(valid_token_name("a:b")); // ':' not in the token grammar
    EXPECT_FALSE(valid_token_name(std::string(65, 'a')));
    EXPECT_FALSE(valid_token_name(std::string(33, 'a') + ".b"));

    // normalize folds ASCII case before validating.
    EXPECT_EQ(normalize_token_name("Status.Error"),
              std::optional<std::string>("status.error"));
    EXPECT_FALSE(normalize_token_name(".."));
}

TEST(StyleTokens, DefineFindNames) {
    TokenTable t;
    Diagnostic d;
    EXPECT_TRUE(t.define("Text.Primary", Style{}, &d)); // folds on define
    EXPECT_TRUE(t.contains("text.primary"));
    EXPECT_FALSE(t.contains("text.secondary"));
    EXPECT_FALSE(t.define("bad name", Style{}, &d));
    EXPECT_EQ(d.code, "style.token.name");

    Style s;
    s.fg = Color::named(2);
    EXPECT_TRUE(t.define("status.ok", s));
    const Style* found = t.find("status.ok");
    ASSERT_NE(found, nullptr);
    EXPECT_EQ(found->fg, s.fg);
    EXPECT_EQ(t.names(),
              (std::vector<std::string>{"status.ok", "text.primary"}));
}

TEST(StyleTokens, ResolveConcreteFields) {
    TokenTable t;
    StylePatch p;
    p.fg = ColorRef{Color::named(1), std::nullopt};
    p.bg = ColorRef{Color::rgb(10, 20, 30), std::nullopt};
    p.attrs = Attrs{}.with(Attr::Bold);
    Style s = resolve_patch(p, t);
    EXPECT_EQ(s.fg, p.fg->color);
    EXPECT_EQ(s.bg, p.bg->color);
    EXPECT_TRUE(s.attrs.has(Attr::Bold));
}

TEST(StyleTokens, ResolveTokenBaseWithFieldOverride) {
    TokenTable t;
    Style base;
    base.fg = Color::named(3);
    base.bg = Color::named(4);
    base.attrs = Attrs{}.with(Attr::Underline);
    ASSERT_TRUE(t.define("status.error", base));

    StylePatch p;
    p.token = std::string(kTokenStatusError);
    p.fg = ColorRef{Color::named(9), std::nullopt}; // overrides token fg only
    Style s = resolve_patch(p, t);
    EXPECT_EQ(s.fg, Color::named(9));         // field-wise override
    EXPECT_EQ(s.bg, Color::named(4));         // inherited from token base
    EXPECT_TRUE(s.attrs.has(Attr::Underline)); // attrs union from token
}

TEST(StyleTokens, ResolveFieldTokenReference) {
    TokenTable t;
    Style primary;
    primary.fg = Color::rgb(200, 200, 200);
    ASSERT_TRUE(t.define(kTokenTextPrimary, primary));

    StylePatch p;
    p.fg = ColorRef{std::nullopt, std::string(kTokenTextPrimary)};
    Style s = resolve_patch(p, t);
    EXPECT_EQ(s.fg, primary.fg);
}

TEST(StyleTokens, UnknownTokenIsDiagnosticNotCrash) {
    TokenTable t;
    std::vector<Diagnostic> diags;

    StylePatch p;
    p.token = "no.such.token";
    p.fg = ColorRef{std::nullopt, "also.missing"};
    p.bg = ColorRef{Color::named(5), std::nullopt};
    Style s = resolve_patch(p, t, &diags, "rule '.x'");

    // Diagnostics carry code + context; affected fields drop, the concrete
    // bg survives.
    ASSERT_EQ(diags.size(), 2u);
    EXPECT_EQ(diags[0].code, "style.token.unknown");
    EXPECT_EQ(diags[0].severity, DiagSeverity::Error);
    EXPECT_EQ(diags[0].context, "rule '.x'");
    EXPECT_FALSE(s.fg.has_value());
    EXPECT_EQ(s.bg, Color::named(5));
}

TEST(StyleTokens, DefinitionsAndDiagnosticsAreBounded) {
    TokenTable table;
    for (std::size_t index = 0; index < kMaxStyleTokens; ++index) {
        EXPECT_TRUE(table.define("token.t" + std::to_string(index), Style{}));
    }
    EXPECT_EQ(table.size(), kMaxStyleTokens);
    EXPECT_TRUE(table.define("token.t0", Style{})); // redefine at ceiling

    Diagnostic diagnostic;
    EXPECT_FALSE(table.define("token.overflow", Style{}, &diagnostic));
    EXPECT_EQ(diagnostic.code, "style.token.capacity");
    EXPECT_EQ(table.size(), kMaxStyleTokens);

    const std::string oversized(1'000'000, 'x');
    EXPECT_FALSE(table.define(oversized, Style{}, &diagnostic));
    EXPECT_EQ(diagnostic.code, "style.token.name");
    EXPECT_LE(diagnostic.context.size(), kMaxStyleDiagnosticBytes);
    EXPECT_LE(diagnostic.message.size(), kMaxStyleDiagnosticBytes);
    EXPECT_EQ(table.find(oversized), nullptr);

    std::vector<Diagnostic> diagnostics(
        kMaxStyleDiagnostics - 1,
        Diagnostic{DiagSeverity::Error, "style.test.failure", "test",
                   "test failure", "fix the test"});
    StylePatch patch;
    patch.token = "missing.one";
    patch.fg = ColorRef{std::nullopt, "missing.two"};
    resolve_patch(patch, TokenTable{}, &diagnostics);
    ASSERT_EQ(diagnostics.size(), kMaxStyleDiagnostics);
    EXPECT_EQ(diagnostics.back().code, "style.diagnostics.truncated");
}

TEST(StyleTokens, ResolutionSanitizesDiagnosticsAndRejectsAmbiguousRefs) {
    StylePatch patch;
    patch.token = std::string(1'000'000, 'x');
    patch.fg = ColorRef{Color::named(1), "text.primary"};
    std::vector<Diagnostic> diagnostics;
    const std::string context = "\x1b]0;hostile\x07rule\nnext";

    const Style resolved =
        resolve_patch(patch, TokenTable{}, &diagnostics, context);
    ASSERT_EQ(diagnostics.size(), 2u);
    EXPECT_EQ(diagnostics[0].code, "style.token.unknown");
    EXPECT_EQ(diagnostics[1].code, "style.color_ref.ambiguous");
    EXPECT_FALSE(resolved.fg.has_value());
    for (const Diagnostic& diagnostic : diagnostics) {
        EXPECT_EQ(diagnostic.context.find('\x1b'), std::string::npos);
        EXPECT_EQ(diagnostic.context.find('\n'), std::string::npos);
        EXPECT_LE(diagnostic.context.size(), kMaxStyleDiagnosticBytes);
        EXPECT_LE(diagnostic.message.size(), kMaxStyleDiagnosticBytes);
    }
}

} // namespace
} // namespace avui::style
