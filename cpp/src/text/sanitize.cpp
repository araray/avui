// Untrusted-text sanitization (AVUI-TXT-002, AVUI-TXT-006).
#include <avui/text/sanitize.hpp>

#include <avui/text/utf8.hpp>
#include <avui/text/width.hpp>

namespace avui::text {

namespace {

constexpr unsigned char kEsc = 0x1B;
constexpr unsigned char kBel = 0x07;

bool is_intermediate(unsigned char b) { return b >= 0x20 && b <= 0x2F; }

// Consume an ESC-initiated sequence starting at bytes[i] == ESC.
// Returns the number of bytes to drop (>= 1; 1 means "lone ESC").
std::size_t ansi_sequence_length(std::string_view bytes, std::size_t i) {
    const auto* p = reinterpret_cast<const unsigned char*>(bytes.data());
    const std::size_t n = bytes.size();
    if (i + 1 >= n) {
        return 1; // lone trailing ESC: strip it
    }
    const unsigned char b1 = p[i + 1];

    // CSI: ESC [ parameters intermediates final(0x40-0x7E).
    if (b1 == '[') {
        std::size_t j = i + 2;
        while (j < n && p[j] >= 0x30 && p[j] <= 0x3F) {
            ++j; // parameter bytes
        }
        while (j < n && is_intermediate(p[j])) {
            ++j;
        }
        if (j < n && p[j] >= 0x40 && p[j] <= 0x7E) {
            return j - i + 1;
        }
        return n - i; // malformed/incomplete CSI: strip to end of input
    }

    // OSC: ESC ] … terminated by BEL or ST (ESC \). ALWAYS stripped,
    // including unterminated (AVUI-TXT-006, DS:SEC-011).
    if (b1 == ']') {
        std::size_t j = i + 2;
        while (j < n) {
            if (p[j] == kBel) {
                return j - i + 1;
            }
            if (p[j] == kEsc && j + 1 < n && p[j + 1] == '\\') {
                return j - i + 2;
            }
            ++j;
        }
        return n - i; // unterminated OSC: strip to end of input
    }

    // DCS (ESC P), SOS (ESC X), PM (ESC ^), APC (ESC _): … ST.
    if (b1 == 'P' || b1 == 'X' || b1 == '^' || b1 == '_') {
        std::size_t j = i + 2;
        while (j < n) {
            if (p[j] == kEsc && j + 1 < n && p[j + 1] == '\\') {
                return j - i + 2;
            }
            ++j;
        }
        return n - i; // unterminated: strip to end of input
    }

    // nF sequences (charset designations etc.): ESC intermediates* final.
    if (is_intermediate(b1) || (b1 >= 0x30 && b1 <= 0x7E)) {
        std::size_t j = i + 1;
        while (j < n && is_intermediate(p[j])) {
            ++j;
        }
        if (j < n && p[j] >= 0x30 && p[j] <= 0x7E) {
            return j - i + 1;
        }
        return n - i;
    }

    // Anything else after ESC: strip the ESC alone and reprocess the byte.
    return 1;
}

void emit_control(char32_t cp, const SanitizeOptions& opts, std::string& out,
                  std::uint32_t& col) {
    if (opts.control == ControlPolicy::Drop) {
        return;
    }
    if (opts.control == ControlPolicy::CaretNotation && cp < 0x80) {
        // Caret notation covers C0 (0x00-0x1F -> ^@ .. ^_) and DEL (^?).
        out.push_back('^');
        out.push_back(static_cast<char>(cp == 0x7F ? '?' : '@' + cp));
        col += 2;
    } else {
        encode_one(kReplacementChar, out);
        col += 1;
    }
}

} // namespace

std::string sanitize(std::string_view bytes, const SanitizeOptions& opts) {
    const std::uint8_t tab_width = opts.tab_width == 0 ? 1 : opts.tab_width;
    std::string out;
    out.reserve(bytes.size());
    std::uint32_t col = 0; // display cells since last '\n' (tab stops)

    std::size_t i = 0;
    while (i < bytes.size()) {
        const auto b = static_cast<unsigned char>(bytes[i]);
        if (b == kEsc) {
            i += ansi_sequence_length(bytes, i);
            continue;
        }
        const DecodeResult r = decode_one(bytes, i);
        char32_t cp = 0;
        if (r.status == DecodeStatus::Ok) {
            cp = r.code_point;
            i += r.length;
        } else {
            cp = kReplacementChar;
            i += r.status == DecodeStatus::Invalid ? r.length : 1;
        }

        if (cp == '\t') {
            if (opts.preserve_tabs) {
                out.push_back('\t');
                col += tab_width - (col % tab_width);
                continue;
            }
            // Tabs expand at decode time, never at paint time (AVUI-TXT-002).
            const std::uint32_t spaces = tab_width - (col % tab_width);
            out.append(spaces, ' ');
            col += spaces;
            continue;
        }
        if (cp == '\n') {
            out.push_back('\n');
            col = 0;
            continue;
        }
        if (cp == '\r' && i < bytes.size() && bytes[i] == '\n') {
            // CRLF is the RFC 4180 record separator: it passes through as a
            // single newline (the record parsers split on it) instead of
            // being control-rendered, which corrupted CRLF-authored files.
            out.push_back('\n');
            ++i;
            col = 0;
            continue;
        }
        if (cp < 0x20 || cp == 0x7F || (cp >= 0x80 && cp <= 0x9F)) {
            // C0 (other than tab/LF), DEL, C1: render.control_policy
            // (AVUI-TXT-002). '\r' is not structural for display text.
            emit_control(cp, opts, out, col);
            continue;
        }
        encode_one(cp, out);
        col += code_point_width(cp);
    }
    return out;
}

} // namespace avui::text
