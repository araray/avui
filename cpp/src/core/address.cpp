#include <avui/core/address.hpp>

#include <array>
#include <cctype>

namespace avui {
namespace {

constexpr std::string_view kScheme = "avui://";

// RFC 3986 unreserved set (Schema 3.1): ALPHA / DIGIT / "-" / "." / "_" / "~".
bool is_unreserved(unsigned char c) {
    const auto uc = static_cast<unsigned char>(c);
    return (uc >= 'A' && uc <= 'Z') || (uc >= 'a' && uc <= 'z') ||
           (uc >= '0' && uc <= '9') || c == '-' || c == '.' || c == '_' ||
           c == '~';
}

bool is_hex(char c) {
    return std::isxdigit(static_cast<unsigned char>(c)) != 0;
}

int hex_value(char c) {
    if (c >= '0' && c <= '9') {
        return c - '0';
    }
    if (c >= 'A' && c <= 'F') {
        return c - 'A' + 10;
    }
    return c - 'a' + 10; // consumers accept lowercase hex (AVUI-CTL-004)
}

// UTF-8 well-formedness check over decoded octets (reject overlongs,
// surrogates, out-of-range code points, truncated sequences).
bool is_valid_utf8(const std::string& s) {
    const auto* p = reinterpret_cast<const unsigned char*>(s.data());
    const std::size_t n = s.size();
    std::size_t i = 0;
    while (i < n) {
        const unsigned char c = p[i];
        if (c < 0x80) {
            ++i;
            continue;
        }
        std::size_t len = 0;
        unsigned char lo = 0x80, hi = 0xBF; // bounds for the second octet
        if (c >= 0xC2 && c <= 0xDF) {
            len = 2;
        } else if (c == 0xE0) {
            len = 3;
            lo = 0xA0; // no overlongs
        } else if (c >= 0xE1 && c <= 0xEC) {
            len = 3;
        } else if (c == 0xED) {
            len = 3;
            hi = 0x9F; // no surrogates
        } else if (c >= 0xEE && c <= 0xEF) {
            len = 3;
        } else if (c == 0xF0) {
            len = 4;
            lo = 0x90;
        } else if (c >= 0xF1 && c <= 0xF3) {
            len = 4;
        } else if (c == 0xF4) {
            len = 4;
            hi = 0x8F; // <= U+10FFFF
        } else {
            return false; // 0x80-0xC1, 0xF5-0xFF
        }
        if (i + len > n) {
            return false;
        }
        if (p[i + 1] < lo || p[i + 1] > hi) {
            return false;
        }
        for (std::size_t j = 2; j < len; ++j) {
            if (p[i + j] < 0x80 || p[i + j] > 0xBF) {
                return false;
            }
        }
        i += len;
    }
    return true;
}

bool is_known_class(const std::string& cls) {
    static const std::array<const char*, 14> kClasses = {
        "session", "view",      "overlay",  "widget",   "provider",
        "model",   "binding",   "command",  "selection", "tag",
        "snapshot", "approval", "diagnostic", "semantree",
    };
    for (const char* k : kClasses) {
        if (cls == k) {
            return true;
        }
    }
    return false;
}

std::vector<std::string_view> split_segments(std::string_view path) {
    std::vector<std::string_view> out;
    std::size_t start = 0;
    while (start <= path.size()) {
        const std::size_t slash = path.find('/', start);
        if (slash == std::string_view::npos) {
            out.push_back(path.substr(start));
            break;
        }
        out.push_back(path.substr(start, slash - start));
        start = slash + 1;
    }
    return out;
}

} // namespace

std::string encode_segment(std::string_view raw) {
    static const char kHex[] = "0123456789ABCDEF"; // producers use uppercase hex
    std::string out;
    out.reserve(raw.size());
    for (const char ch : raw) {
        const auto c = static_cast<unsigned char>(ch);
        if (is_unreserved(c)) {
            out.push_back(static_cast<char>(c));
        } else {
            out.push_back('%');
            out.push_back(kHex[c >> 4]);
            out.push_back(kHex[c & 0x0F]);
        }
    }
    return out;
}

std::string decode_segment(std::string_view encoded) {
    if (encoded.empty()) {
        throw AddressError(AddressError::Reason::EmptySegment,
                           "avui address: empty segment");
    }
    if (encoded == "." || encoded == "..") {
        throw AddressError(AddressError::Reason::ReservedSegment,
                           "avui address: reserved segment '" +
                               std::string(encoded) + "'");
    }
    std::string out;
    out.reserve(encoded.size());
    for (std::size_t i = 0; i < encoded.size(); ++i) {
        const char c = encoded[i];
        if (c != '%') {
            if (!is_unreserved(static_cast<unsigned char>(c))) {
                throw AddressError(
                    AddressError::Reason::MalformedPercentEscape,
                    "avui address: raw non-unreserved octet in segment");
            }
            out.push_back(c);
            continue;
        }
        if (i + 2 >= encoded.size() || !is_hex(encoded[i + 1]) ||
            !is_hex(encoded[i + 2])) {
            throw AddressError(AddressError::Reason::MalformedPercentEscape,
                               "avui address: malformed percent escape");
        }
        out.push_back(static_cast<char>((hex_value(encoded[i + 1]) << 4) |
                                        hex_value(encoded[i + 2])));
        i += 2;
    }
    if (!is_valid_utf8(out)) {
        throw AddressError(AddressError::Reason::InvalidUtf8,
                           "avui address: segment octets are not valid UTF-8");
    }
    // Consumers decode exactly once before applying the reserved-ID rule.
    // This also rejects unnecessarily encoded spellings such as "%2E" while
    // still treating a remaining "%2E" after decoding "%252E" as a literal
    // percent-bearing ID (AVUI-CTL-004).
    if (out == "." || out == "..") {
        throw AddressError(AddressError::Reason::ReservedSegment,
                           "avui address: reserved segment '" + out + "'");
    }
    return out;
}

Address parse(std::string_view address) {
    if (address.substr(0, kScheme.size()) != kScheme) {
        throw AddressError(AddressError::Reason::InvalidScheme,
                           "avui address: missing avui:// scheme");
    }
    std::string_view path = address.substr(kScheme.size());
    if (path.empty()) {
        throw AddressError(AddressError::Reason::MissingAppScope,
                           "avui address: missing app/{app} scope");
    }
    // A trailing slash would yield an empty final segment; reject via decode.
    const auto segs = split_segments(path);
    if (segs.size() < 2 || segs[0] != "app") {
        throw AddressError(AddressError::Reason::MissingAppScope,
                           "avui address: must start with app/{app}");
    }
    if (segs.size() % 2 != 0) {
        throw AddressError(AddressError::Reason::InvalidChain,
                           "avui address: dangling class without segment");
    }

    Address result;
    result.app = decode_segment(segs[1]);
    for (std::size_t i = 2; i < segs.size(); i += 2) {
        // Class names are raw ASCII per Schema 3.1; they are not decoded.
        std::string cls(segs[i]);
        if (!is_known_class(cls)) {
            throw AddressError(AddressError::Reason::UnknownClass,
                               "avui address: unknown class '" + cls + "'");
        }
        result.chain.emplace_back(std::move(cls), decode_segment(segs[i + 1]));
    }

    // Table 3.10 (AVUI-CTL-007): exactly one allowed chain, no repeated
    // class. Length constraints alone enforce non-repetition: every class
    // except widget attaches directly to the app scope (chain length 1), and
    // the widget chain is exactly (view|overlay)/{x}/widget/{id}.
    if (result.chain.empty()) {
        return result; // bare app scope
    }
    if (result.chain.size() == 1) {
        if (result.chain[0].first == "widget") {
            throw AddressError(
                AddressError::Reason::InvalidChain,
                "avui address: widget requires a view or overlay parent scope");
        }
        return result;
    }
    const bool widget_chain =
        result.chain.size() == 2 && result.chain.back().first == "widget" &&
        (result.chain[0].first == "view" || result.chain[0].first == "overlay");
    if (!widget_chain) {
        throw AddressError(AddressError::Reason::InvalidChain,
                           "avui address: chain matches no row of Table 3.10");
    }
    return result;
}

bool validate(std::string_view address) noexcept {
    try {
        parse(address);
        return true;
    } catch (...) {
        return false;
    }
}

std::string to_string(const Address& address) {
    std::string out(kScheme);
    out += "app/";
    out += encode_segment(address.app);
    for (const auto& [cls, id] : address.chain) {
        out.push_back('/');
        out += cls;
        out.push_back('/');
        out += encode_segment(id);
    }
    return out;
}

std::string canonicalize(std::string_view address) {
    return to_string(parse(address));
}

} // namespace avui
