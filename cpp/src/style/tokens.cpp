// Semantic style tokens implementation — file 04 §5.5.1 (AVUI-STY-001).
#include <avui/style/tokens.hpp>

#include <utility>

namespace avui::style {

namespace {

bool is_segment_char(char c) noexcept {
    return (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '-' ||
           c == '_';
}

} // namespace

bool valid_token_name(std::string_view name) noexcept {
    if (name.empty() || name.size() > 64) // tag-total bound analogue
        return false;
    std::size_t seg = 0;
    for (char c : name) {
        if (c == '.') {
            if (seg == 0)
                return false; // empty segment
            seg = 0;
            continue;
        }
        if (!is_segment_char(c))
            return false;
        if (++seg > 32) // tag-segment bound analogue (AVUI-TAG-003)
            return false;
    }
    return seg > 0;
}

std::optional<std::string> normalize_token_name(std::string_view name) {
    std::string out(name);
    for (char& c : out)
        if (c >= 'A' && c <= 'Z')
            c = static_cast<char>(c - 'A' + 'a');
    if (!valid_token_name(out))
        return std::nullopt;
    return out;
}

bool TokenTable::define(std::string_view name, Style value, Diagnostic* diag) {
    auto normalized = normalize_token_name(name);
    if (!normalized) {
        if (diag)
            *diag = Diagnostic{DiagSeverity::Error, "style.token.name",
                               std::string(name),
                               "invalid token name '" + std::string(name) + "'",
                               "token names are dot-separated segments of "
                               "[a-z 0-9 - _], e.g. status.error"};
        return false;
    }
    tokens_[std::move(*normalized)] = value;
    return true;
}

const Style* TokenTable::find(std::string_view name) const {
    const auto it = tokens_.find(std::string(name));
    return it == tokens_.end() ? nullptr : &it->second;
}

std::vector<std::string> TokenTable::names() const {
    std::vector<std::string> out;
    out.reserve(tokens_.size());
    for (const auto& kv : tokens_)
        out.push_back(kv.first);
    return out; // std::map iteration is sorted
}

Style resolve_patch(const StylePatch& patch, const TokenTable& tokens,
                    std::vector<Diagnostic>* diags, std::string context) {
    auto unknown = [&](const std::string& name) {
        if (diags)
            diags->push_back(Diagnostic{
                DiagSeverity::Error, "style.token.unknown", context,
                "unknown semantic token '" + name + "'" +
                    (context.empty() ? std::string() : " in " + context),
                "define the token in the theme's tokens section, or use a "
                "concrete color; unknown references are dropped, never "
                "crashes"});
    };

    Style out;
    if (patch.token) {
        if (const Style* base = tokens.find(*patch.token))
            out = *base;
        else
            unknown(*patch.token);
    }
    Style fields;
    if (patch.fg) {
        if (patch.fg->color)
            fields.fg = patch.fg->color;
        else if (patch.fg->token) {
            if (const Style* t = tokens.find(*patch.fg->token)) {
                if (t->fg)
                    fields.fg = t->fg;
            } else
                unknown(*patch.fg->token);
        }
    }
    if (patch.bg) {
        if (patch.bg->color)
            fields.bg = patch.bg->color;
        else if (patch.bg->token) {
            if (const Style* t = tokens.find(*patch.bg->token)) {
                if (t->bg)
                    fields.bg = t->bg;
            } else
                unknown(*patch.bg->token);
        }
    }
    fields.attrs = patch.attrs;
    return out.merge(fields); // field-wise later-wins (AVUI-STY-001)
}

} // namespace avui::style
