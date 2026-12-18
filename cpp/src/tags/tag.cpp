// Tag string model implementation — file 08 §9.1.1
// (AVUI-TAG-001/002/003/004/005). See the header for the NFC interpretation
// decision.

#include <avui/tags/tag.hpp>

#include <avui/text/sanitize.hpp>
#include <avui/text/utf8.hpp>

namespace avui::tags {

const char* to_string(Provenance p) noexcept {
    switch (p) {
    case Provenance::Config: return "config";
    case Provenance::Code:   return "code";
    case Provenance::Theme:  return "theme";
    case Provenance::Plugin: return "plugin";
    }
    return "?";
}

bool provenance_from_string(std::string_view s, Provenance& out) noexcept {
    if (s == "config") { out = Provenance::Config; return true; }
    if (s == "code")   { out = Provenance::Code;   return true; }
    if (s == "theme")  { out = Provenance::Theme;  return true; }
    if (s == "plugin") { out = Provenance::Plugin; return true; }
    return false;
}

bool is_reserved_namespace(std::string_view ns) noexcept {
    return ns == "user" || ns == "sys" || ns == "avui";
}

bool is_framework_namespace(std::string_view ns) noexcept {
    return ns == "sys" || ns == "avui";
}

TagError::TagError(Reason reason, std::string value, std::string source,
                   std::string detail)
    // Hostile tag bytes are sanitized, never rejected, so the typed
    // rejection itself always surfaces (mirrors python free-text).
    : Error(text::sanitize(source.empty()
                             ? "invalid tag '" + value + "': " + detail
                             : "invalid tag '" + value + "' (" + source +
                                   "): " + detail), [&] {
        Error::Options options;
        options.code = "config.validation_failed";
        options.category = ErrorCategory::Config;
        options.remediation = "Correct the configuration and retry construction.";
        return options;
    }()),
      reason_(reason), value_(std::move(value)), source_(std::move(source)) {}

namespace {

bool is_tag_char(char c) noexcept {
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
           (c >= '0' && c <= '9') || c == '-' || c == '_' || c == '.';
}

bool is_trim_ws(char c) noexcept {
    return c == ' ' || c == '\t' || c == '\r' || c == '\n' || c == '\v' ||
           c == '\f';
}

[[noreturn]] void fail(TagError::Reason r, std::string_view value,
                       std::string_view source, const std::string& detail) {
    throw TagError(r, std::string(value), std::string(source), detail);
}

} // namespace

std::string normalize_tag(std::string_view raw, std::string_view source) {
    // §9.1.1 normalization: trim surrounding whitespace first.
    std::size_t begin = 0, end = raw.size();
    while (begin < end && is_trim_ws(raw[begin])) ++begin;
    while (end > begin && is_trim_ws(raw[end - 1])) --end;
    const std::string_view trimmed = raw.substr(begin, end - begin);

    if (trimmed.empty())
        fail(TagError::Reason::Empty, raw, source, "tag is empty");

    // NFC step: the accepted grammar is pure ASCII, over which NFC is the
    // identity; input must still be well-formed UTF-8 (see header note).
    if (!text::is_valid_utf8(trimmed))
        fail(TagError::Reason::InvalidUtf8, raw, source,
             "input is not well-formed UTF-8");

    // ASCII lowercase fold; reject anything non-ASCII or outside tag-char.
    std::string out;
    out.reserve(trimmed.size());
    for (char c : trimmed) {
        const unsigned char uc = static_cast<unsigned char>(c);
        if (uc >= 0x80)
            fail(TagError::Reason::InvalidCharacter, raw, source,
                 "non-ASCII character in tag (grammar admits only "
                 "ALPHA/DIGIT/'-'/'_'/'.')");
        if (c == ':') {
            out.push_back(c);
            continue;
        }
        if (!is_tag_char(c))
            fail(TagError::Reason::InvalidCharacter, raw, source,
                 std::string("character '") + c + "' is not a tag-char");
        if (c >= 'A' && c <= 'Z')
            c = static_cast<char>(c - 'A' + 'a');
        out.push_back(c);
    }

    // Bounds (AVUI-TAG-003): the 64-char total is the operative bound.
    if (out.size() > kMaxTagLength)
        fail(TagError::Reason::TooLong, raw, source,
             "normalized form exceeds the 64-character total bound (" +
                 std::to_string(out.size()) + " chars)");

    // Grammar: segment [ ":" segment ], segments 1–32 tag-chars.
    const std::size_t first_colon = out.find(':');
    if (first_colon != std::string::npos &&
        out.find(':', first_colon + 1) != std::string::npos)
        fail(TagError::Reason::TooManySegments, raw, source,
             "at most one namespace separator ':' is allowed");
    const std::size_t seg1_len =
        first_colon == std::string::npos ? out.size() : first_colon;
    const std::size_t seg2_len =
        first_colon == std::string::npos ? 0 : out.size() - first_colon - 1;
    if ((first_colon != std::string::npos) && (seg1_len == 0 || seg2_len == 0))
        fail(TagError::Reason::EmptySegment, raw, source,
             "':' requires a non-empty namespace and a non-empty name");
    if (seg1_len > kMaxSegmentLength || seg2_len > kMaxSegmentLength)
        fail(TagError::Reason::SegmentTooLong, raw, source,
             "a segment exceeds the 32 tag-char bound");
    return out;
}

void validate_assignment(const Tag& tag, Provenance authority) {
    (void)authority; // every authority in the closed set is non-framework
    if (is_framework_namespace(tag.ns()))
        throw TagError(TagError::Reason::ReservedNamespace, tag.text(), {},
                       std::string("namespace '") + std::string(tag.ns()) +
                           "' is framework-reserved (Table 9.1); assignment "
                           "by config/code/theme/plugin is a validation error");
}

} // namespace avui::tags
