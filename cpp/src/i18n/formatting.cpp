// Injected localization services — see formatting.hpp.
#include <avui/i18n/formatting.hpp>

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <string>

#include <avui/i18n/catalog.hpp>

namespace avui::i18n {
namespace {

// Deterministic ASCII decimal rendering of one double: integral values under
// 1e15 as plain digits, otherwise six correctly-rounded decimals with
// trailing zeros (and a trailing '.') trimmed; "nan"/"inf"/"-inf" for
// non-finite values; "-0" normalized to "0". The identical rules are
// implemented in python/avui/i18n/services.py.
std::string ascii_number(double value) {
  if (std::isnan(value)) {
    return "nan";
  }
  if (std::isinf(value)) {
    return value > 0 ? "inf" : "-inf";
  }
  if (value == std::floor(value) && std::fabs(value) < 1e15) {
    return std::to_string(static_cast<long long>(value));
  }
  char buffer[512];
  std::snprintf(buffer, sizeof(buffer), "%.6f", value);
  std::string out(buffer);
  if (out.find('.') != std::string::npos) {
    out.erase(out.find_last_not_of('0') + 1);
    if (out.back() == '.') {
      out.pop_back();
    }
  }
  if (out == "-0") {
    return "0";
  }
  return out;
}

// Days since 1970-01-01 → proleptic-Gregorian civil date (Hinnant).
void civil_from_days(std::int64_t days, int *year, int *month, int *day) {
  std::int64_t z = days + 719468;
  const std::int64_t era = (z >= 0 ? z : z - 146096) / 146097;
  const std::int64_t doe = z - era * 146097;
  const std::int64_t yoe =
      (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
  const std::int64_t y = yoe + era * 400;
  const std::int64_t doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
  const std::int64_t mp = (5 * doy + 2) / 153;
  const std::int64_t d = doy - (153 * mp + 2) / 5 + 1;
  const std::int64_t m = mp < 10 ? mp + 3 : mp - 9;
  *year = static_cast<int>(y + (m <= 2 ? 1 : 0));
  *month = static_cast<int>(m);
  *day = static_cast<int>(d);
}

std::int64_t floor_div(std::int64_t a, std::int64_t b) {
  const std::int64_t quotient = a / b;
  return (a % b != 0 && ((a < 0) != (b < 0))) ? quotient - 1 : quotient;
}

} // namespace

std::string_view plural_category_name(PluralCategory category) {
  switch (category) {
  case PluralCategory::zero:
    return "zero";
  case PluralCategory::one:
    return "one";
  case PluralCategory::two:
    return "two";
  case PluralCategory::few:
    return "few";
  case PluralCategory::many:
    return "many";
  case PluralCategory::other:
    return "other";
  }
  return "other";
}

PluralCategory plural_category_from_name(std::string_view name) {
  if (name == "zero") {
    return PluralCategory::zero;
  }
  if (name == "one") {
    return PluralCategory::one;
  }
  if (name == "two") {
    return PluralCategory::two;
  }
  if (name == "few") {
    return PluralCategory::few;
  }
  if (name == "many") {
    return PluralCategory::many;
  }
  if (name == "other") {
    return PluralCategory::other;
  }
  throw I18nError("unknown plural category '" + std::string(name) + "'");
}

std::string AsciiLocalization::format_number(double value,
                                             const Locale &locale) const {
  (void)locale;
  return ascii_number(value);
}

std::string AsciiLocalization::format_date(std::int64_t epoch_seconds,
                                           const Locale &locale) const {
  (void)locale;
  int year = 0;
  int month = 0;
  int day = 0;
  civil_from_days(floor_div(epoch_seconds, 86400), &year, &month, &day);
  char buffer[32];
  std::snprintf(buffer, sizeof(buffer), "%04d-%02d-%02d", year, month, day);
  return buffer;
}

std::string AsciiLocalization::format_time(std::int64_t epoch_seconds,
                                           const Locale &locale) const {
  (void)locale;
  const std::int64_t second_of_day =
      epoch_seconds - floor_div(epoch_seconds, 86400) * 86400;
  char buffer[32];
  std::snprintf(buffer, sizeof(buffer), "%02d:%02d:%02d",
                static_cast<int>(second_of_day / 3600),
                static_cast<int>((second_of_day % 3600) / 60),
                static_cast<int>(second_of_day % 60));
  return buffer;
}

std::string AsciiLocalization::format_duration(double seconds,
                                               const Locale &locale) const {
  (void)locale;
  if (!std::isfinite(seconds) || seconds < 0) {
    return "0s";
  }
  // Millisecond decomposition, clamped to the representable bound.
  double bounded = std::min(seconds, 9.2e15);
  auto milliseconds =
      static_cast<std::int64_t>(std::floor(bounded * 1000.0 + 0.5));
  const std::int64_t hours = milliseconds / 3'600'000;
  milliseconds %= 3'600'000;
  const std::int64_t minutes = milliseconds / 60'000;
  milliseconds %= 60'000;
  std::string out;
  if (hours > 0) {
    out += std::to_string(hours);
    out += "h";
  }
  if (minutes > 0 || hours > 0) {
    if (!out.empty()) {
      out += " ";
    }
    out += std::to_string(minutes);
    out += "m";
  }
  if (!out.empty()) {
    out += " ";
  }
  out += ascii_number(static_cast<double>(milliseconds) / 1000.0);
  out += "s";
  return out;
}

PluralCategory AsciiLocalization::select_plural(double value,
                                                const Locale &locale) const {
  (void)locale;
  if (std::isfinite(value) && value == 1.0) {
    return PluralCategory::one;
  }
  return PluralCategory::other;
}

} // namespace avui::i18n
