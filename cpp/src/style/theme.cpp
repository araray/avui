// Theme implementation — file 04 §5.5.2 (AVUI-STY-003…007).
#include <avui/core/error.hpp>
#include <avui/style/theme.hpp>
#include <avui/style/theme_catalog_artifacts.generated.hpp>

#include <array>
#include <cmath>
#include <stdexcept>

namespace avui::style {

// --- names ---

std::string_view state_overlay_name(StateOverlay s) noexcept {
    switch (s) {
    case StateOverlay::Disabled: return "disabled";
    case StateOverlay::Stale:    return "stale";
    case StateOverlay::Error:    return "error";
    case StateOverlay::Selected: return "selected";
    case StateOverlay::Focus:    return "focus";
    }
    return "?";
}

std::optional<StateOverlay> state_overlay_from_name(std::string_view name) noexcept {
    for (std::size_t i = 0; i < kStateOverlayCount; ++i) {
        const auto s = static_cast<StateOverlay>(i);
        if (state_overlay_name(s) == name)
            return s;
    }
    return std::nullopt;
}

std::string_view glyph_set_kind_name(GlyphSetKind k) noexcept {
    switch (k) {
    case GlyphSetKind::Ascii:   return "ascii";
    case GlyphSetKind::Light:   return "light";
    case GlyphSetKind::Heavy:   return "heavy";
    case GlyphSetKind::Double:  return "double";
    case GlyphSetKind::Rounded: return "rounded";
    case GlyphSetKind::Dashed:  return "dashed";
    }
    return "?";
}

std::optional<GlyphSetKind> glyph_set_kind_from_name(std::string_view name) noexcept {
    for (std::size_t i = 0; i <= static_cast<std::size_t>(GlyphSetKind::Dashed); ++i) {
        const auto k = static_cast<GlyphSetKind>(i);
        if (glyph_set_kind_name(k) == name)
            return k;
    }
    return std::nullopt;
}

std::string_view border_weight_name(BorderWeight w) noexcept {
    return glyph_set_kind_name(static_cast<GlyphSetKind>(w));
}

std::optional<BorderWeight> border_weight_from_name(std::string_view name) noexcept {
    if (auto k = glyph_set_kind_from_name(name))
        return static_cast<BorderWeight>(*k);
    return std::nullopt;
}

// --- built-in glyph sets (AVUI-STY-005/006; DS:THEME-003, DS:THEME-020) ---

GlyphSet GlyphSet::ascii() {
    GlyphSet g;
    g.kind = GlyphSetKind::Ascii;
    g.top_left = g.top_right = g.bottom_left = g.bottom_right = "+";
    g.horizontal = "-";
    g.vertical = "|";
    g.error_mark = "x";
    g.stale_mark = "o";
    g.selected_mark = "*";
    g.disabled_mark = "!";
    g.unavailable_mark = "?";
    g.busy_mark = "*";
    g.progress_fill = "#";
    g.progress_track = "-";
    g.password_mask = "*";
    return g;
}

GlyphSet GlyphSet::light() {
    GlyphSet g;
    g.kind = GlyphSetKind::Light;
    g.top_left = "\xE2\x94\x8C";     // ┌
    g.top_right = "\xE2\x94\x90";    // ┐
    g.bottom_left = "\xE2\x94\x94";  // └
    g.bottom_right = "\xE2\x94\x98"; // ┘
    g.horizontal = "\xE2\x94\x80";   // ─
    g.vertical = "\xE2\x94\x82";     // │
    g.error_mark = "\xE2\x9C\x95";   // ✕
    g.stale_mark = "\xE2\x97\x8B";   // ○
    g.selected_mark = "\xE2\x97\x8F";// ●
    g.disabled_mark = "\xE2\x8A\x98";    // ⊘
    g.unavailable_mark = "\xE2\x88\x85"; // ∅
    g.busy_mark = "\xE2\x97\x8C";        // ◌
    g.progress_fill = "\xE2\x96\x88";    // █
    g.progress_track = "\xE2\x96\x91";   // ░
    g.password_mask = "\xE2\x80\xA2";    // •
    return g;
}

GlyphSet GlyphSet::heavy() {
    GlyphSet g = light();
    g.kind = GlyphSetKind::Heavy;
    g.top_left = "\xE2\x94\x8F";     // ┏
    g.top_right = "\xE2\x94\x93";    // ┓
    g.bottom_left = "\xE2\x94\x97";  // ┗
    g.bottom_right = "\xE2\x94\x9B"; // ┛
    g.horizontal = "\xE2\x94\x81";   // ━
    g.vertical = "\xE2\x94\x83";     // ┃
    return g;
}

GlyphSet GlyphSet::double_set() {
    GlyphSet g = light();
    g.kind = GlyphSetKind::Double;
    g.top_left = "\xE2\x95\x94";     // ╔
    g.top_right = "\xE2\x95\x97";    // ╗
    g.bottom_left = "\xE2\x95\x9A";  // ╚
    g.bottom_right = "\xE2\x95\x9D"; // ╝
    g.horizontal = "\xE2\x95\x90";   // ═
    g.vertical = "\xE2\x95\x91";     // ║
    return g;
}

GlyphSet GlyphSet::rounded() {
    GlyphSet g = light();
    g.kind = GlyphSetKind::Rounded;
    g.top_left = "\xE2\x95\xAD";     // ╭
    g.top_right = "\xE2\x95\xAE";    // ╮
    g.bottom_left = "\xE2\x95\xB0";  // ╰
    g.bottom_right = "\xE2\x95\xAF"; // ╯
    return g;
}

GlyphSet GlyphSet::dashed() {
    GlyphSet g = light();
    g.kind = GlyphSetKind::Dashed;
    g.horizontal = "\xE2\x95\x8C";   // ╌
    g.vertical = "\xE2\x95\x8E";     // ╎
    return g;
}

GlyphSet GlyphSet::of_kind(GlyphSetKind k) {
    switch (k) {
    case GlyphSetKind::Ascii:   return ascii();
    case GlyphSetKind::Light:   return light();
    case GlyphSetKind::Heavy:   return heavy();
    case GlyphSetKind::Double:  return double_set();
    case GlyphSetKind::Rounded: return rounded();
    case GlyphSetKind::Dashed:  return dashed();
    }
    return ascii();
}

// --- Theme ---

Theme::Theme() {
    // AVUI-STY-006: the ASCII set is always available.
    glyph_sets.push_back(GlyphSet::ascii());
    // Default non-color indicators (AVUI-STY-005 [DS:THEME-003]).
    indicators[static_cast<std::size_t>(StateOverlay::Disabled)].attrs =
        Attrs{}.with(Attr::Dim);
    indicators[static_cast<std::size_t>(StateOverlay::Stale)].attrs =
        Attrs{}.with(Attr::Dim);
    indicators[static_cast<std::size_t>(StateOverlay::Error)].attrs =
        Attrs{}.with(Attr::Reverse);
    indicators[static_cast<std::size_t>(StateOverlay::Selected)].attrs =
        Attrs{}.with(Attr::Reverse);
    indicators[static_cast<std::size_t>(StateOverlay::Focus)].border =
        BorderWeight::Heavy;
}

namespace {

std::size_t oidx(StateOverlay s) { return static_cast<std::size_t>(s); }

// --- JSON helpers. Color encoding is the M1a Schema 5.2 convention: null =
// default/unset, {"n":i} named 0-15, {"i":i} indexed 0-255, {"r","g","b"}
// truecolor.

nlohmann::json color_to_json(const Color& c) {
    switch (c.kind) {
    case Color::Kind::Default: return nullptr;
    case Color::Kind::Named:   return {{"n", c.index}};
    case Color::Kind::Indexed: return {{"i", c.index}};
    case Color::Kind::Rgb:     return {{"r", c.r}, {"g", c.g}, {"b", c.b}};
    }
    return nullptr;
}

Color color_from_json(const nlohmann::json& j) {
    if (j.is_null())
        return Color::default_color();
    if (j.contains("n"))
        return Color::named(j.at("n").get<std::uint8_t>());
    if (j.contains("i"))
        return Color::indexed(j.at("i").get<std::uint8_t>());
    if (j.contains("r") && j.contains("g") && j.contains("b"))
        return Color::rgb(j.at("r").get<std::uint8_t>(),
                          j.at("g").get<std::uint8_t>(),
                          j.at("b").get<std::uint8_t>());
    throw std::invalid_argument("avui theme JSON: invalid color encoding");
}

const std::pair<std::string_view, Attr> kAttrNames[] = {
    {"bold", Attr::Bold},       {"dim", Attr::Dim},
    {"italic", Attr::Italic},   {"underline", Attr::Underline},
    {"reverse", Attr::Reverse}, {"blink", Attr::Blink},
    {"strike", Attr::Strike},   {"underline-double", Attr::UnderlineDouble},
    {"conceal", Attr::Conceal},
};

nlohmann::json attrs_to_json(Attrs a) {
    nlohmann::json out = nlohmann::json::array();
    for (const auto& [name, attr] : kAttrNames)
        if (a.has(attr))
            out.push_back(std::string(name));
    return out;
}

Attrs attrs_from_json(const nlohmann::json& j) {
    Attrs out{};
    for (const auto& item : j) {
        const std::string name = item.get<std::string>();
        bool known = false;
        for (const auto& [n, attr] : kAttrNames)
            if (n == name) {
                out = out.with(attr);
                known = true;
            }
        if (!known)
            throw std::invalid_argument("avui theme JSON: unknown attribute '" +
                                        name + "'");
    }
    return out;
}

nlohmann::json style_to_json(const Style& s) {
    nlohmann::json j = nlohmann::json::object();
    if (s.fg)
        j["fg"] = color_to_json(*s.fg);
    if (s.bg)
        j["bg"] = color_to_json(*s.bg);
    if (s.attrs.bits)
        j["attrs"] = attrs_to_json(s.attrs);
    return j;
}

Style style_from_json(const nlohmann::json& j) {
    Style s;
    if (j.contains("fg"))
        s.fg = color_from_json(j.at("fg"));
    if (j.contains("bg"))
        s.bg = color_from_json(j.at("bg"));
    if (j.contains("attrs"))
        s.attrs = attrs_from_json(j.at("attrs"));
    return s;
}

nlohmann::json color_ref_to_json(const ColorRef& r) {
    if (r.token)
        return {{"token", *r.token}};
    if (r.color)
        return color_to_json(*r.color);
    return nullptr;
}

ColorRef color_ref_from_json(const nlohmann::json& j) {
    ColorRef r;
    if (j.is_object() && j.contains("token")) {
        auto name = normalize_token_name(j.at("token").get<std::string>());
        if (!name)
            throw std::invalid_argument("avui theme JSON: invalid token name");
        r.token = std::move(*name);
    } else {
        r.color = color_from_json(j);
    }
    return r;
}

nlohmann::json patch_to_json(const StylePatch& p) {
    nlohmann::json j = nlohmann::json::object();
    if (p.token)
        j["token"] = *p.token;
    if (p.fg)
        j["fg"] = color_ref_to_json(*p.fg);
    if (p.bg)
        j["bg"] = color_ref_to_json(*p.bg);
    if (p.attrs.bits)
        j["attrs"] = attrs_to_json(p.attrs);
    return j;
}

StylePatch patch_from_json(const nlohmann::json& j) {
    StylePatch p;
    if (j.contains("token")) {
        auto name = normalize_token_name(j.at("token").get<std::string>());
        if (!name)
            throw std::invalid_argument("avui theme JSON: invalid token name");
        p.token = std::move(*name);
    }
    if (j.contains("fg"))
        p.fg = color_ref_from_json(j.at("fg"));
    if (j.contains("bg"))
        p.bg = color_ref_from_json(j.at("bg"));
    if (j.contains("attrs"))
        p.attrs = attrs_from_json(j.at("attrs"));
    return p;
}

nlohmann::json indicator_to_json(const StateIndicator& ind) {
    nlohmann::json j = nlohmann::json::object();
    if (ind.attrs.bits)
        j["attrs"] = attrs_to_json(ind.attrs);
    if (ind.glyph)
        j["glyph"] = *ind.glyph;
    if (ind.border)
        j["border"] = std::string(border_weight_name(*ind.border));
    return j;
}

StateIndicator indicator_from_json(const nlohmann::json& j) {
    StateIndicator ind;
    if (j.contains("attrs"))
        ind.attrs = attrs_from_json(j.at("attrs"));
    if (j.contains("glyph")) {
        ind.glyph = j.at("glyph").get<std::string>();
        if (ind.glyph->empty())
            throw std::invalid_argument("avui theme JSON: empty indicator glyph");
    }
    if (j.contains("border")) {
        auto w = border_weight_from_name(j.at("border").get<std::string>());
        if (!w)
            throw std::invalid_argument(
                "avui theme JSON: unknown border weight");
        ind.border = *w;
    }
    return ind;
}

} // namespace

nlohmann::json Theme::to_json() const {
    nlohmann::json j = nlohmann::json::object();
    j["schema"] = std::string(kSchema);
    j["name"] = name;
    j["version"] = version;

    nlohmann::json tokens = nlohmann::json::object();
    for (const std::string& n : this->tokens.names())
        tokens[n] = style_to_json(*this->tokens.find(n));
    j["tokens"] = std::move(tokens);

    j["defaults"] = patch_to_json(defaults);

    nlohmann::json classes = nlohmann::json::array();
    for (const ClassRule& cr : class_rules) {
        nlohmann::json c = nlohmann::json::object();
        c["class"] = cr.class_name;
        c["style"] = patch_to_json(cr.style);
        nlohmann::json parts = nlohmann::json::array();
        for (const auto& [part, patch] : cr.parts)
            parts.push_back({{"part", part}, {"style", patch_to_json(patch)}});
        c["parts"] = std::move(parts);
        classes.push_back(std::move(c));
    }
    j["classes"] = std::move(classes);

    nlohmann::json rules = nlohmann::json::array();
    for (const TagRule& tr : tag_rules)
        rules.push_back({{"selector", tr.selector},
                         {"style", patch_to_json(tr.style)}});
    j["rules"] = std::move(rules);

    nlohmann::json overlays = nlohmann::json::object();
    nlohmann::json indicators = nlohmann::json::object();
    for (std::size_t i = 0; i < kStateOverlayCount; ++i) {
        const auto s = static_cast<StateOverlay>(i);
        const std::string n(state_overlay_name(s));
        overlays[n] = patch_to_json(this->overlays[i]);
        indicators[n] = indicator_to_json(this->indicators[i]);
    }
    j["overlays"] = std::move(overlays);
    j["indicators"] = std::move(indicators);

    nlohmann::json sets = nlohmann::json::array();
    for (const GlyphSet& g : glyph_sets)
        sets.push_back(std::string(glyph_set_kind_name(g.kind)));
    j["glyphs"] = {{"requested",
                    std::string(glyph_set_kind_name(requested_glyph_set))},
                   {"sets", std::move(sets)}};
    return j;
}

Theme Theme::from_json(const nlohmann::json& j) {
    if (!j.is_object())
        throw std::invalid_argument("avui theme JSON: theme must be an object");
    if (!j.contains("schema") || j.at("schema") != std::string(kSchema))
        throw std::invalid_argument("avui theme JSON: schema must be '" +
                                    std::string(kSchema) + "'");
    Theme t; // seeds ASCII glyph set + default indicators
    t.name = j.value("name", std::string());
    t.version = j.value("version", std::string());

    if (j.contains("tokens"))
        for (const auto& [name, sj] : j.at("tokens").items()) {
            if (!t.tokens.define(name, style_from_json(sj)))
                throw std::invalid_argument("avui theme JSON: invalid token "
                                            "name '" +
                                            name + "'");
        }
    if (j.contains("defaults"))
        t.defaults = patch_from_json(j.at("defaults"));
    if (j.contains("classes"))
        for (const auto& cj : j.at("classes")) {
            ClassRule cr;
            cr.class_name = cj.at("class").get<std::string>();
            cr.style = patch_from_json(cj.value("style", nlohmann::json::object()));
            for (const auto& pj : cj.value("parts", nlohmann::json::array()))
                cr.parts.emplace_back(pj.at("part").get<std::string>(),
                                      patch_from_json(pj.at("style")));
            t.class_rules.push_back(std::move(cr));
        }
    if (j.contains("rules"))
        for (const auto& rj : j.at("rules"))
            t.tag_rules.push_back(
                TagRule{rj.at("selector").get<std::string>(),
                        patch_from_json(rj.at("style"))});
    if (j.contains("overlays"))
        for (const auto& [name, pj] : j.at("overlays").items()) {
            auto s = state_overlay_from_name(name);
            if (!s)
                throw std::invalid_argument("avui theme JSON: unknown overlay "
                                            "state '" +
                                            name + "'");
            t.overlays[oidx(*s)] = patch_from_json(pj);
        }
    if (j.contains("indicators"))
        for (const auto& [name, ij] : j.at("indicators").items()) {
            auto s = state_overlay_from_name(name);
            if (!s)
                throw std::invalid_argument("avui theme JSON: unknown "
                                            "indicator state '" +
                                            name + "'");
            t.indicators[oidx(*s)] = indicator_from_json(ij);
        }
    if (j.contains("glyphs")) {
        const auto& gj = j.at("glyphs");
        if (gj.contains("requested")) {
            auto k = glyph_set_kind_from_name(
                gj.at("requested").get<std::string>());
            if (!k)
                throw std::invalid_argument("avui theme JSON: unknown glyph "
                                            "set kind");
            t.requested_glyph_set = *k;
        }
        if (gj.contains("sets")) {
            t.glyph_sets.clear();
            for (const auto& kj : gj.at("sets")) {
                auto k = glyph_set_kind_from_name(kj.get<std::string>());
                if (!k)
                    throw std::invalid_argument("avui theme JSON: unknown "
                                                "glyph set kind");
                t.glyph_sets.push_back(GlyphSet::of_kind(*k));
            }
        }
    }
    return t;
}

Theme Theme::deserialize(const std::string& bytes) {
    return from_json(nlohmann::json::parse(bytes));
}

// --- compilation + validation ---

namespace {

bool valid_ident(std::string_view s) noexcept {
    if (s.empty())
        return false;
    for (char c : s)
        if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
              (c >= '0' && c <= '9') || c == '-' || c == '_'))
            return false;
    return true;
}

void forward_selector_diags(const SelectorResult& r, const std::string& context,
                            std::vector<Diagnostic>& diags, bool& failed) {
    for (const tags::Diagnostic& d : r.diagnostics) {
        if (d.severity == tags::DiagSeverity::Error)
            failed = true;
        diags.push_back(Diagnostic{
            d.severity == tags::DiagSeverity::Error ? DiagSeverity::Error
                                                    : DiagSeverity::Warning,
            d.code, context, d.message, d.hint});
    }
}

// AVUI-STY-005: a state distinguished by color must also carry a non-color
// indicator — an attribute (overlay or indicator), an explicit glyph, a
// border weight, or the selected glyph set's state mark (error/stale/
// selected; the always-present ASCII set supplies x/o/*).
bool has_non_color_indicator(const Theme& t, StateOverlay s,
                             const Style& overlay) {
    const StateIndicator& ind = t.indicators[oidx(s)];
    if (overlay.attrs.bits != 0 || ind.attrs.bits != 0 || ind.glyph ||
        ind.border)
        return true;
    for (const GlyphSet& g : t.glyph_sets) {
        if (g.kind != GlyphSetKind::Ascii)
            continue;
        switch (s) {
        case StateOverlay::Error:
            if (!g.error_mark.empty()) return true;
            break;
        case StateOverlay::Stale:
            if (!g.stale_mark.empty()) return true;
            break;
        case StateOverlay::Selected:
            if (!g.selected_mark.empty()) return true;
            break;
        case StateOverlay::Disabled:
        case StateOverlay::Focus:
            break;
        }
    }
    return false;
}

} // namespace

ThemeCompileResult compile_theme(const Theme& theme,
                                 const tags::TypeRegistry* types) {
    ThemeCompileResult result;
    auto& diags = result.diagnostics;
    bool failed = false;
    auto error = [&](std::string code, std::string context, std::string msg,
                     std::string hint) {
        failed = true;
        diags.push_back(Diagnostic{DiagSeverity::Error, std::move(code),
                                   std::move(context), std::move(msg),
                                   std::move(hint)});
    };

    if (theme.name.empty())
        error("style.theme.name", "theme.name", "theme has no name",
              "a reusable theme declares name and version");
    if (theme.version.empty())
        error("style.theme.version", "theme.version", "theme has no version",
              "themes are versioned documents, e.g. \"1.0.0\"");

    CompiledTheme ct;
    ct.name = theme.name;
    ct.version = theme.version;
    ct.defaults = resolve_patch(theme.defaults, theme.tokens, &diags,
                                "theme.defaults");
    for (const Diagnostic& d : diags)
        if (d.severity == DiagSeverity::Error)
            failed = true;

    // Tier 2/3: class rules and class.part rules (declaration order).
    for (const ClassRule& cr : theme.class_rules) {
        const std::string ctx = "class rule ." + cr.class_name;
        if (!valid_ident(cr.class_name)) {
            error("style.theme.class_name", ctx,
                  "invalid class name '" + cr.class_name + "'",
                  "class names are ident characters [A-Za-z0-9-_]");
            continue;
        }
        SelectorResult sel = compile_selector("." + cr.class_name, types);
        forward_selector_diags(sel, ctx, diags, failed);
        const Style style =
            resolve_patch(cr.style, theme.tokens, &diags, ctx);
        if (sel.ok())
            ct.class_rules.emplace_back(std::move(*sel.selector), style);
        for (const auto& [part, patch] : cr.parts) {
            const std::string pctx = ctx + "." + part;
            if (!valid_ident(part)) {
                error("style.theme.part_name", pctx,
                      "invalid part name '" + part + "'",
                      "part names are the widget type's declared sub-targets "
                      "(file 05), spelled with ident characters");
                continue;
            }
            SelectorResult psel = compile_selector("." + cr.class_name, types);
            forward_selector_diags(psel, pctx, diags, failed);
            const Style pstyle =
                resolve_patch(patch, theme.tokens, &diags, pctx);
            if (psel.ok())
                ct.class_part_rules.push_back(CompiledTheme::ClassPartRule{
                    std::move(*psel.selector), part, pstyle});
        }
    }

    // Tier 4: tag rules in declaration order.
    for (const TagRule& tr : theme.tag_rules) {
        const std::string ctx = "rule '" + tr.selector + "'";
        SelectorResult sel = compile_selector(tr.selector, types);
        forward_selector_diags(sel, ctx, diags, failed);
        const Style style =
            resolve_patch(tr.style, theme.tokens, &diags, ctx);
        if (sel.ok())
            ct.tag_rules.emplace_back(std::move(*sel.selector), style);
    }

    // Tier 6: state overlays.
    for (std::size_t i = 0; i < kStateOverlayCount; ++i) {
        const auto s = static_cast<StateOverlay>(i);
        ct.overlays[i] = resolve_patch(
            theme.overlays[i], theme.tokens, &diags,
            "overlay." + std::string(state_overlay_name(s)));
        ct.indicators[i] = theme.indicators[i];
    }
    for (const Diagnostic& d : diags)
        if (d.severity == DiagSeverity::Error)
            failed = true;

    // AVUI-STY-005: every color-distinguished state carries a non-color
    // indicator.
    for (std::size_t i = 0; i < kStateOverlayCount; ++i) {
        const auto s = static_cast<StateOverlay>(i);
        const Style& ov = ct.overlays[i];
        const bool color_distinguished = ov.fg.has_value() || ov.bg.has_value();
        if (color_distinguished &&
            !has_non_color_indicator(theme, s, ov)) {
            error("style.theme.color_only_state",
                  "overlay." + std::string(state_overlay_name(s)),
                  "state '" + std::string(state_overlay_name(s)) +
                      "' is distinguished by color only (AVUI-STY-005)",
                  "add an attribute (e.g. reverse/dim), a glyph mark, or a "
                  "border weight to the state's indicator");
        }
    }

    // AVUI-STY-006: the ASCII glyph set must always be available.
    bool has_ascii = false;
    for (const GlyphSet& g : theme.glyph_sets)
        if (g.kind == GlyphSetKind::Ascii)
            has_ascii = true;
    if (!has_ascii)
        error("style.theme.no_ascii_glyphs", "glyphs",
              "theme has no ASCII glyph set (AVUI-STY-006)",
              "the ASCII set ('+-|') must always be available; no theme "
              "assumes UTF-8");
    ct.glyph_sets = theme.glyph_sets;
    ct.requested_glyph_set = theme.requested_glyph_set;
    ct.tokens = theme.tokens;

    if (!failed)
        result.theme = std::move(ct);
    return result;
}

const GlyphSet& select_glyph_set(const std::vector<GlyphSet>& sets,
                                 GlyphSetKind requested,
                                 const backend::CapabilityProfile& caps,
                                 bool force_ascii) {
    if (sets.empty())
        throw std::invalid_argument(
            "avui::style::select_glyph_set: no glyph sets");
    const GlyphSet* ascii = nullptr;
    for (const GlyphSet& g : sets)
        if (g.kind == GlyphSetKind::Ascii)
            ascii = &g;
    const GlyphSet& fallback = ascii ? *ascii : sets.front();
    // Unicode sets require unicode.utf8; the ASCII set always works
    // (AVUI-STY-006). render.ascii_only forces the fallback (Table 5.1).
    if (force_ascii || !caps.unicode.utf8 || requested == GlyphSetKind::Ascii)
        return fallback;
    for (const GlyphSet& g : sets)
        if (g.kind == requested)
            return g;
    return fallback; // requested set absent: never assume UTF-8
}

// --- Bundled theme catalog (AVUI-STY-010; file 11 §F4) ---

std::vector<std::string> builtin_theme_names() {
    std::vector<std::string> names;
    names.reserve(generated::kBuiltinThemeArtifactCount);
    for (const auto& artifact : generated::kBuiltinThemeArtifacts)
        names.emplace_back(artifact.name);
    return names;
}

namespace {

const generated::BuiltinThemeArtifact* find_builtin_artifact(
    std::string_view name) {
    for (const auto& artifact : generated::kBuiltinThemeArtifacts)
        if (artifact.name == name)
            return &artifact;
    return nullptr;
}

Error catalog_argument_error(std::string_view name, std::string code,
                            std::string message) {
    nlohmann::json context = nlohmann::json::object();
    context["name"] = std::string(name);
    context["parameter"] = "name";
    context["source"] = "avui.style.load_builtin_theme";
    Error::Options options;
    options.code = std::move(code);
    options.context = std::move(context);
    options.retry_safe = true;
    return Error(std::move(message), options);
}

} // namespace

CompiledTheme load_builtin_theme(std::string_view name,
                                const tags::TypeRegistry* types,
                                bool force_ascii) {
    if (name.empty())
        throw std::invalid_argument(
            "avui::style::load_builtin_theme: name must be non-empty");
    const auto* artifact = find_builtin_artifact(name);
    if (artifact == nullptr)
        throw catalog_argument_error(
            name, "theme.unknown_builtin",
            "builtin theme '" + std::string(name) +
                "' is unknown to the bundled catalog");
    Theme theme = Theme::deserialize(std::string(artifact->json));
    if (force_ascii)
        theme.requested_glyph_set = GlyphSetKind::Ascii;
    const ThemeCompileResult compiled = compile_theme(theme, types);
    if (!compiled.ok()) {
        throw catalog_argument_error(
            name, compiled.diagnostics.empty()
                      ? std::string("style.theme")
                      : compiled.diagnostics.front().code,
            "builtin theme '" + std::string(name) +
                "' failed to compile");
    }
    return *compiled.theme;
}

// --- Programmatic theme derivation (AVUI-STY-011; file 11 §F5) ---

namespace {

constexpr std::size_t kMaxDeriveNameBytes = 4096;

// Neutral lightness anchors: [dark, light] x [surface, surface-alt,
// text, text-muted].
constexpr double kNeutralLightness[2][4] = {
    {12.0, 19.0, 93.0, 64.0},
    {96.0, 90.0, 17.0, 45.0},
};
constexpr double kNeutralChroma = 0.15;

// State anchors: [dark, light] x [error, stale, disabled] x [r, g, b].
constexpr std::uint8_t kStateAnchors[2][3][3] = {
    {{215, 95, 95}, {94, 104, 117}, {108, 108, 108}},
    {{175, 40, 40}, {110, 118, 129}, {152, 152, 152}},
};

struct DeriveLab {
    double l, a, b;
};

// sRGB -> CIE L*a*b* (D65), in the pow form the Python twin uses so the
// derivation corpus pins bit-identical ladder values across runtimes.
DeriveLab derive_seed_lab(std::uint8_t ri, std::uint8_t gi,
                         std::uint8_t bi) {
    auto lin = [](std::uint8_t c) {
        const double v = static_cast<double>(c) / 255.0;
        return v <= 0.04045 ? v / 12.92 : std::pow((v + 0.055) / 1.055, 2.4);
    };
    const double r = lin(ri), g = lin(gi), b = lin(bi);
    const double x = (r * 0.4124 + g * 0.3576 + b * 0.1805) * 100.0;
    const double y = (r * 0.2126 + g * 0.7152 + b * 0.0722) * 100.0;
    const double z = (r * 0.0193 + g * 0.1192 + b * 0.9505) * 100.0;
    auto f = [](double t) {
        return t > 0.008856 ? std::pow(t, 1.0 / 3.0)
                            : 7.787 * t + 16.0 / 116.0;
    };
    const double fx = f(x / 95.047), fy = f(y / 100.0), fz = f(z / 108.883);
    return DeriveLab{116.0 * fy - 16.0, 500.0 * (fx - fy), 200.0 * (fy - fz)};
}

// Lab -> sRGB (the inverse of the transform above), channel-rounded with the
// same floor(+0.5) the Python twin uses.
std::array<std::uint8_t, 3> derive_lab_to_rgb(double lightness, double a,
                                             double b) {
    const double fy = (lightness + 16.0) / 116.0;
    const double fx = fy + a / 500.0;
    const double fz = fy - b / 200.0;
    auto inv = [](double v) {
        const double cube = v * v * v;
        return cube > 0.008856 ? cube : (v - 16.0 / 116.0) / 7.787;
    };
    const double x = inv(fx) * 95.047;
    const double y = inv(fy) * 100.0;
    const double z = inv(fz) * 108.883;
    const double linear[3] = {
        (x * 3.2406 + y * -1.5372 + z * -0.4986) / 100.0,
        (x * -0.9689 + y * 1.8758 + z * 0.0415) / 100.0,
        (x * 0.0557 + y * -0.2040 + z * 1.0570) / 100.0,
    };
    std::array<std::uint8_t, 3> out{};
    for (std::size_t i = 0; i < 3; ++i) {
        const double v = linear[i];
        const double scaled =
            v <= 0.0031308
                ? 12.92 * v
                : 1.055 * std::pow(v, 1.0 / 2.4) - 0.055;
        double channel = std::floor(scaled * 255.0 + 0.5);
        if (channel < 0.0)
            channel = 0.0;
        if (channel > 255.0)
            channel = 255.0;
        out[i] = static_cast<std::uint8_t>(channel);
    }
    return out;
}

std::array<std::uint8_t, 3> derive_shade(const DeriveLab& lab,
                                       double lightness,
                                       double chroma_scale) {
    double target = lightness;
    if (target < 0.0)
        target = 0.0;
    if (target > 100.0)
        target = 100.0;
    return derive_lab_to_rgb(target, lab.a * chroma_scale,
                           lab.b * chroma_scale);
}

Error derive_argument_error(std::string code, std::string parameter,
                          std::string message) {
    nlohmann::json context = nlohmann::json::object();
    context["parameter"] = std::move(parameter);
    context["source"] = "avui.style.derive_theme";
    Error::Options options;
    options.code = std::move(code);
    options.context = std::move(context);
    options.retry_safe = true;
    return Error(std::move(message), options);
}

} // namespace

Theme derive_theme(std::string_view name, const Color& seed, bool dark) {
    if (name.empty() || name.size() > kMaxDeriveNameBytes)
        throw derive_argument_error(
            "style.invalid_theme_name", "name",
            "derive_theme name must be non-empty bounded text");
    if (seed.kind == Color::Kind::Default)
        throw derive_argument_error(
            "style.invalid_seed_color", "seed",
            "derive_theme seed color must not be DEFAULT");
    std::uint8_t r = 0, g = 0, b = 0;
    switch (seed.kind) {
    case Color::Kind::Named:
    case Color::Kind::Indexed:
        // The active 16-color profile table resolves the seed first
        // (STY-014 will make the table selectable; today it is the
        // hardcoded system-16 table).
        xterm_256_rgb(seed.index, r, g, b);
        break;
    default:
        r = seed.r;
        g = seed.g;
        b = seed.b;
        break;
    }

    const DeriveLab lab = derive_seed_lab(r, g, b);
    const double step = kLuminositySpread * 100.0;
    const std::size_t mode = dark ? 0 : 1;
    Theme t;
    t.name = std::string(name);
    t.version = "1.0.0";
    const auto put = [&t](const std::string& token, std::uint8_t cr,
                        std::uint8_t cg, std::uint8_t cb) {
        Style s;
        s.fg = Color::rgb(cr, cg, cb);
        (void)t.tokens.define(token, s);
    };

    // The 7-shade accent ladder (§F5: lighten-3..1, seed, darken-1..3).
    put("accent", r, g, b);
    for (int rung = 1; rung <= 3; ++rung) {
        const std::array<std::uint8_t, 3> lighter =
            derive_shade(lab, lab.l + rung * step, 1.0);
        const std::array<std::uint8_t, 3> darker =
            derive_shade(lab, lab.l - rung * step, 1.0);
        put("accent.lighten-" + std::to_string(rung),
            lighter[0], lighter[1], lighter[2]);
        put("accent.darken-" + std::to_string(rung),
            darker[0], darker[1], darker[2]);
    }

    // Neutrals: fixed lightness anchors carrying a fraction of the chroma,
    // so surfaces read as faint tints of the accent instead of grays.
    const char* const neutral_names[4] = {
        "surface", "surface-alt", "text", "text-muted",
    };
    for (std::size_t i = 0; i < 4; ++i) {
        const std::array<std::uint8_t, 3> neutral = derive_shade(
            lab, kNeutralLightness[mode][i], kNeutralChroma);
        put(neutral_names[i], neutral[0], neutral[1], neutral[2]);
    }

    // State roles: fixed anchors plus the seed-adjacent selection/cursor.
    const char* const state_names[3] = {"error", "stale", "disabled"};
    for (std::size_t i = 0; i < 3; ++i)
        put(state_names[i], kStateAnchors[mode][i][0],
            kStateAnchors[mode][i][1], kStateAnchors[mode][i][2]);
    const Style* selection =
        t.tokens.find(dark ? "accent.lighten-1" : "accent.darken-1");
    const Style* cursor = t.tokens.find("text");
    if (selection != nullptr && selection->fg.has_value())
        put("selection", selection->fg->r, selection->fg->g,
            selection->fg->b);
    if (cursor != nullptr && cursor->fg.has_value())
        put("cursor", cursor->fg->r, cursor->fg->g, cursor->fg->b);

    ColorRef fg_ref;
    fg_ref.token = "text";
    ColorRef bg_ref;
    bg_ref.token = "surface";
    t.defaults.fg = fg_ref;
    t.defaults.bg = bg_ref;
    // All-ASCII by construction: byte-identical serialization in both
    // runtimes, and no theme assumes UTF-8 (AVUI-STY-006).
    t.requested_glyph_set = GlyphSetKind::Ascii;
    return t;
}

} // namespace avui::style
