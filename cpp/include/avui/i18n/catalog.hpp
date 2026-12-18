// Message catalog for the AVUI localization foundation (AVUI-I18N-001).
//
// A catalog is the unit of translation: catalog metadata (identity, language,
// version, fallback chain) plus message entries keyed by stable
// language-neutral message IDs. Every localizable string is one catalog entry
// with typed named placeholders (AVUI-I18N-002) — messages are never assembled
// by word-order-dependent concatenation. The document grammar is the shared
// `avui.catalog/v1` schema (schemas/avui.catalog.v1.schema.json); loading is
// fail-closed, so a malformed catalog is a construction error, never a
// best-effort read.
//
// Parity contract with python/avui/i18n/catalog.py: identical document
// grammar, identical validation order, identical error conditions, and the
// same canonical English catalog (resources/i18n/avui.catalog.en.v1.json).
//
// Backend-neutral: no terminal I/O, no stdout/stderr, no ambient state, and
// no process-locale mutation (AVUI-I18N-004); catalogs are immutable after
// load and safe to share across threads.
#pragma once

#include <avui/core/error.hpp>
#include <avui/text/sanitize.hpp>
#include <cstddef>
#include <cstdint>
#include <map>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

namespace avui::i18n {

// Domain error for closed-grammar violations of the localization surface:
// malformed catalogs, invalid message IDs, invalid locale tags, and invalid
// placeholder grammar.
class I18nError : public Error {
public:
  explicit I18nError(const std::string &message)
      : Error(text::sanitize("avui::i18n: " + message), [&] {
          Error::Options options;
          options.code = "i18n.grammar";
          options.category = ErrorCategory::Config;
          options.retry_safe = true;
          options.remediation = "Correct the named argument and retry the operation.";
          return options;
      }()) {}
};

// Typed placeholder kinds. `text` carries display text; `number` a numeric
// quantity; `date`/`time` epoch seconds (UTC); `duration` non-negative
// seconds. The kind selects the injected formatting service, never a local
// ad-hoc conversion.
enum class PlaceholderType { text, number, date, time, duration };

// Spelled name of `type` ("text" | "number" | "date" | "time" | "duration").
std::string_view placeholder_type_name(PlaceholderType type);

// Parses a spelled placeholder type; throws `I18nError` for unknown names.
PlaceholderType placeholder_type_from_name(std::string_view name);

struct Placeholder {
  std::string name;
  PlaceholderType type;

  friend bool operator==(const Placeholder &a, const Placeholder &b) {
    return a.name == b.name && a.type == b.type;
  }
  friend bool operator!=(const Placeholder &a, const Placeholder &b) {
    return !(a == b);
  }
};

// Message text grammar. The segment parser is shared by catalog validation
// and bounded formatting so both realizations fail on exactly the same
// inputs; it lives in an explicitly internal namespace.
namespace detail {

struct TextSegment {
  bool is_placeholder = false;
  std::string content;   // literal text, or placeholder name
  std::string type_name; // placeholder type spelling ("" for literals)
};

// Parses one message text into literal and placeholder segments. Grammar:
// `{{` and `}}` are escaped literal braces; `{name:type}` is a placeholder
// with `name` matching [a-z][a-z0-9_]* and a spelled type; anything else
// inside braces is a grammar violation. Throws `I18nError` on unbalanced or
// stray braces, malformed placeholders, duplicate placeholder names, or more
// than 32 placeholders.
std::vector<TextSegment> parse_segments(std::string_view text);

} // namespace detail

// Parses one message text into its typed placeholders in order of first
// appearance; grammar and failure modes as for `detail::parse_segments`.
std::vector<Placeholder> parse_placeholders(std::string_view text);

// One catalog entry: either a simple text or a plural family keyed by CLDR
// plural category with `other` always present, so every count resolves.
// Plural forms may legitimately differ in which placeholders they use (a
// "zero" form commonly omits the count); each form is self-describing.
struct Message {
  bool plural = false;
  std::string text;
  std::map<std::string, std::string> plural_forms;
  std::string comment;

  // Typed placeholders of the renderable text. For plural families this is
  // the signature of the first form in deterministic category order.
  std::vector<Placeholder> placeholders() const;

  friend bool operator==(const Message &a, const Message &b) {
    return a.plural == b.plural && a.text == b.text &&
           a.plural_forms == b.plural_forms && a.comment == b.comment;
  }
  friend bool operator!=(const Message &a, const Message &b) {
    return !(a == b);
  }
};

// An immutable, validated message catalog. Construct through `from_json`;
// instances are thread-safe (no mutable state, no ambient state).
class Catalog {
public:
  // Validates and adopts an `avui.catalog/v1` document; throws `I18nError`
  // with a precise diagnostic for every closed-grammar violation (schema
  // tag, metadata, message-ID grammar, placeholder grammar, plural families
  // without `other`, placeholder-signature drift between plural forms,
  // bounds, NUL, or ill-formed UTF-8).
  static Catalog from_json(const nlohmann::json &document);
  static Catalog from_json_text(std::string_view json_text);

  const std::string &catalog_id() const { return catalog_id_; }
  const std::string &language() const { return language_; }
  const std::string &version() const { return version_; }

  // Ordered fallback chain of language tags consulted when this catalog
  // lacks a message ID; may be empty.
  const std::vector<std::string> &fallback() const { return fallback_; }

  // Returns nullptr when the catalog has no entry for `message_id`.
  const Message *find(std::string_view message_id) const;

  const std::map<std::string, Message> &messages() const { return messages_; }
  std::size_t size() const { return messages_.size(); }

private:
  Catalog() = default;

  std::string catalog_id_;
  std::string language_;
  std::string version_;
  std::vector<std::string> fallback_;
  std::map<std::string, Message> messages_;
};

// Fallback resolution over an ordered list of catalogs: the first catalog in
// the chain that contains a message ID wins (most-specific language first;
// English last for framework chains). The chain owns its catalogs, so
// returned message pointers stay valid for the chain's lifetime.
class CatalogChain {
public:
  explicit CatalogChain(std::vector<Catalog> catalogs);

  // Message lookup through the fallback chain; returns nullptr when no
  // catalog in the chain has the ID. `origin_language` (when non-null)
  // receives the language tag of the catalog that supplied the message.
  const Message *find(std::string_view message_id,
                      std::string *origin_language = nullptr) const;

  const std::vector<Catalog> &catalogs() const { return catalogs_; }

private:
  std::vector<Catalog> catalogs_;
};

} // namespace avui::i18n
