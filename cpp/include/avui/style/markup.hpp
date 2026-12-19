// AVUI bounded opt-in inline markup grammar (AVUI-STY-009; file 11 §F3).
//
// The grammar accepts `[` word-list `]` open tags, `[/]` innermost closes,
// and the `\[`/`\\` escapes. The vocabulary is exactly the nine
// attribute words plus TokenTable token names — attribute words take
// precedence over same-named tokens. A tag may additionally carry
// `link="<uri>"` attributes (double-quoted, non-empty, case-sensitive,
// and `link=` never directly follows an ASCII identifier character, so
// `blink="..."` stays an attribute word); the last one in a tag wins
// and later tags override enclosing ones. URIs containing `]` or `"`
// cannot be expressed. Color literals, `on`-colors, named close tags,
// and action words are rejected with `markup.unknown_word` diagnostics
// and render literally.
//
// Parsing is a pure function of (input, tokens). The input is sanitized
// first (AVUI-TXT-002), so invisible control sequences never masquerade
// as markup and every reported byte offset is well-defined: spans address
// the result text's UTF-8 bytes; diagnostics carry byte offsets into the
// sanitized input. Malformed markup never crashes — the offending
// segment renders literally and a structured diagnostic is recorded.
// Non-markup call sites never interpret bracket characters; only callers
// of parse_markup do.
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstddef>
#include <string>
#include <string_view>
#include <vector>

#include <avui/render/style.hpp>
#include <avui/style/tokens.hpp>

namespace avui::style {

// Grammar bounds (AVUI-STY-009): nesting depth and the retained
// diagnostic count are capped by named constants.
inline constexpr std::size_t kMaxMarkupDepth = 16;
inline constexpr std::size_t kMaxMarkupDiagnostics = 64;

// One closed tag's emphasis range, in result-text UTF-8 bytes.
struct MarkupSpan {
    std::size_t start = 0;
    std::size_t end = 0;
    Style style{};

    bool operator==(const MarkupSpan& o) const {
        return start == o.start && end == o.end && style == o.style;
    }
    bool operator!=(const MarkupSpan& o) const { return !(*this == o); }
};

// Parsed markup output: sanitized text, byte-domain spans, diagnostics.
struct MarkupResult {
    std::string text;
    std::vector<MarkupSpan> spans;
    std::vector<Diagnostic> diagnostics;

    bool operator==(const MarkupResult& o) const;
    bool operator!=(const MarkupResult& o) const { return !(*this == o); }
};

// Parse bounded inline markup into sanitized text and byte-domain spans.
// The entry point is type-safe by construction (string_view + const
// TokenTable&); malformed markup never throws — it renders literally
// with structured diagnostics.
MarkupResult parse_markup(std::string_view text, const TokenTable& tokens);

} // namespace avui::style
