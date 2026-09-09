// Locale model — see locale.hpp.
#include <avui/i18n/locale.hpp>

#include <algorithm>
#include <cstdlib>
#include <mutex>
#include <vector>

#include <avui/i18n/catalog.hpp>

namespace avui::i18n {
namespace {

bool is_alpha(char c) {
  return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z');
}

bool is_digit(char c) { return c >= '0' && c <= '9'; }

std::string ascii_lower(std::string_view value) {
  std::string out;
  out.reserve(value.size());
  for (const char c : value) {
    out.push_back(static_cast<char>(c >= 'A' && c <= 'Z' ? c - 'A' + 'a' : c));
  }
  return out;
}

std::string ascii_upper(std::string_view value) {
  std::string out;
  out.reserve(value.size());
  for (const char c : value) {
    out.push_back(static_cast<char>(c >= 'a' && c <= 'z' ? c - 'a' + 'A' : c));
  }
  return out;
}

std::mutex &environment_mutex() {
  static std::mutex mutex;
  return mutex;
}

} // namespace

// Canonicalize one language-tag body (no codeset): 2-8 letter language,
// optional 4-letter script, optional region (2 letters or 3 digits).
Locale Locale::parse_body(std::string_view body, bool ascii_degraded) {
  std::vector<std::string_view> parts;
  std::size_t start = 0;
  for (std::size_t i = 0; i <= body.size(); ++i) {
    if (i != body.size() && body[i] != '-' && body[i] != '_') {
      continue;
    }
    parts.push_back(body.substr(start, i - start));
    start = i + 1;
  }
  if (parts.empty() || parts.size() > 3) {
    throw I18nError("malformed locale tag \"" + std::string(body) + "\"");
  }
  Locale locale;
  const std::string language = ascii_lower(parts[0]);
  if (language.size() < 2 || language.size() > 8 ||
      !std::all_of(language.begin(), language.end(), is_alpha)) {
    throw I18nError("malformed locale language subtag in \"" +
                    std::string(body) + "\"");
  }
  locale.language_ = language;
  std::size_t index = 1;
  if (index < parts.size() && parts[index].size() == 4 &&
      std::all_of(parts[index].begin(), parts[index].end(), is_alpha)) {
    locale.script_ = ascii_upper(parts[index].substr(0, 1)) +
                     ascii_lower(parts[index].substr(1));
    ++index;
  }
  if (index < parts.size()) {
    const std::string_view region = parts[index];
    const bool alpha_region =
        region.size() == 2 &&
        std::all_of(region.begin(), region.end(), is_alpha);
    const bool digit_region =
        region.size() == 3 &&
        std::all_of(region.begin(), region.end(), is_digit);
    if (!alpha_region && !digit_region) {
      throw I18nError("malformed locale region subtag in \"" +
                      std::string(body) + "\"");
    }
    locale.region_ = alpha_region ? ascii_upper(region) : std::string(region);
    ++index;
  }
  if (index != parts.size()) {
    throw I18nError("malformed locale tag \"" + std::string(body) + "\"");
  }
  locale.ascii_degraded_ = ascii_degraded;
  return locale;
}

Locale::Locale() : language_("en") {}

Locale Locale::c() {
  Locale locale;
  locale.language_ = "c";
  locale.ascii_degraded_ = true;
  return locale;
}

Locale Locale::parse(std::string_view tag) {
  if (tag.empty() || tag.size() > 64) {
    throw I18nError("invalid locale tag \"" + std::string(tag) + "\"");
  }
  if (tag == "C" || tag == "POSIX" || tag == "c" || tag == "posix") {
    return c();
  }
  // Reject modifiers: the closed locale grammar carries no '@' variants.
  if (tag.find('@') != std::string_view::npos) {
    throw I18nError("locale modifiers are not supported: \"" +
                    std::string(tag) + "\"");
  }
  std::string_view body = tag;
  bool ascii_degraded = false;
  const std::size_t dot = body.find('.');
  if (dot != std::string_view::npos) {
    std::string normalized;
    for (const char c : body.substr(dot + 1)) {
      if (c != '-') {
        normalized.push_back(
            static_cast<char>(c >= 'A' && c <= 'Z' ? c - 'A' + 'a' : c));
      }
    }
    if (normalized != "utf8") {
      // Non-UTF-8 codeset: ASCII-degraded messages (AVUI-I18N-004).
      ascii_degraded = true;
    }
    body = body.substr(0, dot);
  }
  return parse_body(body, ascii_degraded);
}

Locale Locale::from_environment() {
  // Read-only inspection of LC_ALL / LC_MESSAGES / LANG. getenv never
  // mutates anything and this module never touches the process locale; the
  // mutex merely serializes concurrent getenv calls against each other.
  const std::lock_guard<std::mutex> lock(environment_mutex());
  const char *candidates[] = {"LC_ALL", "LC_MESSAGES", "LANG"};
  for (const char *name : candidates) {
    const char *value = std::getenv(name);
    if (value == nullptr || *value == '\0') {
      continue;
    }
    try {
      return Locale::parse(value);
    } catch (const I18nError &) {
      // An unparsable ambient locale must degrade to ASCII-safe behavior,
      // never abort the process (AVUI-I18N-004).
      return c();
    }
  }
  return Locale();
}

std::string Locale::to_tag() const {
  if (language_ == "c") {
    return "c";
  }
  std::string tag = language_;
  if (!script_.empty()) {
    tag += "-";
    tag += script_;
  }
  if (!region_.empty()) {
    tag += "-";
    tag += region_;
  }
  return tag;
}

} // namespace avui::i18n
