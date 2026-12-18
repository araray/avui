// avui:// control-object address codec — Schema 3.1, Table 3.10,
// AVUI-CTL-003/004/007.
//
// One-pass codec contract (AVUI-CTL-004): producers percent-encode each
// segment exactly once (uppercase hex, RFC 3986 unreserved set); consumers
// decode exactly once (accept upper/lowercase hex; reject malformed %
// sequences, non-UTF-8 octets, and the reserved segments "." and "..").
// Canonical comparison form = decode once, re-encode minimally with
// uppercase hex; two addresses are equivalent iff those forms are
// byte-identical.
#pragma once

#include <avui/core/error.hpp>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace avui {

class AddressError : public Error {
public:
    enum class Reason {
        InvalidScheme,          // not "avui://"
        MissingAppScope,        // no app/{app} scope
        EmptySegment,           // a path segment is empty
        MalformedPercentEscape, // "%" not followed by two hex digits
        InvalidUtf8,            // decoded octets are not valid UTF-8
        ReservedSegment,        // "." or ".."
        UnknownClass,           // class segment not in Schema 3.1
        InvalidChain,           // chain matches no row of Table 3.10
    };

    AddressError(Reason reason, std::string detail)
        : Error(detail, [&] {
            Error::Options options;
            options.code = "config.validation_failed";
            options.category = ErrorCategory::Config;
            options.remediation = "Correct the configuration and retry construction.";
            return options;
        }()), reason_(reason) {}

    Reason reason() const noexcept { return reason_; }

private:
    Reason reason_;
};

// A parsed address: app scope id plus the decoded (class, id) chain.
struct Address {
    std::string app;
    std::vector<std::pair<std::string, std::string>> chain;

    // Object class of the addressed object: the terminal chain class, or
    // "app" for the bare application scope.
    std::string object_class() const { return chain.empty() ? "app" : chain.back().first; }
};

// Percent-encode one segment exactly once: unreserved octets pass through,
// everything else becomes %XX with uppercase hex (producer rule,
// AVUI-CTL-004).
std::string encode_segment(std::string_view raw);

// Decode one segment exactly once (consumer rule, AVUI-CTL-004). Throws
// AddressError on malformed % sequences, invalid UTF-8, or "." / "..".
std::string decode_segment(std::string_view encoded);

// Parse and validate an address (Schema 3.1 + Table 3.10, AVUI-CTL-007).
// Throws AddressError on any violation.
Address parse(std::string_view address);

// Non-throwing validation predicate.
bool validate(std::string_view address) noexcept;

// Canonical comparison form: decode once, re-encode minimally with
// uppercase hex. Throws AddressError on invalid input.
std::string canonicalize(std::string_view address);

// Serialize a parsed Address to its canonical form.
std::string to_string(const Address& address);

} // namespace avui
