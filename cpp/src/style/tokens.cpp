// Semantic style tokens implementation — file 04 §5.5.1 (AVUI-STY-001).
#include <avui/style/tokens.hpp>

#include <algorithm>
#include <utility>

#include <avui/text/sanitize.hpp>
#include <avui/text/utf8.hpp>

namespace avui::style {

namespace {

bool is_segment_char(char c) noexcept {
    return (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '-' ||
           c == '_';
}

std::string bounded_safe_text(std::string_view value,
                              std::size_t maximum =
                                  kMaxStyleDiagnosticBytes) {
    const std::string_view prefix =
        value.substr(0, std::min(value.size(), maximum));
    std::string output = text::sanitize(prefix);
    std::replace(output.begin(), output.end(), '\r', ' ');
    std::replace(output.begin(), output.end(), '\n', ' ');
    if (output.size() <= maximum)
        return output;
    constexpr std::string_view marker = "\xe2\x80\xa6";
    output.resize(maximum - marker.size());
    while (!output.empty() && !text::is_valid_utf8(output))
        output.pop_back();
    output.append(marker);
    return output;
}

std::string token_preview(std::string_view name) {
    constexpr std::size_t kMaximumTokenNameBytes = 64;
    const bool truncated = name.size() > kMaximumTokenNameBytes;
    std::string output =
        bounded_safe_text(name.substr(0, kMaximumTokenNameBytes), 256);
    if (output.empty())
        output = "<invalid>";
    if (truncated)
        output.append("\xe2\x80\xa6");
    return output;
}

void append_diagnostic(std::vector<Diagnostic>* diagnostics,
                       Diagnostic diagnostic) {
    if (diagnostics == nullptr ||
        diagnostics->size() >= kMaxStyleDiagnostics)
        return;
    if (diagnostics->size() == kMaxStyleDiagnostics - 1) {
        diagnostics->push_back(
            {DiagSeverity::Warning, "style.diagnostics.truncated", "style",
             "additional style diagnostics were dropped at the retention "
             "limit",
             "fix earlier diagnostics before compiling the theme again"});
        return;
    }
    diagnostics->push_back(std::move(diagnostic));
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
    if (name.empty() || name.size() > 64)
        return std::nullopt;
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
        if (diag) {
            const std::string preview = token_preview(name);
            *diag = Diagnostic{DiagSeverity::Error, "style.token.name",
                               preview,
                               "invalid token name '" + preview + "'",
                               "token names are dot-separated segments of "
                               "[a-z 0-9 - _], e.g. status.error"};
        }
        return false;
    }
    if (tokens_.find(*normalized) == tokens_.end() &&
        tokens_.size() >= kMaxStyleTokens) {
        if (diag)
            *diag = Diagnostic{
                DiagSeverity::Error, "style.token.capacity", *normalized,
                "semantic token table reached its definition limit",
                "remove an unused definition before adding another token"};
        return false;
    }
    tokens_[std::move(*normalized)] = value;
    return true;
}

const Style* TokenTable::find(std::string_view name) const {
    if (name.size() > 64)
        return nullptr;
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
                    std::vector<Diagnostic>* diags,
                    std::string_view context) {
    const std::string safe_context = bounded_safe_text(context);
    auto unknown = [&](const std::string& name) {
        const std::string preview = token_preview(name);
        const std::string message = bounded_safe_text(
            "unknown semantic token '" + preview + "'" +
            (safe_context.empty() ? std::string() : " in " + safe_context));
        append_diagnostic(
            diags,
            Diagnostic{
                DiagSeverity::Error, "style.token.unknown", safe_context,
                message,
                "define the token in the theme's tokens section, or use a "
                "concrete color; unknown references are dropped, never "
                "crashes"});
    };
    auto ambiguous = [&](std::string_view field) {
        append_diagnostic(
            diags,
            Diagnostic{DiagSeverity::Error, "style.color_ref.ambiguous",
                       safe_context,
                       "style " + std::string(field) +
                           " color reference contains both a color and token",
                       "provide exactly one concrete color or semantic token"});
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
        if (patch.fg->color && patch.fg->token)
            ambiguous("foreground");
        else if (patch.fg->color)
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
        if (patch.bg->color && patch.bg->token)
            ambiguous("background");
        else if (patch.bg->color)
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
