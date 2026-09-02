// AVUI semantic style tokens — file 04 §5.5.1 (AVUI-STY-001).
//
// Semantic tokens name roles rather than colors (`surface.default`,
// `text.primary`, `status.error`, `focus.border`, …), so one theme document
// can re-skin an application without touching widget code [SRC-A §19.3].
// Themes define token values; rules and widgets reference tokens by name.
// Unknown token references are diagnostics, never crashes.
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstddef>
#include <map>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include <avui/render/style.hpp>

namespace avui::style {

// Conventional token names from file 04 §5.5.1. The token namespace is open
// (themes may define arbitrary names for application use); these are the
// spellings the framework's own defaults and widgets reference.
inline constexpr std::string_view kTokenSurfaceDefault = "surface.default";
inline constexpr std::string_view kTokenTextPrimary = "text.primary";
inline constexpr std::string_view kTokenStatusError = "status.error";
inline constexpr std::string_view kTokenFocusBorder = "focus.border";

// Resource ceilings for untrusted theme input (AVUI-SEC-004). The final
// diagnostic slot is reserved for a visible truncation marker.
inline constexpr std::size_t kMaxStyleTokens = 4096;
inline constexpr std::size_t kMaxStyleDiagnostics = 4096;
inline constexpr std::size_t kMaxStyleDiagnosticBytes = 4096;

// Token-name grammar: dot-separated segments of [a-z 0-9 - _], ASCII-folded;
// bounds mirror the tag bounds of file 08 §9.1.1 (segment ≤ 32, total ≤ 64,
// AVUI-TAG-003 analogue).
bool valid_token_name(std::string_view name) noexcept;
// ASCII-lowercase fold + validity check; returns the folded name or nullopt.
std::optional<std::string> normalize_token_name(std::string_view name);

enum class DiagSeverity : std::uint8_t { Error, Warning };

// Style-layer diagnostic: a code, the context it arose in (token name,
// selector text, theme section, …), a message, and a correction hint —
// mirroring the diagnostic contract of AVUI-TAG-010.
struct Diagnostic {
    DiagSeverity severity;
    std::string code;    // "style.token.unknown", "style.selector.surface", …
    std::string context; // token name / selector text / theme section
    std::string message;
    std::string hint;
};

// A color field value in a theme document: either a concrete color or a
// semantic-token reference resolved at theme-compile time.
struct ColorRef {
    std::optional<Color> color;      // concrete value
    std::optional<std::string> token; // token name (normalized)

    bool operator==(const ColorRef& o) const {
        return color == o.color && token == o.token;
    }
};

// A theme-authoring style fragment: the pre-resolution form of a Style in
// which color fields (and the patch as a whole) may reference semantic
// tokens. Token references resolve at theme-compile time; the compiled form
// is the frozen Style record of M1a (AVUI-STY-001).
struct StylePatch {
    // Whole-patch token base: when set, the referenced token's Style is the
    // base and the concrete fields below override it field-wise.
    std::optional<std::string> token;
    std::optional<ColorRef> fg;
    std::optional<ColorRef> bg;
    Attrs attrs{}; // union-merged (Style::merge semantics)

    bool operator==(const StylePatch& o) const {
        return token == o.token && fg == o.fg && bg == o.bg &&
               attrs == o.attrs;
    }
};

// Named semantic token table owned by a theme. Definitions are validated and
// normalized; lookups are by normalized name.
class TokenTable {
public:
    // Define/redefine a token. Returns false (and reports via `diag` when
    // non-null) on an invalid name or a new definition beyond the table
    // ceiling; nothing is defined then. Redefinition remains legal at the
    // ceiling.
    bool define(std::string_view name, Style value,
                Diagnostic* diag = nullptr);

    const Style* find(std::string_view name) const; // nullptr when undefined
    bool contains(std::string_view name) const { return find(name) != nullptr; }
    std::size_t size() const noexcept { return tokens_.size(); }

    // Defined token names, sorted (deterministic iteration for serialization
    // and diagnostics).
    std::vector<std::string> names() const;

    bool operator==(const TokenTable& o) const { return tokens_ == o.tokens_; }

private:
    std::map<std::string, Style> tokens_; // normalized name → value
};

// Resolve a patch to a concrete Style against the token table
// (AVUI-STY-001 merge semantics): whole-patch token base first, then the
// concrete fields field-wise. Unknown token references append an Error
// diagnostic to `diags` (when non-null) and the affected field is dropped —
// a diagnostic, never a crash. `context` names the originating theme
// section for the diagnostic.
Style resolve_patch(const StylePatch& patch, const TokenTable& tokens,
                    std::vector<Diagnostic>* diags = nullptr,
                    std::string_view context = {});

} // namespace avui::style
