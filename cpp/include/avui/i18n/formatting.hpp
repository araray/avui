// Injected localization services (AVUI-I18N-003).
//
// Pluralization and locale-aware number/date/time/duration formatting
// integrate through an optional injected `LocalizationService`; the core
// never requires a locale library. The default realization,
// `AsciiLocalization`, is locale-independent and ASCII-safe: it is what runs
// under `LC_ALL=C` and non-UTF-8 locales (AVUI-I18N-004) and it is the
// deterministic baseline the C++ and Python realizations must reproduce
// byte-for-byte (parity cases: tests/i18n/parity_cases.json).
//
// All formatting here is deterministic pure computation (UTC calendar
// arithmetic, fixed decimal rules); no ambient state, no process-locale
// mutation, thread-safe.
#pragma once

#include <cstdint>
#include <string>
#include <string_view>

#include <avui/i18n/locale.hpp>

namespace avui::i18n {

// CLDR plural categories used by catalog plural families.
enum class PluralCategory { zero, one, two, few, many, other };

std::string_view plural_category_name(PluralCategory category);

// Parses a spelled plural category; throws `I18nError` for unknown names.
PluralCategory plural_category_from_name(std::string_view name);

// The optional injected service seam. Hosts with a real locale library
// override this; the core only ever depends on this interface.
class LocalizationService {
public:
  virtual ~LocalizationService() = default;

  virtual std::string format_number(double value,
                                    const Locale &locale) const = 0;
  virtual std::string format_date(std::int64_t epoch_seconds,
                                  const Locale &locale) const = 0;
  virtual std::string format_time(std::int64_t epoch_seconds,
                                  const Locale &locale) const = 0;
  virtual std::string format_duration(double seconds,
                                      const Locale &locale) const = 0;
  virtual PluralCategory select_plural(double value,
                                       const Locale &locale) const = 0;
};

// Default ASCII-safe service. Formats:
//   number   — integral values under 1e15 as plain digits; otherwise six
//              rounded decimals with trailing zeros trimmed ("3.5", "0.25");
//              non-finite values render "nan"/"inf"/"-inf";
//   date     — "YYYY-MM-DD" UTC (proleptic Gregorian, negative epochs OK);
//   time     — "HH:MM:SS" UTC;
//   duration — millisecond decomposition "1h 1m 1.5s" ("0s" for zero;
//              sub-second counts render their seconds decimals);
//   plural   — English cardinal rules: exactly 1.0 → one, otherwise other.
class AsciiLocalization final : public LocalizationService {
public:
  std::string format_number(double value, const Locale &locale) const override;
  std::string format_date(std::int64_t epoch_seconds,
                          const Locale &locale) const override;
  std::string format_time(std::int64_t epoch_seconds,
                          const Locale &locale) const override;
  std::string format_duration(double seconds,
                              const Locale &locale) const override;
  PluralCategory select_plural(double value,
                               const Locale &locale) const override;
};

// Deterministic ASCII decimal rendering of one double — the
// AsciiLocalization number format, as a standalone function (the public
// mirror of `ascii_number` in python/avui/i18n/services.py).
std::string ascii_number(double value);

// Bounded plain-ASCII approximation of non-ASCII text (AVUI-I18N-004):
// the fold seam ascii-degraded locales and C-locale fallbacks need for
// message text that callers cannot retranslate. Processing is per extended
// grapheme cluster:
//   * an all-ASCII cluster passes through unchanged (this function does
//     not sanitize controls — sanitize first per AVUI-TXT-002/006);
//   * otherwise each code point of the cluster contributes its table
//     mapping (Latin-1 Supplement U+00A0..U+00FF and common
//     punctuation: dashes, curly quotes, ellipsis, bullets, guillemets,
//     primes, CJK comma/period/space — see formatting.cpp for the exact
//     bounded table), its own ASCII bytes, or nothing when it is a
//     zero-width attach (combining marks, format controls, controls — the
//     renderer's width-0 set);
//   * a code point with no approximation collapses its whole cluster to a
//     single '?' — the same loss signal non-ASCII gets on degraded
//     terminals — and a cluster whose code points all fold away folds to
//     nothing, matching the width-0 clusters the renderer skips.
// Ill-formed UTF-8 decodes with U+FFFD substitution of maximal subparts
// (each replacement is its own cluster and folds to '?'). Identical
// behavior in python/avui/i18n/services.py.
std::string ascii_fold(std::string_view utf8);

} // namespace avui::i18n
