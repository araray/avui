// AVUI theme — file 04 §5.5.2 (AVUI-STY-003…007).
//
// A reusable, versioned theme = semantic token definitions + selector rules
// + state overlays + glyph sets. Construction is data-driven (plain fields /
// JSON) so the declarative loader of file 07 (M4) can build one without new
// code paths.
//
// Validation (compile_theme) enforces: selector-surface conformance
// (AVUI-STY-002, via the shared predicate core), token resolution
// (AVUI-STY-001), the non-color-indicator guarantee for every
// color-distinguished state (AVUI-STY-005), and ASCII glyph-set
// availability (AVUI-STY-006). A theme that fails validation is rejected
// whole — the previous theme stays in force (AVUI-CFG-022 analogue).
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <array>
#include <cstddef>
#include <cstdint>
#include <optional>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/backend/capabilities.hpp>
#include <avui/style/selector.hpp>
#include <avui/style/tokens.hpp>

namespace avui::style {

// --- State overlays (AVUI-STY-003) ---
// The fixed overlay application order IS the enum declaration order:
// disabled → stale → error → selected → focus. Later overlays win
// field-wise. `stale` is the provider-freshness projection (file 06 §7.6.5);
// the rest project from the Table 3.7 state dimensions via the closed
// pseudo-state set (AVUI-STY-002: no new state storage).
enum class StateOverlay : std::uint8_t {
    Disabled = 0,
    Stale = 1,
    Error = 2,
    Selected = 3,
    Focus = 4,
};
inline constexpr std::size_t kStateOverlayCount = 5;
std::string_view state_overlay_name(StateOverlay s) noexcept;
std::optional<StateOverlay> state_overlay_from_name(std::string_view name) noexcept;

// --- Glyph sets (AVUI-STY-006) ---
// The unicode sets (light, heavy, double, rounded, dashed) require
// `unicode.utf8`; the ASCII set (`+-|`) always works; no theme assumes
// UTF-8 [DS:THEME-020, DS:CMP-150].
enum class GlyphSetKind : std::uint8_t {
    Ascii,
    Light,
    Heavy,
    Double,
    Rounded,
    Dashed,
};
std::string_view glyph_set_kind_name(GlyphSetKind k) noexcept;
std::optional<GlyphSetKind> glyph_set_kind_from_name(std::string_view name) noexcept;

// Border weights double as the non-color focus indicator (AVUI-STY-005:
// "focus a heavy border" [DS:THEME-003]).
enum class BorderWeight : std::uint8_t {
    Ascii,
    Light,
    Heavy,
    Double,
    Rounded,
    Dashed,
};
std::string_view border_weight_name(BorderWeight w) noexcept;
std::optional<BorderWeight> border_weight_from_name(std::string_view name) noexcept;

struct GlyphSet {
    GlyphSetKind kind = GlyphSetKind::Ascii;
    // Box drawing.
    std::string top_left, top_right, bottom_left, bottom_right, horizontal,
        vertical;
    // Non-color state marks (AVUI-STY-005 [DS:THEME-003]): error carries ✕,
    // stale ○, selected a marker; ASCII fallbacks x / o / *.
    std::string error_mark;
    std::string stale_mark;
    std::string selected_mark;
    // Widget-catalog capability-aware marks (file 05): Button state and
    // ProgressBar track/fill/working indicators all have ASCII fallbacks.
    std::string disabled_mark;
    std::string unavailable_mark;
    std::string busy_mark;
    std::string progress_fill;
    std::string progress_track;
    std::string password_mask;

    bool requires_utf8() const noexcept {
        return kind != GlyphSetKind::Ascii;
    }
    BorderWeight border_weight() const noexcept {
        return static_cast<BorderWeight>(kind);
    }

    static GlyphSet ascii();
    static GlyphSet light();
    static GlyphSet heavy();
    static GlyphSet double_set();
    static GlyphSet rounded();
    static GlyphSet dashed();
    static GlyphSet of_kind(GlyphSetKind k);

    bool operator==(const GlyphSet& o) const {
        return kind == o.kind && top_left == o.top_left &&
               top_right == o.top_right && bottom_left == o.bottom_left &&
               bottom_right == o.bottom_right && horizontal == o.horizontal &&
               vertical == o.vertical && error_mark == o.error_mark &&
               stale_mark == o.stale_mark && selected_mark == o.selected_mark &&
               disabled_mark == o.disabled_mark &&
               unavailable_mark == o.unavailable_mark &&
               busy_mark == o.busy_mark &&
               progress_fill == o.progress_fill &&
               progress_track == o.progress_track &&
               password_mask == o.password_mask;
    }
};

// The non-color indicator a theme guarantees for a state (AVUI-STY-005). At
// least one of: an attribute difference, a glyph (explicit here, else the
// selected glyph set's mark for error/stale/selected), or a border weight
// (focus). A state overlay that distinguishes by color only is a theme
// validation error.
struct StateIndicator {
    Attrs attrs{};
    std::optional<std::string> glyph;       // explicit glyph override
    std::optional<BorderWeight> border;     // border-weight indicator

    bool operator==(const StateIndicator& o) const {
        return attrs == o.attrs && glyph == o.glyph && border == o.border;
    }
};

// --- Theme document (data-driven; the M4 loader builds these) ---

// Chain tier 2 (class rules) and tier 3 (class.part rules): a class rule
// matches widgets carrying the class tag; its part entries additionally
// style the widget's named sub-targets (file 05 "style role and named
// sub-targets"). Declaration order is significant: later rules in the same
// tier win field-wise (AVUI-STY-003).
struct ClassRule {
    std::string class_name; // style-surface `.class` (a tag predicate)
    StylePatch style;
    std::vector<std::pair<std::string, StylePatch>> parts; // part name → patch

    bool operator==(const ClassRule& o) const {
        return class_name == o.class_name && style == o.style &&
               parts == o.parts;
    }
};

// Chain tier 4 (tag rules): any style-surface selector, applied in
// declaration order.
struct TagRule {
    std::string selector;
    StylePatch style;

    bool operator==(const TagRule& o) const {
        return selector == o.selector && style == o.style;
    }
};

// A versioned, reusable theme document. The constructor seeds the built-in
// ASCII glyph set (AVUI-STY-006: always available) and the default non-color
// indicators of DS:THEME-003 (disabled dim; stale ○+dim; error ✕+reverse;
// selected marker+reverse; focus heavy border), so a minimally filled theme
// already satisfies AVUI-STY-005/006.
struct Theme {
    static constexpr std::string_view kSchema = "avui.theme/v1"; // provisional
    // (provisional spelling; the normative theme-document schema is owned by
    // file 07 and its loaders by files 11/12 — TODO(spec files 11/12, M4))

    std::string name;
    std::string version; // theme document version (semver string)

    TokenTable tokens;                     // semantic token definitions
    StylePatch defaults;                   // chain tier 1: theme.defaults
    std::vector<ClassRule> class_rules;    // tiers 2/3
    std::vector<TagRule> tag_rules;        // tier 4, declaration order
    // tier 6, indexed by StateOverlay (application order = enum order)
    std::array<StylePatch, kStateOverlayCount> overlays;
    std::array<StateIndicator, kStateOverlayCount> indicators;

    std::vector<GlyphSet> glyph_sets;      // always contains the ASCII set
    GlyphSetKind requested_glyph_set = GlyphSetKind::Light;

    Theme(); // seeds ASCII glyph set + default indicators

    bool operator==(const Theme& o) const {
        return name == o.name && version == o.version && tokens == o.tokens &&
               defaults == o.defaults && class_rules == o.class_rules &&
               tag_rules == o.tag_rules && overlays == o.overlays &&
               indicators == o.indicators && glyph_sets == o.glyph_sets &&
               requested_glyph_set == o.requested_glyph_set;
    }

    // Deterministic JSON form (nlohmann serializes object keys
    // lexicographically). Provisional data shape pending files 07/11/12.
    nlohmann::json to_json() const;
    // Parse + validate structure. Throws std::invalid_argument on schema
    // mismatch. Semantic validation (tokens, selectors, indicators) is
    // compile_theme's job.
    static Theme from_json(const nlohmann::json& j);
    static Theme deserialize(const std::string& bytes);
    std::string serialize() const { return to_json().dump(); }
};

// --- Compiled theme: every patch token-resolved, every selector compiled ---

struct CompiledTheme {
    std::string name;
    std::string version;

    Style defaults; // tier 1
    std::vector<std::pair<StyleSelector, Style>> class_rules; // tier 2
    // tier 3, flattened in declaration order (class rule order, then part
    // order within the rule): (class selector, part name, patch)
    struct ClassPartRule {
        StyleSelector selector;
        std::string part;
        Style style;
    };
    std::vector<ClassPartRule> class_part_rules;
    std::vector<std::pair<StyleSelector, Style>> tag_rules; // tier 4
    std::array<Style, kStateOverlayCount> overlays;           // tier 6
    std::array<StateIndicator, kStateOverlayCount> indicators;

    std::vector<GlyphSet> glyph_sets;
    GlyphSetKind requested_glyph_set = GlyphSetKind::Light;
    // Semantic token definitions the theme compiled against (AVUI-STY-009):
    // markup consumers and future token-dependent surfaces read the active
    // theme's vocabulary through this table.
    TokenTable tokens;
};

struct ThemeCompileResult {
    std::optional<CompiledTheme> theme; // absent iff any Error diagnostic
    std::vector<Diagnostic> diagnostics;
    bool ok() const noexcept { return theme.has_value(); }
};

// Compile + validate a theme. Diagnostics: unknown token references,
// selector-surface violations (forwarded from the predicate core, rebased),
// the AVUI-STY-005 non-color-indicator rule, the AVUI-STY-006 ASCII
// glyph-set rule, and structural requirements (name, version, part names).
ThemeCompileResult compile_theme(const Theme& theme,
                                 const tags::TypeRegistry* types = nullptr);

// Capability-gated glyph-set selection (AVUI-STY-006): a requested unicode
// set is honored only under `unicode.utf8`; otherwise (or when the requested
// kind is absent from the theme) the ASCII set answers — it is always
// present in a compiled theme. `force_ascii` is the render.ascii_only escape
// hatch (Table 5.1).
const GlyphSet& select_glyph_set(const std::vector<GlyphSet>& sets,
                                 GlyphSetKind requested,
                                 const backend::CapabilityProfile& caps,
                                 bool force_ascii = false);

// --- Bundled theme catalog (AVUI-STY-010; file 11 §F4) ---
// The ten curated catalog themes embedded from resources/themes/
// (byte-identical with the Python catalog). Loading is a lazy,
// side-effect-free read; installing the returned theme follows the STY-007
// atomic contract (global epoch bump + full damage through the queue lane).

// The bundled catalog names, in catalog order.
std::vector<std::string> builtin_theme_names();

// Load and compile one bundled catalog theme. Unknown names throw a
// structured avui::Error (code "theme.unknown_builtin"); a corrupt
// artifact surfaces the compile diagnostics' first code.
CompiledTheme load_builtin_theme(std::string_view name,
                                const tags::TypeRegistry* types = nullptr,
                                bool force_ascii = false);

// --- Programmatic theme derivation (AVUI-STY-011; file 11 §F5) ---
// MIRRORS the user-observable contract of textual's ColorSystem.generate
// (seed → complete, installable theme) over AVUI's fixed token
// vocabulary; recorded differences: the shade ladder walks Lab lightness
// (CIE76 truth, not HSL) and no string colors in or out. Pure and
// deterministic; the derived document is all-ASCII (ASCII glyph set,
// attribute-only indicators), so both runtimes serialize it byte-for-byte
// identically (shared derivation corpus, tests/style/data/).

// One ladder step = this fraction of the full Lab lightness range
// (textual's luminosity spread; §F5 provenance).
inline constexpr double kLuminositySpread = 0.15;

// Seed → complete, installable theme. NAMED and INDEXED seeds resolve
// through the active 16-color profile table first; a DEFAULT seed throws
// avui::Error (code "style.invalid_seed_color").
Theme derive_theme(std::string_view name, const Color& seed, bool dark = true);

} // namespace avui::style
