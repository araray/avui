// Tag string model — file 08 §9.1.1: lexical grammar, normalization,
// reserved namespaces (Table 9.1), and per-assignment provenance
// (AVUI-TAG-001/002/003/004/005).
//
// A tag is a namespaced string label `segment [ ":" segment ]` over
// ALPHA / DIGIT / "-" / "_" / "."; normalization (trim, Unicode NFC, ASCII
// lowercase fold) applies before any storage, comparison, or matching, and
// the normalized form is the only form ever compared (AVUI-TAG-003).
//
// Interpretation decision (recorded in AGENTS_CONTEXT.md): the NFC step is
// the identity over every string the closed ASCII grammar can accept, and no
// non-ASCII input can canonically compose to pure ASCII — so NFC is
// implemented as strict UTF-8 validation plus the ASCII fold, with no
// normalization tables. Non-ASCII input is rejected at grammar validation.
#pragma once

#include <cstddef>
#include <cstdint>
#include <stdexcept>
#include <string>
#include <string_view>

namespace avui::tags {

// Bounds (AVUI-TAG-003): the normalized form is at most 64 characters total
// (the operative bound); each grammar segment is 1–32 tag-chars.
inline constexpr std::size_t kMaxTagLength = 64;
inline constexpr std::size_t kMaxSegmentLength = 32;

// Assigning authority recorded per (widget, tag) assignment — the closed set
// of §9.1.1 (AVUI-TAG-002). Removal by one authority removes only its own
// assignment (AVUI-TAG-005).
enum class Provenance : std::uint8_t { Config, Code, Theme, Plugin };

const char* to_string(Provenance p) noexcept;
bool provenance_from_string(std::string_view s, Provenance& out) noexcept;

// Reserved namespaces (Table 9.1, AVUI-TAG-004): `user` is reserved for
// applications (the framework never assigns beneath it, AVUI-TAG-001);
// `sys` is framework-runtime-only; `avui` is specification-reserved.
bool is_reserved_namespace(std::string_view ns) noexcept;  // user / sys / avui
bool is_framework_namespace(std::string_view ns) noexcept; // sys / avui

// Typed tag validation error (AVUI-TAG-003): carries the offending value and
// its source location (config key, code site, …) for diagnostics.
class TagError : public std::runtime_error {
public:
    enum class Reason {
        Empty,              // nothing left after trimming
        TooLong,            // normalized form exceeds the 64-char total
        SegmentTooLong,     // a segment exceeds 32 tag-chars
        EmptySegment,       // ":" present with an empty side
        TooManySegments,    // more than one namespace separator
        InvalidCharacter,   // character outside ALPHA/DIGIT/'-'/'_'/'.'
        InvalidUtf8,        // input is not well-formed UTF-8
        ReservedNamespace,  // sys/avui assignment by a non-framework authority
        DerivedTagReadOnly, // TODO(AVUI-TAG-006, staged): derived-tag registry
    };

    TagError(Reason reason, std::string value, std::string source,
             std::string detail);

    Reason reason() const noexcept { return reason_; }
    const std::string& value() const noexcept { return value_; }
    const std::string& source() const noexcept { return source_; }

private:
    Reason reason_;
    std::string value_;
    std::string source_;
};

// Normalize raw tag text per §9.1.1: trim surrounding whitespace, Unicode
// NFC (identity over the accepted ASCII grammar — see header note), ASCII
// lowercase fold, then validate grammar and bounds. Throws TagError naming
// the offending value on any violation (AVUI-TAG-003).
std::string normalize_tag(std::string_view raw, std::string_view source = {});

// A normalized, validated tag. Construction is only via parse(); the stored
// text is always the normalized form.
class Tag {
public:
    static Tag parse(std::string_view raw, std::string_view source = {}) {
        return Tag(normalize_tag(raw, source));
    }

    const std::string& text() const noexcept { return text_; }

    // Namespace segment (empty for a bare tag) and name segment.
    std::string_view ns() const noexcept {
        return colon_ == npos ? std::string_view{}
                              : std::string_view(text_).substr(0, colon_);
    }
    std::string_view name() const noexcept {
        return colon_ == npos ? std::string_view(text_)
                              : std::string_view(text_).substr(colon_ + 1);
    }
    bool bare() const noexcept { return colon_ == npos; }
    bool in_namespace(std::string_view ns) const noexcept { return this->ns() == ns; }

    bool operator==(const Tag& o) const noexcept { return text_ == o.text_; }
    bool operator!=(const Tag& o) const noexcept { return text_ != o.text_; }
    bool operator<(const Tag& o) const noexcept { return text_ < o.text_; }

private:
    static constexpr std::size_t npos = std::string::npos;
    explicit Tag(std::string normalized)
        : text_(std::move(normalized)), colon_(text_.find(':')) {}

    std::string text_;
    std::size_t colon_;
};

// AVUI-TAG-004: assignment beneath `sys` or `avui` by configuration, code,
// theme, or plugin is a validation error. `user.*` is open to applications
// (AVUI-TAG-001; framework call sites simply never assign beneath it).
// Throws TagError{ReservedNamespace}.
void validate_assignment(const Tag& tag, Provenance authority);

// One authority's attachment of a tag to a widget (AVUI-TAG-002/005).
struct TagAssignment {
    Tag tag;
    Provenance provenance;

    bool operator==(const TagAssignment& o) const noexcept {
        return tag == o.tag && provenance == o.provenance;
    }
};

// TODO(AVUI-TAG-006, staged optional-capability): derived tags — registered
// named derivations over declared property dependencies, read-only,
// recomputed only on dependency invalidation. Not part of milestone M2a.

} // namespace avui::tags
