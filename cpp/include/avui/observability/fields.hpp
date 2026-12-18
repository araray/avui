// Shared bounded-text and structured-field preparation for the observability
// signal core (Table 14.20; AVUI-OBS-001..004). One sanitization pipeline
// serves every signal: secret-bearing keys are masked through the canonical
// redactor, strings are made display-safe with the canonical text sanitizer,
// and every retained string is bounded by deterministic UTF-8 truncation with
// the visible U+2026 ellipsis used by the `avui.error/v1` contract.
//
// Parity contract with python/avui/observability/_fields.py: identical closed
// domains, identical sanitization order (flatten → sanitize → truncate), and
// identical canonical field ordering. The C++ realization consumes
// `std::string` inputs directly, so the "must be text" type checks of the
// Python realization collapse into the type system.
//
// Backend-neutral: no terminal I/O, no stdout/stderr, no ambient state.
#pragma once

#include <avui/core/error.hpp>
#include <cstddef>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>

#include <nlohmann/json.hpp>

#include <avui/data/redaction.hpp>

namespace avui::observability {

// Domain error for closed-grammar violations of the observability surface.
class ObservabilityError : public Error {
public:
  explicit ObservabilityError(const std::string &message)
      : Error("avui::observability: " + message, [&] {
          Error::Options options;
          options.code = "validation.failed";
          options.category = ErrorCategory::Config;
          options.retry_safe = true;
          options.remediation = "Correct the named argument and retry the operation.";
          return options;
      }()) {}
};

// Deterministic UTF-8 truncation with the visible ellipsis: `text` is clipped
// to at most `maximum` UTF-8 bytes, dropping an ill-formed trailing partial
// code point, and "…" (U+2026) is appended when clipping occurred.
std::string truncate_utf8(std::string_view text, std::size_t maximum);

// Validate, flatten, sanitize, and bound one display-safe observability
// string: NUL is rejected (structured failure), the closed whitespace set
// (\t \n \v \f \r) is flattened to spaces, the canonical sanitizer strips
// escape/control sequences, and the result is truncated to `maximum` bytes.
std::string sanitize_single_line(std::string_view value, std::size_t maximum,
                                 std::string_view field);

// Return sanitized, bounded, canonically ordered fields plus the overflow
// count. `fields` must be a JSON object (null is treated as absent). Keys are
// bounded sanitized single-line text ordered by the raw key; string values
// under secret-bearing keys are replaced with the canonical redaction mask
// before retention; every string value is display-safe and bounded. More
// than `field_count_max` entries are not retained; the excess is returned as
// the visible overflow count. Throws `ObservabilityError` for non-object
// payloads, non-scalar values, non-finite floats, or NUL in keys/values.
std::pair<nlohmann::json, std::uint64_t>
prepare_log_fields(const nlohmann::json &fields, const data::Redactor &redactor,
                   std::size_t field_key_max, std::size_t field_value_max,
                   std::size_t field_count_max);

} // namespace avui::observability
