// UTF-8 decoding implementation (AVUI-TXT-001).
#include <avui/text/utf8.hpp>

namespace avui::text {

DecodeResult decode_one(std::string_view utf8, std::size_t pos) {
    const auto* p = reinterpret_cast<const unsigned char*>(utf8.data());
    const std::size_t n = utf8.size();
    if (pos >= n) {
        return {0, 0, DecodeStatus::Truncated};
    }
    const unsigned char c = p[pos];
    if (c < 0x80) {
        return {static_cast<char32_t>(c), 1, DecodeStatus::Ok};
    }

    std::size_t len = 0;
    unsigned char lo = 0x80, hi = 0xBF; // bounds for the second octet
    char32_t cp = 0;
    if (c >= 0xC2 && c <= 0xDF) {
        len = 2;
        cp = c & 0x1F;
    } else if (c == 0xE0) {
        len = 3;
        lo = 0xA0; // no overlongs
        cp = c & 0x0F;
    } else if (c >= 0xE1 && c <= 0xEC) {
        len = 3;
        cp = c & 0x0F;
    } else if (c == 0xED) {
        len = 3;
        hi = 0x9F; // no surrogates
        cp = c & 0x0F;
    } else if (c >= 0xEE && c <= 0xEF) {
        len = 3;
        cp = c & 0x0F;
    } else if (c == 0xF0) {
        len = 4;
        lo = 0x90; // no overlongs
        cp = c & 0x07;
    } else if (c >= 0xF1 && c <= 0xF3) {
        len = 4;
        cp = c & 0x07;
    } else if (c == 0xF4) {
        len = 4;
        hi = 0x8F; // <= U+10FFFF
        cp = c & 0x07;
    } else {
        // 0x80-0xC1 (stray continuation / overlong 2-byte lead), 0xF5-0xFF.
        return {0, 1, DecodeStatus::Invalid};
    }

    const std::size_t avail = n - pos - 1; // bytes after the lead
    const std::size_t check = avail < len - 1 ? avail : len - 1;
    std::size_t cont = 0; // valid continuation bytes seen
    for (; cont < check; ++cont) {
        const unsigned char b = p[pos + 1 + cont];
        const unsigned char clo = cont == 0 ? lo : 0x80;
        const unsigned char chi = cont == 0 ? hi : 0xBF;
        if (b < clo || b > chi) {
            break;
        }
        cp = (cp << 6) | (b & 0x3F);
    }
    if (cont < check) {
        // Bad continuation after `cont` valid ones: the ill-formed subpart is
        // the lead plus the valid prefix (maximal-subpart substitution).
        return {0, static_cast<std::uint8_t>(1 + cont), DecodeStatus::Invalid};
    }
    if (avail < len - 1) {
        return {0, 0, DecodeStatus::Truncated};
    }
    return {cp, static_cast<std::uint8_t>(len), DecodeStatus::Ok};
}

bool is_valid_utf8(std::string_view utf8) {
    std::size_t i = 0;
    while (i < utf8.size()) {
        const DecodeResult r = decode_one(utf8, i);
        if (r.status != DecodeStatus::Ok) {
            return false;
        }
        i += r.length;
    }
    return true;
}

void encode_one(char32_t cp, std::string& out) {
    if (cp > 0x10FFFF || (cp >= 0xD800 && cp <= 0xDFFF)) {
        cp = kReplacementChar;
    }
    if (cp < 0x80) {
        out.push_back(static_cast<char>(cp));
    } else if (cp < 0x800) {
        out.push_back(static_cast<char>(0xC0 | (cp >> 6)));
        out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
    } else if (cp < 0x10000) {
        out.push_back(static_cast<char>(0xE0 | (cp >> 12)));
        out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
        out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
    } else {
        out.push_back(static_cast<char>(0xF0 | (cp >> 18)));
        out.push_back(static_cast<char>(0x80 | ((cp >> 12) & 0x3F)));
        out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
        out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
    }
}

std::u32string decode_to_utf32(std::string_view utf8) {
    std::u32string out;
    std::size_t i = 0;
    while (i < utf8.size()) {
        const DecodeResult r = decode_one(utf8, i);
        if (r.status == DecodeStatus::Ok) {
            out.push_back(r.code_point);
            i += r.length;
        } else {
            out.push_back(kReplacementChar);
            i += r.status == DecodeStatus::Invalid ? r.length : 1;
        }
    }
    return out;
}

std::string Utf8Decoder::feed(std::string_view bytes) {
    std::string out;
    std::size_t i = 0;

    // Complete any held sequence first. The held bytes are revalidated after
    // every appended byte: a prefix can be provably ill-formed before the
    // full length arrives (e.g. E0 80 is an overlong after two bytes).
    while (pending_len_ != 0) {
        const auto lead = static_cast<unsigned char>(pending_[0]);
        if (lead < 0xC2 || lead > 0xF4) {
            // Stray continuation left over from an ill-formed subpart: it can
            // never start a sequence, replace it immediately.
            encode_one(kReplacementChar, out);
            for (std::uint8_t k = 1; k < pending_len_; ++k) {
                pending_[k - 1] = pending_[k];
            }
            --pending_len_;
            continue;
        }
        if (i >= bytes.size()) {
            break; // valid prefix, needs more bytes
        }
        const auto b = static_cast<unsigned char>(bytes[i]);
        if (b < 0x80 || b > 0xBF) {
            // The held prefix is ill-formed (missing continuation): replace
            // it as one maximal subpart; the byte is reprocessed below.
            encode_one(kReplacementChar, out);
            pending_len_ = 0;
            break;
        }
        pending_[pending_len_++] = bytes[i++];
        const DecodeResult r =
            decode_one(std::string_view(pending_, pending_len_), 0);
        if (r.status == DecodeStatus::Ok) {
            out.append(pending_, pending_len_);
            pending_len_ = 0;
        } else if (r.status == DecodeStatus::Invalid) {
            // Maximal-subpart substitution: replace the ill-formed subpart
            // and re-examine the remaining tail (stray continuations).
            encode_one(kReplacementChar, out);
            for (std::uint8_t k = r.length; k < pending_len_; ++k) {
                pending_[k - r.length] = pending_[k];
            }
            pending_len_ = static_cast<std::uint8_t>(pending_len_ - r.length);
        }
        // Truncated: still a valid prefix; loop consumes more bytes or the
        // i >= bytes.size() guard above breaks out and waits.
    }
    if (pending_len_ != 0) {
        return out; // still incomplete; wait for more bytes
    }

    while (i < bytes.size()) {
        const DecodeResult r = decode_one(bytes, i);
        if (r.status == DecodeStatus::Ok) {
            out.append(bytes, i, r.length);
            i += r.length;
        } else if (r.status == DecodeStatus::Invalid) {
            encode_one(kReplacementChar, out);
            i += r.length;
        } else { // Truncated: hold the tail.
            pending_len_ = static_cast<std::uint8_t>(bytes.size() - i);
            for (std::uint8_t k = 0; k < pending_len_; ++k) {
                pending_[k] = bytes[i + k];
            }
            break;
        }
    }
    return out;
}

std::string Utf8Decoder::finish() {
    std::string out;
    if (pending_len_ != 0) {
        encode_one(kReplacementChar, out);
        pending_len_ = 0;
    }
    return out;
}

} // namespace avui::text
