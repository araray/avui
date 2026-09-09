// Locale model for the AVUI localization foundation (AVUI-I18N-003/004).
//
// A `Locale` is an inert value carried to the injected formatting services —
// the core never reads the process locale, never mutates it, and never links
// a locale library (AVUI-I18N-003). `Locale::from_environment()` performs a
// read-only inspection of `LC_ALL`/`LC_MESSAGES`/`LANG` for hosts that want
// to seed the injected locale: `C`/`POSIX` locales and non-UTF-8 codesets
// select the ASCII-degraded C locale (AVUI-I18N-004) and never change the
// environment or the process locale.
//
// Parity contract with python/avui/i18n/locale.py: identical tag grammar,
// identical canonicalization, identical environment mapping.
#pragma once

#include <string>
#include <string_view>

namespace avui::i18n {

class Locale {
public:
  // The framework default: English, unspecified region.
  Locale();

  // Parses a BCP 47-lite tag (`en`, `en-US`, `en-Latn-US`, `C`, `POSIX`,
  // optionally `lang(...).CODESET` with '_' or '-' separators). The codeset
  // subtag only decides the ASCII-degraded flag; the canonical tag never
  // carries it. Throws `I18nError` for malformed tags.
  static Locale parse(std::string_view tag);

  // The ASCII-degraded C locale (language "c"): `LC_ALL=C` behavior with
  // ASCII-safe formatting and fallback messages (AVUI-I18N-004).
  static Locale c();

  // Read-only inspection of the environment (LC_ALL, then LC_MESSAGES, then
  // LANG; empty or unset falls back to English; `C`/`POSIX` and non-UTF-8
  // codesets degrade to the C locale). Never mutates the environment or the
  // process locale.
  static Locale from_environment();

  const std::string &language() const { return language_; }
  const std::string &script() const { return script_; }
  const std::string &region() const { return region_; }

  // True for the C locale and for locales whose codeset is not UTF-8: such
  // locales must receive ASCII-safe messages (AVUI-I18N-004).
  bool is_ascii_degraded() const { return ascii_degraded_; }

  // Canonical tag (`-`-joined language[-script][-region]; "c" for the C
  // locale); codesets are never rendered.
  std::string to_tag() const;

  friend bool operator==(const Locale &a, const Locale &b) {
    return a.language_ == b.language_ && a.script_ == b.script_ &&
           a.region_ == b.region_ && a.ascii_degraded_ == b.ascii_degraded_;
  }
  friend bool operator!=(const Locale &a, const Locale &b) { return !(a == b); }

private:
  // Canonicalizes one language-tag body (no codeset); defined in locale.cpp.
  static Locale parse_body(std::string_view body, bool ascii_degraded);

  std::string language_;
  std::string script_;
  std::string region_;
  bool ascii_degraded_ = false;
};

} // namespace avui::i18n
