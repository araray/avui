// Bounded, diagnosable message formatting (AVUI-I18N-001/002/004).
//
// The `Formatter` resolves a message ID through a `CatalogChain`, selects the
// text (plural categories through the injected service), and substitutes the
// caller's typed named arguments. Formatting is total and safe: a missing
// message, a missing argument, a type mismatch, an extra argument, or an
// invalid value never aborts or truncates silently — each produces a visible,
// bounded output plus an explicit `FormatDiagnostic` for the structured error
// channel. Output is bounded by `FormatOptions::max_output_bytes` with an
// ASCII "..." overflow marker (AVUI-I18N-004 keeps degradation ASCII-safe).
//
// Parity contract with python/avui/i18n/format.py: identical diagnostic kinds,
// identical renderings, identical bounds.
#pragma once

#include <cstdint>
#include <map>
#include <string>
#include <string_view>
#include <vector>

#include <avui/i18n/catalog.hpp>
#include <avui/i18n/formatting.hpp>
#include <avui/i18n/locale.hpp>

namespace avui::i18n {

// Closed set of format diagnostics. Every kind is visible in the rendered
// text (missing messages and arguments appear as bounded `{...}` sentinels)
// and in the diagnostics list.
struct FormatDiagnostic {
  enum class Kind {
    missing_message,  // no catalog in the chain has the message ID
    missing_category, // plural family lacks the selected category and "other"
    missing_argument, // placeholder has no argument
    type_mismatch, // argument type differs from the declared placeholder type
    invalid_argument, // argument is out of the closed value domain (NUL,
                      // ill-formed Unicode, non-finite number, negative
                      // duration)
    extra_argument,   // argument no placeholder references
    overflow          // output exceeded max_output_bytes
  };

  Kind kind;
  std::string placeholder; // offending placeholder/argument name ("" when N/A)
  std::string detail;      // bounded human-readable detail

  friend bool operator==(const FormatDiagnostic &a, const FormatDiagnostic &b) {
    return a.kind == b.kind && a.placeholder == b.placeholder &&
           a.detail == b.detail;
  }
  friend bool operator!=(const FormatDiagnostic &a, const FormatDiagnostic &b) {
    return !(a == b);
  }
};

std::string_view format_diagnostic_kind_name(FormatDiagnostic::Kind kind);

// One typed named argument. Construct through the typed factories so the
// argument type cannot drift from its payload.
struct Argument {
  enum class Type { text, number, date, time, duration };

  Type type = Type::text;
  std::string text_value;
  double number_value = 0.0;
  std::int64_t epoch_value = 0;

  static Argument text(std::string value);
  static Argument number(double value);
  static Argument date(std::int64_t epoch_seconds);
  static Argument time(std::int64_t epoch_seconds);
  static Argument duration(double seconds);
};

using MessageArguments = std::map<std::string, Argument>;

struct FormatResult {
  std::string text;
  std::vector<FormatDiagnostic> diagnostics;

  bool ok() const { return diagnostics.empty(); }

  friend bool operator==(const FormatResult &a, const FormatResult &b) {
    return a.text == b.text && a.diagnostics == b.diagnostics;
  }
  friend bool operator!=(const FormatResult &a, const FormatResult &b) {
    return !(a == b);
  }
};

struct FormatOptions {
  // Rendered messages are bounded; the marker "..." is appended on overflow.
  std::size_t max_output_bytes = 4096;
};

class Formatter {
public:
  // `chain` and `service` must outlive the formatter. The locale is injected,
  // never read from ambient process state.
  Formatter(const CatalogChain &chain, const LocalizationService &service,
            Locale locale, FormatOptions options = {});

  // Formats the simple (non-plural) message `message_id`. Plural messages
  // report a `missing_category` diagnostic directing callers to
  // `format_plural`.
  FormatResult format(std::string_view message_id,
                      const MessageArguments &args = {}) const;

  // Formats the plural message `message_id` for `count`; `args` must carry
  // every placeholder the selected text uses (typically including the count
  // itself under its catalog name). Simple messages report a `type_mismatch`
  // diagnostic.
  FormatResult format_plural(std::string_view message_id, double count,
                             const MessageArguments &args = {}) const;

  const Locale &locale() const { return locale_; }

private:
  FormatResult render(std::string_view message_id, bool plural_request,
                      double count, const MessageArguments &args) const;

  const CatalogChain &chain_;
  const LocalizationService &service_;
  Locale locale_;
  FormatOptions options_;
};

} // namespace avui::i18n
