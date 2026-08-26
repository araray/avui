// AVUI text engine — UTF-8 decoding (AVUI-TXT-001).
// Strict single-sequence decoding (overlongs, surrogates, out-of-range and
// truncated sequences rejected), whole-string validation, and an incremental
// decoder for streaming provider output: feed bytes, get valid code points
// back, incomplete trailing sequences are held until more input or finish().
// The incremental decoder is the first stage of the untrusted-input
// sanitization pipeline (file 06 §7); the full parser pipeline is M3.
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstddef>
#include <cstdint>
#include <string>
#include <string_view>

namespace avui::text {

inline constexpr char32_t kReplacementChar = 0xFFFD;

enum class DecodeStatus {
    Ok,        // a valid scalar value was decoded
    Invalid,   // ill-formed sequence (overlong, surrogate, bad continuation, …)
    Truncated, // input ends in the middle of an otherwise valid sequence
};

struct DecodeResult {
    char32_t code_point = 0;    // valid only when status == Ok
    std::uint8_t length = 0;    // bytes to advance (even on Invalid: the size
                                // of the ill-formed subpart, >= 1)
    DecodeStatus status = DecodeStatus::Invalid;
};

// Decode the single sequence starting at `pos`. On Invalid, `length` is the
// length of the longest valid prefix of the ill-formed sequence (at least 1),
// so callers implementing U+FFFD substitution of maximal subparts can resync.
DecodeResult decode_one(std::string_view utf8, std::size_t pos);

// Whole-string strict validation (same rules as decode_one applied to every
// sequence). Mirrors the check used by core/address.cpp for avui:// segments.
bool is_valid_utf8(std::string_view utf8);

// Decode the whole string, replacing every ill-formed subpart with U+FFFD
// and treating a truncated tail as ill-formed.
std::u32string decode_to_utf32(std::string_view utf8);

// Encode one scalar value as UTF-8. Out-of-range/surrogate inputs are
// encoded as U+FFFD (they cannot be produced by decode_one).
void encode_one(char32_t cp, std::string& out);

// Streaming decoder (provider-output sanitization stage 1, file 06 §7).
// Thread-unsafe, bounded state: at most 3 pending bytes.
class Utf8Decoder {
public:
    // Feed a chunk of bytes; returns the chunk's decodable content re-encoded
    // as well-formed UTF-8, with each ill-formed subpart replaced by U+FFFD.
    // An incomplete trailing sequence is held back (not emitted) until more
    // input arrives or finish() is called.
    std::string feed(std::string_view bytes);

    // End of stream: any held incomplete sequence is emitted as U+FFFD.
    std::string finish();

    bool has_pending() const { return pending_len_ != 0; }

private:
    char pending_[4] = {};
    std::uint8_t pending_len_ = 0;
};

} // namespace avui::text
