// MarkdownView (`markdown-view`) — AVUI-WID-044/045, file 13 §13.3.
//
// Byte-parity twin of python/avui/widgets/markdown_view.py: the streaming
// block parser, the bounded renderer registry, and the TextView-based
// projection. The C++ side parses inline on the writer thread (no C++
// widget-worker facility yet) and its renderers are statically typed as
// markdown_renderer. No external highlighter packages are bundled: fenced
// blocks with a declared language and no registered adapter render as
// plain text with an ``(unhighlighted)`` marker on the fence info line.

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <deque>
#include <limits>
#include <map>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/style/markup.hpp>
#include <avui/text/grapheme.hpp>
#include <avui/text/sanitize.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/markdown_view.hpp>

namespace avui::widgets {

// ---------------------------------------------------------------------------
// Shared helpers (mirror the Python module's module-level functions).
// ---------------------------------------------------------------------------

namespace {

// TextView keeps these caps private; the twin mirrors their values.
constexpr std::size_t kMaxDecorationSpansPerLine = 256;
constexpr std::size_t kMaxLineDecorations = 100000;

const char* const kMarkdownStyleParts[] = {
    "line-md-heading",  "line-md-paragraph",  "line-md-list",
    "line-md-code_fence", "line-md-block_quote", "line-md-table",
    "line-md-thematic_break", "line-md-unknown",
    "span-md-bold",  "span-md-italic", "span-md-code", "span-md-link",
};

bool is_ascii_digit(char character) {
    return character >= '0' && character <= '9';
}

bool is_ascii_alnum(char character) {
    return (character >= 'a' && character <= 'z') ||
           (character >= 'A' && character <= 'Z') || is_ascii_digit(character);
}

// Exactly Python's _ASCII_PUNCTUATION set: the four printable-ASCII gaps.
constexpr bool is_ascii_punctuation(char character) {
    return (character >= 0x21 && character <= 0x2F) ||
           (character >= 0x3A && character <= 0x40) ||
           (character >= 0x5B && character <= 0x60) ||
           (character >= 0x7B && character <= 0x7E);
}

constexpr bool is_ascii_whitespace(char character) {
    return character == ' ' || character == '\t' || character == '\r' ||
           character == '\f' || character == '\v';
}

// ASCII-whitespace trim (deviation: Python str.strip() also strips Unicode
// whitespace such as U+00A0).
std::string_view ascii_trimmed(std::string_view value) {
    while (!value.empty() && is_ascii_whitespace(value.front())) {
        value.remove_prefix(1);
    }
    while (!value.empty() && is_ascii_whitespace(value.back())) {
        value.remove_suffix(1);
    }
    return value;
}

std::string_view lstrip_char(std::string_view value, char character) {
    while (!value.empty() && value.front() == character) {
        value.remove_prefix(1);
    }
    return value;
}

std::string_view strip_char(std::string_view value, char character) {
    value = lstrip_char(value, character);
    while (!value.empty() && value.back() == character) {
        value.remove_suffix(1);
    }
    return value;
}

// ASCII-only lower (deviation: Python str.lower() also folds non-ASCII
// code points such as U+212A).
std::string ascii_lower(std::string_view value) {
    std::string lowered(value);
    for (char& character : lowered) {
        if (character >= 'A' && character <= 'Z') {
            character = static_cast<char>(character - 'A' + 'a');
        }
    }
    return lowered;
}

// Python's {value!r} for the diagnostic texts: plain single quotes.
std::string repr(std::string_view value) {
    return "'" + std::string(value) + "'";
}

std::string markdown_command_error(const std::string& action,
                                 const std::string& detail) {
    return "markdown-view." + action + ": " + detail;
}

std::string escape_markup(std::string_view text) {
    std::string escaped;
    escaped.reserve(text.size());
    for (char character : text) {
        if (character == '\\') {
            escaped += "\\\\";
        } else if (character == '[') {
            escaped += "\\[";
        } else {
            escaped += character;
        }
    }
    return escaped;
}

// Split on '\n' keeping the empty pieces (str.split("\n") semantics).
std::vector<std::string> split_lines(std::string_view text) {
    std::vector<std::string> pieces;
    std::size_t start = 0;
    while (true) {
        const std::size_t position = text.find('\n', start);
        if (position == std::string_view::npos) {
            pieces.emplace_back(text.substr(start));
            break;
        }
        pieces.emplace_back(text.substr(start, position - start));
        start = position + 1;
    }
    return pieces;
}

std::vector<std::string> ascii_whitespace_tokens(std::string_view value) {
    std::vector<std::string> tokens;
    std::string current;
    for (char character : value) {
        if (is_ascii_whitespace(character)) {
            if (!current.empty()) {
                tokens.push_back(std::move(current));
                current.clear();
            }
            continue;
        }
        current.push_back(character);
    }
    if (!current.empty()) {
        tokens.push_back(std::move(current));
    }
    return tokens;
}

std::string bounded_grapheme_bytes(std::string_view value,
                                 std::size_t maximum) {
    std::string output;
    std::size_t used = 0;
    for (std::string_view cluster : text::graphemes(value)) {
        if (used + cluster.size() > maximum) {
            break;
        }
        output.append(cluster);
        used += cluster.size();
    }
    return output;
}

std::size_t bisect_left(const std::vector<std::size_t>& offsets,
                        std::size_t value) {
    return static_cast<std::size_t>(
        std::lower_bound(offsets.begin(), offsets.end(), value) -
        offsets.begin());
}

// Exact-bits attribute match, mirroring Python's single-Attr dict lookup.
std::optional<std::string_view> attr_style_part(const Attrs& attrs) {
    if (attrs.bits == static_cast<std::uint16_t>(Attr::Bold)) {
        return std::string_view("md-bold");
    }
    if (attrs.bits == static_cast<std::uint16_t>(Attr::Italic)) {
        return std::string_view("md-italic");
    }
    if (attrs.bits == static_cast<std::uint16_t>(Attr::Reverse)) {
        return std::string_view("md-code");
    }
    if (attrs.bits == static_cast<std::uint16_t>(Attr::Underline)) {
        return std::string_view("md-link");
    }
    return std::nullopt;
}

const style::TokenTable& markdown_token_table() {
    static const style::TokenTable table = [] {
        style::TokenTable seeded;
        seeded.define("md.bold",
                      Style{std::nullopt, std::nullopt,
                            Attrs{}.with(Attr::Bold)});
        seeded.define("md.italic",
                      Style{std::nullopt, std::nullopt,
                            Attrs{}.with(Attr::Italic)});
        seeded.define("md.code",
                      Style{std::nullopt, std::nullopt,
                            Attrs{}.with(Attr::Reverse)});
        seeded.define("md.link",
                      Style{std::nullopt, std::nullopt,
                            Attrs{}.with(Attr::Underline)});
        return seeded;
    }();
    return table;
}

std::optional<std::size_t> find_closing_bracket(std::string_view text,
                                                std::size_t open_index) {
    const std::size_t position = text.find(']', open_index + 1);
    if (position == std::string_view::npos) {
        return std::nullopt;
    }
    return position;
}

std::optional<std::size_t> find_backtick_run(std::string_view text,
                                             std::size_t start,
                                             std::size_t run) {
    std::size_t index = start;
    while (index < text.size()) {
        if (text[index] == '`') {
            std::size_t length = 0;
            while (index + length < text.size() &&
                   text[index + length] == '`') {
                length++;
            }
            if (length == run) {
                return index;
            }
            index += length;
            continue;
        }
        index++;
    }
    return std::nullopt;
}

std::optional<std::string> autolink_target(std::string_view inner) {
    if (inner.empty()) {
        return std::nullopt;
    }
    const char first = inner.front();
    if (!(('a' <= first && first <= 'z') || ('A' <= first && first <= 'Z'))) {
        return std::nullopt;
    }
    std::size_t index = 1;
    std::size_t colon = std::numeric_limits<std::size_t>::max();
    while (index < inner.size()) {
        const char character = inner[index];
        if (character == ':') {
            colon = index;
            break;
        }
        if (!(is_ascii_alnum(character) || character == '+' ||
              character == '.' || character == '-')) {
            return std::nullopt;
        }
        index++;
    }
    if (colon < 2 || colon > 32 || colon + 1 >= inner.size()) {
        return std::nullopt;
    }
    for (char character : inner) {
        if (is_ascii_whitespace(character)) {
            return std::nullopt;
        }
    }
    return std::string(inner);
}

// Convert one run of inline markdown to AVUI markup. Pure byte scans, no
// regular expressions; records one (label, url) pair per link.
std::pair<std::string, std::vector<std::pair<std::string, std::string>>>
inline_to_markup(std::string_view text, std::size_t depth = 0) {
    using Result =
        std::pair<std::string, std::vector<std::pair<std::string, std::string>>>;
    if (depth >= kMaxMarkdownInlineDepth) {
        return Result{escape_markup(text), {}};
    }
    std::string markup;
    std::vector<std::pair<std::string, std::string>> links;
    const std::size_t length = text.size();
    std::size_t index = 0;
    std::size_t literal_start = 0;
    auto flush = [&](std::size_t upto) {
        if (upto > literal_start) {
            markup += escape_markup(text.substr(literal_start,
                                              upto - literal_start));
        }
        literal_start = index;
    };
    while (index < length) {
        const char character = text[index];
        if (character == '\\') {
            if (index + 1 < length &&
                is_ascii_punctuation(text[index + 1])) {
                flush(index);
                markup += escape_markup(text.substr(index + 1, 1));
                index += 2;
                literal_start = index;
                continue;
            }
            index += 1;
            continue;
        }
        if (character == '`') {
            std::size_t run = 1;
            while (index + run < length && text[index + run] == '`') {
                run++;
            }
            const auto close = find_backtick_run(text, index + run, run);
            if (close.has_value()) {
                flush(index);
                markup += "[md.code]" +
                          escape_markup(
                              text.substr(index + run,
                                          *close - (index + run))) +
                          "[/]";
                index = *close + run;
                literal_start = index;
                continue;
            }
            index += run;
            continue;
        }
        if (character == '!' && index + 1 < length &&
            text[index + 1] == '[') {
            const auto closed = find_closing_bracket(text, index + 1);
            if (closed.has_value() && *closed + 1 < length &&
                text[*closed + 1] == '(') {
                const std::size_t url_end = text.find(')', *closed + 2);
                if (url_end != std::string_view::npos) {
                    flush(index);
                    markup += escape_markup(
                        text.substr(index + 2, *closed - (index + 2)));
                    index = url_end + 1;
                    literal_start = index;
                    continue;
                }
            }
            index += 1;
            continue;
        }
        if (character == '[') {
            const auto closed = find_closing_bracket(text, index);
            if (closed.has_value() && *closed + 1 < length &&
                text[*closed + 1] == '(') {
                const std::size_t url_end = text.find(')', *closed + 2);
                if (url_end != std::string_view::npos) {
                    flush(index);
                    std::string label(text.substr(index + 1,
                                                 *closed - (index + 1)));
                    std::string url(text.substr(
                        *closed + 2, url_end - (*closed + 2)));
                    markup += "[md.link]" + escape_markup(label) + "[/]";
                    links.emplace_back(std::move(label), std::move(url));
                    index = url_end + 1;
                    literal_start = index;
                    continue;
                }
            }
            flush(index);
            markup += "\\[";
            index += 1;
            literal_start = index;
            continue;
        }
        if (character == '*' && index + 1 < length &&
            text[index + 1] == '*') {
            const std::size_t close = text.find("**", index + 2);
            if (close != std::string_view::npos) {
                flush(index);
                const auto inner = inline_to_markup(
                    text.substr(index + 2, close - (index + 2)), depth + 1);
                markup += "[md.bold]" + inner.first + "[/]";
                links.insert(links.end(), inner.second.begin(),
                             inner.second.end());
                index = close + 2;
                literal_start = index;
                continue;
            }
            flush(index);
            markup += escape_markup("**");
            index += 2;
            literal_start = index;
            continue;
        }
        if (character == '*' ||
            (character == '_' &&
             (index == 0 || !is_ascii_alnum(text[index - 1])))) {
            const std::size_t close = text.find(character, index + 1);
            if (close != std::string_view::npos && close > index + 1) {
                flush(index);
                const auto inner = inline_to_markup(
                    text.substr(index + 1, close - (index + 1)), depth + 1);
                markup += "[md.italic]" + inner.first + "[/]";
                links.insert(links.end(), inner.second.begin(),
                             inner.second.end());
                index = close + 1;
                literal_start = index;
                continue;
            }
            flush(index);
            markup += escape_markup(std::string_view(&character, 1));
            index += 1;
            literal_start = index;
            continue;
        }
        if (character == '<') {
            const std::size_t close = text.find('>', index + 1);
            if (close != std::string_view::npos) {
                const auto target = autolink_target(
                    text.substr(index + 1, close - (index + 1)));
                if (target.has_value()) {
                    flush(index);
                    markup += "[md.link]" + escape_markup(*target) + "[/]";
                    links.emplace_back(*target, *target);
                    index = close + 1;
                    literal_start = index;
                    continue;
                }
            }
            index += 1;
            continue;
        }
        index += 1;
    }
    flush(length);
    return Result{std::move(markup), std::move(links)};
}

std::string heading_slug(std::string_view text,
                        std::map<std::string, std::int64_t>& occupied) {
    const std::string lowered = ascii_lower(text);
    std::string pieces;
    for (char character : lowered) {
        if (('a' <= character && character <= 'z') ||
            ('0' <= character && character <= '9') || character == '-') {
            pieces.push_back(character);
            continue;
        }
        if (!pieces.empty() && pieces.back() != '-') {
            pieces.push_back('-');
        }
    }
    std::string slug(
        strip_char(pieces, '-').substr(0, kMaxMarkdownSlugBytes));
    if (slug.empty()) {
        slug = "section";
    }
    const std::string base = slug;
    const auto existing = occupied.find(base);
    const std::int64_t count =
        (existing != occupied.end() ? existing->second : 0) + 1;
    if (existing != occupied.end() ||
        occupied.size() < kMaxMarkdownOccupiedSlugs) {
        occupied[base] = count;
        if (count > 1) {
            slug = (base + "-" + std::to_string(count))
                      .substr(0, kMaxMarkdownSlugBytes);
        }
    }
    return slug;
}

std::optional<std::pair<std::size_t, std::string>>
parse_heading(std::string_view line) {
    if (line.empty() || line.front() != '#') {
        return std::nullopt;
    }
    std::size_t level = 0;
    while (level < line.size() && line[level] == '#') {
        level++;
    }
    if (level > kMaxMarkdownHeadingLevel) {
        return std::nullopt;
    }
    if (level == line.size()) {
        return std::make_pair(level, std::string());
    }
    if (line[level] != ' ') {
        return std::nullopt;
    }
    return std::make_pair(level, std::string(ascii_trimmed(line.substr(level))));
}

bool is_thematic_break(std::string_view line) {
    const std::string_view stripped = ascii_trimmed(line);
    if (stripped.size() < 3) {
        return false;
    }
    std::size_t markers = 0;
    for (char character : stripped) {
        if (character == ' ') {
            continue;
        }
        if (character == '-' || character == '*' || character == '_') {
            markers++;
            continue;
        }
        return false;
    }
    return markers >= 3;
}

struct fence_open_result {
    char fence_char = '`';
    std::size_t length = 3;
    std::string language;
};

std::optional<fence_open_result> parse_fence_open(std::string_view line) {
    if (line.empty() || (line.front() != '`' && line.front() != '~')) {
        return std::nullopt;
    }
    const char fence_char = line.front();
    std::size_t run = 0;
    while (run < line.size() && line[run] == fence_char) {
        run++;
    }
    if (run < 3) {
        return std::nullopt;
    }
    std::string language;
    for (const std::string& token :
         ascii_whitespace_tokens(ascii_trimmed(line.substr(run)))) {
        language = token;
        break;
    }
    return fence_open_result{
        fence_char, run,
        bounded_grapheme_bytes(language, kMaxMarkdownLanguageBytes)};
}

bool is_fence_close(std::string_view line, char fence_char,
                   std::size_t fence_length) {
    if (line.empty() || line.front() != fence_char) {
        return false;
    }
    std::size_t run = 0;
    while (run < line.size() && line[run] == fence_char) {
        run++;
    }
    return run >= fence_length && ascii_trimmed(line.substr(run)).empty();
}

std::optional<markdown_list_item> parse_list_item(std::string_view line) {
    std::size_t indent = 0;
    const std::size_t length = line.size();
    while (indent < length && line[indent] == ' ') {
        indent++;
    }
    const std::string_view rest = line.substr(indent);
    if (rest.empty()) {
        return std::nullopt;
    }
    const bool bullet =
        rest.front() == '-' || rest.front() == '*' || rest.front() == '+';
    std::size_t marker_end = 0;
    if (bullet) {
        if (rest.size() < 2 || rest[1] != ' ') {
            return std::nullopt;
        }
        marker_end = 1;
    } else {
        std::size_t index = 0;
        while (index < rest.size() && index < 9 &&
               is_ascii_digit(rest[index])) {
            index++;
        }
        if (index == 0 || index >= rest.size() ||
            (rest[index] != '.' && rest[index] != ')')) {
            return std::nullopt;
        }
        marker_end = index;
    }
    if (marker_end + 1 >= rest.size() || rest[marker_end + 1] != ' ') {
        return std::nullopt;
    }
    markdown_list_item item;
    if (bullet) {
        item.marker.assign(rest.substr(0, 1));
    } else {
        item.marker.assign(rest.substr(0, marker_end + 1));
    }
    item.depth = 1 + indent / 2;
    if (item.depth > kMaxMarkdownListDepth) {
        item.depth = kMaxMarkdownListDepth;
    }
    item.text = std::string(ascii_trimmed(rest.substr(marker_end + 2)));
    return item;
}

std::vector<std::string> split_cells(std::string_view line) {
    std::string_view inner = line;
    if (!inner.empty() && inner.front() == '|') {
        inner.remove_prefix(1);
    }
    if (!inner.empty() && inner.back() == '|') {
        inner.remove_suffix(1);
    }
    std::vector<std::string> cells;
    std::size_t start = 0;
    while (true) {
        const std::size_t position = inner.find('|', start);
        if (position == std::string_view::npos) {
            cells.push_back(std::string(ascii_trimmed(inner.substr(start))));
            break;
        }
        cells.push_back(std::string(
            ascii_trimmed(inner.substr(start, position - start))));
        start = position + 1;
    }
    return cells;
}

bool is_delimiter_cell(std::string_view cell) {
    if (cell.empty()) {
        return false;
    }
    std::size_t index = 0;
    if (cell[index] == ':') {
        index++;
    }
    std::size_t dashes = 0;
    while (index < cell.size() && cell[index] == '-') {
        dashes++;
        index++;
    }
    if (index < cell.size() && cell[index] == ':') {
        index++;
    }
    return dashes >= 1 && index == cell.size();
}

bool is_table_delimiter(std::string_view line) {
    if (line.find('|') == std::string_view::npos) {
        return false;
    }
    const std::vector<std::string> cells = split_cells(line);
    if (cells.empty()) {
        return false;
    }
    for (const std::string& cell : cells) {
        if (!is_delimiter_cell(cell)) {
            return false;
        }
    }
    return true;
}

bool is_valid_renderer_name(std::string_view name) {
    if (name.empty() || name.size() > kMaxMarkdownLanguageBytes) {
        return false;
    }
    for (char character : name) {
        if (!(('a' <= character && character <= 'z') ||
              ('0' <= character && character <= '9') ||
              character == '-')) {
            return false;
        }
    }
    return true;
}

// Mirror the registration key shape: stripped, ASCII-lowered, at most 64 bytes.
std::optional<std::string> normalize_language(std::string_view language) {
    const std::string normalized = ascii_lower(ascii_trimmed(language));
    if (normalized.empty() || normalized.size() > kMaxMarkdownLanguageBytes) {
        return std::nullopt;
    }
    return normalized;
}

// Renderer twins (defined below): forward-declared so the default
// registry seeding can reference them before their definitions.
std::vector<markdown_rendered_line> render_heading(const markdown_block&);
std::vector<markdown_rendered_line>
render_paragraph(const markdown_block&);
std::vector<markdown_rendered_line> render_list(const markdown_block&);
std::vector<markdown_rendered_line>
render_code_fence(const markdown_block&);
std::vector<markdown_rendered_line> render_quote(const markdown_block&);
std::vector<markdown_rendered_line> render_table(const markdown_block&);
std::vector<markdown_rendered_line>
render_thematic_break(const markdown_block&);
std::vector<markdown_rendered_line> render_unknown(const markdown_block&);

} // namespace


// ---------------------------------------------------------------------------
// Block kinds (value spelling vs renderer-name spelling).
// ---------------------------------------------------------------------------

const char* to_string(markdown_block_kind kind) noexcept {
    switch (kind) {
        case markdown_block_kind::heading:
            return "heading";
        case markdown_block_kind::paragraph:
            return "paragraph";
        case markdown_block_kind::list:
            return "list";
        case markdown_block_kind::code_fence:
            return "code_fence";
        case markdown_block_kind::block_quote:
            return "block_quote";
        case markdown_block_kind::table:
            return "table";
        case markdown_block_kind::thematic_break:
            return "thematic_break";
        case markdown_block_kind::unknown:
            return "unknown";
    }
    return "unknown";
}

std::string markdown_renderer_name(markdown_block_kind kind) {
    std::string name(to_string(kind));
    for (char& character : name) {
        if (character == '_') {
            character = '-';
        }
    }
    return name;
}

bool markdown_block_kind_from_string(std::string_view value,
                                   markdown_block_kind& out) noexcept {
    static const markdown_block_kind kinds[] = {
        markdown_block_kind::heading,     markdown_block_kind::paragraph,
        markdown_block_kind::list,        markdown_block_kind::code_fence,
        markdown_block_kind::block_quote, markdown_block_kind::table,
        markdown_block_kind::thematic_break, markdown_block_kind::unknown,
    };
    for (markdown_block_kind kind : kinds) {
        if (value == to_string(kind)) {
            out = kind;
            return true;
        }
    }
    return false;
}

// ---------------------------------------------------------------------------
// Registry (WID-045).
// ---------------------------------------------------------------------------

markdown_registry_result markdown_block_registry::register_renderer(
    std::string name, markdown_renderer render, std::string origin,
    bool override_existing) {
    if (!render) {
        throw std::invalid_argument("markdown renderer must be callable");
    }
    if (!is_valid_renderer_name(name)) {
        return markdown_registry_result{
            false,
            "markdown.renderer.invalid-name: " + repr(name) +
                " must be lowercase letters, digits, or hyphens "
                "(64 bytes maximum)"};
    }
    // Capture the pre-write origin: assigning over an existing entry replaces
    // it before the override diagnostic can read the old value.
    const bool had_existing = renderers_.find(name) != renderers_.end();
    const std::string existing_origin =
        had_existing ? renderers_.find(name)->second.origin : std::string();
    if (had_existing && !override_existing) {
        return markdown_registry_result{
            false,
            "markdown.renderer.duplicate: " + repr(name) +
                " is already registered (existing origin " +
                repr(existing_origin) + ", incoming origin " + repr(origin) +
                ")"};
    }
    if (!had_existing && renderers_.size() >= kMaxMarkdownRenderers) {
        return markdown_registry_result{
            false, "markdown.renderer.full: renderer table is full (64 "
                   "entries)"};
    }
    renderers_[name] =
        markdown_renderer_entry{std::move(render), std::move(origin)};
    if (had_existing) {
        return markdown_registry_result{
            true,
            "markdown.renderer.override: " + repr(name) +
                " registration replaced (existing origin " +
                repr(existing_origin) + ", incoming origin " +
                repr(renderers_.find(name)->second.origin) + ")"};
    }
    return markdown_registry_result{true, std::string()};
}

markdown_registry_result markdown_block_registry::register_block(
    markdown_block_kind kind, std::string renderer, std::size_t max_bytes,
    bool override_existing) {
    const auto entry = renderers_.find(renderer);
    if (entry == renderers_.end()) {
        throw std::invalid_argument("markdown block renderer '" + renderer +
                                   "' is not registered");
    }
    if (max_bytes < kMinMarkdownBlockBytes ||
        max_bytes > kMaxMarkdownBlockBytes) {
        throw std::invalid_argument(
            "markdown block byte cap is outside its supported range");
    }
    const bool had_existing = bindings_.find(kind) != bindings_.end();
    std::string existing_renderer;
    if (had_existing) {
        existing_renderer = bindings_.find(kind)->second.renderer;
    }
    if (had_existing && !override_existing) {
        const auto existing_entry = renderers_.find(existing_renderer);
        return markdown_registry_result{
            false,
            "markdown.block.duplicate: " + repr(to_string(kind)) +
                " is already bound (existing origin " +
                repr(existing_entry->second.origin) + ", incoming origin " +
                repr(entry->second.origin) + ")"};
    }
    bindings_[kind] = markdown_binding_entry{std::move(renderer), max_bytes};
    if (had_existing) {
        return markdown_registry_result{
            true,
            "markdown.block.override: " + repr(to_string(kind)) +
                " binding replaced (existing renderer " +
                repr(existing_renderer) + ", incoming renderer " +
                repr(bindings_.find(kind)->second.renderer) + ")"};
    }
    return markdown_registry_result{true, std::string()};
}

markdown_registry_result markdown_block_registry::register_highlight_adapter(
    std::string language, std::string renderer, bool override_existing) {
    const auto normalized = normalize_language(language);
    if (!normalized.has_value()) {
        throw std::invalid_argument(
            "markdown highlight adapter language is outside its "
            "supported range");
    }
    const auto entry = renderers_.find(renderer);
    if (entry == renderers_.end()) {
        throw std::invalid_argument(
            "markdown highlight adapter renderer '" + renderer +
            "' is not registered");
    }
    const bool had_existing = adapters_.find(*normalized) != adapters_.end();
    std::string existing_renderer;
    if (had_existing) {
        existing_renderer = adapters_.find(*normalized)->second;
    }
    if (had_existing && !override_existing) {
        const auto existing_entry = renderers_.find(existing_renderer);
        return markdown_registry_result{
            false,
            "markdown.adapter.duplicate: " + repr(*normalized) +
                " is already registered (existing origin " +
                repr(existing_entry->second.origin) + ", incoming origin " +
                repr(entry->second.origin) + ")"};
    }
    if (!had_existing && adapters_.size() >= kMaxMarkdownHighlightAdapters) {
        return markdown_registry_result{
            false,
            "markdown.adapter.full: highlight adapter table is full (64 "
            "entries)"};
    }
    adapters_[*normalized] = std::move(renderer);
    if (had_existing) {
        return markdown_registry_result{
            true,
            "markdown.adapter.override: " + repr(*normalized) +
                " adapter replaced (existing renderer " +
                repr(existing_renderer) + ", incoming renderer " +
                repr(adapters_.find(*normalized)->second) + ")"};
    }
    return markdown_registry_result{true, std::string()};
}

const markdown_renderer_entry*
markdown_block_registry::renderer(const std::string& name) const {
    const auto it = renderers_.find(name);
    return it == renderers_.end() ? nullptr : &it->second;
}

std::optional<markdown_binding_entry>
markdown_block_registry::binding(markdown_block_kind kind) const {
    const auto it = bindings_.find(kind);
    if (it == bindings_.end()) {
        return std::nullopt;
    }
    return it->second;
}

const markdown_renderer_entry*
markdown_block_registry::adapter(const std::string& language) const {
    const auto normalized = normalize_language(language);
    if (!normalized.has_value()) {
        return nullptr;
    }
    const auto name = adapters_.find(*normalized);
    if (name == adapters_.end()) {
        return nullptr;
    }
    return renderer(name->second);
}

std::size_t
markdown_block_registry::max_bytes(markdown_block_kind kind) const {
    const auto bound = bindings_.find(kind);
    return bound == bindings_.end() ? kDefaultMarkdownBlockBytes
                                   : bound->second.max_bytes;
}

markdown_block_registry& default_markdown_registry() {
    static markdown_block_registry registry = [] {
        markdown_block_registry seeded;
        struct builtin {
            const char* name;
            markdown_renderer render;
            markdown_block_kind kind;
            const char* origin;
        };
        const builtin builtins[] = {
            {"heading", render_heading, markdown_block_kind::heading,
             "avui.widgets.markdown_view._render_heading"},
            {"paragraph", render_paragraph, markdown_block_kind::paragraph,
             "avui.widgets.markdown_view._render_paragraph"},
            {"list", render_list, markdown_block_kind::list,
             "avui.widgets.markdown_view._render_list"},
            {"code-fence", render_code_fence,
             markdown_block_kind::code_fence,
             "avui.widgets.markdown_view._render_code_fence"},
            {"block-quote", render_quote, markdown_block_kind::block_quote,
             "avui.widgets.markdown_view._render_quote"},
            {"table", render_table, markdown_block_kind::table,
             "avui.widgets.markdown_view._render_table"},
            {"thematic-break", render_thematic_break,
             markdown_block_kind::thematic_break,
             "avui.widgets.markdown_view._render_thematic_break"},
            {"unknown", render_unknown, markdown_block_kind::unknown,
             "avui.widgets.markdown_view._render_unknown"},
        };
        for (const builtin& item : builtins) {
            seeded.register_renderer(item.name, item.render, item.origin,
                                     true);
            seeded.register_block(item.kind, item.name,
                                  kDefaultMarkdownBlockBytes, true);
        }
        return seeded;
    }();
    return registry;
}

markdown_registry_result register_markdown_renderer(
    std::string name, markdown_renderer render, std::string origin,
    bool override_existing, markdown_block_registry* registry) {
    return (registry != nullptr ? registry : &default_markdown_registry())
        ->register_renderer(std::move(name), std::move(render),
                             std::move(origin), override_existing);
}

markdown_registry_result register_markdown_block(
    markdown_block_kind kind, std::string renderer, std::size_t max_bytes,
    bool override_existing, markdown_block_registry* registry) {
    return (registry != nullptr ? registry : &default_markdown_registry())
        ->register_block(kind, std::move(renderer), max_bytes,
                          override_existing);
}

markdown_registry_result register_markdown_highlight_adapter(
    std::string language, std::string renderer, bool override_existing,
    markdown_block_registry* registry) {
    return (registry != nullptr ? registry : &default_markdown_registry())
        ->register_highlight_adapter(std::move(language),
                                    std::move(renderer), override_existing);
}

// ---------------------------------------------------------------------------
// Renderers (WID-045). Each takes one markdown_block and returns rendered
// lines; kinds and highlight languages bind to renderer names, resolved
// at registration so a missing name is a typed failure.
// ---------------------------------------------------------------------------

namespace {

std::vector<markdown_rendered_line>
render_heading(const markdown_block& block) {
    std::size_t level = block.heading_level < 1 ? 1 : block.heading_level;
    if (level > kMaxMarkdownHeadingLevel) {
        level = kMaxMarkdownHeadingLevel;
    }
    if (block.lines.empty()) {
        return std::vector<markdown_rendered_line>{
            markdown_rendered_line{std::string(level, '#'), {}}};
    }
    const auto rendered = inline_to_markup(block.lines.front());
    return std::vector<markdown_rendered_line>{markdown_rendered_line{
        std::string(level, '#') + " [md.bold]" + rendered.first + "[/]",
        rendered.second}};
}

std::vector<markdown_rendered_line>
render_paragraph(const markdown_block& block) {
    std::vector<markdown_rendered_line> lines;
    lines.reserve(block.lines.size());
    for (const std::string& line : block.lines) {
        auto rendered = inline_to_markup(line);
        lines.push_back(markdown_rendered_line{std::move(rendered.first),
                                               std::move(rendered.second)});
    }
    return lines;
}

std::vector<markdown_rendered_line> render_list(const markdown_block& block) {
    if (block.list_items.empty()) {
        std::vector<markdown_rendered_line> lines;
        lines.reserve(block.lines.size());
        for (const std::string& raw : block.lines) {
            lines.push_back(
                markdown_rendered_line{escape_markup(raw), {}});
        }
        return lines;
    }
    std::vector<markdown_rendered_line> lines;
    lines.reserve(block.list_items.size());
    for (const markdown_list_item& item : block.list_items) {
        std::size_t clamped = item.depth < 1 ? 1 : item.depth;
        if (clamped > kMaxMarkdownListDepth) {
            clamped = kMaxMarkdownListDepth;
        }
        auto rendered = inline_to_markup(item.text);
        lines.push_back(markdown_rendered_line{
            std::string(2 * (clamped - 1), ' ') + item.marker + " " +
                rendered.first,
            std::move(rendered.second)});
    }
    return lines;
}

std::vector<markdown_rendered_line> render_quote(const markdown_block& block) {
    std::size_t depth = block.quote_depth < 1 ? 1 : block.quote_depth;
    if (depth > kMaxMarkdownQuoteDepth) {
        depth = kMaxMarkdownQuoteDepth;
    }
    const std::string prefix(depth, '>');
    std::vector<markdown_rendered_line> lines;
    lines.reserve(block.lines.size());
    for (const std::string& line : block.lines) {
        auto rendered = inline_to_markup(line);
        lines.push_back(markdown_rendered_line{prefix + " " + rendered.first,
                                               std::move(rendered.second)});
    }
    return lines;
}

std::vector<markdown_rendered_line>
render_code_fence(const markdown_block& block) {
    const std::string& language = block.language;
    const markdown_renderer_entry* adapter =
        language.empty() ? nullptr
                          : default_markdown_registry().adapter(language);
    if (adapter != nullptr) {
        try {
            return adapter->render(block);
        } catch (...) {
            // A failed adapter render degrades to plain text, never a
            // lost frame.
        }
    }
    std::string info = language.empty()
                          ? std::string("```")
                          : "```" + escape_markup(language);
    if (!language.empty() && adapter == nullptr) {
        info += kMarkdownUnhighlightedSuffix;
    }
    std::vector<markdown_rendered_line> lines;
    lines.reserve(block.lines.size() + 1);
    lines.push_back(markdown_rendered_line{std::move(info), {}});
    for (const std::string& raw : block.lines) {
        lines.push_back(markdown_rendered_line{escape_markup(raw), {}});
    }
    return lines;
}

std::vector<markdown_rendered_line> render_table(const markdown_block& block) {
    const std::vector<std::vector<std::string>>& rows = block.table_rows;
    if (rows.empty()) {
        std::vector<markdown_rendered_line> lines;
        lines.reserve(block.lines.size());
        for (const std::string& raw : block.lines) {
            lines.push_back(markdown_rendered_line{escape_markup(raw), {}});
        }
        return lines;
    }
    std::vector<markdown_rendered_line> lines;
    std::string header_line = "| ";
    std::vector<std::pair<std::string, std::string>> header_links;
    bool first = true;
    for (const std::string& cell : rows.front()) {
        if (!first) {
            header_line += " | ";
        }
        first = false;
        auto rendered = inline_to_markup(cell);
        header_line += rendered.first;
        header_links.insert(header_links.end(), rendered.second.begin(),
                            rendered.second.end());
    }
    header_line += " |";
    lines.push_back(markdown_rendered_line{std::move(header_line),
                                         std::move(header_links)});
    if (rows.size() > 1) {
        std::string delimiter_line = "| ";
        first = true;
        for (const std::string& cell : rows[1]) {
            if (!first) {
                delimiter_line += " | ";
            }
            first = false;
            delimiter_line += escape_markup(cell);
        }
        delimiter_line += " |";
        lines.push_back(
            markdown_rendered_line{std::move(delimiter_line), {}});
    }
    for (std::size_t index = 2; index < rows.size(); ++index) {
        std::string row_line = "| ";
        std::vector<std::pair<std::string, std::string>> row_links;
        first = true;
        for (const std::string& cell : rows[index]) {
            if (!first) {
                row_line += " | ";
            }
            first = false;
            auto rendered = inline_to_markup(cell);
            row_line += rendered.first;
            row_links.insert(row_links.end(), rendered.second.begin(),
                             rendered.second.end());
        }
        row_line += " |";
        lines.push_back(
            markdown_rendered_line{std::move(row_line), std::move(row_links)});
    }
    return lines;
}

std::vector<markdown_rendered_line>
render_thematic_break(const markdown_block& block) {
    std::vector<markdown_rendered_line> lines;
    lines.reserve(block.lines.size());
    for (const std::string& raw : block.lines) {
        lines.push_back(markdown_rendered_line{escape_markup(raw), {}});
    }
    return lines;
}

std::vector<markdown_rendered_line>
render_unknown(const markdown_block& block) {
    std::vector<markdown_rendered_line> lines;
    lines.reserve(block.lines.size());
    for (const std::string& raw : block.lines) {
        lines.push_back(markdown_rendered_line{
            kMarkdownUnknownPrefix + escape_markup(raw), {}});
    }
    return lines;
}

// Keep the head of one block under its byte budget, then mark the cut.
std::vector<markdown_rendered_line>
head_truncate(std::vector<markdown_rendered_line> rendered,
              std::size_t budget) {
    std::vector<markdown_rendered_line> kept;
    std::size_t used = 0;
    for (markdown_rendered_line& item : rendered) {
        if (used >= budget) {
            break;
        }
        const std::size_t width = item.markup.size() + 1;
        kept.push_back(std::move(item));
        used += width;
    }
    kept.push_back(
        markdown_rendered_line{kMarkdownHeadTruncatedMarker, {}});
    return kept;
}

} // namespace


// ---------------------------------------------------------------------------
// Streaming block parser.
// ---------------------------------------------------------------------------

void markdown_parser::feed(std::string_view text) {
    if (text.empty()) {
        return;
    }
    std::string combined;
    if (!tail_.empty()) {
        combined.assign(tail_);
        tail_.clear();
        combined.append(text);
    } else {
        combined.assign(text);
    }
    std::vector<std::string> pieces = split_lines(combined);
    if (combined.back() != '\n') {
        tail_ = std::move(pieces.back());
        pieces.pop_back();
    }
    for (const std::string& piece : pieces) {
        feed_line(text::sanitize(piece));
    }
}

std::vector<markdown_block> markdown_parser::finish() {
    if (!tail_.empty()) {
        const std::string line = text::sanitize(tail_);
        tail_.clear();
        feed_line(line);
    }
    if (fence_.has_value()) {
        emit_unterminated_fence();
    }
    if (table_.has_value()) {
        emit_unterminated_table();
    }
    if (quote_.has_value()) {
        emit_quote();
    }
    if (list_.has_value()) {
        emit_list();
    }
    if (!paragraph_.empty()) {
        emit_paragraph();
    }
    return drain();
}

std::vector<markdown_block> markdown_parser::drain() {
    std::vector<markdown_block> blocks(
        std::make_move_iterator(emitted_.begin()),
        std::make_move_iterator(emitted_.end()));
    emitted_.clear();
    return blocks;
}

void markdown_parser::feed_line(const std::string& line) {
    if (fence_.has_value()) {
        if (is_fence_close(line, fence_->fence_char, fence_->length)) {
            emit_fence();
        } else {
            accept_line(fence_->lines, line);
        }
        flood_check();
        return;
    }
    if (ascii_trimmed(line).empty()) {
        close_at_boundary();
        return;
    }
    if (quote_.has_value()) {
        if (!line.empty() && line.front() == '>') {
            std::string content(lstrip_char(line, '>'));
            if (!content.empty() && content.front() == ' ') {
                content.erase(0, 1);
            }
            accept_line(quote_->lines, content);
            flood_check();
            return;
        }
        emit_quote();
    }
    if (list_.has_value()) {
        auto item = parse_list_item(line);
        if (item.has_value()) {
            if (accept_line(list_->raw, line)) {
                list_->items.push_back(std::move(*item));
            }
            flood_check();
            return;
        }
        if (accept_line(list_->raw, line)) {
            const std::string merged =
                list_->items.back().text.empty()
                    ? std::string(ascii_trimmed(line))
                    : list_->items.back().text + " " +
                          std::string(ascii_trimmed(line));
            list_->items.back().text = merged;
        }
        flood_check();
        return;
    }
    if (table_.has_value()) {
        if (line.find('|') != std::string::npos) {
            if (accept_line(table_->raw, line)) {
                std::vector<std::string> cells = split_cells(line);
                const std::size_t width = table_->header.size();
                if (cells.size() > width) {
                    cells.resize(width);
                    table_->truncated = true;
                }
                while (cells.size() < width) {
                    cells.emplace_back();
                }
                table_->rows.push_back(std::move(cells));
            }
            flood_check();
            return;
        }
        emit_table();
    }
    const auto opener = parse_fence_open(line);
    if (opener.has_value()) {
        if (!paragraph_.empty()) {
            emit_paragraph();
        }
        fence_state state;
        state.fence_char = opener->fence_char;
        state.length = opener->length;
        state.language = std::move(opener->language);
        state.open_text = line;
        fence_ = std::move(state);
        // Fence opens (like headings and thematic breaks) skip the flood
        // check until their first content line arrives.
        pending_bytes_ = line.size() + 1;
        return;
    }
    const auto heading = parse_heading(line);
    if (heading.has_value()) {
        if (!paragraph_.empty()) {
            emit_paragraph();
        }
        pending_bytes_ = line.size() + 1;
        block_fields fields;
        fields.heading_level = heading->first;
        fields.slug = heading_slug(heading->second, occupied_);
        std::vector<std::string> lines;
        lines.push_back(std::move(heading->second));
        emit(markdown_block_kind::heading, std::move(lines),
             std::move(fields));
        return;
    }
    if (is_thematic_break(line)) {
        if (!paragraph_.empty()) {
            emit_paragraph();
        }
        pending_bytes_ = line.size() + 1;
        std::vector<std::string> lines;
        lines.push_back(line);
        emit(markdown_block_kind::thematic_break, std::move(lines));
        return;
    }
    if (!line.empty() && line.front() == '>') {
        if (!paragraph_.empty()) {
            emit_paragraph();
        }
        std::size_t depth = 0;
        while (depth < line.size() && line[depth] == '>') {
            depth++;
        }
        if (depth > kMaxMarkdownQuoteDepth) {
            depth = kMaxMarkdownQuoteDepth;
        }
        std::string content(line.substr(depth));
        if (!content.empty() && content.front() == ' ') {
            content.erase(0, 1);
        }
        quote_state state;
        state.depth = depth;
        quote_ = std::move(state);
        accept_line(quote_->lines, content);
        flood_check();
        return;
    }
    const auto item = parse_list_item(line);
    if (item.has_value()) {
        if (!paragraph_.empty()) {
            emit_paragraph();
        }
        list_state state;
        state.items.push_back(std::move(*item));
        list_ = std::move(state);
        accept_line(list_->raw, line);
        flood_check();
        return;
    }
    if (is_table_delimiter(line)) {
        if (!paragraph_.empty() &&
            paragraph_.back().find('|') != std::string::npos) {
            const std::string header_line = std::move(paragraph_.back());
            paragraph_.pop_back();
            const std::size_t header_bytes = header_line.size() + 1;
            if (!paragraph_.empty()) {
                pending_bytes_ -= header_bytes;
                emit_paragraph();
            } else {
                pending_bytes_ = 0;
            }
            table_state state;
            state.header = split_cells(header_line);
            state.delimiter = split_cells(line);
            state.raw.push_back(header_line);
            state.raw.push_back(line);
            table_ = std::move(state);
            pending_bytes_ = header_bytes + line.size() + 1;
            flood_check();
            return;
        }
        if (!paragraph_.empty()) {
            emit_paragraph();
        }
        pending_bytes_ = line.size() + 1;
        std::vector<std::string> lines;
        lines.push_back(line);
        emit(markdown_block_kind::unknown, std::move(lines));
        return;
    }
    accept_line(paragraph_, line);
    flood_check();
}

bool markdown_parser::accept_line(std::vector<std::string>& store,
                                const std::string& line) {
    pending_bytes_ += line.size() + 1;
    if (store.size() >= kMaxMarkdownBlockLines) {
        overflow_ = true;
        return false;
    }
    store.push_back(line);
    return true;
}

void markdown_parser::close_at_boundary() {
    if (!paragraph_.empty()) {
        emit_paragraph();
    }
    if (list_.has_value()) {
        emit_list();
    }
    if (quote_.has_value()) {
        emit_quote();
    }
    if (table_.has_value()) {
        emit_table();
    }
}

void markdown_parser::flood_check() {
    if (pending_bytes_ <= kMaxMarkdownPendingBytes) {
        return;
    }
    overflow_ = true;
    if (fence_.has_value()) {
        emit_unterminated_fence();
    } else if (table_.has_value()) {
        emit_table();
    } else if (quote_.has_value()) {
        emit_quote();
    } else if (list_.has_value()) {
        emit_list();
    } else if (!paragraph_.empty()) {
        emit_paragraph();
    }
}

void markdown_parser::emit(markdown_block_kind kind,
                          std::vector<std::string> lines,
                          block_fields fields) {
    markdown_block block;
    block.ordinal = ordinal_;
    block.kind = kind;
    block.lines = std::move(lines);
    block.heading_level = fields.heading_level;
    block.list_items = std::move(fields.list_items);
    block.language = std::move(fields.language);
    block.table_rows = std::move(fields.table_rows);
    block.truncated = overflow_;
    block.slug = std::move(fields.slug);
    block.byte_length = static_cast<std::int64_t>(pending_bytes_);
    block.quote_depth = fields.quote_depth;
    ++ordinal_;
    emitted_.push_back(std::move(block));
    pending_bytes_ = 0;
    overflow_ = false;
}

void markdown_parser::emit_paragraph() {
    if (paragraph_.empty()) {
        return;
    }
    std::vector<std::string> lines = std::move(paragraph_);
    paragraph_.clear();
    emit(markdown_block_kind::paragraph, std::move(lines));
}

void markdown_parser::emit_fence() {
    if (!fence_.has_value()) {
        return;
    }
    fence_state fence = std::move(*fence_);
    fence_.reset();
    block_fields fields;
    fields.language = std::move(fence.language);
    emit(markdown_block_kind::code_fence, std::move(fence.lines),
         std::move(fields));
}

void markdown_parser::emit_unterminated_fence() {
    if (!fence_.has_value()) {
        return;
    }
    fence_state fence = std::move(*fence_);
    fence_.reset();
    std::vector<std::string> lines;
    lines.push_back(std::move(fence.open_text));
    lines.insert(lines.end(),
                  std::make_move_iterator(fence.lines.begin()),
                  std::make_move_iterator(fence.lines.end()));
    emit(markdown_block_kind::unknown, std::move(lines));
}

void markdown_parser::emit_table() {
    if (!table_.has_value()) {
        return;
    }
    table_state table = std::move(*table_);
    table_.reset();
    if (table.truncated) {
        overflow_ = true;
    }
    block_fields fields;
    fields.table_rows.push_back(std::move(table.header));
    fields.table_rows.push_back(std::move(table.delimiter));
    for (std::vector<std::string>& row : table.rows) {
        fields.table_rows.push_back(std::move(row));
    }
    emit(markdown_block_kind::table, std::move(table.raw),
         std::move(fields));
}

void markdown_parser::emit_unterminated_table() {
    if (!table_.has_value()) {
        return;
    }
    table_state table = std::move(*table_);
    table_.reset();
    emit(markdown_block_kind::unknown, std::move(table.raw));
}

void markdown_parser::emit_quote() {
    if (!quote_.has_value()) {
        return;
    }
    quote_state quote = std::move(*quote_);
    quote_.reset();
    block_fields fields;
    fields.quote_depth = quote.depth;
    emit(markdown_block_kind::block_quote, std::move(quote.lines),
         std::move(fields));
}

void markdown_parser::emit_list() {
    if (!list_.has_value()) {
        return;
    }
    list_state listed = std::move(*list_);
    list_.reset();
    block_fields fields;
    fields.list_items = std::move(listed.items);
    emit(markdown_block_kind::list, std::move(listed.raw),
         std::move(fields));
}


// ---------------------------------------------------------------------------
// Widget (AVUI-WID-044).
// ---------------------------------------------------------------------------

WidgetConfig markdown_view::markdown_config(WidgetConfig config) {
    if (config.type_name == "Widget") {
        config.type_name = "MarkdownView";
    }
    if (config.style_role.empty()) {
        config.style_role = "markdown-view";
    }
    config.focusable = true;
    return config;
}

markdown_view::markdown_view(WidgetConfig config)
    : TextView(
          markdown_config(std::move(config)),
          std::make_shared<TextBuffer>(TextBuffer::Config{
              std::min<std::size_t>(
                  kMaxTextBufferLines,
                  kDefaultMarkdownBlocks * (kMaxMarkdownBlockLines + 2) + 2),
              kDefaultTextLineBytes})),
      max_blocks_(&properties(), "max_blocks", [] {
          PropertyDeclaration<std::int64_t> declaration;
          declaration.initial =
              static_cast<std::int64_t>(kDefaultMarkdownBlocks);
          declaration.invalidation = InvalidationClass::Measure;
          declaration.normalize = [](const std::int64_t& value) {
              return std::clamp(
                  value, static_cast<std::int64_t>(kMinMarkdownBlocks),
                  static_cast<std::int64_t>(kMaxMarkdownBlocks));
          };
          declaration.config_eligible = true;
          return declaration;
      }()),
      toc_(&properties(), "toc", [] {
          PropertyDeclaration<bool> declaration;
          declaration.invalidation = InvalidationClass::Semantics;
          declaration.config_eligible = true;
          return declaration;
      }()),
      anchors_(&properties(), "anchors", [] {
          PropertyDeclaration<bool> declaration;
          declaration.initial = true;
          declaration.invalidation = InvalidationClass::Semantics;
          declaration.config_eligible = true;
          return declaration;
      }()),
      highlight_theme_(&properties(), "highlight_theme", [] {
          PropertyDeclaration<std::string> declaration;
          declaration.invalidation = InvalidationClass::Semantics;
          declaration.normalize = [](const std::string& value) {
              return bounded_grapheme_bytes(
                  value, kMaxMarkdownHighlightThemeBytes);
          };
          declaration.config_eligible = true;
          return declaration;
      }()),
      registry_(&default_markdown_registry()) {
    set_follow(true);
    max_blocks_.add_observer(
        [this](const std::int64_t&, const std::int64_t& value) {
            max_blocks_changed(value);
        });
}

bool markdown_view::set_max_blocks(std::int64_t value) {
    return max_blocks_.set(value);
}

void markdown_view::max_blocks_changed(const std::int64_t& value) {
    std::size_t evicted = 0;
    while (blocks_.size() > static_cast<std::size_t>(value)) {
        blocks_.pop_front();
        evicted++;
    }
    if (evicted > 0) {
        truncated_blocks_ += static_cast<std::int64_t>(evicted);
        rebuild_projection();
    }
}

bool markdown_view::set_toc(bool value) {
    return toc_.set(value);
}

bool markdown_view::set_anchors(bool value) {
    return anchors_.set(value);
}

bool markdown_view::set_highlight_theme(std::string value) {
    return highlight_theme_.set(std::move(value));
}

std::vector<markdown_toc_entry> markdown_view::toc_entries() const {
    std::vector<markdown_toc_entry> entries;
    if (!toc_.get()) {
        return entries;
    }
    for (const projected_block& projected : blocks_) {
        const markdown_block& block = projected.block;
        if (block.kind != markdown_block_kind::heading) {
            continue;
        }
        std::size_t level = block.heading_level < 1 ? 1
                                                    : block.heading_level;
        if (level > kMaxMarkdownHeadingLevel) {
            level = kMaxMarkdownHeadingLevel;
        }
        markdown_toc_entry entry;
        entry.ordinal = block.ordinal;
        entry.level = level;
        entry.title =
            block.lines.empty() ? std::string() : block.lines.front();
        entry.slug = block.slug;
        entries.push_back(std::move(entry));
        if (entries.size() >= kMaxMarkdownTocEntries) {
            break;
        }
    }
    return entries;
}

std::size_t markdown_view::toc_truncated() const {
    if (!toc_.get()) {
        return 0;
    }
    std::size_t retained = 0;
    for (const projected_block& projected : blocks_) {
        if (projected.block.kind == markdown_block_kind::heading) {
            retained++;
        }
    }
    return retained > kMaxMarkdownTocEntries
               ? retained - kMaxMarkdownTocEntries
               : 0;
}

void markdown_view::append_markdown(std::string_view text) {
    if (text.empty()) {
        return;
    }
    parser_.feed(text);
    apply_blocks(parser_.drain());
}

void markdown_view::finish_markdown() {
    apply_blocks(parser_.finish());
}

void markdown_view::set_markdown(std::string_view text) {
    parser_ = markdown_parser{};
    blocks_.clear();
    truncated_blocks_ = 0;
    links_.clear();
    link_ordinal_ = 0;
    markup_diagnostics_.clear();
    render_failures_ = 0;
    marker_line_id_.reset();
    set_text("");
    if (!text.empty()) {
        append_markdown(text);
    }
}

bool markdown_view::goto_anchor(std::string slug) {
    if (!anchors_.get()) {
        diagnose("markdown-view.goto_anchor: anchors are disabled");
        return false;
    }
    for (const projected_block& projected : blocks_) {
        const markdown_block& block = projected.block;
        if (block.kind != markdown_block_kind::heading ||
            block.slug != slug) {
            continue;
        }
        if (projected.line_ids.empty()) {
            continue;
        }
        if (!buffer().find_line(projected.line_ids.front()).has_value()) {
            continue;
        }
        nlohmann::json anchor = nlohmann::json::object();
        anchor["lineId"] = projected.line_ids.front();
        anchor["wrapRow"] = 0;
        if (scroll_to_anchor(anchor)) {
            return true;
        }
    }
    diagnose("markdown-view.goto_anchor: anchor " + repr(slug) +
             " is not retained");
    return false;
}

bool markdown_view::activate_link(std::optional<std::int64_t> ordinal) {
    std::vector<std::pair<std::size_t, const markdown_link*>> live;
    for (const markdown_link& link : links_) {
        const auto index = buffer().find_line(link.line_id);
        if (index.has_value()) {
            live.emplace_back(*index, &link);
        }
    }
    const markdown_link* selected = nullptr;
    if (!ordinal.has_value()) {
        const std::uint64_t top = scroll_line();
        for (const auto& entry : live) {
            if (entry.first >= top) {
                selected = entry.second;
                break;
            }
        }
        if (selected == nullptr && !live.empty()) {
            selected = live.back().second;
        }
    } else {
        for (const auto& entry : live) {
            if (entry.second->ordinal == *ordinal) {
                selected = entry.second;
                break;
            }
        }
    }
    if (selected == nullptr) {
        return false;
    }
    nlohmann::json payload = nlohmann::json::object();
    payload["ordinal"] = selected->ordinal;
    payload["url"] = selected->url;
    payload["line_id"] = selected->line_id;
    emit_event("markdown.link_activated", std::move(payload));
    return true;
}


void markdown_view::note_markup_diagnostic(const std::string& code,
                                        const std::string& message) {
    markup_diagnostics_.push_back(code + ": " + message);
    if (markup_diagnostics_.size() > kMaxMarkdownDiagnostics) {
        markup_diagnostics_.erase(
            markup_diagnostics_.begin(),
            markup_diagnostics_.end() -
                static_cast<std::ptrdiff_t>(kMaxMarkdownDiagnostics));
    }
}

std::vector<markdown_rendered_line>
markdown_view::render_block_lines(const markdown_block& block) {
    const markdown_renderer* render = nullptr;
    const auto bound = registry_->binding(block.kind);
    if (bound.has_value()) {
        const markdown_renderer_entry* entry =
            registry_->renderer(bound->renderer);
        if (entry != nullptr) {
            render = &entry->render;
        }
    }
    if (render != nullptr) {
        try {
            return (*render)(block);
        } catch (...) {
            // A renderer failure falls back to the unknown projection.
        }
    }
    ++render_failures_;
    return render_unknown(block);
}

markdown_view::projected_block
markdown_view::project_block(const markdown_block& block) {
    const std::size_t budget = registry_->max_bytes(block.kind);
    std::vector<markdown_rendered_line> rendered = render_block_lines(block);
    if (block.truncated ||
        block.byte_length > static_cast<std::int64_t>(budget)) {
        rendered = head_truncate(std::move(rendered), budget);
    }
    projected_block projected;
    projected.block = block;
    for (const markdown_rendered_line& item : rendered) {
        const style::MarkupResult result =
            style::parse_markup(item.markup, markdown_token_table());
        for (const style::Diagnostic& diagnostic : result.diagnostics) {
            note_markup_diagnostic(diagnostic.code, diagnostic.message);
        }
        std::vector<std::size_t> offsets;
        for (const text::GraphemeCluster& cluster :
             text::grapheme_clusters(result.text)) {
            offsets.push_back(cluster.byte_offset);
        }
        std::vector<TextDecorationSpan> spans;
        for (const style::MarkupSpan& span : result.spans) {
            const auto part = attr_style_part(span.style.attrs);
            if (!part.has_value()) {
                continue;
            }
            const std::size_t begin = bisect_left(offsets, span.start);
            const std::size_t end = bisect_left(offsets, span.end);
            if (begin >= end) {
                continue;
            }
            spans.push_back(TextDecorationSpan{begin, end, std::string(*part)});
        }
        if (spans.size() > kMaxDecorationSpansPerLine) {
            spans.resize(kMaxDecorationSpansPerLine);
        }
        std::size_t link_spans = 0;
        for (const TextDecorationSpan& candidate : spans) {
            if (candidate.style_part == "md-link") {
                link_spans++;
            }
        }
        projected_line line;
        line.text = result.text;
        line.spans = std::move(spans);
        if (!item.links.empty() && item.links.size() == link_spans) {
            for (const auto& pair : item.links) {
                link_draft draft;
                draft.ordinal = link_ordinal_++;
                draft.label = pair.first;
                draft.url = pair.second;
                line.link_drafts.push_back(std::move(draft));
            }
        }
        projected.lines.push_back(std::move(line));
    }
    return projected;
}

void markdown_view::apply_blocks(const std::vector<markdown_block>& blocks) {
    if (blocks.empty()) {
        return;
    }
    std::vector<projected_block> projected;
    projected.reserve(blocks.size());
    for (const markdown_block& block : blocks) {
        projected.push_back(project_block(block));
    }
    for (const projected_block& item : projected) {
        blocks_.push_back(item);
    }
    std::size_t evicted = 0;
    std::vector<std::uint64_t> evicted_line_ids;
    while (blocks_.size() > static_cast<std::size_t>(max_blocks_.get())) {
        projected_block dropped = std::move(blocks_.front());
        blocks_.pop_front();
        evicted++;
        evicted_line_ids.insert(evicted_line_ids.end(),
                                dropped.line_ids.begin(),
                                dropped.line_ids.end());
    }
    if (evicted > 0) {
        remove_line_decorations(evicted_line_ids);
        const bool was_truncated = truncated_blocks_ > 0;
        truncated_blocks_ += static_cast<std::int64_t>(evicted);
        if (!was_truncated || !marker_line_id_.has_value()) {
            rebuild_projection();
            return;
        }
        refresh_truncation_marker(evicted_line_ids);
    }
    for (projected_block& item : projected) {
        append_projection(item);
        // Python's local list and deque share one object, so line identities
        // set by append_projection reach the deque implicitly; the C++
        // copies do not, so mirror them back by block ordinal.
        for (auto it = blocks_.rbegin(); it != blocks_.rend(); ++it) {
            if (it->block.ordinal == item.block.ordinal) {
                it->line_ids = item.line_ids;
                break;
            }
        }
    }
}

void markdown_view::append_projection(projected_block& projected) {
    std::string joined;
    bool first = true;
    for (const projected_line& line : projected.lines) {
        if (!first) {
            joined += '\n';
        }
        first = false;
        joined += line.text;
    }
    if (joined.empty()) {
        return;
    }
    joined += '\n';
    append_bytes(joined);
    TextBuffer& buffer = this->buffer();
    const std::size_t count = projected.lines.size();
    const std::size_t base = buffer.size() - 1 - count;
    std::vector<std::uint64_t> ids;
    ids.reserve(count);
    for (std::size_t offset = 0; offset < count; ++offset) {
        ids.push_back(buffer.line(base + offset).id);
    }
    projected.line_ids = ids;
    const std::string line_class =
        "md-" + std::string(to_string(projected.block.kind));
    bool added = false;
    std::vector<TextLineDecoration> decorations;
    for (std::size_t offset = 0; offset < count; ++offset) {
        const std::uint64_t line_id = ids[offset];
        const projected_line& line = projected.lines[offset];
        if (!line.spans.empty()) {
            decorations.push_back(
                TextLineDecoration{line_id, line_class, line.spans});
            added = true;
        }
        for (const link_draft& draft : line.link_drafts) {
            links_.push_back(
                markdown_link{draft.ordinal, draft.label, draft.url,
                               line_id});
            added = true;
        }
    }
    // add_line_decorations validates against the live buffer, so drop
    // entries whose lines the buffer backstop already evicted.
    std::vector<TextLineDecoration> retained;
    retained.reserve(decorations.size());
    for (const TextLineDecoration& decoration : decorations) {
        if (buffer.find_line(decoration.line_id).has_value()) {
            retained.push_back(decoration);
        }
    }
    if (!retained.empty()) {
        add_line_decorations(retained, nullptr);
    }
    if (links_.size() > kMaxMarkdownLinks) {
        links_.erase(links_.begin(),
                     links_.end() -
                         static_cast<std::ptrdiff_t>(kMaxMarkdownLinks));
    }
    if (added) {
        mark_invalidated(InvalidationClass::Style);
    }
}

void markdown_view::rebuild_projection() {
    const std::string marker =
        truncated_blocks_ > 0
            ? "\xE2\x86\x91 " + std::to_string(truncated_blocks_) +
                  " blocks truncated"
            : std::string();
    std::vector<std::string> pieces;
    std::vector<std::string> flattened;
    if (!marker.empty()) {
        pieces.push_back(marker);
        flattened.push_back(marker);
    }
    std::vector<std::pair<projected_block*, std::size_t>> entries;
    for (projected_block& projected : blocks_) {
        std::string joined;
        bool first = true;
        for (const projected_line& line : projected.lines) {
            if (!first) {
                joined += '\n';
            }
            first = false;
            joined += line.text;
        }
        if (joined.empty()) {
            projected.line_ids.clear();
            continue;
        }
        entries.emplace_back(&projected, flattened.size());
        for (const projected_line& line : projected.lines) {
            flattened.push_back(line.text);
        }
        pieces.push_back(std::move(joined));
    }
    if (pieces.empty()) {
        set_text("");
    } else {
        std::string document;
        bool first = true;
        for (const std::string& piece : pieces) {
            if (!first) {
                document += '\n';
            }
            first = false;
            document += piece;
        }
        document += '\n';
        set_text(document);
    }
    marker_line_id_ = marker.empty()
                          ? std::nullopt
                          : std::optional<std::uint64_t>(
                                buffer().line(0).id);
    TextBuffer& buffer = this->buffer();
    const std::size_t closed = buffer.size() - 1;
    const std::size_t dropped =
        flattened.size() > closed ? flattened.size() - closed : 0;
    std::vector<TextLineDecoration> decorations;
    std::vector<markdown_link> links;
    for (const auto& entry : entries) {
        projected_block* projected = entry.first;
        const std::size_t first_position = entry.second;
        const std::size_t count = projected->lines.size();
        std::size_t lost = 0;
        if (first_position < dropped) {
            lost = std::min(count, dropped - first_position);
        }
        const std::size_t remaining = count - lost;
        if (remaining == 0) {
            projected->line_ids.clear();
            continue;
        }
        const std::size_t start = first_position + lost - dropped;
        std::vector<std::uint64_t> ids;
        ids.reserve(remaining);
        for (std::size_t offset = 0; offset < remaining; ++offset) {
            ids.push_back(buffer.line(start + offset).id);
        }
        projected->line_ids = ids;
        const std::string line_class =
            "md-" + std::string(to_string(projected->block.kind));
        for (std::size_t offset = 0; offset < count; ++offset) {
            if (offset < lost) {
                continue;
            }
            const std::uint64_t line_id = ids[offset - lost];
            const projected_line& line = projected->lines[offset];
            if (!line.spans.empty()) {
                decorations.push_back(
                    TextLineDecoration{line_id, line_class, line.spans});
            }
            for (const link_draft& draft : line.link_drafts) {
                links.push_back(markdown_link{draft.ordinal, draft.label,
                                             draft.url, line_id});
            }
        }
    }
    if (decorations.size() > kMaxLineDecorations) {
        decorations.erase(decorations.begin(),
                          decorations.end() -
                              static_cast<std::ptrdiff_t>(
                                  kMaxLineDecorations));
    }
    if (links.size() > kMaxMarkdownLinks) {
        links.erase(links.begin(),
                    links.end() -
                        static_cast<std::ptrdiff_t>(kMaxMarkdownLinks));
    }
    links_ = std::move(links);
    (void)set_line_decorations(std::move(decorations), nullptr);
}

void markdown_view::refresh_truncation_marker(
    const std::vector<std::uint64_t>& evicted_line_ids) {
    // The evicted block's live lines sit directly after the marker, so one
    // replace spanning marker..last-evicted rewrites the marker text and
    // erases the evicted lines while keeping the marker's identity
    // stable.
    if (!marker_line_id_.has_value()) {
        rebuild_projection();
        return;
    }
    const std::uint64_t marker_id = *marker_line_id_;
    const auto marker_index = buffer().find_line(marker_id);
    if (!marker_index.has_value()) {
        rebuild_projection();
        return;
    }
    std::uint64_t end_id = marker_id;
    if (!evicted_line_ids.empty()) {
        const std::uint64_t last_id = evicted_line_ids.back();
        const auto last_index = buffer().find_line(last_id);
        if (!last_index.has_value() || *last_index <= *marker_index) {
            rebuild_projection();
            return;
        }
        end_id = last_id;
    }
    const auto end_index = buffer().find_line(end_id);
    if (!end_index.has_value()) {
        // Python asserts the end index here; a buffer backstop eviction
        // can still lose it, so rebuild instead of crashing.
        rebuild_projection();
        return;
    }
    const std::string end_text = buffer().plain_line(*end_index);
    buffer().replace(
        TextBufferPoint{marker_id, 0},
        TextBufferPoint{end_id, text::grapheme_count(end_text)},
        "\xE2\x86\x91 " + std::to_string(truncated_blocks_) +
            " blocks truncated");
}

void markdown_view::register_markdown_commands() {
    if (markdown_commands_ == nullptr) {
        return;
    }
    if (!markdown_commands_->is_registered("markdown.goto_anchor")) {
        markdown_commands_->register_command(
            "markdown.goto_anchor",
            "Scroll markdown to a heading anchor",
            {commands::ArgField{"slug", commands::ArgKind::String, true}});
    }
    if (!markdown_commands_->is_registered(
            "markdown.activate_link")) {
        markdown_commands_->register_command(
            "markdown.activate_link",
            "Activate the markdown link nearest the viewport",
            {commands::ArgField{"ordinal",
                                 commands::ArgKind::Integer}});
    }
    const std::weak_ptr<int> guard = markdown_alive_;
    const std::string scope(this->id());
    markdown_command_handlers_.push_back(
        markdown_commands_->add_handler(
            "markdown.goto_anchor", commands::HandlerTier::WidgetLocal,
            scope, nullptr,
            [this, guard](const commands::CommandContext& context) {
                if (guard.expired()) {
                    return commands::CommandResult::failed(
                        "markdown view was destroyed");
                }
                std::string slug;
                if (context.args.is_object() &&
                    context.args.contains("slug") &&
                    context.args["slug"].is_string()) {
                    slug = context.args["slug"].get<std::string>();
                }
                if (slug.empty()) {
                    return commands::CommandResult::failed(
                        markdown_command_error(
                            "goto_anchor",
                            "slug must be a non-empty string"));
                }
                if (!goto_anchor(slug)) {
                    return commands::CommandResult::failed(
                        markdown_command_error(
                            "goto_anchor",
                            "anchor " + repr(slug) +
                                " is not available"));
                }
                return commands::CommandResult::completed();
            }));
    markdown_command_handlers_.push_back(
        markdown_commands_->add_handler(
            "markdown.activate_link",
            commands::HandlerTier::WidgetLocal, scope, nullptr,
            [this, guard](const commands::CommandContext& context) {
                if (guard.expired()) {
                    return commands::CommandResult::failed(
                        "markdown view was destroyed");
                }
                std::optional<std::int64_t> ordinal;
                if (context.args.is_object() &&
                    context.args.contains("ordinal") &&
                    !context.args["ordinal"].is_null()) {
                    const nlohmann::json& value =
                        context.args["ordinal"];
                    if (!value.is_number_integer() ||
                        value.is_boolean()) {
                        return commands::CommandResult::failed(
                            markdown_command_error(
                                "activate_link",
                                "ordinal must be an integer"));
                    }
                    ordinal = value.get<std::int64_t>();
                }
                if (!activate_link(ordinal)) {
                    return commands::CommandResult::failed(
                        markdown_command_error(
                            "activate_link",
                            "no live link is available"));
                }
                return commands::CommandResult::completed();
            }));
}

void markdown_view::register_markdown_input() {
    if (markdown_router_ == nullptr) {
        return;
    }
    const std::weak_ptr<int> guard = markdown_alive_;
    markdown_router_handlers_.push_back(
        markdown_router_->add_handler(
            *this, "input.key.pressed",
            [guard](events::EventContext& context) {
                if (guard.expired()) {
                    return;
                }
                std::string key;
                if (context.event().payload.is_object() &&
                    context.event().payload.contains("key") &&
                    context.event().payload["key"].is_string()) {
                    key = context.event().payload["key"]
                                 .get<std::string>();
                }
                if (key == "Enter") {
                    context.dispatch_command(
                        "markdown.activate_link",
                        nlohmann::json::object());
                    context.mark_handled();
                }
            }));
}

void markdown_view::detach_markdown_commands() {
    if (markdown_commands_ != nullptr) {
        for (std::uint64_t handler : markdown_command_handlers_) {
            markdown_commands_->remove_handler(handler);
        }
        markdown_command_handlers_.clear();
        markdown_commands_ = nullptr;
    }
    if (markdown_router_ != nullptr) {
        for (std::uint64_t handler : markdown_router_handlers_) {
            markdown_router_->remove_handler(handler);
        }
        markdown_router_handlers_.clear();
        markdown_router_ = nullptr;
    }
}

void markdown_view::on_mount() {
    TextView::on_mount();
    if (tree() == nullptr) {
        return;
    }
    markdown_commands_ = tree()->command_registry();
    markdown_router_ = tree()->router();
    register_markdown_commands();
    register_markdown_input();
}

void markdown_view::on_unmount() {
    detach_markdown_commands();
    TextView::on_unmount();
}

std::vector<std::string> markdown_view::style_parts() const {
    std::vector<std::string> parts = TextView::style_parts();
    for (const char* part : kMarkdownStyleParts) {
        if (std::find(parts.begin(), parts.end(), part) == parts.end()) {
            parts.emplace_back(part);
        }
    }
    return parts;
}

nlohmann::json markdown_view::inspect() const {
    nlohmann::json output = TextView::inspect();
    nlohmann::json report = nlohmann::json::object();
    report["max_blocks"] = max_blocks_.get();
    report["toc"] = toc_.get();
    report["anchors"] = anchors_.get();
    report["highlight_theme"] = highlight_theme_.get();
    report["block_count"] = blocks_.size();
    report["truncated_blocks"] = truncated_blocks_;
    nlohmann::json toc_json = nlohmann::json::array();
    for (const markdown_toc_entry& entry : toc_entries()) {
        nlohmann::json item = nlohmann::json::object();
        item["ordinal"] = entry.ordinal;
        item["level"] = entry.level;
        item["title"] = entry.title;
        item["slug"] = entry.slug;
        toc_json.push_back(std::move(item));
    }
    report["toc_entries"] = std::move(toc_json);
    report["toc_truncated"] = toc_truncated();
    nlohmann::json links_json = nlohmann::json::array();
    for (const markdown_link& link : links_) {
        nlohmann::json item = nlohmann::json::object();
        item["ordinal"] = link.ordinal;
        item["label"] = link.label;
        item["url"] = link.url;
        item["line_id"] = link.line_id;
        links_json.push_back(std::move(item));
    }
    report["links"] = std::move(links_json);
    report["pending_bytes"] = parser_.pending_bytes();
    report["pending_text_bytes"] = 0;
    nlohmann::json diagnostics_json = nlohmann::json::array();
    for (const std::string& item : markup_diagnostics_) {
        diagnostics_json.push_back(item);
    }
    report["markup_diagnostics"] = std::move(diagnostics_json);
    report["render_failures"] = render_failures_;
    report["worker_active"] = false;
    output["markdown_view"] = std::move(report);
    return output;
}

void markdown_view::diagnose(std::string message) const {
    if (tree() != nullptr) {
        tree()->diagnose(std::move(message));
    }
}

} // namespace avui::widgets
