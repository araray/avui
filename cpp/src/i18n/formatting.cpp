// Injected localization services — see formatting.hpp.
#include <avui/i18n/formatting.hpp>

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <string>

#include <avui/i18n/catalog.hpp>
#include <avui/text/grapheme.hpp>
#include <avui/text/utf8.hpp>

#include "../text/ucd.hpp"

namespace avui::i18n {
namespace {

// Deterministic ASCII decimal rendering of one double — the public
// avui::i18n::ascii_number below (declared in formatting.hpp).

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

namespace {

// The bounded fold table: every printable Latin-1 Supplement code point
// (U+00A0..U+00FF) except U+00AD soft hyphen (a format control, dropped
// by the zero-width rule) plus common punctuation — the General
// Punctuation core (dashes, quotes, ellipsis, bullets, daggers), primes,
// single guillemets, and the CJK comma/period/space. Sorted by code point;
// the identical table is spelled out in python/avui/i18n/services.py.
struct FoldEntry {
  char32_t cp;
  const char *replacement;
};

constexpr FoldEntry kFoldTable[] = {
    {0x00A0, " "},   {0x00A1, "!"},   {0x00A2, "c"},
    {0x00A3, "GBP"}, {0x00A4, "$"},   {0x00A5, "YEN"},
    {0x00A6, "|"},   {0x00A7, "SS"},  {0x00A8, "\""},
    {0x00A9, "(c)"}, {0x00AA, "a"},  {0x00AB, "\""},
    {0x00AC, "-"},   {0x00AE, "(R)"}, {0x00AF, "-"},
    {0x00B0, "deg"}, {0x00B1, "+/-"}, {0x00B2, "2"},
    {0x00B3, "3"},   {0x00B4, "'"},   {0x00B5, "u"},
    {0x00B6, "p"},   {0x00B7, "."},   {0x00B8, ","},
    {0x00B9, "1"},   {0x00BA, "o"},  {0x00BB, "\""},
    {0x00BC, "1/4"}, {0x00BD, "1/2"}, {0x00BE, "3/4"},
    {0x00BF, "?"},
    {0x00C0, "A"},  {0x00C1, "A"},  {0x00C2, "A"},  {0x00C3, "A"},
    {0x00C4, "A"},  {0x00C5, "A"},  {0x00C6, "AE"}, {0x00C7, "C"},
    {0x00C8, "E"},  {0x00C9, "E"},  {0x00CA, "E"},  {0x00CB, "E"},
    {0x00CC, "I"},  {0x00CD, "I"},  {0x00CE, "I"},  {0x00CF, "I"},
    {0x00D0, "D"},  {0x00D1, "N"},  {0x00D2, "O"},  {0x00D3, "O"},
    {0x00D4, "O"},  {0x00D5, "O"},  {0x00D6, "O"},  {0x00D7, "x"},
    {0x00D8, "O"},  {0x00D9, "U"},  {0x00DA, "U"},  {0x00DB, "U"},
    {0x00DC, "U"},  {0x00DD, "Y"},  {0x00DE, "TH"}, {0x00DF, "ss"},
    {0x00E0, "a"},  {0x00E1, "a"},  {0x00E2, "a"},  {0x00E3, "a"},
    {0x00E4, "a"},  {0x00E5, "a"},  {0x00E6, "ae"}, {0x00E7, "c"},
    {0x00E8, "e"},  {0x00E9, "e"},  {0x00EA, "e"},  {0x00EB, "e"},
    {0x00EC, "i"},  {0x00ED, "i"},  {0x00EE, "i"},  {0x00EF, "i"},
    {0x00F0, "d"},  {0x00F1, "n"},  {0x00F2, "o"},  {0x00F3, "o"},
    {0x00F4, "o"},  {0x00F5, "o"},  {0x00F6, "o"},  {0x00F7, "/"},
    {0x00F8, "o"},  {0x00F9, "u"},  {0x00FA, "u"},  {0x00FB, "u"},
    {0x00FC, "u"},  {0x00FD, "y"},  {0x00FE, "th"}, {0x00FF, "y"},
    {0x2010, "-"},  {0x2011, "-"},  {0x2012, "-"},  {0x2013, "-"},
    {0x2014, "-"},  {0x2015, "-"},  {0x2016, "||"}, {0x2017, "_"},
    {0x2018, "'"},  {0x2019, "'"},  {0x201A, ","},  {0x201B, "'"},
    {0x201C, "\""}, {0x201D, "\""}, {0x201E, "\""}, {0x201F, "\""},
    {0x2020, "+"},  {0x2021, "++"}, {0x2022, "*"},  {0x2023, ">"},
    {0x2024, "."},  {0x2025, ".."}, {0x2026, "..."}, {0x2027, "."},
    {0x2032, "'"},  {0x2033, "''"}, {0x2034, "'''"},
    {0x2039, "<"},  {0x203A, ">"},
    {0x3000, " "},  {0x3001, ","},  {0x3002, "."},
};

const char *fold_lookup(char32_t cp) {
  const auto *end = kFoldTable + sizeof(kFoldTable) / sizeof(kFoldTable[0]);
  const auto *it = std::lower_bound(
      kFoldTable, end, cp,
      [](const FoldEntry &entry, char32_t value) { return entry.cp < value; });
  if (it != end && it->cp == cp) {
    return it->replacement;
  }
  return nullptr;
}

} // namespace

std::string ascii_fold(std::string_view utf8) {
  std::string out;
  for (const text::GraphemeCluster &cluster : text::grapheme_clusters(utf8)) {
    const std::string_view bytes =
        utf8.substr(cluster.byte_offset, cluster.byte_length);
    bool all_ascii = true;
    for (std::size_t i = 0; i < bytes.size();) {
      const text::DecodeResult decoded = text::decode_one(bytes, i);
      if (decoded.status != text::DecodeStatus::Ok || decoded.code_point >= 0x80) {
        all_ascii = false;
        break;
      }
      i += decoded.length;
    }
    if (all_ascii) {
      out.append(bytes.data(), bytes.size());
      continue;
    }
    // Non-ASCII cluster: fold per code point. A code point without an
    // approximation collapses the whole cluster to one '?'; a cluster
    // whose code points all fold away contributes nothing (the renderer
    // skips its width-0 clusters too).
    const std::size_t before = out.size();
    for (std::size_t i = 0; i < bytes.size();) {
      const text::DecodeResult decoded = text::decode_one(bytes, i);
      const char32_t cp = decoded.status == text::DecodeStatus::Ok
                              ? decoded.code_point
                              : text::kReplacementChar;
      i += decoded.status == text::DecodeStatus::Ok
                ? decoded.length
                : (decoded.status == text::DecodeStatus::Invalid
                       ? decoded.length
                       : 1);
      if (cp < 0x80) {
        text::encode_one(cp, out);
      } else if (const char *replacement = fold_lookup(cp)) {
        out += replacement;
      } else if (text::ucd::is_zero_width(cp) || text::ucd::is_control(cp)) {
        // Zero-width attach (Mn/Me/Cf) or a control: folds away.
      } else {
        out.resize(before);
        out += '?';
        break;
      }
    }
  }
  return out;
}

} // namespace avui::i18n
