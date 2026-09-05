// Shared bounded-text and structured-field preparation — see fields.hpp.
#include <avui/observability/fields.hpp>

#include <cmath>
#include <utility>

#include <avui/core/error.hpp>
#include <avui/text/sanitize.hpp>

namespace avui::observability {
namespace {

constexpr char kEllipsis[] = "\xE2\x80\xA6"; // U+2026

bool is_flattened_whitespace(char c) {
  return c == '\t' || c == '\n' || c == '\v' || c == '\f' || c == '\r';
}

std::string flatten_whitespace(std::string_view value) {
  std::string out;
  out.reserve(value.size());
  for (const char c : value) {
    out.push_back(is_flattened_whitespace(c) ? ' ' : c);
  }
  return out;
}

} // namespace

std::string truncate_utf8(std::string_view text, std::size_t maximum) {
  if (maximum < 3) {
    throw ObservabilityError(
        "truncation bound must be at least the ellipsis width");
  }
  if (text.size() <= maximum) {
    return std::string(text);
  }
  std::size_t end = maximum - 3;
  // Drop an incomplete trailing code point, exactly like decoding the
  // clipped bytes with errors ignored.
  while (end > 0 && (static_cast<unsigned char>(text[end]) & 0xC0) == 0x80) {
    --end;
  }
  return std::string(text.substr(0, end)) + kEllipsis;
}

std::string sanitize_single_line(std::string_view value, std::size_t maximum,
                                 std::string_view field) {
  if (value.find('\0') != std::string_view::npos) {
    throw ObservabilityError(std::string(field) + " must be text without NUL");
  }
  const std::string flattened = flatten_whitespace(value);
  const std::string sanitized = text::sanitize(flattened);
  return truncate_utf8(sanitized, maximum);
}

std::pair<nlohmann::json, std::uint64_t>
prepare_log_fields(const nlohmann::json &fields, const data::Redactor &redactor,
                   std::size_t field_key_max, std::size_t field_value_max,
                   std::size_t field_count_max) {
  nlohmann::json prepared = nlohmann::json::object();
  if (fields.is_null()) {
    return {std::move(prepared), 0};
  }
  if (!fields.is_object()) {
    throw ObservabilityError(
        "log fields must be a mapping of string keys to scalar values");
  }
  std::uint64_t overflow = 0;
  // nlohmann object iteration is ordered by the raw key, matching the
  // Python realization's sorted-key processing order.
  for (auto it = fields.begin(); it != fields.end(); ++it) {
    const std::string &raw_key = it.key();
    const nlohmann::json &value = it.value();
    const std::string bounded_key =
        sanitize_single_line(raw_key, field_key_max, "field key");
    nlohmann::json retained;
    if (value.is_null() || value.is_boolean() || value.is_number_integer() ||
        value.is_number_unsigned()) {
      retained = value;
    } else if (value.is_number_float()) {
      const double number = value.get<double>();
      if (!std::isfinite(number)) {
        throw ObservabilityError("log field values must be finite");
      }
      retained = value;
    } else if (value.is_string()) {
      if (redactor.key_is_sensitive(raw_key)) {
        retained = avui::Error::kRedactionMask;
      } else {
        retained = sanitize_single_line(value.get<std::string>(),
                                        field_value_max, "field value");
      }
    } else {
      throw ObservabilityError(
          "log field values must be None, bool, int, float, or str");
    }
    if (prepared.size() >= field_count_max) {
      ++overflow;
      continue;
    }
    prepared[bounded_key] = std::move(retained);
  }
  return {std::move(prepared), overflow};
}

} // namespace avui::observability
