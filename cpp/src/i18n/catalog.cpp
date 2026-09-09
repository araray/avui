// Message catalog — see catalog.hpp.
#include <avui/i18n/catalog.hpp>

#include <algorithm>
#include <utility>

#include <avui/i18n/formatting.hpp>
#include <avui/i18n/locale.hpp>
#include <avui/text/utf8.hpp>

namespace avui::i18n {
namespace {

constexpr std::size_t kMaxTextBytes = 4096;
constexpr std::size_t kMaxCommentBytes = 1024;
constexpr std::size_t kMaxPlaceholders = 32;
constexpr std::size_t kMaxMessages = 4096;

bool is_lower_ident_start(char c) { return c >= 'a' && c <= 'z'; }
bool is_lower_ident_char(char c) {
  return is_lower_ident_start(c) || (c >= '0' && c <= '9') || c == '_';
}

// Stable language-neutral message IDs: dotted lowercase domains with at
// least two segments, each matching [a-z][a-z0-9_]*.
bool is_message_id(std::string_view id) {
  const std::size_t first_dot = id.find('.');
  if (first_dot == std::string_view::npos || first_dot == 0 ||
      first_dot + 1 == id.size()) {
    return false;
  }
  std::size_t start = 0;
  for (std::size_t end = 0; end <= id.size(); ++end) {
    if (end != id.size() && id[end] != '.') {
      continue;
    }
    const std::string_view segment = id.substr(start, end - start);
    if (segment.empty() || !is_lower_ident_start(segment[0])) {
      return false;
    }
    for (const char c : segment.substr(1)) {
      if (!is_lower_ident_char(c)) {
        return false;
      }
    }
    start = end + 1;
  }
  return true;
}

// Semver: major.minor.patch with an optional pre-release/build suffix.
bool is_semver(std::string_view version) {
  std::size_t core_end = version.find_first_of("-+");
  if (core_end == std::string_view::npos) {
    core_end = version.size();
  }
  int components = 0;
  bool digits_in_component = false;
  for (std::size_t i = 0; i <= core_end; ++i) {
    if (i != core_end && version[i] != '.') {
      if (version[i] < '0' || version[i] > '9') {
        return false;
      }
      digits_in_component = true;
      continue;
    }
    if (!digits_in_component) {
      return false;
    }
    ++components;
    digits_in_component = false;
  }
  if (components != 3) {
    return false;
  }
  for (std::size_t i = core_end + 1; i < version.size(); ++i) {
    const char c = version[i];
    const bool allowed = (c >= '0' && c <= '9') || (c >= 'A' && c <= 'Z') ||
                         (c >= 'a' && c <= 'z') || c == '-' || c == '.' ||
                         c == '+';
    if (!allowed) {
      return false;
    }
  }
  return true;
}

bool is_valid_text(std::string_view text, std::size_t maximum,
                   std::string_view field) {
  if (text.size() > maximum) {
    throw I18nError(std::string(field) + " exceeds the " +
                    std::to_string(maximum) + "-byte bound");
  }
  if (text.find('\0') != std::string_view::npos) {
    throw I18nError(std::string(field) + " must not contain NUL");
  }
  if (!text::is_valid_utf8(text)) {
    throw I18nError(std::string(field) + " is not well-formed UTF-8");
  }
  return true;
}

const nlohmann::json &member(const nlohmann::json &document,
                             std::string_view key) {
  const auto it = document.find(key);
  if (it == document.end()) {
    throw I18nError("catalog is missing the '" + std::string(key) + "' member");
  }
  return *it;
}

std::string require_string(const nlohmann::json &document, std::string_view key,
                           std::string_view what) {
  const nlohmann::json &value = member(document, key);
  if (!value.is_string()) {
    throw I18nError("catalog '" + std::string(key) + "' must be a string (" +
                    std::string(what) + ")");
  }
  return value.get<std::string>();
}

void validate_message_body(const nlohmann::json &body, std::string_view id) {
  if (!body.is_object()) {
    throw I18nError("message '" + std::string(id) + "' must be an object");
  }
  bool has_text = false;
  bool has_plural = false;
  for (auto it = body.begin(); it != body.end(); ++it) {
    if (it.key() == "text") {
      has_text = true;
    } else if (it.key() == "plural") {
      has_plural = true;
    } else if (it.key() != "comment") {
      throw I18nError("message '" + std::string(id) + "' has unknown member '" +
                      it.key() + "'");
    }
  }
  if (has_text == has_plural) {
    throw I18nError("message '" + std::string(id) +
                    "' must carry exactly one of 'text' or 'plural'");
  }
  if (body.contains("comment")) {
    const nlohmann::json &comment = body.at("comment");
    if (!comment.is_string()) {
      throw I18nError("message '" + std::string(id) +
                      "' comment must be a string");
    }
    is_valid_text(comment.get<std::string>(), kMaxCommentBytes,
                  "message '" + std::string(id) + "' comment");
  }
  if (has_text) {
    const nlohmann::json &text = body.at("text");
    if (!text.is_string()) {
      throw I18nError("message '" + std::string(id) +
                      "' text must be a string");
    }
    const std::string value = text.get<std::string>();
    is_valid_text(value, kMaxTextBytes, "message '" + std::string(id) + "'");
    const std::vector<Placeholder> placeholders = parse_placeholders(value);
    if (placeholders.size() > kMaxPlaceholders) {
      throw I18nError("message '" + std::string(id) + "' exceeds the " +
                      std::to_string(kMaxPlaceholders) + "-placeholder bound");
    }
    return;
  }
  const nlohmann::json &forms = body.at("plural");
  if (!forms.is_object() || forms.empty()) {
    throw I18nError("message '" + std::string(id) +
                    "' plural family must be a non-empty object");
  }
  bool has_other = false;
  for (auto it = forms.begin(); it != forms.end(); ++it) {
    if (plural_category_from_name(it.key()) == PluralCategory::other) {
      has_other = true;
    }
    if (!it.value().is_string()) {
      throw I18nError("message '" + std::string(id) + "' form '" + it.key() +
                      "' must be a string");
    }
    const std::string value = it.value().get<std::string>();
    is_valid_text(value, kMaxTextBytes,
                  "message '" + std::string(id) + "' form '" + it.key() + "'");
    const std::vector<Placeholder> form_signature = parse_placeholders(value);
    if (form_signature.size() > kMaxPlaceholders) {
      throw I18nError("message '" + std::string(id) + "' exceeds the " +
                      std::to_string(kMaxPlaceholders) + "-placeholder bound");
    }
  }
  if (!has_other) {
    throw I18nError("message '" + std::string(id) +
                    "' plural family lacks the required 'other' form");
  }
}

Message parse_message(const nlohmann::json &body, std::string_view id) {
  validate_message_body(body, id);
  Message message;
  if (body.contains("text")) {
    message.text = body.at("text").get<std::string>();
  } else {
    message.plural = true;
    for (auto it = body.at("plural").begin(); it != body.at("plural").end();
         ++it) {
      message.plural_forms.emplace(it.key(), it.value().get<std::string>());
    }
  }
  if (body.contains("comment")) {
    message.comment = body.at("comment").get<std::string>();
  }
  return message;
}

} // namespace

namespace detail {

std::vector<TextSegment> parse_segments(std::string_view text) {
  if (text.find('\0') != std::string_view::npos) {
    throw I18nError("message text must not contain NUL");
  }
  std::vector<TextSegment> segments;
  std::string literal;
  std::vector<std::string> seen_names;
  std::size_t placeholder_count = 0;
  auto flush = [&]() {
    if (!literal.empty()) {
      TextSegment segment;
      segment.content = std::move(literal);
      literal.clear();
      segments.push_back(std::move(segment));
    }
  };
  std::size_t i = 0;
  while (i < text.size()) {
    const char c = text[i];
    if (c == '{') {
      if (i + 1 < text.size() && text[i + 1] == '{') {
        literal.push_back('{');
        i += 2;
        continue;
      }
      const std::size_t close = text.find('}', i + 1);
      if (close == std::string_view::npos) {
        throw I18nError("message text has an unbalanced '{'");
      }
      const std::string inner(text.substr(i + 1, close - i - 1));
      const std::size_t colon = inner.find(':');
      if (colon == std::string::npos || colon == 0 ||
          colon + 1 == inner.size() ||
          inner.find(':', colon + 1) != std::string::npos) {
        throw I18nError("placeholder '{" + inner +
                        "}' is malformed; expected {name:type} with a typed "
                        "placeholder");
      }
      const std::string name = inner.substr(0, colon);
      const std::string type_name = inner.substr(colon + 1);
      if (!is_lower_ident_start(name[0])) {
        throw I18nError("placeholder name \"" + name +
                        "\" must match [a-z][a-z0-9_]*");
      }
      for (const char ch : name.substr(1)) {
        if (!is_lower_ident_char(ch)) {
          throw I18nError("placeholder name \"" + name +
                          "\" must match [a-z][a-z0-9_]*");
        }
      }
      if (std::find(seen_names.begin(), seen_names.end(), name) !=
          seen_names.end()) {
        throw I18nError("placeholder \"" + name + "\" appears more than once");
      }
      seen_names.push_back(name);
      flush();
      TextSegment segment;
      segment.is_placeholder = true;
      segment.content = name;
      segment.type_name = type_name;
      segments.push_back(std::move(segment));
      ++placeholder_count;
      i = close + 1;
      continue;
    }
    if (c == '}') {
      if (i + 1 < text.size() && text[i + 1] == '}') {
        literal.push_back('}');
        i += 2;
        continue;
      }
      throw I18nError("message text has a stray '}'; escape it as '}}'");
    }
    literal.push_back(c);
    ++i;
  }
  if (placeholder_count > 32) {
    throw I18nError("message text exceeds the 32-placeholder bound");
  }
  flush();
  return segments;
}

} // namespace detail

std::string_view placeholder_type_name(PlaceholderType type) {
  switch (type) {
  case PlaceholderType::text:
    return "text";
  case PlaceholderType::number:
    return "number";
  case PlaceholderType::date:
    return "date";
  case PlaceholderType::time:
    return "time";
  case PlaceholderType::duration:
    return "duration";
  }
  return "text";
}

PlaceholderType placeholder_type_from_name(std::string_view name) {
  if (name == "text") {
    return PlaceholderType::text;
  }
  if (name == "number") {
    return PlaceholderType::number;
  }
  if (name == "date") {
    return PlaceholderType::date;
  }
  if (name == "time") {
    return PlaceholderType::time;
  }
  if (name == "duration") {
    return PlaceholderType::duration;
  }
  throw I18nError("unknown placeholder type '" + std::string(name) + "'");
}

std::vector<Placeholder> Message::placeholders() const {
  // Validation guarantees every plural form shares one signature, so the
  // first form (deterministic map order) describes them all.
  if (plural) {
    return parse_placeholders(plural_forms.begin()->second);
  }
  return parse_placeholders(text);
}

std::vector<Placeholder> parse_placeholders(std::string_view text) {
  std::vector<Placeholder> placeholders;
  for (const detail::TextSegment &segment : detail::parse_segments(text)) {
    if (segment.is_placeholder) {
      placeholders.push_back(
          {segment.content, placeholder_type_from_name(segment.type_name)});
    }
  }
  return placeholders;
}

Catalog Catalog::from_json(const nlohmann::json &document) {
  if (!document.is_object()) {
    throw I18nError("catalog document must be a JSON object");
  }
  for (auto it = document.begin(); it != document.end(); ++it) {
    const bool known = it.key() == "schema" || it.key() == "catalog_id" ||
                       it.key() == "language" || it.key() == "version" ||
                       it.key() == "fallback" || it.key() == "messages" ||
                       it.key() == "comment";
    if (!known) {
      throw I18nError("catalog has unknown member '" + it.key() + "'");
    }
  }
  const std::string schema = require_string(document, "schema",
                                            "must be "
                                            "\"avui.catalog/v1\"");
  if (schema != "avui.catalog/v1") {
    throw I18nError("catalog schema must be \"avui.catalog/v1\", got \"" +
                    schema + "\"");
  }

  Catalog catalog;
  catalog.catalog_id_ =
      require_string(document, "catalog_id", "dotted identity");
  if (!is_message_id(catalog.catalog_id_) ||
      catalog.catalog_id_.find('_') != std::string::npos) {
    throw I18nError("catalog_id \"" + catalog.catalog_id_ +
                    "\" is not a dotted lowercase catalog identity");
  }

  const std::string language =
      require_string(document, "language", "language tag");
  catalog.language_ = Locale::parse(language).to_tag();

  catalog.version_ = require_string(document, "version", "semver");
  if (!is_semver(catalog.version_)) {
    throw I18nError("catalog version \"" + catalog.version_ +
                    "\" is not semantic versioning");
  }

  if (document.contains("fallback")) {
    const nlohmann::json &fallback = document.at("fallback");
    if (!fallback.is_array()) {
      throw I18nError("catalog fallback must be an array of language tags");
    }
    for (const nlohmann::json &tag : fallback) {
      if (!tag.is_string()) {
        throw I18nError("catalog fallback entries must be strings");
      }
      const std::string canonical =
          Locale::parse(tag.get<std::string>()).to_tag();
      if (std::find(catalog.fallback_.begin(), catalog.fallback_.end(),
                    canonical) != catalog.fallback_.end()) {
        throw I18nError("catalog fallback chain repeats \"" + canonical + "\"");
      }
      catalog.fallback_.push_back(canonical);
    }
  }

  const nlohmann::json &messages = member(document, "messages");
  if (!messages.is_object()) {
    throw I18nError("catalog messages must be an object");
  }
  if (messages.empty()) {
    throw I18nError("catalog must declare at least one message");
  }
  if (messages.size() > kMaxMessages) {
    throw I18nError("catalog exceeds the " + std::to_string(kMaxMessages) +
                    "-message bound");
  }
  for (auto it = messages.begin(); it != messages.end(); ++it) {
    if (!is_message_id(it.key())) {
      throw I18nError("message id \"" + it.key() +
                      "\" is not a stable language-neutral message ID");
    }
    catalog.messages_.emplace(it.key(), parse_message(it.value(), it.key()));
  }
  return catalog;
}

Catalog Catalog::from_json_text(std::string_view json_text) {
  nlohmann::json document;
  try {
    document = nlohmann::json::parse(json_text);
  } catch (const nlohmann::json::parse_error &error) {
    throw I18nError(std::string("catalog is not valid JSON: ") + error.what());
  }
  return from_json(document);
}

const Message *Catalog::find(std::string_view message_id) const {
  const auto it = messages_.find(std::string(message_id));
  return it == messages_.end() ? nullptr : &it->second;
}

CatalogChain::CatalogChain(std::vector<Catalog> catalogs)
    : catalogs_(std::move(catalogs)) {}

const Message *CatalogChain::find(std::string_view message_id,
                                  std::string *origin_language) const {
  for (const Catalog &catalog : catalogs_) {
    const Message *message = catalog.find(message_id);
    if (message != nullptr) {
      if (origin_language != nullptr) {
        *origin_language = catalog.language();
      }
      return message;
    }
  }
  return nullptr;
}

} // namespace avui::i18n
