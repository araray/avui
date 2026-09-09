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

} // namespace avui::i18n
